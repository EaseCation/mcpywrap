"""Tests for opt-in Windows OpenGL in-process screenshot capture and routing."""
import hashlib
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import zlib

from click.testing import CliRunner
from mcpywrap_core.cli import cli
from mcpywrap_core.engines.host import EngineError
from mcpywrap_core.mcstudio import gl_capture, screenshot, window
from mcpywrap_core.mcstudio.image import png_bytes


def _png_rows(png):
    pos, compressed = 8, bytearray()
    while pos < len(png):
        length = struct.unpack('>I', png[pos:pos + 4])[0]
        kind, body = png[pos + 4:pos + 8], png[pos + 8:pos + 8 + length]
        if kind == b'IDAT':
            compressed.extend(body)
        pos += 12 + length
    return zlib.decompress(compressed)


class GLScanlineEncodingUtilityTest(unittest.TestCase):
    def test_encode_png_scanlines_matches_independent_png_bytes(self):
        # 2x2: top row red/green, bottom row blue/white
        bgra = bytes([
            0, 0, 255, 255, 0, 255, 0, 255,
            255, 0, 0, 255, 255, 255, 255, 255,
        ])
        expected_png = png_bytes(2, 2, bgra)
        scanlines = bytes([
            0, 255, 0, 0, 0, 255, 0,
            0, 0, 0, 255, 255, 255, 255,
        ])
        actual_png = gl_capture.encode_png_scanlines(2, 2, scanlines)
        self.assertEqual(actual_png[:8], b'\x89PNG\r\n\x1a\n')
        self.assertEqual(_png_rows(actual_png), _png_rows(expected_png))

    def test_encode_png_scanlines_rejects_mismatched_length(self):
        with self.assertRaises(gl_capture.GLCaptureUnavailable):
            gl_capture.encode_png_scanlines(2, 2, b'\x00' * 10)


class GLCaptureHelperVerificationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='mcpy-gl-helper-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.dll = self.root / 'mcpy-gl-capture.dll'
        self.injector = self.root / 'mcpy-gl-injector.exe'
        self.dll.write_bytes(b'MZ-fake-dll')
        self.injector.write_bytes(b'MZ-fake-injector')
        self.manifest = self.root / 'manifest.json'
        self._write_manifest()

    def _write_manifest(self, **overrides):
        data = {
            'gl_capture_protocol': 1,
            'architecture': 'x64',
            'dll_sha256': hashlib.sha256(self.dll.read_bytes()).hexdigest(),
            'injector_sha256': hashlib.sha256(self.injector.read_bytes()).hexdigest(),
        }
        data.update(overrides)
        self.manifest.write_text(json.dumps(data), encoding='utf-8')

    def test_helper_paths_validates_hashes_and_rejects_tampering(self):
        with patch.object(gl_capture.os, 'name', 'nt'), \
             patch('mcpywrap_core.host_assets.asset_directory', return_value=self.root):
            dll, inj = gl_capture.helper_paths()
            self.assertEqual((dll, inj), (self.dll, self.injector))

            # Tamper DLL
            self.dll.write_bytes(b'MZ-tampered')
            with self.assertRaisesRegex(gl_capture.GLCaptureUnavailable, 'DLL 完整性校验失败'):
                gl_capture.helper_paths()
            self.dll.write_bytes(b'MZ-fake-dll')

            # Tamper injector
            self.injector.write_bytes(b'MZ-tampered')
            with self.assertRaisesRegex(gl_capture.GLCaptureUnavailable, '注入器完整性校验失败'):
                gl_capture.helper_paths()
            self.injector.write_bytes(b'MZ-fake-injector')

            # Protocol mismatch
            self._write_manifest(gl_capture_protocol=2)
            with self.assertRaisesRegex(gl_capture.GLCaptureUnavailable, '协议或架构不匹配'):
                gl_capture.helper_paths()

    def test_helper_paths_rejects_non_windows_host(self):
        with patch.object(gl_capture.os, 'name', 'posix'):
            with self.assertRaisesRegex(gl_capture.GLCaptureUnavailable, '仅支持 Windows'):
                gl_capture.helper_paths()


class GLCaptureRoutingAndFallbackTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='mcpy-gl-route-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.fake_game = {'pid': 4242, 'created_at': 1000.0, 'executable': 'C:/Games/Minecraft.Windows.exe'}

    def test_default_backend_never_invokes_gl_capture(self):
        fake_win = MagicMock()
        fake_win.screenshot_background.return_value = (b'\x89PNG\r\n\x1a\nwgc', 800, 600)
        fake_win.details.return_value = {'pid': 4242, 'window': 1, 'window_title': 'Minecraft'}
        with patch('mcpywrap_core.mcstudio.sessions.read', return_value={'backend': 'windows', 'background': False}), \
             patch.object(window, 'session_game', return_value=self.fake_game), \
             patch.object(window, 'GameWindow', return_value=fake_win), \
             patch.object(gl_capture, 'capture_frame', side_effect=AssertionError('default must not inject GL')):
            result = screenshot.capture(self.root, 'a' * 32, background_only=True)
        self.assertEqual(result['capture'], 'background-window')
        self.assertEqual((result['width'], result['height']), (800, 600))

    def test_gl_backend_bypasses_game_window_and_lock_screen_desktop_check(self):
        fake_png = png_bytes(2, 2, bytes([0, 0, 255, 255] * 4))
        gl_meta = {'capture': 'opengl-framebuffer', 'capture_fallback': False,
                   'coordinate_space': 'game-content', 'frame': 12, 'gl_source': 'gdi32full',
                   'session_locked': True}
        with patch('mcpywrap_core.mcstudio.sessions.read', return_value={'backend': 'windows', 'background': True}), \
             patch.object(window, 'session_game', return_value=self.fake_game), \
             patch.object(window, 'GameWindow', side_effect=AssertionError('gl backend must not require GameWindow')), \
             patch.object(gl_capture, 'capture_frame', return_value=(fake_png, 2, 2, gl_meta)):
            result = screenshot.capture(self.root, 'a' * 32, background_only=True, capture_backend='gl')
        self.assertEqual(result['capture'], 'opengl-framebuffer')
        self.assertTrue(result['session_locked'])
        self.assertEqual(result['pid'], 4242)
        self.assertEqual(result['content'], fake_png)

    def test_gl_backend_failure_does_not_fall_back_to_wgc_or_foreground(self):
        with patch('mcpywrap_core.mcstudio.sessions.read', return_value={'backend': 'windows', 'background': False}), \
             patch.object(window, 'session_game', return_value=self.fake_game), \
             patch.object(window, 'GameWindow', side_effect=AssertionError('explicit gl must not fall back')), \
             patch.object(gl_capture, 'capture_frame', side_effect=gl_capture.GLCaptureUnavailable('blank frame')):
            with self.assertRaisesRegex(ValueError, 'OpenGL 进程内截图不可用'):
                screenshot.capture(self.root, 'a' * 32, background_only=False, capture_backend='gl')

    def test_auto_backend_falls_back_to_wgc_unlocked_but_refuses_when_locked(self):
        fake_win = MagicMock()
        fake_win.screenshot_background.return_value = (b'\x89PNG\r\n\x1a\nwgc', 1280, 720)
        fake_win.details.return_value = {'pid': 4242, 'window': 1, 'window_title': 'Minecraft'}

        # Unlocked: falls back cleanly to WGC and reports gl_fallback_reason
        with patch('mcpywrap_core.mcstudio.sessions.read', return_value={'backend': 'windows', 'background': True}), \
             patch.object(window, 'session_game', return_value=self.fake_game), \
             patch.object(window, 'GameWindow', return_value=fake_win), \
             patch.object(window, 'desktop_state', return_value={'available': True, 'reason': None}), \
             patch.object(gl_capture, 'is_session_locked', return_value=False), \
             patch.object(gl_capture, 'capture_frame', side_effect=gl_capture.GLCaptureUnavailable('missing dll')):
            result = screenshot.capture(self.root, 'a' * 32, background_only=True, capture_backend='auto')
        self.assertEqual(result['capture'], 'background-window')
        self.assertEqual(result['gl_fallback_reason'], 'missing dll')

        # Locked: never attempts WGC/GameWindow, fails fast with clear message
        with patch('mcpywrap_core.mcstudio.sessions.read', return_value={'backend': 'windows', 'background': True}), \
             patch.object(window, 'session_game', return_value=self.fake_game), \
             patch.object(window, 'GameWindow', side_effect=AssertionError('must not invoke GameWindow while locked')), \
             patch.object(gl_capture, 'is_session_locked', return_value=True), \
             patch.object(gl_capture, 'capture_frame', side_effect=gl_capture.GLCaptureUnavailable('timeout')):
            with self.assertRaisesRegex(ValueError, '无法回退 WGC'):
                screenshot.capture(self.root, 'a' * 32, background_only=True, capture_backend='auto')

    def test_macos_rejects_windows_only_capture_backends(self):
        with patch.object(screenshot.sessions, 'read', return_value={'backend': 'macos-arm64'}):
            for backend in ('gl', 'wgc'):
                with self.assertRaises(EngineError) as caught:
                    screenshot.capture(self.root, 'a' * 32, capture_backend=backend)
                self.assertEqual(caught.exception.code, 'unsupported_feature')

    def test_cli_passes_capture_backend_and_writes_png(self):
        fake_png = png_bytes(2, 2, bytes([0, 0, 255, 255] * 4))
        output = self.root / 'gl-cli.png'
        with patch('mcpywrap_core.mcstudio.screenshot.capture', return_value={
            'session': 'a' * 32, 'pid': 4242, 'width': 2, 'height': 2,
            'capture': 'opengl-framebuffer', 'capture_fallback': False, 'content': fake_png,
        }) as mocked_capture:
            res = CliRunner().invoke(cli, [
                '--local', '--project', str(self.root), 'screenshot',
                '--session', 'a' * 32, '--capture-backend', 'gl', '--output', str(output), '--json',
            ])
        self.assertEqual(res.exit_code, 0, res.output)
        mocked_capture.assert_called_once_with(self.root.resolve(), 'a' * 32, False, capture_backend='gl')
        self.assertEqual(output.read_bytes(), fake_png)

    def test_invalid_capture_backend_rejected_by_window_operate(self):
        with patch('mcpywrap_core.mcstudio.sessions.read', return_value={'backend': 'windows'}):
            with self.assertRaisesRegex(ValueError, '不支持的截图后端'):
                window.operate(self.root, 'a' * 32, 'screenshot', {'capture_backend': 'bogus'})


@unittest.skipUnless(os.name == 'nt', 'Windows named mutex and shared memory')
class GLCaptureConcurrencySafetyTests(unittest.TestCase):
    def test_shm_overwrite_during_png_encode_never_mixes_frames(self):
        import mmap
        import uuid

        width, height = 16, 16
        stride = width * 3 + 1
        data_size = stride * height
        header_bytes = 32
        shm_name = f'Local\\mcpy-gl-frame-test-{uuid.uuid4().hex[:12]}'
        frame1_rows = (b'\x00' + bytes([255, 0, 0]) * width) * height
        frame2_rows = (b'\x00' + bytes([0, 0, 255]) * width) * height

        writer = mmap.mmap(-1, header_bytes + data_size, tagname=shm_name, access=mmap.ACCESS_WRITE)
        self.addCleanup(writer.close)
        struct.pack_into('<8I', writer, 0, gl_capture.SHM_MAGIC, width, height, stride, data_size, 1, 0, 1)
        writer[header_bytes:header_bytes + data_size] = frame1_rows

        real_encode = gl_capture.encode_png_scanlines

        def encode_while_overwriting(w, h, scanlines, compress_level=3):
            # 模拟第二个并发请求在第一帧编码阶段覆写共享内存为全蓝第 2 帧。
            struct.pack_into('<8I', writer, 0, gl_capture.SHM_MAGIC, width, height, stride, data_size, 2, 0, 1)
            writer[header_bytes:header_bytes + data_size] = frame2_rows
            return real_encode(w, h, scanlines, compress_level=compress_level)

        shot_meta = {
            'ok': True, 'source': 'gdi32full', 'frame': 1,
            'width': width, 'height': height, 'shm_name': shm_name,
            'data_size': data_size, 'header_bytes': header_bytes,
            'blank_frame': False, 'non_black_pixels': width * height, 'non_white_pixels': width * height,
        }
        fake_game = {'pid': os.getpid(), 'created_at': 1000.0, 'executable': 'C:/Games/Minecraft.Windows.exe'}
        with patch.object(gl_capture, '_ensure_attached_locked', return_value={'ok': True}), \
             patch.object(gl_capture, '_pipe_rpc', return_value=shot_meta), \
             patch.object(gl_capture, 'validate_owned_game'), \
             patch.object(gl_capture, 'is_session_locked', return_value=False), \
             patch.object(gl_capture, 'encode_png_scanlines', side_effect=encode_while_overwriting):
            png, w, h, meta = gl_capture.capture_frame(fake_game)
        self.assertEqual((w, h, meta['frame']), (width, height, 1))
        self.assertEqual(_png_rows(png), frame1_rows)

    def test_process_capture_lock_serializes_same_pid_across_threads(self):
        import threading
        import time

        pid = 987654
        active = 0
        max_concurrent = 0
        guard = threading.Lock()

        def worker():
            nonlocal active, max_concurrent
            with gl_capture.process_capture_lock(pid, timeout_ms=5000):
                with guard:
                    active += 1
                    max_concurrent = max(max_concurrent, active)
                time.sleep(0.06)
                with guard:
                    active -= 1

        threads = [threading.Thread(target=worker) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)
        self.assertEqual(max_concurrent, 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
