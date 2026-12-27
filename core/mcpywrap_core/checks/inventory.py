"""A common logical inventory for source, isolated assembly and ZIP entries."""
import os
from pathlib import Path
import stat
import zipfile
import zlib

from ..lobby.contracts import BOOTSTRAP, OVERLAY_MARKER, COMPANION_UUID, MODULE_UUID
from ..utils.paths import is_link
from . import manifests, scripts
from .model import Report

WORLD_FILES = ('level.dat', 'levelname.txt', 'world_icon.jpeg', 'world_icon.png',
               'world_behavior_packs.json', 'world_resource_packs.json')
WORLD_DIRS = ('db', *manifests.KINDS)
DEV_DIRS = {'.runtime', '.mcpy', '.git', 'tests', 'dev', 'fixtures', '__pycache__', '.pytest_cache'}
MARKERS = tuple(v.encode('ascii') for v in (BOOTSTRAP, OVERLAY_MARKER, COMPANION_UUID, MODULE_UUID))


def walk(root):
    """Refuse links before following even the top-level path."""
    if is_link(root):
        raise ValueError(f'地图输入或产物不能是链接 {root}')
    if root.is_dir():
        yield root, True
        for child in sorted(root.iterdir()):
            yield from walk(child)
    elif root.is_file():
        yield root, False
    else:
        raise ValueError(f'无效的地图路径 {root}')


def probe(name):
    return name.casefold().startswith('probe_') and name.casefold().endswith('.py')


class Inventory:
    def __init__(self, report):
        self.report = report
        self.files = {}
        self.dirs = set()
        self.entries = set()
        self.names = {}

    def add(self, name, directory, size, read, compression=None):
        parts = name.split('/')
        if ('\\' in name or ':' in name or any(p in ('', '.', '..') or p.endswith((' ', '.')) for p in parts)
                or name in self.entries):
            self.report.add('PACK-002', name, '重复或越界路径')
            return
        self.entries.add(name)
        for index in range(1, len(parts) + 1):
            key = '/'.join(parts[:index])
            is_dir = directory or index < len(parts)
            if self.names.setdefault(key.casefold(), (key, is_dir)) != (key, is_dir):
                self.report.add('PACK-002', name, '路径大小写或文件目录冲突')
                return
            if is_dir:
                self.dirs.add(key)
        lower = name.casefold()
        leaf = parts[-1].casefold()
        if parts[0] not in WORLD_DIRS or (len(parts) == 1 and not directory):
            if directory or len(parts) != 1 or name not in WORLD_FILES:
                self.report.add('MAP-001', name, '非标准地图根目录条目')
        elif parts[0] in manifests.KINDS and len(parts) == 2 and not directory:
            self.report.add('MAP-001', name, '资源必须位于具体包目录中')
        if any(marker.decode() in lower for marker in MARKERS):
            self.report.add('PACK-001', name, '检测到运行叠加层', code='release_contains_runtime_overlay')
        if (set(lower.split('/')) & DEV_DIRS or probe(leaf)
                or leaf.endswith(('.sqlite', '.sqlite3', '.sqlite3-wal', '.sqlite3-shm', '.cppconfig',
                                  '.pyc', '.pyo', '.pyd', '.dll', '.so', '.pem', '.key'))
                or leaf in {'.env', 'credentials.json', 'cppconfig.json'}):
            self.report.add('PACK-003', name, '发布目录含开发资源或探针', code='release_contains_dev_files')
        if size == 0:
            if compression is not None and compression != zipfile.ZIP_STORED:
                self.report.add('PACK-004', name, '空条目必须使用 ZIP_STORED', size_bytes=0)
            elif not directory and self.report.stage == 'source':
                self.report.add('PACK-004', name, '零字节文件需使用 ZIP_STORED', severity='info',
                                size_bytes=0, required_compression='ZIP_STORED')
        if directory:
            return
        data = b''
        if lower.endswith(('.py', '.json', '.txt', '.mcfunction', '.lang')) and parts[0] != 'db':
            data = read()
            folded = data.lower()
            if any(marker in folded for marker in MARKERS):
                self.report.add('PACK-001', name, '检测到仿真引导、标记或 UUID', code='release_contains_runtime_overlay')
        if leaf.endswith('.py') or leaf == 'manifest.json' or len(parts) == 1:
            self.files[name] = data

    def directory(self, root, prefix=''):
        for path, folder in walk(root):
            name = '/'.join(filter(None, (prefix, path.relative_to(root).as_posix() if path != root else '')))
            if name:
                self.add(name, folder, 0 if folder else path.stat().st_size, path.read_bytes)

    def finish(self, *, extra=(), generate=False):
        for name in ('level.dat', 'db'):
            if name not in (self.dirs if name == 'db' else self.files):
                self.report.add('MAP-001', name, '缺少地图数据')
        if 'levelname.txt' not in self.files:
            self.report.add('MAP-001', 'levelname.txt', '缺少地图名称',
                            severity='warning' if self.report.stage == 'source' else 'error')
        if self.report.stage != 'source':
            for kind in manifests.KINDS:
                if kind not in self.dirs:
                    self.report.add('MAP-001', kind, '缺少地图包目录')
        manifests.check(self.files, self.dirs, self.report, extra=extra, generate=generate)
        scripts.check({p: b for p, b in self.files.items() if p.lower().endswith('.py')}, self.report)
        return self.report.result()


def archive_report(path, config):
    report = Report('artifact', config.warnings_as_errors)
    inventory = Inventory(report)
    try:
        with zipfile.ZipFile(path) as archive:
            for item in archive.infolist():
                name = item.filename.removesuffix('/')
                kind = stat.S_IFMT(item.external_attr >> 16)
                if kind not in (0, stat.S_IFREG, stat.S_IFDIR) or item.orig_filename != item.filename:
                    report.add('PACK-002', name, '不支持链接或特殊条目')
                    continue
                inventory.add(name, item.is_dir(), item.file_size, lambda: archive.read(item), item.compress_type)
            bad = archive.testzip()
            if bad:
                report.add('PACK-005', bad, 'ZIP 内容损坏')
    except (OSError, zipfile.BadZipFile, RuntimeError, EOFError, zlib.error) as exc:
        report.add('PACK-005', str(path), str(exc))
    return inventory.finish()


def source_report(project, config, kind):
    """Never invoke scripts, prepare environments or write into the project."""
    from ..dependencies import DependencyService
    from ..code_libraries import prepare_libraries
    root = config.map_source
    report = Report('source', config.warnings_as_errors)
    inventory = Inventory(report)
    extras = set()
    try:
        for name in (*WORLD_FILES, *WORLD_DIRS):
            try:
                if (root / name).exists() or is_link(root / name):
                    inventory.directory(root / name, name)
            except (ValueError, OSError) as exc:
                report.add('PACK-002', name, str(exc))
        # Probes beside the map are useful diagnostics, but never release inputs.
        for current, dirs, files in os.walk(project):
            dirs[:] = [d for d in dirs if d not in ('.git', '.venv', 'dist', '.runtime', '.mcpy',
                                                     'build', '__pycache__') and not is_link(Path(current)/d)
                       and not (Path(current) == root and d in WORLD_DIRS)]
            for name in files:
                if probe(name):
                    report.add('PACK-003', (Path(current)/name).relative_to(project).as_posix(),
                               '项目中存在包外探针', severity='warning', code='source_probe')
        manager = DependencyService(project).resolve(purpose='release', collect_errors=True)
        for error in manager.errors:
            report.add('PACK-006', 'pyproject.toml', error)
        packs = list(manager.get_all_dependencies().values())
        if kind == 'addon':
            packs.append(manager.root_node.addon_pack)
        for pack in packs:
            prepare_libraries([pack])
            for side in ('behavior', 'resource'):
                directory = getattr(pack, side + '_pack_dir')
                if not directory or not Path(directory).is_dir():
                    continue
                prefix = side + '_packs/' + Path(directory).name
                if not pack.is_origin:
                    prefix += '_' + pack.pkg_name
                extras.add(prefix)
                inventory.directory(Path(directory), prefix)
                if side == 'behavior':
                    for lib in pack.code_libraries:
                        inventory.directory(lib['source'], prefix + '/' + lib['target'])
    except (ValueError, OSError) as exc:
        report.add('PACK-006', 'pyproject.toml', str(exc))
    return inventory.finish(extra=extras, generate=kind == 'addon')
