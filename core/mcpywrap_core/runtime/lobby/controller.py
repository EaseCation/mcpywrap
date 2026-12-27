"""Single-writer host store. No game code, payment service or network access."""
import hashlib
from collections import deque
import json
from pathlib import Path
import sqlite3
import time
import uuid

from ...lobby.config import LobbyConfig
from ...lobby.contracts import CODE6_DELAY_MS, KEY_LIMIT, STORAGE_CODES, VALUE_CHARS

_SCHEMA = """
CREATE TABLE IF NOT EXISTS environment (
    id INTEGER PRIMARY KEY CHECK(id=1), identity TEXT, epoch INTEGER, revision INTEGER);
CREATE TABLE IF NOT EXISTS storage (
    uid INTEGER, key TEXT, value TEXT NOT NULL, version INTEGER NOT NULL, PRIMARY KEY(uid,key));
CREATE TABLE IF NOT EXISTS orders (
    order_id INTEGER PRIMARY KEY, uid INTEGER, timestamp INTEGER, cmd TEXT, shipped INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS requests (
    request_id TEXT PRIMARY KEY, signature TEXT, epoch INTEGER, state TEXT, result TEXT);
CREATE TEMP TABLE faults (
    id INTEGER PRIMARY KEY, uid INTEGER, operation TEXT, code INTEGER, remaining INTEGER);
CREATE TEMP TABLE bindings (
    uid INTEGER PRIMARY KEY, session TEXT UNIQUE, entity_id TEXT UNIQUE);
"""


def _encode(value):
    try:
        return json.dumps(value, allow_nan=False, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError('存储值必须是合法 JSON') from exc


def value_size(value):
    text = _encode(value)
    return {'serialized_chars': len(text), 'utf8_bytes': len(text.encode('utf-8'))}


def _key(key):
    if not isinstance(key, str) or not 1 <= len(key) <= KEY_LIMIT:
        raise ValueError('存储键长度应为 1 到 64 个字符')
    return key


class LobbyController:
    """One worker thread owns the connection and serializes requests in arrival order."""

    def __init__(self, path, config=None, *, reset=False):
        path = Path(path)
        self.config = config or LobbyConfig(path.parent)
        self._pending = {}
        self.players = {p.uid: p for p in self.config.players}
        self.owner = next(p.uid for p in self.players.values() if p.role == self.config.owner)
        identity = _encode([self.config.schema_version, self.config.sdk, self.config.mod_id,
                            {p.role: [p.uid, p.name] for p in self.players.values()}])
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=0)
        try:
            # Keep the exclusive file lock across commits, including across processes.
            self.db.execute('PRAGMA locking_mode=EXCLUSIVE')
            self.db.executescript('BEGIN EXCLUSIVE;\n' + _SCHEMA)
            with self.db:
                previous = self.db.execute('SELECT identity, epoch FROM environment').fetchone()
                if previous and previous[0] != identity and not reset:
                    raise ValueError('lobby_runtime_identity_mismatch')
                self.epoch = previous[1] + 1 if previous else 1
                if previous and reset:
                    self.db.execute('DELETE FROM storage')
                    self.db.execute('DELETE FROM orders')
                    self.db.execute('DELETE FROM requests')
                    self.db.execute('DELETE FROM environment')
                if previous and not reset:
                    self.db.execute('UPDATE environment SET epoch=?', (self.epoch,))
                else:
                    self.db.execute('INSERT INTO environment VALUES(1,?,?,0)', (identity, self.epoch))
                    if self.config.op_config:
                        self._apply(0, {'op_config': json.loads(self.config.op_config.read_text('utf-8-sig'))})
        except BaseException:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self.db.close()

    def _uid(self, uid, *, player=False):
        if type(uid) is not int or (uid not in self.players and (uid != 0 or player)):
            raise ValueError('未知的大厅 UID')

    def bind(self, uid, session, entity_id):
        self._uid(uid, player=True)
        if not all(isinstance(s, str) and s for s in (session, entity_id)):
            raise ValueError('无效会话或实体')
        with self.db:
            self.db.execute('DELETE FROM bindings WHERE uid=?', (uid,))
            self.db.execute('INSERT INTO bindings VALUES(?,?,?)', (uid, session, entity_id))

    def unbind(self, session):
        with self.db:
            self.db.execute('DELETE FROM bindings WHERE session=?', (session,))

    def player_uid(self, entity_id):
        row = self.db.execute('SELECT uid FROM bindings WHERE entity_id=?', (entity_id,)).fetchone()
        return row[0] if row else None

    def bindings(self):
        return {uid: dict(session=sid, entity_id=eid) for uid, sid, eid in
                self.db.execute('SELECT uid,session,entity_id FROM bindings')}

    def reconcile(self, bindings):
        if bindings == self.bindings():
            return
        with self.db:
            self.db.execute('DELETE FROM bindings')
            for uid, item in bindings.items():
                self._uid(uid, player=True)
                self.db.execute('INSERT INTO bindings VALUES(?,?,?)', (uid, item['session'], item['entity_id']))

    def transfer(self, uid):
        self._uid(uid, player=True)
        online = self.bindings()
        if uid == self.owner or uid not in online:
            raise ValueError('房主未改变或目标离线')
        old, self.owner = self.owner, uid
        return dict(newUid=uid, oldUid=old, newEntityId=online[uid]['entity_id'],
                    oldEntityId=online.get(old, {}).get('entity_id'))

    def status(self):
        # Observation must never consume a simulated read/query failure.
        return dict(room=self.room_info(), bindings=self.bindings(),
                    sqlite=dict(state='open', epoch=self.epoch, revision=self.revision, single_writer=True),
                    faults=[dict(uid=u, operation=o, code=c, count=n) for u, o, c, n in self.db.execute(
                        'SELECT uid,operation,code,remaining FROM faults ORDER BY id')],
                    pending_orders=[dict(uid=u, order_id=k, cmd=c) for u, k, c in self.db.execute(
                        'SELECT uid,order_id,cmd FROM orders WHERE shipped=0 ORDER BY order_id')])

    def room_info(self):
        entities = dict(self.db.execute('SELECT uid,entity_id FROM bindings'))
        return dict(roomId=self.config.room_id, modId=self.config.mod_id, playerCount=len(entities),
                    maxCount=self.config.max_count, ownerEntityId=entities.get(self.owner), ownerUid=self.owner)

    @property
    def revision(self):
        return self.db.execute('SELECT revision FROM environment').fetchone()[0]

    def _transaction(self, request_id, epoch, payload, operation):
        if epoch is not None and (type(epoch) is not int or epoch != self.epoch):
            raise ValueError('lobby_runtime_identity_mismatch')
        if request_id is None:
            request_id = uuid.uuid4().hex
        if not isinstance(request_id, str) or not request_id:
            raise ValueError('需要非空 request_id')
        signature = hashlib.sha256(_encode(payload).encode()).hexdigest()
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            row = self.db.execute('SELECT signature,result FROM requests WHERE request_id=?',
                                  (request_id,)).fetchone()
            if row:
                if row[0] != signature:
                    raise ValueError('lobby_request_id_conflict')
                return json.loads(row[1])
            result = operation()
            state = ('failed' if result is None else 'conflict' if isinstance(result, dict)
                     and result.get('code', 0) else 'committed')
            self.db.execute('INSERT INTO requests VALUES (?,?,?,?,?)',
                            (request_id, signature, self.epoch, state, _encode(result)))
        return result

    def receipt(self, request_id):
        row = self.db.execute('SELECT epoch,state,result FROM requests WHERE request_id=?',
                              (request_id,)).fetchone()
        if row:
            return dict(request_id=request_id, epoch=row[0], state=row[1], result=json.loads(row[2]))

    def inject_fault(self, uid, code, *, count=1, operation='storage.set', experimental=False):
        self._uid(uid)
        if type(count) is not int or count <= 0:
            raise ValueError('故障次数必须是正整数')
        if operation not in ('storage.get', 'storage.set', 'orders.query'):
            raise ValueError('未知操作')
        if code is not None and (operation != 'storage.set' or type(code) is not int or
                                 code not in ((2, 5, 6) if experimental else (2, 5))):
            raise ValueError('不支持的故障模式，code=6 需要 experimental=True')
        with self.db:
            self.db.execute('INSERT INTO faults(uid,operation,code,remaining) VALUES(?,?,?,?)',
                            (uid, operation, code, count))

    def _fault(self, uid, operation):
        row = self.db.execute('SELECT id,code FROM faults WHERE uid=? AND operation=? ORDER BY id LIMIT 1',
                              (uid, operation)).fetchone()
        if not row:
            return 0
        self.db.execute('UPDATE faults SET remaining=remaining-1 WHERE id=?', (row[0],))
        self.db.execute('DELETE FROM faults WHERE remaining=0')
        return row[1]

    def _data(self, uid, keys):
        entries = []
        for key in keys:
            row = self.db.execute('SELECT value FROM storage WHERE uid=? AND key=?',
                                  (uid, _key(key))).fetchone()
            if row:
                entries.append({'key': key, 'value': json.loads(row[0])})
        return {'data': entries}

    def read(self, uid, keys):
        self._uid(uid)
        with self.db:
            if self._fault(uid, 'storage.get') is None:
                return None
            return {'entity': self._data(uid, keys)}

    def versions(self, uid):
        self._uid(uid)
        return dict(self.db.execute('SELECT key,version FROM storage WHERE uid=?', (uid,)))

    def _apply(self, uid, values):
        for key, value in values.items():
            if key in self.config.sort_keys and (type(value) is not int or not -2**63 <= value < 2**63):
                raise ValueError('排序值必须是有符号 64 位整数')
            text = _encode(value)
            if len(text) > VALUE_CHARS:
                raise ValueError(f'存储值超过字符上限 {value_size(value)}')
            self.db.execute('INSERT INTO storage VALUES(?,?,?,1) ON CONFLICT(uid,key) DO UPDATE '
                            'SET value=excluded.value,version=version+1', (uid, _key(key), text))
        if values:
            self.db.execute('UPDATE environment SET revision=revision+1')

    def update_op_config(self, value, *, request_id=None, epoch=None):
        def apply():
            self._apply(0, {'op_config': value})
            return self.revision
        return self._transaction(request_id, epoch, ['op_config', value], apply)

    def create_order(self, uid, cmd, *, request_id=None, epoch=None):
        self._uid(uid, player=True)
        if not isinstance(cmd, str) or not cmd.strip():
            raise ValueError('缺少商品指令')

        def create():
            return self.db.execute('INSERT INTO orders(uid,timestamp,cmd) VALUES(?,?,?)',
                                   (uid, int(time.time()), cmd)).lastrowid
        return self._transaction(request_id, epoch, ['orders.create', uid, cmd], create)

    def orders(self, uid):
        self._uid(uid, player=True)
        with self.db:
            if self._fault(uid, 'orders.query') is None:
                return None
            rows = self.db.execute('SELECT order_id,timestamp,cmd FROM orders WHERE uid=? AND shipped=0 '
                                   'ORDER BY order_id', (uid,))
            return {'entity': {'orders': [dict(order_id=k, timestamp=t, cmd=c, product_count=1)
                                          for k, t, c in rows]}}

    def write(self, uid, entities=(), *, order_id=None, expected_versions=None, request_id=None, epoch=None):
        """One atomic attempt. Versions and transport receipts never enter the SDK response."""
        self._uid(uid)
        if order_id is not None and (type(order_id) is not int or not 0 < order_id < 2**63):
            raise ValueError('无效订单 ID')
        values = {}
        for item in entities:
            if not isinstance(item, dict) or 'value' not in item:
                raise ValueError('存储条目需要 key/value')
            key = _key(item.get('key'))
            if key in values or (uid == 0 and key == 'op_config'):
                raise ValueError('重复键或仿真器保留键 ' + key)
            values[key] = item['value']
        if expected_versions is not None and (not isinstance(expected_versions, dict)
                or any(type(v) is not int or v < 0 for v in expected_versions.values())):
            raise ValueError('无效存储版本')

        def commit():
            code = self._fault(uid, 'storage.set')
            if code is None:
                return None
            if not code and order_id is not None and not self.db.execute(
                    'SELECT 1 FROM orders WHERE order_id=? AND uid=? AND shipped=0', (order_id, uid)).fetchone():
                code = 5
            if not code and expected_versions is not None:
                current = self.versions(uid)
                if any(current.get(k, 0) != expected_versions.get(k, 0) for k in values):
                    code = 2
            if not code:
                self._apply(uid, values)
                if order_id is not None:
                    self.db.execute('UPDATE orders SET shipped=1 WHERE order_id=? AND uid=?', (order_id, uid))
            return dict(code=code, message=STORAGE_CODES.get(code, 'throttled') if code else '',
                        entity=self._data(uid, values))

        payload = ['storage.set', uid, order_id, values, expected_versions]
        return self._transaction(request_id, epoch, payload, commit)

    def _enqueue(self, uid, schedule, action):
        """A conflict callback and its next getter stay ahead of later reads for this UID."""
        self._uid(uid)
        queue = self._pending.setdefault(uid, deque())

        def run():
            retry = None
            try:
                retry = action()
            finally:
                if retry is None:
                    queue.popleft()
                    if queue:
                        queue[0]()
                    else:
                        del self._pending[uid]
            if retry is not None:
                schedule(retry, run)

        queue.append(lambda: schedule(0, run))
        if len(queue) == 1:
            queue[0]()

    def submit_read(self, callback, uid, keys, *, schedule):
        keys = tuple(keys)

        def deliver():
            callback(self.read(uid, keys))

        self._enqueue(uid, schedule, deliver)

    def submit(self, callback, uid, orderId=None, entitiesGetter=None, *, schedule, expected_versions=None):
        """Test driver for the asynchronous boundary. schedule(delay_ms, function) queues a turn."""
        remaining = self.config.max_retries
        versions = expected_versions

        def attempt():
            nonlocal remaining, versions
            entities = entitiesGetter() if entitiesGetter is not None else []
            result = self.write(uid, entities, order_id=orderId, expected_versions=versions)
            code = result['code'] if result else None
            if code == 2:
                versions = self.versions(uid)
            callback(result)
            if code in (2, 6):
                if remaining == 0:
                    raise ValueError('lobby_retry_budget_exhausted')
                remaining -= 1
                return CODE6_DELAY_MS if code == 6 else 0

        self._enqueue(uid, schedule, attempt)
