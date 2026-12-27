import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from mcpywrap_core.lobby.contracts import ORDER_FIELDS
from mcpywrap_core.runtime.lobby.controller import LobbyController


class LobbyOrdersTests(unittest.TestCase):
    def test_order_and_receipt_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            db = tmp_path / 'db'
            data = [{'key': 'money', 'value': 100}]
            with LobbyController(db) as ctl:
                order = ctl.create_order(10001, 'test', request_id='buy')
                self.assertEqual(order, ctl.create_order(10001, 'test', request_id='buy'))
                with self.assertRaisesRegex(ValueError, 'request_id_conflict'):
                    ctl.create_order(10001, 'other', request_id='buy')
                (row,) = ctl.orders(10001)['entity']['orders']
                self.assertTrue(
                    tuple(row) == ORDER_FIELDS and row['product_count'] == 1 and row['cmd'] == 'test'
                )
                self.assertIs(ctl.receipt('missing'), None)
                with self.assertRaises(ValueError):
                    ctl.write(10001, data, order_id=order, epoch=0)
                result = ctl.write(10001, data, order_id=order, request_id='ship')
                self.assertEqual(result['code'], 0)
            with LobbyController(db) as ctl:
                self.assertEqual(ctl.receipt('ship')['result'], result)
                self.assertEqual(ctl.write(10001, data, order_id=order, request_id='ship'), result)
                self.assertEqual(ctl.write(10001, data, order_id=order)['code'], 5)
                self.assertEqual(ctl.orders(10001)['entity']['orders'], [])
                self.assertEqual(ctl.versions(10001), {'money': 1})

    def test_failure_never_delivers_or_retries(self):
        for code in [None, 5]:
            with self.subTest(code=code), tempfile.TemporaryDirectory() as directory:
                tmp_path = Path(directory).resolve()
                queue, replies = [], []
                with LobbyController(tmp_path / 'db') as ctl:
                    order = ctl.create_order(10001, 'test')
                    ctl.inject_fault(10001, code)
                    ctl.submit(replies.append, 10001, orderId=order, schedule=lambda ms, fn: queue.append(fn))
                    queue.pop(0)()
                    self.assertTrue(
                        not queue and (replies[0] is None if code is None else replies[0]['code'] == 5)
                    )
                    self.assertEqual(ctl.orders(10001)['entity']['orders'][0]['order_id'], order)
                    self.assertFalse(ctl.versions(10001))

    def test_rollback_after_storage_change(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            with LobbyController(tmp_path / 'db') as ctl:
                order = ctl.create_order(10001, 'test')
                ctl.db.execute(
                    "CREATE TRIGGER interrupt BEFORE UPDATE ON orders BEGIN SELECT RAISE(ABORT,'fail'); END"
                )
                with self.assertRaises(sqlite3.IntegrityError):
                    ctl.write(10001, [{'key': 'x', 'value': 1}], order_id=order, request_id='bad')
                self.assertTrue(not ctl.versions(10001) and not ctl.revision and ctl.receipt('bad') is None)
                self.assertEqual(ctl.orders(10001)['entity']['orders'][0]['order_id'], order)

    def test_committed_survives_abrupt_exit(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            path = tmp_path / 'db'
            subprocess.run(
                [
                    sys.executable,
                    '-c',
                    """
import sys, os
from mcpywrap_core.runtime.lobby.controller import LobbyController
ctl = LobbyController(sys.argv[1])
ctl.create_order(10001, 'sample', request_id='created')
os._exit(0)
""",
                    str(path),
                ],
                check=True,
            )
            with LobbyController(path) as ctl:
                self.assertEqual(
                    ctl.orders(10001)['entity']['orders'][0]['order_id'], ctl.receipt('created')['result']
                )
