"""Session-owned Safaia script channel for the MC Studio game client."""
import base64
import binascii
import json
import re
import socket
import socketserver
import struct
import threading
import time
import uuid

import psutil


MAX_FRAME = 1024 * 1024
MAX_CODE = 32 * 1024
# 预留回复属于这些结果时，游戏内没有可冲突的控制层：未安装，或世界从未就绪、
# 通道确认请求未发送。其他失败（占用、未知、断线、自动加入中）仍须阻止桌面输入。
NO_CONTROL_LAYER = ('not_installed', 'world_not_ready')
MAX_RESULT = 256 * 1024
DISCOVERY_PORTS = range(26613, 26623)


def frame(kind, payload):
    data = payload.encode('utf-8') if isinstance(payload, str) else payload
    if len(data) > MAX_FRAME:
        raise ValueError('Safaia 消息过大')
    return struct.pack('<ii', kind, len(data)) + data


def recv_exact(sock, count):
    chunks = bytearray()
    deadline = time.monotonic() + 10
    while len(chunks) < count:
        try:
            part = sock.recv(count - len(chunks))
        except socket.timeout:
            if time.monotonic() >= deadline:
                raise
            continue
        if not part:
            raise ConnectionError('Safaia 连接已断开')
        chunks.extend(part)
    return bytes(chunks)


def recv_frame(sock):
    kind, size = struct.unpack('<ii', recv_exact(sock, 8))
    if size < 0 or size > MAX_FRAME:
        raise ValueError('Safaia 消息长度无效')
    return kind, recv_exact(sock, size)


def _process_udp_connections(pid):
    process = psutil.Process(pid)
    # net_connections is the new name; keep compatibility with psutil 5.x.
    query = getattr(process, 'net_connections', None) or process.connections
    return query(kind='udp')


def owned_udp_ports(pid):
    # Per-process discovery preserves ownership checks and works on macOS
    # without the root privilege required by psutil.net_connections().
    return {item.laddr.port for item in _process_udp_connections(pid)
            if item.laddr and item.laddr.port in DISCOVERY_PORTS}


def owned_udp_endpoints(pid):
    endpoints = set()
    addresses = {'127.0.0.1'}
    for items in psutil.net_if_addrs().values():
        addresses.update(item.address for item in items if item.family == socket.AF_INET)
    for item in _process_udp_connections(pid):
        if not item.laddr or item.laddr.port not in DISCOVERY_PORTS:
            continue
        targets = addresses if item.laddr.ip == '0.0.0.0' else (item.laddr.ip,)
        endpoints.update((address, item.laddr.port) for address in targets)
    return endpoints


def owns_tcp_connection(pid, client):
    """Some ModPC builds report the first UDP port even after binding the next.

    Verify the accepted TCP connection against the actual game's socket table;
    never trust a claimed port or accept a different game's connection.
    """
    peer, local = client.getpeername(), client.getsockname()
    process = psutil.Process(pid)
    query = getattr(process, 'net_connections', None) or process.connections
    for _ in range(3):
        if any(item.laddr and item.raddr and item.laddr.port == peer[1]
               and item.laddr.ip in (peer[0], '0.0.0.0', '::')
               and tuple(item.raddr) == tuple(local) for item in query(kind='tcp')):
            return True
        time.sleep(.05)
    return False


def script_request(code, request_id, emit_result=True):
    encoded = base64.b64encode(code.encode('utf-8')).decode('ascii')
    # The game runs Python 2. The single result line is independent of user print output.
    source = '''# coding: utf-8
import base64 as _m_b64, json as _m_json, sys as _m_sys, traceback as _m_tb
class _McpyCapture(object):
    def __init__(self): self.parts = []
    def write(self, text): self.parts.append(text)
    def flush(self): pass
_m_out, _m_err = _McpyCapture(), _McpyCapture()
_m_old_out, _m_old_err = _m_sys.stdout, _m_sys.stderr
_m_scope = globals()
_m_value, _m_error = None, None
def _m_text(parts):
    return u''.join([part if isinstance(part, unicode) else part.decode('utf-8', 'replace') for part in parts])
try:
    _m_sys.stdout, _m_sys.stderr = _m_out, _m_err
    _m_code = '# coding: utf-8' + chr(10) + _m_b64.b64decode('%s')
    try:
        _m_compiled = compile(_m_code, '<mcpy>', 'eval')
    except SyntaxError:
        _m_scope.pop('_result', None)
        exec compile(_m_code, '<mcpy>', 'exec') in _m_scope, _m_scope
        _m_value = _m_scope.pop('_result', None)
    else:
        _m_value = eval(_m_compiled, _m_scope, _m_scope)
except BaseException:
    _m_error = _m_tb.format_exc()
finally:
    _m_sys.stdout, _m_sys.stderr = _m_old_out, _m_old_err
try:
    _m_json.dumps(_m_value, allow_nan=False)
except (TypeError, ValueError):
    _m_value = {'type': type(_m_value).__name__, 'repr': repr(_m_value)}
_m_payload = {'stdout': _m_text(_m_out.parts), 'stderr': _m_text(_m_err.parts),
              'value': _m_value, 'error': _m_error}
_m_serialized = _m_json.dumps(_m_payload, ensure_ascii=True, allow_nan=False)
if len(_m_serialized) > 180000:
    _m_serialized = _m_json.dumps({'stdout': '', 'stderr': '', 'value': None,
                                  'error': 'result_too_large'})
print('__MCPY_RESULT_%s__' + _m_b64.b64encode(_m_serialized))
''' % (encoded, request_id)
    return source if emit_result else source.rsplit("print('__MCPY_RESULT_", 1)[0]


class SafaiaChannel:
    def __init__(self, log_write, ready=None):
        self.log_write = log_write
        self.ready = ready
        self.listener = socket.socket()
        self.listener.bind(('127.0.0.1', 0))
        self.listener.listen(2)
        self.listener.settimeout(.2)
        self.port = self.listener.getsockname()[1]
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.stop_event = threading.Event()
        self.connected = threading.Event()
        self.changed = threading.Condition()
        self.serial = threading.Lock()
        self._polling = self._foreground_waiting = False
        self.client = None
        self.pid = None
        self.pending = None
        self.line_buffer = ''
        self.last_error = None
        self.thread = threading.Thread(target=self._accept, daemon=True)
        self.discovery = threading.Thread(target=self._discover, daemon=True)

    def start(self, pid):
        if self.pid is not None:
            if self.pid != pid:
                raise ValueError('Safaia 通道已经绑定其他游戏进程')
            return
        self.pid = pid
        self.thread.start()
        self.discovery.start()

    def _discover(self):
        payload = json.dumps({'ip': '127.0.0.1', 'port': self.port}).encode('utf-8')
        while not self.stop_event.is_set():
            if not self.connected.is_set():
                try:
                    for endpoint in owned_udp_endpoints(self.pid):
                        self.udp.sendto(payload, endpoint)
                except (OSError, psutil.Error):
                    pass
            self.stop_event.wait(.5)

    def _accept(self):
        while not self.stop_event.is_set():
            try:
                client, _ = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                client.settimeout(5)
                port = None
                for _ in range(8):
                    kind, payload = recv_frame(client)
                    if kind != 3:
                        continue
                    config = json.loads(payload.decode('utf-8'))
                    port = config.get('connect_port')
                    if isinstance(port, str) and port.isdecimal():
                        port = int(port)
                    if port is not None or owns_tcp_connection(self.pid, client):
                        break
                owned = owned_udp_ports(self.pid)
                if not (type(port) is int and port in owned) and not owns_tcp_connection(self.pid, client):
                    self.last_error = 'Safaia 握手端口不属于此游戏进程 (reported=%r, owned=%r)' % (port, sorted(owned))
                    client.sendall(frame(49, '{"notify":"notify_block"}'))
                    continue
                client.sendall(frame(48, '{"notify":"pass"}'))
                client.settimeout(.2)
                with self.changed:
                    if self.client:
                        self.client.close()
                    self.client = client
                    self.last_error = None
                    self.line_buffer = ''
                    self.connected.set()
                    self.changed.notify_all()
                self._read(client)
            except (OSError, ValueError, ConnectionError, psutil.Error) as exc:
                self.last_error = 'Safaia 握手失败: ' + type(exc).__name__
            finally:
                with self.changed:
                    if self.client is client:
                        self.client = None
                        self.pending = None
                        self.connected.clear()
                        self.changed.notify_all()
                client.close()

    def _read(self, client):
        while not self.stop_event.is_set():
            try:
                kind, payload = recv_frame(client)
            except socket.timeout:
                continue
            if kind == 4:
                text = payload.decode('utf-8', errors='replace')
                self.log_write(text)
                with self.changed:
                    if self.pending:
                        self.line_buffer = (self.line_buffer + text)[-MAX_RESULT * 2:]
                        marker = self.pending['marker']
                        while '\n' in self.line_buffer:
                            line, self.line_buffer = self.line_buffer.split('\n', 1)
                            if self._consume_reply(line, marker):
                                break
                        # Safaia的完整print回执可以独占一帧且没有换行；通过完整解码判断结束，
                        # 不等待下一条游戏日志，也不放行尚未取得有效结果的请求。
                        if self.pending and self.pending['result'] is None:
                            self._consume_reply(self.line_buffer, marker)
            elif kind == 32:
                break

    def _consume_reply(self, line, marker):
        """在changed锁内只接纳带当前标记、完整Base64及JSON合同的回执。"""
        position = line.find(marker)
        if position < 0:
            return False
        suffix = line[position + len(marker):].strip()
        match = re.match(r'([A-Za-z0-9+/]+={0,2})', suffix)
        if not match:
            return False
        remainder = suffix[match.end():].lstrip()
        if remainder and not remainder.startswith('['):
            return False
        candidate = match.group(1)
        try:
            decoded = json.loads(base64.b64decode(candidate, validate=True).decode('utf-8'))
        except (binascii.Error, ValueError, UnicodeError):
            return False
        if not isinstance(decoded, dict) or not {'stdout', 'stderr', 'value', 'error'} <= decoded.keys():
            return False
        self.pending['result'] = candidate
        if self.pending.get('timed_out'):
            self.pending = None
        self.changed.notify_all()
        return True

    def execute(self, code, side='client', timeout=12, *, background=False):
        if side not in ('client', 'server'):
            raise ValueError('执行侧必须为 client 或 server')
        if not isinstance(code, str) or not code.strip() or len(code.encode('utf-8')) > MAX_CODE:
            raise ValueError('代码必须是非空 UTF-8 文本且不超过 32 KiB')
        # Safaia connects before the game Python systems initialize.
        # Sending then can lose the result and permanently occupy this channel.
        if self.ready is not None and not self.ready():
            return {'state': 'unavailable', 'side': side, 'code': 'world_not_ready',
                    'error': '世界尚未就绪，请等待加载完成；此请求未发送到游戏'}
        if background and self._foreground_waiting:
            raise ValueError('已有游戏脚本正在执行')
        acquired = self.serial.acquire(blocking=False)
        if not acquired and not background and self._polling:
            self._foreground_waiting = True
            try:
                acquired = self.serial.acquire(timeout=.4)
            finally:
                self._foreground_waiting = False
        if not acquired:
            raise ValueError('已有游戏脚本正在执行')
        self._polling = background
        try:
            if self.pending is not None:
                raise ValueError('上一请求结果未知，等待其完成或重新启动会话')
            request_id = uuid.uuid4().hex
            marker = '__MCPY_RESULT_' + request_id + '__'
            with self.changed:
                if not self.client:
                    return {'state': 'unavailable', 'side': side, 'request_id': request_id,
                            'error': self.last_error or '游戏 Safaia 调试连接尚未就绪'}
                self.pending = {'marker': marker, 'result': None}
                self.line_buffer = ''
                try:
                    self.client.sendall(frame(22 if side == 'client' else 23,
                                              script_request(code, request_id)))
                except OSError:
                    self.pending = None
                    return {'state': 'unavailable', 'side': side, 'request_id': request_id,
                            'error': '游戏调试连接已断开'}
                deadline = time.monotonic() + timeout
                while self.pending and self.pending['result'] is None and self.client and not self.stop_event.is_set():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self.changed.wait(remaining)
                raw = self.pending['result'] if self.pending else None
                if raw is not None or not self.client or self.stop_event.is_set():
                    self.pending = None
                else:
                    self.pending['timed_out'] = True
            if raw is None:
                return {'state': 'unknown' if self.connected.is_set() else 'unavailable',
                        'side': side, 'request_id': request_id,
                        'error': '执行结果未在时限内返回；不要自动重试'}
            if len(raw) > MAX_RESULT:
                return {'state': 'failed', 'side': side, 'request_id': request_id,
                        'error': '执行结果超过 256 KiB'}
            try:
                data = json.loads(base64.b64decode(raw).decode('utf-8'))
            except (ValueError, UnicodeError):
                return {'state': 'failed', 'side': side, 'request_id': request_id,
                        'error': '游戏返回的执行结果无效'}
            return {'state': 'failed' if data.get('error') else 'completed',
                    'side': side, 'request_id': request_id, **data}
        finally:
            self._polling = False
            self.serial.release()

    def close(self):
        joiner = getattr(self, 'local_join', None)
        if joiner:
            joiner.stop.set()
        self.stop_event.set()
        with self.changed:
            if self.client:
                self.client.close()
            self.pending = None
            self.changed.notify_all()
        self.listener.close()
        self.udp.close()
        for thread in (self.thread, self.discovery):
            if thread.is_alive():
                thread.join(timeout=1)
        if joiner:
            joiner.close()


class _ControlHandler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(20)
        try:
            size = struct.unpack('!I', recv_exact(self.request, 4))[0]
            if size > MAX_CODE * 2 + 4096:
                raise ValueError('控制请求过大')
            request = json.loads(recv_exact(self.request, size).decode('utf-8'))
            if request.get('token') != self.server.token:
                raise ValueError('会话控制凭据无效')
            if self.server.mode == 'network':
                from ..runtime.groups import is_local_guest
                from . import sessions
                guest = (self.server.project is not None and self.server.session is not None
                         and is_local_guest(self.server.project, sessions.read(self.server.project, self.server.session)))
                if request.get('side', 'client') != 'client' or (request.get('action') == 'reload' and not guest):
                    raise ValueError('网络会话仅支持客户端调试；本地联调客机通过联调组更新')
                if request.get('action') == 'reload' and guest:
                    from ..runtime.groups import membership
                    group = membership(self.server.project, self.server.session)
                    if not group or not group.get('connection_verified') or request.get('kind') != 'python':
                        raise ValueError('客机尚未确认加入指定主机，或请求了未支持的资源热更')
            if getattr(self.server.channel, 'joining', False) is True:
                raise ValueError('客机正在自动加入，请等待连接校验完成后再执行调试操作。')
            if request.get('action') == 'lobby' and getattr(self.server, 'lobby', None):
                result = self.server.lobby.call(request['operation'], request['options'])
            elif request.get('action') == 'lobby-poll' and getattr(self.server, 'lobby_guest', False):
                from ..runtime.lobby.transport import script
                result = self.server.channel.execute(script('client', request['packet']), 'client',
                                                     timeout=2, background=True)
            elif request.get('action') == 'execute':
                options = {'condition': request['condition']} if request.get('condition') is not None else {}
                if options and not hasattr(self.server.channel, 'submit'):
                    raise ValueError('此会话不支持客户端 Python 等待条件')
                result = self.server.channel.execute(request.get('code'), request.get('side', 'client'), **options)
            elif request.get('action') in ('submit', 'python-result', 'python-cancel', 'python-status'):
                channel = self.server.channel
                if not hasattr(channel, 'submit'):
                    raise ValueError('此会话没有启动器客户端 Python 请求通道')
                if request.get('side', 'client') != 'client':
                    raise ValueError('请求队列只支持客户端，服务端请使用原有 runtime py --side server')
                if request['action'] == 'submit':
                    result = channel.submit(request.get('code'), request.get('condition'), request.get('request_id'))
                elif request['action'] == 'python-status':
                    result = channel.status()
                else:
                    result = channel.request(request.get('request_id'), cancel=request['action'] == 'python-cancel')
            elif request.get('action') == 'reload':
                if getattr(self.server, 'lobby', None) or getattr(self.server, 'lobby_guest', False):
                    raise ValueError('仿真运行副本需要重启后重新装配')
                from .hot_reload import reload_code
                source = request.get('source')
                source = base64.b64decode(source, validate=True) if source is not None else None
                code = reload_code(request.get('kind'), request.get('target'), source)
                side = request.get('side', 'client')
                if side == 'server' and request.get('kind') != 'python':
                    raise ValueError('服务端热更仅支持 Python 模块')
                result = self.server.channel.execute(code, side)
            elif request.get('action') == 'input' and self.server.input_manager is not None:
                result = self.server.input_manager.dispatch(request.get('method'), request.get('parameters', {}))
            else:
                raise ValueError('未知的会话操作')
        except (OSError, ValueError, KeyError, UnicodeError) as exc:
            result = {'state': 'failed', 'error': str(exc)}
        except Exception:
            result = {'state': 'failed', 'error': '游戏调试通道内部错误'}
        payload = json.dumps(result, ensure_ascii=True, allow_nan=False).encode('utf-8')
        if len(payload) <= MAX_RESULT * 2:
            self.request.sendall(struct.pack('!I', len(payload)) + payload)


class RuntimeControlServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, channel, token, project=None, session=None, mode='local'):
        self.channel, self.token, self.mode = channel, token, mode
        self.project, self.session = project, session
        self.input_manager = None
        if project is not None and session is not None:
            from .host_input import HostInputManager
            self.input_manager = HostInputManager(channel, project, session)
        super().__init__(('127.0.0.1', 0), _ControlHandler)
        self.thread = threading.Thread(target=self.serve_forever, kwargs={'poll_interval': .1}, daemon=True)

    def start(self):
        self.thread.start()

    def close(self):
        if self.input_manager is not None:
            self.input_manager.close()
        self.shutdown()
        self.server_close()
        self.thread.join(timeout=1)


def control_request(project, session, action, **options):
    from . import sessions
    from .processes import checked_process
    directory = sessions.session_path(project, session)
    data = sessions.read(project, session)
    if data['state'] != 'running' or not data.get('worker') or not checked_process(data['worker']):
        raise ValueError('游戏会话没有运行中的调试 worker')
    path = directory / 'control.json'
    if not path.is_file():
        raise ValueError('此会话没有运行时调试通道；请更新 CLI 后重新启动游戏')
    settings = json.loads(path.read_text(encoding='utf-8'))
    if action == 'reload' and options.get('kind') == 'python' and options.get('side') == 'server':
        sides = settings.get('python_reload_sides')
        if not isinstance(sides, list) or 'server' not in sides:
            raise ValueError('当前 worker 不支持服务端 Python 热更；请正常保存并重启此会话。未发送执行请求。')
    payload = json.dumps({'token': settings['token'], 'action': action, **options},
                         ensure_ascii=True).encode('utf-8')
    if len(payload) > MAX_CODE * 2 + 4096:
        raise ValueError('控制请求过大')
    with socket.create_connection(('127.0.0.1', settings['port']), timeout=3) as client:
        client.settimeout(18)
        client.sendall(struct.pack('!I', len(payload)) + payload)
        size = struct.unpack('!I', recv_exact(client, 4))[0]
        if size > MAX_RESULT * 2:
            raise ValueError('调试结果过大')
        return json.loads(recv_exact(client, size).decode('utf-8'))
