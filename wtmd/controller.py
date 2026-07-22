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
    detect_grid_spacing,
    detect_marker_candidates,
    detect_player_arrow,
    select_new_marker,
    yellow_mask,
)
from .hotkey import HotkeyListener, hotkey_to_qt_sequence, validate_hotkey
from .main_window import GridCalibrationDialog, MainWindow
from .models import (
    AppConfig,
    DistanceResult,
    MarkerCandidate,
    distance_from_pixels,
    format_distance,
)
from .ocr import detect_scale_bar_length, isolate_scale_text, read_scale_meters
from .overlay import DistanceOverlay, OverlayEditor
from .platform_win import foreground_process, is_war_thunder_foreground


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
        self._busy = False
        self._post_frames: list[tuple[int, float, np.ndarray]] = []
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
        self.baseline_timer.start()
        self._log(f"已启动。监听 {hotkey_display}，按键会原样传递给游戏。")

    def shutdown(self) -> None:
        self.baseline_timer.stop()
        self.hotkey.stop()
        self.overlay.close()
        self.overlay_editor.close()

    def set_monitoring(self, active: bool) -> None:
        self._monitoring = active
        if active:
            self.hotkey.start()
            self.baseline_timer.start()
        else:
            self.hotkey.stop()
            self.baseline_timer.stop()
        self._log("监听已开启" if active else "监听已停止")

    def save_config(self, config: AppConfig) -> None:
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
        self._baseline = None
        self._log("设置已保存")

    def save_overlay_placement(self, x_ratio: float, y_ratio: float, scale: float) -> None:
        self.config.overlay_x_ratio = x_ratio
        self.config.overlay_y_ratio = y_ratio
        self.config.overlay_scale = scale
        self.store.save(self.config)
        self._log(
            f"提示位置已保存: ({x_ratio:.3f}, {y_ratio:.3f})，缩放 {scale:.2f}x"
        )

    def _capture(self) -> np.ndarray | None:
        live = self.window.current_config()
        return capture_map_roi(live.screen_index, live.map_roi)

    def _update_baseline(self) -> None:
        if self._busy or not self._monitoring:
            return
        live = self.window.current_config()
        if live.restrict_to_game and not is_war_thunder_foreground():
            return
        frame = self._capture()
        if frame is not None:
            self._baseline = frame
            self._baseline_captured_at = monotonic()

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
        if self._baseline is None:
            self._baseline = self._capture()
            self._baseline_captured_at = monotonic() if self._baseline is not None else None
            self._debug_event("baseline_captured_on_demand")
        if self._baseline is None:
            self._fail("无法截取小地图", stage="baseline_capture")
            self._debug_session = None
            return
        self._debug_baseline_age_ms = None
        if self._baseline_captured_at is not None:
            self._debug_baseline_age_ms = round((monotonic() - self._baseline_captured_at) * 1000, 2)
        self._busy = True
        self._post_frames.clear()
        self.window.set_detection_status("等待黄标出现")
        for delay in (120, 220, 350):
            QTimer.singleShot(delay, lambda delay_ms=delay: self._capture_post_frame(delay_ms))
        QTimer.singleShot(430, self._finish_hotkey_capture)

    def _capture_post_frame(self, requested_delay_ms: int) -> None:
        frame = self._capture()
        captured_at = monotonic()
        if frame is not None:
            self._post_frames.append((requested_delay_ms, captured_at, frame))
        elif self._debug_session:
            self._debug_event(
                "post_frame_capture_failed",
                requested_delay_ms=requested_delay_ms,
            )

    def _finish_hotkey_capture(self) -> None:
        try:
            self._persist_debug_frames()
            if not self._post_frames or self._baseline is None:
                self._fail("黄标出现后截图失败", stage="post_capture")
                return
            before_candidates = detect_marker_candidates(self._baseline)
            choices: list[tuple[MarkerCandidate, np.ndarray, int, list[MarkerCandidate]]] = []
            for delay_ms, _, frame in self._post_frames:
                after_candidates = detect_marker_candidates(frame)
                candidate = select_new_marker(before_candidates, after_candidates)
                if self._debug_session:
                    comparisons = self._candidate_comparisons(before_candidates, after_candidates)
                    self._debug_event(
                        "candidate_comparison",
                        requested_delay_ms=delay_ms,
                        before_candidates=[asdict(item) for item in before_candidates],
                        after_candidates=[asdict(item) for item in after_candidates],
                        comparisons=comparisons,
                        selected=asdict(candidate) if candidate else None,
                    )
                if candidate:
                    choices.append((candidate, frame, delay_ms, after_candidates))
            if not choices:
                self._fail("未找到新增或移动的黄色感叹号", stage="candidate_selection")
                return
            marker, frame, delay_ms, after_candidates = max(choices, key=lambda item: item[0].score)
            if self._debug_session:
                self._debug_event(
                    "marker_selected",
                    requested_delay_ms=delay_ms,
                    marker=asdict(marker),
                    choice_count=len(choices),
                )
            result = self._calculate(frame, marker)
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
                self._baseline = self._post_frames[-1][2]
                self._baseline_captured_at = self._post_frames[-1][1]
            self._post_frames.clear()
            self._busy = False
            self._debug_session = None
            self._debug_baseline_age_ms = None

    def _calculate(self, frame: np.ndarray, marker: MarkerCandidate) -> DistanceResult | None:
        visual_player = detect_player_arrow(
            self._baseline if self._baseline is not None else frame,
            marker,
        )
        if visual_player is None:
            self._debug_event(
                "player_resolution_failed",
                visual_player=None,
                marker=asdict(marker),
            )
            self._fail("画面中未识别到玩家箭头", stage="player_resolution")
            return None
        player_px = visual_player
        player_source = "视觉玩家位置"

        if self._debug_session:
            self._debug_event(
                "player_resolved",
                visual_player_px=visual_player,
                selected_player_px=player_px,
                source=player_source,
                frame_size={"width": frame.shape[1], "height": frame.shape[0]},
            )

        meters_per_pixel, source = self._resolve_pixel_scale(frame)
        if meters_per_pixel is None:
            self._fail(
                "无法确定地图比例尺，请手动填写比例尺和网格间距",
                stage="scale_resolution",
            )
            return None
        distance = distance_from_pixels(player_px, (marker.x, marker.y), meters_per_pixel)
        if self._debug_session:
            self._debug_event(
                "distance_calculated",
                player_px=player_px,
                marker_px=(marker.x, marker.y),
                pixel_distance=hypot(marker.x - player_px[0], marker.y - player_px[1]),
                meters_per_pixel=meters_per_pixel,
                distance_m=distance,
                source=f"{player_source} + {source}",
            )
        return DistanceResult(distance, f"{player_source} + {source}", player_px, (marker.x, marker.y))

    def _resolve_pixel_scale(self, frame: np.ndarray) -> tuple[float | None, str]:
        live = self.window.current_config()
        grid_px = None if live.force_manual_grid else detect_grid_spacing(frame)
        scale_bar_px = None if live.force_manual_grid else detect_scale_bar_length(frame)
        if live.force_manual_scale:
            scale_m, ocr_text = None, "强制使用手动比例尺"
        else:
            scale_m, ocr_text = read_scale_meters(frame)
        if self._debug_session:
            if not live.force_manual_scale:
                self._debug_save_image("ocr-input", isolate_scale_text(frame))
            self._debug_event(
                "scale_measurements",
                ocr_text=ocr_text,
                ocr_scale_m=scale_m,
                scale_bar_px=scale_bar_px,
                grid_px=grid_px,
                manual_scale_m=live.manual_scale_m,
                manual_grid_px=live.manual_grid_px,
                force_manual_scale=live.force_manual_scale,
                force_manual_grid=live.force_manual_grid,
            )

        if live.force_manual_scale or live.force_manual_grid:
            if live.force_manual_scale:
                selected_scale_m = live.manual_scale_m
                scale_source = "强制手动比例尺"
            elif scale_m:
                selected_scale_m = scale_m
                scale_source = f"OCR {ocr_text!r}"
            else:
                selected_scale_m = live.manual_scale_m
                scale_source = "回退手动比例尺"

            if live.force_manual_grid:
                selected_grid_px = live.manual_grid_px
                grid_source = "强制手动网格"
            elif scale_bar_px:
                selected_grid_px = scale_bar_px
                grid_source = "比例尺横线"
            elif grid_px:
                selected_grid_px = grid_px
                grid_source = "画面网格"
            else:
                selected_grid_px = live.manual_grid_px
                grid_source = "回退手动网格"

            self.window.scale_status.setText(
                f"{scale_source}: {selected_scale_m:g} m / {grid_source}: {selected_grid_px:g} px"
            )
            return selected_scale_m / selected_grid_px, f"{scale_source} + {grid_source}"

        if scale_m and scale_bar_px:
            self.window.scale_status.setText(f"自动 OCR: {scale_m:g} m / {scale_bar_px:g} px")
            return scale_m / scale_bar_px, f"OCR {ocr_text!r} + 比例尺横线"
        if scale_m and grid_px:
            self.window.scale_status.setText(f"自动 OCR: {scale_m:g} m / 网格 {grid_px:g} px")
            return scale_m / grid_px, f"OCR {ocr_text!r} + 画面网格"
        if live.manual_scale_m > 0 and live.manual_grid_px > 0:
            self.window.scale_status.setText(
                f"手动: {live.manual_scale_m:g} m / {live.manual_grid_px:g} px"
            )
            return live.manual_scale_m / live.manual_grid_px, "手动比例尺"
        return None, ""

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
        for delay_ms, captured_at, frame in self._post_frames:
            key = f"after-{delay_ms}ms"
            candidates = detect_marker_candidates(frame)
            self._debug_save_rgb(key, frame)
            self._debug_save_image(f"{key}-mask", yellow_mask(frame))
            self._debug_save_image(
                f"{key}-annotated",
                annotate_detection(frame, candidates, None, None),
            )
            self._debug_event(
                "post_frame_captured",
                requested_delay_ms=delay_ms,
                actual_elapsed_ms=self._debug_elapsed_ms(captured_at),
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
                        "capture_delays_ms": [120, 220, 350],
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
        frame = self._capture()
        if frame is None:
            self._fail("无法截取小地图")
            return
        candidates = detect_marker_candidates(frame)
        if not candidates:
            self.window.show_preview(frame)
            self._fail("当前地图中未识别到黄色候选")
            return
        marker = candidates[0]
        result = self._calculate(frame, marker)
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
        frame = self._capture()
        if frame is None:
            self._fail("无法截取小地图")
            return
        dialog = GridCalibrationDialog(frame, self.window)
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
