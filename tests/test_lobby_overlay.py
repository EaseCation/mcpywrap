import sys
import tempfile
import types
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from lobby_fixture import world
from mcpywrap_core.api import Core
from mcpywrap_core.checks.python27 import parse
from mcpywrap_core.lobby.config import LobbyConfig
from mcpywrap_core.lobby.contracts import BOOTSTRAP, COMPANION_UUID
from mcpywrap_core.runtime.lobby.bootstrap import Barrier
from mcpywrap_core.runtime.lobby.overlay import stage_runtime


class LobbyOverlayTests(unittest.TestCase):
    def test_barrier_is_sticky_and_ordered(self):
        gate = Barrier('a')
        with self.assertRaisesRegex(RuntimeError, 'lobby_bootstrap_order_violation'):
            gate.ensure_installed('a')
        with self.assertRaisesRegex(RuntimeError, 'failed'):
            gate.install('a', lambda: True)
        with self.assertRaisesRegex(RuntimeError, 'not_intercepted'):
            Barrier('a').install('a', lambda: False)
        with self.assertRaisesRegex(RuntimeError, 'identity'):
            Barrier('a').ensure_installed('other')

    def test_temporary_only_and_real_generated_guard(self):
        for addon in [True, False]:
            with self.subTest(addon=addon), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                tmp_path = Path(directory).resolve()
                bp = world(tmp_path, addon=addon)
                original = b'\xef\xbb\xbf# coding: utf-8\r\n"""doc"""\r\nfrom __future__ import division\r\nstarted=True\r\n'
                (bp / 'modMain.py').write_bytes(original)
                (bp / '__init__.py').touch()
                with stage_runtime(tmp_path) as (stage, normal):
                    self.assertFalse(normal.overlays)
                    self.assertEqual(next(stage.rglob('modMain.py')).read_bytes(), original)
                with stage_runtime(tmp_path, lobby=LobbyConfig(tmp_path)) as (stage, plan):
                    self.assertTrue(plan.source_fingerprint == normal.fingerprint != plan.fingerprint)
                    self.assertEqual(plan.overlays, (COMPANION_UUID,))
                    self.assertEqual(len(plan.entries), 2)
                    companion = stage / 'behavior_packs' / COMPANION_UUID / BOOTSTRAP / '__init__.py'
                    parse(companion.read_text('utf-8'))
                    entry = next(stage.rglob('modMain.py')).read_bytes()
                    self.assertTrue(entry.startswith(original.split(b'started')[0]))
                    module = types.ModuleType(BOOTSTRAP)
                    stack.enter_context(patch.dict(sys.modules, {BOOTSTRAP: module}))
                    exec(companion.read_bytes(), vars(module))
                    business = {}
                    with self.assertRaisesRegex(RuntimeError, 'order_violation'):
                        exec(entry, business)
                    self.assertNotIn('started', business)
                    exec(companion.read_bytes(), vars(module))
                    installed = []
                    for _ in range(2):
                        module.barrier.install(plan.fingerprint, lambda: installed.append(1) is None)
                        exec(entry, business)
                    self.assertTrue(business['started'] and installed == [1])
                self.assertTrue(not stage.exists() and (bp / 'modMain.py').read_bytes() == original)
                with ZipFile(Core().execute('package', tmp_path, target='lobby-map')['artifact']) as z:
                    self.assertFalse(any(BOOTSTRAP.encode() in z.read(p) for p in z.namelist()))

    def test_unproven_entry_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            bp = world(tmp_path)
            for source in (None, b'__import__(name)', b'"doc"; started = True'):
                if source:
                    (bp / 'modMain.py').write_bytes(source)
                with self.assertRaisesRegex(ValueError, 'lobby_bootstrap_unsupported'):
                    with stage_runtime(tmp_path, lobby=LobbyConfig(tmp_path)):
                        self.fail('must fail closed')

    def test_unbundled_runtime_dependency_is_guarded_and_never_shipped(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            from lobby_fixture import pack
            from mcpywrap_core.dependencies import read_project, write_project

            project = tmp_path / 'main'
            bp = world(project)
            (bp / 'modMain.py').write_bytes(b'pass')
            dependency = tmp_path / 'helper/behavior_pack'
            pack(dependency, 'behavior')
            (dependency / 'modMain.py').write_bytes(b'print 1L')
            cfg = read_project(project)
            cfg['tool']['mcpywrap']['local_dependencies'] = [{'path': '../helper', 'unbundled': True}]
            write_project(project, cfg)
            with stage_runtime(project, lobby=LobbyConfig(project)) as (stage, plan):
                self.assertTrue(len(plan.dependencies) == 1 and len(plan.entries) == 2)
                self.assertTrue(all(BOOTSTRAP.encode() in p.read_bytes() for p in stage.rglob('modMain.py')))
            with ZipFile(Core().execute('package', project, target='lobby-map')['artifact']) as z:
                self.assertEqual([z.read(n) for n in z.namelist() if n.endswith('modMain.py')], [b'pass'])
