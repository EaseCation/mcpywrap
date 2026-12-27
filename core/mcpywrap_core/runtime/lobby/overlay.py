"""Deployment-only guarded copies for live launches and offline rehearsal."""
import ast
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from ...checks.python27 import parse
from ...dependencies import DependencyService
from ...lobby.contracts import BOOTSTRAP, COMPANION_UUID, MODULE_UUID, OVERLAY_MARKER, SDK_VERSION


@dataclass(frozen=True)
class RuntimePlan:
    dependencies: tuple
    project_packs: tuple
    overlays: tuple
    source_fingerprint: str
    overlay_fingerprint: str
    entries: tuple

    @property
    def fingerprint(self):
        if not self.overlays:
            return self.source_fingerprint
        return hashlib.sha256((self.source_fingerprint + self.overlay_fingerprint).encode()).hexdigest()


def _guard(raw, identity, entry=None):
    """Preserve BOM, shebang, encoding, module docstring and future declarations."""
    text = raw.decode('utf-8-sig')
    tree = parse(text)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and (getattr(node.func, 'id', '') in ('__import__', 'eval', 'exec', '_exec')
                                          or getattr(node.func, 'attr', '') == 'import_module'):
            raise ValueError('lobby_bootstrap_unsupported')
    lines = text.splitlines(keepends=True)
    offset = 0
    while offset < len(lines) and (not lines[offset].strip() or lines[offset].lstrip().startswith('#')):
        offset += 1
    for i, node in enumerate(tree.body):
        if ((i == 0 and ast.get_docstring(tree) is not None)
                or (isinstance(node, ast.ImportFrom) and node.module == '__future__')):
            offset = node.end_lineno
        else:
            if node.lineno <= offset:
                raise ValueError('lobby_bootstrap_unsupported')
            break
    newline = '\r\n' if '\r\n' in text else '\n'
    if offset and not lines[offset-1].endswith(('\n', '\r')):
        lines[offset-1] += newline
    tag = '' if entry is None else f', "{entry}"'
    prelude = [f'from {BOOTSTRAP} import ensure_installed as _mcpy_lobby_guard',
               f'_mcpy_lobby_guard("{identity}"{tag})', 'del _mcpy_lobby_guard']
    lines[offset:offset] = [line + newline for line in prelude]
    output = ''.join(lines)
    parse(output)
    return output.encode('utf-8-sig' if raw.startswith(b'\xef\xbb\xbf') else 'utf-8'), offset + 1


def _apply(stage, snapshot, source_id, *, live=False):
    template = Path(__file__).with_name('bootstrap.py').read_bytes()
    files = {}
    if live:
        for name in ('game', 'events', 'transport', 'adapter', 'companion', 'ui'):
            files['modMain' if name == 'companion' else name] = Path(__file__).with_name(name+'.py').read_bytes()
        for source in files.values():
            parse(source.decode('utf-8'))
    payload = json.dumps(snapshot, sort_keys=True, separators=(',', ':'), allow_nan=False)
    fingerprint = hashlib.sha256(template + OVERLAY_MARKER.encode() + SDK_VERSION.encode() +
                                 payload.encode() + b''.join(files.values())).hexdigest()
    identity = hashlib.sha256((source_id + fingerprint).encode()).hexdigest()
    entries = []
    for path in sorted(stage.rglob('*')):
        if path.stem.casefold() == BOOTSTRAP:
            raise ValueError('lobby_overlay_conflict')
        if path.name == 'manifest.json':
            content = path.read_text('utf-8-sig').lower()
            if COMPANION_UUID in content or MODULE_UUID in content:
                raise ValueError('lobby_overlay_conflict')
        if (path.name not in ('modMain.py', '__init__.py') or
                path.relative_to(stage).parts[0] not in ('behavior_pack', 'behavior_packs')):
            continue
        try:
            guarded, line = _guard(path.read_bytes(), identity, len(entries) if live else None)
        except (SyntaxError, UnicodeError, RecursionError) as exc:
            raise ValueError('lobby_bootstrap_unsupported ' + str(path)) from exc
        path.write_bytes(guarded)
        entries.append((path.relative_to(stage).as_posix(), line, 3))
    if not any(name.endswith('/modMain.py') for name, _, _ in entries):
        raise ValueError('lobby_bootstrap_unsupported')
    companion = stage/'behavior_packs'/snapshot.get('companion', COMPANION_UUID)
    companion.mkdir(parents=True)
    manifest = {'format_version': 2, 'header': {'name': OVERLAY_MARKER, 'description': OVERLAY_MARKER,
                'uuid': companion.name, 'version': [1, 0, 0], 'min_engine_version': [1, 18, 0]},
                'modules': [{'type': 'data', 'uuid': snapshot.get('module', MODULE_UUID), 'version': [1, 0, 0]}]}
    (companion/'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    module = companion/BOOTSTRAP
    module.mkdir()
    # Values are serialized data only. This module does not have a default successful adapter.
    suffix = (f'\nSNAPSHOT_JSON = {payload!r}\nbarrier = Barrier("{identity}")\n'
              'ensure_installed = barrier.ensure_installed\n')
    if live:
        for name, source in files.items():
            (module/(name+'.py')).write_bytes(source)
        suffix += ('from .adapter import guard\n'
                   'def ensure_installed(identity, entry):\n'
                   '    guard(barrier, SNAPSHOT_JSON, identity, entry)\n')
    (module/'__init__.py').write_bytes(template + suffix.encode('ascii'))
    return fingerprint, tuple(entries)


def apply_live(stage, snapshot, source_id):
    overlay_id, entries = _apply(stage, snapshot, source_id, live=True)
    return RuntimePlan((), (), (snapshot['companion'],), source_id, overlay_id, entries)


@contextmanager
def stage_runtime(project, *, lobby=None, environment='local'):
    """Assemble into a fresh private stage using actual runtime dependency selection."""
    from ..deployment import runtime_builder, source_fingerprint
    project = Path(project).resolve()
    manager = DependencyService(project).resolve(purpose='runtime')
    deps = tuple(manager.get_all_dependencies().values())
    with TemporaryDirectory(prefix='mcpy-runtime-plan-') as tmp:
        stage = Path(tmp)/'assembled'
        builder = runtime_builder(project, stage, resolved=manager)
        ok, message = builder.build()
        if not ok:
            raise ValueError(message)
        source_id, _ = source_fingerprint(builder)
        own = tuple(str(p.pkg_name) for p in builder.packs[len(deps):])
        overlays = entries = ()
        overlay_id = ''
        if lobby is not None:
            if not isinstance(environment, str) or not environment:
                raise ValueError('lobby_runtime_identity_mismatch')
            snapshot = dict(schema_version=lobby.schema_version, sdk=lobby.sdk, environment=environment,
                            roomId=lobby.room_id, modId=lobby.mod_id, maxCount=lobby.max_count,
                            ownerUid=next(p.uid for p in lobby.players if p.role == lobby.owner),
                            players=[dict(role=p.role, uid=p.uid, name=p.name) for p in lobby.players])
            overlay_id, entries = _apply(stage, snapshot, source_id)
            overlays = (COMPANION_UUID,)
        yield stage, RuntimePlan(tuple(p.pkg_name for p in deps), own, overlays, source_id, overlay_id, entries)
