"""HUD measurements shared by the live overlay and offline replay."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass
from math import hypot, sqrt

import numpy as np

from .detection import MARKER_MATCH_RADIUS_PX, detect_marker_candidates, select_new_marker
from .game_map import ground_vehicle_candidate
from .map_registration import MapRegistrar
from .models import MarkerCandidate

LIVE_POST_DELAYS_MS = (120, 220, 350, 550)
LIVE_POST_DEADLINE_MS = LIVE_POST_DELAYS_MS[-1] + 80


@dataclass
class FrameDetection:
    key: str
    candidates: list[MarkerCandidate]
    selected: MarkerCandidate | None


def best_marker_frame(observations: Iterable[FrameDetection]) -> FrameDetection | None:
    return max((item for item in observations if item.selected is not None),
               key=lambda item: item.selected.score, default=None)


def confirmed_marker_pair(before: list[MarkerCandidate], observations: Iterable[FrameDetection],
                          previous: FrameDetection, current: FrameDetection) -> bool:
    """Two consecutive detections agree and no eligible candidate seen so far competes."""
    marker = current.selected
    if previous.selected is None or marker is None:
        return False
    for frame in observations:
        for candidate in frame.candidates:
            if (hypot(marker.x - candidate.x, marker.y - candidate.y) > MARKER_MATCH_RADIUS_PX
                    and select_new_marker(before, [candidate]) is not None):
                return False
    return True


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
    meters_per_pixel_xy: tuple[float, float] | None = None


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

_ENDPOINT_NAMES = {
    "/map_info.json": "8111 地图信息接口",
    "/map_obj.json": "8111 对象接口",
    "/map.img": "8111 底图接口",
}


def _request_problem(problem, details, default_source):
    if not isinstance(problem, str) or problem not in _REQUEST_PROBLEMS:
        return None
    endpoint = details.get("endpoint") if isinstance(details, dict) else None
    source = _ENDPOINT_NAMES.get(endpoint, default_source) if isinstance(endpoint, str) else default_source
    return source + _REQUEST_PROBLEMS[problem]


def map_unavailable_message(telemetry: dict | None) -> str:
    """Explain why the frame has no usable 8111 basemap."""
    telemetry = telemetry if isinstance(telemetry, dict) else {}
    status = telemetry.get("status")
    if status not in ("ok", "no_player"):
        if isinstance(status, str) and status in _SAMPLE_PROBLEMS:
            return _SAMPLE_PROBLEMS[status]
        if status == "stale":
            return "当前帧的 8111 地图数据已过期"
        return _request_problem(status, telemetry.get("request_diagnostics"), "8111 接口") or "当前帧缺少 8111 地图数据"
    image_status = telemetry.get("map_image_status")
    failure = _request_problem(image_status, telemetry.get("map_image_request"), "8111 底图接口")
    if failure:
        return failure
    if image_status == "pending":
        return "正在等待 8111 地图底图"
    if isinstance(image_status, str) and image_status in _SAMPLE_PROBLEMS:
        return _SAMPLE_PROBLEMS[image_status]
    if image_status in ("unsupported_image", "invalid_image"):
        return "8111 返回的底图无法解码"
    if image_status in ("cache_error", "cache_limit"):
        return "无法缓存 8111 地图底图"
    return "当前帧缺少可校验的 8111 地图底图"


def _project_player(telemetry, fit):
    """Return the frame-matched Player position or the reason it cannot be projected."""
    status = telemetry.get("status")
    problem = telemetry.get("player_status") if status == "no_player" else status
    failure = _request_problem(problem, telemetry.get("request_diagnostics"),
                               "8111 对象接口" if status == "no_player" else "8111 接口")
    if failure:
        return None, problem, failure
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
        if isinstance(image_status, str) and image_status != "ok":
            code = "map_image_pending" if image_status == "pending" else "map_image_unavailable"
            return None, code, "已取得本人坐标，" + map_unavailable_message(telemetry)
        return None, "map_unregistered", "无法将 8111 本人坐标对齐到当前小地图"
    return fit.project(normalized), None, None


_AIR_GROUND_PROBLEMS = {
    "no_candidate": "当前帧缺少本人地面载具候选",
    "ambiguous_candidates": "当前帧有多个本人地面载具候选",
    "no_ground_anchor": "缺少最近确认的地面载具位置，请切回地面载具后再试",
    "discontinuous": "地面载具候选位置与上一确认位置不连续",
}


def _airborne_ground_player(telemetry, fit):
    status = telemetry.get("ground_vehicle_status")
    if status != "confirmed_candidate":
        detail = _AIR_GROUND_PROBLEMS.get(status) if isinstance(status, str) else None
        return None, "air_vehicle", detail or "飞行视角下未确认本人地面载具位置"
    xy = _pair(telemetry.get("ground_vehicle_xy"))
    candidates = telemetry.get("ground_vehicle_candidates")
    if xy is not None and isinstance(candidates, list) and len(candidates) == 1:
        candidate = ground_vehicle_candidate(candidates[0])
        if candidate is not None and (candidate["x"], candidate["y"]) == xy:
            return fit.project(xy), "ground_candidate_8111", "8111 已确认的本人地面载具（飞行视角）"
    return None, "air_vehicle", "本帧候选与已确认坐标不一致，未确认本人地面载具位置"


def _ground_player(telemetry, replay_vehicle_view, projection, fit):
    kind = telemetry.get("player_object_type")
    kind = kind.casefold() if isinstance(kind, str) else None
    if replay_vehicle_view == "air" and kind != "aircraft":
        return None, "air_vehicle", "飞行视角下未确认本人地面载具位置"
    if projection[0] is None:
        return projection
    if kind == "aircraft":
        return _airborne_ground_player(telemetry, fit)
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


def measure_marker(image: np.ndarray, marker: MarkerCandidate, *,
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
    player, player_status, player_message = _ground_player(telemetry, replay_vehicle_view, projection, fit)

    if axes is not None:
        scale = ScaleReading(meters_per_pixel=sqrt(axes[0] * axes[1]), source="8111 地图边界与底图配准",
                             meters_per_pixel_xy=axes)
    else:
        scale = ScaleReading()

    def distance_from(point):
        if point is None or axes is None:
            return None
        return hypot((marker.x - point[0]) * axes[0], (marker.y - point[1]) * axes[1])

    distance = distance_from(player)
    result = {
        "marker_xy": [marker.x, marker.y], "player_xy": player, "distance_m": distance,
        "player_source": player_message if player is not None else None,
        "player_status": player_status, "player_message": player_message,
        "source": f"{player_message} + {scale.source}" if distance is not None else "",
        "scale": asdict(scale), "registration": asdict(fit) if fit else None,
        "telemetry_age_ms": age if usable else None,
    }
    kind = telemetry.get("player_object_type")
    if replay_vehicle_view is not None and (replay_vehicle_view == "air"
                                            or isinstance(kind, str) and kind.casefold() == "aircraft"):
        result["controlled_player_distance_m"] = distance_from(projection[0])
    return result
