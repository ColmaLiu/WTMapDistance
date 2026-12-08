import os
from types import SimpleNamespace

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from wtmd import controller as module
from wtmd.models import AppConfig, MarkerCandidate


@pytest.fixture
def controller(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(module, "ConfigStore", lambda: SimpleNamespace(load=AppConfig))
    obj = module.ApplicationController(app)
    yield obj
    obj.shutdown()
    obj.window.deleteLater()
    obj.deleteLater()


def test_missing_baseline_does_not_use_a_post_trigger_screenshot(controller, monkeypatch):
    monkeypatch.setattr(module, "is_war_thunder_foreground", lambda: True)
    monkeypatch.setattr(controller, "_capture", lambda *_: pytest.fail("post-trigger baseline"))
    messages = []
    monkeypatch.setattr(controller, "_fail", lambda text, **kw: messages.append(kw["stage"]))
    controller._on_hotkey()
    assert messages == ["baseline_capture"] and not controller._busy


def test_focus_loss_cancels_scheduled_work_and_forgets_baseline(controller, monkeypatch):
    ticks = {}
    monkeypatch.setattr(module, "QTimer", SimpleNamespace(singleShot=lambda ms, cb: ticks.update({ms: cb})))
    monkeypatch.setattr(module, "is_war_thunder_foreground", lambda: True)
    monkeypatch.setattr(controller, "_capture", lambda *_: np.zeros((20, 20, 3), np.uint8))
    controller._update_baseline()
    controller._on_hotkey()
    assert controller._busy
    monkeypatch.setattr(module, "is_war_thunder_foreground", lambda: False)
    monkeypatch.setattr(controller, "_capture", lambda *_: pytest.fail("wrong desktop"))
    for callback in ticks.values():
        callback()
    assert not controller._busy and not controller._post_frames and controller._baseline is None


def test_player_and_marker_measured_in_same_frame(controller, monkeypatch):
    controller._baseline = np.zeros((100, 100, 3), np.uint8)
    current = np.ones_like(controller._baseline)
    marker = MarkerCandidate(70, 80, 20, 20, 200, 4)

    def player(image, exclude):
        assert image is current and exclude == marker
        return 40, 40

    monkeypatch.setattr(module, "detect_player_arrow", player)
    monkeypatch.setattr(controller, "_resolve_pixel_scale", lambda frame: (2.0, "test"))
    assert controller._calculate(current, marker).distance_m == 100
