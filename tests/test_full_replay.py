import hashlib
import json

import cv2
import numpy as np
import pytest
from PIL import Image

from wtmd.game_map_check import _compare
from wtmd.map_registration import MapRegistration
from wtmd.replay import analyze_event


def _recording(tmp_path):
    run = tmp_path / "run"
    event = run / "event-000001"
    full = event / "full"
    full.mkdir(parents=True)
    maps = run / "maps"
    maps.mkdir()
    terrain = maps / "terrain.png"
    Image.new("RGB", (128, 128), "gray").save(terrain)
    digest = hashlib.sha256(terrain.read_bytes()).hexdigest()
    terrain.rename(maps / (digest + ".png"))
    telemetry = {"map_image_sha256": digest, "map_image_status": "ok", "status": "ok",
                 "map": {"map_min": [0, 0], "map_max": [480, 480]}, "age_ms": 12,
                 "player_xy": [.5, .5]}
    baseline = np.full((520, 640, 3), 96, np.uint8)
    baseline[55:380, 350:370] = 68
    # This earlier HUD element sits outside the detected map.
    cv2.circle(baseline, (40, 40), 14, (255, 220, 0), -1)
    post = baseline.copy()
    cv2.circle(post, (100 + 320, 20 + 240), 13, (255, 220, 0), -1)
    files, manifest = {}, {}
    for key, offset in (("baseline", -40), ("after-00", 119), ("after-01", 212),
                        ("after-02", 352), ("after-04", 551)):
        Image.fromarray(baseline if offset < 0 else post).save(full / (key + ".jpg"), quality=90)
        files[key] = {"offset_ms": offset, "telemetry": telemetry}
        manifest[key] = {"offset_ms": offset, "path": f"full/{key}.jpg"}
    trace = {"schema_version": 1, "session_kind": "recording", "status": "complete",
             "context": {"image_mode": "full", "config": "unused"}, "files": files, "full_frames": manifest}
    (event / "trace.json").write_text(json.dumps(trace), encoding="utf-8")
    (event / "labels.json").write_text("unreadable label", encoding="utf-8")
    return event


class _Locator:
    def __init__(self, pan=0):
        self.pan = pan
        self.calls = 0

    def locate(self, full, terrain, key):
        assert full.shape == (520, 640, 3) and terrain.shape == (128, 128, 3) and len(key) == 64
        first = self.calls == 0
        self.calls += 1
        self.registration = MapRegistration((100 if first else 100 + self.pan, 20), (480, 480), 30, .2)
        return (100 if first else 101, 20, 480, 480)


class _Registrar:
    def register(self, crop, terrain, key):
        assert crop.shape == (480, 480, 3)
        return MapRegistration((0, 0), (480, 480), 30, .2)


def test_full_frames_use_jpegs_verified_map_and_baseline_coordinates(tmp_path):
    folder = _recording(tmp_path)
    locator = _Locator()
    event = analyze_event(folder, full_frames=True, locator=locator, registration_cache=_Registrar())
    assert event["eligible"] and event["outcome"] == "unverified_distance" and event["selected_frame"] == "after-00"
    assert locator.calls == 5 and event["evaluation"] is None
    info = event["localization"]["after-00"]
    assert info["located_xywh"] == (101, 20, 480, 480) and info["crop_xywh"] == (100, 20, 480, 480)
    assert info["path"] == "full/after-00.jpg" and event["input_source"] == "full_client_jpeg"
    measurement = event["measurement"]
    assert measurement["player_client_xy"] == [340, 260]
    assert measurement["marker_client_xy"] == pytest.approx([420, 260], abs=1)
    assert measurement["distance_m"] == pytest.approx(80, abs=1)
    assert measurement["source"].count("8111") == 2
    assert measurement["player_status"] == "unverified_recording"


@pytest.mark.parametrize("case", ["stable", "missing_slot", "overlap", "competing_marker", "no_early_player"])
def test_live_freezes_only_a_confirmed_measurable_pair_before_a_higher_scoring_marker(tmp_path, case):
    folder = _recording(tmp_path)
    trace_path = folder / "trace.json"
    trace = json.loads(trace_path.read_text(encoding="utf-8"))
    with Image.open(folder / "full/baseline.jpg") as baseline:
        original = np.array(baseline)
    early_keys = {"after-00", "after-01"}
    if case == "missing_slot":
        early_keys = {"after-00", "after-02"}
        del trace["files"]["after-01"], trace["full_frames"]["after-01"]
    for key, entry in trace["files"].items():
        if not key.startswith("after-"):
            continue
        image = original.copy()
        early = key in early_keys
        center = (300, 180) if early else (440, 290)
        cv2.circle(image, center, 9 if early else 13, (255, 220, 0), -1)
        if case == "competing_marker" and key == "after-00":
            cv2.circle(image, (370, 240), 8, (255, 220, 0), -1)
        if case == "no_early_player" and early:
            entry["telemetry"]["player_xy"] = None
        entry["capture_ms"] = 110 if case == "overlap" and early else 0
        Image.fromarray(image).save(folder / "full" / (key + ".jpg"), quality=90)
    trace_path.write_text(json.dumps(trace), encoding="utf-8")

    def analyze(mode):
        return analyze_event(folder, mode, full_frames=True, locator=_Locator(),
                             registration_cache=_Registrar(), vehicle_view="ground")

    live, all_frames = analyze("live"), analyze("all")
    assert all_frames["measurement"]["marker_client_xy"] == pytest.approx((440, 290), abs=1)
    assert live["outcome"] == "measured"
    if case == "stable":
        assert live["confirmed_at_slot_ms"] == 220
        assert live["measurement"]["marker_client_xy"] == pytest.approx((300, 180), abs=1)
    else:
        assert live["confirmed_at_slot_ms"] is None
        assert live["selected_frame"] == all_frames["selected_frame"]


@pytest.mark.parametrize("view,outcome,status", [
    ("ground", "measured", "ground_annotated"), ("air", "no_ground_player", "air_vehicle"),
])
def test_recording_annotation_selects_ground_origin(tmp_path, view, outcome, status):
    folder = _recording(tmp_path)
    event = analyze_event(folder, full_frames=True, locator=_Locator(), registration_cache=_Registrar(),
                          vehicle_view=view)
    assert event["outcome"] == outcome and event["measurement"]["player_status"] == status
    assert event["measurement"]["marker_client_xy"] == pytest.approx([420, 260], abs=1)
    assert (event["measurement"]["distance_m"] is not None) == (view == "ground")
    if view == "air":
        assert event["measurement"]["controlled_player_distance_m"] == pytest.approx(80, abs=1)


def test_fixed_hud_with_panned_terrain_is_not_compared(tmp_path):
    event = analyze_event(_recording(tmp_path), full_frames=True, locator=_Locator(pan=15))
    assert event["localization"]["after-00"]["status"] == "map_view_changed"
    assert event["live_slots"] == {"120": None, "220": None, "350": None, "550": None}
    assert event["outcome"] == "no_post" and event["measurement"] is None and not event["eligible"]


def test_failed_live_slot_does_not_borrow_a_later_located_frame(tmp_path):
    folder = _recording(tmp_path)
    trace_file = folder / "trace.json"
    trace = json.loads(trace_file.read_text(encoding="utf-8"))
    trace["files"]["after-03"] = dict(trace["files"]["after-00"], offset_ms=155)
    trace["full_frames"]["after-03"] = {"path": "full/after-03.jpg", "offset_ms": 155}
    trace["files"]["after-00"]["telemetry"] = None
    (folder / "full" / "after-03.jpg").write_bytes((folder / "full" / "after-00.jpg").read_bytes())
    trace_file.write_text(json.dumps(trace), encoding="utf-8")
    event = analyze_event(folder, full_frames=True, locator=_Locator(), registration_cache=_Registrar())
    assert event["live_slots"] == {"120": None, "220": "after-01", "350": "after-02", "550": "after-04"}
    assert not event["eligible"] and event["localization"]["after-03"]["status"] == "located"


def test_full_frames_reject_tampered_map_before_localization(tmp_path):
    folder = _recording(tmp_path)
    next((folder.parent / "maps").glob("*.png")).write_bytes(b"not the recorded map")
    locator = _Locator()
    event = analyze_event(folder, full_frames=True, locator=locator)
    assert locator.calls == 0 and event["outcome"] == "no_baseline"
    assert all(frame["status"] == "no_verified_map" for frame in event["localization"].values())


def _v2_full_recording(tmp_path):
    folder = _recording(tmp_path)
    path = folder / "trace.json"
    trace = json.loads(path.read_text(encoding="utf-8"))
    trace.update(schema_version=2, context={"image_mode": "full"})
    manifest = trace.pop("full_frames")
    for key, frame in trace["files"].items():
        frame.update(path=manifest[key]["path"], shape=[520, 640, 3])
    path.write_text(json.dumps(trace), encoding="utf-8")
    return folder


def test_v2_full_recording_auto_selects_full_frames_and_scores_client_coordinates(tmp_path):
    folder = _v2_full_recording(tmp_path)
    label = {"marker": "present", "frame": "after-00", "marker_xy": [420, 260],
             "player_xy": [340, 260], "distance_m": 80}
    (folder / "labels.json").write_text(json.dumps(label), encoding="utf-8")
    report = analyze_event(folder, locator=_Locator(), registration_cache=_Registrar())
    assert report["eligible"] and report["input_source"] == "full_client_jpeg"
    assert report["selected_frame"] == "after-00" and report["evaluation"]["event_presence"] == "tp"
    assert all(error < 1 for error in report["evaluation"]["errors"].values())
    comparison = _compare(folder, dict(report, folder="."))
    assert comparison["expected_m"] == 80 and comparison["reason"] == "no_grid_steps"
    assert not list(folder.glob("*.png"))


def test_v2_drone_replay_projects_same_frame_ground_vehicle(tmp_path):
    folder = _v2_full_recording(tmp_path)
    (folder / "labels.json").unlink()
    path = folder / "trace.json"
    trace = json.loads(path.read_text(encoding="utf-8"))
    for key, entry in trace["files"].items():
        snap = entry["telemetry"]
        snap["map"]["hud_type"] = 1 if key == "baseline" else 2
        snap.update(player_object_type="aircraft", ground_vehicle_status="confirmed_candidate",
                    ground_vehicle_xy=[0.625, 0.5], ground_vehicle_candidates=[
                        {"type": "ground_model", "icon": "IFV", "color": "#fac81e", "x": 0.625, "y": 0.5}])
    path.write_text(json.dumps(trace), encoding="utf-8")
    report = analyze_event(folder, locator=_Locator(), registration_cache=_Registrar())
    result = report["measurement"]
    assert report["outcome"] == "measured" and result["player_status"] == "ground_candidate_8111"
    assert result["player_client_xy"] == [400, 260]
    assert result["distance_m"] == pytest.approx(20, abs=1)
    assert result["controlled_player_distance_m"] == pytest.approx(80, abs=1)


@pytest.mark.parametrize(("patch", "error"), [
    ({"shape": [519, 640, 3]}, "尺寸与清单不一致"),
    ({"shape": None}, "完整画面尺寸"),
    ({"path": "../baseline.jpg"}, "帧记录不一致"),
])
def test_v2_manifest_checks_the_actual_full_jpeg_even_without_telemetry(tmp_path, patch, error):
    folder = _v2_full_recording(tmp_path)
    path = folder / "trace.json"
    trace = json.loads(path.read_text(encoding="utf-8"))
    trace["files"]["baseline"].update(telemetry=None, **patch)
    path.write_text(json.dumps(trace), encoding="utf-8")
    with pytest.raises(ValueError, match=error):
        analyze_event(folder)
