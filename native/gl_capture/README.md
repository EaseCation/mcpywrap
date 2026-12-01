# Windows OpenGL 进程内帧缓冲截图组件

用于 `mcpy screenshot --capture-backend gl` / `--capture-backend auto` 的可选 Windows x64 原生采集后端。

## 工作原理

- 默认截图路径仍保持无注入的 WGC / 前台回退，不触碰游戏进程。
- 仅在调用方显式选择 `--capture-backend gl` 或 `--capture-backend auto` 时，经校验的 `mcpy-gl-injector.exe` 在核对目标进程 PID、完整可执行文件路径和创建时间后，将 `mcpy-gl-capture.dll` 加载到受管 `Minecraft.Windows.exe` 进程中。
- `mcpy-gl-capture.dll` 使用 MinHook（BSD-2-Clause，位于 `minhook/`）在进程内挂钩 `gdi32full!SwapBuffers` 与 `opengl32!wglSwapBuffers`，在每帧提交前通过 `glReadPixels` 从当前 OpenGL BackBuffer 读取像素并恢复全部 GL 像素存储状态，经命名管道 `\\.\pipe\mcpy-gl-capture-<pid>` 与共享内存 `Local\mcpy-gl-frame-<pid>-<seq>` 返回给调用端编码为 PNG。
- 该路径不依赖 DWM 合成、窗口可见性或活动输入桌面，因此可在后台虚拟桌面免移窗截图，也可在 Windows 锁屏（`Win+L`）期间正常抓帧；会话停止时自动请求 `UNLOAD` 恢复钩子并卸载。

## 限制

- 仅适用于 x64 Windows 且使用 OpenGL 渲染的游戏引擎；若检测到全黑/全白空帧或引擎未使用 OpenGL，会拒绝返回空白图（`auto` 模式下未锁屏时自动回退到 WGC）。
- 面向受管开发/测试引擎，不保证兼容启用内核反作弊的零售进程；未签名构建在某些安全软件下可能被拦截。

## 构建与校验

完整开发构建运行 `python scripts/build_all_native.py`；已在 x64 MSVC 环境时可单独执行 `python scripts/build_gl_capture.py`。校验脚本为 `python scripts/check_gl_capture.py`。
