# WT Map Distance

一个面向《战争雷霆》陆战的独立小地图测距工具。按下游戏中的小队标记键后，程序从 8111 读取本人地面载具的位置，识别小地图里新增或移动的黄色感叹号，计算两者之间的地图平距，并通过置顶透明提示显示结果。

> 本项目是非官方第三方工具，与 Gaijin Entertainment 无关。实时测距通过游戏截图和本机 8111 地图接口工作。

## 功能

- 可设置小队标记键，默认是 `Ctrl+V`。
- 从完整游戏客户区自动找到陆战小地图的位置和大小，识别新增的黄色感叹号，并将 8111 本人位置与同帧小地图对齐。
- 将小地图与 8111 底图对齐，根据地图边界把横、纵像素间距分别换算为米。
- 提示框支持预览、拖动、缩放，并持久化位置和大小。
- 可保存完整调试会话，并用脚本离线重放识别流程。
- 可打包为单个 Windows GUI 可执行文件。

## 工作原理

1. 开启监听后，程序持续读取 8111 底图并保留按键前的游戏画面。拿到有效底图和游戏画面时，后台提前定位小地图、提取底图地形特征，首次点标即可复用。等待期间约每两秒核对一次当前画面，换图、窗口变化或恢复监听时会重新准备。首次测距的坐标变换仍由选中的黄标帧拟合，并核对该帧的地形、边界及 8111 快照。
2. 用户设置的小队标记键由 `pynput` 旁路监听，按键仍会原样传递给游戏。
3. 按键后在多个时间点截取游戏画面，用 8111 底图的地形在完整客户区内定位小地图，并在同一片区域比较标记动画出现前后的变化。
4. 图像处理只保留黄色 HSV 区域，再按尺寸、宽高比和轮廓特征筛选感叹号候选。
5. 每取得一帧就开始识别。如果相邻两次采样都指向同一新增或移动的黄标，已有候选的位置一致，且所选帧有可用的 8111 坐标和地图比例尺，程序立即显示距离。其余情况继续采样到约 550 毫秒，再按候选得分判定。开启调试时也会收齐后续画面，后台写入记录。对局中程序每秒请求约 8 次 `/map_obj.json`。
6. 驾驶地面载具时，测距起点取自唯一的 `Player` 地面对象。切到无人机后，程序在每次响应中查找本人颜色的地面载具，核对它是否唯一，以及位置能否接上刚才确认的地面轨迹。确认成功时用这一帧的地面坐标测距。候选缺失、有多个候选或轨迹中断时，界面显示原因，距离留空。在无人机上才启动程序的情况下，先切回地面载具一次可建立位置记录。
6. 将配准后的底图宽、高与 `/map_info.json` 的东西、南北跨度对应，计算两个方向各自的每像素米数。若当前画面与底图无法对齐，界面提示定位失败。
7. 两个方向的距离合成为游戏地图上的水平直线距离，通过透明置顶窗口显示。实时测距和离线回放共用这套计算逻辑。

## 系统要求

- Windows x64 下默认使用 DXGI 桌面复制读取前台游戏的可见客户区，用操作系统提供的画面更新时间匹配点标。此方式不会启动带黄色边框的 WGC 会话。
- 选择“前台游戏画面”时，游戏需要完整显示在同一块未旋转的显示器上。置顶窗口、通知和其他叠加层也可能出现在画面中。遇到遮挡、屏幕旋转或显卡不支持桌面复制时，在“设置 → 截图方式”改选“窗口捕获 · WGC”。这个兼容选项需要 Windows 10 1903 或更高版本，Windows 可能显示捕获边框。
- 从源码运行可在 Python 虚拟环境中执行 `python -m pip install -r requirements.txt`，也可使用下面的 Conda 环境。
- 游戏使用窗口化或无边框窗口模式。独占全屏可能导致桌面截图 API 获得黑屏。
- 当前自动定位面向陆战的北向方形小地图。更改游戏分辨率、HUD 缩放或小地图位置后，程序会按新画面重新定位。

## 从源码运行

```powershell
cd WTMapDistance
conda env create -f environment.yml
conda activate wt-map-distance
.\dxgi\build.cmd
.\map_http\build.cmd
python app.py
```

从源码运行或打包前，先构建截图和 8111 读取组件。`dxgi\build.cmd` 使用 Visual Studio x64 C++ 工具链或 PATH 中的 Zig。`map_http\build.cmd` 使用系统 .NET Framework 4.x 的 C# 编译器。发布包内置两个组件，启动监听时会自动运行 8111 读取进程。

## 使用方法

1. 启动游戏，并保持窗口化或无边框窗口模式。
2. 启动后，窗口右上角会显示监听状态和当前小队标记键。如果和游戏里的绑定不同，打开“设置”，在“小队标记键”输入框按下游戏中的按键，再点“保存设置”。
3. 回到游戏照常点标。游戏内提示框显示距离，“测距”页会在同一帧小地图上用圆环标出本人、菱形标出黄标。如果无法测距，距离下方会显示具体原因。多屏时，可在“设置 → 提示显示器”选择提示框所在的屏幕，点击“保存设置”记住选择。
4. 点击“测试当前地图”可查看识别出的小地图。点击“调整游戏内提示”后，拖动提示框移动，把鼠标放在框上滚动滚轮缩放，也可以拖动右下角调整大小。点“保存调整”应用位置和大小，点“取消调整”恢复到本次调整前的设置。提示框获得焦点时，也可以按 Enter 保存或按 Esc 取消。
5. “运行日志”按时间记录每次测距的来源、监听状态和失败原因。

配置保存在：

```text
%LOCALAPPDATA%\WTMapDistance\config.json
```

## 离线回放采集数据

解压采集批次，保留事件目录和同批次 `maps/` 的相对位置。在测距项目目录运行以下命令，将输入路径改成实际位置。

```powershell
python -m wtmd.replay ".\recordings" --report replay-results.json
```

回放器逐事件识别格式。v2 录像用完整游戏截图、帧时间和当时的 8111 资料自动定位小地图。v1 录像默认读取小地图 PNG。如果 v1 录像还含完整画面序列，加 `--full-frames` 可检验自动定位。报告包含选中帧、测距结果和识别失败原因。详见[回放与标注说明](docs/offline-replay.md)和[地图数据研究](docs/map-research.md)。

## 调试会话

在“设置”中勾选“记录点标和地图测试”。点击“选择目录”可把新会话和索引写入指定文件夹，例如其他磁盘上的文件夹。“打开记录目录”会打开界面上当前选择的位置。“保存设置”会记住选择，供下次启动使用。要切回以下默认位置，点击“恢复默认”并保存。

```text
%LOCALAPPDATA%\WTMapDistance\debug
```

每次有效点标会生成一个以 `-hotkey` 结尾的目录，点击“测试当前地图”会生成一个以 `-map-test` 结尾的目录。切换目录后，已有会话仍可在原目录中查看和回放。

排查时，按出问题的时间找到对应目录，将**整个会话目录**压缩即可。在另一台电脑解压后可以离线重放，无需游戏运行。每个会话最多保存一张基准和四张按键后完整 PNG，文件大小随分辨率和画面变化。完整截图范围与当前截取模式一致，桌面测试模式下也会包含所选显示器上可见的内容。

- `full/` 保存实际取得的原分辨率画面。按键前的基准和按键后约 120、220、350、550 毫秒的画面各自关联时间、窗口几何和 8111 快照。地图测试保存它实际使用的一帧，并记录是否使用了缓存。缺少基准时仍会收集可用的按键后画面，切出游戏时保留此前已经取得的游戏帧。
- `maps/` 按 SHA-256 保存本会话引用到且取得的 8111 底图。即使定位小地图失败，完整截图和已取得的底图仍可用于排查。
- `telemetry.json.gz` 保存从触发前约两秒到取样结束的 8111 请求与坐标观测。可以按 `sample_id` 对照截图，检查响应长度、错误、对象过滤前的 JSON 和判定地面载具时使用的前一位置。解压后 `requests[].body_base64` 可还原保留的原始正文字节，`body_state` 区分完整、部分、截断及未取得的正文。若地图测试使用了这个时间窗口之前的缓存画面，`full_frames.preview` 仍有该帧及其快照，原始请求可能不在本次记录中。
- `trace.json` 记录设置、前台窗口、显示器、触发时的 8111 快照、完整帧清单、识别过程、距离和失败阶段。成功定位后仍会保存小地图裁图、黄色掩码和候选标注。成功测距的点标另有 `selected-annotated.png`。根目录下的 `debug-index.jsonl` 方便按时间查找会话。

距离显示后，截图可能还在后台保存。该次点标出现在 `debug-index.jsonl` 后即可复制整个会话。正常退出程序会等候写入完成。如果连续点标使三个会话同时等待写盘，程序会在运行日志里提示，最早的会话写完后恢复采样。

如果显示了距离，但怀疑选错黄标，打开该次点标目录的 `selected-annotated.png`。绿框是程序最终选中的黄标，橙框是其他候选，白色十字是用于测距的本人位置。将它与 `full/` 中点标前后的原图对照，就能核对程序量的是哪个点。`success` 表示程序算出了距离，标记是否选对仍需结合画面判断。

在项目环境中运行以下命令。回放会重新定位完整画面中的小地图，并分别列出当时的结果和本次重新计算的结果。

```powershell
python -s scripts/replay_debug.py "C:\Users\<用户名>\AppData\Local\WTMapDistance\debug\<会话目录>"
```

## 测试

运行测试：

```powershell
python -s -m pytest -q tests
```

## 打包 Windows 可执行文件

在 Windows x64 项目目录运行以下命令。单文件程序可直接启动。便携包需要完整解压，运行其中的 `WTMapDistance.exe`。两者使用同一份界面、图像处理代码和打包配置。

```powershell
.\dxgi\build.cmd
.\map_http\build.cmd
$env:WTMD_BUILD_LAYOUT = 'compact'
python -s -m PyInstaller --noconfirm --clean WTMapDistance.spec
python -s scripts/package_portable.py
```

输出为 `dist\WTMapDistance.exe` 和 `dist\WTMapDistance-Windows-x64.7z`。单文件程序在启动时将压缩的界面与图像库还原到本次运行的临时目录，并校验每个文件的 SHA-256。将 `WTMD_BUILD_LAYOUT` 设为 `file` 可使用 PyInstaller 的常规单文件布局。

便携包只需解压一次。可用 `tar -xf WTMapDistance-Windows-x64.7z` 解压，再打开 `WTMapDistance\WTMapDistance.exe`。生成便携包需要支持 7z/LZMA2 的 Windows `tar.exe`。

### 构建发行包使用的依赖

使用 CPython 3.12 x64，并先在独立虚拟环境中安装 `requirements.txt`。GitHub Actions 的 **Build OpenCV** 和 **Build NumPy wheel** 工作流可生成以下两个构建输入。

1. 将 `cv2-windows-x64-cp312` 解压至 `build/cv-runtime/`，使其中直接包含 `cv2.pyd` 和许可证文件。工作流从固定版本的 OpenCV 编译特征提取、配准、图像处理和编解码模块。
2. 将 `numpy-windows-x64` 解压至 `build/wheels/`。该 wheel 使用 NumPy 自带的线性代数实现。运行以下命令安装 wheel、验证依赖并执行测试，然后执行上面的打包命令。

```powershell
$wheel = (Get-Item build/wheels/numpy-*.whl).FullName
python -m pip install --no-deps --force-reinstall $wheel
$env:WTMD_CV_RUNTIME = (Resolve-Path build/cv-runtime).Path
$env:PYTHONPATH = $env:WTMD_CV_RUNTIME
python -c "import cv2, os; from pathlib import Path; assert Path(cv2.__file__).resolve() == Path(os.environ['WTMD_CV_RUNTIME'], 'cv2.pyd')"
.\dxgi\build.cmd
.\map_http\build.cmd
python -s -m pytest -q tests
```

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

- 自动定位需要本局的 8111 底图和小地图中可辨认的地形。标记期间小地图发生平移或缩放时，需等画面稳定后重新点标。
- 地图配色、HUD 主题、录制状态图标、缩放动画和游戏更新都可能影响视觉识别。
- 游戏独占全屏、截图保护或系统级叠加层可能影响截图和提示框显示。
- 屏幕识别具有延迟和误差，本工具不适合作为精密测量来源。

## 许可证

本项目使用 MIT License，详见仓库中的 `LICENSE` 文件。
