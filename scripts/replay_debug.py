from __future__ import annotations

import argparse
import json
import math
import re
import sys
from dataclasses import asdict
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from PIL import Image

from wtmd.cli import configure_console
from wtmd.detection import detect_marker_candidates
from wtmd.game_map import load_recorded_map
from wtmd.live_minimap import LiveFrame, MapLocationError, MarkerScan, crop, locate_frame
from wtmd.map_registration import MapRegistrar
from wtmd.minimap_locator import MiniMapLocator
from wtmd.models import Sample
from wtmd.measurement import ScaleReading, measure_marker, select_marker_frame
from wtmd.replay import analyze_event
from wtmd.replay_io import event_file, read_json_object, read_rgb_frame


def _analyze_crops(folder: Path, trace: dict, vehicle_view: str) -> dict:
    files = trace.get("files", {})
    baseline_entry = files.get("baseline")
    if not baseline_entry:
        if trace.get("session_kind") == "hotkey" and trace.get("status") == "failed":
            for event in trace.get("events", []):
                if event.get("stage") == "minimap_location_failed":
                    details = event.get("details", {})
                    if not isinstance(details.get("reason"), str) or not details["reason"]:
                        raise ValueError("小地图定位失败事件缺少原因")
                    return {"session": trace.get("session_id"), "recorded_status": "failed",
                            "outcome": "minimap_location_failed", "reason": details["reason"],
                            "baseline_telemetry": details.get("baseline_telemetry"),
                            "post_frames": details.get("post_frames"), "distance_m": None}
        raise ValueError("调试会话中没有 baseline.png")
    baseline = read_rgb_frame(folder, "baseline", baseline_entry)
    keys = sorted((k for k in files if re.fullmatch(r"after-\d+ms", k)), key=lambda k: int(k[6:-2]))
    before, frames, best = select_marker_frame(
        baseline, ((key, read_rgb_frame(folder, key, files[key])) for key in keys)
    )
    selected = best.selected if best else None
    if selected is not None:
        scale_frame = read_rgb_frame(folder, best.key, files[best.key])
        recordings = (item["details"] for item in trace.get("events", [])
                      if item.get("stage") == "post_frame_captured")
        telemetry = next((item.get("telemetry") for item in recordings
                          if best.key == f"after-{item.get('requested_delay_ms')}ms"), None)
        map_rgb = load_recorded_map(folder, telemetry, debug_session=True) if telemetry else None
        measurement = measure_marker(scale_frame, selected, telemetry=telemetry, map_rgb=map_rgb,
                                     replay_vehicle_view=vehicle_view)
    else:
        measurement = {"player_xy": None, "player_status": "no_marker",
                       "scale": asdict(ScaleReading()), "distance_m": None}
    return {
        "session": trace.get("session_id"),
        "recorded_status": trace.get("status"),
        "baseline_candidates": [asdict(item) for item in before],
        "frames": [asdict(item) for item in frames],
        "selected_frame": best.key if best else None,
        "selected_marker": asdict(selected) if selected else None,
        "vehicle_view": vehicle_view,
        "player_xy": measurement["player_xy"],
        "player_status": measurement["player_status"],
        "scale": measurement["scale"],
        "distance_m": measurement["distance_m"],
        "measurement": measurement,
    }


def _recorded_result(trace):
    events = trace.get("events", [])
    if not isinstance(events, list) or any(not isinstance(e, dict) or not isinstance(e.get("details", {}), dict)
                                           for e in events):
        raise ValueError("调试会话的 events 格式无效")
    finish = next((event.get("details", {}) for event in reversed(events)
                   if event.get("stage") == "session_finished"), {})
    return {
        "session": trace.get("session_id"), "session_kind": trace.get("session_kind"),
        "recorded_status": trace.get("status"),
        "recorded_failure_stage": finish.get("failure_stage"),
        "recorded_reason": finish.get("message") or trace.get("message"),
        "recorded_write_errors": trace.get("write_errors", {}),
    }


def _load_full_frame(folder, key, entry, issues):
    if not isinstance(entry, dict) or entry.get("path") != f"full/{key}.png":
        raise ValueError(f"{key} 完整截图路径无效")
    start, end = entry.get("start_ms"), entry.get("end_ms")
    if (any(type(t) not in (float, int) or not math.isfinite(t) for t in (start, end))
            or start > end or (key == "baseline" and end > 0)
            or (entry.get("accepted", True) and key.startswith("after-") and start < 0)):
        raise ValueError(f"{key} 截图时间无效")
    if entry.get("geometry") is None or "telemetry" not in entry:
        raise ValueError(f"{key} 缺少画面几何或 8111 快照字段")
    snap = entry["telemetry"]
    if snap is not None and not isinstance(snap, dict):
        raise ValueError(f"{key} 的 8111 快照无效")
    full_dir = event_file(folder, "full")
    frame_path = event_file(full_dir, f"{key}.png")
    if not frame_path.exists():
        issues[key] = f"缺少完整截图 full/{key}.png"
        return None
    if not frame_path.is_file() or not 0 < frame_path.stat().st_size <= 128 * 1024**2:
        raise ValueError(f"{key} PNG 文件大小无效")
    image = read_rgb_frame(full_dir, key, {"path": f"{key}.png", "shape": entry["shape"]})
    terrain = load_recorded_map(folder, snap, debug_session=True)
    if snap and snap.get("map_image_status") == "ok" and snap.get("status") in ("ok", "no_player") and terrain is None:
        digest = snap.get("map_image_sha256")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError(f"{key} 记录的底图 SHA-256 无效")
        path = event_file(event_file(folder, "maps"), f"{digest}.png")
        if path.exists():
            raise ValueError(f"{key} 引用的底图未通过 SHA-256、尺寸或 PNG 格式校验")
        issues[key] = f"缺少该帧引用的底图 maps/{digest}.png"
    return LiveFrame(Sample(start / 1000, end / 1000, image, snap), (entry["geometry"], image.shape), terrain)


def _analyze_full_frames(folder, trace, vehicle_view):
    preview = trace["session_kind"] == "map-test"
    manifest = trace.get("full_frames", {})
    if not isinstance(manifest, dict):
        raise ValueError("full_frames 应为完整截图清单")
    # The live capture has a baseline and four post frames; allow up to five
    # 8K RGB frames while bounding memory before the first PNG is decoded.
    pixels = 0
    for key, entry in manifest.items():
        if (preview and key != "preview") or (not preview and key != "baseline" and not re.fullmatch(r"after-\d{1,5}ms", key)):
            raise ValueError(f"无效的完整截图标识 {key}")
        shape = entry.get("shape") if isinstance(entry, dict) else None
        if (not isinstance(shape, list) or len(shape) != 3 or shape[2] != 3
                or any(type(v) is not int or v <= 0 for v in shape)):
            raise ValueError(f"{key} 完整截图尺寸无效")
        pixels += shape[0] * shape[1]
        if shape[0] * shape[1] > 40_000_000 or pixels > 200_000_000 or len(manifest) > 16:
            raise ValueError("完整截图超过回放大小限制")
    issues = {}
    skipped = {}
    frames = {}
    for key, entry in manifest.items():
        if type(entry.get("accepted", True)) is not bool:
            raise ValueError(f"{key} 的 accepted 应为布尔值")
        frame = _load_full_frame(folder, key, entry, issues)
        if not entry.get("accepted", True):
            skipped[key] = entry.get("reason") or "采样时已排除该帧"
        elif frame is not None:
            frames[key] = frame
    report = {**_recorded_result(trace), "input_source": "full_client_png", "vehicle_view": vehicle_view,
              "input_issues": issues, "skipped_frames": skipped, "distance_m": None, "selected_frame": None,
              "selected_marker": None, "frames": [], "baseline_candidates": [], "measurement": None}
    first = "preview" if preview else "baseline"
    if not preview:
        report["baseline_telemetry"] = manifest.get("baseline", {}).get("telemetry")
        report["post_frames"] = {key[6:-2]: {"offset_ms": entry["start_ms"], "telemetry": entry["telemetry"]}
                                 for key, entry in manifest.items() if key.startswith("after-")}
    if first not in frames:
        return dict(report, outcome="missing_input", reason=issues.get(first, f"会话缺少 {first} 完整截图"))
    post_keys = sorted((key for key in frames if key.startswith("after-")), key=lambda key: int(key[6:-2]))
    if not preview and not post_keys:
        return dict(report, outcome="missing_input", reason="会话缺少可读取的按键后完整截图")

    locator = MiniMapLocator()
    view = None if vehicle_view == "unknown" else vehicle_view
    try:
        if preview:
            region = locate_frame(locator, frames[first])
            sample = crop(frames[first], region)
            candidates = detect_marker_candidates(sample.rgb)
            marker = candidates[0] if candidates else None
            selected_key = first
            if marker is not None:
                result = measure_marker(sample.rgb, marker, telemetry=sample.telemetry,
                                        map_rgb=frames[first].basemap_rgb, replay_vehicle_view=view)
            report["frames"] = [{"key": first, "candidates": [asdict(c) for c in candidates],
                                 "selected": asdict(marker) if marker else None}]
        else:
            scan = MarkerScan(locator, MapRegistrar(), frames[first], view)
            for key in post_keys:
                scan.add(key[6:-2], frames[key])
            reading = scan.finish()
            region = scan.region
            report["baseline_candidates"] = [asdict(c) for c in scan.before]
            report["frames"] = [dict(asdict(f.detection), key=f"after-{k}ms") for k, f in scan.frames.items()]
            marker = reading.frame.detection.selected if reading else None
            if reading:
                selected_key = f"after-{reading.frame.detection.key}ms"
                result = reading.measurement
    except MapLocationError as exc:
        return dict(report, outcome="minimap_location_failed", reason=str(exc))
    report["minimap_rect"] = region.rect
    if marker is None:
        return dict(report, outcome="no_marker", reason="当前地图没有识别到黄色候选" if preview else "未找到新增或移动的黄色感叹号")
    report.update(selected_frame=selected_key, selected_marker=asdict(marker), measurement=result)
    report.update({k: result[k] for k in ("player_xy", "player_status", "scale", "distance_m")})
    if result["player_xy"] is None:
        return dict(report, outcome="no_ground_player", reason=result["player_message"])
    if result["distance_m"] is None:
        return dict(report, outcome="no_scale", reason="无法确定地图尺度")
    return dict(report, outcome="measured")


def analyze_session(folder: Path, *, vehicle_view: str = "unknown") -> dict:
    trace_file = event_file(folder, "trace.json")
    if trace_file.stat().st_size > 32 * 1024**2:
        raise ValueError("trace.json 超过回放大小限制")
    trace = read_json_object(trace_file)
    if trace.get("session_kind") == "recording":
        return analyze_event(folder, vehicle_view=vehicle_view)
    version = trace.get("schema_version", 1)
    if version == 2 and trace.get("session_kind") in ("hotkey", "map-test"):
        return _analyze_full_frames(folder, trace, vehicle_view)
    if version != 1:
        raise ValueError(f"无法识别的调试会话版本或类型 {version} / {trace.get('session_kind')}")
    return {**_recorded_result(trace), **_analyze_crops(folder, trace, vehicle_view)}


def main() -> int:
    parser = argparse.ArgumentParser(description="离线重放 WTMapDistance 调试会话")
    parser.add_argument("folder", type=Path, help="包含 trace.json 的会话目录")
    parser.add_argument("--vehicle-view", choices=("unknown", "ground", "air"), default="unknown",
                        help="这次点标时人工确认的载具视角")
    args = parser.parse_args()
    try:
        result = analyze_session(args.folder.resolve(), vehicle_view=args.vehicle_view)
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        print(f"无法读取调试会话：{exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    configure_console()
    raise SystemExit(main())
