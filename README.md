# WT Map Recorder

《战争雷霆》小队标记采集器。它监听游戏中的小队标记键，在每次按键前后保存完整游戏窗口，用于离线开发和验证黄标测距。测距程序和回放命令在 [dev/distance 分支](https://github.com/ColmaLiu/WTMapDistance/tree/dev/distance)。

## 在游戏电脑上采集

1. 将 Windows x64 采集器 ZIP 完整解压到可写目录。首次运行可双击 `check-capture.cmd`，切回游戏、持续移动视角两三秒。打开控制台打印的预检目录，对照 `game-1.jpg` 和 `game-2.jpg` 是否都是清晰、不同的游戏画面。
2. 双击 `record.cmd` 并保持控制台开启，回到游戏正常点小队标即可。采集器默认读取游戏本机 8111 接口，保存地图底图、地图尺寸和逐帧本人位置。先启动游戏，再使用窗口化或无边框模式。截图跟随前台游戏窗口，可以换显示器、分辨率或 HUD 缩放。
3. 打完后回到控制台按 `Ctrl+C`，等它报告保存完成。把 `recordings` 下最新的整个批次目录一起压缩，保留同级的 `maps` 和各次点标的 `event-*`。完整游戏画面会包含当时可见的聊天和 HUD，分享前可以先查看。

采集器能单独运行。默认键为 `Ctrl+V`，安装过测距工具时会读取其已有的小队键。要临时指定其他绑定、保存位置，或关闭 8111，可以在采集器目录运行下面的命令。

```powershell
.\record.cmd --hotkey middle
.\record.cmd --hotkey F8 --output "D:\WT-recordings"
.\record.cmd --no-telemetry
```

支持键盘组合键、鼠标中键 `middle` 和侧键 `x1`、`x2`。旧启动器 `record-with-map.cmd` 也可继续使用。8111 暂时不可用或找不到本人时，采集器仍会保存游戏截图，接口状态记录在该帧的快照中。

## 批次里的文件

```text
recordings/<批次>/
  maps/<SHA-256>.png
  event-000001/
    trace.json
    full/before-00.jpg
    full/baseline.jpg
    full/after-00.jpg
    ...
```

每个采样时刻只写一张原分辨率的游戏客户区 JPEG。正常事件包含按键前最后一帧 `baseline`、较早的 `before-*` 和随后的 `after-*`。目标采样间隔为 80 毫秒，覆盖按键前 360 毫秒和按键后 720 毫秒。文件数量取决于游戏送达的新帧。

`trace.json` 的 `schema_version` 为 2。`files` 对每帧记录文件路径、图像尺寸、相对按键的毫秒偏移，启用 8111 时还记录该帧的遥测。不同事件可通过摘要引用同一张游戏底图。若 `status` 是 `partial`，可查看 `message` 区分切走窗口、缺帧、空白图和跨事件重复画面。连续点标或点标未出现的样本也有回放价值。

## 从源码运行和打包

Windows 图形捕获需要 Windows 10 1903 或更高版本。从此分支的项目目录安装依赖后可直接运行。

```powershell
python -m pip install -r requirements.txt
python -m wtmd.recorder --help
python -m wtmd.recorder
```

安装 Conda 的环境也可使用 `conda env create -f environment.yml`、`conda activate wt-map-recorder`。在项目目录执行下面的命令运行测试并打包。

```powershell
python -s -m pytest -q tests
python -s -m PyInstaller --noconfirm WTMapRecorder.spec
python scripts/package_recorder.py
```

可分发的 `dist/WTMapRecorder-Windows-x64.zip` 包含独立 EXE、启动器和简明说明，游戏电脑上解压即可使用。项目采用 [MIT 许可证](LICENSE)。
