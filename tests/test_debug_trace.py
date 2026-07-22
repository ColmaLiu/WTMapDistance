from __future__ import annotations

import json

import numpy as np

from wtmd.debug_trace import DebugSession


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
