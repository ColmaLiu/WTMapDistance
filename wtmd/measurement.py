"""HUD measurements shared by the live overlay and offline replay."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from math import isfinite

import numpy as np

from .detection import detect_grid_spacing, detect_marker_candidates, select_new_marker
from .models import AppConfig, MarkerCandidate
from .ocr import detect_scale_bar_length, read_scale_meters

LIVE_POST_DELAYS_MS = (120, 220, 350)


@dataclass
class FrameDetection:
    key: str
    candidates: list[MarkerCandidate]
    selected: MarkerCandidate | None


def best_marker_frame(observations: Iterable[FrameDetection]) -> FrameDetection | None:
    return max((item for item in observations if item.selected is not None),
               key=lambda item: item.selected.score, default=None)


def select_marker_frame(
    baseline: np.ndarray, frames: Iterable[tuple[str, np.ndarray]]
) -> tuple[list[MarkerCandidate], list[FrameDetection], FrameDetection | None]:
    before = detect_marker_candidates(baseline)
    observations = []
    for key, frame in frames:
        if frame.shape != baseline.shape:
            raise ValueError("按键前后的小地图尺寸不一致")
        candidates = detect_marker_candidates(frame)
        marker = select_new_marker(before, candidates)
        item = FrameDetection(key, candidates, marker)
        observations.append(item)
    return before, observations, best_marker_frame(observations)


@dataclass
class ScaleReading:
    meters_per_pixel: float | None = None
    source: str = ""
    ocr_meters: float | None = None
    ocr_text: str = ""
    bar_px: float | None = None
    grid_px: float | None = None


def _positive(value: float | None) -> bool:
    return value is not None and isfinite(value) and value > 0


def inspect_scale(frame: np.ndarray, config: AppConfig) -> ScaleReading:
    """Pair a bar label with a bar length, or meters/grid with pixels/grid."""
    reading = ScaleReading()
    if not (config.force_manual_scale or config.force_manual_grid):
        reading.ocr_meters, reading.ocr_text = read_scale_meters(frame)
        reading.bar_px = detect_scale_bar_length(frame)
        if _positive(reading.ocr_meters) and _positive(reading.bar_px):
            reading.meters_per_pixel = reading.ocr_meters / reading.bar_px
            reading.source = f"OCR {reading.ocr_text!r} / 比例尺横线 {reading.bar_px:g} px"
        return reading

    if config.force_manual_grid:
        reading.grid_px = config.manual_grid_px
        grid_source = "手动网格"
    else:
        reading.grid_px = detect_grid_spacing(frame)
        grid_source = "画面网格"
    if _positive(config.manual_scale_m) and _positive(reading.grid_px):
        reading.meters_per_pixel = config.manual_scale_m / reading.grid_px
        reading.source = f"每格 {config.manual_scale_m:g} m / {grid_source} {reading.grid_px:g} px"
    return reading
