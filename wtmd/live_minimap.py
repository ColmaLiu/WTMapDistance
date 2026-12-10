"""Select matching crops from time-stamped full frames of one live marker event."""
from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

from .game_map import same_map_geometry
from .map_registration import MapRegistration
from .measurement import map_unavailable_message
from .minimap_locator import MiniMapLocator, same_minimap_view
from .models import Sample

Rect = tuple[int, int, int, int]


@dataclass
class LiveFrame:
    sample: Sample
    geometry: object
    basemap_rgb: np.ndarray | None = None
    basemap_png: bytes | None = None


@dataclass
class LocatedMap:
    rect: Rect
    map_key: str
    registration: MapRegistration
    source = "8111 全画面自动定位"

    def compatible(self, other: LocatedMap) -> bool:
        if self.map_key != other.map_key:
            return False
        return same_minimap_view(self.rect, self.registration, other.rect, other.registration)


class MapLocationError(ValueError):
    """No verified minimap viewport in the captured frame."""


def locate_frame(locator: MiniMapLocator, frame: LiveFrame) -> LocatedMap:
    snapshot = frame.sample.telemetry or {}
    key = snapshot.get("map_image_sha256")
    basemap = frame.basemap_rgb
    if not key or basemap is None:
        raise MapLocationError(map_unavailable_message(snapshot))
    rect = locator.locate(frame.sample.rgb, basemap, key)
    if rect is None or locator.registration is None:
        raise MapLocationError("已取得 8111 底图，无法在当前画面定位小地图")
    return LocatedMap(rect, key, locator.registration)


def crop(frame: LiveFrame, region: LocatedMap) -> Sample:
    x, y, w, h = region.rect
    return replace(frame.sample, rgb=np.ascontiguousarray(frame.sample.rgb[y:y+h, x:x+w]))


def prepare_event(
    locator: MiniMapLocator, before: LiveFrame, after: dict[str, LiveFrame],
) -> tuple[LocatedMap, Sample, dict[str, Sample]]:
    region = locate_frame(locator, before)
    cropped = {}
    last_problem = "按键前后的小地图位置、缩放或画面发生变化，请重新标记"
    before_map = (before.sample.telemetry or {}).get("map")
    for delay, frame in after.items():
        current_map = (frame.sample.telemetry or {}).get("map")
        if (frame.geometry != before.geometry
                or (before_map and current_map and not same_map_geometry(before_map, current_map))):
            continue
        try:
            current = locate_frame(locator, frame)
        except MapLocationError as exc:
            last_problem = str(exc)
            continue
        if region.compatible(current):
            # Always slice at the same origin, including any subpixel fit jitter.
            cropped[delay] = crop(frame, region)
    if not cropped:
        raise MapLocationError(last_problem)
    return region, crop(before, region), cropped
