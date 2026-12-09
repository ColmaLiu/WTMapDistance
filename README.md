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

运行 `record.cmd` 后即可观察 8111。进入对局后，采集器默认通过可复用的 HTTP/1.1 连接，每 125 毫秒向 `/map_obj.json` 请求一次本人位置。地图信息和底图请求共用连接池。服务端关闭连接后会重新连接，遇到慢响应会跳过错过的采样时刻。控制台显示“8111 已取得本人坐标”和具体 x/y 时，说明接口已返回唯一有效的玩家位置。

每次点标的控制台输出也会显示当时的底图与本人位置状态。只要地图边界有效且底图下载成功，即使玩家列表暂时不可读，批次仍会保存底图。此时快照的 `status` 为 `no_player`，`player_xy` 为空，读取错误可在 `player_status` 查看。

在 `trace.json` 的 `context.telemetry_at_trigger` 和 `files.<帧名>.telemetry` 中，`objects_response_bytes` 统计采集器从 `/map_obj.json` 的 HTTP 200 正文实际读到的字节数。对应的 `objects_body_kind` 取值如下。

| 值 | 含义 |
| --- | --- |
| `empty` | 正文完整读完，共 0 字节 |
| `whitespace` | 正文只有空白字符 |
| `json_null` | 正文是 JSON 字面值 `null`，两端可有空白 |
| `other` | 其他已读完的正文，包括正常玩家列表、空数组和格式错误的内容 |
| `read_error` | 正文读取未完成，字节数为已读部分 |

字节数包括空白和 UTF-8 字节序标记。缺少这两个字段表示该快照没有可记录的响应正文诊断。

默认的 `objects_request_profile` 为 `pooled`，表示允许连接复用。空正文会让当次 `player_xy` 留空，后续请求继续使用同一模式。`objects_poll_interval_ms` 是本次与上次对象请求开始时刻的实际间隔，首次请求为 `null`。`objects_content_length` 是响应头中声明的字节数，缺少长度头时为 `null`。

如需对比请求方式，可运行 `record.cmd --map-transport adaptive`。此模式每轮完成后等待 400 毫秒，读到 0 字节后在 `close` 和 `identity` 请求头之间切换。

若游戏持续返回 0 字节，可以在同一局里观察连接官方 WT Assistant 战术地图前后的变化。有玩家报告连接后对象列表恢复。[游戏更新说明](https://warthunder.com/en/game/changelog/current/1863) · [同类空响应的实测反馈](https://forum.warthunder.com/t/the-response-for-127-0-0-1-8111-map-obj-json-in-the-webui-is-empty/355087)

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
