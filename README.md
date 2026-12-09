# WT Map Distance

一个面向《战争雷霆》陆战的独立小地图测距工具。按下游戏中的小队标记键后，程序识别小地图里的玩家位置和新增或移动的黄色感叹号，计算两者距离，并通过置顶透明提示显示结果。

> 本项目是非官方第三方工具，与 Gaijin Entertainment 无关。实时测距通过游戏截图和本机 8111 地图接口工作。独立采集器可按需保存相同的地图资料供离线回放。

## 边玩边收集离线测试数据

**Windows 用户可以双击仓库根目录的 `record-with-map.cmd`。** 它会保存截图和本机地图资料，适合比较测距方案。`record.cmd` 关闭 8111 地图采样。两个入口默认均保存按键前后的完整游戏窗口和小地图，要仅保存小地图可运行 `.\record.cmd --roi-only`。启动器优先使用本机已构建的 `dist\WTMapRecorder.exe`，其次使用项目的 `.venv` 或当前 Python 环境。从新克隆的仓库使用时，需要先安装下面列出的源码依赖或自行构建采集器。

1. 建议先双击 `check-capture.cmd`，回到机库或试车场，移动视角两三秒。预检最多等待 45 秒，保存两张完整游戏图和对应小地图。打开 `recordings\check-...\game-2.png` 和 `roi-2.png`，确认完整画面与小地图范围。预检只验证画面更新，无法自动判断地图界面是否正确。
2. 使用窗口化或无边框模式。正式采集时照常点标即可。采集器读取已保存的显示器、截图区域和标记键；首次使用默认屏幕 0、右下角小地图和 `Ctrl+V`。每次事件的 `full\baseline.jpg`、`full\after-*.jpg` 是按键前后的原分辨率游戏客户区，同名 PNG 是从对应帧裁出的无损小地图。采集期间可以关闭原测距程序。
3. 一局结束后回到采集器窗口，按 `Ctrl+C` 等它写完。把**整个批次目录**压缩即可交给开发者。可以留下连按、标记没有出现或原地重复点标的事件。无需现场报距离、重复演示或手工标注。若从未在游戏里确认过某个距离，开发者也不会将算法自己的读数当成真值。

也可以在项目目录用命令行临时改绑定、显示器或区域，不会覆盖原配置。下面的数字仅是默认布局示例。

```powershell
.\record-with-map.cmd --hotkey middle
.\record.cmd --hotkey F8 --screen 0 --roi 0.8074 0.6919 0.1871 0.3000
```

支持键盘组合键、鼠标中键 `middle`、侧键 `x1` 和 `x2`。目标采样间隔 80 ms，保存按键前 360 ms 至按键后 720 ms 内收到的新帧。通过 Windows Graphics Capture 捕获前台游戏窗口，指定的游戏窗口无法提供新帧时会提示，不会改截整个桌面。默认保存完整客户区序列和小地图序列；`--context-only` 每个事件只额外保留一张完整的 `context.png`，`--roi-only` 只保存小地图，更省磁盘。连续多次点标的小地图逐像素相同时会发出警告。偶尔一次静止的画面可能是有效的。地图模式还会保存本局底图、网格和本人位置快照，接口不可用时仍可保存截图。原图可包含聊天、队友名或其他 HUD，分享前请先查看。

开发者收到文件后，可以用完整游戏画面检验自动定位，也可以用采集时裁出的小地图回放旧数据。

```powershell
python -m wtmd.replay ".\recordings" --full-frames --report full-frame-results.json
python -m wtmd.replay ".\recordings" --report live-results.json
python -m wtmd.game_map_check ".\recordings" --report grid-results.json
```

详见[离线回放、标注和误差统计](docs/offline-replay.md)、[参考项目与地图尺度实验](docs/map-research.md)及[代码审查和重构取舍](docs/design-review.md)。

## 功能

- 可录制自定义小队标记键，默认是 `Ctrl+V`。
- 从完整游戏客户区自动找到陆战小地图的位置和大小，识别新增的黄色感叹号，并将 8111 本人位置与同帧小地图对齐。
- 自动读取地图边界换算米数，支持网格、OCR 比例尺和手动标定。
- 提示框支持预览、拖动、缩放，并持久化位置和大小。
- 可保存完整调试会话，并用脚本离线重放识别流程。
- 可打包为单个 Windows GUI 可执行文件。使用项目提供的 Conda 环境打包时，会一并包含 Tesseract OCR。

## 工作原理

1. 程序保留按键前的游戏画面作为基准帧。
2. 用户设置的小队标记键由 `pynput` 旁路监听，按键仍会原样传递给游戏。
3. 按键后在多个时间点截取游戏画面，用 8111 底图的地形在完整客户区内定位小地图，并在同一片区域比较标记动画出现前后的变化。
4. 图像处理只保留黄色 HSV 区域，再按尺寸、宽高比和轮廓特征筛选感叹号候选。
5. 程序比较按键前后的候选中心，选出新增或移动的标记，并按该截图的采集时间匹配 8111 快照。程序将 `/map.img` 底图的地形特征与小地图对齐，把 `/map_obj.json` 的本人坐标投影到截图上。本人坐标缺失或过期时，改用该帧的玩家箭头。
6. 程序用 `/map_info.json` 的地图边界分别换算横、纵方向的米数。底图无法对齐时，先尝试接口的网格步长与截图中重复出现的网格线，再尝试 OCR 读取比例尺。勾选手动网格选项会优先使用填写的标定值。
7. 两个方向的距离合成为游戏地图上的水平直线距离，通过透明置顶窗口显示。实时测距和离线回放共用这套计算逻辑。

## 系统要求

- 游戏采集使用 Windows Graphics Capture，需要 Windows 10 1903 或更高版本，推荐使用当前版本的 Windows 10 或 Windows 11 x64。
- 源码可使用 Python 虚拟环境并执行 `python -m pip install -r requirements.txt`。需要 OCR 时另行提供 Tesseract 和英文语言数据，或使用下面的 Conda 环境。单独采集不需要 OCR。
- 游戏使用窗口化或无边框窗口模式。独占全屏可能导致桌面截图 API 获得黑屏。
- 当前自动定位面向陆战的北向方形小地图。更改游戏分辨率、HUD 缩放或小地图位置后，程序会按新画面重新定位。

## 从源码运行

```powershell
cd WTMapDistance
conda env create -f environment.yml
conda activate wt-map-distance
python app.py
```

## 使用方法

1. 启动游戏，并保持窗口化或无边框窗口模式。
2. 启动程序，点击“小队标记键”输入框，按下游戏中实际设置的小队标记键，然后保存设置。
3. 正常进入对局后即可点标。游戏提供 8111 底图时，程序会自动寻找小地图。点击“测试当前地图”可查看实际选区。
4. 当底图不可用或地形无法可靠匹配时，程序可使用保存的备用区域。需要设置备用区域时，调整“左、上、宽、高”四项屏幕比例并保存。
5. 比例尺自动识别失败时，填写并确认当前地图的每格米数，勾选“使用网格测距”。如果网格像素间距也需要手动校准，点击“点击校准网格”，在两条相邻网格线上各点一次，再勾选“使用手动网格间距”。后一个选项会同时使用填写的每格米数。两个选项均未启用时，无法识别自动尺度就不报距离。
6. 点击“预览提示”，拖动提示框调整位置，拖动右下角调整大小；点击“完成调整”保存。
7. 回到游戏按下小队标记键。识别成功后，提示框会显示玩家到标记的距离。

配置保存在：

```text
%LOCALAPPDATA%\WTMapDistance\config.json
```

## 调试会话

开启“保存每次标记的完整调试会话”后，每次有效的小队标记按键都会在以下目录创建一个独立会话：

```text
%LOCALAPPDATA%\WTMapDistance\debug
```

每个会话可能包含：

- `trace.json`：设置、前台窗口、显示器和 DPI、截图延迟、识别候选、玩家位置、OCR 结果以及成功或失败阶段。
- `baseline*.png`：按键前的小地图、黄色掩码和候选标注图。
- `maps/` 保存调试帧引用的 8111 底图。每个按键后截图对应的接口快照记录在 `trace.json` 中。
- `after-120ms*`、`after-220ms*`、`after-350ms*`：按键后的截图及中间识别结果。
- `ocr-input.png`、`selected-annotated.png`：OCR 输入和最终选择标注图，流程到达相应阶段时生成。
- `debug-index.jsonl`：位于调试根目录，汇总各次会话和结果。

使用当前代码离线重放会话：

```powershell
python -s scripts/replay_debug.py "C:\Users\<用户名>\AppData\Local\WTMapDistance\debug\<会话目录>"
```

## 测试

运行测试：

```powershell
python -s -m pytest -q tests
```

## 打包 Windows 可执行文件

仅构建独立采集器，无需 Tesseract。输出为 `dist\WTMapRecorder.exe`。

```powershell
python -s -m PyInstaller --noconfirm WTMapRecorder.spec
python scripts/package_recorder.py
```

第二条命令生成 `dist\WTMapRecorder-Windows-x64.zip`，内含双击启动器和简明使用说明。将压缩包完整解压到有写权限的目录即可在另一台 Windows x64 电脑上采集。

构建带 OCR 的实时测距界面请在 Conda 环境中运行下面的命令。

```powershell
python -s -m PyInstaller --noconfirm --clean WTMapDistance.spec
```

输出文件位于 `dist\WTMapDistance.exe`。

`WTMapDistance.spec` 是 PyInstaller 的构建配置，不是程序运行时配置。它指定 `app.py` 为入口、添加项目根目录搜索路径、声明 Windows 热键监听所需的隐藏导入，并从当前 Conda 环境中收集 Tesseract、相关 DLL 和英文 OCR 数据。因此，当前如需生成内置 OCR 的单文件程序，应使用 `environment.yml` 创建的 Conda 环境执行打包。这个文件经过项目定制，应提交到 Git，而 `build` 和 `dist` 目录不应提交。

## 项目结构

```text
WTMapDistance/
├── app.py                 # 程序入口
├── wtmd/                  # 截图、识别、热键、界面和配置代码
├── scripts/               # 调试会话重放工具
├── tests/                 # 单元测试和视觉回归测试
├── environment.yml        # Conda 环境
├── requirements.txt       # pip 依赖
└── WTMapDistance.spec     # PyInstaller 构建配置
```

## 已知限制

- 自动定位需要游戏提供对应底图，且小地图内有足够的可辨地形。备用区域以屏幕比例保存，使用备用区域时应确认它仍覆盖小地图。
- 地图配色、HUD 主题、录制状态图标、缩放动画和游戏更新都可能影响视觉识别。
- 游戏独占全屏、截图保护或系统级叠加层可能影响截图和提示框显示。
- 屏幕识别具有延迟和误差，本工具不适合作为精密测量来源。

## 许可证

本项目使用 MIT License，详见仓库中的 `LICENSE` 文件。
