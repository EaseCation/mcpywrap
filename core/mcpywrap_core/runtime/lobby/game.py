"""Development-only adapter. Runs in the game's Python 2.7 VM, no host access."""
import time
from .events import Listeners, audit
from .transport import Pipe, CAPACITY, decode


class Proxy(object):
    def __init__(self, game, native):
        self.game, self.native = game, native

    def __getattr__(self, name):
        return getattr(self.native, name)


class Http(Proxy):
    def GetPlayerUid(self, playerId):
        return self.game.entities.get(str(playerId), 0)

    def LobbyGetStorage(self, callback, uid, keys):
        self.game.enqueue('storage.get', uid, callback, keys=list(keys))

    def LobbySetStorageAndUserItem(self, callback, uid, orderId=None, entitiesGetter=None):
        self.game.enqueue('storage.set', uid, callback, entitiesGetter, order_id=orderId)

    def QueryLobbyUserItem(self, callback, uid):
        self.game.enqueue('orders.query', uid, callback)

    def LobbyGetStorageBySort(self, callback, key, ascend, offset, length):
        self.game.enqueue('storage.sort', 0, callback, key=key, ascend=ascend, offset=offset, length=length)


class Room(Proxy):
    def GetRoomInfo(self):
        return dict(self.game.room)

    def GetHostPlayerUid(self):
        return self.game.room['ownerUid']

    def GetPlayerRoomId(self, callback, uid):
        self.game.enqueue('room.find', uid, callback)
        return True

    def GetRoomMeta(self, callback, roomId):
        self.game.enqueue('room.meta', 0, callback, room_id=roomId)
        return True

    def SetRoomMeta(self, key, value):
        self.game.enqueue('room.update', 0, None, key=key, value=value)
        return True

    def TransferRoomHost(self, playerId):
        return self.TransferRoomHostByUid(self.game.entities.get(str(playerId)))

    def TransferRoomHostByUid(self, playerUid):
        if not playerUid or int(playerUid) not in self.game.entities.values() or int(playerUid) == self.GetHostPlayerUid():
            return False
        self.game.enqueue('room.transfer', int(playerUid), None)
        return True

    def KickPlayer(self, playerId, message=None):
        return False

    def KickPlayerByUid(self, uid, message=None):
        return False


class Shop(Proxy):
    def OpenItemDetailWindow(self, *args, **kwargs):
        self.game.shop('CreateNeteaseShop.OpenItemDetailWindow', args, kwargs)


class Factory(Proxy):
    def CreateHttp(self, levelId):
        return Http(self.game, self.native.CreateHttp(levelId))

    def CreateLobbyGame(self, levelId):
        return Room(self.game, self.native.CreateLobbyGame(levelId))

    def CreateNeteaseShop(self, levelId):
        return Shop(self.game, self.native.CreateNeteaseShop(levelId))


class Game(object):
    def __init__(self, snapshot, barrier, side, entries):
        self.snapshot, self.barrier, self.side, self.entries = snapshot, barrier, side, entries
        self.room, self.entities = dict(snapshot['room']), {}
        self.queue, self.waiting, self.versions = [], {}, {}
        self.pipe = Pipe(snapshot['epoch'])
        self.listeners = Listeners()
        self.turn, self.serial = 0, 0
        self.ui = False
        self.config_read = None
        self.errors = []

    def attach(self, api):
        if hasattr(api, '_mcpy_lobby_exchange'):
            raise RuntimeError('lobby_runtime_identity_mismatch')
        self.api = api
        factory = api.GetEngineCompFactory
        if self.side == 'server':
            self.listeners.attach(api)
        else:
            api.OpenNeteaseStoreGui = lambda *a, **kw: self.shop('OpenNeteaseStoreGui', a, kw)
        self.factory = lambda: Factory(self, factory())
        api.GetEngineCompFactory = self.factory
        api._mcpy_lobby_exchange = self.exchange

    def shop(self, api, args, kwargs):
        record = audit(api, args, kwargs)
        self.enqueue('shop', 0, None, audit=record)
        if not record['valid']:
            raise TypeError('expected categoryName, itemName')

    def enqueue(self, operation, uid, callback, getter=None, **params):
        self.barrier.ensure_installed(self.barrier.identity)
        if len(self.queue) + len(self.waiting) >= CAPACITY:
            raise RuntimeError('lobby_transport_busy')
        self.queue.append(dict(uid=uid, operation=operation, callback=callback, getter=getter,
                               params=params, retries=0, due=0))

    def next_request(self):
        blocked = set(self.waiting)
        for i, item in enumerate(self.queue):
            uid = item['uid']
            if uid in blocked:
                continue
            if item['due'] > time.time():
                blocked.add(uid)
                continue
            self.queue.pop(i)
            self.serial += 1
            params = dict(item['params'])
            if item['operation'] == 'storage.set':
                params['entities'] = item['getter']() if item['getter'] else []
                params['expected_versions'] = self.versions.get(uid)
            item['id'] = self.serial
            self.pipe.send(dict(id=self.serial, uid=uid, operation=item['operation'], params=params))
            self.waiting[uid] = item
            break

    def deliver(self, reply):
        uid = reply['uid']
        item = self.waiting[uid]
        if item['id'] != reply['id']:
            raise RuntimeError('lobby_transport_sequence')
        del self.waiting[uid]
        if 'versions' in reply:
            self.versions[uid] = reply['versions']
        result = reply['result']
        if reply.get('error'):
            self.errors.append(reply['error'])
        if item['callback']:
            item['callback'](result)
        if item['operation'] == 'storage.set' and result and result.get('code') in (2, 6):
            if item['retries'] >= self.snapshot['max_retries']:
                raise RuntimeError('lobby_retry_budget_exhausted')
            item['retries'] += 1
            item['due'] = time.time() + (self.snapshot['delay'] if result['code'] == 6 else 0)
            self.queue.insert(0, item)

    def exchange(self, data):
        packet = decode(data)
        self.barrier.ensure_installed(packet['identity'])
        if self.api.GetEngineCompFactory is not self.factory:
            self.barrier.state = 'failed'
            raise RuntimeError('lobby_api_not_intercepted')
        if packet['epoch'] != self.pipe.epoch:
            raise RuntimeError('lobby_runtime_identity_mismatch')
        if self.turn and packet['turn'] == self.turn:
            return self.last
        if packet['turn'] != self.turn + 1:
            raise RuntimeError('lobby_transport_sequence')
        self.turn += 1
        self.room, self.entities = packet['room'], packet['entities']
        reply = self.pipe.receive(packet.get('frame'))
        event = packet.get('event')
        report = None
        try:
            if reply:
                self.deliver(reply)
            if packet.get('reread'):
                def record(value):
                    self.config_read = dict(turn=packet['turn'], read=value)
                Http(self, None).LobbyGetStorage(record, 0, ['op_config'])
            if event:
                report = self.listeners.dispatch(*event)
            if not self.pipe.outgoing:
                self.next_request()
        except Exception as exc:
            self.errors.append(repr(exc)[:512])
        roster = {}
        if self.side == 'server':
            factory = self.api.GetEngineCompFactory()
            roster = dict((str(p), factory.CreateName(p).GetName()) for p in self.api.GetPlayerList())
        self.last = dict(identity=self.barrier.identity, epoch=self.pipe.epoch, turn=self.turn,
                         entries=sorted(self.entries), roster=roster, ui=self.ui, event=report,
                         config_read=self.config_read,
                         pending=len(self.queue)+len(self.waiting), errors=self.errors[-8:], frame=self.pipe.frame())
        self.config_read = None
        self.pipe.advance()
        return self.last
