from __future__ import annotations

import cv2
import numpy as np

from wtmd.detection import detect_player_arrow, select_new_marker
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
