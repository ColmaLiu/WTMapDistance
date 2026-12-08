import numpy as np
import pytest

from wtmd import measurement as m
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
