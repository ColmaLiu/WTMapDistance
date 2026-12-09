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
    now = module.monotonic()
    monkeypatch.setattr(controller, "_capture", lambda *_: module.Sample(
        now, now, np.zeros((20, 20, 3), np.uint8)))
    controller._update_baseline()
    controller._on_hotkey()
    assert controller._busy
    monkeypatch.setattr(module, "is_war_thunder_foreground", lambda: False)
    monkeypatch.setattr(controller, "_capture", lambda *_: pytest.fail("wrong desktop"))
    for callback in ticks.values():
        callback()
    assert not controller._busy and not controller._post_frames and controller._baseline is None


def test_selected_frame_keeps_its_capture_time_map_and_player(controller, monkeypatch):
    controller._baseline = np.zeros((100, 100, 3), np.uint8)
    controller._event_config = AppConfig(restrict_to_game=False)
    controller._trigger_at = 10.
    controller._busy = True
    shots = [module.Sample(t, t, np.full_like(controller._baseline, i + 1))
             for i, t in enumerate((9.99, 10.12, 10.35))]
    snapshots = []
    basemap = np.full((64, 64, 3), 42, np.uint8)

    def snapshot(t):
        snapshots.append(t)
        return {"captured_at": t}

    controller._sampler = SimpleNamespace(snapshot=snapshot, stop=lambda: None,
                                          map_image=lambda s: basemap if s["captured_at"] == 10.12 else None)
    monkeypatch.setattr(controller, "_capture", lambda *_: shots.pop(0))
    for delay in (55, 120, 350):
        controller._capture_post_frame(delay, controller._generation)
    assert snapshots == [10.12, 10.35]
    assert list(controller._post_frames) == ["120", "350"]
    marker = MarkerCandidate(70, 80, 20, 20, 200, 4)
    item = SimpleNamespace(key="120", selected=marker, candidates=[marker])
    monkeypatch.setattr(module, "select_marker_frame", lambda *_: ([], [item], item))

    def measure(image, selected, config, *, telemetry, map_rgb, registration_cache):
        assert np.all(image == 2) and selected == marker
        assert telemetry["captured_at"] == 10.12 and map_rgb is basemap
        assert registration_cache is controller._registrar
        return {"distance_m": 100., "player_xy": [40., 40.], "marker_xy": [70., 80.],
                "source": "8111", "scale": {"source": "8111"}}

    monkeypatch.setattr(module, "measure_marker", measure)
    results = []
    monkeypatch.setattr(controller, "_show_result", results.append)
    controller._finish_hotkey_capture(controller._generation)
    assert len(results) == 1 and results[0].distance_m == 100
    assert controller._baseline_captured_at == 10.35
