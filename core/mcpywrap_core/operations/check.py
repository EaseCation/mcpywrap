"""Read-only engineering operation, independent of lobby simulation."""
from ..checks.inventory import source_report, archive_report
from ..dependencies import read_project
from ..lobby.config import parse_lobby


def check_project(source, *, target='lobby-map', sdk=None, artifact=None):
    config = read_project(source)
    lobby = parse_lobby(source, config, sdk=sdk)
    if artifact:
        return archive_report(source / artifact, lobby)
    kind = config.get('tool', {}).get('mcpywrap', {}).get('project_type', 'addon')
    if kind not in ('map', 'addon'):
        raise ValueError('仅支持 Addon 和 Map')
    return source_report(source, lobby, kind)
