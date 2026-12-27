import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from lobby_sim_fixture import Harness, room
from mcpywrap_core.runtime.lobby.controller import value_size
from mcpywrap_core.runtime.lobby.transport import CAPACITY, Pipe, script


class LobbyTransportTests(unittest.TestCase):
    def test_fragmented_oversize_payload_and_no_expression_injection(self):
        left, right = Pipe(22), Pipe(22)
        body = dict(attack="'\\n__import__('x')", value='汉' * 270000)
        left.send(body)
        pieces = 0
        while left.outgoing:
            code = script('server', dict(frame=left.frame()))
            self.assertTrue(len(code.encode()) < 32768 and '__import__' not in code)
            result = right.receive(left.frame())
            left.advance()
            pieces += 1
        self.assertTrue(result == body and pieces > 10)

    def test_frame_integrity(self):
        for index, error in [
            (0, 'identity'),
            (1, 'identity'),
            (2, 'sequence'),
            (3, 'sequence'),
            (4, 'sequence'),
            (5, 'corrupt'),
        ]:
            with self.subTest(index=index, error=error):
                pipe = Pipe(1)
                pipe.send({'n': 1})
                frame = pipe.frame()
                frame[index] += 1
                with self.assertRaisesRegex(ValueError, error):
                    Pipe(1).receive(frame)

    def test_backpressure_and_turn_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            with room(tmp_path) as service:
                h = Harness(service)
                for _ in range(CAPACITY):
                    h.http.LobbyGetStorage(lambda x: None, 11, ['k'])
                with self.assertRaisesRegex(RuntimeError, 'busy'):
                    h.http.QueryLobbyUserItem(lambda x: None, 22)
                h.tick()
                self.assertEqual(len(h.game.queue), CAPACITY - 1)

    def test_STORE_01_02_03_04_missing_global_fifo_and_independent_users(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            with room(tmp_path) as service:
                h, out = Harness(service), []
                h.http.LobbyGetStorage(out.append, 11, ['k'])
                h.http.LobbySetStorageAndUserItem(
                    out.append, 11, entitiesGetter=lambda: [dict(key='k', value=45)]
                )
                h.http.LobbyGetStorage(out.append, 11, ['k'])
                h.http.LobbyGetStorage(out.append, 22, ['k'])
                h.http.LobbyGetStorage(out.append, 0, ['k'])
                self.assertFalse(out)
                h.drain()
                self.assertTrue(out[0] == out[-1] == out[-2] == {'entity': {'data': []}})
                self.assertTrue(out[1]['code'] == 0 and out[2]['entity'] == {'data': [dict(key='k', value=45)]})

    def test_STORE_05_conflict_latest_callback_then_recompute(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            with room(tmp_path) as service:
                h = Harness(service)
                values = [100]
                service.db.write(11, [dict(key='k', value=100)])
                h.http.LobbyGetStorage(lambda _: None, 11, ['k'])
                h.drain()
                service.db.write(11, [dict(key='k', value=120)])

                def getter():
                    values.append(values[-1] + 10)
                    return [dict(key='k', value=values[-1])]

                def callback(result):
                    values.extend([result['code'], result['entity']['data'][0]['value']])

                h.http.LobbySetStorageAndUserItem(callback=callback, uid=11, entitiesGetter=getter)
                h.drain()
                self.assertEqual(values, [100, 110, 2, 120, 130, 0, 130])

    def test_STORE_06_07_08_09_write_faults_rollback_and_delay(self):
        for mode, expected in [('none', None), ('code5', 5), ('code6', 6)]:
            with self.subTest(mode=mode, expected=expected), \
                 tempfile.TemporaryDirectory() as directory, \
                 ExitStack() as stack:
                tmp_path = Path(directory).resolve()
                with room(tmp_path) as service:
                    h, out, clock = Harness(service), [], [10]
                    stack.enter_context(patch('mcpywrap_core.runtime.lobby.game.time.time', lambda: clock[0]))
                    order = service.db.create_order(11, 'foo')
                    opts = dict(uid=11, mode=mode, operation='storage.set', count=1)
                    if expected == 6:
                        with self.assertRaisesRegex(ValueError, 'experimental'):
                            service.command('fault', opts)
                    service.command('fault', dict(opts, experimental=True))
                    h.http.LobbySetStorageAndUserItem(out.append, 11, order, lambda: [dict(key='p', value=1)])
                    h.tick()
                    h.tick()
                    self.assertTrue(out[0] is None if expected is None else out[0]['code'] == expected)
                    self.assertTrue(service.db.status()['pending_orders'] and not service.db.versions(11))
                    if expected == 6:
                        h.tick()
                        self.assertTrue(len(out) == 1 and not service.db.versions(11))
                        clock[0] += 1
                        h.drain()
                        self.assertTrue(out[-1]['code'] == 0 and not service.db.status()['pending_orders'])
                    else:
                        self.assertFalse(h.game.queue)

    def test_STORE_12_13_14_15_unicode_limits_and_large_roundtrip(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            with room(tmp_path) as service:
                h, out = Harness(service), []
                for value in (-(2**63), 2**63 - 1):
                    self.assertEqual(
                        service.db.write(11, [dict(key='rank', value=value)])['entity']['data'][0]['value'],
                        value,
                    )
                self.assertEqual(value_size('汉'), dict(serialized_chars=3, utf8_bytes=5))
                with self.assertRaisesRegex(ValueError, 'JSON'):
                    value_size(b'bytes')
                with self.assertRaisesRegex(ValueError, '64'):
                    service.db.write(11, [dict(key='a' * 65, value=1)])
                data = [dict(key='a' * 64, value='汉' * 45000)]
                h.http.LobbySetStorageAndUserItem(out.append, 11, entitiesGetter=lambda: data)
                h.drain()
                self.assertEqual(out[0]['entity']['data'], data)

    def test_config_reread_runs_through_game_callback(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            with room(tmp_path) as service:
                h = Harness(service)
                service.command('config', dict(value={'discount': 12}, reread=True))
                self.assertIs(h.tick(reread=True)['config_read'], None)
                self.assertEqual(h.tick()['config_read']['read']['entity']['data'][0]['value']['discount'], 12)
