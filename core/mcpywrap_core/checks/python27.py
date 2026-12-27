"""Recognize the 2.7 grammar before building an analysis-only AST.

The host tokenizer has lost support for e.g. ur strings and long literals.
Normalize only after matching target productions. Never execute or edit input.
"""
import ast
import re
import warnings

from .grammar27 import FIRST, KEYWORDS, STATES

_TOKEN = re.compile(
    r'(?P<space>[ \t\f]+)|(?P<comment>\#[^\n]*)|(?P<join>\\\n)|(?P<newline>\n)'
    r"""|(?P<STRING>[ub]?r?("{3}|'{3}|"|')(?:\\.|(?!\6)[^\\])*\6)"""
    r'|(?P<NAME>[a-z_][a-z_0-9]*)'
    r'|(?P<NUMBER>(?:0x[0-9a-f]+|0b[01]+|0o[0-7]+)l?|'
    r'\d+l|(?:\d+\.\d*|\.\d+|\d+)(?:e[+-]?\d+)?j?)'
    r'|(?P<op>(?:\*\*|//|<<|>>|[+\-*/%&|^!=<>])=|<>|\*\*|//|<<|>>|.)',
    re.I | re.S | re.ASCII,
)


def _error(line, message):
    raise SyntaxError(message, ('<python27>', line, 0, ''))


def _tokens(source):
    indents = [0]
    depth = pos = 0
    line = 1
    first = True
    pending = ''
    while pos < len(source):
        match = _TOKEN.match(source, pos)
        start, pos = match.span()
        kind, value = match.lastgroup, match.group()
        lineno = line
        line += value.count('\n')
        if kind == 'space':
            if first:
                pending += value
            continue
        if kind in ('comment', 'join'):
            continue
        if kind == 'newline':
            pending = ''
            if not first and not depth:
                yield 'NEWLINE', start, pos, lineno
                first = True
            continue
        if first:
            indent = len(pending.split('\f')[-1].expandtabs(8))
            if indent > indents[-1]:
                indents.append(indent)
                yield 'INDENT', start, start, lineno
            while indent < indents[-1]:
                indents.pop()
                yield 'DEDENT', start, start, lineno
            if indent != indents[-1]:
                _error(lineno, '缩进不一致')
            first = False
        if kind == 'op':
            depth += (value in '([{') - (value in ')]}')
            kind = '<>' if value == '!=' else value
        elif kind == 'NAME' and value in KEYWORDS:
            kind = value
        yield kind, start, pos, lineno
    for _ in indents[1:]:
        yield 'DEDENT', pos, pos, line
    yield 'ENDMARKER', pos, pos, line


def _normalize(source):
    # Stack entries hold production, state and start offset. Only direct
    # children are rewritten, e.g. commas inside nested calls are safe.
    stack = [('file_input', 0, 0)]
    changes = {}
    tuple_args = {}
    previous = 0
    print_function = False
    for kind, start, end, line in _tokens(source):
        value = source[start:end]
        if kind == 'print' and print_function:
            kind = 'NAME'
        while stack:
            rule, state, begin = stack[-1]
            arcs = STATES[rule][state]
            if kind in arcs:
                stack[-1] = (rule, arcs[kind], begin)
                break
            child = next((k for k in arcs if k in FIRST and kind in FIRST[k]), None)
            if child:
                stack[-1] = (rule, arcs[child], begin)
                stack.append((child, 0, start))
            elif 'EMPTY' in arcs:
                stack.pop()
                if rule == 'fpdef' and source[begin] == '(' and stack[-1][0] == 'varargslist':
                    # Python 2 permits tuple unpacking in argument lists. Keep
                    # every binding and original line number for flow analysis.
                    name = f'_mcpy_tuple_{begin}'
                    arg = source[begin:previous]
                    tuple_args[name] = re.findall(r'[a-zA-Z_]\w*', arg)
                    changes[begin] = (previous, name + '\n' * arg.count('\n'))
                if rule in ('print_stmt', 'exec_stmt'):
                    changes[previous] = (previous, ')')
                if rule == 'import_from' and re.match(r'from\s+__future__\s+import\b', source[begin:previous]):
                    print_function |= bool(re.search(r'\bprint_function\b', source[begin:previous]))
            else:
                _error(line, 'Python 2.7 语法错误 ' + repr(value[:45]))
        else:
            _error(line, '多余的语句')
        if kind in ('print', 'exec'):
            changes[start] = (end, '_' + kind + '(')
        elif rule == 'print_stmt' and kind == '>>':
            changes[start] = (end, '')
        elif rule == 'except_clause' and kind == ',':
            changes[start] = (end, ' as ')
        elif rule == 'raise_stmt' and kind == ',':
            changes[start] = (end, ' or ')
        elif rule == 'exec_stmt' and kind == 'in':
            changes[start] = (end, ',')
        elif kind == chr(96):
            changes[start] = (end, 'repr(' if state == 0 else ')')
        elif kind == '<>':
            changes[start] = (end, '!=')
        elif kind == 'NAME' and value in ('async', 'await'):
            changes[start] = (end, '_py2_' + value)
        elif kind == 'NUMBER':
            number = value.rstrip('Ll')
            if re.fullmatch(r'0[0-7]+', number):
                number = '0o' + number[1:]
            if number != value:
                changes[start] = (end, number)
        elif kind == 'STRING':
            changes[start] = (end, re.sub('^[bu]', '', value, flags=re.I))
        previous = end
    if any('EMPTY' not in STATES[rule][state] for rule, state, _ in stack):
        _error(line, '不完整的 Python 2.7 语句')
    parts = []
    pos = 0
    for start, (end, replacement) in changes.items():
        parts.extend((source[pos:start], replacement))
        pos = end
    return ''.join(parts) + source[pos:], tuple_args


def parse(source):
    text = source.replace('\r\n', '\n').replace('\r', '\n') + '\n'
    normalized, tuple_args = _normalize(text)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', SyntaxWarning)
        tree = ast.parse(normalized)
    if tuple_args:
        for node in ast.walk(tree):
            if isinstance(node, ast.arguments):
                node.args = [ast.copy_location(ast.arg(arg=name), arg) for arg in node.args
                             for name in tuple_args.get(arg.arg, (arg.arg,))]
    return tree
