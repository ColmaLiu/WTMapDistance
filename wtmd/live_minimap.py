"""Select matching crops from time-stamped full frames of one live marker event."""
from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

from .map_registration import MapRegistration
from .minimap_locator import MiniMapLocator, same_minimap_view
from .recorder_core import Sample

Rect = tuple[int, int, int, int]


@dataclass
class LiveFrame:
    sample: Sample
    geometry: object
    configured_roi: Rect | None
    basemap_rgb: np.ndarray | None = None


@dataclass
class LocatedMap:
    rect: Rect
    source: str
    map_key: str | None
    registration: MapRegistration | None = None

    def compatible(self, other: LocatedMap) -> bool:
        if self.source != other.source:
            return False
        if self.map_key and other.map_key and self.map_key != other.map_key:
            return False
        return same_minimap_view(self.rect, self.registration, other.rect, other.registration)


def locate_frame(locator: MiniMapLocator, frame: LiveFrame) -> LocatedMap | None:
    snapshot = frame.sample.telemetry or {}
    key = snapshot.get("map_image_sha256")
    basemap = frame.basemap_rgb
    if key and basemap is not None:
        rect = locator.locate(frame.sample.rgb, basemap, key)
        if rect is not None:
            return LocatedMap(rect, "8111 全画面自动定位", key, locator.registration)
    if frame.configured_roi is not None:
        return LocatedMap(frame.configured_roi, "配置的小地图区域（自动定位失败）", key)
    return None


def crop(frame: LiveFrame, region: LocatedMap) -> Sample:
    x, y, w, h = region.rect
    return replace(frame.sample, rgb=np.ascontiguousarray(frame.sample.rgb[y:y+h, x:x+w]))


def prepare_event(
    locator: MiniMapLocator, before: LiveFrame, after: dict[str, LiveFrame],
) -> tuple[LocatedMap, Sample, dict[str, Sample]]:
    region = locate_frame(locator, before)
    if region is None:
        raise ValueError("无法自动定位按键前的小地图，配置区域也未落在游戏画面内")
    cropped = {}
    before_map = (before.sample.telemetry or {}).get("map")
    for delay, frame in after.items():
        current_map = (frame.sample.telemetry or {}).get("map")
        if (frame.geometry != before.geometry
                or (before_map and current_map and before_map != current_map)):
            continue
        current = locate_frame(locator, frame)
        if current is not None and region.compatible(current):
            # Always slice at the same origin, including any subpixel fit jitter.
            cropped[delay] = crop(frame, region)
    if not cropped:
        raise ValueError("按键前后的小地图位置、缩放或画面发生变化，请重新标记")
    return region, crop(before, region), cropped
