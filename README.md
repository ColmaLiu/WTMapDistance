# WT Map Distance

一个面向《战争雷霆》陆战的独立小地图测距工具。按下游戏中的小队标记键后，程序识别小地图里的玩家位置和新增或移动的黄色感叹号，计算两者距离，并通过置顶透明提示显示结果。

> 本项目是非官方第三方工具，与 Gaijin Entertainment 无关。实时测距只使用截图和热键。独立采集器可选择读取游戏提供的本机 8111 地图接口。两者均不读取游戏内存、不注入或拦截输入。

## 边玩边收集离线测试数据

**Windows 用户可以双击仓库根目录的 `record-with-map.cmd`。** 这一入口会同时采集小地图和本机地图资料，适合比较测距方案。只想保存小地图，请双击 `record.cmd`。两个启动器优先使用本机已构建的 `dist\WTMapRecorder.exe`，其次使用项目的 `.venv` 或当前 Python 环境。从新克隆的仓库使用时，需要先安装下面列出的源码依赖或自行构建采集器。

1. 使用窗口化或无边框模式。采集器读取已保存的显示器、小地图区域和标记键；首次使用默认屏幕 0、右下角小地图和 `Ctrl+V`。采集期间可以关闭原测距程序。
2. 启动后照常回到游戏点小队标，无需额外按录制键。第一次建议点一次，等约一秒再切回来，打开 `recordings\<批次>\event-000001\baseline.png` 看看是否包含完整小地图和比例尺，再看一张 `after-*.png` 确认标记能看清。截图内容以你的分辨率和 HUD 布局为准。
3. 一局结束后回到采集器窗口，按 `Ctrl+C` 等它写完。把**整个批次目录**压缩即可交给开发者。可以留下连按、标记没有出现或原地重复点标的事件。无需现场报距离、重复演示或手工标注。若从未在游戏里确认过某个距离，开发者也不会将算法自己的读数当成真值。

也可以在项目目录用命令行临时改绑定、显示器或区域，不会覆盖原配置。下面的数字仅是默认布局示例。

```powershell
.\record-with-map.cmd --hotkey middle
.\record.cmd --hotkey F8 --screen 0 --roi 0.8074 0.6919 0.1871 0.3000
```

支持键盘组合键、鼠标中键 `middle`、侧键 `x1` 和 `x2`。默认约每 80 ms 取一帧，按键前最多保留 360 ms，按键后最多保留 720 ms。只在本地写入标记事件前后的游戏小地图；切换窗口、黑屏、快速连按等情况可能产生 `partial` 样本。地图模式还会保存本局底图、地图网格和本人位置的可用快照，接口不可用时继续保存截图。没有连续的整局轨迹或桌面录像。共享前请查看 PNG，地图 HUD 和游戏叠加层可能包含你不希望分享的信息。

开发者收到文件后可以先跑批量回放，再比较网格尺度。

```powershell
python -m wtmd.replay ".\recordings" --report live-results.json
python -m wtmd.game_map_check ".\recordings" --report grid-results.json
```

详见[离线回放、标注和误差统计](docs/offline-replay.md)、[参考项目与地图尺度实验](docs/map-research.md)及[代码审查和重构取舍](docs/design-review.md)。

## 功能

- 可录制自定义小队标记键，默认是 `Ctrl+V`。
- 自动识别黄色感叹号和玩家箭头。
- OCR 识别小地图比例尺，也可强制使用手动比例尺和网格间距。
- 提示框支持预览、拖动、缩放，并持久化位置和大小。
- 可保存完整调试会话，并用脚本离线重放识别流程。
- 可打包为单个 Windows GUI 可执行文件，Tesseract OCR 会一并包含在程序中。

## 工作原理

1. 程序定期保存小地图基准帧。
2. 用户设置的小队标记键由 `pynput` 旁路监听，按键仍会原样传递给游戏。
3. 按键后在多个时间点截取小地图，以兼容标记图标出现的动画和延迟。
4. 图像处理只保留黄色 HSV 区域，再按尺寸、宽高比和轮廓特征筛选感叹号候选。
5. 程序比较按键前后的候选中心，寻找新增或移动的标记，并在选中标记的同一帧识别玩家的黄色箭头。当前检测器使用黄色 HSV 掩码。
6. 自动模式使用 OCR 读出的米数和同一比例尺横线的像素长度。启用网格测距后，使用填写的每格米数和自动检测或人工校准的网格间距。
7. 根据像素距离和比例换算实际距离，通过透明、置顶、鼠标穿透的 Qt 窗口显示结果。

## 系统要求

- Windows 10 或 Windows 11。
- 源码可使用 Python 虚拟环境并执行 `python -m pip install -r requirements.txt`。需要 OCR 时另行提供 Tesseract 和英文语言数据，或使用下面的 Conda 环境。单独采集不需要 OCR。
- 游戏使用窗口化或无边框窗口模式。独占全屏可能导致桌面截图 API 获得黑屏。
- 当前识别逻辑面向陆战方形小地图。更改游戏分辨率、HUD 缩放或小地图尺寸后通常需要重新校准。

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
3. 点击“测试当前地图”检查截图区域；预览应只包含右下角方形地图内部。
4. 如果区域有偏差，调整“左、上、宽、高”四个屏幕比例并保存。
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

- 默认区域以 2560 x 1600 和现有 HUD 比例为参考。其他分辨率使用归一化区域适配，但仍可能需要手动校准。
- 地图配色、HUD 主题、录制状态图标、缩放动画和游戏更新都可能影响视觉识别。
- 游戏独占全屏、截图保护或系统级叠加层可能影响截图和提示框显示。
- 屏幕识别具有延迟和误差，本工具不适合作为精密测量来源。

## 许可证

本项目使用 MIT License，详见仓库中的 `LICENSE` 文件。
