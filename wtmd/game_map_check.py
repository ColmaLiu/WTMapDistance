"""Offline War Thunder HUD experiment: compare two scales on the same marker."""
from __future__ import annotations

import argparse
from collections import Counter
import json
import math
from pathlib import Path
from statistics import mean, median
import sys

import cv2

from .detection import detect_grid_spacing, detect_regular_grid
from .game_map import _number, _pair, load_recorded_map
from .measurement import measure_marker
from .models import MarkerCandidate
from .replay import analyze_path, parse_vehicle_views
from .replay_io import event_file, read_client_frame, read_json_object, read_rgb_frame


def candidate_scale(telemetry, grid_px):
    if not isinstance(telemetry, dict):
        return None, "no_telemetry"
    if telemetry.get("status") not in ("ok", "no_player"):
        return None, "telemetry_unavailable"
    age = telemetry.get("age_ms")
    if not _number(age) or not 0 <= age <= 1500:
        return None, "stale_telemetry"
    info = telemetry.get("map")
    steps = info.get("grid_steps") if isinstance(info, dict) else None
    if not _pair(steps) or min(steps) <= 0:
        return None, "no_grid_steps"
    # The HUD estimator pools vertical and horizontal line spacing. It has
    # no per-axis estimate, so comparing an asymmetric API grid is ambiguous.
    if not math.isclose(steps[0], steps[1], rel_tol=1e-5):
        return None, "unequal_grid_steps"
    if not _number(grid_px) or grid_px <= 0:
        return None, "no_hud_grid"
    return steps[0] / grid_px, "ok"


def _recorded_grid_scale(frame, config):
    """Reproduce the historical calibration solely for this offline comparison."""
    if not isinstance(config, dict):
        return None
    if config.get("force_manual_grid") is True:
        pitch = config.get("manual_grid_px")
    elif config.get("force_manual_scale") is True:
        pitch = detect_grid_spacing(frame)
    else:
        return None
    step = config.get("manual_scale_m")
    return step / pitch if _number(step) and step > 0 and _number(pitch) and pitch > 0 else None


def _compare(folder: Path, replay: dict) -> dict:
    row = {"folder": replay["folder"], "vehicle_view": replay.get("vehicle_view")}
    if not replay["eligible"]:
        return {**row, "reason": "invalid_event" if replay.get("error") else "partial_event"}
    evaluation = replay.get("evaluation") or {}
    if evaluation.get("marker") in ("absent", "unsure"):
        return {**row, "reason": "not_a_positive_label"}
    if "distance_m" in evaluation.get("errors", {}):
        labels = read_json_object(event_file(folder, "labels.json"))
        row["expected_m"] = labels["distance_m"]
    key = evaluation.get("reference_frame") or replay.get("selected_frame")
    row["frame"] = key
    if not key:
        return {**row, "reason": "no_marker"}
    obs = next((x for x in replay["frames"] if x["key"] == key), None)
    if obs is None or obs.get("selected") is None:
        return {**row, "reason": "no_marker"}
    trace = read_json_object(event_file(folder, "trace.json"))
    entry = trace["files"][key]
    if replay.get("input_source") == "full_client_jpeg":
        full = read_client_frame(folder, key, entry["shape"])
        x, y, width, height = replay["localization"][key]["crop_xywh"]
        frame = full[y:y + height, x:x + width]
        recorded_config = None  # v1 grid annotations apply only to its recorded crop.
    else:
        frame = read_rgb_frame(folder, key, entry)
        recorded_config = trace["context"].get("config")
    snap = entry.get("telemetry")
    measured = replay["measurement"] if key == replay["selected_frame"] else measure_marker(
        frame, MarkerCandidate(**obs["selected"]), telemetry=snap, map_rgb=load_recorded_map(folder, snap),
        replay_vehicle_view=replay["vehicle_view"])
    row["player_status"] = measured["player_status"]
    player_xy = measured["player_xy"]
    if player_xy is None:
        return {**row, "reason": "no_ground_player"}
    errors = evaluation.get("errors", {})
    point_errors = {name: errors[name] for name in ("marker_xy", "player_xy") if name in errors}
    if point_errors:
        # Allow a few pixels for manual annotation and center conventions.
        tolerance = max(5, min(frame.shape[:2]) * .01)
        row.update(point_errors_px=point_errors, point_tolerance_px=tolerance)
        if any(error is None or error > tolerance for error in point_errors.values()):
            return {**row, "reason": "point_label_mismatch"}
    separation = math.dist(player_xy, measured["marker_xy"])
    visual_scale = _recorded_grid_scale(frame, recorded_config)
    row["visual_m"] = separation * visual_scale if visual_scale is not None else None
    pitches = detect_regular_grid(frame)
    grid_px = mean(pitches) if pitches and math.isclose(*pitches, rel_tol=0.05) else None
    mpp, row["reason"] = candidate_scale(snap, grid_px)
    if mpp is not None:
        row.update(grid_px=grid_px, candidate_m_per_px=mpp,
                   candidate_m=separation * mpp)
    return row


def summarize(rows: list[dict]) -> dict:
    labeled = [r for r in rows if "expected_m" in r]
    paired = [r for r in labeled if r.get("visual_m") is not None and r.get("candidate_m") is not None
              and r.get("player_status") != "unverified_recording"]
    delta = [abs(r["visual_m"] - r["candidate_m"]) for r in rows
             if r.get("visual_m") is not None and r.get("candidate_m") is not None]
    return {
        "events": len(rows), "reasons": dict(Counter(r["reason"] for r in rows)),
        "candidate_estimates": sum(r.get("candidate_m") is not None for r in rows),
        "visual_estimates": sum(r.get("visual_m") is not None for r in rows),
        "both_estimates": len(delta), "median_disagreement_m": median(delta) if delta else None,
        "eligible_distance_labels": len(labeled),
        "paired_distance_labels": len(paired),
        "paired_visual_mae_m": mean(abs(r["visual_m"] - r["expected_m"]) for r in paired) if paired else None,
        "paired_candidate_mae_m": mean(abs(r["candidate_m"] - r["expected_m"]) for r in paired) if paired else None,
    }


def compare_path(root: Path, *, vehicle_views: dict[str, str] | None = None) -> dict:
    # This experiment compares scales on a common frame. Include the full
    # recorded interval so a late, explicitly labeled frame can be evaluated.
    reports = analyze_path(root, mode="all", vehicle_views=vehicle_views)["events"]
    rows = []
    for report in reports:
        try:
            rows.append(_compare(root / report["folder"], report))
        except (OSError, ValueError, TypeError, KeyError, OverflowError, cv2.error) as exc:
            rows.append({"folder": report["folder"], "reason": "invalid_event", "error": str(exc)})
    return {"summary": summarize(rows), "events": rows}


def main(argv=None):
    from .cli import configure_console

    configure_console()
    parser = argparse.ArgumentParser(description="离线比较采集时启用的手动网格标定和 8111 网格步长")
    parser.add_argument("folder", type=Path, help="单个采集事件、单次采集或整个数据集")
    parser.add_argument("--vehicle-view", action="append", default=[], metavar="EVENT=ground|air",
                        help="人工确认的各事件载具视角，可重复指定")
    parser.add_argument("--report", type=Path, help="把每个事件的结果写入一个新 JSON 文件")
    args = parser.parse_args(argv)
    try:
        result = compare_path(args.folder, vehicle_views=parse_vehicle_views(args.vehicle_view))
        if args.report:
            with args.report.open("x", encoding="utf-8") as f:
                json.dump(result, f, ensure_ascii=False, allow_nan=False, indent=2)
        print(json.dumps(result["summary"], ensure_ascii=False, indent=2))
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return int(any(r["reason"] == "invalid_event" for r in result["events"]))


if __name__ == "__main__":
    raise SystemExit(main())
