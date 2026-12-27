"""Resolve a local run recipe before allocating a world. Never used by release builds."""
from dataclasses import asdict, replace
import hashlib
import json
from pathlib import Path

from ...dependencies import read_project
from ...engines.host import EngineError
from ...lobby.config import Player, parse_lobby
from ...utils.paths import is_link
from ..player_identity import requested_players


def environment_path(project, name):
    root = Path(project).resolve()
    base = root / '.runtime/lobby-sim'
    path = root / name
    if not path.is_relative_to(base) or path == base or '..' in path.parts:
        raise ValueError('--lobby-dir 必须位于项目的 .runtime/lobby-sim/ 下')
    database = path / 'state.sqlite3'
    for item in (database, *database.parents):
        if item == root:
            break
        if is_link(item) or ':' in item.name:
            raise ValueError('仿真环境不允许目录链接或备用数据流')
    return database


def catalog(path):
    if not path:
        return {}
    raw = json.loads(path.read_text('utf-8-sig'))
    if not isinstance(raw, dict) or raw.get('schema_version') != 1 or not isinstance(raw.get('products'), list):
        raise ValueError('lobby.store.catalog 需要 schema_version=1 和 products 数组')
    products, pairs = {}, set()
    for p in raw['products']:
        if not isinstance(p, dict) or not all(isinstance(p.get(k), str) and p[k].strip()
                                              for k in ('id', 'category_name', 'item_name', 'cmd')):
            raise ValueError('商品缺少 id/category_name/item_name/cmd')
        pair = p['category_name'], p['item_name']
        if p['id'] in products or pair in pairs or type(p.get('enabled', True)) is not bool:
            raise ValueError('重复商品或无效 enabled')
        products[p['id']] = p
        pairs.add(pair)
    return {k: v for k, v in products.items() if v.get('enabled', True)}


def resolve(project, clients, names=(), uids=(), directory=None, reset=False):
    project = Path(project).resolve()
    config = read_project(project)
    if 'server' in config.get('tool', {}).get('mcpywrap', {}):
        raise ValueError('--lobby-sim 不支持外部服务器')
    settings = parse_lobby(project, config)
    roles = ('host', 'guest')[:clients]
    defaults = {p.role: p for p in settings.players}
    defaults.setdefault('guest', Player('guest', 10002, 'Bob'))
    if 'host' not in defaults or settings.owner not in roles or clients > settings.max_count:
        raise ValueError('房主、人数或 host 配置无效')
    if uids and (len(uids) != clients or any(type(u) is not int or not 0 < u < 2**63 for u in uids)):
        raise ValueError('每个客户端需要一个正整数 --lobby-uid')
    players = requested_players(names or [defaults[r].name for r in roles], clients)
    entries = [dict(role=r, name=p['user_name'], uid=uids[i] if uids else defaults[r].uid)
               for i, (r, p) in enumerate(zip(roles, players))]
    if len({p['uid'] for p in entries}) != clients:
        raise ValueError('--lobby-uid 不能重复')
    db = environment_path(project, directory or '.runtime/lobby-sim/local')
    products = catalog(settings.catalog)
    stamp = hashlib.sha256(json.dumps([asdict(settings), products], sort_keys=True, default=str).encode()).hexdigest()
    return dict(players=entries, directory=db.parent.relative_to(project).as_posix(),
                stamp=stamp, reset=reset), players


def load(project, recipe):
    players = recipe['players']
    current, _ = resolve(project, len(players), [p['name'] for p in players],
                         [p['uid'] for p in players], recipe['directory'])
    if current != dict(recipe, reset=False):
        raise EngineError('大厅运行配置在准备期间已改变', 'lobby_runtime_identity_mismatch')
    cfg = parse_lobby(project, read_project(project))
    return replace(cfg, players=tuple(Player(**p) for p in players))


def require_compatible(current, requested):
    previous = (current.get('launch') or {}).get('lobby')
    if previous and requested and requested.get('reset'):
        raise EngineError('运行中的仿真环境不能重置', 'busy')
    if previous != requested:
        raise EngineError('已有会话的大厅模式、环境或玩家配置不同', 'session_conflict')
