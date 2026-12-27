import inspect
import json
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from click.testing import CliRunner
from lobby_fixture import pack, world
from mcpywrap_core.api import Core
from mcpywrap_core.cli import cli
from mcpywrap_core.delivery.lobby_map import compact_json
from mcpywrap_core.dependencies import read_project, write_project
from mcpywrap_core.lobby.contracts import COMPANION_UUID


def package(root):
    return Path(Core().execute('package', root, target='lobby-map')['artifact'])


class PackageLobbyMapTests(unittest.TestCase):
    def test_archive_and_cli_parity(self):
        for addon in [True, False]:
            with self.subTest(addon=addon), tempfile.TemporaryDirectory() as directory:
                tmp_path = Path(directory).resolve()
                bp = world(tmp_path, addon=addon)
                (bp / 'extra').touch()
                raw = b'{ "k" : " x y ", "x": 1.200, "large": 11111111111111111111 }\n'
                (bp / 'compact.json').write_bytes(raw)
                (bp / 'empty').mkdir()
                path = package(tmp_path)
                self.assertEqual(path.name, 'example-map-0.1.0.zip')
                self.assertTrue(Core().execute('check', tmp_path, artifact=str(path))['ok'])
                with ZipFile(path) as z:
                    files = {p: z.read(p) for p in z.namelist()}
                    self.assertTrue(
                        {
                            'level.dat',
                            'db/LOCK',
                            'behavior_packs/',
                            'resource_packs/',
                            'world_behavior_packs.json',
                            'levelname.txt',
                            'world_resource_packs.json',
                        }
                        <= set(files)
                    )
                    self.assertTrue(all(i.compress_type == ZIP_STORED for i in z.infolist() if not i.file_size))
                    self.assertTrue(any(p.endswith('/empty/') for p in files))
                    self.assertIn((bp / 'manifest.json').read_bytes(), files.values())
                    compact = next(b for p, b in files.items() if p.endswith('/compact.json'))
                    self.assertTrue(len(compact) < len(raw) and json.loads(compact) == json.loads(raw))
                    self.assertIn(b'1.200', compact)
                options = {'mix_stderr': False} if 'mix_stderr' in inspect.signature(CliRunner).parameters else {}
                cli_result = CliRunner(**options).invoke(
                    cli, ['--local', '--project', str(tmp_path), 'package', '--target', 'lobby-map', '--json']
                )
                self.assertEqual(cli_result.exit_code, 0, cli_result.output)
                with ZipFile(json.loads(cli_result.stdout)['artifact']) as z:
                    self.assertEqual(files, {p: z.read(p) for p in z.namelist()})

    def test_keep_ambiguous_json(self):
        for raw in [
            b'{"foo":1, "foo":2}',
            b'{"x":NaN }',
            b'// comment\n{ }',
            b'\xef\xbb\xbf{ }',
        ]:
            with self.subTest(raw=raw):
                self.assertEqual(compact_json(raw), raw)

    def test_final_size(self):
        for size, level in [(17999, None), (18000, 'warning'), (20479, 'warning'), (20480, 'error')]:
            with self.subTest(size=size, level=level), tempfile.TemporaryDirectory() as directory:
                tmp_path = Path(directory).resolve()
                bp = world(tmp_path)
                (bp / 'client/a.py').write_bytes(b'#' * size)
                result = Core().request(
                    dict(
                        core_api=1, operation='package', project=str(tmp_path), options={'target': 'lobby-map'}
                    )
                )
                report = result['result']['check'] if result['ok'] else result['details']
                self.assertEqual([f['severity'] for f in report['findings']], [level] if level else [])

    def test_header_can_push_file_over_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            bp = world(tmp_path)
            path = bp / 'client/a.py'
            path.write_bytes('#中文'.encode() + b' ' * 20463)
            with self.assertRaisesRegex(ValueError, '20494'):
                package(tmp_path)
            self.assertEqual(path.stat().st_size, 20470)

    def test_leak_and_atomicity(self):
        for name, payload in [
            ('probe_1.py', b''),
            ('tests/x.json', b'{}'),
            ('dev/a', b''),
            ('state.sqlite3', b''),
            ('mcpy_lobby_bootstrap/a.py', b''),
            ('client/a.py', b'import mcpy_lobby_bootstrap'),
            ('example.json', COMPANION_UUID.encode()),
        ]:
            with self.subTest(name=name, payload=payload), tempfile.TemporaryDirectory() as directory:
                tmp_path = Path(directory).resolve()
                bp = world(tmp_path)
                path = package(tmp_path)
                old = path.read_bytes()
                (bp / name).parent.mkdir(exist_ok=True)
                (bp / name).write_bytes(payload)
                with self.assertRaises(ValueError) as exc:
                    package(tmp_path)
                if 'bootstrap' in name or b'bootstrap' in payload or COMPANION_UUID.encode() in payload:
                    self.assertEqual(exc.exception.code, 'release_contains_runtime_overlay')
                else:
                    self.assertTrue(
                        any(
                            f['code'] == 'release_contains_dev_files' for f in exc.exception.details['findings']
                        )
                    )
                self.assertEqual(path.read_bytes(), old)

    def test_final_hook_rechecked(self):
        for filename, content in [('probe_bad.py', 'pass'), ('bad.py', 'import os')]:
            with self.subTest(filename=filename, content=content), tempfile.TemporaryDirectory() as directory:
                tmp_path = Path(directory).resolve()
                world(tmp_path)
                old = package(tmp_path).read_bytes()
                cfg = read_project(tmp_path)
                cfg['tool']['mcpywrap'].update(
                    scripts={'emit': {'python': 'emit.py'}}, hooks={'before_archive': ['emit']}
                )
                write_project(tmp_path, cfg)
                (tmp_path / 'emit.py').write_text(
                    'import os\nfrom pathlib import Path\n'
                    f"(Path(os.environ['MCPY_PACKAGE_ROOT'])/'behavior_packs/demo/{filename}').write_text({content!r})\n"
                )
                with self.assertRaisesRegex(ValueError, filename):
                    package(tmp_path)
                self.assertEqual((tmp_path / 'dist/example-map-0.1.0.zip').read_bytes(), old)

    def test_check_existing_archive_and_unbundled(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            world(tmp_path)
            cfg = read_project(tmp_path)
            cfg['tool']['mcpywrap']['local_dependencies'] = [{'path': 'missing', 'unbundled': True}]
            write_project(tmp_path, cfg)
            path = package(tmp_path)
            with ZipFile(path, 'a', compression=ZIP_DEFLATED) as z:
                z.writestr('db/zero', b'')
                z.writestr('behavior_packs/demo/CLIENT/a.PY', b'pass')
                z.writestr('../probe_x.py', b'pass')
                z.writestr('behavior_packs/demo/mcpy_lobby_bootstrap.py', b'pass')
            result = Core().execute('check', tmp_path, artifact=str(path))
            self.assertTrue(not result['ok'] and result['code'] == 'release_contains_runtime_overlay')
            self.assertTrue({'MCPY-PACK-002', 'MCPY-PACK-004'} <= {f['rule'] for f in result['findings']})

    def test_changed_database_blocks_replace(self):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            tmp_path = Path(directory).resolve()
            from mcpywrap_core.builders.MapPack import MapPack

            world(tmp_path)
            path = package(tmp_path)
            old = path.read_bytes()
            original = MapPack.copy_level_data_to

            def change_database(self, target):
                original(self, target)
                (tmp_path / 'db/new.log').write_bytes(b'changed')

            stack.enter_context(patch.object(MapPack, 'copy_level_data_to', change_database))
            with self.assertRaisesRegex(ValueError, '输入发生变化'):
                package(tmp_path)
            self.assertEqual(path.read_bytes(), old)

    def test_injected_zip_entry_blocks_replace(self):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            tmp_path = Path(directory).resolve()
            world(tmp_path)
            path = package(tmp_path)
            old = path.read_bytes()
            write = ZipFile.write

            def inject(self, file, arcname, *args, **kwargs):
                if arcname == 'level.dat':
                    self.writestr('probe_bad.py', b'import mcpy_lobby_bootstrap')
                write(self, file, arcname, *args, **kwargs)

            stack.enter_context(patch.object(ZipFile, 'write', inject))
            with self.assertRaises(ValueError) as exc:
                package(tmp_path)
            self.assertEqual(exc.exception.code, 'release_contains_runtime_overlay')
            self.assertEqual(path.read_bytes(), old)

    def test_dependency_and_world_order(self):
        for merge in [True, False]:
            with self.subTest(merge=merge), tempfile.TemporaryDirectory() as directory:
                tmp_path = Path(directory).resolve()
                root = tmp_path / 'main'
                world(root)
                other = tmp_path / 'common'
                pack(other / 'behavior_pack', 'behavior')
                (other / 'behavior_pack/support.py').write_bytes(b'import json')
                cfg = read_project(root)
                cfg['tool']['mcpywrap']['local_dependencies'] = ['../common']
                write_project(root, cfg)
                path = Core().execute('package', root, target='lobby-map', merge=merge)['artifact']
                with ZipFile(path) as z:
                    refs = json.loads(z.read('world_behavior_packs.json'))
                    self.assertEqual(len(refs), 1 if merge else 2)
                    self.assertEqual(
                        refs[0]['pack_id'],
                        json.loads((root / 'world_behavior_packs.json').read_bytes())[0]['pack_id'],
                    )
                    self.assertTrue(any(n.endswith('/support.py') for n in z.namelist()))
