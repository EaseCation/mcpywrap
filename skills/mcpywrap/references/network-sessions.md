# 连接外部服务器与可选登录身份

用于外部游戏服务器，不用于创建本地世界。游戏服务器地址/UDP 端口与 Windows 远程服务的 HTTP endpoint 是不同地址；本机 localhost 不代表远程 Windows 的 localhost。

## 选择目标

```text
mcpy --local --project <已有会话目录> --non-interactive connect <游戏服务器> --port 19132 --detach --json
mcpy --remote <Windows服务HTTP地址> --project <调用端目录> --non-interactive connect <游戏服务器> --port 19132 --detach --json
```

connect 只用项目目录存放/定位会话，不要求 init，也不读取 server 目标等项目配置。远端必须 --detach；本机为 AI 调用也使用 detach。窗口策略与 run 相同：默认前台，需要不抢焦点时显式 `--background`，双客户端和重启保留策略；能力要求及输入限制见[本地会话](local-development.md#启动与找回)。首次跨机使用先读[远程执行端](remote-testing.md)。

项目长期固定目标时才配置：

```toml
[tool.mcpywrap.server]
host = "127.0.0.1"
port = 19132
```

随后可 `mcpy --local --project <项目> --non-interactive run --no-gui --detach --json`；远端改为 --remote 并保留 detach。配置 server 的 run 会校验本机项目/依赖，但不装配、上传或安装本地 Mod，也不执行 before_run。网络模式不接受 Map、--new、世界创建选项或实例 ID。

## 平台与身份

| 执行端 | 能力边界 |
|---|---|
| Windows 本机或 HTTP 服务 | 网络会话；可按用户需求显式传 --mcs-auth |
| Apple Silicon macOS | 只连接允许无认证开发客户端的服务器；运行包须支持网络协议，见[macOS 平台](macos-local.md) |
| 两个本机客户端 | 读[双客户端](dual-clients.md)，不能把单会话参数或同一账号复制当多玩家支持 |

无认证连接可用 `--player-name` 指定离线开发玩家名（含中文），规则、默认值和运行包要求见[自定义离线玩家名](local-development.md#自定义离线玩家名)；远端服务需声明 player-name 能力。

`connect --window-size 1280x720` 固定画面分辨率，运行中用 `window resize`；见[窗口尺寸](capture.md#窗口尺寸与画面分辨率)。

`--mcs-auth` 是每次启动的游戏身份选择，不写入 server.auth。仅用户需要登录身份时使用；由用户在 Windows MC Studio 登录，先核对 `doctor --mcs-auth --json` 的组件/策略结果。MCPY_REMOTE_TOKEN 只保护 HTTP 服务访问，与游戏身份无关。

组件存在不等于已登录，identity_provided 不等于服务器已接受认证。身份过期重新获取并新建会话；没有自动刷新，不通过复制账户文件或改设备身份解决。

远程 EXE/下载目录由 Windows serve 配置；调用端可按帮助覆盖完整 engine-version，不传 Windows 文件路径当本机项目。公开服务器是否接受此开发客户端由其认证和协议决定，不能从工具启动成功推断。

## 停在资源包下载确认页

服务器要求下载资源包时，Windows 游戏会停在确认页，等待点击后才进服。此时 `world_ready` 仍为 false：`runtime py`、`runtime install` 和 runtime input 的 game 后端都不可用，但 `screenshot`、`mouse`、`key`、`input-sequence` 以及 `windows-sendinput` 后端可用（执行端 0.8.4+）。用前台会话截图，按图中坐标和客户区尺寸点一次，再截图或等 HUD 确认：

```text
mcpy --remote <endpoint> --project <目录> screenshot --session <sid> --json
mcpy --remote <endpoint> --project <目录> mouse click --session <sid> --x <X> --y <Y> --width <截图宽> --height <截图高> --json
```

`--background` 启动的会话拒绝桌面键鼠并返回 `foreground_input_disabled`，需停止后用 `--foreground` 重新连接。执行端为 0.8.3 及更早版本时，这一页的桌面输入会返回“世界尚未就绪”，需升级执行端、重启 `mcpy serve` 并新建会话。工具不会自动接受下载。

## 开发服下发明文源码包

开发 APK 的游戏 importer 只能加载审核打包的 `.mcp`，服务器直接下发明文 `.py` 行为包会 ImportError。macOS 运行包 0.4.8+（connect 结果 `plain_source_packs=true`）在网络会话中自动为整包只含明文源码的下发包补充导入，无需参数；含 `.mcp`/`.mcs` 的包和混合包仍由游戏原流程加载，不受影响。

开发服测试流程：正常构建项目，把行为包源码放入自己测试服的资源包目录并重载/重启服务器，再 connect。客户端不读取本机源码目录，修改后需更新服务器资源并重连。是否真的按明文加载以游戏日志 `[PlainSourcePack] Loaded plain sources for <名称> <UUID> <版本>` 和模块初始化证据为准，`plain_source_packs` 只表示运行包具备该能力。正式客户端只接受审核后的 `.mcp`，明文包在开发服能运行不代表可以发布。Windows 和旧运行包不提供此报告，不要据此推断其行为。

## 查询、调试、退出

保存 endpoint/project/session，用相同目标执行 status、logs --source game|engine|worker 和 stop。进程 running 不证明进服；按日志、HUD 和业务状态核验。macOS 单会话 connection_verified 只表示曾观察到 HUD，不是持续在线探活或身份认证。

网络会话只提供客户端 Python。`runtime py --session <sid> --side client --file <本机探针.py> --json` 的结果处理见[运行时调试](runtime-debug.md)；输入使用[统一输入](runtime-input.md)。服务端 Python、本地 Mod 热更和外服服务端部署不属于网络会话能力。

响应丢失先 status --list 找回，不重复创建会话；有 request_id 时按原请求和相同参数查询/重试，不能用新 ID 盲目重发有副作用操作。一次性测试停止自己创建的会话，用户要求保留则报告目标。

只需连接、探针和日志并自动结束本次测试时，可用 `scripts/smoke.py --project <目录> --command <本机mcpy> --local --connect <服务器> --port 19132 --expect-log <标记>`；远程替换 --local 为 --remote。该模式不执行 package，不验证本地资源分发；没有标记/探针只证明进程启动。
