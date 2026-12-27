import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from lobby_fixture import world
from mcpywrap_core.api import Core
from mcpywrap_core.lobby.contracts import BOOTSTRAP, COMPANION_UUID
from mcpywrap_core.runtime import storage
from mcpywrap_core.runtime.deployment import Deployment, inventory
from mcpywrap_core.runtime.lobby.bridge import LobbyBridge
from mcpywrap_core.runtime.lobby.controller import LobbyController
from mcpywrap_core.runtime.lobby.plan import resolve


class LobbyRecoveryTests(unittest.TestCase):
    def test_STORE_10_11_receipt_and_epoch_after_reopen(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            path = tmp_path / 'state.sqlite3'
            with LobbyController(path) as db:
                order = db.create_order(10001, 'sku', request_id='buy')
                data = [dict(key='k', value=1)]
                result = db.write(10001, data, order_id=order, request_id='ship')
                epoch = db.epoch
            with LobbyController(path) as db:
                self.assertTrue(db.epoch > epoch)
                self.assertEqual(db.receipt('ship')['result'], result)
                self.assertEqual(db.write(10001, data, order_id=order, request_id='ship'), result)
                self.assertEqual(db.versions(10001)['k'], 1)
                with self.assertRaisesRegex(ValueError, 'identity'):
                    db.write(10001, data, epoch=epoch)
            with LobbyController(path, reset=True) as db:
                self.assertTrue(not db.versions(10001) and not db.receipt('ship') and db.epoch > epoch)

    def test_temporary_deployment_original_preimage_and_release(self):
        for addon in [True, False]:
            for crash in [True, False]:
                with self.subTest(addon=addon, crash=crash), tempfile.TemporaryDirectory() as directory:
                    tmp_path = Path(directory).resolve()
                    bp = world(tmp_path, addon=addon)
                    (bp / 'modMain.py').write_bytes(b'pass')
                    deploy = Deployment(tmp_path)
                    deploy.prepare()
                    deploy.commit()
                    baseline = inventory(deploy.target)
                    deploy.prepare(session='host', lobby=dict(epoch=1, companion=COMPANION_UUID, room={}))
                    self.assertNotEqual(deploy.record['source_fingerprint'], deploy.record['fingerprint'])
                    self.assertTrue(
                        (deploy.target / 'behavior_packs' / COMPANION_UUID / BOOTSTRAP / 'modMain.py').exists()
                    )
                    self.assertEqual((bp / 'modMain.py').read_bytes(), b'pass')
                    for target in ('default', 'lobby-map'):
                        outcome = Core().execute('package', tmp_path, target=target)
                        with ZipFile(outcome['artifact']) as z:
                            self.assertTrue(
                                all(BOOTSTRAP.encode() not in z.read(name) for name in z.namelist())
                            )
                    if crash:
                        deploy.journal['owner'] = None
                        deploy._save_journal()
                        Deployment(tmp_path).recover()
                    else:
                        deploy.commit()
                        self.assertEqual(storage.read(deploy.journal_path)['phase'], 'lobby_active')
                        deploy.rollback(confirmed_exit=True)
                    self.assertTrue(inventory(deploy.target) == baseline and not deploy.journal_path.exists())
                    self.assertFalse(list((tmp_path / '.runtime/transactions').rglob(BOOTSTRAP)))

    def test_single_writer_locked_before_bootstrap_and_reset(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            world(tmp_path, addon=True)
            recipe, _ = resolve(tmp_path, 1)
            with LobbyBridge(tmp_path, 'a', recipe, '3.10') as bridge:
                self.assertEqual(bridge.call('status', {})['lobby']['bootstrap'], 'pending')
                self.assertIs(bridge.call('buy', dict(uid=10001, cmd='foo'))['ok'], False)
                with self.assertRaises(ValueError) as busy:
                    with LobbyBridge(tmp_path, 'b', dict(recipe, reset=True), '3.10'):
                        self.fail('active writer must prevent reset')
                self.assertEqual(busy.exception.code, 'busy')

    def test_default_release_rejects_pasted_guard_and_preserves_zip(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            bp = world(tmp_path, addon=True)
            project = Core()
            old = project.execute('package', tmp_path)
            archive = Path(old['artifact'])
            previous = archive.read_bytes()
            (bp / 'modMain.py').write_text('from mcpy_lobby_bootstrap import ensure_installed')
            with self.assertRaisesRegex(ValueError, 'release_contains_runtime_overlay'):
                project.execute('package', tmp_path)
            self.assertEqual(archive.read_bytes(), previous)
