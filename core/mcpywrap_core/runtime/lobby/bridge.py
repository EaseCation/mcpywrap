"""Per-host worker. All SQLite work and sliced Safaia exchanges run off the lifecycle loop."""
from concurrent.futures import Future, TimeoutError
from pathlib import Path
from queue import Queue, Empty, Full
from threading import Event, Thread
from collections import deque
import time
import uuid

from ...engines.host import EngineError
from ...lobby.contracts import CODE6_DELAY_MS, COMPANION_UUID, MODULE_UUID
from ...utils.locks import directory_lock
from .. import storage
from .controller import LobbyController
from .plan import environment_path, load
from .service import Service, bindings
from .transport import CAPACITY, Pipe, script


class Peer:
    def __init__(self, session, side, epoch):
        self.session, self.side = session, side
        self.pipe = Pipe(epoch)
        self.turn = 0
        self.packet = self.result = None
        self.replies = deque()
        self.last_seen = 0


class LobbyBridge:
    def __init__(self, project, session, recipe, engine):
        self.project, self.session, self.recipe = Path(project), session, recipe
        self.directory = self.project/'.runtime/sessions'/session
        self.thread = Thread(target=self._run, name='lobby-host', daemon=True)
        self.initialized, self.closed = Future(), Event()
        self.commands = Queue(CAPACITY)
        self.channel = self.failure = self.inflight = None
        self.reread = None
        self.verified = False
        self.peers = {}
        self.guest = None
        self.summary = dict(enabled=True, protocol=1, sdk='3.10', engine=engine, state='starting',
                            simulation=True, platform_verified=False, bootstrap='pending',
                            environment=recipe['directory'], transport='waiting_world_ready')

    def __enter__(self):
        self.thread.start()
        try:
            self.snapshot = self.initialized.result(15)
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self.closed.set()
        self.thread.join(timeout=5)

    def configure(self, record):
        self.identity = record['fingerprint']
        self.entries = {str(i) for i, entry in enumerate(record['entries']) if entry[0].endswith('/modMain.py')}
        storage.write(self.directory/'lobby-plan.json',
                      {k: record[k] for k in ('fingerprint', 'source_fingerprint', 'overlay_fingerprint', 'entries')})

    def start(self, channel):
        if self.channel is None:
            self.started = time.monotonic()
            self.channel = channel

    def call(self, action, options):
        if self.failure:
            raise self.failure
        future = Future()
        try:
            self.commands.put_nowait((action, options, future))
        except Full:
            raise ValueError('lobby_transport_busy') from None
        try:
            return future.result(14)
        except TimeoutError:
            cancelled = future.cancel()
            return dict(ok=False, state='cancelled' if cancelled else 'unknown',
                        request_id=options.get('request_id'), error='大厅请求超时，请先查询回执')

    def _run(self):
        try:
            config = load(self.project, self.recipe)
            path = environment_path(self.project, self.recipe['directory'])
            with directory_lock(path.parent/'writer'), LobbyController(
                    path, config, reset=self.recipe['reset']) as self.db:
                self.service = Service(self.db, self.session, self.directory)
                self.initialized.set_result(dict(
                    epoch=self.db.epoch, room=self.db.room_info(), max_retries=config.max_retries,
                    delay=CODE6_DELAY_MS/1000., session=self.session,
                    companion=str(uuid.uuid5(uuid.UUID(COMPANION_UUID), str(self.project))),
                    module=str(uuid.uuid5(uuid.UUID(MODULE_UUID), str(self.project)))))
                self._loop()
        except Exception as exc:
            if not self.initialized.done():
                self.initialized.set_exception(exc)
            else:
                self.failure = exc if isinstance(exc, EngineError) else EngineError(str(exc), 'lobby_bootstrap_failed')
                self.summary = dict(self.summary, state='failed', error=str(exc), code=self.failure.code)
                storage.write(self.directory/'bootstrap-report.json', self.summary)

    def _command(self, action, opts, future):
        if not future.set_running_or_notify_cancel():
            return
        try:
            if action == 'status':
                result = dict(self.db.status(), lobby=self.summary, audit=list(self.service.audit),
                              pending_requests=sum((p.result or {}).get('pending', 0) for p in self.peers.values()))
            else:
                if action != 'receipt' and self.summary['state'] != 'ready':
                    raise ValueError('lobby_not_ready')
                if self.inflight and action in ('buy', 'event', 'host'):
                    raise ValueError('lobby_transport_busy')
                if self.reread and action == 'config':
                    raise ValueError('lobby_transport_busy')
                count = len(self.service.events)
                result = self.service.command(action, opts)
                if opts.get('request_id'):
                    result['request_id'] = opts['request_id']
                if result.get('reread'):
                    self.reread = (None, future, result)
                    return
                if len(self.service.events) > count:
                    self.inflight = self.service.events[-1], future, result
                    return
            future.set_result(result)
        except Exception as exc:
            future.set_result(dict(ok=False, state='failed', error=str(exc)))

    def _sessions(self):
        from .. import groups
        sessions = {'host': self.session}
        if len(self.db.players) == 2:
            group = groups.membership(self.project, self.session)
            if group and group['members'][0]['session'] == self.session and not groups._cancelled(group):
                current = groups.status(self.project, group['group'])
                if current['connection_verified'] and current['members'][1].get('world_ready'):
                    sessions['guest'] = current['members'][1]['session']
        return sessions

    def _loop(self):
        server = self.peers['server'] = Peer(self.session, 'server', self.db.epoch)
        self.peers['host'] = Peer(self.session, 'client', self.db.epoch)
        index = 0
        while not self.closed.wait(.06):
            if self.channel is not None:
                sessions = self._sessions()
                guest = sessions.get('guest')
                if guest:
                    # Keep turn/fragment state across a temporarily unverified
                    # observation, but never across a replacement process.
                    if not self.guest or self.guest.session != guest:
                        self.guest = Peer(guest, 'client', self.db.epoch)
                    self.peers['guest'] = self.guest
                else:
                    self.peers.pop('guest', None)
                roster = (server.result or {}).get('roster', {})
                self.db.reconcile(bindings(self.db.players, sessions, roster))
                self._publish(sessions)
            for _ in range(8):
                try:
                    item = self.commands.get_nowait()
                except Empty:
                    break
                self._command(*item)
            if self.channel is None:
                continue
            peers = list(self.peers.values())
            peer = peers[index % len(peers)]
            index += 1
            self._step(peer)

    def _publish(self, sessions):
        now = time.monotonic()
        bound = self.db.bindings()
        reports = {role: p.result for role, p in self.peers.items() if p.result}
        for role, info in reports.items():
            required = self.entries | {'companion', 'server' if role == 'server' else 'client'}
            if not required.issubset(info['entries']):
                raise EngineError('未观察到受控业务入口或 companion：' + role, 'lobby_bootstrap_order_violation')
        if 'server' in reports and 'host' in reports:
            self.verified = True
        if not self.verified and now - self.started > 60:
            raise EngineError('世界就绪后未能验证大厅屏障', 'lobby_bootstrap_failed')
        connected = self.verified and all(p.result and now - p.last_seen < 6 for p in self.peers.values())
        for uid in bound:
            role = self.db.players[uid].role
            if reports.get(role, {}).get('ui'):
                self.service.login(uid)
        ready = connected and len(bound) == len(self.db.players) == len(sessions)
        summary = dict(self.summary, state='ready' if ready else 'syncing',
                       bootstrap='verified' if self.verified else 'pending',
                       transport='connected' if connected else 'connecting',
                       room_id=self.db.config.room_id, owner_uid=self.db.owner, players_bound=len(bound),
                       identity=self.identity, entries={k: v['entries'] for k, v in reports.items()},
                       ui_ready={k: v['ui'] for k, v in reports.items() if k != 'server'},
                       errors={k: v['errors'] for k, v in reports.items() if v.get('errors')})
        if summary != self.summary:
            self.summary = summary
            storage.write(self.directory/'bootstrap-report.json', summary)

    def _finish_event(self, item, report):
        self.service.record(dict(session=self.session, notification=report, payload=item[0][1]))
        if self.inflight and self.inflight[0] is item:
            _, future, result = self.inflight
            self.inflight = None
            future.set_result(dict(result, notification=report))

    def _step(self, peer):
        if peer.packet is None:
            if peer.replies and not peer.pipe.outgoing:
                peer.pipe.send(peer.replies.popleft())
            event = None
            if peer.side == 'server' and self.service.events:
                item = self.service.events[0]
                if self.db.bindings().get(item[1]) == item[2]:
                    event = item[0]
                else:
                    self._finish_event(self.service.events.popleft(), dict(state='stale_player'))
            reread = peer.side == 'server' and self.reread is not None and self.reread[0] is None
            if reread:
                self.reread = (peer.turn+1, self.reread[1], self.reread[2])
            peer.packet = dict(epoch=self.db.epoch, identity=self.identity, turn=peer.turn+1, reread=reread,
                               frame=peer.pipe.frame(), room=self.db.room_info(), event=event,
                               entities={v['entity_id']: u for u, v in self.db.bindings().items()})
        try:
            if peer.session == self.session:
                result = self.channel.execute(script(peer.side, peer.packet), peer.side, timeout=2, background=True)
            else:
                from ...mcstudio.runtime_debug import control_request
                result = control_request(self.project, peer.session, 'lobby-poll', packet=peer.packet, side='client')
        except (ValueError, OSError):
            return  # busy or disconnected; same turn is idempotent
        if result.get('state') in ('unavailable', 'unknown') or result.get('error') in (
                '已有游戏脚本正在执行', '上一请求结果未知，等待其完成或重新启动会话'):
            return
        if result.get('state') != 'completed':
            if peer.session != self.session and peer.session != self._sessions().get('guest'):
                return
            error = str(result.get('error'))
            reason = next((k for k in ('lobby_runtime_identity_mismatch', 'lobby_api_not_intercepted',
                                       'lobby_bootstrap_order_violation') if k in error),
                          'lobby_bootstrap_order_violation')
            raise EngineError(peer.side + ': ' + error, reason)
        data = result['value']
        if peer.session != self.session and peer.session != self._sessions().get('guest'):
            return
        if (data['identity'], data['epoch'], data['turn']) != (self.identity, self.db.epoch, peer.turn+1):
            raise EngineError('仿真身份或序号不匹配', 'lobby_runtime_identity_mismatch')
        if peer.packet['event']:
            self._finish_event(self.service.events.popleft(), data['event'] or dict(state='failed'))
        if self.reread and peer.side == 'server' and data.get('config_read'):
            turn, future, update = self.reread
            if data['config_read']['turn'] != turn:
                raise ValueError('lobby_transport_sequence')
            self.reread = None
            future.set_result(dict(update, read=data['config_read']['read'], side='server'))
        if peer.packet['frame']:
            peer.pipe.advance()
        peer.turn += 1
        peer.last_seen = time.monotonic()
        peer.result, peer.packet = data, None
        req = peer.pipe.receive(data['frame'])
        if req:
            peer.replies.append(self.service.request(req, peer.side, peer.session))
