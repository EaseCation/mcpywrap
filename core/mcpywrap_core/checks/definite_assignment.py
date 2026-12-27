"""Local binding analysis with separate definite and possible sets."""
import ast
from dataclasses import dataclass


@dataclass
class State:
    definite: set
    possible: set

    def copy(self):
        return State(self.definite.copy(), self.possible.copy())

    def bind(self, name):
        self.definite.add(name)
        self.possible.add(name)


def _join(*branches):
    live = [s for s in branches if s is not None]
    if live:
        return State(set.intersection(*(s.definite for s in live)),
                     set.union(*(s.possible for s in live)))


def _imports(node):
    return {item.asname or item.name.split('.')[0] for item in node.names}


class Bindings(ast.NodeVisitor):
    def __init__(self):
        self.names = set()
        self.globals = set()

    def visit_Name(self, node):
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.names.add(node.id)

    def visit_Global(self, node):
        self.globals.update(node.names)

    def visit_FunctionDef(self, node):
        self.names.add(node.name)

    visit_ClassDef = visit_FunctionDef

    def visit_Import(self, node):
        self.names.update(_imports(node))

    visit_ImportFrom = visit_Import

    def visit_ExceptHandler(self, node):
        if node.name:
            self.names.add(node.name)
        self.generic_visit(node)

    def visit_Lambda(self, node):
        pass

    # In Python 2 only list comprehensions leak their iterator variable.
    visit_GeneratorExp = visit_DictComp = visit_SetComp = visit_Lambda


class Flow:
    def __init__(self, function, path, report):
        self.path = path
        self.report = report
        bindings = Bindings()
        for stmt in function.body:
            bindings.visit(stmt)
        self.locals = bindings.names - bindings.globals
        args = function.args
        names = {a.arg for a in [*args.args, args.vararg, args.kwarg] if a}
        self.locals.update(names)
        self.block(function.body, State(names, names.copy()))

    def load(self, node, state):
        if node.id in self.locals and node.id not in state.definite:
            possible = node.id in state.possible
            self.report.add('PY-018', self.path, node.id + (' 可能未赋值' if possible else ' 在赋值前使用'),
                            line=node.lineno, platform_code=18, variable=node.id, diagnostic='E0601',
                            certainty='possible' if possible else 'definite',
                            severity='warning' if possible else 'error')

    def visit(self, node, state):
        if node is None:
            return
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Store):
                state.bind(node.id)
            else:
                self.load(node, state)
                if isinstance(node.ctx, ast.Del):
                    state.definite.discard(node.id)
                    state.possible.discard(node.id)
        elif isinstance(node, (ast.GeneratorExp, ast.ListComp, ast.SetComp, ast.DictComp)):
            inner = state.copy()
            for gen in node.generators:
                self.visit(gen.iter, inner)
                self.visit(gen.target, inner)
                for condition in gen.ifs:
                    self.visit(condition, inner)
            for value in ([node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]):
                self.visit(value, inner)
            if isinstance(node, ast.ListComp):
                state.possible.update(inner.possible)
        elif not isinstance(node, ast.Lambda):
            for child in ast.iter_child_nodes(node):
                self.visit(child, state)

    def block(self, body, state):
        if state is None:
            return
        state = state.copy()
        for node in body:
            if isinstance(node, ast.If):
                self.visit(node.test, state)
                state = _join(self.block(node.body, state), self.block(node.orelse, state))
            elif isinstance(node, (ast.For, ast.While)):
                self.visit(node.iter if isinstance(node, ast.For) else node.test, state)
                inner = state.copy()
                if isinstance(node, ast.For):
                    self.visit(node.target, inner)
                end = _join(state, self.block(node.body, inner))
                other = self.block(node.orelse, end)
                state = _join(end, other) if any(isinstance(n, ast.Break) for n in ast.walk(node)) else other
            elif isinstance(node, ast.Try):
                normal = self.block(node.orelse, self.block(node.body, state))
                branches = [normal]
                for handler in node.handlers:
                    branch = state.copy()
                    self.visit(handler.type, branch)
                    if handler.name:
                        branch.bind(handler.name)
                    branches.append(self.block(handler.body, branch))
                state = self.block(node.finalbody, _join(*branches))
            elif isinstance(node, ast.With):
                for item in node.items:
                    self.visit(item, state)
                state = self.block(node.body, state)
            elif isinstance(node, ast.Assign):
                self.visit(node.value, state)
                for target in node.targets:
                    self.visit(target, state)
            elif isinstance(node, ast.AugAssign):
                if isinstance(node.target, ast.Name):
                    self.load(node.target, state)
                self.visit(node.value, state)
                self.visit(node.target, state)
            elif isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                for expr in node.decorator_list + (node.bases if isinstance(node, ast.ClassDef)
                                                   else node.args.defaults):
                    self.visit(expr, state)
                state.bind(node.name)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for name in _imports(node):
                    state.bind(name)
            else:
                self.visit(node, state)
                if isinstance(node, (ast.Return, ast.Raise, ast.Break, ast.Continue)):
                    return None
            if state is None:
                break
        return state


def check(tree, path, report):
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            Flow(node, path, report)
