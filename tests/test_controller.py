import os
from concurrent.futures import Future
from time import monotonic, sleep
from types import SimpleNamespace

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from wtmd import controller as module
from wtmd import live_minimap
from wtmd.live_minimap import MarkerScan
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


def test_drone_mark_without_confirmed_ground_position_shows_reason(controller, monkeypatch):
    messages = []
    monkeypatch.setattr(controller.overlay, "show_message", lambda text, *_: messages.append(text))
    monkeypatch.setattr(controller._registrar, "register", lambda *_: MapRegistration((0, 0), (100, 100), 24, .2))
    snap = {"status": "ok", "age_ms": 15, "map_image_sha256": "a" * 64,
            "map": {"map_min": [0, 0], "map_max": [1000, 1000]},
            "player_object_type": "aircraft", "player_xy": [.6, .8],
            "ground_vehicle_status": "no_ground_anchor", "ground_vehicle_xy": None}
    frame = np.zeros((100, 100, 3), np.uint8)
    controller.window.set_distance(1700)
    controller.window.begin_measurement("等待黄标出现")
    result = controller._calculate(frame, MarkerCandidate(25, 50, 15, 15, 180, 4), snap, frame)
    assert result is None and controller.window.distance_value.text() == "—"
    assert "切回地面载具" in controller.window.detection_status.text()
    assert messages == [controller.window.detection_status.text()]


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


def test_settings_show_save_outcomes_in_place(controller, monkeypatch):
    page = controller.window.settings
    saved = []
    monkeypatch.setattr(controller.store, "save", saved.append, raising=False)
    displays = [SimpleNamespace(name=lambda i=i: str(i)) for i in range(3)]
    monkeypatch.setattr(QApplication, "screens", lambda: displays)
    page._refresh_screens()
    page.screen_index.setCurrentIndex(2)
    page.save_button.click()
    assert saved == [controller.config] and controller.config.screen_index == 2
    assert page.feedback_label.property("state") == "success"
    shown = []
    monkeypatch.setattr(controller.overlay, "show_message", lambda text, index, *_: shown.append(index))
    monkeypatch.setattr(controller.overlay_editor, "begin_edit", lambda text, index, *_: shown.append(index))
    controller._show_overlay_message("480 m", 1000)
    controller.preview_overlay()
    assert shown == [2, 2]

    def disk_error(_):
        raise OSError("只读")

    monkeypatch.setattr(controller.store, "save", disk_error)
    page.screen_index.setCurrentIndex(1)
    page.save_button.click()
    assert controller.config.screen_index == 2 and "只读" in page.feedback_label.text()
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


def test_cancelled_worker_cannot_display_a_previous_hotkey_result(controller):
    job = Future()
    shown = []
    controller._when_ready(controller._generation, job, shown.append)
    controller._cancel_capture("切出游戏")
    job.set_result(object())
    QApplication.processEvents()
    assert not shown


def test_slow_debug_disk_resumes_after_oldest_record_is_saved(controller, tmp_path):
    controller.window.settings.debug_enabled.setChecked(True)
    writes = [Future() for _ in range(3)]
    controller._debug_writes.update({f: tmp_path for f in writes})
    try:
        controller._reset_event()
        assert controller._busy
        writes[0].set_result({})
        until_idle(controller)
        assert not writes[1].done() and not writes[2].done()
    finally:
        for f in writes:
            if not f.done():
                f.set_result({})
        controller._collect_debug_writes(wait=True)


def test_selected_frame_keeps_its_capture_time_map_and_player(controller, monkeypatch):
    pixels = np.zeros((100, 100, 3), np.uint8)
    roi = (15, 10, 80, 85)
    basemap = np.full((64, 64, 3), 42, np.uint8)
    controller._baseline = module.LiveFrame(module.Sample(9.8, 9.8, pixels, {"map_image_sha256": "test"}), "screen", basemap)
    controller._baseline_region = controller.window.current_config().capture_settings
    shots = [module.Sample(t, t, np.full_like(pixels, i + 1))
             for i, t in enumerate((9.99, 10.12, 10.35))]
    snapshots = []

    def snapshot(t):
        snapshots.append(t)
        return {"captured_at": t, "map_image_sha256": "test"}

    controller._sampler = SimpleNamespace(snapshot=snapshot, stop=lambda: None,
                                          map_image=lambda s: basemap if s["captured_at"] == 10.12 else None)
    target = object()
    controller._locator = SimpleNamespace(locate=lambda *args: roi, registration=MapRegistration((0, 0), (100, 100), 20, .2))
    class FakeGame:
        config = controller.window.current_config()
        def target(self):
            return target
        def grab(self, _):
            return shots.pop(0)
        def close(self):
            pass
    controller._window_api, controller._game_screen = object(), FakeGame()
    controller._baseline.geometry = target
    monkeypatch.setattr(module, "is_war_thunder_foreground", lambda: True)
    marker = MarkerCandidate(70, 80, 20, 20, 200, 4)
    monkeypatch.setattr(live_minimap, "detect_marker_candidates",
                        lambda img: [marker] if img[0,0,0] == 2 else [])

    def measure(image, selected, *, telemetry, map_rgb, registration_cache, **kwargs):
        assert np.all(image == 2) and image.shape == (85, 80, 3) and selected == marker
        assert telemetry["captured_at"] == 10.12 and map_rgb is basemap
        assert registration_cache is controller._registrar
        return {"distance_m": 100., "player_xy": [40., 40.], "marker_xy": [70., 80.],
                "source": "8111", "scale": {"source": "8111"}}

    monkeypatch.setattr(live_minimap, "measure_marker", measure)
    results = []
    monkeypatch.setattr(controller, "_show_result", results.append)
    monkeypatch.setattr(module, "QTimer", SimpleNamespace(singleShot=lambda *_: None))
    controller._on_hotkey(10.)
    for delay in (55, 120, 350):
        controller._capture_post_frame(delay, controller._generation)
    assert snapshots == [9.99, 10.12, 10.35]
    assert list(controller._post_frames) == ["120", "350"]
    controller._finish_hotkey_capture(controller._generation)
    until_idle(controller)
    assert len(results) == 1 and results[0].distance_m == 100
    assert controller._baseline.sample.end == 10.35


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
                                geometry, tex)
    frames = {str(i): shot(i) for i in range(1, 4)}
    frames["4"] = shot(4, "resized client")
    scan = MarkerScan(Locator(), None, shot(0))
    for key, frame in frames.items():
        scan.add(key, frame)
    assert list(scan.frames) == ["1"] and "8111" in scan.region.source
    assert np.array_equal(scan.baseline.rgb, full[12:60, 10:60])
    assert np.array_equal(scan.frames["1"].sample.rgb, scan.baseline.rgb)


def test_preview_while_game_in_background_uses_last_game_frame(controller, monkeypatch):
    now = monotonic()
    rgb = np.zeros((60, 90, 3), np.uint8)
    frame = module.LiveFrame(module.Sample(now, now, rgb, {"map_image_sha256": "test"}), "game", rgb)
    controller._locator = SimpleNamespace(locate=lambda *args: (10, 20, 30, 24),
                                          registration=MapRegistration((0, 0), (90, 60), 20, .2))
    live = controller.window.current_config()
    controller._preview_frame = frame
    controller._preview_settings = live.capture_settings
    monkeypatch.setattr(module, "is_war_thunder_foreground", lambda: False)
    monkeypatch.setattr(controller, "_capture", lambda *_: pytest.fail("desktop captured"))
    monkeypatch.setattr(controller, "_fail", lambda *_, **kwargs: None)
    shown = []
    monkeypatch.setattr(controller.window, "show_preview", shown.append)
    controller.test_current_map()
    until_idle(controller)
    assert [image.shape for image in shown] == [(24, 30, 3)]
    assert "秒前" in controller.window.map_heading.text()
    controller.window.begin_measurement("等待黄标出现")
    assert controller.window.map_heading.text() == "小地图"


def test_missing_map_reports_the_frame_telemetry_failure():
    sample = module.Sample(1., 1., np.zeros((30, 50, 3), np.uint8), {"status": "connection_error"})
    frame = module.LiveFrame(sample, "game")
    with pytest.raises(module.MapLocationError, match="8111.*连接失败"):
        MarkerScan(None, None, frame)


def test_failed_localization_keeps_8111_diagnostics_in_hotkey_trace(controller, monkeypatch, tmp_path):
    from scripts.replay_debug import analyze_session

    now = monotonic()
    pixels = np.zeros((30, 50, 3), np.uint8)
    telemetry = {"status": "connection_error", "request_diagnostics": {"endpoint": "/map_info.json"}}
    controller._baseline = module.LiveFrame(module.Sample(now, now, pixels, telemetry), "game")
    controller._baseline.sample.start = controller._baseline.sample.end = now - .1
    controller.window.settings.debug_enabled.setChecked(True)
    controller._baseline_region = controller.window.current_config().capture_settings
    controller.window.apply_config(AppConfig(debug_enabled=True, debug_directory=str(tmp_path)))
    monkeypatch.setattr(module, "is_war_thunder_foreground", lambda: True)
    monkeypatch.setattr(controller.overlay, "show_message", lambda *_: None)
    monkeypatch.setattr(controller, "_capture", lambda *_: module.LiveFrame(
        module.Sample(now + .22, now + .22, pixels, telemetry), "game"))
    controller._on_hotkey(now)
    session = controller._debug_session
    controller._capture_post_frame(220, controller._generation)
    controller._finish_hotkey_capture(controller._generation)
    until_idle(controller)
    controller._collect_debug_writes(wait=True)
    result = analyze_session(session.folder)
    assert result["outcome"] == "minimap_location_failed" and result["distance_m"] is None
    assert result["baseline_telemetry"] == telemetry
    assert result["post_frames"]["220"]["telemetry"] == telemetry
    assert (session.folder / "full" / "baseline.png").is_file()
    assert (session.folder / "full" / "after-220ms.png").is_file()
    assert "地图信息接口连接失败" in controller.window.detection_status.text()


def test_debug_without_baseline_keeps_post_frame_and_telemetry(controller, monkeypatch, tmp_path):
    import gzip
    import json

    now = monotonic()
    rgb = np.full((12, 16, 3), (17, 87, 145), np.uint8)
    controller.window.settings.debug_enabled.setChecked(True)
    evidence = {"requests": [{"request_id": 1, "body_base64": "bnVsbA=="}], "samples": []}
    controller._sampler = SimpleNamespace(snapshot=lambda _: {"status": "no_player"},
                                          debug_evidence=lambda *_: evidence, stop=lambda: None)
    controller.window.apply_config(AppConfig(debug_enabled=True, debug_directory=str(tmp_path)))
    monkeypatch.setattr(module, "is_war_thunder_foreground", lambda: True)
    monkeypatch.setattr(controller.overlay, "show_message", lambda *_: None)
    monkeypatch.setattr(controller, "_capture", lambda *_: module.LiveFrame(
        module.Sample(now + .12, now + .12, rgb, {"status": "no_player"}), "game"))
    controller._on_hotkey(now)
    session = controller._debug_session
    controller._capture_post_frame(120, controller._generation)
    controller._finish_hotkey_capture(controller._generation)
    controller._collect_debug_writes(wait=True)
    trace = json.loads(session.trace_path.read_text("utf-8"))
    assert trace["status"] == "failed" and trace["events"][-1]["details"]["failure_stage"] == "baseline_capture"
    assert set(trace["full_frames"]) == {"after-120ms"}
    assert (session.folder / "full" / "after-120ms.png").is_file()
    assert json.loads(gzip.decompress((session.folder / "telemetry.json.gz").read_bytes())) == evidence
    assert trace["context"]["telemetry_at_trigger"]["status"] == "no_player"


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
