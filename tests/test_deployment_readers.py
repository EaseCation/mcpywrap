"""外来游戏进程的读者判定、缺失链接重建和重启等待旧进程退出。

全部使用临时目录和模拟进程，不启动、不终止任何真实游戏。
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from test_runtime_deployment import fixture

from mcpywrap_core.engines.host import EngineError
from mcpywrap_core.mcstudio.deployment_links import ManagedLinks, unlink
from mcpywrap_core.runtime import occupancy, storage
from mcpywrap_core.runtime.deployment import Deployment
from mcpywrap_core.runtime.deployment_inspection import (
    classify_reader,
    inspect,
    launch_config_path,
)
from mcpywrap_core.runtime.deployment_service import preview


def game(pid, config=None, arguments=None):
    """模拟同一资料目录下、没有会话归属的游戏进程。"""
    process = Mock(pid=pid, info={"pid": pid, "name": "Minecraft.Windows.exe"})
    process.environ.return_value = {}
    if arguments is None:
        arguments = ["C:/engine/Minecraft.Windows.exe"]
        if config is not None:
            arguments.append("config=" + str(config))
    process.cmdline.return_value = arguments
    return process


class ReaderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = fixture(self.root, "main")
        # 与真实布局相同：世界目录位于 com.netease 上两级的 minecraftWorlds。
        self.data = self.root / "MinecraftPE_Netease"
        self.engine = self.data / "games/com.netease"
        self.engine.mkdir(parents=True)
        self.manager = ManagedLinks(self.engine, self.project)

    def publish(self):
        deployment = Deployment(self.project)
        with deployment.lock():
            pack = deployment.prepare()
            deployment.begin_launch()
            deployment.publish_links(self.engine, [pack])
            deployment.commit()

    def keys(self):
        return sorted((storage.read(self.manager.path) or {"links": {}})["links"])

    def uuid(self, kind="behavior"):
        manifest = self.project / (kind + "_pack/manifest.json")
        return json.loads(manifest.read_text(encoding="utf-8"))["header"]["uuid"]

    def config(self, name, value):
        path = self.root / (name + ".cppconfig")
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def world(self, level_id, packs):
        world = self.data / "minecraftWorlds" / level_id
        world.mkdir(parents=True)
        (world / "netease_world_behavior_packs.json").write_text(
            json.dumps([{"pack_id": p, "version": [1, 0, 0]} for p in packs]),
            encoding="utf-8",
        )
        return world

    def refs(self):
        names = {Path(k).name.casefold() for k in self.keys()}
        uuids = {self.uuid("behavior").casefold(), self.uuid("resource").casefold()}
        return {"names": names, "uuids": uuids}

    def missing_link_plan(self, process):
        """已登记链接被外部清掉后重建：这是本次事故的实际路径。"""
        self.publish()
        for key in self.keys():
            unlink(self.engine / key)
        with patch("psutil.process_iter", return_value=[process]):
            return inspect(self.engine, self.project)

    def test_network_client_is_not_a_reader(self):
        # MC Studio 联机测试的配置没有 world_info，只有 room_info。
        config = self.config(
            "studio", {"world_info": None, "room_info": {"ip": "127.0.0.1", "port": 19132}}
        )
        plan = self.missing_link_plan(game(504, config))
        self.assertEqual(plan["blockers"], [])
        self.assertEqual(plan["observed_games"][0]["pid"], 504)
        self.assertEqual(len(plan["automatic"]), 2)

    def test_missing_link_is_rebuilt_while_unrelated_world_runs(self):
        config = self.config(
            "other",
            {"world_info": {"level_id": "other-world", "behavior_packs": ["other_bp"],
                            "resource_packs": []}},
        )
        self.world("other-world", ["00000000-0000-0000-0000-000000000001"])
        process = game(504, config)
        self.publish()
        keys = self.keys()
        for key in keys:
            unlink(self.engine / key)
        with patch("psutil.process_iter", return_value=[process]):
            self.publish()
        self.assertTrue(all((self.engine / key).is_dir() for key in keys))
        process.terminate.assert_not_called()
        process.kill.assert_not_called()

    def test_config_naming_our_link_blocks_as_active(self):
        self.publish()
        name = Path(self.keys()[0]).name
        config = self.config(
            "reader",
            {"world_info": {"level_id": "w", "behavior_packs": [name], "resource_packs": []}},
        )
        for key in self.keys():
            unlink(self.engine / key)
        process = game(77, config)
        with patch("psutil.process_iter", return_value=[process]):
            with self.assertRaises(EngineError) as caught:
                self.publish()
        self.assertEqual(caught.exception.code, "deployment_in_use")
        self.assertEqual(caught.exception.details["blockers"][0]["state"], "active")
        process.terminate.assert_not_called()

    def test_world_list_naming_our_uuid_is_a_reader(self):
        self.world("shared", [self.uuid()])
        config = self.config(
            "world", {"world_info": {"level_id": "shared", "behavior_packs": [], "resource_packs": []}}
        )
        state, reason = classify_reader(config, self.engine, self.refs())
        self.assertEqual(state, "reader")
        self.assertIn("shared", reason)

    def test_other_directory_with_our_uuid_is_a_reader(self):
        # 手动复制、同 UUID 的包目录会让引擎按 UUID 解析到本项目内容。
        copy = self.engine / "behavior_packs/manual_copy"
        copy.mkdir(parents=True)
        (copy / "manifest.json").write_text(
            json.dumps({"header": {"uuid": self.uuid(), "version": [1, 0, 0]}}), encoding="utf-8"
        )
        config = self.config(
            "copy", {"world_info": {"behavior_packs": ["manual_copy"], "resource_packs": []}}
        )
        self.assertEqual(classify_reader(config, self.engine, self.refs())[0], "reader")

    def test_missing_evidence_stays_unknown(self):
        cases = {
            "no_config": game(1, arguments=["Minecraft.Windows.exe"]),
            "unreadable_cmdline": game(2, arguments=Mock()),
            "missing_file": game(3, self.root / "absent.cppconfig"),
            "empty_config": game(4, self.config("empty", {"version": "3.10"})),
        }
        broken = self.world("broken", [])
        (broken / "world_behavior_packs.json").write_text("{not json", encoding="utf-8")
        cases["broken_world"] = game(
            5, self.config("broken", {"world_info": {"level_id": "broken"}})
        )
        for label, process in cases.items():
            with self.subTest(label):
                plan = self.missing_link_plan(process)
                self.assertEqual(len(plan["blockers"]), 1, plan["blockers"])
                self.assertEqual(plan["blockers"][0]["state"], "unknown")
                self.assertEqual(plan["observed_games"], [])
                for key in self.keys():
                    if (self.engine / key).exists():
                        unlink(self.engine / key)
                storage.write(self.manager.path, {"schema_version": 1, "links": {}})
                storage.write(
                    self.manager.ownership_path,
                    {"schema_version": 1, "owners": {}, "links": {}, "migrations": []},
                )
                (self.project / ".runtime/deployment-owner.json").unlink(missing_ok=True)

    def test_quoted_config_argument(self):
        process = game(9, arguments=["Minecraft.Windows.exe", 'config="C:\\a b\\x.cppconfig"', "errorlog=x"])
        self.assertEqual(launch_config_path(process), ("C:\\a b\\x.cppconfig", None))

    def test_retire_preview_ignores_unrelated_network_client(self):
        self.publish()
        config = self.config("studio", {"room_info": {"ip": "127.0.0.1"}})
        with patch("psutil.process_iter", return_value=[game(504, config)]):
            value = preview(self.project, "retire", root=self.engine)
        self.assertEqual(value["blockers"], [])
        self.assertTrue(value["can_apply"])
        self.assertEqual(value["observed_games"][0]["pid"], 504)


class ReleaseWaitTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve()
        self.session = "a" * 32
        directory = self.project / ".runtime/sessions" / self.session
        directory.mkdir(parents=True)
        self.config = directory / "runtime.cppconfig"

    def test_waits_until_old_game_exits(self):
        old = game(10, self.config)
        other = game(11, self.project / "elsewhere.cppconfig")
        rounds = [[old, other], [old, other], [other]]
        with patch("psutil.process_iter", side_effect=lambda *a, **k: rounds.pop(0)):
            occupancy.wait_released(self.project, self.session, timeout=5, interval=0)
        self.assertEqual(rounds, [])
        old.terminate.assert_not_called()
        other.terminate.assert_not_called()

    def test_timeout_reports_without_terminating(self):
        old = game(10, self.config)
        with patch("psutil.process_iter", return_value=[old]):
            with self.assertRaises(EngineError) as caught:
                occupancy.wait_released(self.project, self.session, timeout=0, interval=0)
        self.assertEqual(caught.exception.code, "deployment_in_use")
        self.assertEqual(caught.exception.details["pids"], [10])
        old.terminate.assert_not_called()
        old.kill.assert_not_called()

    def test_restart_waits_before_launching(self):
        from mcpywrap_core.runtime import groups

        order = []
        backend = Mock()
        backend.run.side_effect = lambda *a, **k: order.append("run") or {"session": "b" * 32}
        data = {"backend": "windows", "mode": "local", "level_id": "world"}
        with patch.object(groups, "membership", return_value=None), \
                patch.object(groups.sessions, "read", return_value=data), \
                patch.object(groups.sessions, "stop", side_effect=lambda *a, **k: order.append("stop")), \
                patch.object(groups.occupancy, "wait_released",
                             side_effect=lambda *a, **k: order.append("wait")), \
                patch.object(groups, "get_backend", return_value=backend):
            groups.restart(self.project, session=self.session)
        self.assertEqual(order, ["stop", "wait", "run"])


if __name__ == "__main__":
    unittest.main()
