"""世界就绪前的桌面输入：真实控制通道与路由，窗口与 SendInput 由模拟对象代替。"""
import contextlib
import json
from pathlib import Path
import tempfile
from unittest.mock import Mock, patch
import unittest

from mcpywrap_core.mcstudio import runtime_ui, sessions, window
from mcpywrap_core.mcstudio.runtime_debug import RuntimeControlServer, SafaiaChannel, control_request

SESSION = 'a' * 32
ACTIONS = {
    'key': {'keys': ('ENTER',)},
    'mouse': {'action': 'click', 'x': 10, 'y': 20, 'width': 800, 'height': 600},
    'input-sequence': {'events': [{'type': 'move', 'x': 10, 'y': 20},
                                  {'type': 'mouse_down', 'button': 'left', 'delay_ms': 5},
                                  {'type': 'mouse_up', 'button': 'left', 'delay_ms': 5}],
                       'width': 800, 'height': 600},
}


class DesktopInputReadinessTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.ready = False
        self.channel = SafaiaChannel(lambda text: None, ready=lambda: self.ready)
        self.addCleanup(self.channel.close)
        self.channel.client = Mock()
        self.server = RuntimeControlServer(self.channel, 'token', mode='network')
        self.server.start()
        self.addCleanup(self.server.close)
        directory = self.root/'.runtime/sessions'/SESSION
        directory.mkdir(parents=True)
        (directory/'control.json').write_text(json.dumps({
            'port': self.server.server_address[1], 'token': 'token', 'unified_input_worker': True}), encoding='utf-8')
        self.record = {'state': 'running', 'worker': {'pid': 1}, 'background': False}
        stack.enter_context(patch.object(sessions, 'read', side_effect=lambda *args: self.record))
        stack.enter_context(patch('mcpywrap_core.mcstudio.processes.checked_process', return_value=True))
        stack.enter_context(patch.object(window, 'desktop_input_lock', return_value=contextlib.nullcontext()))
        self.desktop = stack.enter_context(patch.object(window, '_operate', return_value={'ok': True, 'sent': True}))

    def test_desktop_actions_run_while_game_python_stays_blocked(self):
        for action, parameters in ACTIONS.items():
            with self.subTest(action=action):
                self.desktop.reset_mock()
                self.assertTrue(window.operate(self.root, SESSION, action, parameters)['sent'])
                self.desktop.assert_called_once_with(self.root, SESSION, action, parameters, None)
        result = control_request(self.root, SESSION, 'execute', code='1', side='client')
        self.assertEqual(result['code'], 'world_not_ready')
        result = runtime_ui.execute(self.root, SESSION, 'capabilities', family='input')
        self.assertFalse(result['ok'])
        self.assertEqual(result['code'], 'world_not_ready')
        self.channel.client.sendall.assert_not_called()

    def test_unconfirmed_or_joining_channel_still_blocks_desktop_input(self):
        def rejected():
            with self.assertRaises(ValueError):
                window.operate(self.root, SESSION, 'mouse', ACTIONS['mouse'])
            self.desktop.assert_not_called()
        self.channel.joining = True
        rejected()
        self.channel.joining = False
        # 就绪后断线：控制层可能已安装，无法确认时不发送。
        self.ready, self.channel.client = True, None
        rejected()

    def test_background_session_is_rejected_with_foreground_hint(self):
        self.record['background'] = True
        for action, parameters in ACTIONS.items():
            with self.subTest(action=action), self.assertRaises(ValueError) as error:
                window.operate(self.root, SESSION, action, parameters)
            self.assertEqual(error.exception.code, 'foreground_input_disabled')
            self.assertIn('--foreground', error.exception.hint)
        self.desktop.assert_not_called()


if __name__ == '__main__':
    unittest.main()
