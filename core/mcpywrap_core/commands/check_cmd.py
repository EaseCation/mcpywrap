"""CLI presentation for the shared offline checker."""
import click

from ..api import Core
from ..command_context import OperationCommand, json_output, project_dir, require_project


@click.command(cls=OperationCommand, local_only=True)
@click.option('--target', type=click.Choice(['lobby-map']), default='lobby-map')
@click.option('--sdk', type=click.Choice(['3.10']))
@click.option('--artifact', type=click.Path(dir_okay=False), help='直接检查已有 ZIP')
def check_cmd(target, sdk, artifact):
    """只读检查地图源码或分发 ZIP，不启动游戏或执行项目脚本。"""
    require_project()
    options = {k: v for k, v in dict(target=target, sdk=sdk, artifact=artifact).items() if v is not None}
    result = Core().execute('check', project_dir(), **options)
    if json_output():
        return result
    for finding in result['findings']:
        line = f" L{finding['line']}" if 'line' in finding else ''
        click.echo(f"{finding['severity']} {finding['rule']} {finding['path']}{line} {finding['message']}")
    click.echo(f"错误 {result['summary']['errors']}，警告 {result['summary']['warnings']}")
    return {'ok': result['ok'], 'error': result.get('error')}
