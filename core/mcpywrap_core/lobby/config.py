"""Parse the optional v1 table only when a lobby operation is requested."""
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Optional

from .contracts import KEY_LIMIT, PROFILE, SCHEMA_VERSION, SDK_VERSION


@dataclass(frozen=True)
class Player:
    role: str
    uid: int
    name: str


@dataclass(frozen=True)
class LobbyConfig:
    map_source: Path
    schema_version: int = SCHEMA_VERSION
    sdk: str = SDK_VERSION
    room_id: int = 100
    mod_id: int = 900001
    max_count: int = 8
    owner: str = 'host'
    players: tuple[Player, ...] = (Player('host', 10001, 'Alice'),)
    op_config: Optional[Path] = None
    fixtures: Optional[Path] = None
    sort_keys: tuple[str, ...] = ()
    catalog: Optional[Path] = None
    rank_refresh_seconds: int = 120
    max_retries: int = 5
    profile: str = PROFILE
    warnings_as_errors: bool = False


def _table(parent, key, allowed):
    value = parent.get(key, {})
    if not isinstance(value, dict):
        raise ValueError(f'lobby.{key} 必须是表')
    unknown = value.keys() - set(allowed)
    if unknown:
        raise ValueError(f'lobby.{key} 未知字段 {sorted(unknown)}')
    return value


def _integer(table, key, default=None, minimum=1):
    value = table.get(key, default)
    if type(value) is not int or not minimum <= value < 2**63:
        raise ValueError(f'lobby.{key} 需要不小于 {minimum} 的整数')
    return value


def _string(value, key):
    if not isinstance(value, str) or not value.strip() or '\0' in value:
        raise ValueError(f'lobby.{key} 需要非空字符串')
    return value


def _path(root, table, key, default=None):
    if key not in table and default is None:
        return None
    value = _string(table.get(key, default), key)
    path = PureWindowsPath(value)
    if path.anchor or '..' in path.parts:
        raise ValueError(f'lobby.{key} 必须是项目内的相对路径')
    result = root.joinpath(*path.parts).resolve()
    if not result.is_relative_to(root) or {p.casefold() for p in result.relative_to(root).parts} & {
            '.mcpy', '.runtime', 'dist'}:
        raise ValueError(f'lobby.{key} 不能使用项目外、运行或发布目录')
    return result


def parse_lobby(project, config, *, sdk=None):
    root = Path(project).resolve()
    settings = config.get('tool', {}).get('mcpywrap', {})
    table = _table(settings, 'lobby', ('schema_version', 'sdk', 'map_source', 'room',
                                       'players', 'storage', 'store', 'simulation', 'check'))
    if 'lobby' in settings and _integer(table, 'schema_version') != SCHEMA_VERSION:
        raise ValueError('lobby.schema_version 仅支持 1')
    selected = table.get('sdk', SDK_VERSION) if sdk is None else sdk
    if selected != SDK_VERSION:
        raise ValueError('lobby.sdk 仅支持 ' + SDK_VERSION)
    room = _table(table, 'room', ('room_id', 'mod_id', 'owner', 'max_count'))
    storage = _table(table, 'storage', ('sort_keys', 'op_config', 'fixtures'))
    store = _table(table, 'store', ('catalog',))
    simulation = _table(table, 'simulation', ('max_retries', 'rank_refresh_seconds'))
    check = _table(table, 'check', ('profile', 'warnings_as_errors'))
    strict = check.get('warnings_as_errors', False)
    if check.get('profile', PROFILE) != PROFILE or type(strict) is not bool:
        raise ValueError('lobby.check.profile 或 warnings_as_errors 无效')
    players = table.get('players', {'host': {'uid': 10001, 'name': 'Alice'}})
    if not isinstance(players, dict):
        raise ValueError('lobby.players 必须是表')
    identities = []
    for role in sorted(players):
        player = _table(players, role, ('uid', 'name'))
        identities.append(Player(_string(role, 'role'), _integer(player, 'uid'),
                                 _string(player.get('name'), 'players.name')))
    owner = _string(room.get('owner', 'host'), 'room.owner')
    capacity = _integer(room, 'max_count', 8)
    if owner not in players or len(players) > capacity:
        raise ValueError('lobby.room.owner 或 max_count 与 players 不符')
    if len({p.uid for p in identities}) != len(players) or len({p.name for p in identities}) != len(players):
        raise ValueError('lobby.players 的 uid 和 name 必须各自唯一')
    keys = storage.get('sort_keys', [])
    if (not isinstance(keys, list) or any(len(_string(k, 'sort_keys')) > KEY_LIMIT for k in keys)
            or len(set(keys)) != len(keys)):
        raise ValueError('lobby.storage.sort_keys 无效')
    return LobbyConfig(
        map_source=_path(root, table, 'map_source', '.'), room_id=_integer(room, 'room_id', 100),
        mod_id=_integer(room, 'mod_id', 900001), max_count=capacity, owner=owner,
        players=tuple(identities), sort_keys=tuple(keys), op_config=_path(root, storage, 'op_config'),
        fixtures=_path(root, storage, 'fixtures'), catalog=_path(root, store, 'catalog'),
        rank_refresh_seconds=_integer(simulation, 'rank_refresh_seconds', 120, 0),
        max_retries=_integer(simulation, 'max_retries', 5, 0), warnings_as_errors=strict,
    )
