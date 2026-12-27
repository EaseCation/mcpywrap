"""Synthetic maps, with a project version intentionally different from the packs."""
import json
from uuid import uuid4

from mcpywrap_core.dependencies import write_project


def pack(parent, kind):
    parent.mkdir(parents=True)
    header = {'name': 'example', 'uuid': str(uuid4()), 'version': [1, 2, 3]}
    manifest = {'format_version': 2, 'header': header, 'modules': [
        {'uuid': str(uuid4()), 'version': [0, 0, 1], 'type': 'data' if kind == 'behavior' else 'resources'}]}
    (parent/'manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    return {'pack_id': header['uuid'], 'version': header['version']}


def world(root, *, addon=False):
    config = {'project': {'name': 'example', 'version': '0.1.0'},
              'tool': {'mcpywrap': {'project_type': 'addon' if addon else 'map'}}}
    target = root
    if addon:
        config['tool']['mcpywrap']['lobby'] = {'schema_version': 1, 'map_source': 'worlds/demo'}
        target = root/'worlds/demo'
    target.mkdir(parents=True, exist_ok=True)
    write_project(root, config)
    (target/'level.dat').write_bytes(b'level')
    (target/'levelname.txt').write_bytes(b'example')
    (target/'db').mkdir()
    (target/'db/LOCK').touch()
    for kind in ('behavior', 'resource'):
        path = root/(kind + '_pack') if addon else root/(kind + '_packs')/'demo'
        ref = pack(path, kind)
        if kind == 'behavior':
            bp = path
        if not addon:
            (root/f'world_{kind}_packs.json').write_text(json.dumps([ref]))
    (bp/'client').mkdir()
    (bp/'client/a.py').write_bytes(b'print 1L\n')
    return bp
