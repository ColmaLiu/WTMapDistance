import json
from hashlib import sha256

import cv2
import numpy as np
import pytest

from wtmd.game_map_check import candidate_scale, compare_path, summarize
from wtmd.replay import analyze_event
from recording_v1 import write_v1_event


def test_offline_scale_comparison_uses_labeled_frame(tmp_path):
    rng = np.random.default_rng(128)
    terrain = rng.integers(30, 110, (90, 90), dtype=np.uint8)
    terrain = cv2.resize(terrain, (360, 360), interpolation=cv2.INTER_CUBIC)
    bg = cv2.cvtColor(terrain, cv2.COLOR_GRAY2RGB)
    encoded = cv2.imencode(".png", bg)[1].tobytes()
    digest = sha256(encoded).hexdigest()
    maps = tmp_path / "maps"
    maps.mkdir()
    (maps / (digest + ".png")).write_bytes(encoded)
    for axis in range(20, 350, 50):
        cv2.line(bg, (axis, 0), (axis, 359), (210, 210, 210), 2)
        cv2.line(bg, (0, axis), (359, axis), (210, 210, 210), 2)
    cv2.fillPoly(bg, [np.array([(50, 80), (62, 85), (50, 91)])], (255, 220, 0))
    post = bg.copy()
    cv2.circle(post, (240, 210), 10, (255, 220, 0), -1)
    cfg = {"manual_scale_m": 200, "manual_grid_px": 50, "force_manual_scale": True, "force_manual_grid": True}
    data = {"status": "ok", "age_ms": 110, "player_xy": [0.15, 0.25],
            "map": {"grid_steps": [100, 100], "map_min": [0, 0], "map_max": [720, 720]},
            "map_image_sha256": digest, "map_image_status": "ok"}
    frames = [("baseline", -195, bg)]
    frames.extend((f"after-{i:02}", offset, post) for i, offset in enumerate((155, 325, 585)))
    folder = write_v1_event(tmp_path, frames, config=cfg, telemetry=data)
    (folder / "labels.json").write_text(json.dumps({"marker": "present", "frame": "after-02", "distance_m": 470}))
    unverified = compare_path(tmp_path)
    assert unverified["events"][0]["player_status"] == "unverified_recording"
    assert unverified["summary"]["paired_distance_labels"] == 0
    airborne = compare_path(tmp_path, vehicle_views={folder.name: "air"})
    assert airborne["events"][0]["player_status"] == "air_vehicle"
    assert airborne["events"][0]["reason"] == "no_ground_player"
    assert airborne["summary"]["candidate_estimates"] == 0
    result = compare_path(tmp_path, vehicle_views={folder.name: "ground"})
    row = result["events"][0]
    normal = analyze_event(folder, mode="all", vehicle_view="ground")["measurement"]
    assert normal["scale"]["meters_per_pixel_xy"] == pytest.approx((2, 2), rel=.01)
    assert normal["distance_m"] == pytest.approx(row["visual_m"] / 2, rel=.01)
    assert row["reason"] == "ok" and row["frame"] == "after-02"
    assert row["player_status"] == "ground_annotated"
    assert row["candidate_m_per_px"] == pytest.approx(2, rel=.04)
    assert row["candidate_m"] == pytest.approx(row["visual_m"] / 2, rel=.04)
    assert result["summary"]["paired_distance_labels"] == 1
    assert result["summary"]["paired_candidate_mae_m"] == abs(470 - row["candidate_m"])
    (folder / "labels.json").write_text(json.dumps({"marker": "present", "frame": "after-02",
                                                  "marker_xy": [20, 20], "distance_m": 470}))
    mismatched = compare_path(tmp_path, vehicle_views={folder.name: "ground"})
    assert mismatched["events"][0]["reason"] == "point_label_mismatch"
    assert mismatched["summary"]["paired_distance_labels"] == 0


@pytest.mark.parametrize("snap,px,reason", [
    (None, 42, "no_telemetry"),
    ({"status": "ok", "age_ms": 1800}, 42, "stale_telemetry"),
    ({"status": "no_player", "age_ms": 90, "map": {}}, 42, "no_grid_steps"),
    ({"status": "ok", "age_ms": 90, "map": {"grid_steps": [100, 200]}}, 42, "unequal_grid_steps"),
    ({"status": "ok", "age_ms": 90, "map": {"grid_steps": [100, 100]}}, None, "no_hud_grid"),
])
def test_candidate_rejects_unsupported_inputs(snap, px, reason):
    assert candidate_scale(snap, px) == (None, reason)


def test_aggregate_compares_common_cases_only():
    rows = [dict(reason="ok", expected_m=100, visual_m=90, candidate_m=93),
            dict(reason="ok", expected_m=1, candidate_m=700),
            dict(reason="no_hud_grid", expected_m=1, visual_m=800),
            dict(reason="ok", visual_m=2, candidate_m=4)]
    stats = summarize(rows)
    assert stats["eligible_distance_labels"] == 3
    assert stats["paired_distance_labels"] == 1
    assert stats["both_estimates"] == 2
    assert stats["paired_candidate_mae_m"] == 7 and stats["paired_visual_mae_m"] == 10
