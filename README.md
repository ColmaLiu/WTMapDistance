# WT Map Recorder

《战争雷霆》小队标记采集器（Windows x64）。C# 负责热键、8111 采样和录像写入，小型 C++ DLL 通过 DXGI Desktop Duplication 截取游戏画面。游戏电脑需要 Windows 10/11 x64 和 .NET Framework 4.8 或更高版本。

## 在游戏电脑上使用

1. 将 ZIP 完整解压到可写目录，保持 `WTMapRecorder.exe` 与 `wtmd_dxgi.dll` 在同一目录。
2. 游戏使用窗口化或无边框模式，客户区完整位于一块未旋转的显示器上。双击 `check-capture.cmd` 后切回游戏，移动视角两三秒，在输出目录核对 `game-1.jpg` 和 `game-2.jpg`。
3. 双击 `record.cmd`，回到游戏正常点小队标记。未配置小队键时默认使用 `Ctrl+V`。看到“正在采样”表示已收到游戏画面。每次点标后，采集器收集随后约 0.72 秒的画面，随即在本批次的 `event-*/full/` 写入 JPG，并在控制台显示张数。一局中可以直接查看已写好的事件。
4. 一局结束后在采集器控制台按 `Ctrl+C`，等它打印“已完成”。打包整个批次，保留地图底图 `maps/` 和各事件的 `trace.json`、`full/*.jpg`。

DXGI 只截取屏幕上可见的游戏客户区。盖在游戏上的通知、置顶窗口和叠加层也可能出现在截图里。切出游戏、窗口跨屏或显示器旋转时，采集会暂停或提示不支持。

如果某次显示 `0 JPG`，请保留该事件的 `trace.json`。`context.capture_status_at_dispatch` 记录处理点标时的取帧状态，`context.trigger_to_dispatch_ms` 记录从检测到按键到处理它的延迟。

```powershell
.\record.cmd --hotkey middle
.\record.cmd --hotkey F8 --output "D:\WT-recordings"
.\record.cmd --no-telemetry
.\WTMapRecorder.exe --help
```

默认从本机 8111 读取地图和本人位置。录像使用 schema 2，每个采样时刻保存一张原分辨率完整游戏客户区 JPG，快照随帧写入。

每次点标的控制台输出也会显示当时的底图与本人位置状态。只要地图边界有效且底图下载成功，即使玩家列表暂时不可读，批次仍会保存底图。此时快照的 `status` 为 `no_player`，`player_xy` 为空，读取错误可在 `player_status` 查看。

## 构建和验证

在安装了 .NET Framework 4.8、Visual Studio C++ x64 工具和 Windows SDK 的电脑上，在已加载 x64 C++ 工具链的 PowerShell 中切换到项目目录，执行以下命令。也可用环境变量 `WTMD_ZIG` 指向 `zig.exe` 的完整路径，以 Zig 编译 C++ DLL。

```powershell
.\scripts\build.ps1
.\dist\WTMapRecorder.exe --version
.\scripts\test.ps1
.\scripts\package.ps1
```

构建产物在 `dist/`，可直接解压分发的 ZIP 为 `dist/WTMapRecorder-Windows-x64.zip`。测试使用合成图像和临时回环 HTTP 服务验证录像写盘和 8111 数据。真实显卡与游戏显示模式请用 `check-capture.cmd` 核对。

要在 Windows 桌面上验证前台录制和切出游戏的行为，可在装有 Pillow 的 Python 3 环境中运行 `python tests/live_check.py dist/WTMapRecorder.exe`。脚本会打开两个测试窗口并核对实际录下的画面。

授权条款见 [LICENSE](LICENSE)。
