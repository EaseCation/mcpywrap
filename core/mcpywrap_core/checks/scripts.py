"""Check the complete script set and compute client reachability across BPs."""
import ast
import codecs
from collections import defaultdict
from pathlib import PurePosixPath
import re

from . import definite_assignment, python27
from .model import SIZE_LIMIT, SIZE_WARNING
from .modules310 import ALLOWED

_COOKIE = re.compile(br'^[ \t\f]*#.*?coding[:=][ \t]*([-\w.]+)')


def _tree(data, path, report):
    try:
        text = data.decode('utf-8-sig')
        lines = data.removeprefix(codecs.BOM_UTF8).splitlines()[:2]
        cookie = _COOKIE.match(lines[0]) if lines else None
        if not cookie and len(lines) > 1 and re.match(br'^\s*(#|$)', lines[0]):
            cookie = _COOKIE.match(lines[1])
        if cookie and codecs.lookup(cookie[1].decode('ascii')).name != 'utf-8':
            raise ValueError('编码声明必须为 UTF-8')
        if not cookie and not data.startswith(codecs.BOM_UTF8) and not data.isascii():
            report.add('PY-025', path, '非 ASCII 脚本缺少 UTF-8 编码头', platform_code=24)
        return python27.parse(text)
    except (ValueError, LookupError, SyntaxError, RecursionError) as exc:
        report.add('PY-026' if isinstance(exc, SyntaxError) else 'PY-025', path,
                   str(exc), line=getattr(exc, 'lineno', None) or 1, platform_code=24)


def _name(expr):
    if isinstance(expr, ast.Call):
        return _name(expr.func)
    return getattr(expr, 'attr', getattr(expr, 'id', ''))


def _parents(name):
    while name:
        yield name
        name = name.rpartition('.')[0]


class Imports(ast.NodeVisitor):
    side = None

    def __init__(self, path, package, index, edges, seeds, report):
        self.path, self.package, self.index = path, package, index
        self.edges, self.seeds, self.report = edges, seeds, report
        self.aliases = {}
        self.constants = {}
        self.absolute = False

    def uncertain(self, node, message):
        self.report.add('PY-003', self.path, message, line=node.lineno, severity='warning',
                        code='coverage_incomplete', platform_code=18)

    def visit_FunctionDef(self, node):
        previous = self.side
        for decorator in node.decorator_list:
            tag = _name(decorator)
            if tag in ('InitClient', 'InitServer'):
                self.side = tag[4:].lower()
                self.seeds[self.side].add(self.path)
        self.generic_visit(node)
        self.side = previous

    def connect(self, module, *, seed=None):
        for key in _parents(module):
            for path in self.index.get(key, ()):
                if seed:
                    self.seeds[seed].add(path)
                else:
                    self.edges[self.side][self.path].add(path)

    def resolve(self, node, name, members=(), level=0):
        local = '.'.join(filter(None, (self.package, name)))
        if level:
            base = self.package.split('.')
            if level > len(base):
                self.uncertain(node, '相对导入超出包范围')
                return
            module = '.'.join(filter(None, [*base[:len(base)-level+1], name]))
        else:
            module = local if not self.absolute and local in self.index else name
        root = name.split('.')[0]
        if module in self.index and root != 'mcpy':
            self.connect(module)
            for item in members:
                self.connect(module + '.' + item.name)
            return
        if level:
            self.uncertain(node, '未解析相对导入 ' + module)
            return
        if root in ('_strptime', 'decimal'):
            self.report.add('PY-027', self.path, '目标禁止模块 ' + name, line=node.lineno, platform_code=24)
        elif name not in ALLOWED or root == 'mcpy':
            self.report.add('PY-001', self.path, '模块不在 3.10 白名单或发布包内 ' + name,
                            line=node.lineno, module=name, platform_code=18)
        if name.startswith(('mod.client', 'client.')) and self.side != 'server':
            self.seeds['client'].add(self.path)
        elif name.startswith(('mod.server', 'server.')) and self.side != 'client':
            self.seeds['server'].add(self.path)
        for item in members:
            self.aliases[item.asname or item.name] = name + '.' + item.name

    def visit_Import(self, node):
        for item in node.names:
            self.resolve(node, item.name)
            self.aliases[item.asname or item.name] = item.name

    def visit_ImportFrom(self, node):
        if node.module == '__future__':
            self.absolute |= any(item.name == 'absolute_import' for item in node.names)
        self.resolve(node, node.module or '', node.names, node.level)

    def visit_Assign(self, node):
        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    self.constants[target.id] = node.value.value
        self.generic_visit(node)

    def visit_Call(self, node):
        call = _name(node.func)
        if call in ('__import__', 'import_module'):
            if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                self.resolve(node, node.args[0].value)
            else:
                self.uncertain(node, '动态导入未覆盖')
        if call in ('RegisterSystem', 'RegisterUI', 'RegisterScreenProxy'):
            owner = _name(getattr(node.func, 'value', None))
            api = self.aliases.get(owner, owner).lower()
            side = ('client' if 'client' in api or call != 'RegisterSystem' else
                    'server' if 'server' in api else self.side)
            if side:
                self.seeds[side].add(self.path)
                candidates = node.args[2:] if call == 'RegisterSystem' else node.args
                found = False
                for arg in [*candidates, *(kw.value for kw in node.keywords)]:
                    value = arg.value if isinstance(arg, ast.Constant) else self.constants.get(_name(arg))
                    if isinstance(value, str):
                        module = next((m for m in _parents(value) if m in self.index), None)
                        if module:
                            self.connect(module, seed=side)
                            found = True
                if not found:
                    self.uncertain(node, '无法解析注册入口 ' + call)
        self.generic_visit(node)


def check(scripts, report):
    index = defaultdict(set)
    seeds = {'client': set(), 'server': set()}
    edges = {side: defaultdict(set) for side in (None, *seeds)}
    packages = {}
    for path in scripts:
        relative = PurePosixPath(path).with_suffix('').parts
        parts = relative[2:] if len(relative) > 2 else relative
        module = '.'.join(parts[:-1] if parts[-1] == '__init__' else parts)
        index[module].add(path)
        for parent in _parents(module):
            index.setdefault(parent, set())
        packages[path] = '.'.join(parts[:-1])
        lower = [part.casefold() for part in parts]
        for side in seeds:
            if side in lower or lower[-1] == 'modmain' or lower[-1].endswith(side + 'system'):
                seeds[side].add(path)
    for path, data in scripts.items():
        tree = _tree(data, path, report)
        analyzer = Imports(path, packages[path], index, edges, seeds, report)
        analyzer.connect(packages[path])
        if tree is not None:
            definite_assignment.check(tree, path, report)
            analyzer.visit(tree)
    for side, paths in seeds.items():
        pending = list(paths)
        while pending:
            path = pending.pop()
            for target in edges[None][path] | edges[side][path]:
                if target not in paths:
                    paths.add(target)
                    pending.append(target)
    unknown = set(scripts) - seeds['client'] - seeds['server']
    report.coverage.update(python_files=len(scripts), client_files=len(seeds['client']),
                           unclassified_files=len(unknown))
    for path in sorted(unknown):
        if not path.endswith('/__init__.py') or scripts[path].strip():
            report.add('PY-004', path, '无法静态确认脚本端侧', severity='warning',
                       code='coverage_incomplete', size_bytes=len(scripts[path]))
    for path in sorted(seeds['client']):
        size = len(scripts[path])
        if size >= SIZE_WARNING:
            report.add('PY-024', path, f'客户端脚本 {size} B，要求小于 {SIZE_LIMIT} B',
                       platform_code=24, size_bytes=size, exclusive_limit=SIZE_LIMIT,
                       severity='error' if size >= SIZE_LIMIT else 'warning')
