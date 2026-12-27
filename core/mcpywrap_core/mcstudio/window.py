"""Windows 游戏会话的键盘输入与客户区截图，仅依赖 Python 标准库。"""
import ctypes as C
from ctypes import wintypes as W
from contextlib import contextmanager, nullcontext
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
import uuid
from typing import NamedTuple
from .image import png_bytes


KEYS = {'ESC': 0x1B, 'ESCAPE': 0x1B, 'ENTER': 0x0D, 'TAB': 9, 'SPACE': 0x20,
        'BACKSPACE': 8, 'UP': 0x26, 'DOWN': 0x28, 'LEFT': 0x25, 'RIGHT': 0x27}
KEYS.update({chr(n): n for n in range(ord('A'), ord('Z') + 1)})
KEYS.update({str(n): ord(str(n)) for n in range(10)})
KEYS.update({f'F{n}': 0x6F + n for n in range(1, 25)})
KEYS.update({f'NUMPAD{n}': 0x60 + n for n in range(10)})
KEYS.update({
    'CLEAR': 0x0C, 'PAUSE': 0x13, 'CAPSLOCK': 0x14, 'KANA': 0x15,
    'IME_ON': 0x16, 'JUNJA': 0x17, 'FINAL': 0x18, 'KANJI': 0x19, 'IME_OFF': 0x1A,
    'CONVERT': 0x1C, 'NONCONVERT': 0x1D, 'ACCEPT': 0x1E, 'MODECHANGE': 0x1F,
    'PAGEUP': 0x21, 'PAGEDOWN': 0x22, 'END': 0x23, 'HOME': 0x24,
    'SELECT': 0x29, 'PRINT': 0x2A, 'EXECUTE': 0x2B, 'PRINTSCREEN': 0x2C,
    'INSERT': 0x2D, 'DELETE': 0x2E, 'HELP': 0x2F,
    'LWIN': 0x5B, 'RWIN': 0x5C, 'APPS': 0x5D, 'SLEEP': 0x5F,
    'MULTIPLY': 0x6A, 'ADD': 0x6B, 'SEPARATOR': 0x6C, 'SUBTRACT': 0x6D,
    'DECIMAL': 0x6E, 'DIVIDE': 0x6F, 'NUMLOCK': 0x90, 'SCROLLLOCK': 0x91,
    'LSHIFT': 0xA0, 'RSHIFT': 0xA1, 'LCTRL': 0xA2, 'RCTRL': 0xA3,
    'LALT': 0xA4, 'RALT': 0xA5,
    'BROWSER_BACK': 0xA6, 'BROWSER_FORWARD': 0xA7, 'BROWSER_REFRESH': 0xA8,
    'BROWSER_STOP': 0xA9, 'BROWSER_SEARCH': 0xAA, 'BROWSER_FAVORITES': 0xAB,
    'BROWSER_HOME': 0xAC, 'VOLUME_MUTE': 0xAD, 'VOLUME_DOWN': 0xAE, 'VOLUME_UP': 0xAF,
    'MEDIA_NEXT': 0xB0, 'MEDIA_PREV': 0xB1, 'MEDIA_STOP': 0xB2, 'MEDIA_PLAY_PAUSE': 0xB3,
    'LAUNCH_MAIL': 0xB4, 'LAUNCH_MEDIA': 0xB5, 'LAUNCH_APP1': 0xB6, 'LAUNCH_APP2': 0xB7,
    'OEM_1': 0xBA, 'OEM_PLUS': 0xBB, 'OEM_COMMA': 0xBC, 'OEM_MINUS': 0xBD,
    'OEM_PERIOD': 0xBE, 'OEM_2': 0xBF, 'OEM_3': 0xC0,
    'OEM_4': 0xDB, 'OEM_5': 0xDC, 'OEM_6': 0xDD, 'OEM_7': 0xDE, 'OEM_8': 0xDF,
    'OEM_102': 0xE2, 'PROCESSKEY': 0xE5, 'ATTN': 0xF6, 'CRSEL': 0xF7,
    'EXSEL': 0xF8, 'EREOF': 0xF9, 'PLAY': 0xFA, 'ZOOM': 0xFB, 'PA1': 0xFD, 'OEM_CLEAR': 0xFE,
})
ALIASES = {
    'SHIFT': 'LSHIFT', 'CTRL': 'LCTRL', 'CONTROL': 'LCTRL', 'ALT': 'LALT',
    'WIN': 'LWIN', 'RETURN': 'ENTER', 'PGUP': 'PAGEUP', 'PGDN': 'PAGEDOWN',
    'INS': 'INSERT', 'DEL': 'DELETE', 'BACK': 'BACKSPACE', 'PRTSC': 'PRINTSCREEN',
    'NUMPAD_ADD': 'ADD', 'NUMPAD_SUBTRACT': 'SUBTRACT', 'NUMPAD_MULTIPLY': 'MULTIPLY',
    'NUMPAD_DIVIDE': 'DIVIDE', 'NUMPAD_DECIMAL': 'DECIMAL',
    'SEMICOLON': 'OEM_1', 'EQUALS': 'OEM_PLUS', 'PLUS': 'OEM_PLUS', 'COMMA': 'OEM_COMMA',
    'MINUS': 'OEM_MINUS', 'PERIOD': 'OEM_PERIOD', 'SLASH': 'OEM_2', 'BACKTICK': 'OEM_3',
    'LBRACKET': 'OEM_4', 'BACKSLASH': 'OEM_5', 'RBRACKET': 'OEM_6', 'QUOTE': 'OEM_7',
}
EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2C, 0x2D, 0x2E,
            0x5B, 0x5C, 0x5D, 0x6F, 0x90, 0xA3, 0xA5}
MODIFIERS = {0x10, 0x11, 0x12, 0x5B, 0x5C, *range(0xA0, 0xA6)}


class Key(NamedTuple):
    name: str
    vk: int
    scan: int = 0
    extended: bool = False


def parse_keys(value):
    """键名、组合键及 VK/扫描码兜底；一次调用总会释放全部按键。"""
    tokens = value if isinstance(value, (list, tuple)) else [value]
    parsed = []
    for token in tokens:
        for name in token.upper().split('+'):
            name = ALIASES.get(name.strip(), name.strip())
            if name == 'NUMPAD_ENTER':
                key = Key(name, 0x0D, extended=True)
            elif name in KEYS:
                key = Key(name, KEYS[name], extended=KEYS[name] in EXTENDED)
            elif name.startswith(('VK:', 'SC:', 'E0:')):
                kind, number = name.split(':', 1)
                try:
                    code = int(number, 0)
                except ValueError as exc:
                    raise ValueError(f'无效键码: {name}；十六进制请使用 0x 前缀') from exc
                if kind == 'VK':
                    if not 0x08 <= code <= 0xFE or code == 0xE7:
                        raise ValueError('VK 必须是 0x08–0xFE 的键盘虚拟键；不支持鼠标键或 VK_PACKET')
                    key = Key(name, code, extended=code in EXTENDED)
                else:
                    if not 1 <= code <= 0x7F:
                        raise ValueError('SC/E0 扫描码必须是 0x01–0x7F 的按下码')
                    key = Key(name, 0, code, kind == 'E0')
            else:
                raise ValueError(f'未知按键: {name}；见 key --help，其他键可使用 VK:0xNN 或 SC:0xNN')
            if (key.vk, key.scan, key.extended) in {(k.vk, k.scan, k.extended) for k in parsed}:
                raise ValueError(f'重复按键或别名: {name}')
            parsed.append(key)
    if not parsed:
        raise ValueError('至少指定一个按键')
    # 命名修饰键先按下；扫描码保持用户指定次序，调用方应把修饰键写在前。
    return sorted(parsed, key=lambda k: k.vk not in MODIFIERS)


def session_game(project, session):
    from . import sessions
    data = sessions.read(project, session)
    if data.get('state') != 'running' or not data.get('game'):
        raise ValueError(f"会话未运行: {data.get('state')}")
    if Path(data.get('project', project)).resolve() != Path(project).resolve():
        raise ValueError('会话项目路径不匹配')
    if Path(data['game']['executable']).name.casefold() != 'minecraft.windows.exe':
        raise ValueError('会话目标不是 Minecraft.Windows.exe')
    return data['game']


def desktop_state():
    if os.name != 'nt':
        return {'available': False, 'reason': '游戏桌面仅支持 Windows'}
    user = C.WinDLL('user32', use_last_error=True)
    user.OpenInputDesktop.argtypes = [W.DWORD, W.BOOL, W.DWORD]
    user.OpenInputDesktop.restype = W.HANDLE
    user.CloseDesktop.argtypes = [W.HANDLE]
    user.GetUserObjectInformationW.argtypes = [W.HANDLE, C.c_int, C.c_void_p, W.DWORD, C.POINTER(W.DWORD)]
    handle = user.OpenInputDesktop(0, False, 1)
    if not handle:
        return {'available': False, 'reason': '桌面不可访问，请保持登录且未锁屏'}
    try:
        name, needed = C.create_unicode_buffer(256), W.DWORD()
        available = bool(user.GetUserObjectInformationW(handle, 2, name, C.sizeof(name), C.byref(needed)))
        available = available and name.value.casefold() == 'default'
        return {'available': available, 'reason': None if available else '当前不是可操作的用户桌面'}
    finally:
        user.CloseDesktop(handle)


class Keyboard(C.Structure):
    _fields_ = [('vk', W.WORD), ('scan', W.WORD), ('flags', W.DWORD),
                ('time', W.DWORD), ('extra', C.c_size_t)]


class Mouse(C.Structure):
    _fields_ = [('dx', W.LONG), ('dy', W.LONG), ('data', W.DWORD),
                ('flags', W.DWORD), ('time', W.DWORD), ('extra', C.c_size_t)]


class InputUnion(C.Union):
    _fields_ = [('keyboard', Keyboard), ('mouse', Mouse)]


class Input(C.Structure):
    _anonymous_ = ('value',)
    _fields_ = [('kind', W.DWORD), ('value', InputUnion)]


def keyboard_input(key, release=False):
    flags = int(key.extended) | (8 if key.scan else 0) | (2 if release else 0)
    return Input(kind=1, keyboard=Keyboard(key.vk, key.scan, flags, 0, 0))


class InputSender:
    """One SendInput/release implementation shared by legacy actions and timelines."""
    def __init__(self, user, trace=False):
        self.user, self.trace = user, trace
        self.held = {}
        self.events, self.cleanup_events = [], []
        self.batch = 0

    def send(self, event, identity=None, release=None, metadata=None, cleanup=False):
        self.send_batch([(event, identity, release, metadata)], cleanup=cleanup)

    def send_batch(self, entries, cleanup=False):
        records = []
        self.batch += 1
        for event, identity, release, metadata in entries:
            if release is not None:
                # An exception/partial batch may arrive after an accepted down.
                self.held[identity] = (release, metadata)
            if self.trace:
                records.append(dict(metadata or {}, cleanup=cleanup, accepted=None,
                                    batch=self.batch, batch_size=len(entries)))
        if len(entries) == 1:
            payload = entries[0][0]
        else:
            payload = (Input * len(entries))(*(entry[0] for entry in entries))
        if self.trace:
            (self.cleanup_events if cleanup else self.events).extend(records)
            before = time.perf_counter_ns()
            for record in records:
                record['send_started_ns'] = before
        try:
            pointer = C.byref(payload) if len(entries) == 1 else payload
            accepted = self.user.SendInput(len(entries), pointer, C.sizeof(Input))
            for record in records:
                record['batch_inserted_count'] = accepted
                # Windows reports a count, not individual identities in a
                # partial batch. Never invent which events were accepted.
                record['accepted'] = True if accepted == len(entries) else False if accepted == 0 else None
            if accepted != len(entries):
                raise ValueError('输入未完整发送，可能被 Windows 权限限制')
            for event, identity, release, metadata in entries:
                if release is not None:
                    self.held[identity] = (release, metadata)
                elif identity is not None:
                    self.held.pop(identity, None)
        finally:
            if self.trace:
                after = time.perf_counter_ns()
                for record in records:
                    record['send_finished_ns'] = after

    def release_all(self):
        failures = []
        for identity, (event, metadata) in reversed(list(self.held.items())):
            metadata = dict(metadata or {})
            if 'type' in metadata:
                metadata['type'] = metadata['type'].replace('_down', '_up')
            if 'index' in metadata:
                metadata['release_of_index'] = metadata.pop('index')
            metadata.pop('at_ms', None)
            metadata.pop('scheduled_ns', None)
            try:
                self.send(event, identity=identity, metadata=metadata, cleanup=True)
            except BaseException as exc:
                failures.append(str(exc) or type(exc).__name__)
        return failures

    def close(self):
        if self.release_all():
            raise ValueError('部分输入释放失败，请检查本次键盘和鼠标状态')


@contextmanager
def desktop_input_lock():
    """Serialize local CLI and remote-service input on this Windows session."""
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
    handle = kernel.CreateMutexW(None, False, 'Local\\mcpywrap-desktop-input')
    if not handle:
        raise ValueError('无法建立桌面输入互斥')
    acquired = False
    try:
        acquired = kernel.WaitForSingleObject(handle, 0) in (0, 0x80)
        if not acquired:
            raise ValueError('桌面正在执行另一个 mcpy 输入操作，请等待完成')
        yield
    finally:
        if acquired:
            kernel.ReleaseMutex(handle)
        kernel.CloseHandle(handle)


class BitmapHeader(C.Structure):
    _fields_ = [('size', W.DWORD), ('width', W.LONG), ('height', W.LONG),
                ('planes', W.WORD), ('bits', W.WORD), ('compression', W.DWORD),
                ('image_size', W.DWORD), ('xppm', W.LONG), ('yppm', W.LONG),
                ('used', W.DWORD), ('important', W.DWORD)]


class BackgroundCaptureUnavailable(ValueError):
    """The optional background capture path cannot produce a frame."""


class GameWindow:
    def __init__(self, game, cancel=None):
        if os.name != 'nt':
            raise ValueError('游戏窗口脚本仅支持 Windows')
        state = desktop_state()
        if not state['available']:
            raise ValueError(state['reason'])
        self.cancel = cancel
        self.game = game
        self.user = C.WinDLL('user32', use_last_error=True)
        self.kernel = C.WinDLL('kernel32', use_last_error=True)
        self.gdi = C.WinDLL('gdi32', use_last_error=True)
        self.dwm = C.WinDLL('dwmapi')
        self.callback_type = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
        signatures = [
            (self.kernel, 'OpenProcess', W.HANDLE, [W.DWORD, W.BOOL, W.DWORD]),
            (self.kernel, 'CloseHandle', W.BOOL, [W.HANDLE]),
            (self.kernel, 'GetProcessTimes', W.BOOL, [W.HANDLE] + [C.POINTER(W.FILETIME)] * 4),
            (self.kernel, 'QueryFullProcessImageNameW', W.BOOL, [W.HANDLE, W.DWORD, W.LPWSTR, C.POINTER(W.DWORD)]),
            (self.kernel, 'GetExitCodeProcess', W.BOOL, [W.HANDLE, C.POINTER(W.DWORD)]),
            (self.user, 'EnumWindows', W.BOOL, [self.callback_type, W.LPARAM]),
            (self.user, 'GetWindowThreadProcessId', W.DWORD, [W.HWND, C.POINTER(W.DWORD)]),
            (self.user, 'IsWindowVisible', W.BOOL, [W.HWND]),
            (self.user, 'IsIconic', W.BOOL, [W.HWND]),
            (self.user, 'IsZoomed', W.BOOL, [W.HWND]),
            (self.user, 'GetWindowLongW', C.c_long, [W.HWND, C.c_int]),
            (self.user, 'SetWindowPos', W.BOOL, [W.HWND, W.HWND, C.c_int, C.c_int, C.c_int, C.c_int, W.UINT]),
            (self.user, 'ShowWindow', W.BOOL, [W.HWND, C.c_int]),
            (self.user, 'SetForegroundWindow', W.BOOL, [W.HWND]),
            (self.user, 'BringWindowToTop', W.BOOL, [W.HWND]),
            (self.user, 'SetActiveWindow', W.HWND, [W.HWND]),
            (self.user, 'SetFocus', W.HWND, [W.HWND]),
            (self.user, 'AttachThreadInput', W.BOOL, [W.DWORD, W.DWORD, W.BOOL]),
            (self.kernel, 'GetCurrentThreadId', W.DWORD, []),
            (self.user, 'GetForegroundWindow', W.HWND, []),
            (self.user, 'GetClientRect', W.BOOL, [W.HWND, C.POINTER(W.RECT)]),
            (self.user, 'GetWindowRect', W.BOOL, [W.HWND, C.POINTER(W.RECT)]),
            (self.user, 'ClientToScreen', W.BOOL, [W.HWND, C.POINTER(W.POINT)]),
            (self.user, 'GetCursorPos', W.BOOL, [C.POINTER(W.POINT)]),
            (self.user, 'WindowFromPoint', W.HWND, [W.POINT]),
            (self.user, 'GetWindowTextW', C.c_int, [W.HWND, W.LPWSTR, C.c_int]),
            (self.user, 'GetSystemMetrics', C.c_int, [C.c_int]),
            (self.user, 'GetAsyncKeyState', C.c_short, [C.c_int]),
            (self.user, 'MapVirtualKeyW', W.UINT, [W.UINT, W.UINT]),
            (self.user, 'SendInput', W.UINT, [W.UINT, C.POINTER(Input), C.c_int]),
            (self.user, 'SetThreadDpiAwarenessContext', W.HANDLE, [W.HANDLE]),
            (self.user, 'GetDC', W.HDC, [W.HWND]),
            (self.user, 'ReleaseDC', C.c_int, [W.HWND, W.HDC]),
            (self.gdi, 'CreateCompatibleDC', W.HDC, [W.HDC]),
            (self.gdi, 'CreateCompatibleBitmap', W.HBITMAP, [W.HDC, C.c_int, C.c_int]),
            (self.gdi, 'SelectObject', W.HANDLE, [W.HDC, W.HANDLE]),
            (self.gdi, 'BitBlt', W.BOOL, [W.HDC, C.c_int, C.c_int, C.c_int, C.c_int, W.HDC, C.c_int, C.c_int, W.DWORD]),
            (self.gdi, 'GetDIBits', C.c_int, [W.HDC, W.HBITMAP, W.UINT, W.UINT, C.c_void_p, C.c_void_p, W.UINT]),
            (self.gdi, 'DeleteObject', W.BOOL, [W.HANDLE]),
            (self.gdi, 'DeleteDC', W.BOOL, [W.HDC]),
            (self.dwm, 'DwmGetWindowAttribute', C.c_long, [W.HWND, W.DWORD, C.c_void_p, W.DWORD]),
        ]
        for library, name, result, args in signatures:
            function = getattr(library, name)
            function.restype, function.argtypes = result, args
        # 仅查询身份，不请求注入或调试权限。
        self.process = self.kernel.OpenProcess(0x1000, False, game['pid'])
        if not self.process:
            raise ValueError('无法访问游戏进程，请确认当前会话和权限')
        self.dpi = None
        try:
            self.validate_process()
            self.dpi = self.user.SetThreadDpiAwarenessContext(C.c_void_p(-4))
            if not self.dpi:
                raise ValueError('无法设置截图 DPI 上下文')
            windows = [h for h in self.windows() if self.owner(h) == game['pid'] and self.usable(h)]
            if len(windows) != 1:
                raise ValueError(f'游戏可见窗口不是唯一目标（{len(windows)} 个）；请关闭模态窗口或等待加载')
            self.hwnd = windows[0]
        except Exception:
            self.close()
            raise

    def windows(self):
        found = []
        callback = self.callback_type(lambda hwnd, _: found.append(hwnd) or True)
        self.user.EnumWindows(callback, 0)
        return found

    def owner(self, hwnd):
        pid = W.DWORD()
        self.user.GetWindowThreadProcessId(hwnd, C.byref(pid))
        return pid.value

    def usable(self, hwnd):
        cloaked = W.DWORD()
        self.dwm.DwmGetWindowAttribute(hwnd, 14, C.byref(cloaked), C.sizeof(cloaked))
        return self.user.IsWindowVisible(hwnd) and not cloaked.value

    def validate_process(self):
        times = [W.FILETIME() for _ in range(4)]
        size = W.DWORD(32768)
        name = C.create_unicode_buffer(size.value)
        code = W.DWORD()
        if not (self.kernel.GetProcessTimes(self.process, *(C.byref(t) for t in times))
                and self.kernel.QueryFullProcessImageNameW(self.process, 0, name, C.byref(size))
                and self.kernel.GetExitCodeProcess(self.process, C.byref(code))):
            raise ValueError('无法核对游戏进程身份')
        created = ((times[0].dwHighDateTime << 32) + times[0].dwLowDateTime) / 10**7 - 11644473600
        if code.value != 259:
            raise ValueError('游戏进程已退出')
        if (abs(created - self.game['created_at']) > 0.01 or
                os.path.normcase(os.path.realpath(name.value)) != os.path.normcase(os.path.realpath(self.game['executable']))):
            raise ValueError('游戏进程身份不匹配，拒绝操作复用的 PID')

    def foreground(self):
        self.validate_process()
        if self.owner(self.hwnd) != self.game['pid']:
            raise ValueError('游戏窗口归属已改变')
        if self.user.IsIconic(self.hwnd):
            self.user.ShowWindow(self.hwnd, 9)
        if self.user.GetForegroundWindow() != self.hwnd:
            self.user.SetForegroundWindow(self.hwnd)
        if self.user.GetForegroundWindow() != self.hwnd:
            # Windows can deny a short-lived CLI foreground rights even after
            # the user selected its game. Temporarily share the foreground
            # input queue; never send a workaround keystroke to another app.
            current_thread = self.kernel.GetCurrentThreadId()
            foreground = self.user.GetForegroundWindow()
            foreground_thread = self.user.GetWindowThreadProcessId(foreground, None) if foreground else 0
            if foreground_thread and foreground_thread != current_thread:
                attached = self.user.AttachThreadInput(current_thread, foreground_thread, True)
                if attached:
                    try:
                        self.user.SetForegroundWindow(self.hwnd)
                    finally:
                        self.user.AttachThreadInput(current_thread, foreground_thread, False)
        if self.user.GetForegroundWindow() != self.hwnd:
            # 同时连接目标输入队列，补齐双窗口场景下的活动窗口与焦点；仍须通过下面的前台核验。
            current_thread = self.kernel.GetCurrentThreadId()
            foreground = self.user.GetForegroundWindow()
            threads = {self.user.GetWindowThreadProcessId(self.hwnd, None)}
            if foreground:
                threads.add(self.user.GetWindowThreadProcessId(foreground, None))
            attached_threads = []
            try:
                for thread in sorted(threads - {0, current_thread}):
                    if self.user.AttachThreadInput(current_thread, thread, True):
                        attached_threads.append(thread)
                self.user.BringWindowToTop(self.hwnd)
                self.user.ShowWindow(self.hwnd, 5)
                self.user.SetActiveWindow(self.hwnd)
                self.user.SetFocus(self.hwnd)
                self.user.SetForegroundWindow(self.hwnd)
            finally:
                for thread in reversed(attached_threads):
                    self.user.AttachThreadInput(current_thread, thread, False)
        deadline = time.monotonic() + 2
        while self.user.GetForegroundWindow() != self.hwnd and time.monotonic() < deadline:
            time.sleep(0.05)
        self.check_foreground()
        time.sleep(0.15)

    def check_foreground(self, validate_identity=True):
        if getattr(self, 'cancel', None) is not None and self.cancel.is_set():
            raise ValueError('桌面操作已取消')
        if validate_identity:
            self.validate_process()
        else:
            # Timelines already verified creation time/executable and hold the
            # process handle. Check that very handle is alive without resolving
            # filesystem paths on every sub-millisecond event.
            code = W.DWORD()
            if not self.kernel.GetExitCodeProcess(self.process, C.byref(code)) or code.value != 259:
                raise ValueError('游戏进程已退出或无法核对')
        if self.owner(self.hwnd) != self.game['pid'] or self.user.GetForegroundWindow() != self.hwnd:
            current = self.user.GetForegroundWindow()
            raise ValueError('无法确认游戏为前台窗口；目标 HWND=%s PID=%s，当前 HWND=%s PID=%s' %
                             (self.hwnd, self.game['pid'], current, self.owner(current) if current else None))

    def press(self, key, hold_ms):
        keys = parse_keys(key)
        if not 20 <= hold_ms <= 60000:
            raise ValueError('--hold-ms 必须在 20–60000 之间')
        self.foreground()
        virtual_keys = [k.vk or self.user.MapVirtualKeyW(k.scan | (0xE000 if k.extended else 0), 3)
                        for k in keys]
        for modifier in MODIFIERS | set(virtual_keys):
            if self.user.GetAsyncKeyState(modifier) & 0x8000:
                raise ValueError('目标键或修饰键当前被按住，请松开后重试')
        sender = InputSender(self.user)
        try:
            for item in keys:
                self.check_foreground()
                sender.send(keyboard_input(item), identity=item, release=keyboard_input(item, True))
            deadline = time.monotonic() + hold_ms / 1000
            while time.monotonic() < deadline:
                self.check_foreground()
                time.sleep(min(0.02, max(0, deadline - time.monotonic())))
        finally:
            sender.close()
        self.check_foreground()
        names = [item.name for item in keys]
        return {'key': '+'.join(names), 'keys': names, 'hold_ms': hold_ms,
                'sent': True, 'released': True, 'effect_verified': False}

    def client_area(self):
        return self._client_area(require_foreground=True, require_uncovered=True)

    def _client_area(self, *, require_foreground, require_uncovered):
        rect, point = W.RECT(), W.POINT()
        if not self.user.GetClientRect(self.hwnd, C.byref(rect)) or not self.user.ClientToScreen(self.hwnd, C.byref(point)):
            raise ValueError('无法获取游戏客户区')
        width, height = rect.right, rect.bottom
        if not 1 <= width * height <= 32_000_000:
            raise ValueError('游戏窗口尺寸无效或超过 3200 万像素')
        if require_foreground or require_uncovered:
            left, top = self.user.GetSystemMetrics(76), self.user.GetSystemMetrics(77)
            if not (left <= point.x and top <= point.y and point.x + width <= left + self.user.GetSystemMetrics(78)
                    and point.y + height <= top + self.user.GetSystemMetrics(79)):
                raise ValueError('游戏客户区部分位于屏幕外，无法可靠截图')
        if require_uncovered:
            # 可见截图要求无上层窗口覆盖；宁可拒绝，也不截取其他应用内容。
            for hwnd in self.windows():
                if hwnd == self.hwnd:
                    break
                if self.usable(hwnd) and not self.user.IsIconic(hwnd):
                    other = W.RECT()
                    if self.user.GetWindowRect(hwnd, C.byref(other)) and (
                        max(other.left, point.x) < min(other.right, point.x + width) and
                        max(other.top, point.y) < min(other.bottom, point.y + height)):
                        raise ValueError('游戏客户区被其他窗口覆盖，请移开后重试')
        if require_foreground:
            self.check_foreground()
        return width, height, point

    def screenshot(self):
        """Capture the visible client area after making the game foreground."""
        self.foreground()
        width, height, point = self.client_area()
        screen = self.user.GetDC(None)
        memory = self.gdi.CreateCompatibleDC(screen)
        bitmap = self.gdi.CreateCompatibleBitmap(screen, width, height)
        old = None
        try:
            if not screen or not memory or not bitmap:
                raise ValueError('无法分配截图资源')
            old = self.gdi.SelectObject(memory, bitmap)
            if not self.gdi.BitBlt(memory, 0, 0, width, height, screen, point.x, point.y, 0x00CC0020):
                raise ValueError('游戏客户区截图失败')
            self.gdi.SelectObject(memory, old)
            old = None
            header = BitmapHeader(size=C.sizeof(BitmapHeader), width=width, height=-height, planes=1, bits=32)
            buffer = C.create_string_buffer(width * height * 4)
            if self.gdi.GetDIBits(memory, bitmap, 0, height, buffer, C.byref(header), 0) != height:
                raise ValueError('无法读取截图像素')
            self.check_foreground()
            after_rect, after_point = W.RECT(), W.POINT()
            if (not self.user.GetClientRect(self.hwnd, C.byref(after_rect)) or
                    not self.user.ClientToScreen(self.hwnd, C.byref(after_point)) or
                    (after_rect.right, after_rect.bottom, after_point.x, after_point.y) !=
                    (width, height, point.x, point.y)):
                raise ValueError('截图期间窗口位置或尺寸变化，请重试')
            if not any(buffer.raw[0::4]) and not any(buffer.raw[1::4]) and not any(buffer.raw[2::4]):
                raise ValueError('截图全黑；请使用窗口化模式或 Computer Use 截图')
            return png_bytes(width, height, buffer.raw), width, height
        finally:
            if old:
                self.gdi.SelectObject(memory, old)
            if bitmap:
                self.gdi.DeleteObject(bitmap)
            if memory:
                self.gdi.DeleteDC(memory)
            if screen:
                self.user.ReleaseDC(None, screen)

    def _background_helper(self):
        if os.name != 'nt':
            raise BackgroundCaptureUnavailable('Windows Graphics Capture 仅支持 Windows')
        from ..host_assets import asset_directory
        helper = asset_directory('window_capture') / 'mcpy-window-capture.exe'
        if not helper.is_file():
            raise BackgroundCaptureUnavailable('未安装 Windows Graphics Capture 辅助程序')
        try:
            manifest = json.loads(helper.with_name('manifest.json').read_text(encoding='utf-8'))
            if hashlib.sha256(helper.read_bytes()).hexdigest() != manifest['executable_sha256']:
                raise BackgroundCaptureUnavailable('Windows Graphics Capture 辅助程序完整性校验失败')
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise BackgroundCaptureUnavailable(f'Windows Graphics Capture 辅助程序校验失败: {exc}') from exc
        return helper

    def screenshot_background(self):
        """Capture an occluded window without changing the foreground window."""
        self.validate_process()
        if self.owner(self.hwnd) != self.game['pid']:
            raise ValueError('游戏窗口归属已改变')
        if not self.usable(self.hwnd) or self.user.IsIconic(self.hwnd):
            raise BackgroundCaptureUnavailable('游戏窗口不可进行后台捕获')
        width, height, _ = self._client_area(require_foreground=False, require_uncovered=False)
        helper = self._background_helper()
        flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
        try:
            completed = subprocess.run(
                [str(helper), '--hwnd', str(int(self.hwnd))],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=5, creationflags=flags, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise BackgroundCaptureUnavailable(f'后台捕获程序不可用: {exc}') from exc
        if completed.returncode:
            reason = completed.stderr.decode('utf-8', errors='replace').strip()
            raise BackgroundCaptureUnavailable(reason or f'后台捕获程序退出码 {completed.returncode}')
        header, separator, content = completed.stdout.partition(b'\n')
        fields = header.decode('ascii', errors='replace').split()
        if len(fields) != 4 or fields[0] != 'MCPYCAP1':
            raise BackgroundCaptureUnavailable('后台捕获返回格式无效')
        try:
            captured_width, captured_height, content_size = map(int, fields[1:])
        except ValueError as exc:
            raise BackgroundCaptureUnavailable('后台捕获尺寸无效') from exc
        if not separator or content_size != len(content) or content[:8] != b'\x89PNG\r\n\x1a\n':
            raise BackgroundCaptureUnavailable('后台捕获没有返回有效 PNG')
        if (captured_width, captured_height) != (width, height):
            raise BackgroundCaptureUnavailable(
                f'后台捕获尺寸 {captured_width}x{captured_height} 与客户区 {width}x{height} 不一致')
        self.validate_process()
        return content, captured_width, captured_height

    def screenshot_with_fallback(self):
        try:
            content, width, height = self.screenshot_background()
            return content, width, height, {
                'capture': 'background-window', 'capture_fallback': False,
            }
        except BackgroundCaptureUnavailable as background_error:
            try:
                content, width, height = self.screenshot()
            except Exception as visible_error:
                raise ValueError(
                    f'后台截图不可用: {background_error}; 前台回退失败: {visible_error}') from visible_error
            return content, width, height, {
                'capture': 'visible-client-area', 'capture_fallback': True,
                'capture_fallback_reason': str(background_error),
            }

    def mouse(self, action, *, x=None, y=None, width=None, height=None, to_x=None, to_y=None,
              dx=0, dy=0, delta=0, button='left', duration_ms=80, keys=()):
        if action not in ('move', 'click', 'click-current', 'double-click', 'scroll', 'drag', 'relative'):
            raise ValueError('未知鼠标动作')
        if type(duration_ms) is not int or not 20 <= duration_ms <= 60000:
            raise ValueError('duration-ms 必须在 20–60000 之间')
        if button not in ('left', 'right', 'middle'):
            raise ValueError('未知鼠标按钮')
        modifiers = parse_keys(keys) if keys else []
        if any(k.vk not in MODIFIERS for k in modifiers):
            raise ValueError('鼠标组合键只能使用命名修饰键')
        for value in (dx, dy, delta):
            if type(value) is not int or abs(value) > 100000:
                raise ValueError('相对位移或滚轮数值超出范围')
        self.foreground()
        # 输入逐点检查实际命中窗口；整窗无遮挡仅用于可见截图。
        area_width, area_height, origin = self._client_area(require_foreground=True, require_uncovered=False)
        if action != 'relative':
            if type(width) is not int or type(height) is not int or (width, height) != (area_width, area_height):
                raise ValueError('客户区尺寸与截图不一致，请重新截图')
            coordinates=[] if action=='click-current' else [(x,y)]+([(to_x,to_y)] if action=='drag' else [])
            for px, py in coordinates:
                if type(px) is not int or type(py) is not int or not (0 <= px < width and 0 <= py < height):
                    raise ValueError('鼠标坐标不在游戏客户区内')
        for vk in MODIFIERS | {1, 2, 4}:
            if self.user.GetAsyncKeyState(vk) & 0x8000:
                raise ValueError('鼠标按钮或修饰键已被按住，请松开后重试')
        down, up = {'left': (2, 4), 'right': (8, 16), 'middle': (32, 64)}[button]
        sender = InputSender(self.user)
        send = sender.send

        def guard():
            self.check_foreground()
            aw, ah, pt = self._client_area(require_foreground=True, require_uncovered=False)
            if (aw, ah, pt.x, pt.y) != (area_width, area_height, origin.x, origin.y):
                raise ValueError('操作期间窗口位置或尺寸变化，请重新截图')

        def absolute(px, py):
            guard()
            target = W.POINT(origin.x + px, origin.y + py)
            if self.owner(self.user.WindowFromPoint(target)) != self.game['pid']:
                raise ValueError('鼠标目标位置被其他窗口遮挡；本步未发送')
            left, top = self.user.GetSystemMetrics(76), self.user.GetSystemMetrics(77)
            vw, vh = self.user.GetSystemMetrics(78), self.user.GetSystemMetrics(79)
            if vw <= 1 or vh <= 1:
                raise ValueError('无效的虚拟桌面尺寸')
            ax = round((origin.x + px - left) * 65535 / (vw - 1))
            ay = round((origin.y + py - top) * 65535 / (vh - 1))
            send(Input(kind=0, mouse=Mouse(ax, ay, 0, 0xC001, 0, 0)))

        def pause(seconds):
            until = time.monotonic() + seconds
            while time.monotonic() < until:
                guard()
                time.sleep(min(.02, max(0, until-time.monotonic())))

        try:
            for key in modifiers:
                guard()
                send(keyboard_input(key), identity=key, release=keyboard_input(key, True))
            if action not in ('relative','click-current'):
                absolute(x, y)
                pause(.08)
            if modifiers:
                # A game may replicate modifier state (e.g. sneaking) before
                # handling the click. Same-frame key-down + mouse-down can be
                # interpreted as an unmodified action. Keep focus guarded.
                pause(.15)
            if action in ('click', 'click-current', 'double-click', 'drag'):
                repeats = 2 if action == 'double-click' else 1
                for repeat in range(repeats):
                    guard()
                    point=W.POINT()
                    if not self.user.GetCursorPos(C.byref(point)):
                        raise ValueError('无法读取当前鼠标位置')
                    if not (origin.x<=point.x<origin.x+area_width and origin.y<=point.y<origin.y+area_height):
                        raise ValueError('当前鼠标不在游戏客户区内')
                    if self.owner(self.user.WindowFromPoint(point))!=self.game['pid']:
                        raise ValueError('当前鼠标位置被其他窗口遮挡')
                    release = Input(kind=0, mouse=Mouse(0, 0, 0, up, 0, 0))
                    send(Input(kind=0, mouse=Mouse(0, 0, 0, down, 0, 0)), identity=button, release=release)
                    if action == 'drag':
                        started = time.monotonic()
                        while True:
                            fraction = min(1.0, (time.monotonic()-started)/(duration_ms/1000))
                            absolute(round(x+(to_x-x)*fraction), round(y+(to_y-y)*fraction))
                            if fraction >= 1:
                                break
                            time.sleep(.02)
                        pause(.05)
                    else:
                        pause(duration_ms/1000/repeats/2)
                    send(release, identity=button)
                    if repeat+1 < repeats:
                        pause(min(.1, duration_ms/1000/4))
            elif action == 'relative':
                started = time.monotonic()
                last_x = last_y = 0
                while True:
                    guard()
                    fraction = min(1.0, (time.monotonic()-started)/(duration_ms/1000))
                    px, py = round(dx*fraction), round(dy*fraction)
                    send(Input(kind=0, mouse=Mouse(px-last_x, py-last_y, 0, 1, 0, 0)))
                    last_x, last_y = px, py
                    if fraction >= 1:
                        break
                    time.sleep(.02)
            elif action == 'scroll':
                guard()
                point = W.POINT()
                if not self.user.GetCursorPos(C.byref(point)) or self.owner(self.user.WindowFromPoint(point)) != self.game['pid']:
                    raise ValueError('滚轮目标位置被其他窗口遮挡；本步未发送')
                send(Input(kind=0, mouse=Mouse(0, 0, delta & 0xFFFFFFFF, 0x800, 0, 0)))
        finally:
            sender.close()
        self.check_foreground()
        return {'action': action, 'sent': True, 'released': True, 'effect_verified': False}

    def window_state(self):
        """客户区像素尺寸与窗口状态；只读，不激活窗口。线程为每显示器 DPI 感知，尺寸为物理像素。"""
        self.validate_process()
        rect = W.RECT()
        if not self.user.GetClientRect(self.hwnd, C.byref(rect)):
            raise ValueError('无法获取游戏客户区')
        # 没有标题栏（WS_CAPTION）的游戏窗口为全屏或无边框全屏，其尺寸由显示器决定。
        style = self.user.GetWindowLongW(self.hwnd, -16) & 0xFFFFFFFF
        return {'width': rect.right, 'height': rect.bottom, 'scale': 1,
                'minimized': bool(self.user.IsIconic(self.hwnd)), 'maximized': bool(self.user.IsZoomed(self.hwnd)),
                'fullscreen': not style & 0x00C00000}

    def resize_client(self, width, height, timeout=3):
        """经 SetWindowPos 把客户区设为指定像素；保持位置与 Z 序，不激活窗口，并核对实际尺寸。"""
        from ..engines.host import EngineError
        state = self.window_state()
        if state['fullscreen']:
            raise EngineError('游戏窗口处于全屏，不能调整尺寸。', 'window_fullscreen', '先在游戏中退出全屏。')
        if state['minimized'] or state['maximized']:
            raise EngineError('游戏窗口已最小化或最大化，不能调整尺寸。', 'window_state_conflict',
                              '先把游戏窗口还原为普通窗口。')
        outer, inner = W.RECT(), W.RECT()
        if not self.user.GetWindowRect(self.hwnd, C.byref(outer)) or not self.user.GetClientRect(self.hwnd, C.byref(inner)):
            raise ValueError('无法获取游戏窗口边框')
        # 边框与标题栏在同一 DPI 下保持不变：目标外框 = 目标客户区 + 当前边框。
        frame_width = outer.right - outer.left - inner.right
        frame_height = outer.bottom - outer.top - inner.bottom
        flags = 0x0002 | 0x0004 | 0x0010 | 0x0200  # NOMOVE | NOZORDER | NOACTIVATE | NOOWNERZORDER
        if not self.user.SetWindowPos(self.hwnd, None, 0, 0, width + frame_width, height + frame_height, flags):
            raise EngineError('系统拒绝调整游戏窗口尺寸（错误 %d）。' % C.get_last_error(), 'window_failed')
        deadline = time.monotonic() + timeout
        while True:
            current = self.window_state()
            if (current['width'], current['height']) == (width, height):
                return current
            if time.monotonic() >= deadline:
                raise EngineError('游戏窗口未采用请求的尺寸，当前客户区为 %dx%d。' % (current['width'], current['height']),
                                  'window_size_rejected', '尺寸可能超出显示器或低于游戏允许的最小值。',
                                  width=current['width'], height=current['height'])
            time.sleep(0.05)

    def details(self):
        title = C.create_unicode_buffer(1024)
        self.user.GetWindowTextW(self.hwnd, title, len(title))
        return {'pid': self.game['pid'], 'window': self.hwnd, 'window_title': title.value}

    def close(self):
        if self.dpi:
            self.user.SetThreadDpiAwarenessContext(self.dpi)
            self.dpi = None
        if self.process:
            self.kernel.CloseHandle(self.process)
            self.process = None



def operate(project, session, action, parameters=None, cancel=None):
    if action in ('key', 'mouse', 'input-sequence'):
        from ..runtime.window_policy import require_foreground_input
        require_foreground_input(project, session)
    if action == 'input-sequence':
        from .input_sequence import validate_events
        validate_events(**(parameters or {}))
    with desktop_input_lock() if action in ('key', 'mouse', 'input-sequence') else nullcontext():
        # 新 worker 中旧桌面入口也尊重统一游戏写锁；未安装控制层仍保留旧入口能力。
        reservation = None
        path = Path(project)/'.runtime/sessions'/session/'control.json'
        if action in ('key', 'mouse', 'input-sequence') and path.is_file():
            metadata = json.loads(path.read_text(encoding='utf-8'))
            if metadata.get('unified_input_worker'):
                from .runtime_debug import NO_CONTROL_LAYER
                from .runtime_ui import execute as game_input
                reservation = uuid.uuid4().hex
                response = game_input(project, session, '_reserve', {'operation': reservation}, family='input')
                if response.get('code') in NO_CONTROL_LAYER: reservation = None
                elif not response.get('ok'):
                    error = ValueError(response.get('error') or '无法预留游戏输入')
                    error.code = response.get('code', 'busy')
                    raise error
        try:
            return _operate(project, session, action, parameters, cancel)
        finally:
            if reservation is not None:
                for release_attempt in range(4):
                    response = game_input(project, session, '_unreserve', {'operation': reservation}, family='input')
                    if response.get('error') != '已有游戏脚本正在执行' or release_attempt == 3:
                        break
                    time.sleep(.15)
                if not response.get('ok'):
                    raise ValueError('桌面输入已结束，但控制层预留释放未确认；停止新增输入')


CAPTURE_BACKENDS = ('default', 'wgc', 'gl', 'auto')


def _operate(project, session, action, parameters=None, cancel=None):
    from . import sessions
    background = sessions.read(project, session).get('background', False)
    if action == 'screenshot':
        backend = (parameters or {}).get('capture_backend') or 'default'
        if backend not in CAPTURE_BACKENDS:
            raise ValueError(f'不支持的截图后端: {backend}；可选 default、wgc、gl、auto')
        gl_fallback_reason = None
        if backend in ('gl', 'auto'):
            from .gl_capture import GLCaptureUnavailable, capture_frame, is_session_locked
            game = session_game(project, session)
            try:
                content, width, height, capture = capture_frame(game)
                return {'session': session, 'pid': game['pid'], 'content': content,
                        'width': width, 'height': height, **capture}
            except GLCaptureUnavailable as gl_error:
                if backend == 'gl':
                    raise ValueError(f'OpenGL 进程内截图不可用: {gl_error}') from gl_error
                if is_session_locked() or not desktop_state()['available']:
                    raise ValueError(
                        f'OpenGL 进程内截图不可用且当前桌面锁定或不可访问，无法回退 WGC: {gl_error}'
                    ) from gl_error
                gl_fallback_reason = str(gl_error)
        window = GameWindow(session_game(project, session), cancel=cancel)
        try:
            if background or (parameters or {}).get('background_only', False):
                content, width, height = window.screenshot_background()
                capture = {'capture': 'background-window', 'capture_fallback': False}
            else:
                content, width, height, capture = window.screenshot_with_fallback()
            if gl_fallback_reason is not None:
                capture = dict(capture, gl_fallback_reason=gl_fallback_reason)
            return {'session': session, **window.details(), 'content': content,
                    'width': width, 'height': height, **capture}
        finally:
            window.close()

    window = GameWindow(session_game(project, session), cancel=cancel)
    try:
        if action == 'key':
            result = window.press(parameters['keys'], parameters.get('hold_ms', 80))
        elif action == 'mouse':
            result = window.mouse(**parameters)
        elif action == 'input-sequence':
            from .input_sequence import run_sequence
            result = run_sequence(window, **parameters)
        else:
            raise ValueError('未知桌面操作')
        return {'session': session, **window.details(), **result}
    finally:
        window.close()
