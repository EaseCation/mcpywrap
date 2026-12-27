"""Lobby operations executed only by the host's SQLite owner thread."""
from collections import deque
import json
import time

from .events import notification
from .plan import catalog
from .transport import CAPACITY


def bindings(players, sessions, roster):
    """Only server actor IDs are authoritative. Never guess an ambiguous name."""
    result = {}
    for p in players.values():
        ids = [key for key, value in roster.items() if value == p.name and key not in ('', '-1', 'None')]
        if len(ids) == 1 and sessions.get(p.role):
            result[p.uid] = dict(session=sessions[p.role], entity_id=ids[0])
    return result


class Service:
    def __init__(self, controller, session, directory):
        self.db, self.session, self.directory = controller, session, directory
        self.products = catalog(controller.config.catalog)
        self.audit = deque(maxlen=20)
        self.events = deque()
        self.logins = set()
        self.meta, self.ranks = {}, {}

    def record(self, row):
        with (self.directory/'lobby-audit.jsonl').open('a', encoding='utf-8') as out:
            out.write(json.dumps(row, allow_nan=False) + '\n')
        self.audit.append(row)

    def online(self, uid):
        self.db._uid(uid, player=True)
        player = self.db.bindings().get(uid)
        if not player:
            raise ValueError('lobby_player_offline')
        return player

    def login(self, uid):
        player = self.online(uid)
        key = (uid, player['session'], player['entity_id'])
        if key not in self.logins:
            if len(self.events) < CAPACITY:
                self.logins.add(key)
                self.schedule('login', uid)

    def schedule(self, kind, uid, transfer=None):
        player = self.online(uid)
        if kind == 'login' and (uid, player['session'], player['entity_id']) not in self.logins:
            # Only automatic login from verified UiInitFinished may open this gate.
            raise ValueError('lobby_ui_not_ready')
        event = ('RoomHostChangedServerEvent', transfer) if transfer else notification(kind, player['entity_id'])
        if len(self.events) >= CAPACITY:
            raise ValueError('lobby_transport_busy')
        self.events.append((event, uid, player))
        return event

    def command(self, action, opts):
        uid = opts.get('uid')
        rid = opts.get('request_id')
        if rid and (not isinstance(rid, str) or len(rid) > 128 or rid.startswith('game/')):
            raise ValueError('invalid request_id')
        if action == 'receipt':
            return dict(receipt=self.db.receipt(rid))
        if action == 'config':
            revision = self.db.update_op_config(opts['value'], request_id=rid)
            return dict(revision=revision, reread=opts.get('reread', False))
        if uid != 0 or action != 'fault':
            self.online(uid)
        if action == 'fault':
            code = {'none': None, 'code2': 2, 'code5': 5, 'code6': 6}[opts['mode']]
            self.db.inject_fault(uid, code, count=opts['count'], operation=opts['operation'],
                                 experimental=opts.get('experimental', False))
            return dict(uid=uid, fault_code=code, count=opts['count'], operation=opts['operation'])
        if len(self.events) >= CAPACITY:
            raise ValueError('lobby_transport_busy')
        if action == 'host':
            change = self.db.transfer(uid)
            self.schedule('host', uid, change)
            return dict(room=self.db.room_info(), change=change)
        if action == 'event':
            self.schedule(opts['event'], uid)
            return dict(uid=uid)
        if action != 'buy':
            raise ValueError('unknown lobby action')
        product, cmd = opts.get('product'), opts.get('cmd')
        if bool(product) == bool(cmd):
            raise ValueError('指定 --product 或 --cmd 中的一项')
        if product:
            if product not in self.products:
                raise ValueError('未知或已禁用的商品')
            cmd = self.products[product]['cmd']
        kind = opts.get('event', 'store-buy')
        if kind not in ('store-buy', 'lobby-buy', 'none'):
            raise ValueError('invalid buy event')
        duplicate = bool(rid and self.db.receipt(rid))
        order = self.db.create_order(uid, cmd, request_id=rid)
        if kind != 'none' and not duplicate:
            self.schedule(kind, uid)
        return dict(uid=uid, order_id=order, cmd=cmd, replay=duplicate)

    def request(self, req, side, session):
        uid, op, params = req['uid'], req['operation'], req['params']
        rid = 'game/%s/%s/%s' % (self.session, self.db.epoch, req['id'])
        reply = dict(id=req['id'], uid=uid, result=None)
        try:
            if side == 'client':
                if op != 'shop':
                    raise ValueError('lobby_server_only')
                player = next((u for u, p in self.db.bindings().items() if p['session'] == session), None)
                if not player:
                    raise ValueError('lobby_player_offline')
                row = params['audit']
                pair = row['categoryName'], row['itemName']
                matched = row['valid'] and any((p['category_name'], p['item_name']) == pair
                                                for p in self.products.values())
                self.record(dict(row, session=session, uid=player, matched=matched))
            elif op == 'storage.get':
                reply['result'] = self.db.read(uid, params['keys'])
            elif op == 'storage.set':
                reply['result'] = self.db.write(uid, request_id=rid, epoch=self.db.epoch, **params)
            elif op == 'orders.query':
                reply['result'] = self.db.orders(uid)
            elif op == 'storage.sort':
                reply['result'] = self.ranking(**params)
            elif op == 'room.transfer':
                self.command('host', dict(uid=uid))
            elif op == 'room.find':
                if uid in self.db.bindings():
                    reply['result'] = self.db.config.room_id
            elif op == 'room.meta':
                if params['room_id'] == self.db.config.room_id:
                    reply['result'] = dict(self.meta)
            elif op == 'room.update':
                self.meta[params['key']] = params['value']
            else:
                raise ValueError('unknown lobby operation')
            if op in ('storage.get', 'storage.set') and reply['result']:
                reply['versions'] = self.db.versions(uid)
        except (KeyError, ValueError, TypeError, OverflowError) as exc:
            reply['error'] = str(exc)
        return reply

    def ranking(self, key, ascend, offset, length):
        if key not in self.db.config.sort_keys or offset < 0 or not 1 <= length <= 50:
            raise ValueError('invalid ranking request')
        now = time.monotonic()
        at, rows = self.ranks.get(key, (float('-inf'), []))
        if now - at >= self.db.config.rank_refresh_seconds:
            rows = [dict(uid=u, nickname=self.db.players[u].name, value=int(v))
                    for u, v in self.db.db.execute('SELECT uid,value FROM storage WHERE key=? AND uid<>0', (key,))]
            self.ranks[key] = now, rows
        rows = sorted(rows, key=lambda row: row['value'], reverse=not ascend)
        return dict(entity=dict(data=rows[:200][offset:offset+length]))
