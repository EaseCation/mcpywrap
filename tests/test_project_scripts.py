"""Real command execution and lifecycle boundaries in isolated projects."""
import json
import inspect
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from click.testing import CliRunner
from mcpywrap_core.cli import cli
from mcpywrap_core.dependencies import read_project, write_project
from mcpywrap_core.project_scripts import ScriptError, before, configuration, operation
from test_runtime_deployment import fixture


class ScriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = fixture(Path(self.tmp.name), '中文 project').resolve()
        (self.project/'tools').mkdir()
        self.configure("from pathlib import Path\nPath('behavior_pack/result.json').write_text('{\"ok\":true}')\n")

    def configure(self, code, **options):
        (self.project/'tools/generate.py').write_text(code, encoding='utf-8')
        config = read_project(self.project)
        config['tool']['mcpywrap'].update(target_dir='build', scripts={'assets': {'python': 'tools/generate.py', **options}},
            hooks={event:['assets'] for event in ('before_build','before_package','before_run')})
        write_project(self.project, config)

    def invoke(self, *args):
        # Click 8.1 (Python 3.9) otherwise merges stderr into result.stdout.
        options = {'mix_stderr': False} if 'mix_stderr' in inspect.signature(CliRunner).parameters else {}
        return CliRunner(**options).invoke(cli, ['--project', str(self.project), *args])

    def test_manual_project_cwd_arguments_and_remote_are_local(self):
        self.configure("import sys,json,os\nfrom pathlib import Path\nPath('args.json').write_text(json.dumps([os.getcwd(),sys.argv[1:]]))\n")
        result = self.invoke('--remote', 'http://127.0.0.1:1', 'script', 'run', '--json', 'assets', '--', '--json', '--help', 'a b', '$(literal)')
        self.assertEqual(result.exit_code, 0, result.output)
        data = json.loads(result.stdout)
        self.assertTrue(data['ok'])
        cwd, args = json.loads((self.project/'args.json').read_text())
        self.assertEqual(Path(cwd), self.project.resolve())
        self.assertEqual(args, ['--json','--help','a b','$(literal)'])

    def test_child_json_flag_does_not_enable_parent_json(self):
        result = self.invoke('script','run','assets','--','--json')
        self.assertEqual(result.exit_code,0,result.output)
        self.assertFalse(result.stdout.startswith('{'))

    def test_list_is_read_only(self):
        result=self.invoke('script','list','--json')
        self.assertEqual(result.exit_code,0,result.output)
        self.assertEqual(json.loads(result.stdout)['scripts'][0]['name'],'assets')
        self.assertFalse((self.project/'.mcpy').exists())

    def test_logs_and_large_output_do_not_corrupt_json(self):
        self.configure("import sys\nprint('中文'*50000)\nprint('error-channel',file=sys.stderr)\n")
        result=self.invoke('script','run','assets','--json')
        self.assertEqual(result.exit_code,0,result.output[-1000:])
        data=json.loads(result.stdout)
        log=Path(data['scripts'][0]['script_log']).read_text(encoding='utf-8')
        self.assertIn('中文'*100,log)
        self.assertIn('error-channel',log)

    def test_core_run_prepares_before_assembly_without_build_hooks(self):
        from mcpywrap_core.api import Core
        self.configure("import os\nfrom pathlib import Path\nassert os.environ['MCPY_EVENT'] == 'before_run'\np=Path('count');p.write_text(p.read_text()+'x' if p.exists() else 'x')\nPath('behavior_pack/run_generated.py').write_text('READY = True')\n")
        result=Core().execute('prepare_run',self.project)
        self.assertEqual((self.project/'count').read_text(),'x')
        self.assertEqual((Path(result['output'])/'behavior_pack/run_generated.py').read_text(),'READY = True')
        self.assertEqual(result['source_packs']['behavior'],'behavior_pack')

    def test_package_runs_only_its_hook_once_and_consumes_result(self):
        self.configure("from pathlib import Path\np=Path('count');p.write_text(p.read_text()+'x' if p.exists() else 'x')\nPath('behavior_pack/generated.json').write_text('{\"fresh\":true}')\n")
        result=self.invoke('package','--json')
        self.assertEqual(result.exit_code,0,result.output)
        self.assertEqual((self.project/'count').read_text(),'x')
        import zipfile
        with zipfile.ZipFile(json.loads(result.stdout)['artifact']) as z:
            self.assertEqual(z.read('中文 project_bp/generated.json'),b'{"fresh":true}')
            self.assertFalse(any('tools/' in n for n in z.namelist()))

    def test_archive_hook_changes_only_release_copy_and_keeps_previous_zip_on_failure(self):
        import zipfile
        unused = self.project/'behavior_pack/unused.py'
        unused.write_text('unused = True')
        self.configure("import os\nfrom pathlib import Path\np=Path(os.environ['MCPY_PACKAGE_ROOT'])\nnext(p.rglob('unused.py')).unlink()\n")
        config = read_project(self.project)
        config['tool']['mcpywrap']['hooks'] = {'before_archive': ['assets']}
        write_project(self.project, config)
        result = self.invoke('package', '--json')
        self.assertEqual(result.exit_code, 0, result.output)
        artifact = Path(json.loads(result.stdout)['artifact'])
        original = artifact.read_bytes()
        self.assertTrue(unused.exists())
        with zipfile.ZipFile(artifact) as archive:
            self.assertFalse(any(n.endswith('/unused.py') for n in archive.namelist()))
        (self.project/'tools/generate.py').write_text(
            "import os\nfrom pathlib import Path\np=next(Path(os.environ['MCPY_PACKAGE_ROOT']).rglob('manifest.json'))\np.write_bytes(p.read_bytes()+b' ')\n")
        result = self.invoke('package', '--json')
        self.assertNotEqual(result.exit_code, 0, result.output)
        self.assertEqual(artifact.read_bytes(), original)
        self.assertTrue(unused.exists())

    def test_skill_generator_example_builds_and_preserves_output_on_invalid_input(self):
        import re
        import zipfile
        guide = Path(__file__).resolve().parents[1]/'skills/mcpywrap/references/script-example.md'
        text = guide.read_text(encoding='utf-8')
        self.configure(re.search(r'```python\s*\n(.*?)\n```', text, re.S).group(1))
        inputs = self.project/'data'
        inputs.mkdir()
        csv = inputs/'items.csv'
        csv.write_text(re.search(r'```csv\s*\n(.*?)\n```', text, re.S).group(1), encoding='utf-8')
        result = self.invoke('package', '--json')
        self.assertEqual(result.exit_code, 0, result.output)
        artifact = Path(json.loads(result.stdout)['artifact'])
        with zipfile.ZipFile(artifact) as archive:
            self.assertEqual(json.loads(archive.read('中文 project_bp/MyMod/generated/items.json')),
                             {'apple': 5, 'stone': 2})
        previous = artifact.read_bytes()
        generated = self.project/'behavior_pack/MyMod/generated/items.json'
        generated_before = generated.read_bytes()
        csv.write_text('id,value\napple,5\napple,9\n', encoding='utf-8')
        result = self.invoke('package', '--json')
        self.assertNotEqual(result.exit_code, 0)
        self.assertEqual(json.loads(result.stdout)['code'], 'script_failed')
        self.assertEqual(artifact.read_bytes(), previous)
        self.assertEqual(generated.read_bytes(), generated_before)

    def test_failure_preserves_previous_zip_and_structured_error(self):
        first=self.invoke('package','--json')
        self.assertEqual(first.exit_code,0,first.output)
        artifact=Path(json.loads(first.stdout)['artifact']);old=artifact.read_bytes()
        self.configure("raise SystemExit(7)\n")
        result=self.invoke('package','--json');data=json.loads(result.stdout)
        self.assertEqual(result.exit_code,1)
        self.assertEqual(data['code'],'script_failed')
        self.assertEqual(data['script_exit_code'],7)
        self.assertEqual(old,artifact.read_bytes())

    def test_build_hook_precedes_builder(self):
        result=self.invoke('build','--json')
        self.assertEqual(result.exit_code,0,result.output)
        self.assertTrue((self.project/'build/behavior_pack/result.json').exists())

    def test_map_package_hook_preserves_world_and_rejects_pack_identity_changes(self):
        import zipfile
        for kind in ('behavior', 'resource'):
            container = self.project/(kind + '_packs')
            container.mkdir()
            (self.project/(kind + '_pack')).rename(container/'main')
        (self.project/'level.dat').write_bytes(b'original world')
        (self.project/'db').mkdir()
        (self.project/'db/world.data').write_bytes(b'original database')
        self.configure("from pathlib import Path\nPath('behavior_packs/main/generated.json').write_text('{\"map\":true}')\n")
        config = read_project(self.project)
        config['tool']['mcpywrap']['project_type'] = 'map'
        write_project(self.project, config)
        for options in ((), ('--merge',)):
            result = self.invoke('package', *options, '--json')
            self.assertEqual(result.exit_code, 0, result.output)
            artifact = Path(json.loads(result.stdout)['artifact'])
            with zipfile.ZipFile(artifact) as archive:
                self.assertEqual(json.loads(archive.read('behavior_packs/main/generated.json')), {'map': True})
                self.assertEqual(archive.read('level.dat'), b'original world')
                self.assertEqual(archive.read('db/world.data'), b'original database')
        previous = artifact.read_bytes()
        self.configure("from pathlib import Path\np=Path('behavior_packs/main/manifest.json')\np.write_bytes(p.read_bytes()+b' ')\n")
        result = self.invoke('package', '--json')
        self.assertEqual(json.loads(result.stdout)['code'], 'script_config_changed')
        self.assertEqual(artifact.read_bytes(), previous)
        self.assertEqual((self.project/'db/world.data').read_bytes(), b'original database')

    def test_invalid_target_does_not_execute_script(self):
        config=read_project(self.project);config['tool']['mcpywrap']['target_dir']='.mcpy/runtime/assembled';write_project(self.project,config)
        result=self.invoke('build','--json')
        self.assertNotEqual(result.exit_code,0)
        self.assertFalse((self.project/'behavior_pack/result.json').exists())

    def test_configuration_change_blocks_consumption(self):
        self.configure("from pathlib import Path\np=Path('pyproject.toml');p.write_text(p.read_text(encoding='utf-8')+'\\n# changed\\n', encoding='utf-8')\n")
        result=self.invoke('build','--json')
        self.assertEqual(json.loads(result.stdout)['code'],'script_config_changed')
        self.assertFalse((self.project/'build').exists())

    def test_timeout_and_cancellation(self):
        self.configure('import time\ntime.sleep(60)\n',timeout=.2)
        with self.assertRaises(ScriptError) as caught:
            with operation(self.project,task='assets'): pass
        self.assertEqual(caught.exception.code,'script_timeout')
        self.configure('import time\ntime.sleep(60)\n')
        deadline=time.monotonic()+.3
        with self.assertRaises(ScriptError) as caught:
            with operation(self.project,task='assets',cancel=lambda:time.monotonic()>deadline): pass
        self.assertEqual(caught.exception.code,'script_cancelled')

    def test_recursive_write_command_is_rejected(self):
        root=str(Path(__file__).resolve().parents[1])
        self.configure("import sys\nsys.path.insert(0,%r)\nfrom mcpywrap_core.cli import cli\ncli.main(['build','--json'])\n" % root)
        result=self.invoke('script','run','assets','--json')
        self.assertNotEqual(result.exit_code,0)
        log=Path(json.loads(result.stdout)['script_log']).read_text(encoding='utf-8')
        self.assertIn('script_recursion',log)

    def test_nonzero_stops_remaining_hooks(self):
        self.configure('raise SystemExit(7)\n')
        config=read_project(self.project);settings=config['tool']['mcpywrap']
        settings['scripts']['later']={'cmd':[sys.executable,'-c',"from pathlib import Path;Path('later').touch()"]}
        settings['hooks']['before_build']=['assets','later'];write_project(self.project,config)
        result=self.invoke('build','--json')
        self.assertNotEqual(result.exit_code,0)
        self.assertFalse((self.project/'later').exists())

    def test_human_failure_reports_log_path(self):
        self.configure('raise SystemExit(7)\n')
        result = self.invoke('script', 'run', 'assets')
        active = json.loads((self.project/'.mcpy/scripts/active.json').read_text(encoding='utf-8'))
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn(active['log_path'], result.stderr)

    def test_removed_hooks_after_start_reservation_are_rejected(self):
        from unittest.mock import Mock
        from mcpywrap_core.project_scripts import snapshot_digest, startup_hooks
        data = {'project': str(self.project), 'script_config_digest': snapshot_digest(self.project)}
        config = read_project(self.project)
        del config['tool']['mcpywrap']['scripts']
        del config['tool']['mcpywrap']['hooks']
        write_project(self.project, config)
        with self.assertRaises(ScriptError) as caught:
            startup_hooks(data, Mock())
        self.assertEqual(caught.exception.code, 'script_config_changed')

    def test_adding_hooks_after_start_reservation_does_not_execute_them(self):
        from mcpywrap_core.mcstudio import sessions
        from mcpywrap_core.project_scripts import startup_hooks
        from unittest.mock import Mock
        config = read_project(self.project)
        del config['tool']['mcpywrap']['scripts']
        del config['tool']['mcpywrap']['hooks']
        write_project(self.project, config)
        with patch.object(sessions.subprocess, 'Popen'), patch.object(sessions, 'wait_started',
                side_effect=lambda project, sid, *args: sessions.read(project, sid)):
            data = sessions.start(self.project)
        self.configure("from pathlib import Path\nPath('unexpected').touch()\n")
        with self.assertRaises(ScriptError) as caught:
            startup_hooks(data, Mock())
        self.assertEqual(caught.exception.code, 'script_config_changed')
        self.assertFalse((self.project/'unexpected').exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows job membership')
    def test_fast_exit_cannot_hide_background_child(self):
        self.configure("import subprocess,sys\nfrom pathlib import Path\np=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'])\nPath('child.pid').write_text(str(p.pid))\n")
        with self.assertRaises(ScriptError) as caught:
            with operation(self.project, task='assets'):
                self.fail('background task was reported as successful')
        self.assertEqual(caught.exception.code, 'script_background_process')
        self.assert_process_ended(int((self.project/'child.pid').read_text()))

    @unittest.skipUnless(os.name == 'nt', 'Windows job membership')
    def test_worker_rejects_descendant_that_exits_parent_before_first_observation(self):
        import io
        from types import SimpleNamespace
        from mcpywrap_core import _script_worker as worker
        marker = self.project/'unobserved-child.pid'
        script = ("import subprocess,sys\nfrom pathlib import Path\n"
                  "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'])\n"
                  "Path(%r).write_text(str(p.pid))\n" % str(marker))
        result = self.project/'worker-result.json'
        spec = dict(command=[sys.executable, '-c', script], timeout=15,
                    result=str(result), cancel=str(self.project/'cancel'),
                    parent=worker.identity(os.getpid()), started_at=time.time())
        # Force the real parent to finish before process-tree enumeration, so
        # this race is covered even on hosts where periodic sampling catches it.
        def late_observation(process, known):
            process.wait(timeout=10)
            return []
        with patch.object(worker.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(spec).encode()))), \
                patch.object(worker, 'members', side_effect=late_observation):
            worker.main()
        data = json.loads(result.read_text(encoding='utf-8'))
        self.assertEqual(data['code'], 'script_background_process', data)
        self.assertEqual(data['state'], 'failed')
        self.assert_process_ended(int(marker.read_text()))

    @unittest.skipUnless(os.name == 'nt', 'Windows job membership')
    def test_job_does_not_count_exited_or_unrelated_processes(self):
        from mcpywrap_core import _script_worker as worker
        job = worker.WindowsJob()
        self.addCleanup(job.close)
        child = subprocess.Popen([sys.executable, '-c', 'pass'],
                                 creationflags=subprocess.CREATE_NO_WINDOW | 0x00000004)
        self.addCleanup(lambda: child.kill() if child.poll() is None else None)
        job.assign(child)
        child.wait(timeout=10)
        # The exited child's handle is still open. The current test runner is
        # alive but belongs to no such job: neither is an active descendant.
        with patch.object(job, 'process_ids', return_value=[child.pid, os.getpid()]):
            self.assertEqual(job.active_count(), 0)

    @unittest.skipUnless(os.name == 'nt', 'Windows job ownership')
    def test_job_ownership_ignores_stale_process_tree_observations(self):
        import io
        from types import SimpleNamespace
        from mcpywrap_core import _script_worker as worker
        unrelated = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(60)'])
        result = self.project/'worker-stale-tree.json'
        spec = dict(command=[sys.executable, '-c', 'pass'], timeout=15,
                    result=str(result), cancel=str(self.project/'cancel'),
                    parent=worker.identity(os.getpid()), started_at=time.time())
        try:
            with patch.object(worker.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(json.dumps(spec).encode()))), \
                    patch.object(worker, 'members', return_value=[worker.identity(unrelated.pid)]):
                worker.main()
            data = json.loads(result.read_text(encoding='utf-8'))
            self.assertEqual(data['state'], 'completed', data)
            self.assertIsNone(unrelated.poll(), '无关进程不能因过期 PID 树观察被结束')
        finally:
            unrelated.terminate()
            unrelated.wait(timeout=10)

    def test_low_level_builder_and_refresh_do_not_execute_hooks(self):
        from mcpywrap_core.runtime.deployment import Deployment
        d=Deployment(self.project)
        with d.lock(): d.prepare();d.commit()
        self.assertFalse((self.project/'behavior_pack/result.json').exists())

    def test_lock_covers_consumption_and_no_change_can_reuse_deployment(self):
        from mcpywrap_core.runtime.deployment import Deployment
        ids=[]
        for _ in range(2):
            with before(self.project,'before_run'):
                d=Deployment(self.project)
                with d.lock(): d.prepare();d.commit()
                ids.append(d.record['id'])
                with self.assertRaises(ValueError):
                    with operation(self.project,task='assets'): pass
        self.assertEqual(ids[0],ids[1])

    def test_hook_generation_cannot_replace_a_deployment_with_other_readers(self):
        from mcpywrap_core.runtime.deployment import Deployment, inventory
        from mcpywrap_core.engines.host import EngineError
        deployment = Deployment(self.project)
        with deployment.lock():
            deployment.prepare()
            deployment.commit()
        previous = inventory(deployment.target)
        previous_record = deployment.record_path.read_bytes()
        with before(self.project, 'before_run'):
            with patch('mcpywrap_core.runtime.deployment.readers', return_value=[{'session': 'a'*32}]):
                with deployment.lock(), self.assertRaises(EngineError) as caught:
                    deployment.prepare()
        self.assertEqual(caught.exception.code, 'deployment_in_use')
        self.assertTrue((self.project/'behavior_pack/result.json').exists())
        self.assertEqual(inventory(deployment.target), previous)
        self.assertEqual(deployment.record_path.read_bytes(), previous_record)

    def test_only_root_hooks_run_and_removed_dependency_files_disappear(self):
        from mcpywrap_core.runtime.deployment import Deployment
        dependency = fixture(Path(self.tmp.name), 'dependency')
        (dependency/'behavior_pack/dependency.json').write_text('{}', encoding='utf-8')
        child = read_project(dependency)
        child['tool']['mcpywrap'].update(scripts={'forbidden': {'cmd': [sys.executable, '-c',
            "from pathlib import Path; Path('dependency-hook-ran').touch()"]}},
            hooks={'before_run': ['forbidden']})
        write_project(dependency, child)
        record_paths = []
        for dependencies in ([], ['../dependency'], []):
            config = read_project(self.project)
            config['tool']['mcpywrap']['local_dependencies'] = dependencies
            write_project(self.project, config)
            with before(self.project, 'before_run'):
                deployment = Deployment(self.project)
                with deployment.lock():
                    deployment.prepare()
                    deployment.commit()
            record_paths.append(deployment.record['path'])
            self.assertEqual((deployment.target/'behavior_pack/dependency.json').exists(), bool(dependencies))
            self.assertTrue((deployment.target/'behavior_pack/result.json').exists())
            self.assertFalse((dependency/'dependency-hook-ran').exists())
            self.assertFalse((self.project/'dependency-hook-ran').exists())
        self.assertEqual(len(set(record_paths)), 1)

    def test_invalid_schema_does_not_execute(self):
        for changes in ({'timeout':True},{'cmd':['echo']},{'env':{'MCPY_EVENT':'bad'}},{'python':'../escape.py'}):
            self.configure('raise AssertionError("ran")\n')
            config=read_project(self.project);config['tool']['mcpywrap']['scripts']['assets'].update(changes);write_project(self.project,config)
            with self.assertRaises(ScriptError): configuration(self.project)

    def test_dev_only_runs_initial_hook(self):
        self.configure("from pathlib import Path\np=Path('count');p.write_text(p.read_text()+'x' if p.exists() else 'x')\n")
        from types import SimpleNamespace
        from unittest.mock import Mock
        with patch('mcpywrap_core.commands.dev_cmd.ProjectWatcher') as watcher, patch('mcpywrap_core.commands.dev_cmd.time', SimpleNamespace(sleep=Mock(side_effect=KeyboardInterrupt))):
            watcher.return_value.setup_from_config.return_value = 0
            result = self.invoke('dev')
        self.assertEqual(result.exit_code, 130, result.output)
        from mcpywrap_core.builders.project_builder import AddonProjectBuilder
        self.assertTrue(AddonProjectBuilder(self.project, self.project/'build').build()[0])
        self.assertEqual((self.project/'count').read_text(), 'x')

    def test_native_startup_generates_before_deployment_and_failure_never_launches(self):
        from mcpywrap_core.runtime.native import launch_world
        from mcpywrap_core.runtime.storage import write
        from mcpywrap_core.mcstudio.sessions import session_path
        sid = 'a'*32
        directory = self.project/'.runtime/native'
        data = dict(project=str(self.project), session=sid, level_id='world', state='starting',
                    mode='local', game=None, worker=None, config_path=str(directory/'world.cppconfig'),
                    launch={'data': str(directory/'data'), 'engine_version': 'test',
                            'prepare_world': {'supports_config': True}})
        write(session_path(self.project,sid)/'session.json',data)
        def launcher(plan):
            self.assertTrue((directory/'assembled/behavior_pack/result.json').is_file())
            raise RuntimeError('mock launch reached')
        with self.assertRaisesRegex(RuntimeError,'mock launch reached'):
            launch_world(data, launcher)
        data.update(state='failed', phase='preparing')
        write(session_path(self.project,sid)/'session.json',data)
        self.configure('raise SystemExit(7)\n')
        with patch('mcpywrap_core.runtime.native.Deployment.prepare') as prepare:
            with self.assertRaises(ScriptError):
                launch_world(data, lambda _: self.fail('failure launched game'))
        prepare.assert_not_called()

    def test_windows_startup_uses_same_script_service(self):
        from types import SimpleNamespace
        from mcpywrap_core.runtime.windows import launch
        from mcpywrap_core.runtime.storage import write
        from mcpywrap_core.mcstudio.sessions import session_path
        sid='b'*32
        data=dict(project=str(self.project),session=sid,state='starting',mode='local',
                  level_id='world',game=None,worker=None,config_path=str(self.project/'.runtime/world.cppconfig'),
                  launch={'engine':dict(executable='game',version='test',engine_dir='engine',download_dir='download',source='test')})
        write(session_path(self.project,sid)/'session.json',data)
        def open_game(*args,**kwargs):
            self.assertTrue((self.project/'.mcpy/runtime/assembled/behavior_pack/result.json').is_file())
            raise RuntimeError('mock launch reached')
        with patch('mcpywrap_core.runtime.windows.instances.world_path',return_value=self.project/'.test-world'), \
             patch('mcpywrap_core.runtime.windows.require_resources'), \
             patch('mcpywrap_core.mcstudio.mcs.get_mcs_game_engine_netease_data_path',return_value=str(self.project/'.test-global')), \
             patch('mcpywrap_core.mcstudio.game.open_game',side_effect=open_game):
            with self.assertRaisesRegex(RuntimeError,'mock launch reached'):
                launch(data,SimpleNamespace(port=12345))

    def test_timeout_reclaims_descendant(self):
        # This case needs a real descendant before expiry. The independent .2s
        # timeout test covers expiry during interpreter startup; .7s here could
        # correctly time out before child.pid existed on a busy Windows host.
        self.configure("import subprocess,sys,time\nfrom pathlib import Path\np=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'])\nPath('child.pid').write_text(str(p.pid))\ntime.sleep(60)\n",timeout=5)
        with self.assertRaises(ScriptError) as caught:
            with operation(self.project,task='assets'): pass
        self.assertEqual(caught.exception.code,'script_timeout')
        self.assert_process_ended(int((self.project/'child.pid').read_text()))

    def assert_process_ended(self,pid):
        import psutil
        try:
            self.assertEqual(psutil.Process(pid).status(),psutil.STATUS_ZOMBIE)
        except psutil.NoSuchProcess:
            pass

    def test_calling_process_killed_supervisor_reclaims_child(self):
        self.configure("import os,time\nfrom pathlib import Path\nPath('child.pid').write_text(str(os.getpid()))\ntime.sleep(60)\n")
        code="import os,sys\nfrom mcpywrap_core.project_scripts import operation\nprint(os.getpid(), flush=True)\nwith operation(sys.argv[1],task='assets'): pass\n"
        env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]),PYTHONDONTWRITEBYTECODE='1')
        import psutil
        p = subprocess.Popen([sys.executable, '-c', code, str(self.project)], env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.addCleanup(p.stdout.close)
        self.addCleanup(lambda: p.kill() if p.poll() is None else None)
        # 终止实际调用者，避免只结束 Windows 虚拟环境的转发进程。
        pid = int(p.stdout.readline())
        caller = p
        if pid != p.pid:
            child = psutil.Process(pid)
            self.assertEqual(child.ppid(), p.pid)
            caller = child
        deadline=time.monotonic()+8
        while not (self.project/'child.pid').exists() and time.monotonic()<deadline:
            time.sleep(.05)
        self.assertTrue((self.project/'child.pid').exists())
        caller.kill()
        p.wait(timeout=5)
        active=json.loads((self.project/'.mcpy/scripts/active.json').read_text(encoding='utf-8'))
        deadline=time.monotonic()+8
        state={}
        while time.monotonic()<deadline:
            state=json.loads(Path(active['state_path']).read_text(encoding='utf-8'))
            if state.get('finished_at'): break
            time.sleep(.05)
        self.assertEqual(state['state'],'cancelled',state)
        self.assert_process_ended(int((self.project/'child.pid').read_text()))
        # Publishing a terminal record precedes closing stdout and exiting.
        # Confirm the supervisor has released its log before removing the fixture.
        from mcpywrap_core.mcstudio.processes import observed_process
        supervisor = observed_process(state['supervisor'])
        if supervisor:
            supervisor.wait(timeout=max(.01, deadline-time.monotonic()))

    def test_real_cli_has_exactly_one_json_object(self):
        self.configure("import sys\nprint('child stdout');print('child stderr',file=sys.stderr)\n")
        env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]),PYTHONDONTWRITEBYTECODE='1')
        result=subprocess.run([sys.executable,'-m','mcpywrap_core','--project',str(self.project),'script','run','--json','assets','--','--help'],
                              env=env,capture_output=True,text=True,timeout=15)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertTrue(json.loads(result.stdout)['ok'])
        self.assertIn('child stdout',result.stderr)
        self.assertIn('child stderr',result.stderr)


if __name__=='__main__':unittest.main()
