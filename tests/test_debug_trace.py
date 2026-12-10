from __future__ import annotations

import json

import numpy as np
from PIL import Image

from wtmd.debug_trace import DebugSession
from wtmd.live_minimap import LiveFrame
from wtmd.models import Sample


def test_debug_session_writes_incremental_trace_images_and_index(tmp_path) -> None:
    session = DebugSession({"config": {"debug_enabled": True}}, root=tmp_path)
    image = np.zeros((12, 16, 3), dtype=np.uint8)
    session.save_rgb("baseline", image)
    session.event("candidate_comparison", candidates=[{"x": 10.0, "score": 3.2}])
    session.finalize("failed", "未找到新增或移动的黄色感叹号", failure_stage="candidate_selection")

    trace = json.loads(session.trace_path.read_text(encoding="utf-8"))
    assert trace["status"] == "failed"
    assert trace["context"]["config"]["debug_enabled"] is True
    assert trace["files"]["baseline"]["shape"] == [12, 16, 3]
    assert (session.folder / "baseline.png").is_file()
    assert any(event["stage"] == "candidate_comparison" for event in trace["events"])
    assert any(event["stage"] == "session_finished" for event in trace["events"])

    entries = (tmp_path / "debug-index.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(entries) == 1
    assert json.loads(entries[0])["folder"] == str(session.folder)


def test_full_frame_and_bound_map_are_portable_and_lossless(tmp_path_factory):
    from hashlib import sha256

    rgb = np.arange(12 * 16 * 3, dtype=np.uint8).reshape(12, 16, 3)
    terrain = b"immutable snapshot map payload"
    key = sha256(terrain).hexdigest()
    session = DebugSession({}, root=tmp_path_factory.mktemp("debug"), started_monotonic=6)
    snap = {"map_image_sha256": key, "sample_id": 14}
    session.save_map(key, terrain)
    session.save_full_frame("baseline", LiveFrame(Sample(5.9, 5.91, rgb, snap), ("game", 7)))
    session.finalize("cancelled", "游戏已切到后台")
    trace = json.loads(session.trace_path.read_text("utf-8"))
    entry = trace["full_frames"]["baseline"]
    assert "write_errors" not in trace
    assert trace["status"] == "cancelled" and entry["telemetry"] == snap
    assert entry["start_ms"] == -100 and entry["end_ms"] == -90
    assert np.array_equal(np.array(Image.open(session.folder / entry["path"])), rgb)
    assert (session.folder / trace["maps"][key]["path"]).read_bytes() == terrain


def test_writer_failure_is_visible_in_final_trace(monkeypatch, tmp_path):
    from wtmd import debug_trace

    def broken_write(*_):
        raise OSError("写入失败")

    monkeypatch.setattr(debug_trace, "_write_full_png", broken_write)
    session = DebugSession({}, root=tmp_path)
    session.save_full_frame("preview", LiveFrame(Sample(1, 1, np.zeros((4, 4, 3), np.uint8)), "game"))
    session.finalize("failed", "无法定位小地图")
    trace = json.loads(session.trace_path.read_text("utf-8"))
    assert trace["write_errors"] == {"full/preview.png": "写入失败"}
    assert trace["status"] == "failed" and trace["message"] == "无法定位小地图"
