from __future__ import annotations

from dataclasses import asdict, dataclass
from math import hypot
from typing import Any

import numpy as np


@dataclass(slots=True)
class Sample:
    """One RGB frame with monotonic capture times and matching game telemetry."""

    start: float
    end: float
    rgb: np.ndarray
    telemetry: dict | None = None


@dataclass(slots=True)
class AppConfig:
    screen_index: int = 0
    hotkey: str = "<ctrl>+v"
    overlay_x_ratio: float = 0.5
    overlay_y_ratio: float = 0.43
    overlay_scale: float = 1.0
    overlay_duration_ms: int = 2500
    debug_enabled: bool = False
    restrict_to_game: bool = True
    capture_method: str = "dxgi"

    def __post_init__(self) -> None:
        if self.capture_method not in ("dxgi", "wgc"):
            self.capture_method = "dxgi"

    @property
    def game_only(self) -> bool:
        return self.capture_method == "dxgi" or self.restrict_to_game

    @property
    def capture_settings(self) -> tuple:
        return self.screen_index, self.capture_method, self.restrict_to_game

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "AppConfig":
        if data is not None and not isinstance(data, dict):
            raise ValueError("配置必须是对象")
        values = data or {}
        return cls(
            screen_index=int(values.get("screen_index", 0)),
            hotkey=str(values.get("hotkey", "<ctrl>+v")),
            overlay_x_ratio=float(values.get("overlay_x_ratio", 0.5)),
            overlay_y_ratio=float(values.get("overlay_y_ratio", 0.43)),
            overlay_scale=float(values.get("overlay_scale", 1.0)),
            overlay_duration_ms=int(values.get("overlay_duration_ms", 2500)),
            debug_enabled=bool(values.get("debug_enabled", False)),
            restrict_to_game=bool(values.get("restrict_to_game", True)),
            capture_method=values.get("capture_method", "dxgi" if values.get("restrict_to_game", True) else "wgc"),
        )


@dataclass(frozen=True, slots=True)
class MarkerCandidate:
    x: float
    y: float
    width: int
    height: int
    area: float
    score: float


@dataclass(frozen=True, slots=True)
class DistanceResult:
    distance_m: float
    source: str
    player_xy: tuple[float, float]
    marker_xy: tuple[float, float]


def distance_from_normalized(
    player_xy: tuple[float, float],
    marker_xy: tuple[float, float],
    map_width_m: float,
    map_height_m: float,
) -> float:
    dx = (marker_xy[0] - player_xy[0]) * map_width_m
    dy = (marker_xy[1] - player_xy[1]) * map_height_m
    return hypot(dx, dy)


def distance_from_pixels(
    player_xy: tuple[float, float],
    marker_xy: tuple[float, float],
    meters_per_pixel: float,
) -> float:
    return hypot(marker_xy[0] - player_xy[0], marker_xy[1] - player_xy[1]) * meters_per_pixel


def distance_display_parts(distance_m: float) -> tuple[str, str]:
    if distance_m < 1000:
        return str(round(distance_m)), "m"
    return f"{distance_m / 1000.0:.2f}", "km"


def format_distance(distance_m: float) -> str:
    value, unit = distance_display_parts(distance_m)
    return f"标记距离 {value} {unit}"
