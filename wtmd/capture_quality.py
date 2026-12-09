"""Pixel observations for a minimap event, independent of game state."""
import hashlib
from dataclasses import dataclass

import numpy as np


class FrameStats:
    def __init__(self):
        self.count = 0
        self.digests = set()
        self.blank_frames = []

    def add(self, key: str, rgb: np.ndarray) -> bool:
        self.count += 1
        pixels = np.ascontiguousarray(rgb)
        digest = hashlib.sha256(str(pixels.shape).encode("ascii"))
        digest.update(memoryview(pixels))
        self.digests.add(digest.hexdigest())
        blank = int(pixels.max()) <= 6 or int(np.ptp(pixels)) <= 3
        if blank:
            self.blank_frames.append(key)
        return blank

    def report(self) -> dict:
        static = self.count >= 2 and len(self.digests) == 1 and not self.blank_frames
        return {"frames": self.count, "unique_roi_frames": len(self.digests),
                "static_roi_sha256": next(iter(self.digests)) if static else None,
                "repeated_across_events": False}


@dataclass
class StaticSequence:
    """Compare consecutive static events in one run, allowing quick repeat presses."""
    digest: str | None = None
    first_at: float | None = None

    def observe(self, digest: str | None, at: float | None) -> bool:
        if digest is None or at is None or self.digest != digest or self.first_at is None or at < self.first_at:
            self.digest, self.first_at = digest, at
            return False
        return at - self.first_at >= 3.0
