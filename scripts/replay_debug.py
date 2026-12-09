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
from wtmd.game_map import load_recorded_map
from wtmd.measurement import inspect_scale, measure_marker, select_marker_frame
from wtmd.models import AppConfig
from wtmd.replay import analyze_event
from wtmd.replay_io import event_file, read_rgb_frame


def analyze_session(folder: Path, *, vehicle_view: str = "unknown") -> dict:
    trace = json.loads(event_file(folder, "trace.json").read_text(encoding="utf-8"))
    if trace.get("session_kind") == "recording":
        return analyze_event(folder, vehicle_view=vehicle_view)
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
    if selected is not None:
        recordings = (item["details"] for item in trace.get("events", [])
                      if item.get("stage") == "post_frame_captured")
        telemetry = next((item.get("telemetry") for item in recordings
                          if best.key == f"after-{item.get('requested_delay_ms')}ms"), None)
        map_rgb = load_recorded_map(folder, telemetry, debug_session=True) if telemetry else None
        measurement = measure_marker(scale_frame, selected, config, telemetry=telemetry, map_rgb=map_rgb,
                                     replay_vehicle_view=vehicle_view)
    else:
        measurement = {"player_xy": None, "player_status": "no_marker",
                       "scale": asdict(inspect_scale(scale_frame, config)), "distance_m": None}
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


def main() -> int:
    parser = argparse.ArgumentParser(description="离线重放 WTMapDistance 调试会话")
    parser.add_argument("folder", type=Path, help="包含 trace.json 的会话目录")
    parser.add_argument("--vehicle-view", choices=("unknown", "ground", "air"), default="unknown",
                        help="这次点标时人工确认的载具视角")
    args = parser.parse_args()
    print(json.dumps(analyze_session(args.folder.resolve(), vehicle_view=args.vehicle_view),
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    configure_console()
    raise SystemExit(main())
