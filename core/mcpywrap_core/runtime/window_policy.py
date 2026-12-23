"""Explicit window activation policy, independent of worker detachment and Qt."""
import click


def window_options(function):
    return click.option('--background/--foreground', default=None,
                        help='游戏窗口不主动聚焦／正常聚焦；默认前台，需要不抢焦点时显式 --background')(function)


def resolve_background(value=None, *, no_gui=False, detach=False):
    """未显式选择时一律前台启动。

    no_gui、detach、非交互与 JSON 只决定工具自身的输出与等待方式，不再隐含
    后台窗口；后台会限制桌面键鼠与截图回退，必须由调用方显式 --background。
    参数保留以兼容既有调用方。
    """
    if value is not None:
        return validate_background(value)
    return False


def validate_background(value):
    if type(value) is not bool:
        raise ValueError('background 必须是布尔值')
    return value


def require_native_background(metadata, background):
    if background and metadata.get('background_window_protocol') != 1:
        from ..engines.host import EngineError
        raise EngineError('此 macOS 运行包不支持后台窗口启动。', 'background_window_unavailable',
                          '安装支持 background_window_protocol=1 的运行包并新建实例；'
                          '允许游戏聚焦时可显式使用 --foreground。')


def require_foreground_input(project, session):
    from ..mcstudio import sessions
    from ..engines.host import EngineError
    if sessions.read(project, session).get('background', False):
        raise EngineError('后台会话不允许会激活窗口的桌面键鼠输入。', 'foreground_input_disabled',
                          '世界就绪后可用 runtime input 的 game 后端；主菜单、资源包下载确认页等需要系统键鼠的页面，'
                          '请停止会话并用 --foreground 重新启动。')
