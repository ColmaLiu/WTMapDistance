from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from wtmd.cli import configure_console
from wtmd.detection import detect_player_arrow
from wtmd.measurement import inspect_scale, select_marker_frame
from wtmd.models import AppConfig, distance_from_pixels
from wtmd.replay import analyze_event
from wtmd.replay_io import event_file, read_rgb_frame


def analyze_session(folder: Path) -> dict:
    trace = json.loads(event_file(folder, "trace.json").read_text(encoding="utf-8"))
    if trace.get("session_kind") == "recording":
        return analyze_event(folder)
    files = trace.get("files", {})
    baseline_entry = files.get("baseline")
    if not baseline_entry:
        raise ValueError("调试会话中没有 baseline.png")
    baseline = read_rgb_frame(folder, "baseline", baseline_entry)
    keys = sorted((k for k in files if re.fullmatch(r"after-\d+ms", k)), key=lambda k: int(k[6:-2]))
    before, frames, best = select_marker_frame(
        baseline, ((key, read_rgb_frame(folder, key, files[key])) for key in keys)
    )
    selected = best.selected if best else None
    scale_frame = read_rgb_frame(folder, best.key, files[best.key]) if best else baseline
    context = trace.get("context", {})
    config = AppConfig.from_dict(context.get("live_config", context.get("config")))
    scale = inspect_scale(scale_frame, config)
    player = detect_player_arrow(scale_frame, selected)
    distance = None
    if selected is not None and player is not None and scale.meters_per_pixel is not None:
        distance = distance_from_pixels(player, (selected.x, selected.y), scale.meters_per_pixel)
    return {
        "session": trace.get("session_id"),
        "recorded_status": trace.get("status"),
        "baseline_candidates": [asdict(item) for item in before],
        "frames": [asdict(item) for item in frames],
        "selected_frame": best.key if best else None,
        "selected_marker": asdict(selected) if selected else None,
        "visual_player": player,
        "scale": asdict(scale),
        "distance_m": distance,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="离线重放 WTMapDistance 调试会话")
    parser.add_argument("folder", type=Path, help="包含 trace.json 的会话目录")
    args = parser.parse_args()
    print(json.dumps(analyze_session(args.folder.resolve()), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    configure_console()
    raise SystemExit(main())
