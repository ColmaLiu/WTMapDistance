# 用实战录像离线验证测距

一次小队点标对应一个事件。回放需要按键前后的截图和同一时刻的地图资料。请解压整个采集批次，保留事件目录、各自的 `trace.json` 和同批次 `maps/` 的相对位置。正常采集可以留空标注。

## 先确认录进了什么

在已经安装项目依赖的环境里运行以下命令。将路径换成实际生成的目录。示例中的 `录制批次` 代表一次录制生成的子目录。

```powershell
python -m wtmd.replay ".\recordings\录制批次\event-000001" --sheet first-mark.png --report first-mark.json
python -m wtmd.replay ".\recordings" --report replay-results.json
```

第一条命令生成按时间排列的原图缩略图。用 `baseline` 核对点标前的画面，再在 `after-*` 中核对黄标出现的时机。负毫秒表示按键前，正毫秒表示按键后。报告和总览都只写新文件，重复运行时请更换输出名。

第二条命令逐事件识别 `trace.json` 的 `schema_version`，校验帧清单并调用实时界面使用的黄标选择和测距算法。

| 录像格式 | 默认回放输入 | 标注坐标 |
| --- | --- | --- |
| v2 完整截图 | `full/*.jpg`、逐帧 8111 快照和 `maps/` 底图 | 原始完整 JPG 的像素 |
| v1 小地图或双份截图 | 事件根目录的 `baseline.png`、`after-*.png` 等裁图 | 原始小地图 PNG 的像素 |

## 从完整游戏画面检验自动定位

v2 录像在每个采样时刻保存一张完整游戏客户区 JPG。回放器从完整画面里自动寻找小地图，再对齐按键前后的地图和黄标。若某帧没有可校验的 8111 底图，报告会在该帧记录 `no_verified_map`。缺少可定位的基准或点标后画面时，该次测距为空。

部分 v1 录像除了小地图 PNG 也保留了整段 JPG 序列。要单独检验这类录像的全图自动定位，可使用以下命令。此模式使用整帧坐标，v1 的裁图标注仅用于裁图回放。只有裁图或单张整窗 `context.png` 的 v1 录像，请用默认回放命令读取小地图。

```powershell
python -m wtmd.replay ".\recordings" --full-frames --report full-frame-results.json
```

`localization` 列出每帧自动找到的 `located_xywh` 和实际用于对比的 `crop_xywh`，四个数分别是左、上、宽、高，单位为完整游戏画面的物理像素。`measurement.marker_client_xy` 和 `player_client_xy` 可直接画回整帧核对。按键期间地图缩放、平移或消失时，无法与基准对齐的帧会标出原因。

有些录像保存了 8111 本人坐标，但没有记录载具类型。确认当时的游戏视角后，可以按相对事件路径标注。对单个事件运行时，路径使用 `.`。

```powershell
python -m wtmd.replay ".\recordings\一局的目录" --vehicle-view event-000001=ground --vehicle-view event-000002=air --report results.json
```

地面视角标注只补充载具身份，坐标仍取自该帧的 8111 快照。缺少载具类型且未标注时报告将结果标为 `unverified_distance`。带有地面跟踪数据的飞行帧会校验 `ground_vehicle_status`、`ground_vehicle_xy` 和同帧的 `ground_vehicle_candidates`。确认成功时，`distance_m` 是地面载具到黄标的距离，`player_status` 为 `ground_candidate_8111`。无法确认时地面距离为空，`player_message` 给出原因。离线字段 `controlled_player_distance_m` 单独列出当前受控对象到黄标的地图平距。

## 如何读结果

回放会统计每次事件中不同的小地图帧数，并核对同一批次里相隔至少三秒的连续静止事件。如果画面一直逐像素相同，批量评估会排除整组。只出现一次静止可以是真实的静止画面。报告用录像中该帧的 8111 地图边界和底图计算尺度。缺少必要数据时，该帧的距离为空。

- `timing_ms` 列出源帧相对按键时间，`frames` 记录各按键后截图内的候选及该帧胜出者。默认 `--mode live` 从录制中为实时界面的 120、220、350、550 毫秒各匹配一帧，允许相差 55 毫秒。先尽量匹配所有时刻，再最小化总时间误差，同一帧只用一次。`live_slots` 显示实际匹配，缺少时为 null。任一时刻缺帧，此事件仍显示识别结果，但不计入默认评估。回放只能近似实时采样，不能复原当时没有抓到的画面。
- `live` 模式逐个检查匹配的采样时刻。连续两次取样的时间互不重叠、此前出现的有效新候选都在当前黄标中心 3 像素范围内，且其中最高分帧有可用距离时，回放会固定该帧和距离。`confirmed_at_slot_ms` 给出满足条件时的计划采样时刻，实际截图偏移见 `timing_ms`。如果始终未能提前确认，该字段为 null，回放选用已匹配帧中分数最高的黄标。
- `selected_frame` 是当前模式选择的帧。另跑一次 `python -m wtmd.replay ".\recordings" --mode all --report all-frames.json` 会在覆盖至约 720 毫秒的全部按键后截图里选择得分最高的黄标。若同一事件仅在 all 模式命中，可查看帧时间评估黄标是否出现得较晚。
- `measurement` 给出选中帧的黄标、玩家位置、比例来源和游戏地图平面距离。`outcome` 指明在哪一步失去信息，如 `no_baseline`、`no_post`、`no_marker`、`no_player` 或 `no_scale`。没有比例仍可以检查黄标识别。
- 在 `measurement` 中，`player_source` 说明 8111 本人坐标及载具身份的依据，`telemetry_age_ms` 是截图与接口观测的时差。`scale.meters_per_pixel_xy` 给出横纵两轴各自的米数比例。底图对齐成功时，`registration` 还包含定位依据的地形匹配点数和其中位像素残差。
- `recorded_status=partial` 的残缺事件可单独检查。`eligible=false` 表示该事件不参加评估。例如快速连按截短了采集窗口，或者只有黑屏。截到了地图菜单或错误 HUD 也可能有正常颜色，机器无法仅靠这一检查发现，应留为未标注或标为 `unsure`。
- 文件损坏或标注格式错误时，报告在该事件下写入 `error`，批次中其他事件正常处理。命令退出码 `0` 表示已处理，`1` 表示报告中有坏样本，`2` 表示输入目录或输出命令有误。未标注、没有检出或局部失败不会被误报为文件损坏。

## 有需要再标注

可以在事件目录里新增 UTF-8 的 `labels.json`，无需修改原始 `trace.json`。只有人工独立确认过的事实才写入标注。不要把当前算法的预测复制回去充当真值。

最简单的负例是 `{"marker":"absent"}`，表示查看整个录制窗口后，确实没有新增或移动的游戏小队标记。看不清或有歧义可用 `{"marker":"unsure"}`。能确认出现过但无法读出位置时，写 `{"marker":"present"}` 即可。

如果在某一帧能确认位置或独立参考距离，可以填写下列字段。坐标以原图左上角为原点，向右为 x，向下为 y。v2 坐标请在完整 JPG 上读取，v1 默认回放的坐标请在小地图 PNG 上读取。`distance_m` 填独立确认的游戏地图平面距离，未知时省略。下列数值仅示范格式。

```json
{
  "marker": "present",
  "frame": "after-02",
  "marker_xy": [240, 210],
  "player_xy": [105, 107],
  "distance_m": 340
}
```

`event_presence` 中的 tp、fp、tn、fn 分别统计有无新黄标的判断，不能反映候选中心是否正确。位置和距离只和人工指定的同一帧比较，即使整段事件的最高分出现在另一帧。`reference_in_window` 表示这张人工参考帧是否在当前模式的可选范围内。参考帧的误差可用于研究识别本身，即使它晚于在线窗口。`reference_frame_errors` 对黄标和玩家计算像素距离，对地图距离计算米数绝对误差。`annotated` 是有效标注数，`compared` 是算法确实给出该量的次数。平均误差应和这两个数一起看，避免大量缺失被较小的误差掩盖。

调阈值时，整局留出作为测试集，把同一局的连续标记放在同一组，减少几乎相同的背景同时进入开发集和测试集。保留没点成功、原地重复标、连续按键和玩家移动等样本。若以后只有某类地图或 HUD 表现异常，优先回放那一组。
