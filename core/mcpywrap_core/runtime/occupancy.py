"""Reconcile recorded reservations with process identities, never just timestamps."""
from pathlib import Path
from contextlib import contextmanager
import os

from .storage import read
from ..engines.host import EngineError
def observed_process(record):
    # Offline assembly does not inspect processes unless an active record exists.
    from ..mcstudio.processes import observed_process as observe
    return observe(record)


def live(record):
    for name in ('game', 'worker', 'starter'):
        identity = record.get(name)
        if not identity or (name == 'starter' and record.get('worker')):
            continue
        try:
            if observed_process(identity):
                if name != 'starter' or record.get('state') == 'starting':
                    return True
        except ValueError as exc:
            raise EngineError('无法确认会话是否已退出：' + str(record.get('session')), 'recovery_required', str(exc)) from exc
    return False


def active(project, *, exclude=()):
    found = []
    for path in (Path(project) / '.runtime/sessions').glob('*/session.json'):
        if path.parent.name in exclude:
            continue
        data = read(path)
        if live(data):
            found.append(data)
    return found


def path_key(path):
    return os.path.normcase(os.path.realpath(os.fspath(path)))


def launch_identity_missing(record):
    return (record.get('state') == 'starting' and record.get('phase') == 'prepared'
            and not record.get('game'))


def session_games(project, session):
    """仍在运行、且启动配置位于该会话目录的游戏进程（只读枚举）。"""
    import psutil
    from .deployment_inspection import game_processes, launch_config_path
    base = Path(path_key(Path(project)/'.runtime/sessions'/session))
    found = []
    for process in game_processes():
        try:
            config, _ = launch_config_path(process)
            if config and Path(path_key(config)).parent == base and process.is_running():
                found.append(process.pid)
        except (psutil.Error, OSError, ValueError):
            continue
    return found


def wait_released(project, session, timeout=30.0, interval=0.5):
    """重启前等待旧会话的游戏进程确认退出；只观察，不终止任何进程。

    stop 已结束会话记录中的进程，但系统可能短暂保留正在退出的进程，
    此时立即部署会把它当作仍在读取部署的游戏而失败。
    """
    import time
    deadline = time.monotonic() + timeout
    while True:
        remaining = session_games(project, session)
        if not remaining:
            return
        if time.monotonic() >= deadline:
            raise EngineError('旧会话的游戏进程尚未退出，未开始新的部署。', 'deployment_in_use',
                              '确认旧游戏窗口已关闭后重新 restart；不会自动终止游戏。',
                              session=session, pids=remaining)
        time.sleep(interval)


def require_idle(records, message='运行包正在使用，请先停止相关会话。'):
    if records:
        raise EngineError(message, 'deployment_in_use',
                          '先查询状态，保存退出相关世界后重新运行。',
                          sessions=[r['session'] for r in records])


@contextmanager
def session_lease(directory, resource, session=None, label='资源', busy_code='resource_in_use'):
    """Retain process-backed ownership after a crashed worker releases its lock."""
    from .storage import write
    from ..utils.locks import directory_lock
    with directory_lock(directory):
        owner_path = Path(directory)/'owner.json'
        owner = read(owner_path)
        if owner:
            previous = read(owner['session_path'])
            if previous is None:
                raise EngineError(label + '的上次会话记录缺失，无法确认占用已释放。', 'recovery_required',
                                  resource=str(resource), session=owner.get('session'))
            if live(previous):
                raise EngineError(label + '仍被另一个游戏会话使用。', busy_code,
                                  resource=str(resource), session=owner.get('session'), project=previous.get('project'))
            if launch_identity_missing(previous):
                raise EngineError('上次启动在记录游戏身份前中断，尚不能确认' + label + '占用。',
                                  'recovery_required', resource=str(resource), session=owner.get('session'))
        if session is not None:
            from ..mcstudio.sessions import session_path
            write(owner_path, {'session': session['session'],
                              'session_path': str(session_path(session['project'], session['session'])/'session.json')})
        yield
