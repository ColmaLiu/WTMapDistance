"""Timing and on-disk format of a game marker recording; no hooks or GUI."""
from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from time import sleep
from typing import Any, Callable

from . import __version__
from .capture_quality import FrameStats, StaticSequence

INTERVAL = 0.08
BEFORE = 0.36
AFTER = 0.72


@dataclass
class Sample:
    start: float
    end: float
    rgb: Any
    telemetry: dict | None = None
    client_rgb: Any = None
    client_jpeg: bytes | None = None


@dataclass
class Event:
    number: int
    at: float
    utc: str
    context: dict
    before: list[Sample]
    after: list[Sample] = field(default_factory=list)
    reason: str = ""
    client_frame: tuple[Sample, Any] | None = None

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

    @property
    def wants_context(self) -> bool:
        return self.pending is not None and self.pending.client_frame is None

    def mark(self, at: float, utc: str, context: dict) -> None:
        # Key callbacks can arrive while a frame is being grabbed. A frame
        # crossing the key belongs to neither side of the comparison.
        if self.pending is not None:
            self.pending.after[:] = [s for s in self.pending.after if s.end < at]
            if self.pending.client_frame and self.pending.client_frame[0].end >= at:
                self.pending.client_frame = None
            self.finish("" if at > self.pending.at + AFTER else "next_marker")
        self.count += 1
        self.pending = Event(
            self.count, at, utc, context,
            [s for s in self.history if at - BEFORE <= s.start and s.end < at],
            [s for s in self.history if at <= s.start and s.end <= at + AFTER],
        )

    def frame(self, sample: Sample) -> None:
        client, sample.client_rgb = sample.client_rgb, None
        self.history.append(sample)
        event = self.pending
        if event and sample.start >= event.at and sample.end <= event.at + AFTER:
            event.after.append(sample)
            if client is not None and event.client_frame is None:
                event.client_frame = sample, client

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
    """Publish the event directory only after every source PNG is durable to the OS."""
    import cv2

    name = f"event-{event.number:06}"
    staging, final = run / f".{name}.partial", run / name
    staging.mkdir()
    files = {}
    frames = [(f"before-{i:02}", s) for i, s in enumerate(event.before[:-1])]
    if event.before:
        frames.append(("baseline", event.before[-1]))
    frames.extend((f"after-{i:02}", s) for i, s in enumerate(event.after))
    def write_png(path, rgb):
        ok, payload = cv2.imencode(".png", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR),
                                   [cv2.IMWRITE_PNG_COMPRESSION, 1])
        if not ok:
            raise OSError(f"PNG encoding failed: {path.name}")
        path.write_bytes(payload.tobytes())

    stats = FrameStats()
    client_context = None
    full_frames = {}
    for key, s in frames:
        rgb = s.rgb
        path = staging / f"{key}.png"
        write_png(path, rgb)
        entry = files[key] = {
            "path": path.name, "shape": list(rgb.shape),
            "offset_ms": round(((s.start + s.end) / 2 - event.at) * 1000, 3),
            "capture_ms": round((s.end - s.start) * 1000, 3),
        }
        if s.telemetry is not None:
            entry["telemetry"] = s.telemetry
        if s.client_jpeg is not None:
            dest = staging / "full" / f"{key}.jpg"
            dest.parent.mkdir(exist_ok=True)
            dest.write_bytes(s.client_jpeg)
            full_frames[key] = {"path": f"full/{key}.jpg", "offset_ms": entry["offset_ms"]}
        stats.add(key, rgb)
        if event.client_frame and event.client_frame[0] is s:
            full = event.client_frame[1]
            write_png(staging / "context.png", full)
            client_context = {"path": "context.png", "frame": key, "shape": list(full.shape),
                              "offset_ms": entry["offset_ms"]}
    status, message = event.quality()
    if stats.blank_frames:
        status, message = "partial", f"{message}, blank_frame"
    mode = event.context.get("image_mode")
    if mode == "context" and client_context is None:
        status, message = "partial", f"{message}, missing_client_context"
    if mode == "full" and len(full_frames) != len(files):
        status, message = "partial", f"{message}, missing_full_frames"
    capture_status = status
    quality = stats.report()
    if history is not None:
        quality["repeated_across_events"] = history.observe(quality["static_roi_sha256"], event.at)
    if quality["repeated_across_events"]:
        status, message = "partial", f"{message}, repeated_static_roi"
    trace = {
        "schema_version": 1, "app_version": __version__, "session_kind": "recording",
        "session_id": name, "started_at": event.utc, "status": status, "message": message,
        "context": event.context, "files": files, "blank_frames": stats.blank_frames,
        "image_quality": quality, "capture_status": capture_status,
    }
    if client_context is not None:
        trace["client_context"] = client_context
    if full_frames:
        trace["full_frames"] = full_frames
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
    if quality["repeated_across_events"]:
        print("警告：跨多次标记的小地图逐像素相同；该事件已标记为可疑。请立即核对截图和游戏窗口模式。", flush=True)
    elif quality["static_roi_sha256"]:
        print("此次标记前后的小地图完全相同。请查看事件截图，确认小地图位置和游戏画面。", flush=True)
    return final
