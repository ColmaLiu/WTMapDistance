import json
from hashlib import sha256
from pathlib import Path
from shutil import copyfile

import cv2
import numpy as np
import pytest
from PIL import Image

from scripts.replay_debug import analyze_session
from wtmd.replay import analyze_event, analyze_path, main, match_live_frames
from recording_v1 import write_v1_event


def _record(run: Path, number=1, marker=True):
    """Schema-1 recording with known player and marker positions."""
    before = np.full((480, 479, 3), 100, np.uint8)
    after = before.copy()
    yellow = (255, 220, 0)
    # Player moves between frames; regression for stale baseline coordinates.
    cv2.fillPoly(before, [np.array([(50, 50), (65, 56), (50, 64)])], yellow)
    cv2.fillPoly(after, [np.array([(100, 100), (115, 106), (100, 114)])], yellow)
    if marker:
        cv2.circle(after, (240, 210), 13, yellow, -1)
    config = {"manual_scale_m": 100, "manual_grid_px": 50, "force_manual_scale": True, "force_manual_grid": True}
    frames = [("before-00", -195, before), ("baseline", -95, before)]
    frames.extend((f"after-{i:02}", offset, after) for i, offset in enumerate((115, 215, 345, 585)))
    return write_v1_event(run, frames, number=number, config=config)


def _write(folder, name, data):
    (folder / name).write_text(json.dumps(data), encoding="utf-8")


def _trace(folder):
    return json.loads((folder / "trace.json").read_text(encoding="utf-8"))


def test_visual_arrow_alone_is_not_a_ground_origin_in_v1_label_metrics(tmp_path):
    folder = _record(tmp_path)
    _write(folder, "labels.json", {"marker": "present", "frame": "after-02",
                                   "marker_xy": [240, 210], "player_xy": [105, 107], "distance_m": 340})
    report = analyze_event(folder)
    assert report["eligible"] and report["outcome"] == "no_ground_player"
    assert report["selected_frame"] == "after-00"
    assert report["measurement"]["scale"]["meters_per_pixel"] is None
    assert report["measurement"]["distance_m"] is None
    assert report["timing_ms"]["baseline"] < 0 < report["timing_ms"]["after-00"]
    assert report["evaluation"]["event_presence"] == "tp"
    assert report["evaluation"]["errors"]["player_xy"] is None
    assert report["evaluation"]["errors"]["marker_xy"] < 3
    assert report["evaluation"]["errors"]["distance_m"] is None


def test_batch_counts_absent_unlabeled_unsure_and_partial_separately(tmp_path):
    run = tmp_path / "采集"
    run.mkdir()
    folders = [_record(run, i, marker=False) for i in range(1, 6)]
    for i, label in enumerate(["absent", "present", "unsure", "absent"]):
        _write(folders[i], "labels.json", {"marker": label})
    trace = _trace(folders[3])
    trace.update(status="partial", message="next_marker")
    _write(folders[3], "trace.json", trace)
    result = analyze_path(tmp_path)["summary"]
    assert result["eligible"] == 4 and result["events"] == 5
    assert result["event_presence"] == {"tn": 1, "fn": 1, "tp": 0, "fp": 0}
    assert result["labels_on_eligible"] == dict(absent=1, present=1, unsure=1, unlabeled=1)


def test_incomplete_reference_prediction_counts_in_coverage(tmp_path):
    folder = _record(tmp_path, marker=False)
    _write(folder, "labels.json", {"marker": "present", "frame": "after-01", "marker_xy": [20, 50]})
    result = analyze_path(folder)["summary"]
    assert result["reference_frame_errors"]["marker_xy"] == {"annotated": 1, "compared": 0, "mean_error": None}


def test_live_window_excludes_late_marker_but_all_frames_and_labels_can_find_it(tmp_path):
    folder = _record(tmp_path)
    for key in ("after-00", "after-01", "after-02"):
        (folder / f"{key}.png").write_bytes((folder / "baseline.png").read_bytes())
    _write(folder, "labels.json", {"marker": "present", "frame": "after-03", "marker_xy": [240, 210]})
    # The marker becomes recognizable only at the fourth live capture.
    assert analyze_event(folder)["selected_frame"] == "after-03"
    trace = _trace(folder)
    trace["files"]["after-03"]["offset_ms"] = 690
    _write(folder, "trace.json", trace)
    live = analyze_event(folder)
    assert not live["eligible"] and live["outcome"] == "no_marker"
    assert live["evaluation"]["event_presence"] == "fn"
    assert live["evaluation"]["errors"]["marker_xy"] < 3
    assert live["evaluation"]["reference_in_window"] is False
    full = analyze_event(folder, "all")
    assert full["selected_frame"] == "after-03" and full["evaluation"]["event_presence"] == "tp"


def test_timing_gap_and_competing_slots_never_duplicate_a_frame(tmp_path):
    assert match_live_frames({"one": 170}) == {120: "one", 220: None, 350: None, 550: None}
    assert match_live_frames({"one": 170, "two": 271, "late": 701}) == {120: "one", 220: "two", 350: None, 550: None}
    folder = _record(tmp_path)
    trace = _trace(folder)
    trace["files"].pop("after-01")
    _write(folder, "trace.json", trace)
    assert analyze_event(folder)["eligible"] is False
    assert analyze_event(folder, "all")["eligible"] is True


def test_debug_entry_uses_same_scale_and_selected_frame(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("replay")
    noise = np.random.default_rng(42).integers(40, 160, (80, 80), dtype=np.uint8)
    terrain = cv2.cvtColor(cv2.resize(noise, (320, 320), interpolation=cv2.INTER_CUBIC), cv2.COLOR_GRAY2RGB)
    marked = terrain.copy()
    cv2.circle(marked, (110, 180), 9, (255, 220, 0), -1)
    png = cv2.imencode(".png", terrain)[1].tobytes()
    digest = sha256(png).hexdigest()
    maps = tmp_path / "maps"
    maps.mkdir()
    map_file = maps / f"{digest}.png"
    map_file.write_bytes(png)

    frames = [("baseline", -95, terrain), ("after-00", 120, terrain), ("after-01", 220, marked),
              ("after-02", 350, marked), ("after-03", 550, marked)]
    telemetry = {"status": "ok", "age_ms": 10, "player_object_type": "ground_model",
                 "player_xy": [0.75, 0.25], "map_image_status": "ok", "map_image_sha256": digest,
                 "map": {"map_min": [0, 0], "map_max": [640, 1280]}}
    folder = write_v1_event(tmp_path, frames, telemetry=telemetry)
    trace = _trace(folder)
    # Only the selected 220 ms frame places the player at pixel center (80, 160).
    trace["files"]["after-01"]["telemetry"]["player_xy"] = [80.5 / 320, 160.5 / 320]
    _write(folder, "trace.json", trace)

    # The v1 debug format keeps the map inside the session and telemetry in capture events.
    debug = tmp_path / "debug"
    (debug / "maps").mkdir(parents=True)
    copyfile(map_file, debug / "maps" / map_file.name)
    files, events = {}, []
    for key, offset, _ in frames:
        entry = trace["files"][key]
        debug_key = "baseline" if key == "baseline" else f"after-{offset}ms"
        name = f"{debug_key}.png"
        copyfile(folder / entry["path"], debug / name)
        files[debug_key] = {"path": name, "shape": entry["shape"]}
        if key != "baseline":
            events.append({"stage": "post_frame_captured",
                           "details": {"requested_delay_ms": offset, "telemetry": entry["telemetry"]}})
    _write(debug, "trace.json", {"schema_version": 1, "session_kind": "hotkey", "files": files, "events": events})

    recording = analyze_event(folder)
    session = analyze_session(debug)
    assert recording["eligible"] and recording["selected_frame"] == "after-01"
    assert session["selected_frame"] == "after-220ms"
    for result in (recording["measurement"], session["measurement"]):
        assert result["player_xy"] == pytest.approx((80, 160), abs=0.25)
        assert result["marker_xy"] == pytest.approx((110, 180), abs=0.25)
        assert result["scale"]["meters_per_pixel_xy"] == pytest.approx((2, 4), rel=0.001)
        # 30 px east at 2 m/px and 20 px south at 4 m/px gives 100 m.
        assert result["distance_m"] == pytest.approx(100, abs=1)


def test_debug_replays_recorded_localization_failure_without_a_crop(tmp_path):
    telemetry = {"status": "connection_error", "request_diagnostics": {"endpoint": "/map_info.json"}}
    details = {"reason": "8111 地图信息接口连接失败", "baseline_telemetry": telemetry,
               "post_frames": {"120": {"offset_ms": 125, "telemetry": telemetry}}}
    trace = {"session_kind": "hotkey", "session_id": "event", "status": "failed", "files": {},
             "events": [{"stage": "minimap_location_failed", "details": details}]}
    _write(tmp_path, "trace.json", trace)
    report = analyze_session(tmp_path)
    assert report["outcome"] == "minimap_location_failed" and report["distance_m"] is None
    assert all(report[key] == value for key, value in details.items())
    _write(tmp_path, "trace.json", dict(trace, events=[]))
    with pytest.raises(ValueError, match="baseline.png"):
        analyze_session(tmp_path)


@pytest.mark.parametrize("damage", ["outside", "missing", "shape", "timestamp", "garbage", "badlabel"])
def test_bad_sample_is_reported_without_losing_other_events(tmp_path, damage):
    folder = _record(tmp_path)
    _record(tmp_path, 2)
    trace = _trace(folder)
    entry = trace["files"]["after-00"]
    if damage == "outside":
        entry["path"] = "../event-000002/after-00.png"
    elif damage == "missing":
        (folder / "before-00.png").unlink()
    elif damage == "shape":
        entry["shape"][1] += 1
    elif damage == "timestamp":
        entry["offset_ms"] = -5
    elif damage == "garbage":
        (folder / "after-01.png").write_bytes(b"broken")
    else:
        _write(folder, "labels.json", {"marker": "present", "frame": "after-00", "marker_xy": [-1, 200]})
    _write(folder, "trace.json", trace)
    result = analyze_path(tmp_path)
    assert result["summary"]["events"] == 2 and result["summary"]["invalid"] == 1
    assert result["events"][0]["error"] and result["events"][1]["outcome"] == "no_ground_player"


def test_excludes_black_baseline_from_metrics_and_never_replaces_it_with_post(tmp_path):
    folder = _record(tmp_path)
    ok, png = cv2.imencode(".png", np.zeros((480, 479, 3), np.uint8))
    assert ok
    (folder / "baseline.png").write_bytes(png.tobytes())
    _write(folder, "labels.json", {"marker": "absent"})
    result = analyze_path(folder)
    assert result["events"][0]["outcome"] == "no_baseline"
    assert result["events"][0]["black_frames"] == ["baseline"]
    assert result["summary"]["event_presence"]["tn"] == 0


def test_cli_reports_damage_and_refuses_to_overwrite_existing_file(tmp_path):
    folder = _record(tmp_path)
    output = tmp_path / "report.json"
    sheet = tmp_path / "总览.png"
    assert main([str(folder), "--report", str(output), "--sheet", str(sheet)]) == 0
    with Image.open(sheet) as image:
        assert image.format == "PNG" and image.height > 248
    assert main([str(folder), "--report", str(output)]) == 2
    assert json.loads(output.read_text(encoding="utf-8"))["summary"]["events"] == 1
    (folder / "after-01.png").unlink()
    assert main([str(folder)]) == 1
    assert main([str(tmp_path / "不存在")]) == 2


def test_cli_vehicle_annotations_apply_only_to_the_named_events(tmp_path):
    first = _record(tmp_path)
    second = _record(tmp_path, 2)
    report_path = tmp_path / "report.json"
    assert main([str(tmp_path), "--vehicle-view", f"{first.name}=ground",
                 "--vehicle-view", f"{second.name}=air", "--report", str(report_path)]) == 0
    events = json.loads(report_path.read_text(encoding="utf-8"))["events"]
    assert [event["vehicle_view"] for event in events] == ["ground", "air"]
    assert events[1]["measurement"]["player_status"] == "air_vehicle"
    assert main([str(tmp_path), "--vehicle-view", "absent=air"]) == 2
    assert main([str(first), "--vehicle-view", ".=air", "--vehicle-view", f"{first.name}=ground"]) == 2
