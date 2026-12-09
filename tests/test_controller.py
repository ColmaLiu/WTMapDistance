import os
from time import monotonic, sleep
from types import SimpleNamespace

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from wtmd import controller as module
from wtmd.live_minimap import prepare_event
from wtmd.map_registration import MapRegistration
from wtmd.models import AppConfig, MarkerCandidate

def until_idle(obj):
    deadline = monotonic() + 5
    while obj._busy and monotonic() < deadline:
        QApplication.processEvents()
        sleep(.005)
    assert not obj._busy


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


def test_listener_failure_clears_last_distance_and_retry_restores_instructions(controller, monkeypatch):
    window = controller.window
    window.set_distance(126.33)
    monkeypatch.setattr(controller, "_start_sampler", lambda: None)
    monkeypatch.setattr(controller.hotkey, "start", lambda: None)
    controller.hotkey.failed.emit("无法注册")
    assert not controller._monitoring and not controller.baseline_timer.isActive()
    assert window.distance_value.text() == "—" and not window.distance_unit.text()
    assert "无法注册" in window.detection_status.text()
    window.set_hotkey_display("F8")
    assert window.monitoring_status.property("state") == "error"
    window.monitor_button.click()
    assert controller._monitoring and controller.baseline_timer.isActive()
    assert "F8" in window.detection_status.text()
    assert window.monitoring_status.property("state") == "active"


def test_settings_show_save_and_calibration_outcomes_in_place(controller, monkeypatch):
    page = controller.window.settings
    saved = []
    monkeypatch.setattr(controller.store, "save", saved.append, raising=False)
    page.roi_x.setValue(.98)
    page.save_button.click()
    assert not saved and "备用截图区域" in page.feedback_label.text()
    page.roi_x.setValue(.5)
    page.save_button.click()
    assert saved == [controller.config] and controller.config.map_roi.x_ratio == .5
    assert page.feedback_label.property("state") == "success"

    def disk_error(_):
        raise OSError("只读")

    monkeypatch.setattr(controller.store, "save", disk_error)
    page.roi_x.setValue(.45)
    page.save_button.click()
    assert controller.config.map_roi.x_ratio == .5 and "只读" in page.feedback_label.text()
    monkeypatch.setattr(module, "is_war_thunder_foreground", lambda: False)
    monkeypatch.setattr(controller.overlay, "show_message", lambda *_: None)
    page.calibrate_button.click()
    assert "切到游戏" in page.feedback_label.text()
    assert page.feedback_label.property("state") == "error"


def test_focus_loss_cancels_scheduled_work_and_forgets_baseline(controller, monkeypatch):
    ticks = {}
    monkeypatch.setattr(module, "QTimer", SimpleNamespace(singleShot=lambda ms, cb: ticks.update({ms: cb})))
    monkeypatch.setattr(module, "is_war_thunder_foreground", lambda: True)
    now = module.monotonic() - .05
    monkeypatch.setattr(controller, "_capture", lambda *_: module.LiveFrame(
        module.Sample(now, now, np.zeros((20, 20, 3), np.uint8)), "screen", None))
    controller._update_baseline()
    controller._on_hotkey()
    assert controller._busy
    monkeypatch.setattr(module, "is_war_thunder_foreground", lambda: False)
    monkeypatch.setattr(controller, "_capture", lambda *_: pytest.fail("wrong desktop"))
    for callback in ticks.values():
        callback()
    assert not controller._busy and not controller._post_frames and controller._baseline is None


def test_selected_frame_keeps_its_capture_time_map_and_player(controller, monkeypatch):
    pixels = np.zeros((100, 100, 3), np.uint8)
    roi = (15, 10, 80, 85)
    controller._baseline = module.LiveFrame(module.Sample(9.8, 9.8, pixels), "screen", roi)
    controller._event_config = AppConfig(restrict_to_game=False)
    controller._trigger_at = 10.
    controller._busy = True
    shots = [module.Sample(t, t, np.full_like(pixels, i + 1))
             for i, t in enumerate((9.99, 10.12, 10.35))]
    snapshots = []
    basemap = np.full((64, 64, 3), 42, np.uint8)

    def snapshot(t):
        snapshots.append(t)
        return {"captured_at": t}

    controller._sampler = SimpleNamespace(snapshot=snapshot, stop=lambda: None,
                                          map_image=lambda s: basemap if s["captured_at"] == 10.12 else None)
    target = SimpleNamespace(roi_px=roi)
    class FakeGame:
        config = controller._event_config
        def target(self):
            return target
        def grab(self, _):
            return shots.pop(0)
        def close(self):
            pass
    controller._window_api, controller._game_screen = object(), FakeGame()
    controller._baseline.geometry = target
    monkeypatch.setattr(module, "is_war_thunder_foreground", lambda: True)
    for delay in (55, 120, 350):
        controller._capture_post_frame(delay, controller._generation)
    assert snapshots == [9.99, 10.12, 10.35]
    assert list(controller._post_frames) == ["120", "350"]
    marker = MarkerCandidate(70, 80, 20, 20, 200, 4)
    item = SimpleNamespace(key="120", selected=marker, candidates=[marker])
    monkeypatch.setattr(module, "select_marker_frame", lambda *_: ([], [item], item))

    def measure(image, selected, config, *, telemetry, map_rgb, registration_cache):
        assert np.all(image == 2) and image.shape == (85, 80, 3) and selected == marker
        assert telemetry["captured_at"] == 10.12 and map_rgb is basemap
        assert registration_cache is controller._registrar
        return {"distance_m": 100., "player_xy": [40., 40.], "marker_xy": [70., 80.],
                "source": "8111", "scale": {"source": "8111"}}

    monkeypatch.setattr(module, "measure_marker", measure)
    results = []
    monkeypatch.setattr(controller, "_show_result", results.append)
    controller._finish_hotkey_capture(controller._generation)
    until_idle(controller)
    assert len(results) == 1 and results[0].distance_m == 100
    assert controller._baseline.sample.end == 10.35
    assert "自动定位失败" in controller.window.region_status.text()


def test_locates_each_full_frame_and_skips_moved_or_zoomed_map():
    full = np.arange(90 * 120 * 3, dtype=np.uint8).reshape(90, 120, 3)
    tex = np.zeros((64, 64, 3), np.uint8)
    original = MapRegistration((10, 0), (120, 120), 80, .2)
    zoom = MapRegistration((10, 0), (200, 200), 80, .2)
    boxes = iter([((10, 12, 50, 48), original), ((11, 12, 49, 48), original),
                  ((10, 12, 50, 48), zoom), ((25, 20, 50, 48), original)])
    class Locator:
        def locate(self, img, base, key):
            assert img is full and base is tex and key == "current"
            box, self.registration = next(boxes)
            return box
    def shot(t, geometry="window"):
        return module.LiveFrame(module.Sample(t, t, full, {"map_image_sha256": "current"}),
                                geometry, None, tex)
    frames = {str(i): shot(i) for i in range(1, 4)}
    frames["4"] = shot(4, "resized client")
    region, baseline, after = prepare_event(Locator(), shot(0), frames)
    assert list(after) == ["1"] and "8111" in region.source
    assert np.array_equal(baseline.rgb, full[12:60, 10:60])
    assert np.array_equal(after["1"].rgb, baseline.rgb)


def test_preview_while_game_in_background_uses_last_game_frame(controller, monkeypatch):
    now = monotonic()
    rgb = np.zeros((60, 90, 3), np.uint8)
    frame = module.LiveFrame(module.Sample(now, now, rgb), "game", (10, 20, 30, 24))
    live = controller.window.current_config()
    controller._preview_frame = frame
    controller._preview_settings = (live.screen_index, live.map_roi, live.restrict_to_game)
    monkeypatch.setattr(module, "is_war_thunder_foreground", lambda: False)
    monkeypatch.setattr(controller, "_capture", lambda *_: pytest.fail("desktop captured"))
    monkeypatch.setattr(controller, "_fail", lambda *_: None)
    shown = []
    monkeypatch.setattr(controller.window, "show_preview", shown.append)
    controller.test_current_map()
    until_idle(controller)
    assert [image.shape for image in shown] == [(24, 30, 3)]
    assert "秒前" in controller.window.region_status.text()


def test_no_map_texture_and_configured_roi_outside_window_reports_no_location():
    frame = module.LiveFrame(module.Sample(1., 1., np.zeros((30, 50, 3), np.uint8)), "game", None)
    with pytest.raises(ValueError, match="无法自动定位按键前的小地图"):
        prepare_event(None, frame, {"120": frame})


def test_hotkey_queued_behind_capture_uses_prior_native_frame(controller, monkeypatch):
    now = monotonic()
    pixels = np.zeros((40, 60, 3), np.uint8)
    shots = iter(module.LiveFrame(module.Sample(t, t, pixels), "game", None)
                 for t in [now-.15, now+.001])
    monkeypatch.setattr(module, "is_war_thunder_foreground", lambda: True)
    monkeypatch.setattr(controller, "_capture", lambda *_: next(shots))
    monkeypatch.setattr(module, "QTimer", SimpleNamespace(singleShot=lambda *_: None))
    controller._update_baseline()
    controller._update_baseline()
    controller._on_hotkey(now)
    assert controller._busy and controller._baseline.sample.end == now-.15
