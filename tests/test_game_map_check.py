import json

import cv2
import numpy as np
import pytest

from wtmd.game_map_check import candidate_scale, compare_path, summarize
from wtmd.models import AppConfig
from wtmd.recorder_core import Event, Sample, save_event


def test_offline_scale_comparison_uses_labeled_frame(tmp_path):
    bg = np.full((360, 360, 3), 60, np.uint8)
    for axis in range(20, 350, 50):
        cv2.line(bg, (axis, 0), (axis, 359), (210, 210, 210), 2)
        cv2.line(bg, (0, axis), (359, axis), (210, 210, 210), 2)
    cv2.fillPoly(bg, [np.array([(50, 80), (62, 85), (50, 91)])], (255, 220, 0))
    post = bg.copy()
    cv2.circle(post, (240, 210), 10, (255, 220, 0), -1)
    cfg = AppConfig(manual_scale_m=200, manual_grid_px=50, force_manual_scale=True, force_manual_grid=True)
    data = {"status": "ok", "age_ms": 110, "map": {"grid_steps": [100, 100]}}
    event = Event(1, 1.0, "2000-01-01T00:00:00Z", {"config": cfg.to_dict()},
                  [Sample(.8, .81, bg)], [Sample(t, t + .01, post, data) for t in (1.15, 1.32, 1.58)])
    folder = save_event(tmp_path, event)
    (folder / "labels.json").write_text(json.dumps({"marker": "present", "frame": "after-02", "distance_m": 470}))
    result = compare_path(tmp_path)
    row = result["events"][0]
    assert row["reason"] == "ok" and row["frame"] == "after-02"
    assert row["candidate_m_per_px"] == pytest.approx(2, rel=.04)
    assert row["candidate_m"] == pytest.approx(row["visual_m"] / 2, rel=.04)
    assert result["summary"]["paired_distance_labels"] == 1
    assert result["summary"]["paired_candidate_mae_m"] == abs(470 - row["candidate_m"])
    (folder / "labels.json").write_text(json.dumps({"marker": "present", "frame": "after-02",
                                                  "marker_xy": [20, 20], "distance_m": 470}))
    mismatched = compare_path(tmp_path)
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
