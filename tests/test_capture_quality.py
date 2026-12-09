import hashlib
import json

import numpy as np

from wtmd.capture_quality import StaticSequence
from wtmd.recorder_core import Event, RecordedFrame, Sample, save_event


def make_event(run, number, at, history, *, varied=False, blank=False):
    rgb = np.indices((40, 80)).sum(axis=0).astype(np.uint8)
    rgb = np.repeat(rgb[:, :, None], 3, axis=2)
    if blank:
        rgb.fill(0)
    frames = []
    for offset in [-.10, .12, .35, .55]:
        if varied and offset == .55:
            rgb[:10, :12] = 255
        frames.append(RecordedFrame.from_sample(Sample(at + offset, at + offset + .005, rgb)))
    event = Event(number, at, "", {}, frames[:1], frames[1:])
    folder = save_event(run, event, history)
    assert not any(isinstance(value, np.ndarray) for frame in frames for value in vars(frame).values())
    return json.loads((folder / "trace.json").read_text("utf-8")), folder


def test_full_client_freeze_compares_written_jpegs_and_distinct_triggers(tmp_path):
    history = StaticSequence()
    first, folder = make_event(tmp_path, 1, 100, history)
    encoded = (folder / first["files"]["baseline"]["path"]).read_bytes()
    assert first["image_quality"] == {"frames": 4, "unique_frames": 1,
                                      "static_frame_sha256": hashlib.sha256(encoded).hexdigest(),
                                      "repeated_across_events": False}
    assert first["status"] == "complete"
    quick, _ = make_event(tmp_path, 2, 101, history)
    assert quick["status"] == "complete"
    duplicate, _ = make_event(tmp_path, 3, 140, history)
    assert duplicate["status"] == "partial" and duplicate["capture_status"] == "complete"
    assert duplicate["image_quality"]["repeated_across_events"]
    assert "repeated_static_frame" in duplicate["message"]


def test_changing_pixels_reset_freeze_detection_and_blank_frames_are_partial(tmp_path):
    history = StaticSequence()
    make_event(tmp_path, 1, 1, history)
    dynamic, _ = make_event(tmp_path, 2, 15, history, varied=True)
    assert dynamic["image_quality"]["unique_frames"] == 2
    assert dynamic["image_quality"]["static_frame_sha256"] is None
    fresh, _ = make_event(tmp_path, 3, 30, history)
    assert not fresh["image_quality"]["repeated_across_events"]
    blank, _ = make_event(tmp_path, 4, 40, history, blank=True)
    assert blank["capture_status"] == "partial" and blank["blank_frames"] == list(blank["files"])
    assert blank["image_quality"]["static_frame_sha256"] is None
