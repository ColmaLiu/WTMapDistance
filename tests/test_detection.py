from __future__ import annotations

import cv2
import numpy as np
import pytest

from wtmd.detection import detect_marker_candidates, detect_player_arrow, detect_regular_grid, select_new_marker
from wtmd.models import MarkerCandidate
from wtmd.ocr import detect_scale_bar_length


def test_select_new_marker_ignores_stationary_candidates() -> None:
    old = MarkerCandidate(10, 10, 20, 20, 100, 3)
    moved = MarkerCandidate(80, 70, 20, 20, 100, 4)
    assert select_new_marker([old], [old, moved]) == moved


def test_select_new_marker_accepts_small_stable_move_but_ignores_jitter() -> None:
    old = MarkerCandidate(353.56, 286.15, 28, 27, 523, 3.81)
    jitter = MarkerCandidate(355.0, 286.3, 28, 27, 523, 3.82)
    close_replacement = MarkerCandidate(358.78, 286.23, 28, 27, 522, 3.81)
    assert select_new_marker([old], [jitter]) is None
    assert select_new_marker([old], [close_replacement]) == close_replacement


def test_select_new_marker_rejects_moving_low_confidence_arrow() -> None:
    arrow = MarkerCandidate(100, 100, 13, 12, 52, 2.31)
    moved_arrow = MarkerCandidate(105, 100, 13, 12, 52, 2.35)
    assert select_new_marker([arrow], [moved_arrow]) is None


def test_scale_bar_ignores_longer_map_line_above_scale_label() -> None:
    image = np.full((480, 479, 3), 128, dtype=np.uint8)
    cv2.rectangle(image, (373, 441), (478, 447), (0, 0, 0), thickness=-1)
    cv2.rectangle(image, (379, 476), (444, 478), (0, 0, 0), thickness=-1)
    assert detect_scale_bar_length(image) == 66


def test_player_arrow_merges_split_yellow_outline() -> None:
    image = np.full((480, 479, 3), 128, dtype=np.uint8)
    yellow = (255, 220, 0)
    cv2.fillPoly(image, [np.array([(100, 100), (110, 103), (106, 103), (100, 102)])], yellow)
    cv2.fillPoly(image, [np.array([(100, 110), (110, 107), (106, 107), (100, 109)])], yellow)
    player = detect_player_arrow(image)
    assert player is not None
    assert abs(player[0] - 105) < 2
    assert abs(player[1] - 105) < 2


def test_marker_morphology_preserves_center():
    image = np.zeros((400, 400, 3), dtype=np.uint8)
    cv2.circle(image, (130, 211), 12, (255, 220, 0), -1)
    marker, = detect_marker_candidates(image)
    assert (marker.x, marker.y) == pytest.approx((130, 211))


@pytest.mark.parametrize("size,radius", [(360, 10), (480, 13)])
def test_compressed_muted_marker_requires_inner_exclamation(size, radius):
    image = np.full((size, size, 3), 50, dtype=np.uint8)
    muted_yellow, yellow = (177, 163, 78), (245, 223, 15)
    for x in (90, 210):
        cv2.circle(image, (x, 110), radius, muted_yellow, 2, cv2.LINE_AA)
    cv2.line(image, (90, 110 - round(0.45 * radius)), (90, 111), yellow, 2, cv2.LINE_AA)
    cv2.circle(image, (90, 110 + round(0.4 * radius)), 1, yellow, -1)
    cv2.circle(image, (210, 110 - radius), 1, yellow, -1)  # Plain ring with a bright edge.
    bgr = cv2.cvtColor(image, cv2.COLOR_RGB2BGR)
    ok, encoded = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, 91])
    assert ok
    decoded = cv2.cvtColor(cv2.imdecode(encoded, cv2.IMREAD_COLOR), cv2.COLOR_BGR2RGB)
    candidates = detect_marker_candidates(decoded)
    assert len(candidates) == 1
    marker = select_new_marker([], candidates)
    assert marker is not None
    assert (marker.x, marker.y) == pytest.approx((90, 110), abs=0.75)


def test_player_light_core_preferred_over_yellow_distractor():
    image = np.full((480, 479, 3), 128, dtype=np.uint8)
    yellow = (255, 220, 0)
    cv2.circle(image, (300, 100), 7, yellow, -1)
    cv2.rectangle(image, (101, 107), (111, 114), yellow, -1)
    cv2.rectangle(image, (103, 108), (109, 113), (254, 254, 245), -1)
    assert detect_player_arrow(image) == pytest.approx((106, 110.5), abs=1)


def test_grid_requires_repeated_lines_on_both_axes():
    image = np.full((300, 300, 3), 128, dtype=np.uint8)
    image[20::45] = 78
    assert detect_regular_grid(image) is None
    image[:, 9::38] = 98
    image[110:125, 130:180] = 25
    assert detect_regular_grid(image) == pytest.approx((38, 45), abs=0.2)
