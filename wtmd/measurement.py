"""HUD measurements shared by the live overlay and offline replay."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass
from math import hypot, isfinite, sqrt

import numpy as np

from .detection import detect_grid_spacing, detect_marker_candidates, detect_player_arrow, detect_regular_grid, select_new_marker
from .map_registration import MapRegistrar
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
    meters_per_pixel_xy: tuple[float, float] | None = None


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


def _pair(value):
    if isinstance(value, (tuple, list)) and len(value) == 2:
        if all(type(v) in (float, int) and abs(v) < 1e12 for v in value):
            return tuple(value)
    return None


def _registered_geometry(image, telemetry, map_rgb, registrar):
    info = telemetry["map"]
    lo, hi = _pair(info.get("map_min")), _pair(info.get("map_max"))
    key = telemetry.get("map_image_sha256")
    if not lo or not hi or not isinstance(key, str) or map_rgb is None:
        return None, None
    span = (hi[0] - lo[0], hi[1] - lo[1])
    if min(span) <= 0:
        return None, None
    fit = (registrar or MapRegistrar()).register(image, map_rgb, key)
    return (fit, fit.meters_per_pixel(span)) if fit else (None, None)


def measure_marker(image: np.ndarray, marker: MarkerCandidate, config: AppConfig, *,
                   telemetry=None, map_rgb=None, registration_cache: MapRegistrar | None = None) -> dict:
    """Measure a War Thunder HUD marker using only the selected frame and its map sample."""
    telemetry = telemetry if isinstance(telemetry, dict) else {}
    age = telemetry.get("age_ms")
    map_info = telemetry.get("map")
    usable = (telemetry.get("status") in ("ok", "no_player") and isinstance(map_info, dict)
              and type(age) in (float, int) and 0 <= age <= 1500)
    fit, axes = _registered_geometry(image, telemetry, map_rgb, registration_cache) if usable else (None, None)

    player = None
    player_source = "画面玩家箭头"
    normalized = _pair(telemetry.get("player_xy"))
    # A map is static, but a player's position can change appreciably during
    # a missed poll. Use an older observation only for its map geometry.
    if fit and telemetry.get("status") == "ok" and age <= 650 and normalized is not None:
        if all(0 <= v <= 1 for v in normalized):
            player = fit.project(normalized)
            player_source = "8111 本人位置"
    if player is None:
        player = detect_player_arrow(image, marker)

    manual = config.force_manual_grid or config.force_manual_scale
    scale_source = "8111 地图边界与底图配准"
    if usable and axes is None and not manual:
        step = _pair(map_info.get("grid_steps"))
        pitch = detect_regular_grid(image) if step and min(step) > 0 else None
        if pitch:
            mx, my = step[0] / pitch[0], step[1] / pitch[1]
            # Ground-map pixels are square. Reject mismatched grid subdivisions.
            if abs(mx - my) <= 0.05 * max(mx, my):
                axes = mx, my
                scale_source = "8111 每格米数与画面网格"
    if axes is not None and not manual:
        scale = ScaleReading(meters_per_pixel=sqrt(axes[0] * axes[1]), source=scale_source,
                             meters_per_pixel_xy=axes)
    else:
        scale = inspect_scale(image, config)
        axes = (scale.meters_per_pixel,) * 2 if scale.meters_per_pixel is not None else None
        scale.meters_per_pixel_xy = axes

    distance = None
    if player is not None and axes is not None:
        distance = hypot((marker.x - player[0]) * axes[0], (marker.y - player[1]) * axes[1])
    return {
        "marker_xy": [marker.x, marker.y], "player_xy": player, "distance_m": distance,
        "player_source": player_source if player is not None else None,
        "source": f"{player_source} + {scale.source}" if distance is not None else "",
        "scale": asdict(scale), "registration": asdict(fit) if fit else None,
        "telemetry_age_ms": age if usable else None,
    }
