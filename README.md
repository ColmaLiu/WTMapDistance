# WT Map Recorder Native

《战争雷霆》小队标记采集器的 Windows x64 试验版。C# 负责热键、8111 采样和录像写入，小型 C++ DLL 通过 DXGI Desktop Duplication 截取游戏画面。游戏电脑需要 Windows 10/11 x64 和 .NET Framework 4.8 或更高版本。

## 在游戏电脑上使用

1. 将原生 ZIP 完整解压到可写目录，保持 `WTMapRecorderNative.exe` 与 `wtmd_dxgi.dll` 在同一目录。
2. 游戏使用窗口化或无边框模式，客户区完整位于一块未旋转的显示器上。双击 `check-capture.cmd` 后切回游戏，移动视角两三秒，在输出目录核对 `game-1.jpg` 和 `game-2.jpg`。
3. 双击 `record.cmd`，回到游戏正常点小队标记。默认键为 `Ctrl+V`，程序也会读取测距工具保存的小队键。`record-with-map.cmd` 是同一入口。
4. 一局结束后在采集器控制台按 `Ctrl+C`，等它打印“已完成”。打包整个批次，保留地图底图 `maps/` 和各事件的 `trace.json`、`full/*.jpg`。

旧 Python 采集器使用 Windows Graphics Capture（WGC），系统可能在目标窗口四周显示捕获边框。本版改用 DXGI，只截取前台游戏客户区当时在显示器上可见的部分；盖在游戏上的通知、置顶窗口和叠加层也可能出现在截图里。切出游戏、窗口跨屏或显示器旋转时，采集会暂停或提示不支持。其他程序自己的捕获提示由相应程序控制。

```powershell
.\record.cmd --hotkey middle
.\record.cmd --hotkey F8 --output "D:\WT-recordings"
.\record.cmd --no-telemetry
.\WTMapRecorderNative.exe --help
```

默认从本机 8111 读取地图和本人位置。录像继续使用 schema 2，每个采样时刻保存一张原分辨率完整游戏客户区 JPG，快照随帧写入。结果可直接交给[测距分支的离线回放工具](https://github.com/ColmaLiu/WTMapDistance/tree/dev/distance)。

## 构建和验证

在安装了 .NET Framework 4.8、Visual Studio C++ x64 工具和 Windows SDK 的电脑上，从 **x64 Native Tools Command Prompt** 打开 PowerShell，在项目目录执行以下命令。也可用环境变量 `WTMD_ZIG` 指向 `zig.exe` 的完整路径，以 Zig 编译 C++ DLL。

```powershell
.\scripts\build_native.ps1
.\dist\native\WTMapRecorderNative.exe --version
.\scripts\test_native.ps1
.\scripts\package_native.ps1
```

构建产物在 `dist/native/`，可直接解压分发的 ZIP 为 `dist/WTMapRecorderNative-Windows-x64.zip`。测试使用合成图像和临时回环 HTTP 服务验证录像写盘和 8111 数据。真实显卡与游戏显示模式请用 `check-capture.cmd` 核对。

要在 Windows 桌面上验证前台录制和切出游戏的行为，可在装有 Pillow 的 Python 3 环境中运行 `python tests/native/live_check.py dist/native/WTMapRecorderNative.exe`。脚本会打开两个测试窗口并核对实际录下的画面。

旧版 Python 采集器见 [dev/recorder 分支](https://github.com/ColmaLiu/WTMapDistance/tree/dev/recorder)。授权条款见 [LICENSE](LICENSE)。
