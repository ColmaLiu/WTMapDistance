from datetime import datetime, timezone
from io import BytesIO
import json

import numpy as np
from PIL import Image

from wtmd.capture_quality import StaticSequence
from wtmd.models import AppConfig
from wtmd.recorder_core import Event, EventBuffer, Sample, save_event
from wtmd.replay import analyze_event, analyze_path


def make_static_event(run, index, at, history=None, one_changed_pixel=False):
    # A still, textured image is compatible with either a static HUD or a stalled grab.
    roi = np.indices((100, 100)).sum(axis=0).astype(np.uint8)
    roi = np.repeat(roi[:, :, None], 3, axis=2)
    event = Event(index, at, datetime.fromtimestamp(at, timezone.utc).isoformat(),
                  {"config": AppConfig().to_dict()}, [Sample(at-.2, at-.19, roi)],
                  [Sample(at+t, at+t+.005, roi.copy()) for t in (.12, .22, .35, .55)])
    if one_changed_pixel:
        event.after[-1].rgb[0, 0, 0] ^= 1
    return save_event(run, event, history)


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
        path = folder / "trace.json"
        trace = json.loads(path.read_text(encoding="utf-8"))
        del trace["image_quality"], trace["capture_status"]
        path.write_text(json.dumps(trace), encoding="utf-8")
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


def test_recorder_warns_and_marks_later_static_event_partial(tmp_path, capsys):
    history = StaticSequence()
    make_static_event(tmp_path, 1, 100, history)
    folder = make_static_event(tmp_path, 2, 140, history)
    report = analyze_event(folder)
    assert "请立即核对" in capsys.readouterr().out
    assert report["recorded_status"] == "partial" and not report["eligible"]
    (folder / "labels.json").write_text('{"marker":"absent", "gameplay_verified":true}')
    assert analyze_event(folder)["eligible"]
    trace = json.loads((folder / "trace.json").read_text(encoding="utf-8"))
    trace["capture_status"] = "partial"
    (folder / "trace.json").write_text(json.dumps(trace), encoding="utf-8")
    assert not analyze_event(folder)["eligible"]


def test_buffer_keeps_one_full_client_frame_separate_from_roi_history(tmp_path):
    events = []
    buf = EventBuffer(events.append)
    roi = np.arange(6*6*3, dtype=np.uint8).reshape(6, 6, 3)
    full = np.tile(roi, (3, 4, 1))
    buf.frame(Sample(0.8, 0.81, roi))
    buf.mark(1, "", {"config": AppConfig().to_dict()})
    assert buf.wants_context
    sample = Sample(1.12, 1.13, roi, client_rgb=full)
    buf.frame(sample)
    assert sample.client_rgb is None and not buf.wants_context
    buf.frame(Sample(1.22, 1.23, roi, client_rgb=np.zeros_like(full)))
    buf.finish("stopped")
    folder = save_event(tmp_path, events[0])
    trace = json.loads((folder / "trace.json").read_text(encoding="utf-8"))
    assert trace["client_context"] == {"path":"context.png", "frame":"after-00",
                                       "shape":list(full.shape), "offset_ms":125.0}
    assert "context" not in trace["files"]
    with Image.open(folder/"context.png") as image:
        np.testing.assert_array_equal(image, full)
    assert analyze_event(folder)["client_context"]["frame"] == "after-00"


def test_late_key_prunes_context_captured_after_next_trigger():
    events = []
    buf = EventBuffer(events.append)
    roi = np.arange(12, dtype=np.uint8).reshape(2, 2, 3)
    buf.mark(1., "", {})
    buf.frame(Sample(1.35, 1.36, roi, client_rgb=roi.copy()))
    buf.mark(1.31, "", {})
    assert not events[0].after and events[0].client_frame is None
    assert buf.wants_context


def test_full_frame_series_links_to_matching_roi_only(tmp_path):
    roi = np.arange(7*7*3, dtype=np.uint8).reshape(7, 7, 3)
    full = np.tile(roi, (3, 4, 1))
    jpeg = BytesIO()
    Image.fromarray(full).save(jpeg, format="JPEG")
    frames = [Sample(t,t+.01,roi,client_jpeg=jpeg.getvalue()) for t in (1.8,2.12,2.22,2.35,2.62)]
    event = Event(1, 2, "", {"config":AppConfig().to_dict()}, frames[:1], frames[1:])
    folder = save_event(tmp_path, event)
    report = analyze_event(folder)
    assert set(report["full_frames"]) == set(report["timing_ms"])
    assert report["image_quality"]["frames"] == len(frames)
    for key, entry in report["full_frames"].items():
        assert entry == {"path": f"full/{key}.jpg", "offset_ms": report["timing_ms"][key]}
        assert (folder / entry["path"]).read_bytes() == jpeg.getvalue()


def test_full_mode_without_full_frames_remains_visible_as_partial(tmp_path):
    roi = np.arange(7*7*3, dtype=np.uint8).reshape(7, 7, 3)
    frames = [Sample(t,t+.01,roi) for t in (1.8,2.12,2.22,2.35,2.62)]
    event = Event(1, 2, "", {"config":AppConfig().to_dict(), "image_mode":"full"}, frames[:1], frames[1:])
    folder = save_event(tmp_path, event)
    report = analyze_event(folder)
    assert report["recorded_status"] == "partial" and "missing_full_frames" in report["recorded_message"]
