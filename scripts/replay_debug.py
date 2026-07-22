from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

import cv2
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from wtmd.detection import (
    detect_grid_spacing,
    detect_marker_candidates,
    detect_player_arrow,
    select_new_marker,
)
from wtmd.ocr import detect_scale_bar_length, read_scale_meters


def _read_rgb(path: Path):
    image = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise FileNotFoundError(path)
    return cv2.cvtColor(image, cv2.COLOR_BGR2RGB)


def analyze_session(folder: Path) -> dict:
    trace = json.loads((folder / "trace.json").read_text(encoding="utf-8"))
    files = trace.get("files", {})
    baseline_entry = files.get("baseline")
    if not baseline_entry:
        raise ValueError("调试会话中没有 baseline.png")
    baseline = _read_rgb(folder / baseline_entry["path"])
    before = detect_marker_candidates(baseline)
    frames = []
    selected = None
    selected_image = None
    for key in sorted(files):
        if not key.startswith("after-") or key.endswith("-mask") or key.endswith("-annotated"):
            continue
        image = _read_rgb(folder / files[key]["path"])
        candidates = detect_marker_candidates(image)
        candidate = select_new_marker(before, candidates)
        frames.append(
            {
                "key": key,
                "candidates": [asdict(item) for item in candidates],
                "selected": asdict(candidate) if candidate else None,
            }
        )
        if candidate and (selected is None or candidate.score > selected.score):
            selected = candidate
            selected_image = image

    scale_frame = selected_image if selected_image is not None else baseline
    scale_m, ocr_text = read_scale_meters(scale_frame)
    bar_px = detect_scale_bar_length(scale_frame)
    grid_px = detect_grid_spacing(scale_frame)
    player = detect_player_arrow(baseline, selected)
    return {
        "session": trace.get("session_id"),
        "recorded_status": trace.get("status"),
        "baseline_candidates": [asdict(item) for item in before],
        "frames": frames,
        "selected_marker": asdict(selected) if selected else None,
        "visual_player": player,
        "scale": {
            "ocr_meters": scale_m,
            "ocr_text": ocr_text,
            "bar_px": bar_px,
            "grid_px": grid_px,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="离线重放 WTMapDistance 调试会话")
    parser.add_argument("folder", type=Path, help="包含 trace.json 的会话目录")
    args = parser.parse_args()
    print(json.dumps(analyze_session(args.folder.resolve()), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
