"""Locate the game minimap in recorded client JPEGs using frame-matched map data."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

from .game_map import load_recorded_map
from .map_registration import MapRegistration
from .minimap_locator import same_minimap_view
from .replay_io import event_file


@dataclass
class _Reference:
    box: tuple[int, int, int, int]
    full_size: tuple[int, int]
    telemetry: dict
    transform: MapRegistration


def _same_view(reference, box, full_size, snap, transform):
    return (full_size == reference.full_size and snap.get("map") == reference.telemetry.get("map")
            and snap.get("map_image_sha256") == reference.telemetry.get("map_image_sha256")
            and same_minimap_view(reference.box, reference.transform, box, transform))


class FullFrameReplay:
    def __init__(self, folder: Path, manifest: dict, locator):
        self.folder = folder
        self.full_dir = event_file(folder, "full")
        self.manifest = manifest
        self.locator = locator
        self.reference: _Reference | None = None
        self.frames = {}

    def read(self, key, entry):
        prior = self.frames.get(key)
        if prior and prior["status"] != "located":
            return None
        info = self.frames.setdefault(key, {"status": "no_full_frame"})
        if key not in self.manifest:
            return None
        snap = entry.get("telemetry")
        rgb = load_recorded_map(self.folder, snap)
        info["path"] = self.manifest[key]["path"]
        if rgb is None:
            info["status"] = "no_verified_map"
            return None
        digest = info["map_image_sha256"] = snap["map_image_sha256"]
        with Image.open(event_file(self.full_dir, f"{key}.jpg")) as image:
            if image.format != "JPEG":
                raise ValueError(f"{key} 完整画面格式错误")
            full_size = image.size
            full = np.asarray(image.convert("RGB"))
        if prior is None:
            box = self.locator.locate(full, rgb, digest)
            fit = self.locator.registration
            if box is None or fit is None:
                info["status"] = "map_not_located"
                return None
            box = tuple(map(int, box))
            x, y, w, h = box
            if min(x, y) < 0 or min(w, h) < 1 or x + w > full_size[0] or y + h > full_size[1]:
                raise ValueError("自动定位的小地图超出截图范围")
            info.update(located_xywh=box, map_origin_xy=fit.origin_xy, map_size_px=fit.size_px)
            if key == "baseline":
                self.reference = _Reference(box, full_size, snap, fit)
            if key.startswith("after-"):
                if self.reference is None:
                    info["status"] = "no_located_baseline"
                    return None
                if not _same_view(self.reference, box, full_size, snap, fit):
                    info["status"] = "map_view_changed"
                    return None
                # A locator can jitter by one pixel on a stable HUD. Keep one
                # fixed client-space crop for both sides of marker comparison.
                box = self.reference.box
            info.update(status="located", crop_xywh=box)
        x, y, w, h = info["crop_xywh"]
        return full[y:y+h, x:x+w].copy()
