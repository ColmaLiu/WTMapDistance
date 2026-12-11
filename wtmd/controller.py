from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import datetime
from math import hypot
from threading import Event
from time import monotonic
import traceback

import numpy as np
from PySide6.QtCore import QObject, QTimer, Qt, Signal
from PySide6.QtWidgets import QApplication

from .capture import capture_screen
from .config import ConfigStore
from .debug_trace import DebugSession
from .detection import (
    MARKER_MATCH_RADIUS_PX,
    MIN_MARKER_SCORE,
    YELLOW_HSV_LOWER,
    YELLOW_HSV_UPPER,
    annotate_detection,
    yellow_mask,
)
from .game_capture import GameScreen, NoNewFrame, Unavailable, WindowAPI
from .game_map import GameMapSampler
from .hotkey import HotkeyListener, hotkey_to_qt_sequence, validate_hotkey
from .live_minimap import (LiveFrame, MapLocationError, MarkerScan, analyze_preview,
                           prepare_map_cache)
from .map_registration import MapRegistrar
from .main_window import MainWindow
from .measurement import LIVE_POST_DEADLINE_MS, LIVE_POST_DELAYS_MS
from .minimap_locator import MiniMapLocator
from .models import (
    AppConfig,
    DistanceResult,
    MarkerCandidate,
    Sample,
    format_distance,
)
from .overlay import DistanceOverlay, OverlayEditor
from .platform_win import foreground_process, is_war_thunder_foreground


class ApplicationController(QObject):
    _work_ready = Signal(int, object, object)

    def __init__(self, app: QApplication) -> None:
        super().__init__()
        self.app = app
        self.store = ConfigStore()
        self.config = self.store.load()
        self.window = MainWindow(self.config)
        self.overlay = DistanceOverlay()
        self.overlay_editor = OverlayEditor()
        self.hotkey = HotkeyListener(self.config.hotkey)
        self.baseline_timer = QTimer(self)
        self.baseline_timer.setInterval(200)
        self.baseline_timer.timeout.connect(self._update_baseline)

        self._baseline: LiveFrame | None = None
        self._previous_baseline: LiveFrame | None = None
        self._preview_frame: LiveFrame | None = None
        self._preview_settings = None
        self._baseline_region = None
        self._event_config: AppConfig | None = None
        self._generation = 0
        self._window_api: WindowAPI | None = None
        self._game_screen: GameScreen | None = None
        self._capture_problem = ""
        self._sampler: GameMapSampler | None = None
        self._registrar = MapRegistrar()
        self._locator = MiniMapLocator()
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wtmd-minimap")
        self._map_preparation = None
        self._map_preparation_cancelled = Event()
        self._map_preparation_context = None
        self._next_map_preparation_at = 0.0
        self._closing = False
        self._work_ready.connect(self._deliver_work, Qt.ConnectionType.QueuedConnection)
        self._trigger_at: float | None = None
        self._busy = False
        self._post_frames: dict[str, LiveFrame] = {}
        self._scan = None
        self._shown_result: DistanceResult | None = None
        self._monitoring = True
        self._debug_session: DebugSession | None = None
        self._debug_baseline_age_ms: float | None = None
        self._missing_baseline_reason = ""
        self._debug_writes = {}
        self._debug_write_timer = QTimer(self)
        self._debug_write_timer.setInterval(200)
        self._debug_write_timer.timeout.connect(self._collect_debug_writes)

        self.hotkey.activated.connect(self._on_hotkey)
        self.hotkey.failed.connect(self._hotkey_failed)
        self.window.monitoringToggled.connect(self.set_monitoring)
        self.window.testRequested.connect(self.test_current_map)
        self.window.previewRequested.connect(self.preview_overlay)
        self.window.overlaySaveRequested.connect(self.save_overlay_placement)
        self.window.saveRequested.connect(self.save_config)
        self.window.settings.debug_enabled.toggled.connect(self._debug_toggled)
        self.window.closing.connect(self.app.quit)
        self.overlay_editor.saveRequested.connect(self.save_overlay_placement)
        self.overlay_editor.editModeChanged.connect(self.window.set_overlay_editing)
        self.app.aboutToQuit.connect(self.shutdown)

    def start(self) -> None:
        self.window.show()
        hotkey_display = hotkey_to_qt_sequence(self.config.hotkey)
        self.window.set_hotkey_display(hotkey_display)
        self._start_sampler()
        self.baseline_timer.start()
        self.hotkey.start()
        if self._monitoring:
            self._log(f"已启动。监听 {hotkey_display}，按键会原样传递给游戏。")

    def shutdown(self) -> None:
        self._closing = True
        self._worker.shutdown(wait=False, cancel_futures=True)
        self._cancel_capture("程序退出")
        self._collect_debug_writes(wait=True)
        self._stop_sampler()
        self._release_game_capture()
        self.baseline_timer.stop()
        self.hotkey.stop()
        self.overlay.close()
        self.overlay_editor.close()

    def set_monitoring(self, active: bool) -> None:
        self._monitoring = active
        if active:
            self._start_sampler()
            self.baseline_timer.start()
            self.hotkey.start()
            if not self._monitoring:
                return
        else:
            self._cancel_capture("监听已停止")
            self._stop_sampler()
            self.hotkey.stop()
            self.baseline_timer.stop()
            self._release_game_capture()
        self._log("监听已开启" if active else "监听已停止")

    def _hotkey_failed(self, detail: str) -> None:
        self.window.listener_failed()
        self.window.begin_measurement("热键监听失败")
        message = f"热键监听失败：{detail}"
        self.window.set_detection_status(message, error=True)
        self._log(message)

    def _start_sampler(self) -> None:
        if self._sampler is None:
            self._sampler = GameMapSampler()
            self._sampler.set_debug_enabled(self.window.current_config().debug_enabled)
            self._sampler.start()

    def _debug_toggled(self, enabled: bool) -> None:
        if self._sampler is not None:
            if not enabled:
                self._debug_evidence()
            self._sampler.set_debug_enabled(enabled)

    def _stop_sampler(self) -> None:
        if self._sampler is not None:
            self._sampler.stop()
            self._sampler = None

    def save_config(self, config: AppConfig) -> None:
        if not validate_hotkey(config.hotkey):
            problem = f"小队标记键无效：{config.hotkey}"
            self.window.settings.set_feedback(problem, error=True)
            self._log(problem)
            return
        old_hotkey = self.config.hotkey
        config.overlay_x_ratio = self.config.overlay_x_ratio
        config.overlay_y_ratio = self.config.overlay_y_ratio
        config.overlay_scale = self.config.overlay_scale
        config.overlay_duration_ms = self.config.overlay_duration_ms
        try:
            self.store.save(config)
        except OSError as exc:
            message = f"保存设置失败：{exc}"
            self.window.settings.set_feedback(message, error=True)
            self._log(message)
            return
        self.config = config
        if config.hotkey != old_hotkey:
            self.hotkey.hotkey = config.hotkey
            hotkey_display = hotkey_to_qt_sequence(config.hotkey)
            self.window.set_hotkey_display(hotkey_display)
            if self._monitoring:
                self.hotkey.start()
            self._log(f"小队标记键已改为 {hotkey_display}")
        self._cancel_capture("设置已更新")
        self.window.settings.set_feedback("设置已保存")
        self._log("设置已保存")

    def save_overlay_placement(self) -> None:
        if not self.overlay_editor.editing:
            return
        x, y, scale = self.overlay_editor.placement()
        config = replace(self.config, overlay_x_ratio=x, overlay_y_ratio=y, overlay_scale=scale)
        if config != self.config:
            try:
                self.store.save(config)
            except OSError as exc:
                message = f"提示框设置保存失败，请重试。{exc}"
                self.window.overlay_hint.setText(message)
                self._log(message)
                return
            self.config = config
            self._log(f"提示框已保存，位置 ({x:.3f}, {y:.3f})，大小 {scale:.0%}")
        self.overlay_editor.close()

    def _capture(self, live: AppConfig) -> LiveFrame | None:
        try:
            return self._capture_frame(live)
        except Exception as exc:
            self._capture_problem = f"截图失败：{exc}"
            self._debug_event("capture_exception", reason=self._capture_problem, traceback=traceback.format_exc())
            return None

    def _capture_frame(self, live: AppConfig) -> LiveFrame | None:
        if live.game_only or is_war_thunder_foreground():
            if self._window_api is None:
                self._window_api = WindowAPI()
            game = self._game_screen
            if game is None or game.config.capture_settings != live.capture_settings:
                self._release_game_capture()
                game = self._game_screen = GameScreen(live, self._window_api)
            try:
                target = game.target()
                frame = LiveFrame(game.grab(target), target)
            except NoNewFrame:
                self._capture_problem = "未收到新的游戏画面"
                return None
            except Unavailable as exc:
                self._capture_problem = str(exc)
                self._release_game_capture()
                return None
        else:
            self._release_game_capture()
            start = monotonic()
            rgb = capture_screen(live.screen_index)
            if rgb is None:
                self._capture_problem = "无法取得所选显示器的画面"
                return None
            sample = Sample(start, monotonic(), rgb)
            height, width = rgb.shape[:2]
            frame = LiveFrame(sample, ("desktop", live.screen_index, width, height))
        self._capture_problem = ""
        sample = frame.sample
        if self._sampler:
            sample.telemetry = self._sampler.snapshot((sample.start + sample.end) / 2)
            frame.basemap_rgb = self._sampler.map_image(sample.telemetry)
            if live.debug_enabled:
                frame.basemap_png = self._sampler.snapshot_map_png(sample.telemetry)
        return frame

    def _release_game_capture(self) -> None:
        if self._game_screen is not None:
            self._game_screen.close()
            self._game_screen = None

    def _cancel_capture(self, reason: str) -> None:
        self._cancel_map_preparation()
        if self._busy:
            self.window.set_detection_status(reason)
        self._generation += 1
        self._baseline = self._previous_baseline = self._baseline_region = None
        self._post_frames.clear()
        self._scan = None
        self._shown_result = None
        self._busy = False
        self._event_config = None
        self._trigger_at = None
        self._debug_finalize("cancelled", reason)
        self._debug_session = None
        self._missing_baseline_reason = ""

    def _update_baseline(self) -> None:
        if self._busy or not self._monitoring:
            return
        live = self.window.current_config()
        if live.game_only and not is_war_thunder_foreground():
            self._cancel_map_preparation()
            self._release_game_capture()
            self._baseline = self._previous_baseline = self._baseline_region = None
            return
        frame = self._capture(live)
        if frame is not None and (not live.game_only or is_war_thunder_foreground()):
            settings = live.capture_settings
            self._previous_baseline = self._baseline if self._baseline_region == settings else None
            self._baseline = self._preview_frame = frame
            self._baseline_region = settings
            self._preview_settings = self._baseline_region
            self._prepare_map(frame, live.capture_settings)
        elif self._baseline and monotonic() - self._baseline.sample.end > 0.6:
            self._baseline = self._previous_baseline = self._baseline_region = None
            self._cancel_map_preparation()

    def _cancel_map_preparation(self) -> None:
        self._map_preparation_cancelled.set()
        if self._map_preparation is not None:
            self._map_preparation.cancel()
        self._map_preparation_context = None
        self._next_map_preparation_at = 0.0

    def _prepare_map(self, frame: LiveFrame, settings: tuple) -> None:
        snapshot = frame.sample.telemetry or {}
        age = snapshot.get("age_ms")
        if (frame.basemap_rgb is None or not snapshot.get("map_image_sha256")
                or snapshot.get("status") not in ("ok", "no_player")
                or type(age) not in (int, float) or not 0 <= age <= 1500):
            self._cancel_map_preparation()
            return
        context = (settings, frame.geometry, frame.sample.rgb.shape,
                   snapshot["map_image_sha256"], snapshot.get("map"))
        job = self._map_preparation
        if job is not None and not job.done():
            if context != self._map_preparation_context:
                self._cancel_map_preparation()
            return
        now = monotonic()
        if context == self._map_preparation_context and now < self._next_map_preparation_at:
            return
        if job is not None and not job.cancelled() and job.exception() is not None:
            self._log(f"地图缓存准备失败：{job.exception()}")
        self._map_preparation_context = context
        self._next_map_preparation_at = now + 2.0
        self._map_preparation_cancelled = Event()
        # One queued job at most. The same worker also owns measurement and map
        # tests, so these mutable caches are never accessed concurrently.
        self._map_preparation = self._worker.submit(
            prepare_map_cache, self._locator, self._registrar, frame, self._map_preparation_cancelled,
        )

    def _on_hotkey(self, trigger_monotonic: float | None = None) -> None:
        trigger_monotonic = monotonic() if trigger_monotonic is None else trigger_monotonic
        if self._busy:
            self._debug_event("hotkey_ignored", reason="capture_already_in_progress")
            return
        if not self._monitoring:
            return
        live = self.window.current_config()
        if live.game_only and not is_war_thunder_foreground():
            return
        if self._map_preparation is not None:
            self._map_preparation.cancel()  # Prioritize the keypress over any preparation not yet running.
        self.overlay.dismiss()
        self.window.begin_measurement("等待黄标出现")
        if self._baseline and self._baseline.sample.end >= trigger_monotonic:
            # The native hotkey callback may have queued its Qt signal while a
            # timer callback was reading a newer WGC frame.
            self._baseline = self._previous_baseline
        self._debug_session = (
            self._start_debug_session(live, trigger_monotonic) if live.debug_enabled else None
        )
        self._missing_baseline_reason = ""
        if (self._baseline is None or not 0 < trigger_monotonic - self._baseline.sample.end <= 0.6
                or self._baseline_region != live.capture_settings):
            reason = self._capture_problem or "缺少按键前的小地图，请稍后再标记"
            if self._debug_session is None:
                self._fail(reason, stage="baseline_capture")
                return
            self._baseline = None
            self._missing_baseline_reason = reason
            self._debug_event("baseline_unavailable", reason=reason)
        else:
            self._debug_baseline_age_ms = round((trigger_monotonic - self._baseline.sample.end) * 1000, 2)
            self._debug_input("baseline", self._baseline)
        self._busy = True
        self._event_config = live
        self._trigger_at = trigger_monotonic
        self._generation += 1
        generation = self._generation
        self._post_frames.clear()
        if self._baseline is not None:
            self._scan = self._worker.submit(MarkerScan, self._locator, self._registrar, self._baseline)
        elapsed = round(1000 * (monotonic() - trigger_monotonic))
        for delay in LIVE_POST_DELAYS_MS:
            QTimer.singleShot(max(0, delay - elapsed), lambda delay_ms=delay: self._capture_post_frame(delay_ms, generation))

    def _capture_post_frame(self, requested_delay_ms: int, generation: int) -> None:
        live = self._event_config
        if generation != self._generation or live is None:
            return
        if live.game_only and not is_war_thunder_foreground():
            self._cancel_capture("游戏已切到后台")
            return
        frame = self._capture(live)
        if live.game_only and not is_war_thunder_foreground():
            self._cancel_capture("截图期间游戏切到后台")
            return
        accepted = (frame is not None and self._trigger_at is not None
                    and self._trigger_at <= frame.sample.start <= self._trigger_at + LIVE_POST_DEADLINE_MS / 1000)
        reason = None if accepted else ("画面时间超出点标取样窗口" if frame is not None else
                                        self._capture_problem or "没有取得画面")
        if frame is not None:
            self._debug_input(f"after-{requested_delay_ms}ms", frame, accepted=accepted, reason=reason)
        if accepted:
            key = str(requested_delay_ms)
            self._post_frames[key] = frame
            scan = self._scan
            if scan is not None:
                job = self._worker.submit(lambda: scan.result().add(key, frame))
                self._when_ready(generation, job, self._early_reading)
        elif self._debug_session:
            self._debug_event(
                "post_frame_capture_failed",
                requested_delay_ms=requested_delay_ms, reason=reason,
            )
        if requested_delay_ms == LIVE_POST_DELAYS_MS[-1]:
            self._finish_hotkey_capture(generation)

    def _early_reading(self, future):
        if self._event_config is None or self._shown_result is not None:
            return
        try:
            reading = future.result()
        except MapLocationError:
            return  # Report the localization failure once all debug inputs have arrived.
        except Exception as exc:
            self._analysis_exception(exc)
            self._reset_event()
            return
        if reading is None:
            return
        if self._event_config.game_only and not is_war_thunder_foreground():
            self._cancel_capture("游戏已切到后台")
            return
        self._shown_result = self._display_reading(reading)
        if self._debug_session:
            self._debug_event("distance_shown_early", selected_delay_ms=int(reading.frame.detection.key))
        else:
            self._reset_event()

    def _finish_hotkey_capture(self, generation: int) -> None:
        if generation != self._generation or self._event_config is None:
            return
        if self._event_config.game_only and not is_war_thunder_foreground():
            self._cancel_capture("游戏已切到后台")
            return
        self._debug_evidence()
        if self._missing_baseline_reason:
            self._fail(self._missing_baseline_reason, stage="baseline_capture")
            self._reset_event()
            return
        if not self._post_frames or self._baseline is None:
            self._fail(self._capture_problem or "黄标出现后截图失败", stage="post_capture")
            self._reset_event()
            return
        if self._shown_result is None:
            self.window.set_detection_status("正在识别黄标")
        scan = self._scan
        future = self._worker.submit(lambda: scan.result().finish())
        self._when_ready(generation, future, self._analyze_event)

    def _when_ready(self, generation, future, callback):
        def completed(done):
            if not self._closing:
                self._work_ready.emit(generation, done, callback)
        future.add_done_callback(completed)

    def _deliver_work(self, generation, future, callback):
        if not self._closing and generation == self._generation:
            callback(future)

    def _analyze_event(self, future) -> None:
        if self._event_config is None:
            return
        try:
            try:
                reading = future.result()
                scan = self._scan.result()
            except MapLocationError as exc:
                if self._debug_session:
                    self._debug_event(
                        "minimap_location_failed", reason=str(exc),
                        baseline_telemetry=self._baseline.sample.telemetry,
                        post_frames={
                            delay: {"offset_ms": self._debug_session.elapsed_ms(frame.sample.start),
                                    "telemetry": frame.sample.telemetry}
                            for delay, frame in self._post_frames.items()
                        },
                    )
                self._fail(str(exc), stage="minimap_location")
                return
            if self._event_config.game_only and not is_war_thunder_foreground():
                self._cancel_capture("游戏已切到后台")
                return
            result = self._shown_result
            if reading and result is None and reading.measurement["distance_m"] is not None:
                result = self._display_reading(reading)
            if self._debug_session:
                self._debug_event("minimap_location", source=scan.region.source, rect=scan.region.rect,
                                  retained_delays=list(scan.frames))
                self._persist_debug_frames(scan)
                for scanned in scan.frames.values():
                    observation = scanned.detection
                    after_candidates = observation.candidates
                    candidate = observation.selected
                    comparisons = self._candidate_comparisons(scan.before, after_candidates)
                    self._debug_event(
                        "candidate_comparison",
                        requested_delay_ms=int(observation.key),
                        before_candidates=[asdict(item) for item in scan.before],
                        after_candidates=[asdict(item) for item in after_candidates],
                        comparisons=comparisons,
                        selected=asdict(candidate) if candidate else None,
                    )
            if reading is None:
                self.window.show_preview(next(reversed(scan.frames.values())).sample.rgb)
                self._fail("未找到新增或移动的黄色感叹号", stage="candidate_selection")
                return
            best = reading.frame.detection
            frame = reading.frame.sample.rgb
            if self._debug_session:
                self._debug_event(
                    "marker_selected",
                    requested_delay_ms=int(best.key),
                    marker=asdict(best.selected),
                    choice_count=sum(f.detection.selected is not None for f in scan.frames.values()),
                )
            if result is None:
                self._display_reading(reading)  # Reports which 8111 input was unavailable.
                return
            if self._debug_session:
                self._debug_save_image(
                    "selected-annotated",
                    annotate_detection(frame, best.candidates, best.selected, result.player_xy),
                )
                self._debug_finalize(
                    "success",
                    format_distance(result.distance_m),
                    result=asdict(result),
                    selected_delay_ms=int(best.key),
                )
        except Exception as exc:
            self._analysis_exception(exc)
        finally:
            self._reset_event()

    def _analysis_exception(self, exc):
        self._debug_event("unhandled_exception", exception_type=type(exc).__name__,
                          message=str(exc), traceback=traceback.format_exc())
        self._debug_finalize("exception", str(exc))
        self._fail(f"识别流程异常: {exc}", stage="exception", finalize_debug=False)

    def _display_reading(self, reading):
        result = self._measurement_result(reading.measurement)
        self.window.show_preview(reading.frame.sample.rgb, result)
        if result is not None:
            self._show_result(result)
        return result

    def _reset_event(self) -> None:
        if self._post_frames:
            self._baseline = self._preview_frame = next(reversed(self._post_frames.values()))
        self._post_frames.clear()
        self._scan = None
        self._shown_result = None
        self._busy = False
        self._event_config = None
        self._trigger_at = None
        self._debug_session = None
        self._debug_baseline_age_ms = None
        self._missing_baseline_reason = ""
        # Each unfinished trace can still own five full-resolution RGB arrays.
        # Under sustained disk pressure, finish this capture before accepting
        # another one. The result is already on screen and Qt remains responsive.
        self._collect_debug_writes()
        if len(self._debug_writes) >= 3 and self.window.current_config().debug_enabled:
            self._busy = True
            self._log("正在写入连续点标的调试记录，写完最早一条后继续采样")
            self._when_ready(self._generation, next(iter(self._debug_writes)), self._resume_after_writes)

    def _resume_after_writes(self, _future):
        self._busy = False

    def _measurement_result(self, measurement):
        player_message = measurement.get("player_message") or "8111 地面载具位置不可用"
        if self._debug_session:
            self._debug_event("scale_measurements", **measurement["scale"])
            self._debug_event("measurement", **measurement)
        if measurement["player_xy"] is None:
            self._fail(player_message, stage="player_resolution")
            return None
        if measurement["distance_m"] is None:
            self._fail(
                "无法从 8111 地图边界确定比例尺",
                stage="scale_resolution",
            )
            return None
        return DistanceResult(measurement["distance_m"], measurement["source"],
                              tuple(measurement["player_xy"]), tuple(measurement["marker_xy"]))

    def _show_overlay_message(self, text: str, duration_ms: int) -> None:
        if self.overlay_editor.editing:
            return
        self.overlay.show_message(
            text, self.window.current_config().screen_index,
            self.config.overlay_x_ratio, self.config.overlay_y_ratio, duration_ms,
            self.config.overlay_scale,
        )

    def _show_result(self, result: DistanceResult, *, preview: bool = False) -> None:
        text = format_distance(result.distance_m)
        self._show_overlay_message(text, self.config.overlay_duration_ms)
        self.window.set_distance(result.distance_m, preview=preview)
        self._log(f"{'地图测试 · ' if preview else ''}{text}（{result.source}）")

    def _persist_debug_frames(self, scan) -> None:
        baseline = scan.baseline.rgb
        before_candidates = scan.before
        self._debug_save_rgb("baseline", baseline)
        self._debug_save_image("baseline-mask", yellow_mask(baseline))
        self._debug_save_image(
            "baseline-annotated",
            annotate_detection(baseline, before_candidates, None, None),
        )
        self._debug_event(
            "baseline_ready",
            age_ms=self._debug_baseline_age_ms,
            shape=list(baseline.shape),
            candidates=[asdict(item) for item in before_candidates],
        )
        for delay_ms, scanned in scan.frames.items():
            sample = scanned.sample
            frame = sample.rgb
            key = f"after-{delay_ms}ms"
            candidates = scanned.detection.candidates
            self._debug_save_rgb(key, frame)
            self._debug_save_image(f"{key}-mask", yellow_mask(frame))
            self._debug_save_image(
                f"{key}-annotated",
                annotate_detection(frame, candidates, None, None),
            )
            telemetry = sample.telemetry
            self._debug_event(
                "post_frame_captured",
                requested_delay_ms=int(delay_ms),
                actual_elapsed_ms=self._debug_elapsed_ms((sample.start + sample.end) / 2),
                telemetry=telemetry,
                shape=list(frame.shape),
                candidates=[asdict(item) for item in candidates],
            )

    def _debug_input(self, key: str, frame: LiveFrame, *, accepted=True, reason=None) -> None:
        session = self._debug_session
        if session is None:
            return
        try:
            self._debug_map(session, frame.sample.telemetry, frame.basemap_png)
            session.save_full_frame(key, frame, accepted=accepted, reason=reason)
        except Exception as exc:
            self._disable_debug_session(exc)

    def _debug_map(self, session: DebugSession, snapshot: dict | None, png: bytes | None = None) -> None:
        digest = (snapshot or {}).get("map_image_sha256")
        if digest:
            if png is None and self._sampler:
                png = self._sampler.snapshot_map_png(snapshot)
            session.save_map(digest, png)

    def _debug_evidence(self) -> None:
        session = self._debug_session
        if session is None or self._sampler is None or session.has_telemetry:
            return
        try:
            evidence = self._sampler.debug_evidence(session.origin - 2, monotonic(), session.origin)
            session.save_telemetry(evidence)
        except Exception as exc:
            self._debug_event("telemetry_evidence_failed", reason=str(exc))

    def _debug_event(self, stage: str, **details: object) -> None:
        if self._debug_session is None:
            return
        try:
            self._debug_session.event(stage, **details)
        except Exception as exc:
            self._disable_debug_session(exc)

    def _debug_save_rgb(self, key: str, image: np.ndarray) -> None:
        if self._debug_session is None:
            return
        try:
            self._debug_session.save_rgb(key, image)
        except Exception as exc:
            self._disable_debug_session(exc)

    def _debug_save_image(self, key: str, image: np.ndarray) -> None:
        if self._debug_session is None:
            return
        try:
            self._debug_session.save_image(key, image)
        except Exception as exc:
            self._disable_debug_session(exc)

    def _debug_elapsed_ms(self, timestamp: float) -> float | None:
        if self._debug_session is None:
            return None
        return self._debug_session.elapsed_ms(timestamp)

    def _debug_finalize(self, status: str, message: str, **details: object) -> None:
        if self._debug_session is None:
            return
        self._debug_evidence()
        session = self._debug_session
        if session is None:
            return
        try:
            future = session.finalize_async(status, message, **details)
            self._debug_writes[future] = session.folder
            self._debug_session = None
            self._debug_write_timer.start()
        except Exception as exc:
            self._disable_debug_session(exc)

    def _collect_debug_writes(self, wait=False) -> None:
        for future, folder in tuple(self._debug_writes.items()):
            if wait or future.done():
                try:
                    for path, problem in future.result().items():
                        self._log(f"调试记录写入失败：{folder / path}（{problem}）")
                except Exception as exc:
                    self._log(f"调试记录写入失败：{folder}（{exc}）")
                del self._debug_writes[future]
        if not self._debug_writes:
            self._debug_write_timer.stop()

    def _disable_debug_session(self, error: Exception) -> None:
        session = self._debug_session
        folder = session.folder if session else "未知目录"
        if session is not None:
            self._debug_session = None
            future = session.finalize_async("exception", str(error))
            self._debug_writes[future] = session.folder
            self._debug_write_timer.start()
        self._log(f"调试记录写入失败: {error}（会话目录: {folder}）")

    def _start_debug_session(
        self,
        live: AppConfig,
        trigger_monotonic: float,
        session_kind: str = "hotkey",
    ) -> DebugSession | None:
        try:
            process_name, window_title = foreground_process()
            screens = []
            for index, screen in enumerate(QApplication.screens()):
                geometry = screen.geometry()
                screens.append(
                    {
                        "index": index,
                        "name": screen.name(),
                        "geometry": {
                            "x": geometry.x(),
                            "y": geometry.y(),
                            "width": geometry.width(),
                            "height": geometry.height(),
                        },
                        "device_pixel_ratio": screen.devicePixelRatio(),
                        "logical_dpi": screen.logicalDotsPerInch(),
                    }
                )
            baseline_age_ms = None
            if self._baseline is not None:
                baseline_age_ms = round((trigger_monotonic - self._baseline.sample.end) * 1000, 2)
            telemetry = self._sampler.snapshot(trigger_monotonic) if self._sampler else None
            session = DebugSession(
                {
                    "live_config": live.to_dict(),
                    "saved_config": self.config.to_dict(),
                    "telemetry_at_trigger": telemetry,
                    "foreground": {"process": process_name, "title": window_title},
                    "runtime": {
                        "monitoring": self._monitoring,
                        "busy_before_trigger": self._busy,
                        "baseline_available": self._baseline is not None,
                        "baseline_shape": list(self._baseline.sample.rgb.shape) if self._baseline is not None else None,
                        "baseline_age_ms": baseline_age_ms,
                        "capture_problem": self._capture_problem,
                    },
                    "screens": screens,
                    "algorithm": {
                        "yellow_hsv_lower": YELLOW_HSV_LOWER,
                        "yellow_hsv_upper": YELLOW_HSV_UPPER,
                        "marker_match_radius_px": MARKER_MATCH_RADIUS_PX,
                        "minimum_marker_score": MIN_MARKER_SCORE,
                        "capture_delays_ms": list(LIVE_POST_DELAYS_MS),
                        "post_frame_deadline_ms": LIVE_POST_DEADLINE_MS,
                    },
                },
                started_monotonic=trigger_monotonic,
                root=live.debug_directory,
                session_kind=session_kind,
            )
            self._debug_map(session, telemetry)
            self._log(f"调试会话目录: {session.folder}")
            return session
        except Exception as exc:
            self._log(f"无法创建调试会话: {exc}")
            return None

    @staticmethod
    def _candidate_comparisons(
        before: list[MarkerCandidate],
        after: list[MarkerCandidate],
    ) -> list[dict]:
        comparisons = []
        for candidate in after:
            distances = [hypot(candidate.x - old.x, candidate.y - old.y) for old in before]
            nearest = min(distances, default=None)
            comparisons.append(
                {
                    "candidate": asdict(candidate),
                    "nearest_before_distance_px": nearest,
                    "movement_qualified": nearest is None or nearest > MARKER_MATCH_RADIUS_PX,
                    "score_qualified": candidate.score >= MIN_MARKER_SCORE,
                    "is_new_or_moved": (
                        (nearest is None or nearest > MARKER_MATCH_RADIUS_PX)
                        and candidate.score >= MIN_MARKER_SCORE
                    ),
                }
            )
        return comparisons

    def test_current_map(self) -> None:
        if self._busy:
            self._log("正在处理地图，请稍后再试")
            return
        self.overlay.dismiss()
        self.window.begin_measurement("正在定位小地图")
        live = self.window.current_config()
        self._debug_session = self._start_debug_session(live, monotonic(), "map-test") if live.debug_enabled else None
        frame = None
        if not live.game_only or is_war_thunder_foreground():
            frame = self._capture(live)
        cached = frame is None and self._preview_settings == live.capture_settings
        if cached:
            frame = self._preview_frame
        if frame is None:
            self._fail(self._capture_problem or "请先在开启监听时切到游戏显示小地图，再返回测试", stage="baseline_capture")
            self._debug_session = None
            return
        self._debug_input("preview", frame)
        age = max(0, monotonic() - frame.sample.end)
        if cached:
            self.window.map_heading.setText(f"小地图 · {age:.1f} 秒前的画面")
        self._debug_event("preview_frame", cached=cached, age_ms=round(1000 * age, 2))
        self._debug_evidence()
        self._busy = True
        if self._map_preparation is not None:
            self._map_preparation.cancel()
        future = self._worker.submit(analyze_preview, self._locator, self._registrar, frame)
        self._when_ready(self._generation, future, self._preview_ready)

    def _preview_ready(self, future) -> None:
        self._busy = False
        try:
            self._analyze_preview(*future.result())
        except MapLocationError as exc:
            self._fail(str(exc), stage="minimap_location")
        except Exception as exc:
            self._debug_event("unhandled_exception", traceback=traceback.format_exc())
            self._fail(f"地图测试失败：{exc}", stage="exception")
        finally:
            self._debug_session = None

    def _analyze_preview(self, region, sample, candidates, measurement) -> None:
        self.window.show_preview(sample.rgb)
        if self._debug_session:
            self._debug_event("minimap_location", source=region.source, rect=region.rect,
                              registration=asdict(region.registration))
            self._debug_save_rgb("preview", sample.rgb)
        if not candidates:
            self._fail("当前地图中未识别到黄色候选", stage="candidate_selection")
            return
        result = self._measurement_result(measurement)
        if result:
            self.window.show_preview(sample.rgb, result)
            self._show_result(result, preview=True)
            self._debug_finalize("success", format_distance(result.distance_m), result=asdict(result))

    def preview_overlay(self) -> None:
        if self.overlay_editor.editing:
            self.overlay_editor.close()
            return
        self.overlay.dismiss()
        live = self.window.current_config()
        self.overlay_editor.begin_edit(
            "标记距离 480 m",
            live.screen_index,
            self.config.overlay_x_ratio,
            self.config.overlay_y_ratio,
            self.config.overlay_scale,
        )

    def _fail(
        self,
        message: str,
        stage: str = "runtime",
        finalize_debug: bool = True,
    ) -> None:
        if finalize_debug and self._debug_session:
            self._debug_finalize("failed", message, failure_stage=stage)
        self.window.set_detection_status(message, error=True)
        self._log(message)
        self._show_overlay_message(message, 1600)

    def _log(self, message: str) -> None:
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.window.append_log(f"[{timestamp}] {message}")
