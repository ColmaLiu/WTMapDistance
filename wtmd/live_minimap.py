"""Select matching crops from time-stamped full frames of one live marker event."""
from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

from .detection import detect_marker_candidates, select_new_marker
from .game_map import same_map_geometry
from .map_registration import MapRegistration
from .measurement import (LIVE_POST_DELAYS_MS, FrameDetection, best_marker_frame, confirmed_marker_pair,
                          map_unavailable_message, measure_marker)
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


def prepare_map_cache(locator, registrar, frame: LiveFrame, cancelled) -> bool:
    """Prepare terrain caches without requiring a player or a squad marker."""
    if cancelled.is_set():
        return False
    try:
        region = locate_frame(locator, frame)
    except MapLocationError:
        return False  # Loading screens and hidden minimaps will be tried again.
    if cancelled.is_set():
        return False
    return registrar.prepare(frame.basemap_rgb, region.map_key)


def analyze_preview(locator, registrar, frame: LiveFrame):
    """Keep all access to the shared terrain caches on the vision worker."""
    region = locate_frame(locator, frame)
    sample = crop(frame, region)
    candidates = detect_marker_candidates(sample.rgb)
    measurement = None
    if candidates:
        measurement = measure_marker(sample.rgb, candidates[0], telemetry=sample.telemetry,
                                     map_rgb=frame.basemap_rgb, registration_cache=registrar)
    return region, sample, candidates, measurement


@dataclass
class ScannedFrame:
    sample: Sample
    basemap: np.ndarray
    detection: FrameDetection


@dataclass
class MarkerReading:
    frame: ScannedFrame
    measurement: dict


class MarkerScan:
    """One hotkey, processed in capture order on the vision worker or during replay."""

    def __init__(self, locator, registrar, before, vehicle_view=None):
        self.locator = locator
        self.registrar = registrar
        self.vehicle_view = vehicle_view
        self.region = locate_frame(locator, before)
        self.geometry = before.geometry
        self.baseline = crop(before, self.region)
        self.before = detect_marker_candidates(self.baseline.rgb)
        self.frames: dict[str, ScannedFrame] = {}
        self.confirmed: MarkerReading | None = None
        self.problem = "按键前后的小地图位置、缩放或画面发生变化，请重新标记"

    def add(self, key: str, frame: LiveFrame) -> MarkerReading | None:
        before_map = (self.baseline.telemetry or {}).get("map")
        current_map = (frame.sample.telemetry or {}).get("map")
        if (frame.geometry != self.geometry or
                (before_map and current_map and not same_map_geometry(before_map, current_map))):
            return None
        try:
            current = locate_frame(self.locator, frame)
        except MapLocationError as exc:
            self.problem = str(exc)
            return None
        if not self.region.compatible(current):
            return None
        # Slice all verified frames at the baseline origin to avoid one-pixel jitter.
        sample = crop(frame, self.region)
        candidates = detect_marker_candidates(sample.rgb)
        selected = select_new_marker(self.before, candidates)
        self.frames[key] = ScannedFrame(sample, frame.basemap_rgb, FrameDetection(key, candidates, selected))
        if self.confirmed is None and selected and self._stable_pair(key):
            reading = self._measure_best()
            if reading.measurement["distance_m"] is not None:
                self.confirmed = reading
                return reading
        return None

    def _stable_pair(self, key):
        # A skipped slot, duplicate capture or competing new marker cannot confirm a result early.
        delay = int(key)
        if delay not in LIVE_POST_DELAYS_MS[1:]:
            return False
        previous = self.frames.get(str(LIVE_POST_DELAYS_MS[LIVE_POST_DELAYS_MS.index(delay)-1]))
        current = self.frames[key]
        if previous is None or previous.sample.end >= current.sample.start:
            return False
        return confirmed_marker_pair(self.before, (f.detection for f in self.frames.values()),
                                     previous.detection, current.detection)

    def _measure_best(self) -> MarkerReading | None:
        best = best_marker_frame(f.detection for f in self.frames.values())
        if best is None:
            return None
        frame = self.frames[best.key]
        result = measure_marker(frame.sample.rgb, best.selected, telemetry=frame.sample.telemetry,
                                map_rgb=frame.basemap, registration_cache=self.registrar,
                                replay_vehicle_view=self.vehicle_view)
        return MarkerReading(frame, result)

    def finish(self) -> MarkerReading | None:
        if not self.frames:
            raise MapLocationError(self.problem)
        return self.confirmed or self._measure_best()
