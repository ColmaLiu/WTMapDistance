from __future__ import annotations

import json
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from pathlib import Path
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


class DebugSession:
    def __init__(
        self,
        context: dict[str, Any],
        root: Path | None = None,
        session_kind: str = "hotkey",
        started_monotonic: float | None = None,
    ) -> None:
        self._started_monotonic = monotonic() if started_monotonic is None else started_monotonic
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        self.folder = (root or debug_dir()) / f"{stamp}-{session_kind}"
        self.folder.mkdir(parents=True, exist_ok=False)
        self.trace_path = self.folder / "trace.json"
        self._finalized = False
        self.data: dict[str, Any] = {
            "schema_version": 1,
            "app_version": __version__,
            "session_id": self.folder.name,
            "session_kind": session_kind,
            "started_at": _now_iso(),
            "status": "running",
            "context": _json_safe(context),
            "events": [],
            "files": {},
        }
        self.event("session_started")

    def event(self, stage: str, **details: Any) -> None:
        self.data["events"].append(
            {
                "stage": stage,
                "at": _now_iso(),
                "elapsed_ms": round((monotonic() - self._started_monotonic) * 1000, 2),
                "details": _json_safe(details),
            }
        )
        self._flush()

    def elapsed_ms(self, timestamp: float | None = None) -> float:
        value = monotonic() if timestamp is None else timestamp
        return round((value - self._started_monotonic) * 1000, 2)

    def save_rgb(self, key: str, rgb: np.ndarray) -> Path:
        return self._save_image(key, cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), rgb.shape)

    def save_image(self, key: str, image: np.ndarray) -> Path:
        return self._save_image(key, image, image.shape)

    def _save_image(self, key: str, image: np.ndarray, shape: tuple[int, ...]) -> Path:
        filename = f"{key}.png"
        path = self.folder / filename
        encoded, payload = cv2.imencode(".png", image)
        if not encoded:
            raise OSError(f"无法写入调试图片: {path}")
        payload.tofile(path)
        self.data["files"][key] = {
            "path": filename,
            "absolute_path": str(path),
            "shape": list(shape),
            "bytes": path.stat().st_size,
        }
        self._flush()
        return path

    def finalize(self, status: str, message: str, **details: Any) -> None:
        if self._finalized:
            return
        self.event("session_finished", status=status, message=message, **details)
        self.data["status"] = status
        self.data["message"] = message
        self.data["finished_at"] = _now_iso()
        self.data["duration_ms"] = round((monotonic() - self._started_monotonic) * 1000, 2)
        self._finalized = True
        self._flush()
        index = self.folder.parent / "debug-index.jsonl"
        entry = {
            "session_id": self.data["session_id"],
            "started_at": self.data["started_at"],
            "status": status,
            "message": message,
            "folder": str(self.folder),
            "trace": str(self.trace_path),
        }
        with index.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def _flush(self) -> None:
        temporary = self.trace_path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(self.data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temporary.replace(self.trace_path)
