from datetime import datetime, timezone
import json

import numpy as np
from PIL import Image

from wtmd.replay import analyze_event, analyze_path
from legacy_recording import write_v1_event


def make_static_event(run, index, at, one_changed_pixel=False):
    # A still, textured image is compatible with either a static HUD or a stalled grab.
    roi = np.indices((100, 100)).sum(axis=0).astype(np.uint8)
    roi = np.repeat(roi[:, :, None], 3, axis=2)
    frames = [("baseline", -195, roi)]
    frames.extend((f"after-{i:02}", ms, roi.copy()) for i, ms in enumerate((120, 220, 350, 550)))
    if one_changed_pixel:
        frames[-1][2][0, 0, 0] ^= 1
    return write_v1_event(run, frames, number=index, started_at=datetime.fromtimestamp(at, timezone.utc).isoformat())


def test_single_static_event_is_visible_and_can_be_a_valid_negative(tmp_path):
    folder = make_static_event(tmp_path, 1, 100)
    (folder / "labels.json").write_text('{"marker":"absent"}')
    report = analyze_path(folder)
    assert report["summary"]["static_roi_events"] == 1
    assert report["summary"]["repeated_static_roi_events"] == 0
    assert report["summary"]["event_presence"]["tn"] == 1


def test_replay_rechecks_entire_run_of_legacy_static_images(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    folders = [make_static_event(run, i, 100 + i * 40) for i in range(1, 4)]
    for folder in folders:
        (folder / "labels.json").write_text('{"marker":"absent"}')
    result = analyze_path(tmp_path)
    assert result["summary"]["eligible"] == result["summary"]["event_presence"]["tn"] == 0
    assert result["summary"]["repeated_static_roi_events"] == 3
    assert result["events"][0]["recorded_status"] == "complete"
    assert result["events"][0]["image_quality"]["unique_roi_frames"] == 1
    (folders[1] / "labels.json").write_text('{"marker":"absent", "gameplay_verified":true}')
    assert analyze_path(tmp_path)["summary"]["event_presence"]["tn"] == 1


def test_repeated_warning_does_not_cross_runs_or_dynamic_events(tmp_path):
    run = tmp_path / "a"
    other = tmp_path / "b"
    run.mkdir()
    other.mkdir()
    make_static_event(run, 1, 100)
    make_static_event(run, 2, 101)
    make_static_event(run, 3, 102, one_changed_pixel=True)
    make_static_event(run, 4, 110)
    make_static_event(other, 1, 115)
    assert analyze_path(tmp_path)["summary"]["repeated_static_roi_events"] == 0


def test_replay_honors_recorded_static_warning_and_independent_verification(tmp_path):
    folder = make_static_event(tmp_path, 2, 140)
    trace = json.loads((folder / "trace.json").read_text(encoding="utf-8"))
    quality = analyze_event(folder)["image_quality"]
    trace.update(capture_status="complete", status="partial", message="repeated_static_roi",
                 image_quality=dict(quality, repeated_across_events=True))
    (folder / "trace.json").write_text(json.dumps(trace), encoding="utf-8")
    report = analyze_event(folder)
    assert report["recorded_status"] == "partial" and not report["eligible"]
    (folder / "labels.json").write_text('{"marker":"absent", "gameplay_verified":true}')
    assert analyze_event(folder)["eligible"]
    trace = json.loads((folder / "trace.json").read_text(encoding="utf-8"))
    trace["capture_status"] = "partial"
    (folder / "trace.json").write_text(json.dumps(trace), encoding="utf-8")
    assert not analyze_event(folder)["eligible"]


def test_legacy_context_image_is_separate_from_roi_inputs(tmp_path):
    folder = make_static_event(tmp_path, 1, 100)
    trace = json.loads((folder / "trace.json").read_text(encoding="utf-8"))
    trace["context"]["image_mode"] = "context"
    Image.new("RGB", (210, 180)).save(folder / "context.png")
    trace["client_context"] = {"path":"context.png", "frame":"after-00", "shape":[180, 210, 3], "offset_ms":120}
    (folder / "trace.json").write_text(json.dumps(trace), encoding="utf-8")
    report = analyze_event(folder)
    assert report["client_context"]["frame"] == "after-00" and "context" not in report["timing_ms"]


def test_full_frame_series_links_to_matching_roi_only(tmp_path):
    folder = make_static_event(tmp_path, 1, 100)
    trace = json.loads((folder / "trace.json").read_text(encoding="utf-8"))
    (folder / "full").mkdir()
    trace["full_frames"] = {}
    for key, entry in trace["files"].items():
        path = f"full/{key}.jpg"
        Image.new("RGB", (210, 180)).save(folder / path)
        trace["full_frames"][key] = {"path": path, "offset_ms": entry["offset_ms"]}
    (folder / "trace.json").write_text(json.dumps(trace), encoding="utf-8")
    report = analyze_event(folder)
    assert set(report["full_frames"]) == set(report["timing_ms"])
    assert report["image_quality"]["frames"] == len(trace["files"])
    for key, entry in report["full_frames"].items():
        assert entry == {"path": f"full/{key}.jpg", "offset_ms": report["timing_ms"][key]}


def test_full_mode_without_full_frames_remains_visible_as_partial(tmp_path):
    folder = make_static_event(tmp_path, 1, 100)
    trace = json.loads((folder / "trace.json").read_text(encoding="utf-8"))
    trace["context"]["image_mode"] = "full"
    trace.update(status="partial", message="missing_full_frames")
    (folder / "trace.json").write_text(json.dumps(trace), encoding="utf-8")
    report = analyze_event(folder)
    assert report["recorded_status"] == "partial" and "missing_full_frames" in report["recorded_message"]
