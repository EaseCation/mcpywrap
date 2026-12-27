"""Strict pack identity and world reference checks. No project version coupling."""
import json
from uuid import UUID

from ..lobby.contracts import COMPANION_UUID, MODULE_UUID

KINDS = ('behavior_packs', 'resource_packs')


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('JSON 重复键 ' + key)
        result[key] = value
    return result


def reject_number(value):
    raise ValueError('非标准 JSON 数字 ' + value)


def decode(data):
    return json.loads(data.decode('utf-8-sig'), object_pairs_hook=unique_object, parse_constant=reject_number)


def _identity(section, field='uuid'):
    if not isinstance(section, dict) or not isinstance(section.get(field), str):
        raise ValueError('缺少 ' + field)
    key = str(UUID(section[field]))
    version = section.get('version')
    if (not isinstance(version, list) or len(version) != 3 or
            any(type(n) is not int or n < 0 for n in version)):
        raise ValueError(key + ' 的 version 必须是三个非负整数')
    return key, version


def check(files, directories, report, *, generate=False, extra=()):
    seen = {}
    headers = {kind: {} for kind in KINDS}
    dependencies = []
    result = {}

    def issue(path, message):
        report.add('MAP-042', path, str(message), platform_code=42)

    def claim(key, path):
        if key in (COMPANION_UUID, MODULE_UUID):
            report.add('PACK-001', path, '禁止发布 companion UUID', code='release_contains_runtime_overlay')
        if key in seen:
            issue(path, f'重复 UUID {key}，首次出现在 {seen[key]}')
        seen[key] = path

    for kind in KINDS:
        for folder in sorted(p for p in directories if p.startswith(kind + '/') and p.count('/') == 1):
            path = folder + '/manifest.json'
            try:
                if path not in files:
                    raise ValueError('缺少 manifest.json')
                manifest = decode(files[path])
                if not isinstance(manifest, dict):
                    raise ValueError('manifest 必须是对象')
                key, version = _identity(manifest.get('header'))
                claim(key, path)
                headers[kind][key] = (version, folder)
                modules = manifest.get('modules')
                if not isinstance(modules, list) or not modules:
                    raise ValueError('缺少 modules')
                for module in modules:
                    claim(_identity(module)[0], path)
                deps = manifest.get('dependencies', [])
                if not isinstance(deps, list):
                    raise ValueError('dependencies 必须是数组')
                for dep in deps:
                    dep_key, version = _identity(dep)
                    if dep_key == key:
                        issue(path, '资源包不能依赖自身')
                    dependencies.append((path, dep_key, version))
            except (ValueError, RecursionError) as exc:
                issue(path, exc)

    all_headers = {**headers[KINDS[0]], **headers[KINDS[1]]}
    for path, key, version in dependencies:
        if key not in all_headers or all_headers[key][0] != version:
            issue(path, f'依赖不存在或版本不匹配 {key}')

    for kind in KINDS:
        world = 'world_' + kind + '.json'
        packs = headers[kind]
        ordered = []
        referenced = set()
        if world in files:
            try:
                refs = decode(files[world])
                if not isinstance(refs, list):
                    raise ValueError('世界引用必须是数组')
                for ref in refs:
                    key, version = _identity(ref, 'pack_id')
                    if key in referenced:
                        issue(world, f'重复世界引用 {key}')
                    if key not in packs or packs[key][0] != version:
                        issue(world, f'世界引用悬挂、类型或版本不匹配 {key}')
                    referenced.add(key)
                    ordered.append(key)
            except (ValueError, RecursionError) as exc:
                issue(world, exc)
        elif not generate and (packs or report.stage != 'source'):
            issue(world, '缺少世界引用文件')
        for key, (_, folder) in packs.items():
            if key not in referenced:
                if world in files and folder not in extra:
                    issue(world, f'缺少包引用 {key}')
                ordered.append(key)
        if generate and not any(f['severity'] == 'error' for f in report.findings):
            result[world] = [{'pack_id': k, 'version': packs[k][0], 'type': 'Addon'} for k in ordered]
    return result
