# 检查大厅地图并联调订单

在项目根执行下列命令。先确认 `mcpy check --help`、`mcpy lobby --help` 和 `mcpy run --help` 支持所需参数。也可在子命令前加 `--project <项目绝对目录> --non-interactive`。每次都同时检查退出码和 JSON 的 `ok`、`error`、`code`。

## 准备发布输入

地图项目的根目录应包含 `level.dat` 和 `db/`，一般不用额外配置。Addon 项目在现有 `pyproject.toml` 加入下表，把 `map_source` 换成项目内的基础世界目录。保留原来的 `project_type`。如果地图就在项目根，使用 `map_source = "."`。开发数据放在包目录和世界数据之外。

```toml
[tool.mcpywrap.lobby]
schema_version = 1
sdk = "3.10"
map_source = "worlds/demo"

[tool.mcpywrap.lobby.players]
host = { uid = 10001, name = "Alice" }
guest = { uid = 10002, name = "Bob" }
```

```text
mcpy --local check --target lobby-map --sdk 3.10 --json
mcpy --local package --target lobby-map --json
mcpy --local check --target lobby-map --sdk 3.10 --artifact <上一步的artifact> --json
```

先处理 `findings` 中标明的文件和行号，再重新打包。源码检查不会运行生成脚本。核对最终 ZIP 报告和 `coverage`，只交付返回的 `dist/<name>-map-<version>.zip`。不要复制运行目录、仿真数据库或引导脚本到业务包。普通 `package` 保持原打包目标。

## 按人数选择一个启动命令

仅支持 Windows ModPC 3.10 本地离线工程。不能与远程服务、App 绑定、外服或 MCS 认证混用。默认前台启动，需要避免抢焦点时显式加 `--background`。

```text
mcpy --local run --lobby-sim --lobby-uid 10001 --lobby-dir .runtime/lobby-sim/solo --no-gui --detach --json
mcpy --local run --lobby-sim --clients 2 --lobby-uid 10001 --lobby-uid 10002 --lobby-dir .runtime/lobby-sim/pair --no-gui --detach --json
```

保存返回的会话或组 ID。省略 UID 时使用配置，覆盖时按主机、客机顺序各给一个不同的正整数。切换人数或身份先停止旧会话，使用独立环境保留原数据。只有明确要清空选定环境的存储、订单和回执时才加 `--lobby-reset`。

```text
mcpy --local lobby status --session <sid> --wait 90 --json
mcpy --local lobby status --group <gid> --wait 90 --json
```

单人用 `--session`，双人用 `--group`，二选一。确认 `lobby.state=ready`、`bootstrap=verified` 和 `players_bound` 人数。双人还需核对组的 `connection_verified` 及双方身份。停在加入界面时查[双客户端联调](dual-clients.md)。涉及 UI 的通知先检查 `lobby.ui_ready`。

## 验证一次交易

以下示例面向双人组的客机。单人换为 `--session <sid>` 和主机 UID。每笔新交易使用唯一的请求 ID。用业务能识别的命令替换 `demo`，也可用已配置商品的 `--product <id>` 代替 `--cmd`。

```text
mcpy --local lobby buy --group <gid> --uid 10002 --cmd demo --request-id order-01 --json
mcpy --local lobby receipt --group <gid> --request-id order-01 --json
mcpy --local lobby status --group <gid> --json
```

结果未知先查 `receipt`，不要换 ID 重发。对照订单、审计和两端游戏画面确认是否只发放一次。仿真返回 `platform_verified=false`，不连接真实支付服务，也不证明线上兼容性。

## 按需测试异常和事件

```text
mcpy --local lobby fault --group <gid> --uid 10002 --operation storage.set --mode code2 --count 1 --json
mcpy --local lobby event urge --group <gid> --uid 10002 --json
mcpy --local lobby host --group <gid> --uid 10002 --json
mcpy --local lobby config --group <gid> --file dev/config.json --reread --request-id config-01 --json
```

`fault` 影响指定 UID 后续的操作，实验性 `code6` 还需要 `--experimental`。`event` 只发通知，不创建订单。`host` 转让逻辑房主，主机写入端不变。`config` 用已有 JSON 更新 UID 0 的 `op_config`，业务需主动读取。每步核对回执与实际游戏状态。

结束时仅停止本次创建的目标，使用 `mcpy --local stop --group <gid> --json` 或 `mcpy --local stop --session <sid> --json`。若部署恢复受阻，保留现场并查[故障定位](troubleshooting.md)。
