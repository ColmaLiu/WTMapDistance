"""Inspect recorded War Thunder minimap events without a game or GUI."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from collections import Counter
from dataclasses import asdict
from datetime import datetime
from itertools import groupby
from pathlib import Path
from typing import Iterator

import cv2
import numpy as np
from PIL import Image

from .cli import configure_console
from .capture_quality import FrameStats, StaticSequence
from .full_replay import FullFrameReplay
from .game_map import load_recorded_map
from .map_registration import MapRegistrar
from .measurement import (LIVE_POST_DEADLINE_MS, LIVE_POST_DELAYS_MS, best_marker_frame,
                          confirmed_marker_pair, measure_marker, select_marker_frame)
from .minimap_locator import MiniMapLocator
from .replay_io import event_file, read_json_object, read_rgb_frame


def _number(value: object, name: str) -> float:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{name} 必须是有限数值")
    return float(value)


def _evaluate(label: dict, report: dict, post: dict, measure_frame, *, client_pixels: bool = False) -> dict:
    expectation = label.get("marker")
    if expectation not in ("present", "absent", "unsure"):
        raise ValueError("labels.json 的 marker 应为 present、absent 或 unsure")
    predicted = report["selected_frame"] is not None
    result = {"marker": expectation, "event_presence": None,
              "reference_frame": None, "errors": {}}
    if expectation != "unsure":
        result["event_presence"] = (
            ("tp" if predicted else "fn") if expectation == "present"
            else ("fp" if predicted else "tn")
        )
    fields = {"marker_xy", "player_xy", "distance_m"} & label.keys()
    if not fields:
        return result
    key = label.get("frame")
    if expectation != "present" or not isinstance(key, str) or key not in post:
        raise ValueError("坐标或距离标注需要 marker=present 及有效的按键后 frame")
    result["reference_frame"] = key
    measured = measure_frame(key)
    height, width, _ = post[key]["shape"]
    for field in sorted(fields):
        expected = label[field]
        observed_field = field.replace("_xy", "_client_xy") if client_pixels else field
        observed = measured.get(observed_field)
        if field == "distance_m":
            expected = _number(expected, field)
            if expected < 0:
                raise ValueError("distance_m 不可为负数")
            error = abs(observed - expected) if observed is not None else None
        else:
            if not isinstance(expected, list) or len(expected) != 2:
                raise ValueError(f"{field} 应为 [x, y]")
            x, y = (_number(v, field) for v in expected)
            if not (0 <= x < width and 0 <= y < height):
                raise ValueError(f"{field} 超出截图范围")
            error = math.dist((x, y), observed) if observed is not None else None
        result["errors"][field] = error
    return result


LIVE_TOLERANCE_MS = 55  # Recorder samples every ~80 ms; allow scheduling jitter.


def match_live_frames(offsets: dict[str, float]) -> dict[int, str | None]:
    """Match distinct samples to GUI timers. Max coverage, then min total time error."""
    states = {0: (0.0, {})}
    for key in sorted(offsets, key=lambda k: (offsets[k], k)):
        # Freeze prior states so one physical frame can fill at most one slot.
        for mask, (cost, slots) in list(states.items()):
            for i, delay in enumerate(LIVE_POST_DELAYS_MS):
                delta = abs(offsets[key] - delay)
                if delta > LIVE_TOLERANCE_MS or mask & (1 << i):
                    continue
                new_mask = mask | (1 << i)
                if new_mask not in states or cost + delta < states[new_mask][0]:
                    states[new_mask] = cost + delta, {**slots, delay: key}
    best_mask = max(states, key=lambda m: (m.bit_count(), -states[m][0]))
    return {delay: states[best_mask][1].get(delay) for delay in LIVE_POST_DELAYS_MS}


def _live_choice(before, detections, slots, intervals, measure_frame):
    seen = []
    previous = None
    for delay, key in slots.items():
        current = detections.get(key)
        if current is not None:
            seen.append(current)
            if (previous is not None and intervals[previous.key][1] < intervals[key][0]
                    and confirmed_marker_pair(before, seen, previous, current)):
                best = best_marker_frame(seen)
                if measure_frame(best.key)["distance_m"] is not None:
                    return best, delay
        previous = current
    return best_marker_frame(seen), None


def analyze_event(folder: Path, mode: str = "live", *, registration_cache=None,
                  full_frames: bool = False, locator=None, vehicle_view: str = "unknown") -> dict:
    if mode not in ("live", "all"):
        raise ValueError("回放模式需要为 live 或 all")
    if vehicle_view not in ("unknown", "ground", "air"):
        raise ValueError("回放载具视角应为 ground、air 或 unknown")
    trace = read_json_object(event_file(folder, "trace.json"))
    version = trace.get("schema_version")
    if type(version) is not int or version not in (1, 2) or trace.get("session_kind") != "recording":
        raise ValueError("需要 v1 或 v2 采集事件，调试记录请使用 scripts/replay_debug.py")
    full_frames = full_frames or version == 2
    status = trace.get("status")
    if status not in ("complete", "partial"):
        raise ValueError(f"未知的采集状态 {status!r}")
    context, files = trace.get("context"), trace.get("files")
    if not isinstance(context, dict):
        raise ValueError("缺少采集时的 context")
    if not isinstance(files, dict):
        raise ValueError("缺少 files 对象")
    offsets = {}
    for key, entry in files.items():
        if not re.fullmatch(r"(?:before-\d+|baseline|after-\d+)", key) or not isinstance(entry, dict):
            raise ValueError(f"无法识别的截图条目: {key}")
        offset = offsets[key] = _number(entry.get("offset_ms"), f"{key}.offset_ms")
        if key.startswith("after-") != (offset >= 0):
            raise ValueError(f"{key} 与记录时间正负不一致")
    if "baseline" in offsets and any(t > offsets["baseline"] for t in offsets.values() if t < 0):
        raise ValueError("baseline 并非最后一张按键前截图")
    keys = sorted(files, key=offsets.get)
    post = {key: files[key] for key in keys if key.startswith("after-")}
    if not full_frames:
        shapes = [files[key].get("shape") for key in keys]
        if any(shape != shapes[0] for shape in shapes):
            raise ValueError("同一事件中截图区域尺寸变化，无法比较像素")
    report = {
        "session": trace.get("session_id"), "recorded_status": status, "mode": mode,
        "vehicle_view": vehicle_view,
        "started_at": trace.get("started_at"),
        "recorded_message": trace.get("message"), "timing_ms": {key: offsets[key] for key in keys},
        "black_frames": [], "baseline_candidates": [], "frames": [], "selected_frame": None,
        "measurement": None, "evaluation": None, "live_slots": {},
    }
    client = trace.get("client_context")
    if not full_frames and client is not None:
        if (not isinstance(client, dict) or client.get("path") != "context.png"
                or client.get("frame") not in post or client.get("offset_ms") != offsets[client["frame"]]):
            raise ValueError("整窗截图与小地图帧记录不一致")
        with Image.open(event_file(folder, "context.png")) as full:
            if full.format != "PNG" or full.mode != "RGB" or client.get("shape") != [full.height, full.width, 3]:
                raise ValueError("整窗截图的尺寸或格式与记录不一致")
        report["client_context"] = client
    manifest = files if version == 2 else trace.get("full_frames", {})
    if version == 2 or "full_frames" in trace:
        if not isinstance(manifest, dict):
            raise ValueError("整窗画面序列记录格式错误")
        full_dir = event_file(folder, "full")
        for key, entry in manifest.items():
            if (key not in files or not isinstance(entry, dict) or entry.get("path") != f"full/{key}.jpg"
                    or entry.get("offset_ms") != offsets[key]):
                raise ValueError("整窗画面序列与帧记录不一致")
            if version == 2:
                shape = entry.get("shape")
                if (not isinstance(shape, list) or len(shape) != 3 or shape[2] != 3
                        or any(type(n) is not int or n <= 0 for n in shape)):
                    raise ValueError(f"{key} 缺少有效的完整画面尺寸")
            if not full_frames:  # The whole-window reader decodes the JPEG below.
                with Image.open(event_file(full_dir, f"{key}.jpg")) as full:
                    if full.format != "JPEG":
                        raise ValueError("整窗画面序列的图片格式错误")
        report["full_frames"] = {key: {"path": item["path"], "offset_ms": offsets[key]}
                                 for key, item in manifest.items()}
    if version == 1 and status == "complete":
        if not full_frames and context.get("image_mode") == "context" and client is None:
            raise ValueError("单张整窗模式缺少 context.png 记录")
        if context.get("image_mode") == "full" and set(trace.get("full_frames", {})) != set(files):
            raise ValueError("完整游戏画面序列与小地图的帧集合不一致")

    source = None
    if full_frames:
        source = FullFrameReplay(folder, manifest, locator if locator is not None else MiniMapLocator())
        report["input_source"] = "full_client_jpeg"
        report["localization"] = source.frames
    stats = FrameStats()

    def usable(key):
        image = source.read(key, files[key]) if source else read_rgb_frame(folder, key, files[key])
        if image is None:
            return None
        if stats.add(key, image):
            report["black_frames"].append(key)
            return None
        return image

    # Validate pre-roll frames too. Retain only the baseline and one post
    # image during detection, then reopen the selected frame for measurement.
    baseline = None
    for key in keys:
        if key not in post:
            image = usable(key)
            if key == "baseline":
                baseline = image

    def after_images() -> Iterator[tuple[str, np.ndarray]]:
        for key in post:
            image = usable(key)
            if image is not None:
                yield key, image

    by_key = {}
    before = []
    observations = []
    if baseline is None:
        for _ in after_images():
            pass
        report["outcome"] = "no_baseline"
    else:
        before, observations, best = select_marker_frame(baseline, after_images())
        report["baseline_candidates"] = [asdict(c) for c in before]
        by_key = {obs.key: obs for obs in observations}
        report["frames"] = [asdict(obs) for obs in observations]
        report["outcome"] = "no_marker" if by_key else "no_post"
    if source or mode == "live":
        # The live hotkey captures its scheduled frames before localization.
        # If its nearest recorded counterpart is unusable, that slot stays empty.
        slots = match_live_frames({key: offsets[key] for key in post})
        slots = {delay: key if key in by_key else None for delay, key in slots.items()}
    else:
        slots = match_live_frames({key: offsets[key] for key in post if key not in report["black_frames"]})
    measurements = {}

    def measure_frame(key: str) -> dict:
        if key in measurements:
            return measurements[key]
        observation = by_key.get(key)
        if observation is None or observation.selected is None:
            return {}
        entry = post[key]
        snap = entry.get("telemetry")
        image = source.read(key, entry) if source else read_rgb_frame(folder, key, entry)
        result = measure_marker(image, observation.selected, telemetry=snap, map_rgb=load_recorded_map(folder, snap),
                                registration_cache=registration_cache, replay_vehicle_view=vehicle_view)
        if source:
            x, y, _, _ = source.frames[key]["crop_xywh"]
            for name in ("player", "marker"):
                point = result.get(name + "_xy")
                result[name + "_client_xy"] = [x + point[0], y + point[1]] if point is not None else None
        measurements[key] = result
        return result

    if mode == "live":
        intervals = {}
        for delay, key in slots.items():
            if key is None:
                continue
            duration = _number(post[key].get("capture_ms", 0), f"{key}.capture_ms")
            if duration < 0:
                raise ValueError(f"{key}.capture_ms 不可为负数")
            # The recorder timestamps the midpoint of each capture.
            start = offsets[key] - duration / 2
            if 0 <= start <= LIVE_POST_DEADLINE_MS:
                intervals[key] = start, offsets[key] + duration / 2
            else:
                slots[delay] = None
        best, report["confirmed_at_slot_ms"] = _live_choice(before, by_key, slots, intervals, measure_frame)
        if observations and not any(slots.values()):
            report["outcome"] = "no_live_frames"
    report["live_slots"] = {str(delay): key for delay, key in slots.items()}
    if observations:
        report["selected_frame"] = best.key if best else None

    if report["selected_frame"] is not None:
        result = report["measurement"] = measure_frame(report["selected_frame"])
        if result["player_xy"] is None:
            report["outcome"] = "no_ground_player"
        elif result["distance_m"] is None:
            report["outcome"] = "no_scale"
        elif result["player_status"] == "unverified_recording":
            report["outcome"] = "unverified_distance"
        else:
            report["outcome"] = "measured"
    # Keep incomplete/black captures visible without treating them as
    # recognition failures or allowing them to inflate true negatives.
    quality = report["image_quality"] = stats.report()
    recorded_quality = trace.get("image_quality") or {}
    if quality["static_roi_sha256"] and recorded_quality.get("repeated_across_events") is True:
        if version == 2:
            # v2 fingerprints the archived JPEG bytes. Verify before attributing a
            # recorder warning to the current images, which may have been replaced.
            digest = recorded_quality.get("static_frame_sha256")
            full_dir = event_file(folder, "full")
            quality["repeated_across_events"] = bool(digest) and all(
                hashlib.sha256(event_file(full_dir, f"{key}.jpg").read_bytes()).hexdigest() == digest
                for key in keys
            )
        elif not full_frames:
            quality["repeated_across_events"] = recorded_quality.get("static_roi_sha256") == quality["static_roi_sha256"]
    ignore_v1_roi_warning = version == 1 and full_frames
    timing_ok = status == "complete" or (trace.get("capture_status") == "complete"
                                          and (ignore_v1_roi_warning or quality["repeated_across_events"]))
    report["eligible"] = (timing_ok and baseline is not None and bool(by_key)
                          and not report["black_frames"] and (mode == "all" or all(slots.values())))
    report["gameplay_verified"] = False
    label_path = event_file(folder, "labels.json") if version == 2 or not full_frames else None
    if label_path is not None and label_path.is_file():
        label = read_json_object(label_path)
        if type(label.get("gameplay_verified", False)) is not bool:
            raise ValueError("gameplay_verified 必须为布尔值")
        report["gameplay_verified"] = label.get("gameplay_verified", False)
        report["evaluation"] = _evaluate(label, report, post, measure_frame, client_pixels=version == 2)
        reference = report["evaluation"]["reference_frame"]
        if reference:
            report["evaluation"]["reference_in_window"] = mode == "all" or reference in slots.values()
    if quality["repeated_across_events"] and not report["gameplay_verified"]:
        report["eligible"] = False
    return report


def mark_repeated_images(events: list[dict]) -> None:
    """Check older v1 recordings and include the first affected event in each run."""
    def key(event):
        return (Path(event["folder"]).parent, event.get("image_quality", {}).get("static_roi_sha256"))

    for (_, digest), group in groupby(events, key):
        if not digest:
            continue
        sequence = StaticSequence()
        rows = list(group)
        repeated = False
        for row in rows:
            try:
                instant = datetime.fromisoformat(row["started_at"])
                seconds = instant.timestamp() if instant.tzinfo is not None else None
            except (ValueError, TypeError, OverflowError, OSError):
                seconds = None
            if sequence.observe(digest, seconds):
                repeated = True
        if repeated:
            for row in rows:
                row["image_quality"]["repeated_across_events"] = True
                if not row["gameplay_verified"]:
                    row["eligible"] = False


def summarize(events: list[dict]) -> dict:
    counts = Counter()
    comparisons = {field: [] for field in ("marker_xy", "player_xy", "distance_m")}
    labels = Counter()
    for event in events:
        if not event.get("eligible"):
            continue
        evaluation = event.get("evaluation")
        if not evaluation:
            labels["unlabeled"] += 1
            continue
        labels[evaluation["marker"]] += 1
        if evaluation["event_presence"]:
            counts[evaluation["event_presence"]] += 1
        for field, error in evaluation["errors"].items():
            comparisons[field].append(error)
    errors = {}
    for field, values in comparisons.items():
        scored = [value for value in values if value is not None]
        errors[field] = {"annotated": len(values), "compared": len(scored),
                         "mean_error": sum(scored) / len(scored) if scored else None}
    return {"events": len(events), "invalid": sum("error" in event for event in events),
            "eligible": sum(bool(event.get("eligible")) for event in events),
            "static_roi_events": sum(bool(e.get("image_quality", {}).get("static_roi_sha256")) for e in events),
            "repeated_static_roi_events": sum(bool(e.get("image_quality", {}).get("repeated_across_events")) for e in events),
            "labels_on_eligible": dict(labels), "event_presence": {k: counts[k] for k in ("tp", "fp", "tn", "fn")},
            "reference_frame_errors": errors}


def analyze_path(root: Path, mode: str = "live", *, full_frames: bool = False,
                 vehicle_views: dict[str, str] | None = None) -> dict:
    if not root.is_dir():
        raise ValueError(f"目录不存在: {root}")
    if (root / "trace.json").is_file():
        folders = [root]
    else:
        # Include incomplete event directories so missing traces are reported.
        folders = sorted(p for pattern in ("event-*", "*/event-*") for p in root.glob(pattern)
                         if p.is_dir() and not p.name.endswith(".tmp"))
    if not folders:
        raise ValueError("目录内没有采集事件")
    views = {}
    paths = {folder.relative_to(root).as_posix(): folder for folder in folders}
    for name, view in (vehicle_views or {}).items():
        name = Path(name).as_posix()
        folder = paths.get(name)
        if folder is None and len(folders) == 1 and name == folders[0].name:
            folder = folders[0]
        if folder is None or folder in views or view not in ("ground", "air"):
            raise ValueError(f"载具标注需要唯一的事件相对路径与 ground 或 air：{name}={view}")
        views[folder] = view
    events = []
    registrar = MapRegistrar()
    locator = MiniMapLocator()
    for folder in folders:
        try:
            event = analyze_event(folder, mode, registration_cache=registrar,
                                  full_frames=full_frames, locator=locator,
                                  vehicle_view=views.get(folder, "unknown"))
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, cv2.error,
                Image.DecompressionBombError) as exc:
            event = {"error": str(exc), "eligible": False}
        event["folder"] = str(folder.relative_to(root))
        events.append(event)
    mark_repeated_images(events)
    return {"summary": {"mode": mode, "live_tolerance_ms": LIVE_TOLERANCE_MS, **summarize(events)},
            "events": events}


def write_contact_sheet(folder: Path, report: dict, path: Path):
    """Create a chronological, unannotated view for offline human review."""
    from PIL import ImageDraw

    keys = list(report["timing_ms"])
    if not keys:
        raise ValueError("该事件没有可预览的图片")
    width, height = 248, 248
    columns = min(4, len(keys))
    sheet = Image.new("RGB", (columns * width, math.ceil(len(keys) / columns) * height), "#202020")
    draw = ImageDraw.Draw(sheet)
    for i, key in enumerate(keys):
        x, y = (i % columns) * width, (i // columns) * height
        if report.get("input_source") == "full_client_jpeg":
            if key not in report.get("full_frames", {}):
                continue
            frame_path = event_file(event_file(folder, "full"), f"{key}.jpg")
        else:
            frame_path = event_file(folder, f"{key}.png")
        with Image.open(frame_path) as frame:
            frame.thumbnail((width - 8, height - 25), Image.Resampling.LANCZOS)
            sheet.paste(frame, (x + 4, y + 21))
        draw.text((x + 4, y + 4), f"{key}   {report['timing_ms'][key]:+.1f} ms", fill="white")
    with path.open("xb") as output:
        sheet.save(output, format="PNG")


def parse_vehicle_views(items: list[str]) -> dict[str, str]:
    views = {}
    for item in items:
        event, sep, view = item.rpartition("=")
        if not sep or not event or event in views or view not in ("ground", "air"):
            raise ValueError("--vehicle-view 需要唯一的 事件目录=ground 或 事件目录=air")
        views[event] = view
    return views


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="离线回放 WTMapDistance 采集事件并评估可选人工标注")
    parser.add_argument("folder", type=Path, help="单个事件、单次采集或整个数据集目录")
    parser.add_argument("--mode", choices=("live", "all"), default="live",
                        help="默认按实时界面的取帧时刻回放，all 使用全部录制帧")
    parser.add_argument("--full-frames", action="store_true",
                        help="对 v1 录像也使用完整游戏截图与 8111 底图自动定位（v2 总是使用完整画面）")
    parser.add_argument("--vehicle-view", action="append", default=[], metavar="EVENT=ground|air",
                        help="人工确认的载具视角，可重复指定相对事件目录，例如 event-000003=air")
    parser.add_argument("--report", type=Path, help="保存完整 UTF-8 JSON 到一个新文件，终端只显示汇总")
    parser.add_argument("--sheet", type=Path, help="为单个事件生成按时间排列的 PNG 总览，保留原图")
    args = parser.parse_args(argv)
    try:
        views = parse_vehicle_views(args.vehicle_view)
        result = analyze_path(args.folder, args.mode, full_frames=args.full_frames, vehicle_views=views)
        if args.sheet:
            if not (args.folder / "trace.json").is_file() or result["summary"]["invalid"]:
                raise ValueError("--sheet 需要一个可读取的单独事件目录")
            write_contact_sheet(args.folder, result["events"][0], args.sheet)
        if args.report:
            with args.report.open("x", encoding="utf-8") as output:
                json.dump(result, output, ensure_ascii=False, indent=2, allow_nan=False)
        print(json.dumps(result["summary"] if args.report else result, ensure_ascii=False, indent=2, allow_nan=False))
        return 1 if result["summary"]["invalid"] else 0
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    configure_console()
    raise SystemExit(main())
