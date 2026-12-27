"""One packaging pipeline for every frontend; no platform-specific assembly."""
import os
import zipfile
from pathlib import Path
from ..dependencies import DependencyError, read_project
from ..builders.project_builder import AddonProjectBuilder, MapProjectBuilder
from ..utils.paths import is_link


def package_project(source, merge=False, target='default'):
    # 每次调用读取当前项目，避免 CLI 导入时的工作目录影响打包位置。
    source = Path(source).resolve()
    try:
        config = read_project(source)
        project = config.get('project', {})
        name = project.get('name', 'project')
        version = project.get('version', '0.1.0')
        for label, value in (('name', name), ('version', version)):
            if (not isinstance(value, str) or not value.strip()
                    or any(char in value for char in '/\\:*?"<>|')
                    or any(ord(char) < 32 for char in value)):
                raise ValueError(f'project.{label} 必须是有效的文件名组成部分')
        project_type = config.get('tool', {}).get('mcpywrap', {}).get('project_type', 'addon')
        if project_type not in ('addon', 'map'):
            raise ValueError('当前仅支持 Addon 和 Map 项目的打包')
        lobby = None
        if target == 'lobby-map':
            from ..lobby.config import parse_lobby
            from ..delivery.lobby_map import LobbyMapBuilder
            lobby = parse_lobby(source, config)
            if is_link(source/'dist'):
                raise ValueError('大厅地图发布目录不能是链接')

        from ..project_scripts import before, configured, validate_build, operation
        from ..consumer_prepare import PreparationPlan
        plan = PreparationPlan(source, purpose="release")
        if configured(source):
            validate_build(source, source/'dist'/'_script_preflight', resolved=plan.manager)
        with before(source, 'before_package', plan=plan) as scripts:
            dist = source / 'dist'
            dist.mkdir(exist_ok=True)
            destination = dist / (f'{name}-map-{version}.zip' if lobby else f'{name}-{version}.zip')
            # 临时构建与 ZIP 独立于现有产物，全部成功后才替换同版本分发包。
            from ..utils.paths import temporary_staging_dir
            with temporary_staging_dir(dist, prefix='_temp_package_') as temporary:
                output = Path(temporary) / 'build'
                if lobby:
                    builder = LobbyMapBuilder(source, output, project_type, lobby, merge, plan.manager)
                elif project_type == 'addon':
                    builder = AddonProjectBuilder(source, output, resolved=plan.manager)
                else:
                    builder = MapProjectBuilder(source, output, merge, resolved=plan.manager)
                success, error = builder.build()
                if not success:
                    raise ValueError(f'构建失败: {error}')
                # 依赖组装完成后，仅将隔离副本提供给压缩前处理器。
                identity = _package_manifests(output)
                with operation(source, 'before_archive', lock_held=True, after_task=plan.check,
                               package_root=output) as finalizers:
                    scripts.extend(finalizers)
                if is_link(output) or any(is_link(p) for p in output.rglob('*')):
                    raise ValueError('压缩前处理不能在产物中引入目录或文件链接')
                if identity != _package_manifests(output):
                    raise ValueError('压缩前处理不得修改包 manifest 或包身份')
                archive = Path(temporary) / 'package.zip'
                if lobby:
                    report = builder.write_archive(archive)
                else:
                    from ..lobby.release import reject_overlay
                    reject_overlay(output)
                    _write_default(archive, output, builder, project_type, name)
                os.replace(archive, destination)
    except (OSError, ValueError) as exc:
        from ..project_scripts import ScriptError
        from ..host import CapabilityUnavailable
        if isinstance(exc, (ScriptError, CapabilityUnavailable)) or (target == 'lobby-map' and getattr(exc, 'details', None)):
            raise
        label = '构建失败' if isinstance(exc, DependencyError) else '打包失败'
        raise ValueError(f'{label}: {exc}') from exc

    return {'dependency_selection': (plan.manager or builder.manager).selection(), 'artifact': str(destination),
            **({'scripts': scripts} if scripts else {}), **({'target': target, 'check': report} if lobby else {})}


def _write_default(archive, output, builder, project_type, name):
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as zipf:
        if project_type == 'addon':
            for kind, suffix in (('behavior', 'bp'), ('resource', 'rp')):
                folder = getattr(builder.target_addon, kind + '_pack_dir')
                # 网易上传错误码24检查行为包entities目录；纯脚本Addon也保留空目录。
                if kind == 'behavior' and folder and Path(folder).is_dir():
                    (Path(folder) / 'entities').mkdir(exist_ok=True)
                _zip_dir_keep_empty(zipf, folder, f'{name}_{suffix}')
        else:
            _zip_dir_keep_empty(zipf, output, '')


def _package_manifests(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob('*')
            if p.is_file() and p.name in ('manifest.json', 'pack_manifest.json')}


def _zip_dir_keep_empty(zipf, src_dir, dst_root):
    """保留构建产物的空目录，ZIP 路径统一使用相对路径和正斜杠。"""
    source = Path(src_dir)
    if not source.is_dir():
        return
    for root, dirs, files in os.walk(source):
        dirs.sort()
        relative = Path(root).relative_to(source).as_posix()
        arc_root = '/'.join(part for part in (dst_root, relative if relative != '.' else '') if part)
        if arc_root:
            zipf.writestr(arc_root + '/', '')
        for filename in sorted(files):
            arc_name = f'{arc_root}/{filename}' if arc_root else filename
            zipf.write(Path(root) / filename, arc_name)
