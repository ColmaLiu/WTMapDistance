from hashlib import sha256
import json
from math import hypot

import cv2
import numpy as np
from PIL import Image
import pytest

from scripts.replay_debug import analyze_session


def _save_trace(folder, kind, manifest):
    trace = {
        "schema_version": 2, "session_kind": kind, "session_id": "local-test",
        "status": "failed", "message": "当时未检出黄标", "full_frames": manifest,
        "events": [{"stage": "session_finished", "details": {"failure_stage": "candidate_selection"}}],
        "files": {"baseline": {"path": "must-not-read-this.png"}},
    }
    (folder / "trace.json").write_text(json.dumps(trace), encoding="utf-8")


def _write_frame(folder, key, image, snap, at):
    full = folder / "full"
    full.mkdir(exist_ok=True)
    Image.fromarray(image).save(full / f"{key}.png")
    return {"path": f"full/{key}.png", "shape": list(image.shape), "start_ms": at,
            "end_ms": at, "geometry": {"width": 800, "height": 600}, "telemetry": snap}


@pytest.mark.parametrize("kind", ["hotkey", "map-test"], ids=["key", "map"])
def test_move_and_replay(tmp_path, kind):
    folder = tmp_path / "game"
    maps = folder / "maps"
    maps.mkdir(parents=True)
    texture = np.random.default_rng(131).integers(0, 255, (130, 130), np.uint8)
    terrain = cv2.resize(texture, (512, 512), interpolation=cv2.INTER_CUBIC)
    base = cv2.cvtColor(terrain, cv2.COLOR_GRAY2RGB)
    path = maps / "terrain.png"
    Image.fromarray(base).save(path)
    digest = sha256(path.read_bytes()).hexdigest()
    path.rename(maps / f"{digest}.png")
    snap = {"status": "ok", "age_ms": 10, "map": {"map_min": [0, 0], "map_max": [1200, 1200]},
            "map_image_status": "ok", "map_image_sha256": digest,
            "player_xy": [.35, .80], "player_object_type": "ground_model"}
    x, y, w = 409, 183, 300
    image = np.full((600, 800, 3), 25, np.uint8)
    image[y:y+w, x:x+w] = (cv2.resize(base, (w, w)) * .74).astype(np.uint8)
    baseline = _write_frame(folder, "baseline", image, snap, -80)
    cv2.circle(image, (x+210, y+112), 8, (255, 220, 0), -1)
    key = "preview" if kind == "map-test" else "after-220ms"
    manifest = {key: _write_frame(folder, key, image, snap, -135 if kind == "map-test" else 220)}
    if kind == "hotkey":
        manifest["baseline"] = baseline
        manifest["after-550ms"] = dict(_write_frame(folder, "after-550ms", image, snap, 800),
                                       accepted=False, reason="outside_window")
    _save_trace(folder, kind, manifest)
    moved = folder.rename(tmp_path / "run")
    report = analyze_session(moved)
    assert report["recorded_status"] == "failed" and report["recorded_failure_stage"] == "candidate_selection"
    assert report["recorded_reason"] == "当时未检出黄标" and report["input_source"] == "full_client_png"
    assert report["outcome"] == "measured" and report["selected_frame"] == key
    assert report["minimap_rect"] == pytest.approx((x, y, w, w), abs=2)
    assert report["measurement"]["player_status"] == "ground_8111"
    assert report["distance_m"] == pytest.approx(hypot(210 - .35*w, 112 - .80*w) * 1200/w, abs=5)
    if kind == "hotkey":
        assert report["skipped_frames"] == {"after-550ms": "outside_window"}
        assert [f["key"] for f in report["frames"]] == [key]


def test_partial_debug_inputs_and_failed_map_do_not_use_crops(tmp_path):
    pixels = np.zeros((30, 50, 3), np.uint8)
    snap = {"status": "connection_error", "request_diagnostics": {"endpoint": "/map_info.json"}}
    baseline = _write_frame(tmp_path, "baseline", pixels, snap, -5)
    post = _write_frame(tmp_path, "after-120ms", pixels, snap, 120)
    _save_trace(tmp_path, "hotkey", {"baseline": baseline, "after-120ms": post})
    report = analyze_session(tmp_path)
    assert report["outcome"] == "minimap_location_failed" and "地图信息接口连接失败" in report["reason"]
    assert report["baseline_telemetry"] == report["post_frames"]["120"]["telemetry"] == snap

    snap.update(status="ok", map_image_status="ok", map_image_sha256="a" * 64)
    _save_trace(tmp_path, "hotkey", {"baseline": baseline, "after-120ms": post})
    assert "缺少该帧引用的底图" in analyze_session(tmp_path)["input_issues"]["baseline"]
    (tmp_path / "maps").mkdir()
    (tmp_path / "maps" / ("a" * 64 + ".png")).write_bytes(b"broken")
    with pytest.raises(ValueError, match="SHA-256"):
        analyze_session(tmp_path)

    _save_trace(tmp_path, "map-test", {})
    assert analyze_session(tmp_path)["outcome"] == "missing_input"
    snap.clear()
    (tmp_path / baseline["path"]).unlink()
    _save_trace(tmp_path, "hotkey", {"baseline": baseline, "after-120ms": post})
    assert "full/baseline.png" in analyze_session(tmp_path)["reason"]


@pytest.mark.parametrize("change", [
    {"path": "../baseline.png"}, {"start_ms": 50}, {"shape": [30000, 30000, 3]},
    {"shape": [40, 40, 3]}, {"accepted": "false"},
])
def test_full_debug_rejects_invalid_frame_metadata(tmp_path, change):
    frame = _write_frame(tmp_path, "baseline", np.zeros((30, 50, 3), np.uint8), None, -50)
    _save_trace(tmp_path, "hotkey", {"baseline": dict(frame, **change)})
    with pytest.raises(ValueError):
        analyze_session(tmp_path)
