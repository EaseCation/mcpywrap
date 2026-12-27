import tempfile
import unittest
from pathlib import Path

from lobby_fixture import world
from mcpywrap_core.api import Core
from mcpywrap_core.dependencies import read_project, write_project
from mcpywrap_core.lobby.config import parse_lobby


def parse(path, **params):
    return parse_lobby(path, {'tool': {'mcpywrap': {'lobby': params}}})


class LobbyConfigTests(unittest.TestCase):
    def test_defaults_and_full_config(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            self.assertEqual(parse_lobby(tmp_path, {}), parse(tmp_path, schema_version=1))
            cfg = parse(
                tmp_path,
                schema_version=1,
                sdk='3.10',
                map_source='worlds/demo',
                players={'guest': {'uid': 22, 'name': 'B'}, 'host': {'uid': 11, 'name': 'A'}},
                room={'owner': 'guest', 'max_count': 2, 'mod_id': 101, 'room_id': 10},
                storage={'op_config': 'dev/config.json', 'sort_keys': ['x'], 'fixtures': 'dev/f.json'},
                store={'catalog': 'dev/shop.json'},
                simulation={'max_retries': 0},
                check={'profile': 'netease-lobby-3.10', 'warnings_as_errors': True},
            )
            self.assertEqual(cfg.map_source, tmp_path / 'worlds/demo')
            self.assertEqual(cfg.op_config, tmp_path / 'dev/config.json')
            self.assertTrue(cfg.owner == 'guest' and cfg.max_retries == 0 and cfg.warnings_as_errors)

    def test_invalid_declaration(self):
        for values in [
            {},
            {'schema_version': True},
            {'schema_version': 2},
            {'sdk': '3.11'},
            {'token': 'no'},
            {'room': {'max_count': 0}},
            {'room': {'owner': 'other'}},
            {'store': {'key': 'no'}},
            {'players': {'host': {'uid': 5, 'name': 'H'}, 'g': {'uid': 5, 'name': 'G'}}},
            {'storage': {'sort_keys': ['a', 'a']}},
            {'map_source': '.runtime/active'},
            {'map_source': r'..\world'},
            {'storage': {'fixtures': 'C:/private/file'}},
            {'simulation': {'max_retries': -1}},
            {'check': {'warnings_as_errors': 'true'}},
        ]:
            with self.subTest(values=values), tempfile.TemporaryDirectory() as directory:
                tmp_path = Path(directory).resolve()
                with self.assertRaises(ValueError):
                    parse(tmp_path, **({'schema_version': 1, **values} if values else {}))

    def test_no_implicit_change_to_ordinary_operations(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = Path(directory).resolve()
            world(tmp_path)
            config = read_project(tmp_path)
            config['tool']['mcpywrap']['lobby'] = {'schema_version': 99}
            write_project(tmp_path, config)
            self.assertTrue(Core().execute('package', tmp_path)['artifact'].endswith('example-0.1.0.zip'))
            with self.assertRaisesRegex(ValueError, 'schema_version'):
                Core().execute('check', tmp_path)
