"""CLI 的项目上下文、交互策略和统一输出；不改变进程工作目录。"""
import contextlib
import contextvars
import json
import os
import sys
import tempfile
import traceback
from dataclasses import dataclass, field
from pathlib import Path

import click


@dataclass
class CommandContext:
    project: Path
    non_interactive: bool = False
    json_output: bool = False
    remote: str = None
    local: bool = False
    warnings: list = field(default_factory=list)


_context = contextvars.ContextVar('mcpy_context', default=None)


def project_dir():
    current = _context.get()
    return current.project if current else Path.cwd()


def non_interactive():
    current = _context.get()
    return bool(current and current.non_interactive) or not sys.stdin.isatty()


def json_output():
    current = _context.get()
    return bool(current and current.json_output)


def human_interaction():
    current = _context.get()
    return current is not None and not non_interactive() and not json_output()


def report_dependency_warnings(manager):
    """CLI 展示与 JSON 共用诊断；解析服务本身不进行输出。"""
    for message in manager.warnings:
        report_warning(message)


def report_warning(message):
    """Keep non-fatal diagnostics visible in both human and JSON output."""
    current = _context.get()
    if current is not None:
        if message in current.warnings:
            return
        current.warnings.append(message)
    from .host import current_host
    sink = current_host().event_sink
    if sink is not None:
        sink({'kind': 'warning', 'message': message})
    else:
        click.secho(message, fg='yellow', err=True)


@contextlib.contextmanager
def project_scope(path):
    previous = _context.get()
    token = _context.set(CommandContext(Path(path).resolve(),
                                       previous.non_interactive if previous else False,
                                       previous.json_output if previous else False,
                                       previous.remote if previous else None,
                                       previous.local if previous else False,
                                       warnings=previous.warnings if previous else []))
    try:
        yield _context.get()
    finally:
        _context.reset(token)


def require_project():
    if not (project_dir() / 'pyproject.toml').is_file():
        raise click.ClickException('未找到 pyproject.toml；请先执行 mcpy init --type addon 或 --type map')


def restart_handoff(result, previous):
    if not isinstance(result,dict) or not previous: return result
    current=result.get('replacement_session',result.get('session'))
    if current and current!=previous:
        result=dict(result,previous_session=previous,session_changed=True)
        message='会话已更换；后续日志、截图和调试请使用 --session '+current+'。旧会话记录仍保留。'
        result['hint']=((result.get('hint') or '')+' '+message).strip()
    return result


class OperationCommand(click.Command):
    def __init__(self, *args, local_only=False, **kwargs):
        self.local_only = local_only
        super().__init__(*args, **kwargs)
        self.params.append(click.Option(['--json', 'json_output'], is_flag=True,
                                        help='输出单个 JSON 结果'))

    def invoke(self, ctx):
        try:
            result=self._invoke_operation(ctx)
        except (ValueError,OSError) as error:
            if ctx.info_name=='restart' and getattr(error,'details',None):
                error.details=restart_handoff(error.details,ctx.params.get('session'))
                if error.details.get('session_changed'):
                    error.hint=((getattr(error,'hint',None) or '')+' '+error.details['hint']).strip()
            raise
        return restart_handoff(result,ctx.params.get('session')) if ctx.info_name=='restart' else result

    def _invoke_operation(self, ctx):
        ctx.params.pop('json_output', None)
        # Keep new options out of legacy App/remote run requests. A nested
        # lobby status must never be routed as the top-level status command.
        lobby = ctx.parent and ctx.parent.info_name == 'lobby'
        if ctx.info_name == 'run':
            keys = ('lobby_sim', 'lobby_uids', 'lobby_dir', 'lobby_reset')
            if any(ctx.params.get(k) for k in keys):
                lobby = True
            else:
                for key in keys:
                    ctx.params.pop(key, None)
        if lobby:
            from .mobile_host import profiles
            if remote_url() or profiles.select(project_dir()) is not None:
                raise click.UsageError('大厅仿真仅用于本地 Windows 工程')
        if os.environ.get('_MCPY_SCRIPT_CHAIN') and ctx.info_name in ('run', 'build', 'package', 'dev', 'restart', 'edit', 'sync', 'add', 'remove'):
            from .project_scripts import reject_recursion
            reject_recursion()
        from .mobile_host.routing import route
        routed, result = route(ctx)
        if routed:
            return result
        if self.local_only or (ctx.parent and ctx.parent.info_name == 'engine'):
            return super().invoke(ctx)
        from .remote.client import routed_command
        routed, result = routed_command(ctx.info_name, ctx.params)
        if routed:
            return result
        return super().invoke(ctx)


def show_group_result(result):
    """Keep targets and partial outcomes visible in human CLI output too."""
    click.echo('联调组: ' + result['group'])
    if result.get('state'):
        click.echo('状态: ' + result['state'])
    if result.get('world_name'):
        click.echo('目标世界: ' + result['world_name'])
    for key in ('connection_verified', 'source_matches', 'join', 'coordinated_reload', 'resource_reload'):
        if result.get(key) is not None:
            click.echo(f'{key}: {result[key]}')
    for member in result.get('members', []):
        click.echo(' · '.join(str(member[key]) for key in
                             ('role', 'session', 'state', 'player_name') if member.get(key)))
        if member.get('error'):
            click.echo('  ' + str(member['error']))
        if member.get('capabilities') is not None:
            click.echo('  ' + str(member['capabilities']))
    for item in result.get('results', []):
        click.echo(' · '.join(str(item[key]) for key in
                             ('role', 'side', 'session', 'state', 'error') if item.get(key)))


class OperationGroup(click.Group):
    def main(self, args=None, prog_name=None, complete_var=None, standalone_mode=True, **extra):
        args = list(sys.argv[1:] if args is None else args)
        own_args = args[:args.index('--')] if '--' in args else args
        structured = '--json' in own_args and '--help' not in own_args
        output = sys.stdout
        state = CommandContext(Path.cwd(), '--non-interactive' in own_args, structured)
        token = _context.set(state)
        code, result = 0, None
        try:
            with contextlib.redirect_stdout(sys.stderr) if structured else contextlib.nullcontext():
                try:
                    result = super().main(args=args, prog_name=prog_name, complete_var=complete_var,
                                          standalone_mode=False, **extra)
                    if isinstance(result, dict) and result.get('ok') is False:
                        code = 1
                except click.ClickException as exc:
                    code = exc.exit_code
                    result = {'ok': False, 'error': exc.format_message(),
                              'hint': '使用 mcpy <命令> --help 查看所需参数。' if isinstance(exc, click.UsageError) else None}
                except (KeyboardInterrupt, click.Abort):
                    code = 130
                    result = {'ok': False, 'error': '操作已中断', 'hint': None}
                except ModuleNotFoundError as exc:
                    code = 1
                    result = {'ok': False, 'code': 'optional_dependency_missing',
                              'error': '此功能缺少依赖：' + str(exc.name),
                              'hint': '桌面完整安装使用 pip install "mcpywrap"；嵌入宿主需提供对应能力依赖。'}
                except (ValueError, OSError) as exc:
                    code = 1
                    result = {'ok': False, 'error': str(exc),
                              'hint': getattr(exc, 'hint', '请核对项目配置和相关文件路径。')}
                    if getattr(exc, 'code', None):
                        result['code'] = exc.code
                    if getattr(exc, 'details', None):
                        result['details'] = exc.details
                        for key, value in exc.details.items():
                            if key not in result:
                                result[key] = value
                except Exception as exc:
                    code = 1
                    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', prefix='mcpy-error-',
                                                     suffix='.log', delete=False) as log:
                        traceback.print_exc(file=log)
                    result = {'ok': False, 'error': str(exc), 'hint': f'意外错误详情: {log.name}'}
            if isinstance(result, int):
                code = result
                result = None
            if structured:
                data = {'ok': code == 0, 'error': None, 'hint': None}
                if isinstance(result, dict):
                    data.update(result)
                if state.warnings:
                    data['warnings'] = list(dict.fromkeys([*data.get('warnings', []), *state.warnings]))
                # ASCII JSON survives both GBK consoles and UTF-8 subprocess pipes losslessly.
                click.echo(json.dumps(data, ensure_ascii=True), file=output)
            elif code:
                from .commands.deployment_output import format_error
                from .utils.console import echo
                echo('错误: ' + format_error(result or {}), err=True)
                if (result or {}).get('group'):
                    show_group_result(result)
            elif isinstance(result, dict):
                # 保留命令原有进度输出，为交接和产物结果补充可读信息。
                if result.get('group') and ('members' in result or 'results' in result):
                    show_group_result(result)
                    if result.get('hint'):
                        click.echo(result['hint'])
                else:
                    if result.get('hint'):
                        click.echo(result['hint'])
                    for key, value in result.items():
                        if key not in ('ok', 'error', 'hint', 'dependency_selection') and value is not None:
                            click.echo(f'{key}: {value}')
        finally:
            _context.reset(token)
        if standalone_mode:
            raise SystemExit(code)
        if code:
            raise click.exceptions.Exit(code)
        return result


def configure_context(project, interactive_disabled, remote=None, local=False):
    current = _context.get()
    current.remote, current.local = remote, local
    current.project = Path(project or os.getcwd()).expanduser().resolve()
    current.non_interactive = interactive_disabled or not sys.stdin.isatty()
    if not current.project.is_dir():
        raise click.UsageError(f'项目目录不存在: {current.project}')


def remote_url():
    """Resolve only for game operations; local project commands never depend on a remote."""
    state = _context.get()
    if state and state.local:
        return None
    if state and state.remote is not None:
        return state.remote
    if os.environ.get('MCPY_REMOTE'):
        return os.environ['MCPY_REMOTE']
    path = project_dir()/'pyproject.toml'
    if path.is_file():
        import tomli
        try:
            with path.open('rb') as stream:
                return tomli.load(stream).get('tool', {}).get('mcpywrap', {}).get('remote_url')
        except tomli.TOMLDecodeError:
            # connect intentionally ignores unrelated malformed project configuration.
            return None
    return None
