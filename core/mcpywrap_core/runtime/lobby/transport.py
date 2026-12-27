"""Bounded, stop-and-wait framing shared with the Python 2.7 development BP."""
import base64
import json
import zlib

CHUNK = 12000
MAX_BYTES = 16 * 1024 * 1024
CAPACITY = 128


def encode(data):
    return base64.b64encode(json.dumps(data, allow_nan=False, separators=(',', ':')).encode('ascii')).decode('ascii')


def decode(text):
    return json.loads(base64.b64decode(text).decode('ascii'))


def checksum(data):
    return zlib.crc32(data.encode('ascii')) & 0xffffffff


class Pipe(object):
    """One bounded message at a time in each direction. No implicit retries."""
    def __init__(self, epoch):
        self.epoch = epoch
        self.sequence = self.received = 0
        self.outgoing = ''
        self.offset = 0
        self.parts = []
        self.header = None

    def send(self, message):
        if self.outgoing:
            raise ValueError('lobby_transport_busy')
        data = encode(message)
        if len(data) > MAX_BYTES:
            raise ValueError('lobby_transport_too_large')
        self.sequence += 1
        self.outgoing = data
        self.crc = checksum(data)

    def frame(self):
        if not self.outgoing:
            return None
        data = self.outgoing[self.offset:self.offset + CHUNK]
        return [1, self.epoch, self.sequence, self.offset, len(self.outgoing), self.crc, data]

    def advance(self):
        self.offset += CHUNK
        if self.offset >= len(self.outgoing):
            self.outgoing = ''
            self.offset = 0

    def receive(self, frame):
        if frame is None:
            return None
        protocol, epoch, seq, offset, size, crc, part = frame
        if protocol != 1 or epoch != self.epoch:
            raise ValueError('lobby_runtime_identity_mismatch')
        if (seq != self.received + 1 or offset != len(self.parts) * CHUNK or
                not 0 <= offset < size <= MAX_BYTES or len(part) != min(CHUNK, size - offset)):
            raise ValueError('lobby_transport_sequence')
        if self.header is None:
            self.header = (size, crc)
        if self.header != (size, crc):
            raise ValueError('lobby_transport_header')
        self.parts.append(part)
        if offset + len(part) == size:
            data = ''.join(self.parts)
            if checksum(data) != crc:
                raise ValueError('lobby_transport_corrupt')
            message = decode(data)
            self.received = seq
            self.parts = []
            self.header = None
            return message


def script(side, packet):
    if side not in ('client', 'server'):
        raise ValueError('invalid side')
    # No import of the companion here. A late probe cannot install the adapter.
    return ("import mod.%s.extra%sApi as _lobby_api\n"
            "_result = _lobby_api._mcpy_lobby_exchange('%s')" %
            (side, side.title(), encode(packet)))
