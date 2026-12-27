"""Reject development overlay identities without importing runtime or desktop modules."""
from pathlib import Path
from .contracts import BOOTSTRAP, COMPANION_UUID, MODULE_UUID, OVERLAY_MARKER

_RESERVED = tuple(s.encode('ascii') for s in (BOOTSTRAP, COMPANION_UUID, MODULE_UUID, OVERLAY_MARKER))


def reject_overlay(root):
    for path in Path(root).rglob('*'):
        if path.name.casefold() == BOOTSTRAP or path.name in ('lobby-audit.jsonl', 'lobby-plan.json'):
            raise ValueError('release_contains_runtime_overlay: ' + str(path))
        if path.suffix.lower() in ('.py', '.json', '.pyc', '.pyo') and path.is_file():
            content = path.read_bytes().lower()
            if any(marker in content for marker in _RESERVED):
                raise ValueError('release_contains_runtime_overlay: ' + str(path))
