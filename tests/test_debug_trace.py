from __future__ import annotations

import json

import numpy as np
import pytest
from PIL import Image

from wtmd.debug_trace import DebugSession
from wtmd.live_minimap import LiveFrame
from wtmd.models import Sample
from wtmd.paths import debug_dir


def test_debug_directory_can_be_resolved_before_disk_access(tmp_path, monkeypatch):
    appdata = tmp_path / "AppData"
    monkeypatch.setenv("LOCALAPPDATA", str(appdata))
    default = debug_dir("", create=False)
    custom = tmp_path / "其他磁盘" / "本局 记录"
    assert default == appdata / "WTMapDistance" / "debug" and not appdata.exists()
    assert debug_dir(str(custom), create=False) == custom and not custom.exists()
    with pytest.raises(ValueError, match="绝对路径"):
        debug_dir("relative", create=False)
    assert debug_dir(custom) == custom and custom.is_dir() and not appdata.exists()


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


def test_slow_encoder_does_not_block_events_or_finish_and_keeps_order(monkeypatch, tmp_path):
    from threading import Event, get_ident
    from wtmd import debug_trace

    started, release = Event(), Event()
    caller = get_ident()
    write_full = debug_trace._write_full_png

    def slow_write(path, rgb):
        assert get_ident() != caller
        started.set()
        assert release.wait(5)
        write_full(path, rgb)

    monkeypatch.setattr(debug_trace, "_write_full_png", slow_write)
    rgb = np.zeros((4, 8, 3), np.uint8)
    session = DebugSession({}, root=tmp_path)
    session.save_full_frame("preview", LiveFrame(Sample(1, 1, rgb), "game"))
    try:
        assert started.wait(5)
        running = json.loads(session.trace_path.read_text("utf-8"))
        assert running["status"] == "running" and running["events"][0]["stage"] == "session_started"
        mask = np.full((4, 8), 42, np.uint8)
        path = session.save_image("preview-mask", mask)
        mask.fill(0)
        session.event("mask_created")
        session.save_telemetry({"requests": [], "samples": []})
        assert session.has_telemetry
        future = session.finalize_async("success", "done")
        assert session.finalize_async("cancelled", "second request") is future
        assert not future.done() and not path.exists()
    finally:
        release.set()
    assert future.result(timeout=5) == {}
    trace = json.loads(session.trace_path.read_text("utf-8"))
    assert trace["status"] == "success" and trace["message"] == "done"
    assert [row["stage"] for row in trace["events"]] == ["session_started", "mask_created", "session_finished"]
    with Image.open(path) as image:
        assert np.all(np.asarray(image) == 42)
    session.finalize("cancelled", "third request")
    assert len((tmp_path / "debug-index.jsonl").read_text("utf-8").splitlines()) == 1


def test_final_future_reports_an_unwritable_directory_and_index(tmp_path):
    root_file = tmp_path / "occupied"
    root_file.touch()
    session = DebugSession({}, root=root_file)
    assert "." in session.finalize_async("failed", "no map").result(timeout=5)

    (tmp_path / "debug-index.jsonl").mkdir()
    session = DebugSession({}, root=tmp_path)
    errors = session.finalize_async("success", "100 m").result(timeout=5)
    trace = json.loads(session.trace_path.read_text("utf-8"))
    assert set(errors) == {"debug-index.jsonl"} and trace["write_errors"] == errors
