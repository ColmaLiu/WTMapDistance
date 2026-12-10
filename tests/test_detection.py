from __future__ import annotations

import cv2
import numpy as np
import pytest

from wtmd.detection import detect_marker_candidates, detect_regular_grid, select_new_marker
from wtmd.models import MarkerCandidate


def test_select_new_marker_ignores_stationary_candidates() -> None:
    old = MarkerCandidate(10, 10, 20, 20, 100, 4)
    moved = MarkerCandidate(80, 70, 20, 20, 100, 3.5)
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


def test_find_broken_exclamation_ring_next_to_player_arrow():
    size, x, y, radius = 480, 163, 205, 13
    yellow = (255, 220, 0)
    before = np.full((size, size, 3), 55, dtype=np.uint8)
    arrow = np.array([[x + 4, y + 5], [x + 4, y + 18], [x - 6, y + 13]], np.int32)
    cv2.polylines(before, [arrow], True, yellow, 1)
    after = before.copy()
    # The player arrow's dark outline cuts through the lower arc. The
    # remaining arc centroid would land above the actual marker position.
    cv2.ellipse(after, (x, y), (radius, radius), 0, 126, 412, yellow, 2)
    cv2.polylines(after, [arrow], True, (10, 10, 10), 5)
    cv2.polylines(after, [arrow], True, yellow, 1)
    empty_arc = after.copy()
    cv2.line(after, (x, y - 5), (x, y + 1), yellow, 2)
    cv2.circle(after, (x, y + 4), 1, yellow, -1)
    old = detect_marker_candidates(before)
    assert select_new_marker(old, detect_marker_candidates(empty_arc)) is None
    marker = select_new_marker(old, detect_marker_candidates(after))
    assert marker is not None
    assert (marker.x, marker.y) == pytest.approx((x, y), abs=.8)
    assert select_new_marker([marker], detect_marker_candidates(after)) is None


def test_grid_requires_repeated_lines_on_both_axes():
    image = np.full((300, 300, 3), 128, dtype=np.uint8)
    image[20::45] = 78
    assert detect_regular_grid(image) is None
    image[:, 9::38] = 98
    image[110:125, 130:180] = 25
    assert detect_regular_grid(image) == pytest.approx((38, 45), abs=0.2)
