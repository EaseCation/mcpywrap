import importlib
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

from lobby_fixture import pack, world
from lobby_sim_fixture import server_api
from mcpywrap_core.lobby.contracts import BOOTSTRAP
from mcpywrap_core.runtime.lobby.bootstrap import Barrier
from mcpywrap_core.runtime.lobby.game import Game
from mcpywrap_core.runtime.lobby.overlay import apply_live
from mcpywrap_core.runtime.lobby.transport import encode


def setup_modules(tmp_path):
    mod = ModuleType('mod')
    server = mod.server = ModuleType('mod.server')
    api = server.extraServerApi = server_api()
    for name, module in [('mod', mod), ('mod.server', server), ('mod.server.extraServerApi', api)]:
        sys.modules[name] = module
    root = tmp_path / 'behavior_packs' / 'fixture'
    sys.path.insert(0, str(root))
    return api


class LobbyBootstrapTests(unittest.TestCase):
    def test_BOOT_01_02_03_04_05_06_07_08_dependency_import_before_debug(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.dict(sys.modules), \
             patch.object(sys, 'path', sys.path[:]):
            tmp_path = Path(directory).resolve()
            api = setup_modules(tmp_path)
            business = world(tmp_path)
            dependency = tmp_path / 'behavior_packs/helper'
            pack(dependency, 'behavior')
            source = b"""import mod.server.extraServerApi as api
factory = api.GetEngineCompFactory()
lobby = factory.CreateLobbyGame("level")
first = lobby.GetRoomInfo()
data = []
class Business(api.GetServerSystemCls()):
    def __init__(self):
        self.room = lobby.GetRoomInfo()
        factory.CreateHttp("level").LobbyGetStorage(data.append, 0, ["op_config"])
    def Create(self):
        return lobby.GetHostPlayerUid()
"""
            for path in (business, dependency):
                (path / 'modMain.py').write_bytes(source)
            snapshot = dict(companion='fixture', room=dict(roomId=45, ownerUid=77), epoch=6)
            plan = apply_live(tmp_path, snapshot, 'source')
            try:
                contexts = []
                for path in (dependency, business):
                    ctx = {}
                    exec((path / 'modMain.py').read_bytes(), ctx)
                    instance = ctx['Business']()
                    self.assertTrue(ctx['first'] == instance.room == snapshot['room'])
                    self.assertTrue(instance.Create() == 77 and not ctx['data'])
                    self.assertEqual(ctx['factory'].CreateGame(1), 'native')
                    contexts.append(ctx)
                bootstrap = importlib.import_module(BOOTSTRAP)
                game = bootstrap.adapter.adapters['server']
                self.assertEqual(game.barrier.identity, plan.fingerprint)
                for i, ctx in enumerate(contexts):
                    req = game.next_request()
                    self.assertTrue(req is None and game.waiting[0]['params']['keys'] == ['op_config'])
                    game.pipe.advance()
                    game.deliver(
                        dict(uid=0, id=i + 1, result={'entity': {'data': [dict(key='op_config', value=3)]}})
                    )
                    self.assertEqual(ctx['data'][0]['entity']['data'][0]['value'], 3)
                self.assertEqual(api.GetEngineCompFactory().CreateLobbyGame(1).GetHostPlayerUid(), 77)
            finally:
                for key in list(sys.modules):
                    if key == BOOTSTRAP or key.startswith(BOOTSTRAP + '.'):
                        sys.modules.pop(key)

    def test_BOOT_09_10_duplicate_init_tampered_identity_or_missing_interceptor(self):
        barrier = Barrier('abc')
        calls = []
        for _ in range(2):
            barrier.install('abc', lambda: calls.append(1) is None)
        self.assertEqual(calls, [1])
        game = Game(dict(room={}, epoch=10), barrier, 'server', set())
        api = server_api()
        game.attach(api)
        api.GetEngineCompFactory = lambda: None
        with self.assertRaisesRegex(RuntimeError, 'lobby_api_not_intercepted'):
            game.exchange(encode(dict(identity='abc')))
        bad = Barrier('replaced')
        with self.assertRaisesRegex(RuntimeError, 'order_violation'):
            bad.ensure_installed('replaced')
        with self.assertRaisesRegex(RuntimeError, 'failed'):
            bad.install('replaced', lambda: True)

    def test_live_report_rejects_missing_entry_and_no_early_safaia(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            from mcpywrap_core.runtime.lobby.bridge import LobbyBridge, Peer
            from mcpywrap_core.runtime.lobby.plan import resolve

            world(tmp_path, addon=True)
            recipe, _ = resolve(tmp_path, 1)
            bridge = LobbyBridge(tmp_path, 'h', recipe, '3.10')
            bridge.entries = {'0', '1'}
            bridge.db = type('DB', (), {'bindings': lambda self: {}})()
            peer = bridge.peers['server'] = Peer('h', 'server', 1)
            peer.result = dict(entries=['0', 'companion'])
            with self.assertRaises(ValueError) as exc:
                bridge._publish({'host': 'h'})
            self.assertEqual(exc.exception.code, 'lobby_bootstrap_order_violation')
            self.assertTrue(not bridge.verified and bridge.channel is None)
