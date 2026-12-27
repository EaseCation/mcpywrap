"""Release-only map assembly. Shared preparation, hooks and publication live in operations.package."""
import copy
import hashlib
import json
from pathlib import Path
import re
import shutil
import zipfile

from ..builders.AddonsPack import AddonsPack, MANIFEST_FILES
from ..builders.MapPack import MapPack
from ..builders.assembly import assemble_addon, validate_target
from ..checks import manifests
from ..checks.inventory import Inventory, WORLD_DIRS, WORLD_FILES, archive_report, walk
from ..checks.model import CheckFailed, Report
from ..code_libraries import prepare_libraries
from ..dependencies import DependencyService, addon_directories, require_resolution
from ..utils.paths import is_link


def _require(report):
    if not report['ok']:
        raise CheckFailed(report)


def _digest(inputs):
    checksum = hashlib.sha256()
    for root in inputs:
        if not root.exists() and not is_link(root):
            continue
        for path, folder in walk(root):
            checksum.update(str(path).encode('utf-8') + b'\0')
            if not folder:
                with path.open('rb') as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                        checksum.update(chunk)
    return checksum.digest()


def compact_json(raw):
    # Keep spelling of numbers, escapes and order intact. Preserve comments,
    # duplicate keys, BOM, non-standard numbers and other uncertain inputs.
    if raw.startswith(b'\xef\xbb\xbf'):
        return raw
    try:
        before = manifests.decode(raw)
        compact = re.sub(rb'"(?:\\.|[^"\\])*"|[ \t\r\n]+',
                         lambda m: m[0] if m[0].startswith(b'"') else b'', raw)
        if len(compact) < len(raw) and manifests.decode(compact) == before:
            return compact
    except (ValueError, RecursionError):
        pass
    return raw


class LobbyMapBuilder:
    def __init__(self, project, target, project_type, config, merge, resolved):
        self.project = project
        self.target = target
        self.kind = project_type
        self.config = config
        self.merge = merge
        self.manager = resolved or DependencyService(project).resolve(purpose='release')
        require_resolution(self.manager, project, 'release')
        self.inputs = [config.map_source/name for name in (*WORLD_DIRS, *WORLD_FILES)]

    def build(self):
        source = self.config.map_source
        if not source.is_dir() or not (source/'level.dat').is_file() or not (source/'db').is_dir():
            raise ValueError('lobby-map 需要含 level.dat 和 db/ 的 map_source')
        packs = list(self.manager.get_all_dependencies().values())
        if self.kind == 'addon':
            addon_directories(self.project)
            packs.append(self.manager.root_node.addon_pack)
        validate_target(self.target, self.project, packs)
        if self.kind == 'addon' or self.merge:
            prepare_libraries(packs)
        else:
            for pack in packs:
                prepare_libraries([pack])
        for pack in packs:
            for folder in (pack.behavior_pack_dir, pack.resource_pack_dir):
                if folder:
                    path = Path(folder)
                    parts = [s.casefold() for s in path.resolve().parts]
                    if '.runtime' in parts or any(a == '.mcpy' and b == 'runtime'
                                                  for a, b in zip(parts, parts[1:])):
                        raise ValueError('发布输入不能是运行部署目录')
                    self.inputs.append(path)
            self.inputs.extend(lib['source'] for lib in pack.code_libraries)
        self.initial = _digest(self.inputs)
        for fixture in (self.config.op_config, self.config.fixtures, self.config.catalog):
            if fixture and any(fixture.is_relative_to(root.resolve()) for root in self.inputs):
                raise ValueError('大厅开发夹具不能位于正式发布输入中 ' + str(fixture))
        world = MapPack('world', source)
        self.target.mkdir()
        world.copy_level_data_to(self.target)
        if not (self.target/'levelname.txt').is_file():
            (self.target/'levelname.txt').write_text(self.manager.root_node.name, encoding='utf-8')
        for name in WORLD_FILES:
            if name.startswith('world_') and (source/name).is_file():
                shutil.copy2(source/name, self.target/name)

        extra = set()
        for side in ('behavior', 'resource'):
            kind = side + '_packs'
            root = self.target/kind
            root.mkdir()
            own = getattr(world, kind)
            groups = []
            for folder in own:
                part = AddonsPack(Path(folder).name, source, is_origin=True)
                setattr(part, side + '_pack_dir', folder)
                groups.append((Path(folder).name, [part]))
            included = [p for p in packs if getattr(p, side + '_pack_dir') and
                        Path(getattr(p, side + '_pack_dir')).is_dir()]
            if included and self.kind == 'map' and self.merge and groups:
                groups[0][1][:0] = included
            elif included:
                if self.kind == 'addon' or self.merge:
                    additions = [(Path(getattr(included[-1], side + '_pack_dir')).name, included)]
                else:
                    additions = [(Path(getattr(p, side + '_pack_dir')).name + '_' + p.pkg_name, [p])
                                 for p in included]
                groups.extend(additions)
                extra.update(kind + '/' + name for name, _ in additions)
            for name, group in groups:
                folder = root/name
                if folder.exists() or folder.parent != root or '\\' in name:
                    raise ValueError('重复或无效的地图包目录 ' + name)
                sources = [copy.copy(pack) for pack in group]
                other = 'behavior' if side == 'resource' else 'resource'
                for part in sources:
                    part.is_origin = True
                    setattr(part, other + '_pack_dir', None)
                    if side == 'resource':
                        part.code_libraries = []
                target = copy.copy(sources[-1])
                setattr(target, side + '_pack_dir', str(folder))
                assemble_addon(sources, target)
                if side == 'behavior':
                    (folder/'entities').mkdir(exist_ok=True)
        # Existing order is meaningful. Validate supplied references before
        # adding newly assembled dependencies or generating absent lists.
        inventory = Inventory(Report('assembly'))
        inventory.directory(self.target)
        refs = manifests.check(inventory.files, inventory.dirs, inventory.report, generate=True, extra=extra)
        _require(inventory.report.result())
        for name, values in refs.items():
            (self.target/name).write_text(json.dumps(values, ensure_ascii=False), encoding='utf-8')
        return True, None

    def write_archive(self, archive):
        report = Report('assembled', self.config.warnings_as_errors)
        inventory = Inventory(report)
        inventory.directory(self.target)
        _require(inventory.finish())
        with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as out:
            for path, directory in walk(self.target):
                if path == self.target:
                    continue
                name = path.relative_to(self.target).as_posix()
                if directory:
                    out.writestr(name + '/', b'', compress_type=zipfile.ZIP_STORED)
                elif path.stat().st_size == 0:
                    out.write(path, name, compress_type=zipfile.ZIP_STORED)
                elif (path.suffix == '.json' and path.name not in MANIFEST_FILES
                      and not name.startswith('db/')):
                    out.writestr(name, compact_json(path.read_bytes()))
                else:
                    out.write(path, name)
        result = archive_report(archive, self.config)
        _require(result)
        if _digest(self.inputs) != self.initial:
            raise ValueError('组装期间地图或发布输入发生变化，未替换原产物')
        return result
