"""Verify the built OpenGL capture DLL and injector without loading Windows binaries."""
import hashlib
import json
from pathlib import Path
import struct

from build_gl_capture import TRACKED_SOURCES, normalized_source_hash


def verify_pe_x64(binary):
    assert binary[:2] == b'MZ'
    header = struct.unpack_from('<I', binary, 0x3c)[0]
    assert binary[header:header + 4] == b'PE\0\0'
    assert struct.unpack_from('<H', binary, header + 4)[0] == 0x8664


def main():
    root = Path(__file__).resolve().parents[1]
    payload = root / 'desktop/mcpywrap_assets/gl_capture'
    manifest = json.loads((payload / 'manifest.json').read_text(encoding='utf8'))
    assert manifest['gl_capture_protocol'] == 1 and manifest['architecture'] == 'x64'

    dll_bytes = (payload / 'mcpy-gl-capture.dll').read_bytes()
    inj_bytes = (payload / 'mcpy-gl-injector.exe').read_bytes()
    assert hashlib.sha256(dll_bytes).hexdigest() == manifest['dll_sha256']
    assert hashlib.sha256(inj_bytes).hexdigest() == manifest['injector_sha256']
    verify_pe_x64(dll_bytes)
    verify_pe_x64(inj_bytes)

    source_dir = root / 'native/gl_capture'
    expected_sources = {rel: normalized_source_hash(source_dir / rel) for rel in TRACKED_SOURCES}
    assert manifest['sources'] == expected_sources
    print('Windows OpenGL capture helper: x64, protocol and hashes verified')


if __name__ == '__main__':
    main()
