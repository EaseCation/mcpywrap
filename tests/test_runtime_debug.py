"""Safaia protocol and session command contracts without a live game."""
import base64
import json
import re
import socket
import struct
import tempfile
import threading
import time
import unittest
from collections import namedtuple
from pathlib import Path
from unittest.mock import patch, Mock
from click.testing import CliRunner

from mcpywrap_core.cli import cli
from mcpywrap_core.mcstudio.hot_reload import reload_code, target_from_file, reload_session
from mcpywrap_core.mcstudio.runtime_debug import SafaiaChannel, RuntimeControlServer, frame, recv_frame, recv_exact, script_request, control_request
from mcpywrap_core.runtime.targets import changed_reload_targets


class RuntimeDebugTests(unittest.TestCase):
    def test_windows_cold_start_does_not_send_code_before_world_ready(self):
        ready = False
        channel = SafaiaChannel(lambda text: None, ready=lambda: ready)
        self.addCleanup(channel.close)
        channel.client = Mock()
        result = channel.execute('print("run only once")')
        self.assertEqual(result['state'], 'unavailable')
        self.assertEqual(result['code'], 'world_not_ready')
        channel.client.sendall.assert_not_called()
        self.assertIsNone(channel.pending)
        ready = True
        # With no result, the normal unknown-result protection still applies.
        result = channel.execute('1+1', timeout=0)
        self.assertEqual(channel.client.sendall.call_count, 1)

    def test_prebound_channel_accepts_only_the_original_pid(self):
        channel = SafaiaChannel(lambda _: None)
        self.addCleanup(channel.close)
        with patch.object(channel.thread, 'start') as listen, patch.object(channel.discovery, 'start') as discover:
            channel.start(123)
            channel.start(123)
            with self.assertRaises(ValueError):
                channel.start(124)
            listen.assert_called_once()
            discover.assert_called_once()

    def test_reply_without_newline_requires_complete_json_and_current_marker(self):
        channel = SafaiaChannel(lambda _: None)
        self.addCleanup(channel.close)
        marker = '__MCPY_RESULT_current__'
        channel.pending = {'marker': marker, 'result': None}
        reply = dict(stdout='', stderr='', value=42, error=None)
        encoded = base64.b64encode(json.dumps(reply).encode()).decode()
        with channel.changed:
            for partial in ('previous' + encoded, marker + encoded[:-4], marker + 'e30='):
                self.assertFalse(channel._consume_reply(partial, marker))
                self.assertIsNone(channel.pending['result'])
            self.assertTrue(channel._consume_reply(marker + encoded, marker))
            self.assertEqual(channel.pending['result'], encoded)

    def test_discovery_queries_only_selected_process(self):
        from mcpywrap_core.mcstudio.runtime_debug import owned_udp_ports, owned_udp_endpoints
        sockets = [Mock(laddr=Mock(ip='127.0.0.1', port=26613)),
                   Mock(laddr=Mock(ip='127.0.0.1', port=19132))]
        with patch('mcpywrap_core.mcstudio.runtime_debug.psutil.Process') as process, \
             patch('mcpywrap_core.mcstudio.runtime_debug.psutil.net_connections') as global_scan:
            process.return_value.net_connections.return_value = sockets
            self.assertEqual(owned_udp_ports(123), {26613})
            self.assertEqual(owned_udp_endpoints(123), {('127.0.0.1', 26613)})
            self.assertTrue(all(call.args == (123,) for call in process.call_args_list))
            global_scan.assert_not_called()

    def test_tcp_fallback_requires_both_endpoints_owned_by_selected_game(self):
        from mcpywrap_core.mcstudio.runtime_debug import owns_tcp_connection
        Address = namedtuple('Address', 'ip port')
        client = Mock()
        client.getpeername.return_value = ('127.0.0.1', 40001)
        client.getsockname.return_value = ('127.0.0.1', 40002)
        candidates = [
            (Address('127.0.0.1', 40001), Address('127.0.0.1', 40002), True),
            (Address('127.0.0.1', 40003), Address('127.0.0.1', 40002), False),
            (Address('127.0.0.1', 40001), Address('127.0.0.1', 40003), False),
            (Address('127.0.0.2', 40001), Address('127.0.0.1', 40002), False),
        ]
        for local, remote, expected in candidates:
            with self.subTest(local=local, remote=remote), \
                    patch('mcpywrap_core.mcstudio.runtime_debug.psutil.Process') as process, \
                    patch('mcpywrap_core.mcstudio.runtime_debug.time.sleep'):
                process.return_value.net_connections.return_value = [Mock(laddr=local, raddr=remote)]
                self.assertEqual(owns_tcp_connection(123, client), expected)
                process.assert_called_once_with(123)

    def test_missing_udp_claim_accepts_only_verified_tcp_peer(self):
        channel = SafaiaChannel(lambda _: None)
        with patch('mcpywrap_core.mcstudio.runtime_debug.owned_udp_ports', return_value={26614}), \
                patch('mcpywrap_core.mcstudio.runtime_debug.owned_udp_endpoints', return_value=set()), \
                patch('mcpywrap_core.mcstudio.runtime_debug.owns_tcp_connection', return_value=True) as owned:
            channel.start(123)
            try:
                with socket.create_connection(('127.0.0.1', channel.port), timeout=2) as client:
                    client.sendall(frame(3, '{"connect_port":null,"name":"game"}'))
                    self.assertEqual(recv_frame(client)[0], 48)
                    self.assertTrue(channel.connected.wait(2))
                    self.assertEqual(owned.call_args.args[0], 123)
            finally:
                channel.close()

    def test_server_reload_cli_routes_selected_side(self):
        with patch('mcpywrap_core.mcstudio.hot_reload.reload_session', return_value={'state':'completed'}) as call:
            result=CliRunner().invoke(cli,['--local','runtime','reload','python','--session','a'*32,
                                          '--module','Demo.server','--side','server','--json'])
        self.assertEqual(result.exit_code,0,result.output)
        self.assertEqual(call.call_args.kwargs['side'],'server')
        bad=CliRunner().invoke(cli,['--local','runtime','reload','ui','--session','a'*32,'--side','server','--json'])
        self.assertNotEqual(bad.exit_code,0)

    def test_reload_transport_preserves_server_side(self):
        with patch('mcpywrap_core.engines.windows.WindowsBackend.deploy'), patch('mcpywrap_core.mcstudio.sessions.read',return_value={'state':'running','mode':'local','game':{'executable':'engine/game.exe'}}), \
             patch('mcpywrap_core.mcstudio.runtime_debug.control_request',return_value={'state':'completed','side':'server','value':{'ok':True}}) as request:
            reload_session('.', 'a'*32, 'python', 'Demo.server', source=b'VALUE=2', side='server')
        self.assertEqual(request.call_args.kwargs['side'],'server')

    def test_wrong_or_missing_execution_side_is_unknown_not_success(self):
        for response in ({'state': 'completed', 'side': 'client'},
                         {'state': 'completed'}, {'state': 'failed', 'side': 'client'}):
            with self.subTest(response=response), patch('mcpywrap_core.engines.windows.WindowsBackend.deploy'), \
                 patch('mcpywrap_core.mcstudio.sessions.read', return_value={'mode': 'local', 'state': 'running'}), \
                 patch('mcpywrap_core.mcstudio.runtime_debug.control_request', return_value=dict(response)) as request:
                result = reload_session('.', 'a'*32, 'python', 'Demo.server', source=b'VALUE=2', side='server')
            self.assertEqual(result['state'], 'unknown')
            self.assertEqual(result['code'], 'reload_side_mismatch')
            self.assertEqual(result['expected_side'], 'server')
            request.assert_called_once()

    def test_legacy_worker_rejected_before_sending_server_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for sides in (None, ['client'], 'server'):
                settings = {'port': 1, 'token': 'test-token'}
                if sides is not None:
                    settings['python_reload_sides'] = sides
                (directory/'control.json').write_text(json.dumps(settings), encoding='utf-8')
                with self.subTest(sides=sides), \
                     patch('mcpywrap_core.mcstudio.sessions.session_path', return_value=directory), \
                     patch('mcpywrap_core.mcstudio.sessions.read', return_value={'state': 'running', 'worker': {'pid': 1}}), \
                     patch('mcpywrap_core.mcstudio.processes.checked_process', return_value=True), \
                     patch('mcpywrap_core.mcstudio.runtime_debug.socket.create_connection') as connect:
                    with self.assertRaisesRegex(ValueError, '未发送执行请求'):
                        control_request('.', 'a'*32, 'reload', kind='python', target='Demo.server',
                                        side='server', source=base64.b64encode(b'VALUE=2').decode())
                    connect.assert_not_called()

    def test_advertised_sides_and_legacy_client_use_real_control_transport(self):
        channel = Mock()
        channel.execute.side_effect = lambda code, side: {'state': 'completed', 'side': side, 'value': {'ok': True}}
        control = RuntimeControlServer(channel, 'test-token')
        control.start()
        self.addCleanup(control.close)
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for advertised, side in ((True, 'client'), (True, 'server'), (False, 'client')):
                settings = {'port': control.server_address[1], 'token': 'test-token'}
                if advertised:
                    settings['python_reload_sides'] = ['client', 'server']
                (directory/'control.json').write_text(json.dumps(settings), encoding='utf-8')
                with self.subTest(advertised=advertised, side=side), \
                     patch('mcpywrap_core.mcstudio.sessions.session_path', return_value=directory), \
                     patch('mcpywrap_core.mcstudio.sessions.read', return_value={'state': 'running', 'worker': {'pid': 1}}), \
                     patch('mcpywrap_core.mcstudio.processes.checked_process', return_value=True):
                    result = control_request('.', 'a'*32, 'reload', kind='python', target='Demo.logic',
                                             side=side, source=base64.b64encode(b'VALUE=2').decode())
                self.assertEqual(result['state'], 'completed')
                self.assertEqual(result['side'], side)
                self.assertEqual(channel.execute.call_args.args[1], side)

    def test_worker_executes_server_reload_in_server_context(self):
        channel=Mock();channel.execute.return_value={'state':'completed'}
        control=RuntimeControlServer(channel,'test-token');control.start()
        try:
            payload=json.dumps({'token':'test-token','action':'reload','kind':'python','target':'Demo.server',
                                'side':'server','source':base64.b64encode(b'VALUE=2').decode('ascii')}).encode()
            with socket.create_connection(control.server_address,timeout=2) as client:
                client.sendall(struct.pack('!I',len(payload))+payload)
                size=struct.unpack('!I',recv_exact(client,4))[0]
                result=json.loads(recv_exact(client,size))
            self.assertEqual(result['state'],'completed')
            self.assertEqual(channel.execute.call_args.args[1],'server')
        finally:control.close()

    def test_runtime_group_is_public_and_old_commands_are_hidden(self):
        runner = CliRunner()
        root_help = runner.invoke(cli, ['--help']).output
        runtime_help = runner.invoke(cli, ['runtime', '--help']).output
        self.assertIn('  runtime ', root_help)
        self.assertNotIn('  py ', root_help)
        self.assertNotIn('  reload ', root_help)
        for name in ('py', 'reload', 'watch'):
            self.assertIn('  '+name+' ', runtime_help)

    def test_runtime_watch_uses_shared_service_and_always_stops(self):
        with patch('mcpywrap_core.mcstudio.hot_reload.SessionWatcher') as watch:
            watch.return_value.thread.is_alive.return_value = False
            result = CliRunner().invoke(cli, ['--local', 'runtime', 'watch', '--session', 'a'*32])
        self.assertEqual(result.exit_code, 0, result.output)
        watch.return_value.start.assert_called_once()
        watch.return_value.stop.assert_called_once()

    def connect(self, channel):
        client = socket.create_connection(('127.0.0.1', channel.port))
        client.settimeout(2)
        client.sendall(frame(3, '{"connect_port":"26613","name":"game"}'))
        kind, payload = recv_frame(client)
        self.assertEqual(kind, 48)
        self.assertEqual(json.loads(payload), {'notify': 'pass'})
        self.assertTrue(channel.connected.wait(2))
        return client

    @staticmethod
    def reply(client, source, value):
        request_id = re.search(r'__MCPY_RESULT_([0-9a-f]{32})__', source).group(1)
        encoded = base64.b64encode(json.dumps({'stdout': 'hello\n', 'stderr': '',
                                               'value': value, 'error': None}).encode('utf-8'))
        marker = ('__MCPY_RESULT_'+request_id+'__').encode('ascii')
        client.sendall(frame(4, b'other log\n'+marker+encoded[:7]))
        client.sendall(frame(4, encoded[7:]+b'\n'))

    def test_handshake_split_result_and_raw_log(self):
        logs = []
        channel = SafaiaChannel(logs.append)
        with patch('mcpywrap_core.mcstudio.runtime_debug.owned_udp_ports', return_value={26613}), \
                patch('mcpywrap_core.mcstudio.runtime_debug.owned_udp_endpoints', return_value=set()):
            channel.start(123)
            client = self.connect(channel)
            def game():
                kind, payload = recv_frame(client)
                self.assertEqual(kind, 22)
                self.reply(client, payload.decode('utf-8'), 42)
            worker = threading.Thread(target=game)
            worker.start()
            result = channel.execute('40 + 2')
            worker.join(2)
            client.close()
            channel.close()
        self.assertEqual(result['state'], 'completed')
        self.assertEqual(result['value'], 42)
        self.assertEqual(result['stdout'], 'hello\n')
        self.assertIn('other log', ''.join(logs))

    def test_timeout_does_not_consume_late_result(self):
        channel = SafaiaChannel(lambda _: None)
        with patch('mcpywrap_core.mcstudio.runtime_debug.owned_udp_ports', return_value={26613}), \
                patch('mcpywrap_core.mcstudio.runtime_debug.owned_udp_endpoints', return_value=set()):
            channel.start(123)
            client = self.connect(channel)
            first = channel.execute('1', timeout=.05)
            with self.assertRaisesRegex(ValueError, '上一请求结果未知'):
                channel.execute('2')
            _, payload = recv_frame(client)
            self.reply(client, payload.decode('utf-8'), 1)
            deadline = time.monotonic() + 2
            while channel.pending is not None and time.monotonic() < deadline:
                time.sleep(.01)
            def game():
                _, second = recv_frame(client)
                self.reply(client, second.decode('utf-8'), 2)
            worker = threading.Thread(target=game)
            worker.start()
            second = channel.execute('2')
            worker.join(2)
            client.close()
            channel.close()
        self.assertEqual(first['state'], 'unknown')
        self.assertEqual(second['value'], 2)

    def test_frame_limits_and_python_wrapper(self):
        with self.assertRaises(ValueError):
            frame(22, b'x' * (1024 * 1024 + 1))
        source = script_request('print("hello")', 'a'*32)
        self.assertIn('except SyntaxError:', source)
        self.assertIn('__MCPY_RESULT_'+'a'*32, source)

    def test_reload_paths_and_engine_probes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pack = root/'resource_pack'
            (pack/'ui').mkdir(parents=True)
            (pack/'manifest.json').write_text('{}')
            target = pack/'ui'/'menu.json'
            target.write_text('{}')
            self.assertEqual(target_from_file(root, 'ui', target), 'menu.json')
            with self.assertRaises(ValueError):
                target_from_file(root, 'shader', target)
        self.assertIn('reload_one_shader', reload_code('shader', 'entity.fragment'))
        self.assertIn('reload_one_material_file', reload_code('material', 'x.material'))
        self.assertIn('_particle_system.load', reload_code('particle', 'x.json'))
        self.assertIn('exec compile(', reload_code('python', 'MyMod.logic', b'VALUE = 1\n'))

    def test_watch_batch_keeps_each_module_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp)/'behavior_pack'
            (pack/'MyMod').mkdir(parents=True)
            (pack/'manifest.json').write_text('{}')
            first = pack/'MyMod'/'first.py'
            second = pack/'MyMod'/'second.py'
            first.write_text('VALUE = 1\n')
            second.write_text('VALUE = 2\n')
            targets = changed_reload_targets(tmp, {str(first), str(second)})
            self.assertEqual(targets[('python', 'MyMod.first')], str(first))
            self.assertEqual(targets[('python', 'MyMod.second')], str(second))


if __name__ == '__main__':
    unittest.main()
