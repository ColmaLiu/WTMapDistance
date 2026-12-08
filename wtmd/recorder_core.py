"""Timing and on-disk format of a game marker recording; no hooks or GUI."""
from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from time import sleep
from typing import Any, Callable

from . import __version__

INTERVAL = 0.08
BEFORE = 0.36
AFTER = 0.72


@dataclass
class Sample:
    start: float
    end: float
    rgb: Any
    telemetry: dict | None = None


@dataclass
class Event:
    number: int
    at: float
    utc: str
    context: dict
    before: list[Sample]
    after: list[Sample] = field(default_factory=list)
    reason: str = ""

    def quality(self) -> tuple[str, str]:
        issues = [self.reason] if self.reason else []
        if not self.before:
            issues.append("missing_baseline")
        if not self.after:
            issues.append("missing_post")
        else:
            offsets = [s.start - self.at for s in self.after]
            if any(not any(low <= t < high for t in offsets)
                   for low, high in ((0, .24), (.24, .48), (.48, AFTER + .001))):
                issues.append("sparse_post")
        return ("partial", ", ".join(issues)) if issues else ("complete", "captured")


class EventBuffer:
    """Main-thread state. Keep a bounded pre-roll and at most one open event."""

    def __init__(self, submit: Callable[[Event], None]):
        self.submit = submit
        self.history: deque[Sample] = deque(maxlen=8)
        self.pending: Event | None = None
        self.count = 0

    def mark(self, at: float, utc: str, context: dict) -> None:
        # Key callbacks can arrive while a frame is being grabbed. A frame
        # crossing the key belongs to neither side of the comparison.
        if self.pending is not None:
            self.pending.after[:] = [s for s in self.pending.after if s.end < at]
            self.finish("" if at > self.pending.at + AFTER else "next_marker")
        self.count += 1
        self.pending = Event(
            self.count, at, utc, context,
            [s for s in self.history if at - BEFORE <= s.start and s.end < at],
            [s for s in self.history if at <= s.start and s.end <= at + AFTER],
        )

    def frame(self, sample: Sample) -> None:
        self.history.append(sample)
        event = self.pending
        if event and sample.start >= event.at and sample.end <= event.at + AFTER:
            event.after.append(sample)

    def advance(self, now: float) -> None:
        if self.pending and now >= self.pending.at + AFTER:
            self.finish("")

    def finish(self, reason: str) -> None:
        if self.pending:
            event, self.pending = self.pending, None
            event.reason = reason
            self.submit(event)

    def reset(self, reason: str) -> None:
        self.history.clear()
        self.finish(reason)


def save_event(run: Path, event: Event) -> Path:
    """Publish the event directory only after every source PNG is durable to the OS."""
    import cv2
    import numpy as np

    name = f"event-{event.number:06}"
    staging, final = run / f".{name}.partial", run / name
    staging.mkdir()
    files = {}
    frames = [(f"before-{i:02}", s) for i, s in enumerate(event.before[:-1])]
    if event.before:
        frames.append(("baseline", event.before[-1]))
    frames.extend((f"after-{i:02}", s) for i, s in enumerate(event.after))
    uniform = []
    for key, s in frames:
        rgb = s.rgb
        ok, payload = cv2.imencode(".png", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR),
                                   [cv2.IMWRITE_PNG_COMPRESSION, 1])
        if not ok:
            raise OSError(f"PNG encoding failed: {key}")
        path = staging / f"{key}.png"
        path.write_bytes(payload.tobytes())
        entry = files[key] = {
            "path": path.name, "shape": list(rgb.shape),
            "offset_ms": round(((s.start + s.end) / 2 - event.at) * 1000, 3),
            "capture_ms": round((s.end - s.start) * 1000, 3),
        }
        if s.telemetry is not None:
            entry["telemetry"] = s.telemetry
        if np.ptp(rgb) <= 3 or rgb.max() <= 6:
            uniform.append(key)
    status, message = event.quality()
    if uniform:
        status, message = "partial", f"{message}, blank_frame"
    trace = {
        "schema_version": 1, "app_version": __version__, "session_kind": "recording",
        "session_id": name, "started_at": event.utc, "status": status, "message": message,
        "context": event.context, "files": files, "blank_frames": uniform,
    }
    (staging / "trace.json").write_text(
        json.dumps(trace, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8"
    )
    # Windows scanners can briefly hold a just-written file without allowing
    # its directory to be renamed. Keep the completed data if it stays locked.
    for attempt in range(4):
        try:
            staging.rename(final)
            break
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32) or attempt == 3:
                raise
            sleep(0.05 * 2**attempt)
    print(f"{name}  {status}  {message}  ({len(frames)} PNG)", flush=True)
    return final
