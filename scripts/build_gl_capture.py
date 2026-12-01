"""Build the x64 opt-in OpenGL in-process capture DLL and injector."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

MINHOOK_C_SOURCES = (
    'minhook/src/buffer.c',
    'minhook/src/hook.c',
    'minhook/src/trampoline.c',
    'minhook/src/hde/hde64.c',
)

TRACKED_SOURCES = (
    'gl_capture.cpp',
    'gl_injector.cpp',
    'minhook/include/MinHook.h',
    'minhook/src/buffer.h',
    'minhook/src/buffer.c',
    'minhook/src/hook.c',
    'minhook/src/trampoline.h',
    'minhook/src/trampoline.c',
    'minhook/src/hde/pstdint.h',
    'minhook/src/hde/hde64.h',
    'minhook/src/hde/hde64.c',
    'minhook/src/hde/table64.h',
)


def normalized_source_hash(path):
    return hashlib.sha256(path.read_text(encoding='utf8').encode('utf8')).hexdigest()


def build_with_msvc(compiler, source_dir, dll_target, injector_target, temp):
    c_objs = []
    for rel in MINHOOK_C_SOURCES:
        src = source_dir / rel
        obj = Path(temp) / (src.stem + '.obj')
        subprocess.run([
            str(compiler), '/nologo', '/c', '/O2', '/MT', '/utf-8',
            '/I' + str(source_dir / 'minhook/include'),
            str(src), '/Fo:' + str(obj),
        ], cwd=temp, check=True)
        c_objs.append(str(obj))

    subprocess.run([
        str(compiler), '/nologo', '/std:c++17', '/EHsc', '/O2', '/MT', '/utf-8', '/LD',
        '/I' + str(source_dir / 'minhook/include'),
        str(source_dir / 'gl_capture.cpp'), *c_objs,
        '/Fe:' + str(dll_target), '/link', '/MACHINE:X64',
        'opengl32.lib', 'gdi32.lib', 'user32.lib',
    ], cwd=temp, check=True)

    subprocess.run([
        str(compiler), '/nologo', '/std:c++17', '/EHsc', '/O2', '/MT', '/utf-8',
        str(source_dir / 'gl_injector.cpp'),
        '/Fe:' + str(injector_target), '/link', '/MACHINE:X64',
    ], cwd=temp, check=True)


def build_with_mingw(compiler, source_dir, dll_target, injector_target, temp):
    gcc = compiler.with_name(compiler.name.replace('g++', 'gcc'))
    if not gcc.is_file():
        gcc = Path(shutil.which('gcc') or 'gcc').resolve()
    c_objs = []
    for rel in MINHOOK_C_SOURCES:
        src = source_dir / rel
        obj = Path(temp) / (src.stem + '.o')
        subprocess.run([
            str(gcc), '-O2', '-c', '-I' + str(source_dir / 'minhook/include'),
            str(src), '-o', str(obj),
        ], cwd=temp, check=True)
        c_objs.append(str(obj))

    subprocess.run([
        str(compiler), '-O2', '-std=c++17', '-shared',
        '-I' + str(source_dir / 'minhook/include'),
        str(source_dir / 'gl_capture.cpp'), *c_objs,
        '-o', str(dll_target),
        '-lopengl32', '-lgdi32', '-luser32',
        '-static-libgcc', '-static-libstdc++', '-Wl,-Bstatic', '-lwinpthread', '-Wl,-Bdynamic',
    ], cwd=temp, check=True)

    subprocess.run([
        str(compiler), '-O2', '-std=c++17', '-municode',
        str(source_dir / 'gl_injector.cpp'),
        '-o', str(injector_target),
        '-static-libgcc', '-static-libstdc++',
    ], cwd=temp, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cc', default='cl')
    parser.add_argument('--output', type=Path, default=Path('desktop/mcpywrap_assets/gl_capture'))
    args = parser.parse_args()
    if os.name != 'nt':
        parser.error('This build requires Windows')
    compiler = Path(shutil.which(args.cc) or args.cc).resolve()
    is_mingw = 'g++' in compiler.name.lower()
    if not compiler.is_file():
        parser.error(f'Compiler not found: {args.cc}')
    if not is_mingw and os.environ.get('VSCMD_ARG_TGT_ARCH') not in (None, 'x64'):
        parser.error('Use an x64 Visual Studio developer environment')

    root = Path(__file__).resolve().parents[1]
    source_dir = root / 'native/gl_capture'
    output = (root / args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    dll_target = output / 'mcpy-gl-capture.dll'
    injector_target = output / 'mcpy-gl-injector.exe'

    with tempfile.TemporaryDirectory(prefix='mcpy-gl-capture-build-') as temp:
        if is_mingw:
            build_with_mingw(compiler, source_dir, dll_target, injector_target, temp)
        else:
            build_with_msvc(compiler, source_dir, dll_target, injector_target, temp)

    sources = {rel: normalized_source_hash(source_dir / rel) for rel in TRACKED_SOURCES}
    manifest = {
        'gl_capture_protocol': 1,
        'architecture': 'x64',
        'dll_sha256': hashlib.sha256(dll_target.read_bytes()).hexdigest(),
        'injector_sha256': hashlib.sha256(injector_target.read_bytes()).hexdigest(),
        'sources': sources,
    }
    (output / 'manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf8')
    print('Built OpenGL capture helper:', dll_target, injector_target)


if __name__ == '__main__':
    main()
