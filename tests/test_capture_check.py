import json
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from wtmd import capture_check
from wtmd.recorder_core import Sample
from wtmd.recorder_win import NoNewFrame


@pytest.mark.parametrize("second,status,exit_code", [(120, "changed", 0), (0, "no_visible_change", 1)])
def test_preflight_writes_complete_window_and_paired_roi(tmp_path, monkeypatch, second, status, exit_code):
    clock = [1.]
    monkeypatch.setattr(capture_check, "monotonic", lambda: clock[0])
    monkeypatch.setattr(capture_check, "sleep", lambda n: clock.__setitem__(0, clock[0] + n))
    values = iter([0, second])
    target = SimpleNamespace(metadata=lambda: {"backend": "test"})

    def grab(t, *, include_client):
        assert t is target and include_client
        full = np.full((48, 64, 3), next(values), dtype=np.uint8)
        return Sample(clock[0], clock[0], full[10:20, 20:30], client_rgb=full)

    game = SimpleNamespace(target=lambda: target, grab=grab)
    qt = SimpleNamespace(processEvents=lambda: None)
    assert capture_check.check_capture(game, qt, tmp_path, timeout=3, interval=.1) == exit_code
    root, = tmp_path.iterdir()
    assert json.loads((root / "check.json").read_text(encoding="utf8"))["status"] == status
    with Image.open(root / "game-2.png") as img, Image.open(root / "roi-2.png") as roi:
        assert img.size == (64, 48) and roi.size == (10, 10)
        assert np.array_equal(np.asarray(img)[10:20, 20:30], np.asarray(roi))


def test_preflight_no_new_frame_times_out_without_saving_unverified_image(tmp_path):
    def target():
        raise NoNewFrame("没有新帧")

    game = SimpleNamespace(target=target)
    assert capture_check.check_capture(game, SimpleNamespace(processEvents=lambda: None),
                                       tmp_path, timeout=.05) == 1
    assert not list(tmp_path.rglob("*.png"))
