"""Single-frame capture routed by the session's backend, never by window title."""
import json
import os
from pathlib import Path
import stat
import time
import uuid

from ..engines.host import EngineError
from . import sessions
from .image import png_bytes
from .launcher_control import LauncherControl
from .processes import checked_process

MAX_PIXELS = 16 * 1024 * 1024
UPGRADE_HINT = '需要 screenshot_protocol=1 的 macOS 运行包；更新运行包后使用新建实例。已有实例仍固定原版本。'


def supported(data):
    """Inspect the pinned runtime only; never execute game code or start capture."""
    if data.get('backend', 'windows') == 'windows':
        return True
    runtime = data.get('launch', {}).get('runtime')
    if data.get('backend') != 'macos-arm64' or not runtime:
        return False
    try:
        metadata = json.loads((Path(runtime)/'Contents/Resources/runtime.json').read_text())
        return metadata.get('screenshot_protocol') == 1
    except (OSError, ValueError):
        return False


def _decode_windows_image_bgra(path):
    """使用 Windows 系统内置 GDI+ 将引擎帧缓冲图片解码为紧密排列的 BGRA 字节流。"""
    import ctypes as C
    from ctypes import wintypes as W

    class GdiplusStartupInput(C.Structure):
        _fields_ = [
            ('GdiplusVersion', C.c_uint32),
            ('DebugEventCallback', C.c_void_p),
            ('SuppressBackgroundThread', W.BOOL),
            ('SuppressExternalCodecs', W.BOOL),
        ]

    class Rect(C.Structure):
        _fields_ = [('X', C.c_int), ('Y', C.c_int), ('Width', C.c_int), ('Height', C.c_int)]

    class BitmapData(C.Structure):
        _fields_ = [
            ('Width', C.c_uint),
            ('Height', C.c_uint),
            ('Stride', C.c_int),
            ('PixelFormat', C.c_int),
            ('Scan0', C.c_void_p),
            ('Reserved', C.c_void_p),
        ]

    gdip = C.WinDLL('gdiplus')
    gdip.GdiplusStartup.argtypes = [C.POINTER(C.c_size_t), C.POINTER(GdiplusStartupInput), C.c_void_p]
    gdip.GdiplusStartup.restype = C.c_int
    gdip.GdiplusShutdown.argtypes = [C.c_size_t]
    gdip.GdiplusShutdown.restype = None
    gdip.GdipCreateBitmapFromFile.argtypes = [W.LPCWSTR, C.POINTER(C.c_void_p)]
    gdip.GdipCreateBitmapFromFile.restype = C.c_int
    gdip.GdipDisposeImage.argtypes = [C.c_void_p]
    gdip.GdipDisposeImage.restype = C.c_int
    gdip.GdipGetImageWidth.argtypes = [C.c_void_p, C.POINTER(C.c_uint)]
    gdip.GdipGetImageWidth.restype = C.c_int
    gdip.GdipGetImageHeight.argtypes = [C.c_void_p, C.POINTER(C.c_uint)]
    gdip.GdipGetImageHeight.restype = C.c_int
    gdip.GdipBitmapLockBits.argtypes = [C.c_void_p, C.POINTER(Rect), C.c_uint, C.c_int, C.POINTER(BitmapData)]
    gdip.GdipBitmapLockBits.restype = C.c_int
    gdip.GdipBitmapUnlockBits.argtypes = [C.c_void_p, C.POINTER(BitmapData)]
    gdip.GdipBitmapUnlockBits.restype = C.c_int

    token = C.c_size_t()
    startup = GdiplusStartupInput(1, None, False, False)
    if gdip.GdiplusStartup(C.byref(token), C.byref(startup), None) != 0:
        raise EngineError('无法初始化 Windows GDI+ 图像解码器', 'capture_unavailable')
    bitmap = C.c_void_p()
    locked = False
    bdata = BitmapData()
    try:
        if gdip.GdipCreateBitmapFromFile(str(path), C.byref(bitmap)) != 0 or not bitmap.value:
            raise EngineError('无法解码引擎帧缓冲截图文件', 'invalid_capture')
        w_val, h_val = C.c_uint(), C.c_uint()
        if gdip.GdipGetImageWidth(bitmap, C.byref(w_val)) != 0 or gdip.GdipGetImageHeight(bitmap, C.byref(h_val)) != 0:
            raise EngineError('无法读取引擎帧缓冲截图尺寸', 'invalid_capture')
        width, height = int(w_val.value), int(h_val.value)
        if width <= 0 or height <= 0 or width * height > MAX_PIXELS:
            raise EngineError('引擎截图像素尺寸无效', 'invalid_capture')
        rect = Rect(0, 0, width, height)
        # ImageLockModeRead = 1, PixelFormat32bppARGB = 0x26200A (little-endian BGRA in memory)
        if gdip.GdipBitmapLockBits(bitmap, C.byref(rect), 1, 0x26200A, C.byref(bdata)) != 0 or not bdata.Scan0:
            raise EngineError('无法锁定引擎帧缓冲位图像素', 'invalid_capture')
        locked = True
        row_bytes = width * 4
        pixels = bytearray(row_bytes * height)
        for y in range(height):
            addr = bdata.Scan0 + y * bdata.Stride
            pixels[y * row_bytes:(y + 1) * row_bytes] = C.string_at(addr, row_bytes)
        return width, height, bytes(pixels)
    finally:
        if locked and bitmap.value:
            gdip.GdipBitmapUnlockBits(bitmap, C.byref(bdata))
        if bitmap.value:
            gdip.GdipDisposeImage(bitmap)
        gdip.GdiplusShutdown(token)


def _capture_windows_engine_framebuffer(project, session, data, fallback_reason):
    """当无 DWM 的隔离虚拟桌面或沙箱会话导致 WGC 不可用时，通过会话绑定的客户端通道读取引擎 OpenGL 帧缓冲。"""
    from .mcs import get_mcs_game_engine_data_path
    from .runtime_debug import control_request
    from ..utils.locks import directory_lock

    game = data.get('game')
    if (Path(data.get('project', project)).resolve() != Path(project).resolve() or
            data.get('state') != 'running' or not game or not checked_process(game)):
        raise EngineError(fallback_reason, 'session_unavailable')
    user_data = get_mcs_game_engine_data_path()
    if not user_data:
        raise ValueError(fallback_reason)
    shot_dir = Path(user_data) / 'mcpy_screenshots'
    shot_dir.mkdir(parents=True, exist_ok=True)
    lock_dir = Path(user_data) / '.mcpy-screenshot-lock'
    code = (
        "import _minecraft\n"
        "_fn = getattr(_minecraft, 'take_screenshot_to_specify_folder', None)\n"
        "if _fn is None:\n"
        "    raise RuntimeError('engine_framebuffer_api_missing')\n"
        "_result = _fn('mcpy_screenshots', 100)\n"
    )
    chosen = None
    with directory_lock(lock_dir):
        before = {p.name for p in shot_dir.iterdir() if p.is_file()}
        try:
            response = control_request(project, session, 'execute', side='client', code=code)
            if response.get('state') != 'completed' or response.get('error'):
                reason = response.get('error') or response.get('code') or response.get('state')
                raise EngineError(f'{fallback_reason}，引擎帧缓冲回退失败: {reason}',
                                  response.get('code') or 'capture_unavailable')
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if not checked_process(game):
                    raise EngineError('游戏在截图完成前退出', 'session_unavailable')
                candidates = [
                    p for p in shot_dir.iterdir()
                    if p.is_file() and p.name not in before and p.suffix.lower() in ('.jpeg', '.jpg', '.png')
                ]
                if candidates:
                    newest = max(candidates, key=lambda p: p.stat().st_mtime)
                    size_a = newest.stat().st_size
                    if size_a > 0:
                        time.sleep(0.08)
                        if newest.exists() and newest.stat().st_size == size_a:
                            chosen = newest
                            break
                time.sleep(0.06)
            if chosen is None:
                raise EngineError('引擎帧缓冲截图超时，确认游戏窗口未最小化且仍在渲染', 'capture_timeout')
            width, height, bgra = _decode_windows_image_bgra(chosen)
            if not checked_process(game):
                raise EngineError('截图读取期间目标游戏进程已退出', 'session_unavailable')
            return {
                'session': session,
                'pid': game['pid'],
                'width': width,
                'height': height,
                'capture': 'engine-framebuffer',
                'capture_fallback': True,
                'capture_fallback_reason': fallback_reason,
                'coordinate_space': 'game-content',
                'content': png_bytes(width, height, bgra),
            }
        finally:
            for item in shot_dir.iterdir():
                if item.is_file() and item.name not in before and item.suffix.lower() in ('.jpeg', '.jpg', '.png'):
                    try:
                        item.unlink()
                    except OSError:
                        pass


def capture(project, session, background_only=False, capture_backend=None):
    data = sessions.read(project, session)
    background_only = background_only or data.get('background', False)
    if data.get('backend', 'windows') == 'windows':
        from .window import BackgroundCaptureUnavailable, operate
        params = {}
        if background_only:
            params['background_only'] = True
        if capture_backend and capture_backend != 'default':
            params['capture_backend'] = capture_backend
        try:
            return operate(project, session, 'screenshot', params or None)
        except ValueError as exc:
            if capture_backend not in (None, 'default', 'auto'):
                raise
            if not isinstance(exc, BackgroundCaptureUnavailable) and not str(exc).startswith('后台截图不可用:'):
                raise
            return _capture_windows_engine_framebuffer(project, session, data, str(exc))
    if capture_backend in ('wgc', 'gl'):
        raise EngineError(f'当前平台不支持 Windows 截图后端: {capture_backend}', 'unsupported_feature')
    if data.get('backend') != 'macos-arm64':
        raise EngineError('此会话后端不支持截图', 'unsupported_feature')
    if not supported(data):
        raise EngineError('此实例的运行包不支持原生截图', 'capability_missing', UPGRADE_HINT)
    game = data.get('game')
    if (Path(data.get('project', project)).resolve() != Path(project).resolve() or
            data.get('state') not in ('starting', 'running') or not game or
            Path(game['executable']).name != 'mcpelauncher-client' or not checked_process(game)):
        raise EngineError('目标会话没有可用的 Launcher 游戏进程', 'session_unavailable')
    control = LauncherControl(Path(data['launch']['data'])/'python-control.json', game['pid'])
    try:
        status = control.request('status')
    except FileNotFoundError:
        raise EngineError('Launcher 控制通道尚未就绪', 'capture_unavailable') from None
    if status.get('screenshot_protocol') != 1:
        raise EngineError('当前游戏进程不支持原生截图', 'capability_missing', UPGRADE_HINT)
    request_id = uuid.uuid4().hex
    try:
        result = control.request('screenshot', {'op': 'capture', 'request_id': request_id})
        deadline = time.monotonic() + 6
        while result.get('state') in ('queued', 'capturing') and time.monotonic() < deadline:
            time.sleep(.05)
            if not checked_process(game):
                raise EngineError('游戏在截图完成前退出', 'session_unavailable')
            result = control.request('screenshot', {'op': 'poll', 'request_id': request_id})
        if result.get('state') != 'completed':
            code = result.get('code', 'capture_timeout')
            raise EngineError('原生截图未完成：' + code, code,
                              '确认游戏仍在渲染；不会回退到桌面截图。忙碌时等待当前截图结束。')
        if result.get('protocol') != 1 or result.get('request_id') != request_id:
            raise EngineError('截图响应不属于当前请求', 'invalid_capture')
        width, height = result.get('width'), result.get('height')
        if (type(width) is not int or type(height) is not int or
                width <= 0 or height <= 0 or width * height > MAX_PIXELS):
            raise EngineError('截图像素尺寸无效', 'invalid_capture')
        # The server never receives an output path. Read only this request's
        # bounded regular file inside the authenticated private socket directory.
        path = control.directory/('screenshot-' + request_id + '.rgba')
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                    info.st_mode & 0o077 or info.st_size != width * height * 4):
                raise EngineError('截图像素文件归属、权限或尺寸无效', 'invalid_capture')
            pixels = stream.read(info.st_size + 1)
        if len(pixels) != width * height * 4 or not checked_process(game):
            raise EngineError('截图读取期间目标进程或像素文件发生变化', 'invalid_capture')
        return {'session': session, 'pid': game['pid'], 'width': width, 'height': height,
                'capture': 'launcher-framebuffer', 'capture_fallback': False,
                'coordinate_space': 'game-content', 'source_time_ns': result.get('source_time_ns'),
                'clock_source': 'launcher.steady_clock',
                'content': png_bytes(width, height, pixels, rgba=True, bottom_up=True)}
    finally:
        try:
            control.request('screenshot', {'op': 'release', 'request_id': request_id})
        except (OSError, ValueError):
            pass  # One bounded native slot expires; cleanup must not mask the result.
