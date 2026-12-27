import unittest

from mcpywrap_core.checks import python27, scripts
from mcpywrap_core.checks.model import Report


def scan(text, **other):
    report = Report('artifact')
    scripts.check(
        {
            'behavior_packs/a/pkg/client/main.py': text.encode(),
            **{'behavior_packs/b/' + k: v for k, v in other.items()},
        },
        report,
    )
    return report.findings


class CheckPython27Tests(unittest.TestCase):
    def test_python2(self):
        for text in [
            'print 0123L, ur"two"',
            'try:\n pass\nexcept Exception, e:\n print e',
            'from __future__ import print_function\nprint("abc", end="")',
            'def f(x):\n if not x: return\n else: y=1\n return y',
            'def f(x):\n return [n+1 for n in x]',
            'def f((a, b)):\n a += b\n return a',
            'def f(x):\n global z\n z += x',
            'from mod.common.mod import Mod\nimport mod.client.extraClientApi as api',
            '# import os\ns="from socket import x"\nimport io',
        ]:
            with self.subTest(text=text):
                self.assertFalse(scan(text))

    def test_target_grammar(self):
        for text in [
            'x=f"{a}"',
            'async def f(): pass',
            'def g(x: int): return x',
            'x: str = ""',
            'def f(*, a): pass',
            'x = {**mapping}',
            'yield from it',
            'x=1_000',
        ]:
            with self.subTest(text=text):
                with self.assertRaises(SyntaxError):
                    python27.parse(text)

    def test_imports(self):
        for text in [
            'import os as x',
            'from subprocess import Popen',
            'import mcpy.ui',
            'import socket',
            'import fake_module',
            '__import__("os")',
        ]:
            with self.subTest(text=text):
                self.assertEqual(scan(text)[0]['platform_code'], 18)

    def test_local_shadowing_and_relative_imports(self):
        self.assertFalse(scan('import os\nfrom . import helper', **{'os.py': b'', 'pkg/client/helper.py': b''}))
        self.assertEqual(scan('__import__(name)')[0]['code'], 'coverage_incomplete')

    def test_incompatible(self):
        for text in [
            'import decimal',
            'from _strptime import x',
            '# coding: latin-1\npass',
            '# 中文',
        ]:
            with self.subTest(text=text):
                self.assertEqual(scan(text)[0]['platform_code'], 24)

    def test_definite_and_conditional_bindings(self):
        for code in ('x=1\ndef f():\n x+=1', 'def f():\n print x\n x=2'):
            self.assertEqual(scan(code)[0]['certainty'], 'definite')
        for code in ('if a: x=1', 'for x in a: pass', 'try: x=1\n except: pass'):
            self.assertEqual(scan('def f(a):\n ' + code + '\n return x')[0]['certainty'], 'possible')

    def test_registration_and_server_exclusion(self):
        report = Report('artifact')
        scripts.check(
            {
                'behavior_packs/a/pkg/modMain.py': b"""
import mod.client.extraClientApi as c
import mod.server.extraServerApi as s
@Mod.InitServer()
def init():
    import pkg.big
    s.RegisterSystem("ns","system","pkg.other.System")
@Mod.InitClient()
def init_client():
    c.RegisterSystem("ns","system","pkg.widget.Widget")
""",
                'behavior_packs/a/pkg/big.py': b'#' * 22000,
                'behavior_packs/a/pkg/other.py': b'#' * 23000,
                'behavior_packs/a/pkg/widget.py': b'from . import shared\n',
                'behavior_packs/b/pkg/shared.py': b'#' * 20480,
            },
            report,
        )
        self.assertEqual(
            [x['path'] for x in report.findings if x['rule'] == 'MCPY-PY-024'],
            ['behavior_packs/b/pkg/shared.py'],
        )
