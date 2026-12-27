"""Commands for the single writer of a local Windows lobby."""
import json
from pathlib import Path
import time
import uuid

import click

from ..command_context import OperationCommand, project_dir
from .session_cmd import target


@click.group(name='lobby')
def lobby_cmd():
    """管理 Windows 本地大厅仿真，不连接支付服务。"""


def command(name):
    def decorate(fn):
        fn = click.option('--group', help='本地联调组 ID')(fn)
        fn = click.option('--session', help='主机或当前成员会话 ID')(fn)
        return lobby_cmd.command(name, cls=OperationCommand, local_only=True)(fn)
    return decorate


def invoke(action, session, group, wait=0, **options):
    target(session, group)
    from ..runtime import groups
    from ..mcstudio import sessions
    from ..mcstudio.runtime_debug import control_request
    project = project_dir()
    record = groups.read(project, group) if group else groups.membership(project, session)
    if record:
        if record['kind'] != 'local':
            raise ValueError('外服不支持大厅仿真')
        session = record['members'][0]['session']
        group = record['group']
    data = sessions.read(project, session)
    if not (data.get('launch') or {}).get('lobby'):
        raise ValueError('目标会话未启用 --lobby-sim')
    deadline = time.monotonic() + wait
    while True:
        if data['state'] in ('exited', 'failed'):
            return dict(ok=False, session=session, state=data['state'], lobby=data.get('lobby'),
                        error=data.get('error') or '大厅会话已结束', code=data.get('code'))
        result = control_request(project, session, 'lobby', operation=action, options=options)
        result.update(session=session, simulation=True, platform_verified=False)
        if group:
            result['group'] = group
        if result.get('state') in ('failed', 'unknown', 'cancelled'):
            result['ok'] = False
        if not wait or not result.get('ok', True) or result['lobby']['state'] == 'ready':
            return result
        if time.monotonic() >= deadline:
            return dict(result, ok=False, error='等待大厅就绪超时', code='lobby_not_ready')
        time.sleep(.4)
        data = sessions.read(project, session)


@command('status')
@click.option('--wait', type=click.IntRange(0, 600), default=0)
def status_cmd(session, group, wait):
    """查看房间、屏障、在线绑定、未核销订单和审计。"""
    return invoke('status', session, group, wait=wait)


@command('buy')
@click.option('--uid', type=int, required=True)
@click.option('--product')
@click.option('--cmd')
@click.option('--event', type=click.Choice(['store-buy', 'lobby-buy', 'none']), default='store-buy')
@click.option('--request-id')
def buy_cmd(session, group, uid, product, cmd, event, request_id):
    """创建一笔待核销订单并投递指定通知。"""
    return invoke('buy', session, group, uid=uid, product=product, cmd=cmd, event=event,
                  request_id=request_id or uuid.uuid4().hex)


@command('fault')
@click.option('--uid', type=int, required=True)
@click.option('--operation', 'operation_name', type=click.Choice(['storage.set', 'storage.get', 'orders.query']),
              default='storage.set')
@click.option('--mode', type=click.Choice(['code2', 'code5', 'code6', 'none'], case_sensitive=False), required=True)
@click.option('--count', type=click.IntRange(1, 10000), default=1)
@click.option('--experimental', is_flag=True, help='允许实验性 code6')
def fault_cmd(session, group, uid, operation_name, mode, count, experimental):
    """为指定 UID 的后续操作注入故障。"""
    return invoke('fault', session, group, uid=uid, operation=operation_name,
                  mode=mode, count=count, experimental=experimental)


@command('host')
@click.option('--uid', '--to-uid', type=int, required=True)
def host_cmd(session, group, uid):
    """转让逻辑房主并等待模拟事件回执。"""
    return invoke('host', session, group, uid=uid)


@command('config')
@click.option('--file', 'filename', type=click.Path(exists=True, dir_okay=False), required=True)
@click.option('--reread', is_flag=True, help='让游戏服务端异步重读并回显本次结果')
@click.option('--request-id')
def config_cmd(session, group, filename, reread, request_id):
    """更新 UID 0 的 op_config。业务需主动读取新值。"""
    value = json.loads(Path(filename).read_text('utf-8-sig'))
    return invoke('config', session, group, value=value, reread=reread, request_id=request_id or uuid.uuid4().hex)


@command('event')
@click.argument('event', type=click.Choice(['urge', 'login', 'lobby-buy', 'store-buy']))
@click.option('--uid', type=int, required=True)
def event_cmd(session, group, event, uid):
    """只投递事件，不创建订单。"""
    return invoke('event', session, group, uid=uid, event=event)


@command('receipt')
@click.option('--request-id', required=True)
def receipt_cmd(session, group, request_id):
    """按请求 ID 查询已持久化的事务结果。"""
    return invoke('receipt', session, group, request_id=request_id)
