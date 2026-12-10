"""HUD measurements shared by the live overlay and offline replay."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass
from math import hypot, isfinite, sqrt

import numpy as np

from .detection import detect_grid_spacing, detect_marker_candidates, detect_regular_grid, select_new_marker
from .map_registration import MapRegistrar
from .models import AppConfig, MarkerCandidate

LIVE_POST_DELAYS_MS = (120, 220, 350, 550)
LIVE_FINISH_DELAY_MS = LIVE_POST_DELAYS_MS[-1] + 80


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
    grid_px: float | None = None
    meters_per_pixel_xy: tuple[float, float] | None = None


def _positive(value: float | None) -> bool:
    return value is not None and isfinite(value) and value > 0


def inspect_scale(frame: np.ndarray, config: AppConfig) -> ScaleReading:
    """Return the grid scale when the user has enabled manual calibration."""
    reading = ScaleReading()
    if not (config.force_manual_scale or config.force_manual_grid):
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


_REQUEST_PROBLEMS = {
    "connection_error": "连接失败",
    "timeout": "请求超时",
    "http_error": "返回 HTTP 错误",
    "incomplete": "响应未接收完整",
    "oversized": "响应超过大小限制",
    "empty_body": "返回了空响应",
    "whitespace_body": "仅返回空白字符",
    "json_null": "返回了 JSON null",
    "bad_json": "返回的数据无法解析为 JSON",
    "bad_objects": "返回的对象列表格式异常",
}
_SAMPLE_PROBLEMS = {
    "transport_unavailable": "8111 本地读取组件不可用",
    "pending": "正在等待 8111 地图数据",
    "no_active_map": "8111 尚未报告活动地图",
    "map_changed": "8111 地图已切换，正在等待当前地图的坐标",
    "invalid_geometry": "8111 返回的地图边界无效",
    "objects_unavailable": "8111 对象列表当前不可用",
}


def _project_player(telemetry, fit):
    """Return the frame-matched Player position or the reason it cannot be projected."""
    status = telemetry.get("status")
    problem = telemetry.get("player_status") if status == "no_player" else status
    if isinstance(problem, str) and problem in _REQUEST_PROBLEMS:
        details = telemetry.get("request_diagnostics")
        endpoint = details.get("endpoint") if isinstance(details, dict) else None
        if endpoint == "/map_obj.json" or status == "no_player":
            source = "8111 对象接口"
        elif endpoint == "/map_info.json":
            source = "8111 地图信息接口"
        else:
            source = "8111 接口"
        return None, problem, f"{source}{_REQUEST_PROBLEMS[problem]}"
    if status == "stale":
        return None, "stale_player", "8111 本人坐标已过期"
    if isinstance(problem, str) and problem in _SAMPLE_PROBLEMS:
        return None, problem, _SAMPLE_PROBLEMS[problem]
    if status == "no_player":
        if problem:
            return None, "objects_unavailable", "8111 对象接口请求失败"
        return None, "no_player", "8111 对象列表中没有可用的唯一本人坐标"
    if status != "ok":
        return None, "telemetry_unavailable", "当前帧缺少可用的 8111 数据"
    normalized = _pair(telemetry.get("player_xy"))
    if normalized is None or not all(0 <= v <= 1 for v in normalized):
        return None, "invalid_player", "8111 返回的本人坐标无效"
    age = telemetry.get("age_ms")
    if type(age) not in (float, int) or not 0 <= age <= 650:
        return None, "stale_player", "8111 本人坐标已过期"
    if fit is None:
        image_status = telemetry.get("map_image_status")
        if isinstance(image_status, str) and image_status in _REQUEST_PROBLEMS:
            return None, "map_image_unavailable", f"已取得 8111 本人坐标，底图接口{_REQUEST_PROBLEMS[image_status]}"
        if image_status == "pending":
            return None, "map_image_pending", "已取得 8111 本人坐标，正在等待底图"
        return None, "map_unregistered", "无法将 8111 本人坐标对齐到当前小地图"
    return fit.project(normalized), None, None


def _ground_player(telemetry, replay_vehicle_view, projection):
    kind = telemetry.get("player_object_type")
    kind = kind.casefold() if isinstance(kind, str) else None
    if replay_vehicle_view == "air" or kind == "aircraft":
        return None, "air_vehicle", "当前为飞行载具，地面载具位置不可用"
    if projection[0] is None:
        return projection
    if kind == "ground_model":
        status, message = "ground_8111", "8111 地面载具位置"
    elif replay_vehicle_view and "player_object_type" not in telemetry:
        # Historical recordings kept only the local object's position. A
        # replay annotation describes the viewpoint, never the coordinates.
        if replay_vehicle_view == "ground":
            status, message = "ground_annotated", "8111 本人位置（人工确认地面视角）"
        else:
            status, message = "unverified_recording", "8111 本人位置（录像未确认地面载具身份）"
    else:
        return None, "vehicle_type_unconfirmed", "8111 未确认本人对象为地面载具"
    return projection[0], status, message


def measure_marker(image: np.ndarray, marker: MarkerCandidate, config: AppConfig, *,
                   telemetry=None, map_rgb=None, registration_cache: MapRegistrar | None = None,
                   replay_vehicle_view: str | None = None) -> dict:
    """Measure a War Thunder HUD marker using only the selected frame and its map sample."""
    telemetry = telemetry if isinstance(telemetry, dict) else {}
    age = telemetry.get("age_ms")
    map_info = telemetry.get("map")
    usable = (telemetry.get("status") in ("ok", "no_player") and isinstance(map_info, dict)
              and type(age) in (float, int) and 0 <= age <= 1500)
    fit, axes = _registered_geometry(image, telemetry, map_rgb, registration_cache) if usable else (None, None)

    if replay_vehicle_view not in (None, "unknown", "ground", "air"):
        raise ValueError("回放载具视角应为 ground、air 或 unknown")
    projection = _project_player(telemetry, fit)
    player, player_status, player_message = _ground_player(telemetry, replay_vehicle_view, projection)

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

    controlled_xy = projection[0]
    controlled_distance = None
    if controlled_xy is not None and axes is not None:
        controlled_distance = hypot((marker.x - controlled_xy[0]) * axes[0],
                                    (marker.y - controlled_xy[1]) * axes[1])
    distance = controlled_distance if player is not None else None
    result = {
        "marker_xy": [marker.x, marker.y], "player_xy": player, "distance_m": distance,
        "player_source": player_message if player is not None else None,
        "player_status": player_status, "player_message": player_message,
        "source": f"{player_message} + {scale.source}" if distance is not None else "",
        "scale": asdict(scale), "registration": asdict(fit) if fit else None,
        "telemetry_age_ms": age if usable else None,
    }
    if replay_vehicle_view is not None and player_status == "air_vehicle":
        result["controlled_player_distance_m"] = controlled_distance
    return result
