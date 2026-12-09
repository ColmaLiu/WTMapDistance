from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
from math import hypot
from time import monotonic
import traceback

import numpy as np
from PySide6.QtCore import QObject, QTimer
from PySide6.QtWidgets import QApplication, QDialog

from .capture import capture_map_roi
from .config import ConfigStore
from .debug_trace import DebugSession
from .detection import (
    MARKER_MATCH_RADIUS_PX,
    MIN_MARKER_SCORE,
    YELLOW_HSV_LOWER,
    YELLOW_HSV_UPPER,
    annotate_detection,
    detect_marker_candidates,
    yellow_mask,
)
from .hotkey import HotkeyListener, hotkey_to_qt_sequence, validate_hotkey
from .game_map import GameMapSampler
from .map_registration import MapRegistrar
from .main_window import GridCalibrationDialog, MainWindow
from .measurement import LIVE_POST_DELAYS_MS, measure_marker, select_marker_frame
from .models import (
    AppConfig,
    DistanceResult,
    MarkerCandidate,
    format_distance,
)
from .ocr import isolate_scale_text
from .overlay import DistanceOverlay, OverlayEditor
from .platform_win import foreground_process, is_war_thunder_foreground
from .recorder_core import Sample
from .recorder_win import GameScreen, Unavailable, WindowAPI


class ApplicationController(QObject):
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

        self._baseline: np.ndarray | None = None
        self._baseline_captured_at: float | None = None
        self._baseline_region = None
        self._event_config: AppConfig | None = None
        self._generation = 0
        self._window_api: WindowAPI | None = None
        self._game_screen: GameScreen | None = None
        self._sampler: GameMapSampler | None = None
        self._registrar = MapRegistrar()
        self._trigger_at: float | None = None
        self._busy = False
        self._post_frames: dict[str, Sample] = {}
        self._monitoring = True
        self._debug_session: DebugSession | None = None
        self._debug_baseline_age_ms: float | None = None

        self.hotkey.activated.connect(self._on_hotkey)
        self.hotkey.failed.connect(lambda text: self._log(f"热键监听失败: {text}"))
        self.window.monitoringToggled.connect(self.set_monitoring)
        self.window.testRequested.connect(self.test_current_map)
        self.window.previewRequested.connect(self.preview_overlay)
        self.window.calibrateRequested.connect(self.calibrate_grid)
        self.window.saveRequested.connect(self.save_config)
        self.window.closing.connect(self.app.quit)
        self.overlay_editor.placementChanged.connect(self.save_overlay_placement)
        self.overlay_editor.editModeChanged.connect(self.window.set_overlay_editing)
        self.app.aboutToQuit.connect(self.shutdown)

    def start(self) -> None:
        self.window.show()
        hotkey_display = hotkey_to_qt_sequence(self.config.hotkey)
        self.window.set_hotkey_display(hotkey_display)
        self.hotkey.start()
        self._start_sampler()
        self.baseline_timer.start()
        self._log(f"已启动。监听 {hotkey_display}，按键会原样传递给游戏。")

    def shutdown(self) -> None:
        self._stop_sampler()
        self._release_game_capture()
        self._cancel_capture("程序退出")
        self.baseline_timer.stop()
        self.hotkey.stop()
        self.overlay.close()
        self.overlay_editor.close()

    def set_monitoring(self, active: bool) -> None:
        self._monitoring = active
        if active:
            self._start_sampler()
            self.hotkey.start()
            self.baseline_timer.start()
        else:
            self._stop_sampler()
            self.hotkey.stop()
            self.baseline_timer.stop()
            self._release_game_capture()
            self._cancel_capture("监听已停止")
        self._log("监听已开启" if active else "监听已停止")

    def _start_sampler(self) -> None:
        if self._sampler is None:
            self._sampler = GameMapSampler(poll_interval=0.15)
            self._sampler.start()

    def _stop_sampler(self) -> None:
        if self._sampler is not None:
            self._sampler.stop()
            self._sampler = None

    def save_config(self, config: AppConfig) -> None:
        if not config.map_roi.is_valid():
            self._log("小地图区域必须有面积且完整位于所选显示器内，设置未保存")
            return
        if not validate_hotkey(config.hotkey):
            self._log(f"小队标记键无效: {config.hotkey}")
            return
        old_hotkey = self.config.hotkey
        config.overlay_x_ratio = self.config.overlay_x_ratio
        config.overlay_y_ratio = self.config.overlay_y_ratio
        config.overlay_scale = self.config.overlay_scale
        config.overlay_duration_ms = self.config.overlay_duration_ms
        self.config = config
        self.store.save(config)
        if config.hotkey != old_hotkey:
            self.hotkey.hotkey = config.hotkey
            if self._monitoring:
                self.hotkey.start()
            hotkey_display = hotkey_to_qt_sequence(config.hotkey)
            self.window.set_hotkey_display(hotkey_display)
            self._log(f"小队标记键已改为 {hotkey_display}")
        self._cancel_capture("设置已更新")
        self._log("设置已保存")

    def save_overlay_placement(self, x_ratio: float, y_ratio: float, scale: float) -> None:
        self.config.overlay_x_ratio = x_ratio
        self.config.overlay_y_ratio = y_ratio
        self.config.overlay_scale = scale
        self.store.save(self.config)
        self._log(
            f"提示位置已保存: ({x_ratio:.3f}, {y_ratio:.3f})，缩放 {scale:.2f}x"
        )

    def _capture(self, live: AppConfig | None = None) -> Sample | None:
        # Explicit preview/calibration is user-initiated, often while this
        # window is focused. Automatic game-only capture uses the game's HWND.
        if live is not None and live.restrict_to_game:
            if self._window_api is None:
                self._window_api = WindowAPI()
            game = self._game_screen
            if game is None or (game.config.screen_index, game.config.map_roi) != (live.screen_index, live.map_roi):
                self._release_game_capture()
                game = self._game_screen = GameScreen(live, self._window_api)
            try:
                return game.grab(game.target())
            except Unavailable:
                return None
        if live is not None:
            self._release_game_capture()
        live = live or self.window.current_config()
        start = monotonic()
        rgb = capture_map_roi(live.screen_index, live.map_roi)
        return Sample(start, monotonic(), rgb) if rgb is not None else None

    def _release_game_capture(self) -> None:
        if self._game_screen is not None:
            self._game_screen.close()
            self._game_screen = None

    def _cancel_capture(self, reason: str) -> None:
        if self._busy:
            self.window.set_detection_status(reason)
        self._generation += 1
        self._baseline = self._baseline_captured_at = self._baseline_region = None
        self._post_frames.clear()
        self._busy = False
        self._event_config = None
        self._trigger_at = None
        self._debug_finalize("cancelled", reason)
        self._debug_session = None

    def _update_baseline(self) -> None:
        if self._busy or not self._monitoring:
            return
        live = self.window.current_config()
        if live.restrict_to_game and not is_war_thunder_foreground():
            self._release_game_capture()
            self._baseline = self._baseline_captured_at = self._baseline_region = None
            return
        frame = self._capture(live)
        if frame is not None and (not live.restrict_to_game or is_war_thunder_foreground()):
            self._baseline = frame.rgb
            self._baseline_captured_at = frame.end
            self._baseline_region = (live.screen_index, live.map_roi, live.restrict_to_game)
        else:
            self._baseline = self._baseline_captured_at = self._baseline_region = None

    def _on_hotkey(self) -> None:
        trigger_monotonic = monotonic()
        if self._busy:
            self._debug_event("hotkey_ignored", reason="capture_already_in_progress")
            return
        if not self._monitoring:
            return
        live = self.window.current_config()
        if live.restrict_to_game and not is_war_thunder_foreground():
            return
        self._debug_session = (
            self._start_debug_session(live, trigger_monotonic) if live.debug_enabled else None
        )
        if (self._baseline is None or self._baseline_captured_at is None
                or trigger_monotonic - self._baseline_captured_at > 0.6
                or self._baseline_region != (live.screen_index, live.map_roi, live.restrict_to_game)):
            self._fail("缺少按键前的小地图，请稍后再标记", stage="baseline_capture")
            self._debug_session = None
            return
        self._debug_baseline_age_ms = None
        if self._baseline_captured_at is not None:
            self._debug_baseline_age_ms = round((monotonic() - self._baseline_captured_at) * 1000, 2)
        self._busy = True
        self._event_config = live
        self._trigger_at = trigger_monotonic
        self._generation += 1
        generation = self._generation
        self._post_frames.clear()
        self.window.set_detection_status("等待黄标出现")
        for delay in LIVE_POST_DELAYS_MS:
            QTimer.singleShot(delay, lambda delay_ms=delay: self._capture_post_frame(delay_ms, generation))
        QTimer.singleShot(430, lambda: self._finish_hotkey_capture(generation))

    def _capture_post_frame(self, requested_delay_ms: int, generation: int) -> None:
        live = self._event_config
        if generation != self._generation or live is None:
            return
        if live.restrict_to_game and not is_war_thunder_foreground():
            self._cancel_capture("游戏已切到后台")
            return
        frame = self._capture(live)
        if live.restrict_to_game and not is_war_thunder_foreground():
            self._cancel_capture("截图期间游戏切到后台")
            return
        if frame is not None and self._trigger_at is not None and frame.start >= self._trigger_at:
            if self._sampler is not None:
                frame.telemetry = self._sampler.snapshot((frame.start + frame.end) / 2)
            self._post_frames[str(requested_delay_ms)] = frame
        elif self._debug_session:
            self._debug_event(
                "post_frame_capture_failed",
                requested_delay_ms=requested_delay_ms,
            )

    def _finish_hotkey_capture(self, generation: int) -> None:
        if generation != self._generation or self._event_config is None:
            return
        if self._event_config.restrict_to_game and not is_war_thunder_foreground():
            self._cancel_capture("游戏已切到后台")
            return
        try:
            self._persist_debug_frames()
            if not self._post_frames or self._baseline is None:
                self._fail("黄标出现后截图失败", stage="post_capture")
                return
            before_candidates, observations, best = select_marker_frame(
                self._baseline, ((key, sample.rgb) for key, sample in self._post_frames.items())
            )
            if self._debug_session:
                for observation in observations:
                    after_candidates = observation.candidates
                    candidate = observation.selected
                    comparisons = self._candidate_comparisons(before_candidates, after_candidates)
                    self._debug_event(
                        "candidate_comparison",
                        requested_delay_ms=int(observation.key),
                        before_candidates=[asdict(item) for item in before_candidates],
                        after_candidates=[asdict(item) for item in after_candidates],
                        comparisons=comparisons,
                        selected=asdict(candidate) if candidate else None,
                    )
            if best is None or best.selected is None:
                self._fail("未找到新增或移动的黄色感叹号", stage="candidate_selection")
                return
            sample = self._post_frames[best.key]
            marker, frame, delay_ms, after_candidates = best.selected, sample.rgb, int(best.key), best.candidates
            if self._debug_session:
                self._debug_event(
                    "marker_selected",
                    requested_delay_ms=delay_ms,
                    marker=asdict(marker),
                    choice_count=sum(item.selected is not None for item in observations),
                )
            result = self._calculate(frame, marker, sample.telemetry)
            if result is None:
                return
            self._show_result(result)
            self.window.show_preview(frame)
            if self._debug_session:
                self._debug_save_image(
                    "selected-annotated",
                    annotate_detection(frame, after_candidates, marker, result.player_xy),
                )
                self._debug_finalize(
                    "success",
                    format_distance(result.distance_m),
                    result=asdict(result),
                    selected_delay_ms=delay_ms,
                )
        except Exception as exc:
            if self._debug_session:
                self._debug_event(
                    "unhandled_exception",
                    exception_type=type(exc).__name__,
                    message=str(exc),
                    traceback=traceback.format_exc(),
                )
                self._debug_finalize("exception", str(exc))
            self._fail(f"识别流程异常: {exc}", stage="exception", finalize_debug=False)
        finally:
            if self._post_frames:
                last = next(reversed(self._post_frames.values()))
                self._baseline = last.rgb
                self._baseline_captured_at = last.end
            self._post_frames.clear()
            self._busy = False
            self._event_config = None
            self._trigger_at = None
            self._debug_session = None
            self._debug_baseline_age_ms = None

    def _calculate(
        self, frame: np.ndarray, marker: MarkerCandidate, telemetry: dict | None = None
    ) -> DistanceResult | None:
        config = self._event_config or self.window.current_config()
        map_rgb = self._sampler.map_image(telemetry) if self._sampler and telemetry else None
        measurement = measure_marker(frame, marker, config, telemetry=telemetry, map_rgb=map_rgb,
                                     registration_cache=self._registrar)
        scale = measurement["scale"]
        self.window.scale_status.setText(scale["source"] or "未能确定地图尺度")
        if self._debug_session:
            if scale.get("ocr_text") and not (config.force_manual_scale or config.force_manual_grid):
                self._debug_save_image("ocr-input", isolate_scale_text(frame))
            self._debug_event("scale_measurements", **scale)
            self._debug_event("measurement", **measurement)
        if measurement["player_xy"] is None:
            self._fail("无法确定玩家位置", stage="player_resolution")
            return None
        if measurement["distance_m"] is None:
            self._fail(
                "无法确定地图比例尺，请校准并启用网格测距",
                stage="scale_resolution",
            )
            return None
        return DistanceResult(measurement["distance_m"], measurement["source"],
                              tuple(measurement["player_xy"]), tuple(measurement["marker_xy"]))

    def _show_result(self, result: DistanceResult) -> None:
        if self.overlay_editor.editing:
            self.overlay_editor.finish_edit()
        text = format_distance(result.distance_m)
        live = self.window.current_config()
        self.overlay.show_message(
            text,
            screen_index=live.screen_index,
            x_ratio=self.config.overlay_x_ratio,
            y_ratio=self.config.overlay_y_ratio,
            duration_ms=self.config.overlay_duration_ms,
            scale=self.config.overlay_scale,
        )
        self.window.set_detection_status(text)
        self._log(f"{text}（{result.source}）")

    def _persist_debug_frames(self) -> None:
        if self._debug_session is None or self._baseline is None:
            return
        before_candidates = detect_marker_candidates(self._baseline)
        self._debug_save_rgb("baseline", self._baseline)
        self._debug_save_image("baseline-mask", yellow_mask(self._baseline))
        self._debug_save_image(
            "baseline-annotated",
            annotate_detection(self._baseline, before_candidates, None, None),
        )
        self._debug_event(
            "baseline_ready",
            age_ms=self._debug_baseline_age_ms,
            shape=list(self._baseline.shape),
            candidates=[asdict(item) for item in before_candidates],
        )
        saved_maps = set()
        for delay_ms, sample in self._post_frames.items():
            frame = sample.rgb
            key = f"after-{delay_ms}ms"
            candidates = detect_marker_candidates(frame)
            self._debug_save_rgb(key, frame)
            self._debug_save_image(f"{key}-mask", yellow_mask(frame))
            self._debug_save_image(
                f"{key}-annotated",
                annotate_detection(frame, candidates, None, None),
            )
            telemetry = sample.telemetry
            digest = telemetry.get("map_image_sha256") if telemetry else None
            if digest and digest not in saved_maps and self._debug_session and self._sampler:
                if self._sampler.save_snapshot_map(telemetry, self._debug_session.folder / "maps"):
                    saved_maps.add(digest)
                else:
                    self._debug_event("map_save_failed", map_image_sha256=digest)
            self._debug_event(
                "post_frame_captured",
                requested_delay_ms=int(delay_ms),
                actual_elapsed_ms=self._debug_elapsed_ms((sample.start + sample.end) / 2),
                telemetry=telemetry,
                shape=list(frame.shape),
                candidates=[asdict(item) for item in candidates],
            )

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
        try:
            self._debug_session.finalize(status, message, **details)
        except Exception as exc:
            self._disable_debug_session(exc)

    def _disable_debug_session(self, error: Exception) -> None:
        folder = self._debug_session.folder if self._debug_session else "未知目录"
        self._debug_session = None
        self._log(f"调试记录写入失败: {error}（会话目录: {folder}）")

    def _start_debug_session(
        self,
        live: AppConfig,
        trigger_monotonic: float,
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
            if self._baseline_captured_at is not None:
                baseline_age_ms = round((monotonic() - self._baseline_captured_at) * 1000, 2)
            session = DebugSession(
                {
                    "live_config": live.to_dict(),
                    "saved_config": self.config.to_dict(),
                    "foreground": {"process": process_name, "title": window_title},
                    "runtime": {
                        "monitoring": self._monitoring,
                        "busy_before_trigger": self._busy,
                        "baseline_available": self._baseline is not None,
                        "baseline_shape": list(self._baseline.shape) if self._baseline is not None else None,
                        "baseline_age_ms": baseline_age_ms,
                    },
                    "screens": screens,
                    "algorithm": {
                        "yellow_hsv_lower": YELLOW_HSV_LOWER,
                        "yellow_hsv_upper": YELLOW_HSV_UPPER,
                        "marker_match_radius_px": MARKER_MATCH_RADIUS_PX,
                        "minimum_marker_score": MIN_MARKER_SCORE,
                        "capture_delays_ms": list(LIVE_POST_DELAYS_MS),
                        "finish_delay_ms": 430,
                    },
                },
                started_monotonic=trigger_monotonic,
            )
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
        sample = self._capture()
        if sample is None:
            self._fail("无法截取小地图")
            return
        frame = sample.rgb
        candidates = detect_marker_candidates(frame)
        if not candidates:
            self.window.show_preview(frame)
            self._fail("当前地图中未识别到黄色候选")
            return
        marker = candidates[0]
        telemetry = self._sampler.snapshot((sample.start + sample.end) / 2) if self._sampler else None
        result = self._calculate(frame, marker, telemetry)
        self.window.show_preview(frame)
        if result:
            self._show_result(result)

    def preview_overlay(self) -> None:
        if self.overlay_editor.editing:
            self.overlay_editor.finish_edit()
            return
        live = self.window.current_config()
        self.overlay_editor.begin_edit(
            "标记距离 480 m",
            live.screen_index,
            self.config.overlay_x_ratio,
            self.config.overlay_y_ratio,
            self.config.overlay_scale,
        )

    def calibrate_grid(self) -> None:
        sample = self._capture()
        if sample is None:
            self._fail("无法截取小地图")
            return
        dialog = GridCalibrationDialog(sample.rgb, self.window)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            spacing = dialog.spacing_px()
            self.window.grid_spacing.setValue(spacing)
            self._log(f"手动网格间距已设为 {spacing:.1f} px，请保存设置")

    def _fail(
        self,
        message: str,
        stage: str = "runtime",
        finalize_debug: bool = True,
    ) -> None:
        if self.overlay_editor.editing:
            self.overlay_editor.finish_edit()
        if finalize_debug and self._debug_session:
            self._debug_finalize("failed", message, failure_stage=stage)
        self.window.set_detection_status(message)
        self._log(message)
        live = self.window.current_config()
        self.overlay.show_message(
            message,
            live.screen_index,
            self.config.overlay_x_ratio,
            self.config.overlay_y_ratio,
            1600,
            self.config.overlay_scale,
        )

    def _log(self, message: str) -> None:
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.window.append_log(f"[{timestamp}] {message}")
