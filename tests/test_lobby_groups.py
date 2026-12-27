import json
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from click.testing import CliRunner
from lobby_fixture import world
from lobby_sim_fixture import Harness, room
from mcpywrap_core.cli import cli
from mcpywrap_core.runtime import groups
from mcpywrap_core.runtime.lobby.plan import require_compatible, resolve
from mcpywrap_core.runtime.lobby.service import bindings


class LobbyGroupsTests(unittest.TestCase):
    def test_MULTI_01_02_07_10_server_identity_and_guest_generation(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            with room(tmp_path) as service:
                players = service.db.players
                roster = {'46': 'Alice', '55': 'Bob'}
                host = bindings(players, {'host': 'h'}, roster)
                self.assertEqual(list(host), [11])
                sessions = dict(host='h', guest='g')
                self.assertEqual(bindings(players, sessions, dict(roster, wrong='Bob')), host)
                mapping = bindings(players, sessions, roster)
                service.db.reconcile(mapping)
                self.assertTrue(service.db.player_uid('55') == 22 and service.db.player_uid('46') == 11)
                service.command('buy', dict(uid=22, cmd='test', event='none'))
                service.db.reconcile(
                    bindings(players, dict(host='h', guest='g2'), {'46': 'Alice', '56': 'Bob'})
                )
                self.assertTrue(service.db.player_uid('55') is None and service.db.player_uid('56') == 22)
                self.assertEqual(service.db.bindings()[22]['session'], 'g2')
                self.assertEqual(len(service.db.orders(22)['entity']['orders']), 1)

    def test_MULTI_03_04_05_06_guest_buy_transfer_synchronous_event(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            with room(tmp_path) as service:
                service.products = {'p': {'cmd': 'test'}}
                service.command('buy', dict(uid=22, product='p'))
                self.assertEqual(len(service.db.orders(22)['entity']['orders']), 1)
                self.assertEqual(service.db.orders(11)['entity']['orders'], [])
                service.command('buy', dict(uid=11, product='p'))
                self.assertFalse(service.db.versions(22))
                h, seen = Harness(service), []
                api = h.game.api
                lobby = api.GetEngineCompFactory().CreateLobbyGame('level')
                system = api.GetServerSystemCls()()

                def capture(payload):
                    seen.append((lobby.GetRoomInfo(), lobby.GetHostPlayerUid(), payload))

                system.ListenForEvent('engine', 'sys', 'RoomHostChangedServerEvent', system, capture)
                result = service.command('host', dict(uid=22))
                h.tick(event=service.events[-1][0])
                self.assertEqual(
                    seen, [(result['room'], 22, dict(oldUid=11, oldEntityId='a', newUid=22, newEntityId='b'))]
                )
                with self.assertRaises(ValueError):
                    service.command('host', dict(uid=22))
                self.assertEqual(len(service.events), 3)

    def test_MULTI_08_projects_do_not_share(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            with room(tmp_path / 'a') as one, room(tmp_path / 'b') as two:
                one.command('buy', dict(uid=11, cmd='a'))
                one.command('host', dict(uid=22))
                self.assertTrue(not two.db.status()['pending_orders'] and two.db.owner == 11)

    def test_MULTI_09_stop_guest_first(self):
        with ExitStack() as stack:
            stopped = []
            record = dict(
                project='p',
                group='g',
                kind='local',
                members=[dict(session='h', role='host'), dict(session='g', role='guest')],
            )
            stack.enter_context(
                patch.object(
                    groups.sessions,
                    'stop',
                    lambda project, sid, **kw: stopped.append(sid) or dict(state='exited'),
                )
            )
            stack.enter_context(
                patch.object(
                    groups.sessions,
                    'session_path',
                    lambda *args: SimpleNamespace(joinpath=lambda *a: SimpleNamespace(exists=lambda: True)),
                )
            )
            groups._stop_members(record)
            self.assertEqual(stopped, ['g', 'h'])

    def test_run_options_conflicts_and_managed_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            world(tmp_path, addon=True)
            spec, players = resolve(tmp_path, 2, ['H', 'G'], [120, 240])
            self.assertTrue(players[1]['user_name'] == 'G' and spec['players'][1]['uid'] == 240)
            require_compatible({'launch': {'lobby': spec}}, spec)
            for previous, current in ((None, spec), (spec, None), (spec, dict(spec, reset=True))):
                with self.assertRaises(ValueError):
                    require_compatible(dict(launch=dict(lobby=previous)), current)
            for opts in (dict(uids=[1, 1]), dict(uids=[1]), dict(directory='../elsewhere')):
                with self.assertRaises(ValueError):
                    resolve(tmp_path, 2, **opts)

    def test_cli_reject_before_allocation(self):
        for args in [
            ['--mcs-auth'],
            ['--clients', '2', '--lobby-uid', '9'],
            ['--list'],
            ['--clients', '2', '--lobby-uid', '1', '--lobby-uid', '1'],
        ]:
            with self.subTest(args=args), tempfile.TemporaryDirectory() as directory:
                tmp_path = Path(directory).resolve()
                world(tmp_path, addon=True)
                result = CliRunner().invoke(
                    cli,
                    ['--local', '--project', str(tmp_path), 'run', '--lobby-sim', '--detach', '--json', *args],
                )
                self.assertTrue(
                    result.exit_code
                    and not json.loads(result.stdout)['ok']
                    and not (tmp_path / '.runtime').exists()
                )

    def test_cli_group_or_session_routes_to_host(self):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            tmp_path = Path(directory).resolve()
            from mcpywrap_core.mcstudio import runtime_debug

            world(tmp_path, addon=True)
            record = dict(group='g', kind='local', members=[dict(session='a'), dict(session='b')])
            stack.enter_context(patch.object(groups, 'read', lambda *args: record))
            stack.enter_context(patch.object(groups, 'membership', lambda *args: record))
            stack.enter_context(
                patch.object(
                    groups.sessions, 'read', lambda *args: dict(state='running', launch=dict(lobby=True))
                )
            )
            calls = []
            stack.enter_context(
                patch.object(
                    runtime_debug, 'control_request', lambda p, s, a, **kw: calls.append((s, kw)) or {}
                )
            )
            for args in (['--group', 'g'], ['--session', 'b'], [], ['--session', 'b', '--group', 'g']):
                result = CliRunner().invoke(
                    cli, ['--local', '--project', str(tmp_path), 'lobby', 'status', *args, '--json']
                )
                self.assertEqual(json.loads(result.stdout)['ok'], len(args) == 2)
            self.assertEqual([s for s, _ in calls], ['a', 'a'])
