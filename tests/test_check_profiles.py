import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from click.testing import CliRunner
from lobby_fixture import world
from mcpywrap_core.api import Core
from mcpywrap_core.cli import cli
from mcpywrap_core.dependencies import read_project, write_project


class CheckProfilesTests(unittest.TestCase):
    def test_cli_json_read_only(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            bp = world(tmp_path)
            (bp / 'client/a.py').write_bytes(b'#' * 92419)
            (tmp_path / 'probe_foo.py').touch()
            cfg = read_project(tmp_path)
            cfg['tool']['mcpywrap'].update(scripts={'a': {'python': 'bad.py'}}, hooks={'before_package': ['a']})
            write_project(tmp_path, cfg)
            before = {p: p.stat().st_mtime_ns for p in tmp_path.rglob('*')}
            result = CliRunner().invoke(
                cli,
                [
                    '--local',
                    '--project',
                    str(tmp_path),
                    '--non-interactive',
                    'check',
                    '--target',
                    'lobby-map',
                    '--sdk',
                    '3.10',
                    '--json',
                ],
            )
            data = json.loads(result.stdout)
            self.assertTrue(result.exit_code == 1 and not data['ok'])
            self.assertTrue(data['rules_version'] and data['sdk_version'] == '3.10')
            self.assertEqual(data['summary']['errors'], 1)
            self.assertEqual(
                {f['path'].split('/')[-1] for f in data['findings']}, {'LOCK', 'probe_foo.py', 'a.py'}
            )
            self.assertEqual(data['findings'][0]['size_bytes'], 92419)
            self.assertEqual(before, {p: p.stat().st_mtime_ns for p in tmp_path.rglob('*')})

    def test_lean_host_both_operations(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            world(tmp_path)
            code = """
import sys, importlib.abc
class Guard(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'psutil','watchdog','rich','PySide6','jsonschema','sqlite3','pylint'}:
            raise AssertionError(fullname)
sys.meta_path.insert(0, Guard())
from mcpywrap_core.api import Core
from mcpywrap_core.host import HostServices
core = Core(HostServices(python_executable=None, allow_processes=False))
assert core.execute('check', sys.argv[1], sdk='3.10')['ok']
assert core.execute('package', sys.argv[1], target='lobby-map')['check']['ok']
"""
            subprocess.run([sys.executable, '-c', code, str(tmp_path)], check=True)

    def test_bad_options(self):
        for method, params in [
            ('package', {'merge': 1}),
            ('check', {'sdk': 3.10}),
            ('package', {'target': 'x'}),
            ('check', {'unknown': True}),
        ]:
            with self.subTest(method=method, params=params), tempfile.TemporaryDirectory() as directory:
                tmp_path = Path(directory).resolve()
                core = Core()
                self.assertIn('check', core.describe()['operations'])
                self.assertFalse(
                    core.request(dict(core_api=1, operation=method, project=str(tmp_path), options=params))[
                        'ok'
                    ]
                )

    def test_map_references(self):
        for change in ['missing', 'duplicate', 'bad_version', 'dependency', 'missing_ref', 'stale']:
            with self.subTest(change=change), tempfile.TemporaryDirectory() as directory:
                tmp_path = Path(directory).resolve()
                bp = world(tmp_path)
                self.assertTrue(Core().execute('check', tmp_path)['ok'])
                path = bp / 'manifest.json'
                manifest = json.loads(path.read_bytes())
                refs = tmp_path / 'world_behavior_packs.json'
                if change == 'missing':
                    path.unlink()
                elif change == 'duplicate':
                    manifest['modules'][0]['uuid'] = manifest['header']['uuid']
                elif change == 'bad_version':
                    manifest['modules'][0]['version'] = [True, 0, 0]
                elif change == 'dependency':
                    manifest['dependencies'] = [{'uuid': manifest['header']['uuid'], 'version': [2, 2, 2]}]
                elif change == 'missing_ref':
                    refs.unlink()
                else:
                    refs.write_text('[]')
                if path.exists():
                    path.write_text(json.dumps(manifest))
                data = Core().execute('check', tmp_path)
                self.assertTrue(any(f['platform_code'] == 42 for f in data['findings']) and not data['ok'])
