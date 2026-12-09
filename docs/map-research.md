# 8111 能为黄标测距提供什么

实时测距和录制回放都使用 8111 提供的地图边界、底图和本人位置，从小地图截图中识别游戏小队黄标。下表依据 WTmonitorTerminal 的提交 `80a5b9d` 说明接口数据的来源。

| 问题 | 源码给出的证据 | 对本项目的意义 |
| --- | --- | --- |
| 如何取得本人位置和轨迹？ | 参考项目从 `/map_obj.json` 找 `icon=Player` 的点。它把归一化坐标乘完整底图的宽高，累积多个时刻的点形成轨迹，重生或位置跳变会清理或断开。见[对象解析](https://github.com/Fish-Fy/WTmonitorTerminal/blob/80a5b9d9439c2df85cd7425154ab0caf789eb777/src/agent/mapobj.py#L1-L18)和[轨迹更新](https://github.com/Fish-Fy/WTmonitorTerminal/blob/80a5b9d9439c2df85cd7425154ab0caf789eb777/src/ui/map_view.py#L1450-L1510)。 | 单个本人点可帮助辨别相似地形与验证坐标对齐。游戏小地图会缩放、平移或裁切，把该点直接乘 HUD 截图宽高会算错。 |
| 能识别哪张地图？ | `map_info` 有边界、网格及底图版本。参考项目按候选字段找场景名，无名时以网格几何生成分组，另外比较底图内容。其作者对已观察到的 `mission.json` 明确提到其中只有目标与状态。见[客户端注释](https://github.com/Fish-Fy/WTmonitorTerminal/blob/80a5b9d9439c2df85cd7425154ab0caf789eb777/src/agent/client.py#L1-L13)、[名称提取](https://github.com/Fish-Fy/WTmonitorTerminal/blob/80a5b9d9439c2df85cd7425154ab0caf789eb777/src/agent/mission.py#L107-L122)、[几何分组](https://github.com/Fish-Fy/WTmonitorTerminal/blob/80a5b9d9439c2df85cd7425154ab0caf789eb777/src/agent/poller.py#L43-L70)及[底图比对](https://github.com/Fish-Fy/WTmonitorTerminal/blob/80a5b9d9439c2df85cd7425154ab0caf789eb777/src/agent/map_identity.py#L77-L105)。 | 采集器保存底图内容摘要和几何，便于离线按图查看不同对局。显示名称、版本号和底图摘要各有不同用途，几何相同也可能是不同地图。 |
| 能用 8111 直接读出游戏小队黄标？ | 参考项目有[自己保存的标点方案](https://github.com/Fish-Fy/WTmonitorTerminal/blob/80a5b9d9439c2df85cd7425154ab0caf789eb777/src/store/markers.py#L58-L89)。其对象解析和轮询中未找到能证明游戏小队标记键对应某个专用 API 字段的实现。 | 暂时从按键前后 HUD 图像识别黄标。黄色玩家图标、界面里手工添加的标点、地图内其他玩家，都不能作为本人小队黄标的真值。当前采集器过滤其他对象，不能据此验证端口绝对不提供黄标。 |

本项目独立实现采样与比较，没有引入参考项目的源码、预缓存地图库或地图命名库。参考实现采用 [PolyForm Noncommercial 1.0.0](https://github.com/Fish-Fy/WTmonitorTerminal/blob/80a5b9d9439c2df85cd7425154ab0caf789eb777/LICENSE)。

## 启用采样并检查结果

```powershell
python -m wtmd.recorder --telemetry
```

按标记键和截图的时间都使用本机单调时钟。采集器后台轮询固定的 `127.0.0.1:8111`。只请求 `/map_info.json`、`/map_obj.json` 和低频的 `/map.img`，不使用系统代理、不跟随重定向。未开启开关时不会启动这个采样器。

- 每张源帧的 `trace.json → files → 帧名 → telemetry` 可包含 `map` 的边界、网格步长和版本，以及唯一、有效的 `player_xy`。位置是底图归一化坐标，记录只覆盖标记附近的截图。没有采集整局轨迹，也不会写入对象列表、聊天、昵称或其他玩家的位置。
- `age_ms` 表示该帧与最近一次已完成的对象请求中点的时间差，`request_ms` 是对象请求耗时。游戏没有在这里提供服务器侧测量时间；两项数值都来自采集器。超过 1.5 秒的旧样本仅返回 `stale`，不沿用坐标。读取对象前后核对地图信息，变化时记录 `map_changed`。
- 游戏有效但没有唯一的本人位置时记录 `no_player`，仍可研究网格。没进对局、端口关闭、响应异常均允许继续采集截图。在数据目录检索 `status`、`map_image_status` 可以区分原因。
- 取得当前底图后，采集器清除图像附加元数据，重新编码为 PNG，按内容保存为本次录制的 `maps/<map_image_sha256>.png`。后续帧引用其摘要，第一张帧可能仍为 `pending`。已成功采过且版本与几何不变时不会再次请求。底图过大、无效或缓存写满时仍可保存位置。单次录制最多保存 24 张不同底图。

## 用同一帧验证尺度

```powershell
python -m wtmd.game_map_check ".\recordings\某次采集" --report ".\grid-comparison.json"
```

参数可以是单个事件、一次采集或包含多次采集的目录，输出文件必须是新文件。回放使用完整采集窗口。如果有带帧名的人工标注，就比较那张帧；其余使用回放算法选中的帧。两种读数共用识别出的玩家和黄标像素坐标，专门比较下列两种尺度。

1. **HUD 尺度**沿用采集时设置的 HUD 比例尺、OCR 或手动标定。
2. **候选尺度**取同一帧最新有效的接口网格米数，除以画面估计的网格像素间距。识别器目前合并横竖网格间距，所以接口两个轴的米数不相等时放弃该读数。不能从地形斜线、HUD 主次网格或重复纹理中稳定识别网格时，这个假设仍可能出错。

先看 `reasons`、`candidate_estimates` 与 `visual_estimates`，了解两种方法各能算出多少帧和遗漏原因。每个事件至多选一帧。没有独立距离标注时，`median_disagreement_m` 只表示两种读数之间的中位绝对差。存在独立的 `labels.json → distance_m` 时，`paired_*_mae_m` 才会在**两种方法均有结果的同一批标注帧**上计算平均绝对误差，分母是 `paired_distance_labels`。坐标和距离标注见[回放说明](offline-replay.md)。整批没有可比较距离时，误差显示为 `null`。

如已标注像素位置，程序会检查同一帧的玩家或黄标是否与标注一致。全帧未检出黄标时记录 `no_marker`。有候选时，若标注的位置缺测，或相差超过 5 像素与截图短边的 1% 中的较大值，就以 `point_label_mismatch` 跳过这次尺度比较。这个容差是为人工点选中心留出的初始设置，事件报告也保留了实际像素误差。

**当前验证范围**包括模拟 8111 服务、可控几何的合成 HUD，以及同一场真实录制中两次点标的离线回放。跨地图覆盖率和移动中的精度仍需更多独立样本。

## 下一步优先用哪些样本

先按整局划分开发集和留出测试集，避免同一底图和同一按键的相邻帧分到两边。保留有无黄标、短间隔连续点标、玩家移动、HUD 改尺寸、遮挡、重生及切图等情况。按底图、缩放和分辨率分别查看结果，比较覆盖率与误差，单独检查两种方法差异大的帧。

## 实时测距如何使用底图

程序在 HUD 和同版本底图上提取 SIFT 地形特征，并用 RANSAC 排除不一致的匹配。匹配点需要覆盖足够大的画面区域，且投影方向与像素残差通过检查。验证通过后，用同一变换将归一化本人位置投影到截图，并根据地图两个轴的边界分别换算米数。后续点标会检查分散的地形小块，缩放或平移导致这些小块变化时重新匹配。

本人位置只在接口观测距截图不超过 650 毫秒时使用；更早的观测最多在 1.5 秒内用于静态地图几何。底图无法对齐时，回退到画面中的玩家箭头与可验证的网格或比例尺。这套输入计算的是游戏地图平面距离。
