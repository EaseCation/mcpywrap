import json
import os
from pathlib import Path
import socketserver
import struct
import tempfile
import threading
import unittest
from unittest.mock import patch
import zlib

from click.testing import CliRunner
from mcpywrap_core.cli import cli
from mcpywrap_core.engines.host import EngineError
from mcpywrap_core.mcstudio import screenshot
from mcpywrap_core.mcstudio.image import png_bytes


def png_rows(png):
    position, compressed = 8, bytearray()
    while position < len(png):
        length = struct.unpack('>I', png[position:position+4])[0]
        kind, body = png[position+4:position+8], png[position+8:position+8+length]
        if kind == b'IDAT': compressed.extend(body)
        position += 12 + length
    return zlib.decompress(compressed)


class ImageTests(unittest.TestCase):
    def test_windows_bgra_and_native_bottom_up_rgba_produce_same_colors(self):
        # Top row red/green, bottom row blue/white. Alpha is intentionally discarded.
        bgra = bytes([0,0,255,0, 0,255,0,0, 255,0,0,0, 255,255,255,0])
        rgba = bytes([0,0,255,255, 255,255,255,255, 255,0,0,255, 0,255,0,255])
        windows = png_bytes(2, 2, bgra)
        native = png_bytes(2, 2, rgba, rgba=True, bottom_up=True)
        self.assertEqual(windows, native)
        self.assertEqual(png_rows(native), b'\0\xff\0\0\0\xff\0\0\0\0\xff\xff\xff\xff')

    def test_windows_still_uses_the_existing_capture_path(self):
        with patch.object(screenshot.sessions, 'read', return_value={'backend': 'windows'}), \
             patch('mcpywrap_core.mcstudio.window.operate', return_value={'content': b'png'}) as operate:
            self.assertEqual(screenshot.capture('.', 'session', True), {'content': b'png'})
        operate.assert_called_once_with('.', 'session', 'screenshot', {'background_only': True})


@unittest.skipUnless(os.name == 'posix', 'Native launcher uses Unix sockets')
class NativeScreenshotTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='mcpy-shot-', dir='/tmp')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.metadata = self.root/'Contents/Resources/runtime.json'
        self.metadata.parent.mkdir(parents=True)
        self.metadata.write_text('{"screenshot_protocol":1}')
        self.game = {'pid': 123, 'executable': '/runtime/mcpelauncher-client'}
        self.session = {'backend': 'macos-arm64', 'state': 'running', 'game': self.game,
                        'project': str(self.root), 'launch': {'runtime': str(self.root), 'data': str(self.root)}}
        self.calls = []
        self.behavior = 'normal'
        self.pixels = bytes([0,0,255,255, 255,255,255,255, 255,0,0,255, 0,255,0,255])
        case = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                message = json.loads(self.rfile.readline())
                method, params = message['method'], message['params']
                case.calls.append((method, params))
                if method == 'status':
                    result = {} if case.behavior == 'old-process' else {'screenshot_protocol': 1}
                else:
                    identity, op = params['request_id'], params['op']
                    path = case.root/('screenshot-' + identity + '.rgba')
                    if op == 'release':
                        path.unlink(missing_ok=True)
                        result = {'state': 'released'}
                    elif case.behavior == 'busy':
                        result = {'state': 'failed', 'code': 'busy'}
                    elif case.behavior == 'timeout' or (case.behavior == 'queued' and op == 'capture'):
                        result = {'state': 'queued'}
                    else:
                        if case.behavior == 'symlink':
                            outside = case.root/'outside'; outside.write_bytes(case.pixels)
                            path.symlink_to(outside)
                        else:
                            path.write_bytes(case.pixels if case.behavior != 'short' else b'bad')
                            path.chmod(0o644 if case.behavior == 'public' else 0o600)
                        result = {'protocol': 1, 'request_id': identity, 'state': 'completed',
                                  'width': 2, 'height': 2, 'source_time_ns': 123456}
                        if case.behavior == 'wrong-id': result['request_id'] = 'b'*32
                        if case.behavior == 'oversized': result['width'] = screenshot.MAX_PIXELS
                self.wfile.write(json.dumps({'id': message['id'], 'result': result}).encode()+b'\n')

        self.server = socketserver.UnixStreamServer(str(self.root/'control.sock'), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        def close():
            self.server.shutdown(); self.server.server_close(); self.thread.join()
        self.addCleanup(close)
        metadata = self.root/'python-control.json'
        metadata.write_text(json.dumps({'protocol': 1, 'pid': 123, 'socket': str(self.root/'control.sock')}))
        metadata.chmod(0o600)
        self.read = patch.object(screenshot.sessions, 'read', return_value=self.session).start()
        self.live = patch.object(screenshot, 'checked_process', return_value=True).start()
        self.addCleanup(patch.stopall)

    def capture(self):
        return screenshot.capture(self.root, 'a'*32, True)

    def test_public_cli_generates_png_and_releases_native_pixels(self):
        self.behavior = 'queued'
        output = self.root/'capture.png'
        args = ['--local', '--project', str(self.root), 'screenshot', '--session', 'a'*32,
                '--background-only', '--output', str(output), '--json']
        result = CliRunner().invoke(cli, args)
        self.assertEqual(result.exit_code, 0, result.output)
        data = json.loads(result.stdout)
        self.assertEqual(data['capture'], 'launcher-framebuffer')
        self.assertEqual(data['coordinate_space'], 'game-content')
        self.assertEqual((data['width'], data['height']), (2, 2))
        self.assertFalse(data['capture_fallback'])
        self.assertEqual(output.read_bytes(), png_bytes(2,2,self.pixels,rgba=True,bottom_up=True))
        self.assertFalse(list(self.root.glob('screenshot-*.rgba')))
        self.assertEqual([p['op'] for m,p in self.calls if m=='screenshot'], ['capture','poll','release'])
        calls = len(self.calls)
        self.assertNotEqual(CliRunner().invoke(cli,args).exit_code,0)
        self.assertEqual(len(self.calls),calls)  # Existing output is rejected before requesting a frame.

    def test_old_runtime_and_old_process_never_start_capture(self):
        self.metadata.write_text('{}')
        with self.assertRaises(EngineError) as caught: self.capture()
        self.assertEqual(caught.exception.code, 'capability_missing')
        self.assertEqual(self.calls, [])
        self.metadata.write_text('{"screenshot_protocol":1}')
        self.behavior = 'old-process'
        with self.assertRaises(EngineError) as caught: self.capture()
        self.assertEqual(caught.exception.code, 'capability_missing')
        self.assertEqual([m for m,p in self.calls], ['status'])

    def test_dead_or_foreign_session_is_rejected_before_rpc(self):
        for field, value in [('state','exited'), ('project',str(self.root/'other'))]:
            original = self.session[field]; self.session[field] = value
            with self.assertRaises(EngineError): self.capture()
            self.session[field] = original
        self.live.return_value = False
        with self.assertRaises(EngineError): self.capture()
        self.assertEqual(self.calls, [])

    def test_timeout_and_busy_release_only_the_current_request(self):
        for behavior, code in [('busy','busy'), ('timeout','capture_timeout')]:
            self.behavior = behavior
            with patch.object(screenshot.time, 'monotonic', side_effect=[0,7]), self.assertRaises(EngineError) as caught:
                self.capture()
            self.assertEqual(caught.exception.code, code)
            self.assertEqual(self.calls[-1][1]['op'], 'release')

    def test_untrusted_artifacts_and_mismatched_responses_are_not_published(self):
        for behavior in ('short','public','symlink','wrong-id','oversized'):
            with self.subTest(behavior=behavior):
                self.behavior = behavior
                with self.assertRaises((EngineError,OSError)): self.capture()
                self.assertFalse(list(self.root.glob('screenshot-*.rgba')))
                self.assertEqual(self.calls[-1][1]['op'], 'release')

    def test_macos_recording_requires_the_bundled_helper(self):
        from mcpywrap_core.mcstudio import recordings
        with patch.object(recordings, 'cleanup'), patch.object(recordings.sys, 'platform', 'darwin'), \
             patch('platform.machine', return_value='arm64'), \
             patch('mcpywrap_core.host_assets.asset_directory', return_value=self.root / 'missing'), \
             patch('mcpywrap_core.mcstudio.window.session_game', side_effect=AssertionError('Windows target selection')):
            with self.assertRaises(recordings.RecordingError) as caught:
                recordings.start(self.root, 'a'*32)
        self.assertEqual(caught.exception.code, 'capability_missing')
        self.assertIn('helper is not installed', str(caught.exception))

    def test_host_capabilities_follow_selected_runtime_and_media_helper(self):
        from types import SimpleNamespace
        from mcpywrap_core.remote.service import capabilities
        backend = SimpleNamespace(id='macos-arm64', capabilities=(), managed_install=True,
                                  diagnose=lambda: {'ok': True, 'runtime': str(self.root)})
        unavailable = {'record_available': False, 'frames_available': False, 'reason': 'helper missing'}
        with patch('mcpywrap_core.engines.backend.get_backend', return_value=backend), \
             patch('mcpywrap_core.mcstudio.recordings.inspect_media', return_value=dict(unavailable,
                   record_available=True, frames_available=True)):
            self.assertIn('record', capabilities()['capabilities'])
            self.assertIn('record-frames', capabilities()['capabilities'])
        with patch('mcpywrap_core.engines.backend.get_backend', return_value=backend), \
             patch('mcpywrap_core.mcstudio.recordings.inspect_media', return_value=unavailable):
            info = capabilities()
            self.assertIn('screenshot', info['capabilities'])
            self.assertNotIn('record', info['capabilities'])
            self.assertNotIn('record-frames', info['capabilities'])
            self.assertFalse(info['media']['record_available'])
            self.metadata.write_text('{}')
            self.assertNotIn('screenshot', capabilities()['capabilities'])


if __name__ == '__main__': unittest.main()


class WindowsFramebufferTests(unittest.TestCase):
    def setUp(self):
        from mcpywrap_core.mcstudio.window import BackgroundCaptureUnavailable
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name)
        self.folder = self.project / 'mcpy_screenshots'
        self.folder.mkdir()
        (self.folder / 'old.png').write_bytes(b'prior capture')
        self.data = dict(state='running', backend='windows', game={'pid': 123})
        self.mock('sessions.read').return_value = self.data
        self.mock('screenshot.checked_process').return_value = True
        self.mock('mcs.get_mcs_game_engine_data_path').return_value = self.project
        self.operate = self.mock('window.operate')
        self.operate.side_effect = BackgroundCaptureUnavailable('WGC unavailable')
        self.request = self.mock('runtime_debug.control_request')

    def mock(self, path):
        mock = patch('mcpywrap_core.mcstudio.' + path)
        self.addCleanup(mock.stop)
        return mock.start()

    def take_picture(self, project, session, action, **options):
        self.assertEqual((project, session, action), (self.project, 's', 'execute'))
        self.assertEqual(options['side'], 'client')
        self.assertIn("'mcpy_screenshots'", options['code'])
        (self.folder / 'frame.jpg').write_bytes(b'new frame')
        return {'state': 'completed'}

    def test_fallback_reads_session_frame_and_cleans_only_new_images(self):
        self.request.side_effect = self.take_picture
        pixels = b'\x00\x00\xff\xff'
        decode = self.mock('screenshot._decode_windows_image_bgra')
        decode.return_value = (1, 1, pixels)
        for backend in (None, 'default', 'auto'):
            with self.subTest(backend=backend):
                data = screenshot.capture(self.project, 's', True, backend)
                self.assertEqual(data['capture'], 'engine-framebuffer')
                self.assertTrue(data['capture_fallback'])
                self.assertEqual(data['capture_fallback_reason'], 'WGC unavailable')
                self.assertEqual(data['coordinate_space'], 'game-content')
                self.assertEqual(data['content'], png_bytes(1, 1, pixels))
                decode.assert_called_with(self.folder / 'frame.jpg')
                self.assertFalse((self.folder / 'frame.jpg').exists())
                self.assertEqual((self.folder / 'old.png').read_bytes(), b'prior capture')

    def test_explicit_backend_never_falls_back(self):
        for backend in ('gl', 'wgc'):
            with self.subTest(backend=backend), self.assertRaisesRegex(ValueError, 'WGC unavailable'):
                screenshot.capture(self.project, 's', True, backend)
        self.request.assert_not_called()

    def test_stopped_session_and_unready_world(self):
        self.data['state'] = 'exited'
        with self.assertRaises(EngineError) as exc:
            screenshot.capture(self.project, 's')
        self.assertEqual(exc.exception.code, 'session_unavailable')
        self.request.assert_not_called()
        self.data['state'] = 'running'
        self.request.return_value = dict(state='unavailable', code='world_not_ready', error='尚未就绪')
        with self.assertRaises(EngineError) as exc:
            screenshot.capture(self.project, 's')
        self.assertEqual(exc.exception.code, 'world_not_ready')

    def test_decode_failure_cleans_up(self):
        self.request.side_effect = self.take_picture
        self.mock('screenshot._decode_windows_image_bgra').side_effect = EngineError('bad image', 'invalid_capture')
        with self.assertRaisesRegex(EngineError, 'bad image'):
            screenshot.capture(self.project, 's')
        self.assertFalse((self.folder / 'frame.jpg').exists())

    @unittest.skipUnless(os.name == 'nt', '需要 Windows GDI+')
    def test_native_decoder_round_trip_releases_file(self):
        pixels = b'\x00\x00\xff\xff\xff\x00\x00\xff'
        path = self.folder / 'pixels.png'
        path.write_bytes(png_bytes(1, 2, pixels))
        self.assertEqual(screenshot._decode_windows_image_bgra(path), (1, 2, pixels))
        path.unlink()
