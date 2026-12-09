"""Timing and on-disk format of a game marker recording; no hooks or GUI."""
from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from time import sleep
from typing import Callable

import cv2
import numpy as np

from . import __version__
from .capture_quality import FrameStats, StaticSequence

INTERVAL = 0.08
BEFORE = 0.36
AFTER = 0.72


@dataclass
class Sample:
    start: float
    end: float
    rgb: np.ndarray


@dataclass
class RecordedFrame:
    start: float
    end: float
    shape: tuple[int, int, int]
    jpeg: bytes
    blank: bool
    telemetry: dict | None = None

    @classmethod
    def from_sample(cls, sample: Sample, telemetry: dict | None = None) -> RecordedFrame:
        """Keep compressed full frames in the pre-roll and queued writer."""
        rgb = sample.rgb
        minimum, maximum, _, _ = cv2.minMaxLoc(rgb.reshape(-1))
        ok, data = cv2.imencode(".jpg", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR),
                                [cv2.IMWRITE_JPEG_QUALITY, 88])
        if not ok:
            raise OSError("完整游戏画面编码失败")
        return cls(sample.start, sample.end, rgb.shape, data.tobytes(),
                   maximum <= 6 or maximum - minimum <= 3, telemetry)


@dataclass
class Event:
    number: int
    at: float
    utc: str
    context: dict
    before: list[RecordedFrame]
    after: list[RecordedFrame] = field(default_factory=list)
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
        self.history: deque[RecordedFrame] = deque(maxlen=8)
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

    def frame(self, sample: RecordedFrame) -> None:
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


def save_event(run: Path, event: Event, history: StaticSequence | None = None) -> Path:
    """Publish one original-resolution client JPEG per capture, then its manifest."""
    name = f"event-{event.number:06}"
    staging, final = run / f".{name}.partial", run / name
    staging.mkdir()
    files = {}
    frames = [(f"before-{i:02}", s) for i, s in enumerate(event.before[:-1])]
    if event.before:
        frames.append(("baseline", event.before[-1]))
    frames.extend((f"after-{i:02}", s) for i, s in enumerate(event.after))
    stats = FrameStats()
    if frames:
        (staging / "full").mkdir()
    for key, s in frames:
        relative = f"full/{key}.jpg"
        (staging / relative).write_bytes(s.jpeg)
        entry = files[key] = {
            "path": relative, "shape": list(s.shape),
            "offset_ms": round(((s.start + s.end) / 2 - event.at) * 1000, 3),
            "capture_ms": round((s.end - s.start) * 1000, 3),
        }
        if s.telemetry is not None:
            entry["telemetry"] = s.telemetry
        stats.add(key, s.jpeg, s.blank)
    status, message = event.quality()
    if stats.blank_frames:
        status, message = "partial", f"{message}, blank_frame"
    capture_status = status
    quality = stats.report()
    if history is not None:
        quality["repeated_across_events"] = history.observe(quality["static_frame_sha256"], event.at)
    if quality["repeated_across_events"]:
        status, message = "partial", f"{message}, repeated_static_frame"
    trace = {
        "schema_version": 2, "app_version": __version__, "session_kind": "recording",
        "session_id": name, "started_at": event.utc, "status": status, "message": message,
        "context": event.context, "files": files, "blank_frames": stats.blank_frames,
        "image_quality": quality, "capture_status": capture_status,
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
    print(f"{name}  {status}  {message}  ({len(frames)} JPG)", flush=True)
    if quality["repeated_across_events"]:
        print("多次点标录到了完全相同的游戏画面，请核对截图和游戏显示模式。", flush=True)
    elif quality["static_frame_sha256"]:
        print("本次点标前后录到的游戏画面完全相同。", flush=True)
    return final
