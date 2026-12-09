"""Synthetic schema-1 inputs for compatibility tests of the offline reader."""
import json

from PIL import Image

from wtmd.models import AppConfig


def write_v1_event(run, frames, *, number=1, config=None, started_at="2000-01-01T00:00:00Z", telemetry=None):
    folder = run / f"event-{number:06}"
    folder.mkdir()
    files = {}
    for key, offset_ms, rgb in frames:
        path = folder / f"{key}.png"
        Image.fromarray(rgb).save(path)
        entry = files[key] = {"path": path.name, "offset_ms": offset_ms, "shape": list(rgb.shape)}
        if telemetry is not None:
            entry["telemetry"] = telemetry
    trace = {"schema_version": 1, "session_kind": "recording", "session_id": folder.name,
             "status": "complete", "message": "captured", "started_at": started_at,
             "context": {"config": (config or AppConfig()).to_dict()}, "files": files}
    (folder / "trace.json").write_text(json.dumps(trace), encoding="utf-8")
    return folder
