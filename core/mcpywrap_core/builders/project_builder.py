"""先校验依赖与输出位置，再组装项目。"""
import os
import shutil
import time
from pathlib import Path
from ..command_context import report_dependency_warnings, report_warning
from ..dependencies import DependencyError, DependencyService, addon_directories, read_project
from .AddonsPack import AddonsPack
from .MapPack import MapPack
from .assembly import assemble_addon, validate_target, is_within, pack_files, rebuild_file
from ..code_libraries import prepare_libraries
from ..utils.paths import is_link, staging_dir
from .output_lock import locked_output


def _replace_with_retry(source, target):
    """Keep atomic replacement, tolerating short Windows scanner/file locks."""
    delays = (0.05, 0.1, 0.2, 0.4, 0.8, 1.6)
    for attempt in range(len(delays) + 1):
        try:
            os.replace(source, target)
            return
        except OSError as exc:
            if getattr(exc, 'winerror', None) not in (5, 32, 33) or attempt == len(delays):
                raise
            time.sleep(delays[attempt])


def _clear_directory(directory):
    for item in Path(directory).iterdir():
        if item.is_symlink():
            item.unlink()
        elif is_link(item):
            os.rmdir(item)
        elif item.is_dir():
            shutil.rmtree(item)
        else:
            item.unlink()


class AddonProjectBuilder:
    def __init__(self, source_dir, target_dir, include_dependencies=True, *, resolved=None, stable_layout=False, purpose="release", output_lease=None):
        self.source_dir = str(Path(source_dir).resolve())
        self.requested_target = Path(target_dir).absolute() if target_dir else None
        self.target_dir = str(Path(target_dir).resolve()) if target_dir else None
        self.config = read_project(self.source_dir)
        self.project_name = self.config.get('project', {}).get('name', 'current_project')
        self.include_dependencies = include_dependencies
        self.resolved = resolved
        from ..dependencies import validate_purpose
        self.purpose = validate_purpose(purpose)
        self.output_lease = output_lease
        self.stable_layout = stable_layout

    def initialize(self):
        if self.requested_target is not None and is_link(self.requested_target):
            raise DependencyError('构建目标不能是目录链接')
        addon_directories(self.source_dir)
        config = None
        if not self.include_dependencies:
            import copy
            config = copy.deepcopy(self.config)
            config.setdefault('project', {})['dependencies'] = []
            config.setdefault('tool', {}).setdefault('mcpywrap', {})['local_dependencies'] = []
            config['tool']['mcpywrap']['git_dependencies'] = []
        self.dependency_manager = self.resolved or DependencyService(self.source_dir).resolve(config, purpose=self.purpose)
        from ..dependencies import require_resolution
        require_resolution(self.dependency_manager, self.source_dir, self.purpose)
        report_dependency_warnings(self.dependency_manager)
        self.dependency_tree = self.dependency_manager.root_node
        self.origin_addon = self.dependency_tree.addon_pack
        self.packs = list(self.dependency_manager.get_all_dependencies().values()) + [self.origin_addon]
        prepare_libraries(self.packs)
        from .assembly import validate_unbundled_overrides
        validate_unbundled_overrides(self.packs)
        validate_target(self.target_dir, self.source_dir, self.packs)
        if is_link(self.target_dir):
            raise DependencyError('构建目标不能是目录链接')
        self.target_addon = AddonsPack(self.project_name, self.source_dir)
        self.target_addon.path = self.target_dir
        for kind in ('behavior', 'resource'):
            source = getattr(self.origin_addon, kind + '_pack_dir')
            name = kind + '_pack' if self.stable_layout else Path(source).name
            setattr(self.target_addon, kind + '_pack_dir', str(Path(self.target_dir) / name))
        return True

    @locked_output
    def build(self):
        try:
            from ..runtime.deployment import check_build_target
            check_build_target(self.source_dir, self.target_dir)
            self.initialize()
            target = Path(self.target_dir)
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = staging_dir(target.parent, prefix='.mcpy-build-')
            backup = temporary / 'previous'
            installed = False
            try:
                stage = temporary / 'output'
                stage.mkdir()
                staged_addon = AddonsPack(self.project_name, stage)
                for kind in ('behavior', 'resource'):
                    setattr(staged_addon, kind + '_pack_dir', str(stage / Path(getattr(self.target_addon, kind + '_pack_dir')).name))
                from ..operations.input_snapshot import stable_inputs
                with stable_inputs(self.dependency_manager):
                    assemble_addon(self.packs, staged_addon)
                if self.purpose == 'release':
                    from ..lobby.release import reject_overlay
                    reject_overlay(stage)
                if target.exists():
                    _replace_with_retry(target, backup)
                try:
                    _replace_with_retry(stage, target)
                    installed = True
                except OSError as install_error:
                    if backup.exists():
                        try:
                            _replace_with_retry(backup, target)
                        except OSError as restore_error:
                            raise OSError('安装新构建失败: %s；恢复旧构建失败: %s；旧构建保留于 %s，目标为 %s'
                                          % (install_error, restore_error, backup, target)) from install_error
                    raise
            finally:
                # Also preserve the old build if interrupted between renames.
                # No TemporaryDirectory finalizer may remove this recovery copy.
                if backup.exists() and not installed:
                    report_warning('旧构建恢复目录已保留: %s；目标: %s' % (backup, target))
                else:
                    try:
                        shutil.rmtree(temporary)
                    except OSError as cleanup_error:
                        report_warning('构建临时目录未清理: %s (%s)' % (temporary, cleanup_error))
            return True, None
        except (DependencyError, OSError, ValueError) as exc:
            return False, str(exc)


class MapProjectBuilder:
    def __init__(self, source_dir, target_dir, merge=False, *, purpose="release", resolved=None, output_lease=None):
        self.source_dir = str(Path(source_dir).resolve())
        self.requested_target = Path(target_dir).absolute() if target_dir else None
        self.target_dir = str(Path(target_dir).resolve()) if target_dir else None
        self.merge = merge
        self.purpose, self.resolved = purpose, resolved
        self.output_lease = output_lease

    @locked_output
    def build(self):
        try:
            if self.requested_target is not None and is_link(self.requested_target):
                raise DependencyError('构建目标不能是目录链接')
            from ..runtime.deployment import check_build_target
            check_build_target(self.source_dir, self.target_dir)
            manager = self.resolved or DependencyService(self.source_dir).resolve(purpose=self.purpose)
            from ..dependencies import require_resolution
            require_resolution(manager, self.source_dir, self.purpose)
            self.manager = manager
            report_dependency_warnings(manager)
            packs = list(manager.get_all_dependencies().values())
            root = manager.root_node.addon_pack
            if self.merge:
                prepare_libraries(packs + [root])
            else:
                for pack in packs + [root]:
                    prepare_libraries([pack])
            validate_target(self.target_dir, self.source_dir, packs + [root])
            for name in ('behavior_packs', 'resource_packs', 'db'):
                if is_within(self.target_dir, Path(self.source_dir) / name):
                    raise DependencyError('构建输出不能位于地图数据目录内')
            Path(self.target_dir).mkdir(parents=True, exist_ok=True)
            _clear_directory(self.target_dir)
            source = MapPack(manager.root_node.name, self.source_dir)
            target = MapPack(manager.root_node.name, self.target_dir)
            source.copy_level_data_to(self.target_dir)
            if not self.merge:
                for pack in packs:
                    pack.is_origin = True
                    if pack.behavior_pack_dir:
                        pack.copy_behavior_to(target.behavior_packs_dir, rename=Path(pack.behavior_pack_dir).name + '_' + pack.pkg_name)
                    if pack.resource_pack_dir:
                        pack.copy_resource_to(target.resource_packs_dir, rename=Path(pack.resource_pack_dir).name + '_' + pack.pkg_name)
                    for lib in getattr(pack, 'code_libraries', []):
                        destination = Path(target.behavior_packs_dir) / (Path(pack.behavior_pack_dir).name + '_' + pack.pkg_name) / lib['target']
                        shutil.copytree(lib['source'], destination)
                source.copy_behavior_packs_to(self.target_dir)
                source.copy_resource_packs_to(self.target_dir)
            else:
                for kind in ('behavior', 'resource'):
                    own = getattr(source, kind + '_packs')
                    main = AddonsPack(manager.root_node.name, self.source_dir, is_origin=True)
                    setattr(main, kind + '_pack_dir', own[0] if own else None)
                    folder = Path(getattr(target, kind + '_packs_dir')) / (Path(own[0]).name if own else kind + '_pack')
                    ordered = packs + [main]
                    for relative in sorted({f for p in ordered for f in pack_files(p, kind)}):
                        rebuild_file(ordered, kind, relative, folder / relative)
                    for extra in own[1:]:
                        shutil.copytree(extra, Path(getattr(target, kind + '_packs_dir')) / Path(extra).name)
            target.setup_world_packs_config()
            if self.purpose == 'release':
                from ..lobby.release import reject_overlay
                reject_overlay(self.target_dir)
            return True, None
        except (DependencyError, OSError, ValueError) as exc:
            return False, str(exc)
