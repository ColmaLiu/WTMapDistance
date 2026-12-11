from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
import gzip
import json
from pathlib import Path
import re
from threading import Lock
from time import monotonic
from typing import Any

import cv2
import numpy as np

from . import __version__
from .paths import debug_dir


def _json_safe(value: Any) -> Any:
    if is_dataclass(value):
        return _json_safe(asdict(value))
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, float) and not np.isfinite(value):
        return str(value)
    return value


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")


def _write_png(path: Path, image: np.ndarray) -> int:
    ok, encoded = cv2.imencode(".png", image, [cv2.IMWRITE_PNG_COMPRESSION, 1])
    if not ok:
        raise OSError(f"无法编码调试图片 {path.name}")
    temporary = path.with_suffix(".tmp")
    encoded.tofile(temporary)
    temporary.replace(path)
    return encoded.nbytes


def _write_full_png(path: Path, rgb: np.ndarray) -> None:
    _write_png(path, cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))


def _write_telemetry(path: Path, evidence: dict) -> None:
    temporary = path.with_suffix(".tmp")
    with gzip.open(temporary, "wt", encoding="utf-8", compresslevel=1) as out:
        json.dump(evidence, out, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    temporary.replace(path)


# Serialize incremental manifests and index appends across overlapping sessions.
# ThreadPoolExecutor drains submitted writes at normal process exit.
_writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wtmd-debug-writer")


class DebugSession:
    """Queue evidence for one event. Its files and data are complete after finalize()."""

    def __init__(
        self,
        context: dict[str, Any],
        root: str | Path | None = None,
        session_kind: str = "hotkey",
        started_monotonic: float | None = None,
    ) -> None:
        self._started_monotonic = monotonic() if started_monotonic is None else started_monotonic
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        self.folder = debug_dir(root, create=False) / f"{stamp}-{session_kind}"
        self.trace_path = self.folder / "trace.json"
        self._submission_lock = Lock()
        self._queued_operations = 0
        self._last_checkpoint: float | None = None
        self._completion: Future[dict[str, str]] | None = None
        self._has_telemetry = False
        self._folder_ready = False
        self.data: dict[str, Any] = {
            "schema_version": 2,
            "app_version": __version__,
            "session_id": self.folder.name,
            "session_kind": session_kind,
            "started_at": _now_iso(),
            "status": "running",
            "context": _json_safe(context),
            "events": [],
            "files": {},
            "full_frames": {},
            "maps": {},
        }
        _writer.submit(self._open_folder)
        self.event("session_started")

    def _open_folder(self) -> None:
        try:
            self.folder.mkdir(parents=True, exist_ok=False)
            self._folder_ready = True
        except Exception as exc:
            self._record_error(".", exc)

    def _record_error(self, filename: str, error: Exception) -> None:
        self.data.setdefault("write_errors", {})[filename] = str(error)

    def _queue(self, filename, operation, *args) -> None:
        with self._submission_lock:
            if self._completion is not None:
                raise RuntimeError("调试会话已结束")
            _writer.submit(self._apply, filename, operation, args)
            self._queued_operations += 1

    def _apply(self, filename, operation, args) -> None:
        if self._folder_ready:
            try:
                operation(*args)
            except Exception as exc:
                self._record_error(filename, exc)
        with self._submission_lock:
            self._queued_operations -= 1
            idle = self._queued_operations == 0
        # A burst of masks and events only needs one manifest rewrite. Still
        # publish progress during a busy capture and always flush when idle.
        now = monotonic()
        if self._folder_ready and (idle or self._last_checkpoint is None or now - self._last_checkpoint >= .1):
            self._checkpoint()
            self._last_checkpoint = now

    def _checkpoint(self) -> None:
        try:
            temporary = self.trace_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(self.trace_path)
        except Exception as exc:
            self._record_error("trace.json", exc)

    def _event_row(self, stage: str, details: dict) -> dict:
        return {"stage": stage, "at": _now_iso(), "elapsed_ms": self.elapsed_ms(), "details": _json_safe(details)}

    def event(self, stage: str, **details: Any) -> None:
        self._queue("trace.json", self.data["events"].append, self._event_row(stage, details))

    def elapsed_ms(self, timestamp: float | None = None) -> float:
        value = monotonic() if timestamp is None else timestamp
        return round((value - self._started_monotonic) * 1000, 2)

    @property
    def origin(self) -> float:
        return self._started_monotonic

    @property
    def has_telemetry(self) -> bool:
        return self._has_telemetry

    def save_full_frame(self, key: str, frame, *, accepted=True, reason=None) -> None:
        if not re.fullmatch(r"baseline|preview|after-\d+ms", key):
            raise ValueError("完整截图名称无效")
        sample = frame.sample
        relative = f"full/{key}.png"
        entry = {
            "path": relative, "shape": list(sample.rgb.shape),
            "start_ms": self.elapsed_ms(sample.start), "end_ms": self.elapsed_ms(sample.end),
            "geometry": _json_safe(frame.geometry), "telemetry": _json_safe(sample.telemetry),
            "accepted": accepted, "reason": reason,
        }
        # The capture backend returns an owned RGB array and never overwrites it.
        self._queue(relative, self._store_full, key, entry, sample.rgb)

    def _store_full(self, key, entry, rgb) -> None:
        self.data["full_frames"][key] = entry
        path = self.folder / entry["path"]
        path.parent.mkdir(exist_ok=True)
        _write_full_png(path, rgb)

    def save_map(self, digest: str, png: bytes | None) -> None:
        if isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest):
            self._queue(f"maps/{digest}.png", self._store_map, digest, png)

    def _store_map(self, digest, png) -> None:
        maps = self.data["maps"]
        if maps.get(digest, {}).get("status") == "available":
            return
        if png is None:
            maps[digest] = {"status": "unavailable"}
            return
        relative = f"maps/{digest}.png"
        path = self.folder / relative
        path.parent.mkdir(exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_bytes(png)
        temporary.replace(path)
        maps[digest] = {"status": "available", "path": relative}

    def save_telemetry(self, evidence: dict) -> None:
        self._queue("telemetry.json.gz", self._store_telemetry, evidence)
        self._has_telemetry = True

    def _store_telemetry(self, evidence: dict) -> None:
        relative = "telemetry.json.gz"
        self.data["telemetry_evidence"] = {
            "path": relative, "requests": len(evidence["requests"]), "samples": len(evidence["samples"]),
        }
        _write_telemetry(self.folder / relative, evidence)

    def save_rgb(self, key: str, rgb: np.ndarray) -> Path:
        return self._save_image(key, rgb, rgb_input=True)

    def save_image(self, key: str, image: np.ndarray) -> Path:
        return self._save_image(key, image, rgb_input=False)

    def _save_image(self, key: str, image: np.ndarray, *, rgb_input: bool) -> Path:
        filename = f"{key}.png"
        # Callers can reuse their mask or annotation buffer before the worker encodes it.
        self._queue(filename, self._store_image, key, filename, image.copy(), rgb_input)
        return self.folder / filename

    def _store_image(self, key, filename, image, rgb_input) -> None:
        entry = self.data["files"][key] = {"path": filename, "shape": list(image.shape)}
        if rgb_input:
            image = cv2.cvtColor(image, cv2.COLOR_RGB2BGR)
        entry["bytes"] = _write_png(self.folder / filename, image)

    def finalize_async(self, status: str, message: str, **details: Any) -> Future[dict[str, str]]:
        """Finish after prior writes. The future reports failures by relative filename."""
        with self._submission_lock:
            if self._completion is None:
                row = self._event_row("session_finished", {"status": status, "message": message, **details})
                self._completion = _writer.submit(self._finish, status, message, row)
            return self._completion

    def _finish(self, status: str, message: str, row: dict) -> dict[str, str]:
        self.data["events"].append(row)
        self.data.update(status=status, message=message, finished_at=row["at"], duration_ms=row["elapsed_ms"])
        if self._folder_ready:
            self._checkpoint()
            index = self.folder.parent / "debug-index.jsonl"
            entry = {"session_id": self.data["session_id"], "started_at": self.data["started_at"],
                     "status": status, "message": message, "folder": str(self.folder), "trace": str(self.trace_path)}
            try:
                with index.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
            except Exception as exc:
                self._record_error(index.name, exc)
                self._checkpoint()
        return dict(self.data.get("write_errors", {}))

    def finalize(self, status: str, message: str, **details: Any) -> None:
        self.finalize_async(status, message, **details).result()
