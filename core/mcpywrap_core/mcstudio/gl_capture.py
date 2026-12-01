"""Windows OpenGL 进程内帧缓冲截图后端（可选 opt-in，仅作用于自有游戏进程）。"""
from contextlib import contextmanager
import ctypes as C
from ctypes import wintypes as W
import hashlib
import json
import mmap
import os
from pathlib import Path
import struct
import subprocess
import time
import zlib

from .window import BackgroundCaptureUnavailable

SHM_MAGIC = 0x4D434731  # 'MCG1'
MAX_CAPTURE_PIXELS = 16 * 1024 * 1024
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = C.c_void_p(-1).value
ERROR_PIPE_BUSY = 231


class GLCaptureUnavailable(BackgroundCaptureUnavailable):
    """进程内 OpenGL 采集不可用或未能产生有效帧。"""


def is_session_locked():
    """通过 WTS 查询当前 Windows 会话是否处于锁屏状态。"""
    if os.name != 'nt':
        return False
    try:
        wts = C.WinDLL('wtsapi32', use_last_error=True)

        class _WTSINFOEX_LEVEL1_W(C.Structure):
            _fields_ = [
                ('SessionId', W.ULONG),
                ('SessionState', C.c_int),
                ('SessionFlags', W.LONG),
                ('WinStationName', W.WCHAR * 33),
                ('UserName', W.WCHAR * 21),
                ('DomainName', W.WCHAR * 18),
                ('LogonTime', C.c_int64),
                ('ConnectTime', C.c_int64),
                ('DisconnectTime', C.c_int64),
                ('LastInputTime', C.c_int64),
                ('CurrentTime', C.c_int64),
                ('IncomingBytes', W.DWORD),
                ('OutgoingBytes', W.DWORD),
                ('IncomingFrames', W.DWORD),
                ('OutgoingFrames', W.DWORD),
                ('IncomingCompressedBytes', W.DWORD),
                ('OutgoingCompressedBytes', W.DWORD),
            ]

        class _WTSINFOEXW(C.Structure):
            _fields_ = [('Level', W.DWORD), ('Data', _WTSINFOEX_LEVEL1_W)]

        buf = C.c_void_p()
        size = W.DWORD()
        if not wts.WTSQuerySessionInformationW(0, -1, 25, C.byref(buf), C.byref(size)):
            return False
        try:
            info = C.cast(buf, C.POINTER(_WTSINFOEXW)).contents
            return int(info.Data.SessionFlags) == 0
        finally:
            wts.WTSFreeMemory(buf)
    except OSError:
        return False


def helper_paths():
    """定位并核对已安装的 OpenGL 采集 DLL 与注入器完整性。"""
    if os.name != 'nt':
        raise GLCaptureUnavailable('OpenGL 进程内截图仅支持 Windows')
    from ..host_assets import asset_directory
    root = asset_directory('gl_capture')
    dll = root / 'mcpy-gl-capture.dll'
    injector = root / 'mcpy-gl-injector.exe'
    manifest_path = root / 'manifest.json'
    if not dll.is_file() or not injector.is_file() or not manifest_path.is_file():
        raise GLCaptureUnavailable('未安装 OpenGL 进程内截图组件；安装完整 mcpywrap 或先运行 scripts/build_all_native.py')
    try:
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        if manifest.get('gl_capture_protocol') != 1 or manifest.get('architecture') != 'x64':
            raise GLCaptureUnavailable('OpenGL 截图组件协议或架构不匹配')
        if hashlib.sha256(dll.read_bytes()).hexdigest() != manifest['dll_sha256']:
            raise GLCaptureUnavailable('OpenGL 截图 DLL 完整性校验失败')
        if hashlib.sha256(injector.read_bytes()).hexdigest() != manifest['injector_sha256']:
            raise GLCaptureUnavailable('OpenGL 截图注入器完整性校验失败')
    except GLCaptureUnavailable:
        raise
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise GLCaptureUnavailable(f'OpenGL 截图组件校验失败: {exc}') from exc
    return dll, injector


def validate_owned_game(game):
    """独立核对目标游戏进程存活、创建时间与镜像路径，防止操作复用的 PID。"""
    if os.name != 'nt':
        raise GLCaptureUnavailable('OpenGL 进程内截图仅支持 Windows')
    kernel = C.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
    kernel.OpenProcess.restype = W.HANDLE
    kernel.CloseHandle.argtypes = [W.HANDLE]
    kernel.GetProcessTimes.argtypes = [W.HANDLE] + [C.POINTER(W.FILETIME)] * 4
    kernel.GetProcessTimes.restype = W.BOOL
    kernel.QueryFullProcessImageNameW.argtypes = [W.HANDLE, W.DWORD, W.LPWSTR, C.POINTER(W.DWORD)]
    kernel.QueryFullProcessImageNameW.restype = W.BOOL
    kernel.GetExitCodeProcess.argtypes = [W.HANDLE, C.POINTER(W.DWORD)]
    kernel.GetExitCodeProcess.restype = W.BOOL

    process = kernel.OpenProcess(0x1000, False, int(game['pid']))
    if not process:
        raise ValueError('无法访问游戏进程，请确认当前会话和权限')
    try:
        times = [W.FILETIME() for _ in range(4)]
        size = W.DWORD(32768)
        name = C.create_unicode_buffer(size.value)
        code = W.DWORD()
        if not (kernel.GetProcessTimes(process, *(C.byref(t) for t in times))
                and kernel.QueryFullProcessImageNameW(process, 0, name, C.byref(size))
                and kernel.GetExitCodeProcess(process, C.byref(code))):
            raise ValueError('无法核对游戏进程身份')
        created = ((times[0].dwHighDateTime << 32) + times[0].dwLowDateTime) / 10**7 - 11644473600
        if code.value != 259:
            raise ValueError('游戏进程已退出')
        if (abs(created - game['created_at']) > 0.05 or
                os.path.normcase(os.path.realpath(name.value)) != os.path.normcase(os.path.realpath(game['executable']))):
            raise ValueError('游戏进程身份不匹配，拒绝操作复用的 PID')
    finally:
        kernel.CloseHandle(process)


def pipe_name(pid):
    return f'\\\\.\\pipe\\mcpy-gl-capture-{int(pid)}'


@contextmanager
def process_capture_lock(pid, timeout_ms=10000):
    """按目标游戏 PID 串行化挂载、抓取读共享内存与卸载，避免多 CLI 并发重入或撕裂帧。"""
    if os.name != 'nt':
        yield
        return
    kernel = C.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = [C.c_void_p, W.BOOL, W.LPCWSTR]
    kernel.CreateMutexW.restype = W.HANDLE
    kernel.WaitForSingleObject.argtypes = [W.HANDLE, W.DWORD]
    kernel.WaitForSingleObject.restype = W.DWORD
    kernel.ReleaseMutex.argtypes = [W.HANDLE]
    kernel.CloseHandle.argtypes = [W.HANDLE]
    handle = kernel.CreateMutexW(None, False, f'Local\\mcpy-gl-capture-lock-{int(pid)}')
    if not handle:
        raise GLCaptureUnavailable(f'无法创建 OpenGL 采集进程锁 (winerr={C.get_last_error()})')
    acquired = False
    try:
        wait = kernel.WaitForSingleObject(handle, int(timeout_ms))
        acquired = wait in (0, 0x80)
        if not acquired:
            raise GLCaptureUnavailable(f'等待 PID {int(pid)} 的 OpenGL 采集锁超时')
        yield
    finally:
        if acquired:
            kernel.ReleaseMutex(handle)
        kernel.CloseHandle(handle)


def _pipe_rpc(pid, command, timeout_ms=5000):
    kernel = C.WinDLL('kernel32', use_last_error=True)
    kernel.WaitNamedPipeW.argtypes = [W.LPCWSTR, W.DWORD]
    kernel.WaitNamedPipeW.restype = W.BOOL
    kernel.CreateFileW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, C.c_void_p, W.DWORD, W.DWORD, W.HANDLE]
    kernel.CreateFileW.restype = W.HANDLE
    kernel.WriteFile.argtypes = [W.HANDLE, C.c_void_p, W.DWORD, C.POINTER(W.DWORD), C.c_void_p]
    kernel.WriteFile.restype = W.BOOL
    kernel.ReadFile.argtypes = [W.HANDLE, C.c_void_p, W.DWORD, C.POINTER(W.DWORD), C.c_void_p]
    kernel.ReadFile.restype = W.BOOL
    kernel.CloseHandle.argtypes = [W.HANDLE]
    kernel.CloseHandle.restype = W.BOOL

    name = pipe_name(pid)
    deadline = time.monotonic() + max(0.2, timeout_ms / 1000.0)
    handle = INVALID_HANDLE_VALUE
    last_error = 0
    while time.monotonic() < deadline:
        handle = kernel.CreateFileW(name, GENERIC_READ | GENERIC_WRITE, 0, None, OPEN_EXISTING, 0, None)
        if handle != INVALID_HANDLE_VALUE:
            break
        last_error = C.get_last_error()
        if last_error == ERROR_PIPE_BUSY:
            remaining = max(50, int((deadline - time.monotonic()) * 1000))
            kernel.WaitNamedPipeW(name, min(500, remaining))
            continue
        raise GLCaptureUnavailable(f'无法连接 OpenGL 采集管道 (PID {pid}, winerr={last_error})')
    if handle == INVALID_HANDLE_VALUE:
        raise GLCaptureUnavailable(f'等待 OpenGL 采集管道超时 (PID {pid}, winerr={last_error})')

    try:
        payload = (command.strip() + '\n').encode('utf-8')
        written = W.DWORD(0)
        if not kernel.WriteFile(handle, payload, len(payload), C.byref(written), None) or written.value != len(payload):
            raise GLCaptureUnavailable(f'写入 OpenGL 采集管道失败 (winerr={C.get_last_error()})')
        chunks = []
        buf = C.create_string_buffer(4096)
        read = W.DWORD(0)
        while True:
            ok = kernel.ReadFile(handle, buf, 4096, C.byref(read), None)
            if read.value > 0:
                chunks.append(buf.raw[:read.value])
                if b'\n' in chunks[-1]:
                    break
            if not ok or read.value == 0:
                break
        raw = b''.join(chunks).decode('utf-8', errors='replace').strip()
        if not raw:
            raise GLCaptureUnavailable('OpenGL 采集管道返回空响应')
        try:
            return json.loads(raw.splitlines()[0])
        except ValueError as exc:
            raise GLCaptureUnavailable(f'OpenGL 采集管道返回了无效 JSON: {raw[:200]}') from exc
    finally:
        kernel.CloseHandle(handle)


def _ensure_attached_locked(game, timeout=15):
    """调用方需持有 process_capture_lock(pid)。"""
    validate_owned_game(game)
    pid = int(game['pid'])
    try:
        status = _pipe_rpc(pid, 'PING', timeout_ms=400)
        if status.get('ok') and status.get('protocol') == 1:
            return status
    except GLCaptureUnavailable:
        pass

    dll, injector = helper_paths()
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    cmd = [
        str(injector),
        '--pid', str(pid),
        '--dll', str(dll),
        '--expected-exe', str(Path(game['executable']).resolve()),
        '--expected-created', repr(float(game['created_at'])),
    ]
    try:
        completed = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=flags,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GLCaptureUnavailable(f'启动 OpenGL 采集注入器失败: {exc}') from exc
    if completed.returncode != 0:
        reason = (completed.stderr or completed.stdout).decode('utf-8', errors='replace').strip()
        raise GLCaptureUnavailable(reason or f'OpenGL 采集注入器退出码 {completed.returncode}')
    try:
        payload = json.loads(completed.stdout.decode('utf-8', errors='replace').strip())
    except ValueError as exc:
        raise GLCaptureUnavailable('OpenGL 采集注入器返回格式无效') from exc
    if not payload.get('ok'):
        raise GLCaptureUnavailable(payload.get('error') or 'OpenGL 采集注入器未确认就绪')
    return payload.get('ping') or payload


def ensure_attached(game, timeout=15):
    """核对进程身份后，幂等地将 OpenGL 采集 DLL 挂载到目标游戏进程。"""
    with process_capture_lock(int(game['pid']), timeout_ms=max(10000, int(timeout) * 1000)):
        return _ensure_attached_locked(game, timeout=timeout)


def encode_png_scanlines(width, height, scanlines, compress_level=3):
    """将带 0x00 行过滤字节的顶向下 RGB24 scanlines 封装为标准 PNG。"""
    expected = (width * 3 + 1) * height
    if width <= 0 or height <= 0 or len(scanlines) != expected:
        raise GLCaptureUnavailable('截图像素行尺寸无效')

    def chunk(kind, data):
        return (
            struct.pack('>I', len(data))
            + kind
            + data
            + struct.pack('>I', zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(scanlines, compress_level)
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', idat) + chunk(b'IEND', b'')


def _read_shm_snapshot(shm_name, header_bytes, width, height, data_size, expected_frame):
    """从命名共享内存拷贝一份不可变像素快照，并在拷贝前后双检帧头防止并发覆写。"""
    mapping = mmap.mmap(-1, header_bytes + data_size, tagname=shm_name, access=mmap.ACCESS_READ)
    try:
        hdr_before = struct.unpack_from('<8I', mapping, 0)
        magic, mw, mh, _stride, msize, flo, fhi, mfmt = hdr_before
        mframe = flo | (fhi << 32)
        if magic != SHM_MAGIC or mw != width or mh != height or msize != data_size or mfmt != 1:
            raise GLCaptureUnavailable('OpenGL 共享内存头部校验不匹配')
        if mframe != expected_frame:
            raise GLCaptureUnavailable('共享内存帧在读取期间发生变化，请重试')
        # 拷贝到进程私有 bytes 后再释放共享内存和跨进程锁，避免耗时 PNG 压缩期间被下一帧覆写。
        snapshot = mapping[header_bytes:header_bytes + data_size]
        hdr_after = struct.unpack_from('<8I', mapping, 0)
        if hdr_after != hdr_before:
            raise GLCaptureUnavailable('共享内存帧在拷贝期间被并发覆写，请重试')
        return snapshot
    finally:
        mapping.close()


def capture_frame(game, *, timeout_ms=4000, reject_blank=True, compress_level=3):
    """从自有 OpenGL 游戏进程抓取一帧 PNG，返回 (content, width, height, metadata)。"""
    pid = int(game['pid'])
    lock_timeout = max(10000, int(timeout_ms) + 6000)
    with process_capture_lock(pid, timeout_ms=lock_timeout):
        _ensure_attached_locked(game)
        meta = _pipe_rpc(pid, f'SHOT {int(timeout_ms)}', timeout_ms=int(timeout_ms) + 2000)
        if not meta.get('ok'):
            raise GLCaptureUnavailable(meta.get('error') or 'OpenGL 抓取帧失败')
        if reject_blank and meta.get('blank_frame'):
            raise GLCaptureUnavailable(
                f"OpenGL 捕获到空白帧 (non_black={meta.get('non_black_pixels')}, "
                f"non_white={meta.get('non_white_pixels')})"
            )

        width = int(meta.get('width', 0))
        height = int(meta.get('height', 0))
        header_bytes = int(meta.get('header_bytes', 32))
        data_size = int(meta.get('data_size', 0))
        expected_frame = int(meta.get('frame', 0))
        shm_name = meta.get('shm_name') or ''
        if (width <= 0 or height <= 0 or width * height > MAX_CAPTURE_PIXELS or
                data_size != (width * 3 + 1) * height or not shm_name.startswith('Local\\mcpy-gl-frame-')):
            raise GLCaptureUnavailable('OpenGL 共享内存帧元数据无效')

        scanlines = _read_shm_snapshot(shm_name, header_bytes, width, height, data_size, expected_frame)

    # PNG 压缩在私有字节快照上进行，不再持有共享内存或跨进程锁。
    content = encode_png_scanlines(width, height, scanlines, compress_level=compress_level)
    validate_owned_game(game)
    return content, width, height, {
        'capture': 'opengl-framebuffer',
        'capture_fallback': False,
        'coordinate_space': 'game-content',
        'frame': expected_frame,
        'gl_source': meta.get('source'),
        'session_locked': is_session_locked(),
    }


def unload_if_attached(game, timeout_ms=500):
    """会话停止前尽力卸载已挂载的 OpenGL 采集 DLL；未挂载或已退出时静默跳过。"""
    if os.name != 'nt' or not game or not game.get('pid'):
        return False
    pid = int(game['pid'])
    try:
        with process_capture_lock(pid, timeout_ms=max(1000, int(timeout_ms) * 2)):
            result = _pipe_rpc(pid, 'UNLOAD', timeout_ms=timeout_ms)
            return bool(result.get('ok'))
    except GLCaptureUnavailable:
        return False
