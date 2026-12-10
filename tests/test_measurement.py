import numpy as np
import pytest

from wtmd import measurement as m
from wtmd.map_registration import MapRegistration
from wtmd.models import MarkerCandidate

frame = np.zeros((100, 100, 3), np.uint8)


def test_without_telemetry_reports_no_scale():
    marker = MarkerCandidate(50, 60, 20, 20, 200, 4)
    result = m.measure_marker(frame, marker)
    assert result["distance_m"] is None
    assert result["scale"]["meters_per_pixel"] is None


def test_marker_choice_uses_first_frame_on_ties(monkeypatch):
    marker = MarkerCandidate(20, 20, 20, 20, 200, 4)
    replies = iter([[], [marker], [marker]])
    monkeypatch.setattr(m, "detect_marker_candidates", lambda frame: next(replies))
    before, observations, best = m.select_marker_frame(frame, [("120", frame), ("220", frame)])
    assert not before and best is observations[0] and best.key == "120"


def test_mismatching_frame_geometry_is_rejected():
    with pytest.raises(ValueError):
        m.select_marker_frame(frame, [("120", frame[:-1])])


@pytest.fixture
def map_sample():
    return {"status": "ok", "age_ms": 150, "player_xy": [0.5, 0.25], "map_image_sha256": "a" * 64,
            "player_object_type": "ground_model",
            "map": {"map_min": [-300, -100], "map_max": [200, 300], "grid_steps": [100, 100]}}


def test_map_pose_and_scale_follow_the_registered_axes(monkeypatch, map_sample):
    fit = MapRegistration((20, 10), (100, 200), 24, 0.25)
    monkeypatch.setattr(m.MapRegistrar, "register", lambda *args: fit)
    marker = MarkerCandidate(82, 100, 20, 20, 200, 4)
    result = m.measure_marker(frame, marker, telemetry=map_sample, map_rgb=frame)
    assert result["player_xy"] == (70, 60)
    assert result["scale"]["meters_per_pixel_xy"] == (5, 2)
    assert result["distance_m"] == pytest.approx(100)


@pytest.fixture
def drone_sample(map_sample, monkeypatch):
    fit = MapRegistration((20, 10), (100, 200), 24, 0.25)
    monkeypatch.setattr(m.MapRegistrar, "register", lambda *args: fit)
    map_sample.update(player_object_type="aircraft", ground_vehicle_status="confirmed_candidate",
                      ground_vehicle_xy=[0.62, 0.4], ground_vehicle_candidates=[
                          {"type": "ground_model", "icon": "IFV", "color": "#fac81e", "x": 0.62, "y": 0.4}])
    return map_sample


def test_airborne_measurement_uses_the_current_ground_origin(drone_sample):
    marker = MarkerCandidate(82, 100, 20, 20, 200, 4)
    result = m.measure_marker(frame, marker, telemetry=drone_sample, map_rgb=frame)
    assert result["player_status"] == "ground_candidate_8111"
    assert result["player_xy"] == (82, 90) and result["distance_m"] == pytest.approx(20)
    assert "controlled_player_distance_m" not in result


@pytest.mark.parametrize("changes,hint", [
    ({"ground_vehicle_status": "no_candidate"}, "缺少本人地面载具候选"),
    ({"ground_vehicle_status": "ambiguous_candidates"}, "多个"),
    ({"ground_vehicle_status": "no_ground_anchor"}, "切回地面载具"),
    ({"ground_vehicle_status": "discontinuous"}, "不连续"),
    ({"ground_vehicle_candidates": []}, "不一致"),
    ({"ground_vehicle_xy": [.5, .25]}, "不一致"),
    ({"age_ms": 651}, "已过期"),
])
def test_unconfirmed_airborne_measurement_returns_a_hint_without_distance(drone_sample, changes, hint):
    drone_sample.update(changes)
    result = m.measure_marker(frame, MarkerCandidate(82, 100, 20, 20, 200, 4),
                              telemetry=drone_sample, map_rgb=frame)
    assert result["player_xy"] is None and result["distance_m"] is None
    assert hint in result["player_message"]


@pytest.mark.parametrize("sample,reason,message", [
    ({"status": "connection_error", "age_ms": 118}, "connection_error", "8111 接口连接失败"),
    ({"status": "no_player", "player_status": "connection_error", "request_ms": 0},
     "connection_error", "对象接口连接失败"),
    ({"status": "timeout", "request_diagnostics": {"endpoint": "/map_info.json"}},
     "timeout", "地图信息接口请求超时"),
    ({"status": "no_player", "player_status": "empty_body"}, "empty_body", "空响应"),
    ({"status": "no_player", "player_status": "whitespace_body"}, "whitespace_body", "空白字符"),
    ({"status": "no_player", "player_status": "json_null"}, "json_null", "JSON null"),
    ({"status": "no_player", "player_status": "bad_json"}, "bad_json", "解析为 JSON"),
    ({"status": "no_active_map"}, "no_active_map", "活动地图"),
    ({"status": "transport_unavailable"}, "transport_unavailable", "本地读取组件不可用"),
    ({"status": "no_player"}, "no_player", "唯一本人坐标"),
])
def test_telemetry_failure_is_distinct_from_an_empty_player_list(sample, reason, message):
    marker = MarkerCandidate(50, 60, 20, 20, 200, 4)
    result = m.measure_marker(frame, marker, telemetry=sample)
    assert result["player_status"] == reason and message in result["player_message"]
    assert result["player_xy"] is None and result["distance_m"] is None


def test_valid_position_without_basemap_explains_image_failure(map_sample):
    marker = MarkerCandidate(50, 60, 20, 20, 200, 4)
    map_sample["map_image_status"] = "timeout"
    result = m.measure_marker(frame, marker, telemetry=map_sample)
    assert result["player_status"] == "map_image_unavailable"
    assert "底图接口请求超时" in result["player_message"]
    assert result["player_xy"] is None and result["distance_m"] is None


def test_older_pose_is_unavailable_even_with_registered_scale(monkeypatch, map_sample):
    fit = MapRegistration((20, 10), (100, 200), 24, 0.25)
    monkeypatch.setattr(m.MapRegistrar, "register", lambda *args: fit)
    marker = MarkerCandidate(50, 60, 20, 20, 200, 4)
    map_sample["age_ms"] = 800
    result = m.measure_marker(frame, marker, telemetry=map_sample, map_rgb=frame)
    assert result["player_xy"] is None and result["player_status"] == "stale_player"
    assert result["scale"]["meters_per_pixel_xy"] == (5, 2)
    assert result["distance_m"] is None


def test_visible_grid_without_basemap_registration_cannot_set_the_scale(map_sample):
    visible_grid = frame.copy()
    visible_grid[::25, :] = 220
    visible_grid[:, ::25] = 220
    marker = MarkerCandidate(50, 60, 20, 20, 200, 4)
    result = m.measure_marker(visible_grid, marker, telemetry=map_sample)
    assert result["scale"]["meters_per_pixel"] is None
    assert result["player_xy"] is None and result["distance_m"] is None


@pytest.mark.parametrize("sample,message", [
    ({"status": "pending"}, "等待 8111 地图数据"),
    ({"status": "no_active_map"}, "尚未报告活动地图"),
    ({"status": "transport_unavailable"}, "读取组件不可用"),
    ({"status": "stale"}, "地图数据已过期"),
    ({"status": "connection_error", "request_diagnostics": {"endpoint": "/map_info.json"}}, "地图信息接口连接失败"),
    ({"status": "no_player", "player_status": "connection_error", "map_image_status": "pending"}, "等待 8111 地图底图"),
    ({"status": "ok", "map_image_status": "timeout"}, "底图接口请求超时"),
    ({"status": "ok", "map_image_status": "timeout",
      "map_image_request": {"endpoint": "/map_info.json"}}, "地图信息接口请求超时"),
    ({"status": "ok", "map_image_status": "invalid_image"}, "底图无法解码"),
    (None, "缺少 8111 地图数据"),
])
def test_missing_basemap_message_reports_failing_endpoint(sample, message):
    assert message in m.map_unavailable_message(sample)


@pytest.mark.parametrize("kind,view,status,available", [
    ("ground_model", None, "ground_8111", True),
    ("aircraft", None, "air_vehicle", False),
    ("aircraft", "ground", "air_vehicle", False),
    ("ground_model", "air", "air_vehicle", False),
    ("other", None, "vehicle_type_unconfirmed", False),
    (None, "ground", "vehicle_type_unconfirmed", False),
    ("missing", None, "vehicle_type_unconfirmed", False),
    ("missing", "ground", "ground_annotated", True),
    ("missing", "unknown", "unverified_recording", True),
    ("missing", "air", "air_vehicle", False),
])
def test_ground_position_requires_same_frame_8111_identity(monkeypatch, map_sample, kind, view, status, available):
    map_sample["map"]["hud_type"] = 1
    if kind == "missing":
        del map_sample["player_object_type"]
    else:
        map_sample["player_object_type"] = kind
    fit = MapRegistration((20, 10), (100, 200), 24, 0.25)
    monkeypatch.setattr(m.MapRegistrar, "register", lambda *args: fit)
    marker = MarkerCandidate(82, 100, 20, 20, 200, 4)
    result = m.measure_marker(frame, marker, telemetry=map_sample, map_rgb=frame,
                              replay_vehicle_view=view)
    assert result["player_status"] == status
    assert (result["player_xy"] is not None) == available
    assert (result["distance_m"] is not None) == available
    if status == "air_vehicle" and view is not None:
        assert result["controlled_player_distance_m"] == pytest.approx(100)
        map_sample["age_ms"] = 700
        stale = m.measure_marker(frame, marker, telemetry=map_sample, map_rgb=frame,
                                 replay_vehicle_view=view)
        assert stale["controlled_player_distance_m"] is None
    else:
        assert "controlled_player_distance_m" not in result
