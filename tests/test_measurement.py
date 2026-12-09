import numpy as np
import pytest

from wtmd import measurement as m
from wtmd.map_registration import MapRegistration
from wtmd.models import AppConfig, MarkerCandidate

frame = np.zeros((100, 100, 3), np.uint8)


def _unexpected(*_):
    pytest.fail("measurement used an unrelated source of scale")


@pytest.mark.parametrize("meters,length,expected", [(250, 50, 5), (None, 50, None),
                                                   (250, None, None), (float("nan"), 50, None)])
def test_automatic_scale_requires_both_halves_of_the_bar(monkeypatch, meters, length, expected):
    monkeypatch.setattr(m, "read_scale_meters", lambda _: (meters, "scale label"))
    monkeypatch.setattr(m, "detect_scale_bar_length", lambda _: length)
    monkeypatch.setattr(m, "detect_grid_spacing", _unexpected)
    assert m.inspect_scale(frame, AppConfig()).meters_per_pixel == expected


@pytest.mark.parametrize("manual,spacing,expected", [(True, 40, 5), (False, 50, 4),
                                                      (True, 0, None), (False, None, None)])
def test_grid_method_pairs_meters_per_cell_with_pixels_per_cell(monkeypatch, manual, spacing, expected):
    monkeypatch.setattr(m, "read_scale_meters", _unexpected)
    monkeypatch.setattr(m, "detect_scale_bar_length", _unexpected)
    monkeypatch.setattr(m, "detect_grid_spacing", _unexpected if manual else lambda _: spacing)
    config = AppConfig(force_manual_scale=True, force_manual_grid=manual,
                       manual_scale_m=200, manual_grid_px=spacing or 0)
    assert m.inspect_scale(frame, config).meters_per_pixel == expected


def test_marker_choice_uses_first_frame_on_ties(monkeypatch):
    marker = MarkerCandidate(20, 20, 20, 20, 200, 4)
    replies = iter([[], [marker], [marker]])
    monkeypatch.setattr(m, "detect_marker_candidates", lambda frame: next(replies))
    before, observations, best = m.select_marker_frame(frame, [("120", frame), ("220", frame)])
    assert not before and best is observations[0] and best.key == "120"


def test_mismatching_frame_geometry_is_rejected():
    with pytest.raises(ValueError):
        m.select_marker_frame(frame, [("120", frame[:-1])])


@pytest.fixture
def map_sample():
    return {"status": "ok", "age_ms": 150, "player_xy": [0.5, 0.25], "map_image_sha256": "a" * 64,
            "map": {"map_min": [-300, -100], "map_max": [200, 300], "grid_steps": [100, 100]}}


def test_map_pose_and_scale_follow_the_registered_axes(monkeypatch, map_sample):
    fit = MapRegistration((20, 10), (100, 200), 24, 0.25)
    monkeypatch.setattr(m.MapRegistrar, "register", lambda *args: fit)
    monkeypatch.setattr(m, "detect_player_arrow", _unexpected)
    monkeypatch.setattr(m, "inspect_scale", _unexpected)
    marker = MarkerCandidate(82, 100, 20, 20, 200, 4)
    result = m.measure_marker(frame, marker, AppConfig(), telemetry=map_sample, map_rgb=frame)
    assert result["player_xy"] == (70, 60)
    assert result["scale"]["meters_per_pixel_xy"] == (5, 2)
    assert result["distance_m"] == pytest.approx(100)


def test_older_pose_falls_back_to_arrow_and_respects_manual_scale(monkeypatch, map_sample):
    fit = MapRegistration((20, 10), (100, 200), 24, 0.25)
    monkeypatch.setattr(m.MapRegistrar, "register", lambda *args: fit)
    monkeypatch.setattr(m, "detect_player_arrow", lambda *_: (20, 20))
    marker = MarkerCandidate(50, 60, 20, 20, 200, 4)
    config = AppConfig(force_manual_grid=True, manual_grid_px=15, manual_scale_m=30)
    map_sample["age_ms"] = 800
    result = m.measure_marker(frame, marker, config, telemetry=map_sample, map_rgb=frame)
    assert result["player_xy"] == (20, 20)
    assert result["scale"]["meters_per_pixel_xy"] == (2, 2)
    assert result["distance_m"] == pytest.approx(100)


@pytest.mark.parametrize("age, pitch, expected", [(100, (25, 25), 200), (1501, (25, 25), None),
                                                  (100, (25, 50), None)])
def test_unregistered_map_needs_recent_consistent_grid(monkeypatch, map_sample, age, pitch, expected):
    monkeypatch.setattr(m, "detect_player_arrow", lambda *_: (20, 20))
    monkeypatch.setattr(m, "detect_regular_grid", lambda _: pitch)
    monkeypatch.setattr(m, "inspect_scale", lambda *_: m.ScaleReading())
    map_sample["age_ms"] = age
    marker = MarkerCandidate(50, 60, 20, 20, 200, 4)
    result = m.measure_marker(frame, marker, AppConfig(), telemetry=map_sample)
    assert result["player_xy"] == (20, 20)
    assert result["distance_m"] == expected
