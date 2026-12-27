# 大厅地图检查、发布与本地仿真

检查和打包属于离线 Core 操作。仿真仅支持 Windows ModPC 3.10 本地离线会话，返回 `simulation=true`、`platform_verified=false`。本地回执不能证明平台审核、支付、发货或线上联机成功。完整操作示例见[大厅地图任务](../skills/mcpywrap/references/lobby-workflow.md)。

## 项目声明

`pyproject.toml` 的 `[tool.mcpywrap.lobby]` 可省略。声明时必须写整数 `schema_version = 1`。沿用 `[tool.mcpywrap]` 的 `project_type`。地图项目默认从项目根读取世界，Addon 项目可用下例指定基础世界，再加入自身的包和发布依赖。两者都需要 `level.dat` 和 `db/`。路径相对于项目，不能指向项目外、运行目录或发布目录。

```toml
[tool.mcpywrap.lobby]
schema_version = 1
sdk = "3.10"
map_source = "worlds/demo"

[tool.mcpywrap.lobby.room]
room_id = 100
mod_id = 900001
owner = "host"
max_count = 8

[tool.mcpywrap.lobby.players]
host = { uid = 10001, name = "Alice" }
guest = { uid = 10002, name = "Bob" }

[tool.mcpywrap.lobby.check]
profile = "netease-lobby-3.10"
warnings_as_errors = false
```

角色名标识房主和成员。UID 为正整数，UID 和名字各自唯一。房主必须在本次启动的角色中。可选子表使用同一前缀，未知字段会被拒绝。

| 子表 | 字段与用途 |
| --- | --- |
| `storage` | `op_config` 指向首次创建或重置时读入的 JSON。可声明排序键数组 `sort_keys` 和开发数据路径 `fixtures`，后者用于发布隔离，不自动导入数据。 |
| `store` | `catalog` 指向商品 JSON，其中 `schema_version` 为 1，`products` 数组的每项包含 `id`、`category_name`、`item_name`、`cmd` 和可选布尔值 `enabled`。 |
| `simulation` | `max_retries` 默认 5，`rank_refresh_seconds` 默认 120，均为非负整数。 |

## 检查与发布契约

`mcpy check --target lobby-map --sdk 3.10 [--artifact <zip>]` 默认只读检查源码和发布依赖，不执行工程脚本。指定 ZIP 时按成品目录结构检查。报告包含 `stage`、`rules_version`、`coverage`、`summary` 和按路径排序的 `findings`。检查范围包括世界包引用、manifest、开发文件、Python 2.7 语法和客户端模块兼容性。发现错误时 `ok=false`，CLI 返回非零退出码。

```python
from mcpywrap_core.api import Core

core = Core()
report = core.execute("check", project, target="lobby-map", sdk="3.10")
if report["ok"]:
    result = core.execute("package", project, target="lobby-map")
    archive = core.execute("check", project, artifact=result["artifact"])
```

`mcpy package --target lobby-map` 使用发布依赖和隔离的暂存目录，保留打包钩子。检查组装结果及最终 ZIP，确认输入未变后才替换 `dist/<name>-map-<version>.zip`。发布输入不能包含仿真副本、开发数据或运行时注入脚本。普通构建与打包沿用原目标和文件名，不解析大厅配置。

## 会话与恢复

`mcpy run --lobby-sim` 启动单人会话，添加 `--clients 2` 启动本地联调组。`--lobby-uid` 按主机、客机顺序各指定一次，省略时使用角色配置。`--lobby-dir` 选择项目内 `.runtime/lobby-sim/` 下的独立环境，默认 `local`。`--lobby-reset` 在启动时清空该环境的存储、订单和回执。复用会话或重启不会自动重置。

`mcpy lobby status|buy|receipt|fault|host|config|event` 使用 `--session` 或 `--group` 定位唯一主机写入端。仅在 `lobby.state=ready` 且在线身份符合预期后操作。订单和回执按环境持久化。结果未知时先查回执。

仿真只修改临时部署副本。世界与引导验证通过后仍保留恢复记录，确认进程退出后还原原部署。外部改写会阻止自动还原，处理方式见[部署恢复](deployment-recovery.md)。更换运行代码需重启。普通单人和双人启动均不启用仿真。
