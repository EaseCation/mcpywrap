import sqlite3
import tempfile
import unittest
from pathlib import Path

from mcpywrap_core.lobby.config import LobbyConfig, Player
from mcpywrap_core.lobby.contracts import ROOM_FIELDS, VALUE_CHARS
from mcpywrap_core.runtime.lobby.controller import LobbyController, value_size


def entry(value, key='money'):
    return [{'key': key, 'value': value}]


class LobbyStorageTests(unittest.TestCase):
    def test_room_and_binding_lifetimes(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            cfg = LobbyConfig(tmp_path, players=(Player('host', 11, 'A'), Player('guest', 22, 'B')))
            path = tmp_path / 'db'
            with LobbyController(path, cfg) as ctl:
                self.assertEqual(tuple(ctl.room_info()), ROOM_FIELDS)
                self.assertIs(ctl.room_info()['ownerEntityId'], None)
                ctl.bind(11, 'host', '11e')
                ctl.bind(22, 'first', '22e')
                ctl.bind(22, 'second', '22new')
                ctl.unbind('first')
                self.assertTrue(ctl.player_uid('22e') is None and ctl.player_uid('22new') == 22)
                self.assertTrue(
                    ctl.room_info()['playerCount'] == 2 and ctl.room_info()['ownerEntityId'] == '11e'
                )
                with self.assertRaises(sqlite3.IntegrityError):
                    ctl.bind(22, 'third', '11e')
                self.assertEqual(ctl.player_uid('22new'), 22)
                with self.assertRaises(sqlite3.OperationalError):
                    LobbyController(path, cfg)
                ctl.write(11, entry(1))
                self.assertEqual(ctl.read(22, ['money']), {'entity': {'data': []}})
                ctl.inject_fault(11, None)
            with LobbyController(path, cfg) as ctl:
                self.assertEqual(ctl.room_info()['playerCount'], 0)
                self.assertEqual(ctl.write(11, entry(2))['code'], 0)
                with self.assertRaisesRegex(ValueError, 'identity'):
                    ctl.write(11, entry(0), epoch=ctl.epoch - 1)
            with self.assertRaisesRegex(ValueError, 'identity'):
                LobbyController(path)

    def test_global_personal_and_config(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            source = tmp_path / 'config.json'
            source.write_bytes(b'{"enabled":true}')
            cfg = LobbyConfig(tmp_path, op_config=source)
            with LobbyController(tmp_path / 'db', cfg) as ctl:
                self.assertTrue(ctl.read(0, ['op_config'])['entity']['data'][0]['value']['enabled'])
                ctl.write(0, entry([1]))
                ctl.write(10001, entry(8))
                read = ctl.read(0, ['money', 'missing'])
                read['entity']['data'][0]['value'].append(2)
                self.assertEqual(ctl.read(0, ['money'])['entity']['data'], entry([1]))
                self.assertEqual(ctl.read(10001, ['money'])['entity']['data'], entry(8))
                with self.assertRaises(ValueError):
                    ctl.write(0, entry({}, 'op_config'))
                ctl.update_op_config({'enabled': False})
                ctl.inject_fault(0, None, operation='storage.get')
                self.assertIs(ctl.read(0, ['op_config']), None)
            with LobbyController(tmp_path / 'db', cfg) as ctl:
                self.assertFalse(ctl.read(0, ['op_config'])['entity']['data'][0]['value']['enabled'])

    def test_storage_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            with LobbyController(tmp_path / 'db', LobbyConfig(tmp_path, sort_keys=('rank',))) as ctl:
                for value in (-(2**63), 2**63 - 1):
                    self.assertEqual(
                        ctl.write(10001, entry(value, 'rank'))['entity']['data'], entry(value, 'rank')
                    )
                value = '中' * (VALUE_CHARS - 2)
                self.assertEqual(
                    value_size(value), {'serialized_chars': VALUE_CHARS, 'utf8_bytes': len(value) * 3 + 2}
                )
                self.assertEqual(ctl.write(0, entry(value, 'x' * 64))['code'], 0)
                for data in (
                    entry(value + '中'),
                    entry(2**63, 'rank'),
                    entry(True, 'rank'),
                    entry(1, 'x' * 65),
                    entry(float('nan')),
                    entry(b'raw'),
                ):
                    with self.assertRaises(ValueError):
                        ctl.write(0, data)

    def test_callback_before_fresh_getter(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            queue, events = [], []
            with LobbyController(tmp_path / 'db') as ctl:
                ctl.write(10001, entry(100))
                previous = ctl.versions(10001)
                ctl.write(10001, entry(120))
                money = 100

                def getter():
                    events.append(money + 10)
                    return entry(money + 10)

                def callback(result):
                    nonlocal money
                    money = result['entity']['data'][0]['value']
                    events.append(result['code'])

                ctl.submit(
                    callback=callback,
                    uid=10001,
                    entitiesGetter=getter,
                    expected_versions=previous,
                    schedule=lambda delay, fn: queue.append(fn),
                )
                self.assertFalse(events)
                while queue:
                    queue.pop(0)()
                self.assertEqual(events, [110, 2, 130, 0])
                self.assertEqual(ctl.read(10001, ['money'])['entity']['data'], entry(130))

    def test_throttle_and_retry_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            queue, events = [], []
            with LobbyController(tmp_path / 'db', LobbyConfig(tmp_path, max_retries=1)) as ctl:
                with self.assertRaisesRegex(ValueError, 'experimental'):
                    ctl.inject_fault(0, 6)
                ctl.inject_fault(0, 6, experimental=True)
                ctl.inject_fault(0, 2)
                ctl.submit(
                    events.append,
                    0,
                    entitiesGetter=lambda: entry(1),
                    schedule=lambda delay, fn: queue.append((delay, fn)),
                )
                queue.pop(0)[1]()
                self.assertEqual(queue[0][0], 1000)
                with self.assertRaisesRegex(ValueError, 'lobby_retry_budget_exhausted'):
                    queue.pop(0)[1]()
                self.assertEqual([r['code'] for r in events], [6, 2])
                self.assertFalse(ctl.versions(0))

    def test_read_cannot_overtake_retry_or_block_another_uid(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            with LobbyController(tmp_path / 'db') as ctl:
                queue, replies = [], []

                def schedule(delay, fn):
                    queue.append(fn)

                ctl.inject_fault(10001, 2)
                ctl.submit(replies.append, 10001, entitiesGetter=lambda: entry(12), schedule=schedule)
                ctl.submit_read(replies.append, 10001, ['money'], schedule=schedule)
                ctl.submit_read(replies.append, 0, ['money'], schedule=schedule)
                while queue:
                    queue.pop(0)()
                self.assertTrue(replies[0]['code'] == 2 and replies[1] == {'entity': {'data': []}})
                self.assertEqual(replies[2]['code'], 0)
                self.assertEqual(replies[3]['entity']['data'], entry(12))
