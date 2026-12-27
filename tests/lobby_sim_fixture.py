"""Exercise the same host and BP Python sources without a game installation."""
from contextlib import contextmanager
from types import SimpleNamespace

from mcpywrap_core.lobby.config import LobbyConfig, Player
from mcpywrap_core.runtime.lobby.bootstrap import Barrier
from mcpywrap_core.runtime.lobby.controller import LobbyController
from mcpywrap_core.runtime.lobby.game import Game, Http
from mcpywrap_core.runtime.lobby.service import Service
from mcpywrap_core.runtime.lobby.transport import Pipe, encode


def server_api():
    class System:
        def ListenForEvent(self, *args, **kwargs):
            return True

        def UnListenForEvent(self, *args):
            return True

        def Destroy(self):
            pass

    factory = SimpleNamespace(CreateHttp=lambda level: None, CreateLobbyGame=lambda level: None,
                              CreateName=lambda p: SimpleNamespace(GetName=lambda: {'a': 'Alice', 'b': 'Bob'}[p]),
                              CreateGame=lambda level: 'native')
    return SimpleNamespace(GetServerSystemCls=lambda: System, GetPlayerList=lambda: ['a', 'b'],
                           GetEngineNamespace=lambda: 'engine', GetEngineSystemName=lambda: 'sys',
                           GetEngineCompFactory=lambda: factory)


@contextmanager
def room(tmp_path):
    config = LobbyConfig(tmp_path, players=(Player('host', 11, 'Alice'), Player('guest', 22, 'Bob')),
                         sort_keys=('rank',))
    with LobbyController(tmp_path/'state.sqlite3', config) as db:
        db.bind(11, 'host-session', 'a')
        db.bind(22, 'guest-session', 'b')
        yield Service(db, 'host-session', tmp_path)


class Harness:
    def __init__(self, service):
        self.service = service
        self.db = service.db
        barrier = Barrier('identity')
        barrier.install('identity', lambda: True)
        self.game = Game(dict(epoch=self.db.epoch, room=self.db.room_info(), delay=1, max_retries=2),
                         barrier, 'server', {'0', 'companion'})
        self.game.attach(server_api())
        self.http = Http(self.game, None)
        self.pipe = Pipe(self.db.epoch)
        self.turn = 0
        self.replies = []

    def tick(self, **extra):
        self.turn += 1
        if self.replies and not self.pipe.outgoing:
            self.pipe.send(self.replies.pop(0))
        packet = dict(identity='identity', epoch=self.db.epoch, turn=self.turn,
                      entities={'a': 11, 'b': 22}, room=self.db.room_info(), frame=self.pipe.frame(), **extra)
        data = self.game.exchange(encode(packet))
        assert self.game.exchange(encode(packet)) == data
        if packet['frame']:
            self.pipe.advance()
        req = self.pipe.receive(data['frame'])
        if req:
            self.replies.append(self.service.request(req, 'server', self.service.session))
        return data

    def drain(self):
        for _ in range(100):
            if not self.tick()['pending']:
                return
        raise AssertionError('requests did not drain')
