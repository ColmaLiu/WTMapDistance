"""Locate a War Thunder 8111 terrain image inside a possibly cropped HUD minimap."""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass(frozen=True)
class MapRegistration:
    # Both quantities refer to the uncropped full map, expressed in ROI pixels.
    origin_xy: tuple[float, float]
    size_px: tuple[float, float]
    inliers: int
    median_error_px: float

    def project(self, normalized_xy: tuple[float, float]) -> tuple[float, float]:
        return (self.origin_xy[0] + normalized_xy[0] * self.size_px[0],
                self.origin_xy[1] + normalized_xy[1] * self.size_px[1])

    def meters_per_pixel(self, world_size_m: tuple[float, float]) -> tuple[float, float]:
        return world_size_m[0] / self.size_px[0], world_size_m[1] / self.size_px[1]


def _gray_preview(rgb: np.ndarray, max_dimension: int = 704) -> np.ndarray:
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    factor = max_dimension / max(gray.shape)
    if factor < 1:
        gray = cv2.resize(gray, None, fx=factor, fy=factor, interpolation=cv2.INTER_AREA)
    return gray


def _fit(base_points, hud_points, base_shape, hud_shape, original_shape, *, full_window=False):
    # First fit a full affine transform: rotation, reflection and shear must
    # not silently become an accepted north-up projection.
    affine, mask = cv2.estimateAffine2D(base_points, hud_points, ransacReprojThreshold=2.0)
    if affine is None:
        return None
    support = mask.ravel().astype(bool)
    if support.sum() < max(16, (0.25 if full_window else 0.45) * len(support)):
        return None
    base = base_points[support]
    hud = hud_points[support]
    if (affine[0, 0] <= 0 or affine[1, 1] <= 0
            or abs(affine[0, 1]) > 0.012 * affine[1, 1]
            or abs(affine[1, 0]) > 0.012 * affine[0, 0]):
        return None
    # A minimap can occupy a tiny part of the whole game window. Screen
    # discovery checks the coverage within the matched patch itself and
    # separately verifies visible terrain along each edge of the viewport.
    span = np.ptp(hud, axis=0)
    area = cv2.contourArea(cv2.convexHull(hud))
    if full_window and (min(span) < 28 or area < 0.3 * np.prod(span)):
        return None
    if not full_window and area < 0.14 * np.prod(hud_shape):
        return None

    # Fit independently along both axes after rejecting inconsistent matches.
    # Use subpixel feature centers and the half-pixel convention of cv2.resize.
    base_mean, hud_mean = base.mean(axis=0), hud.mean(axis=0)
    centered = base - base_mean
    slopes = (centered * (hud - hud_mean)).sum(axis=0) / (centered**2).sum(axis=0)
    offset = hud_mean - slopes * base_mean
    errors = np.linalg.norm(hud - (base * slopes + offset), axis=1)
    if np.median(errors) > 1.0 or np.quantile(errors, 0.90) > 2.0:
        return None
    native = np.asarray(original_shape[::-1]) / np.asarray(hud_shape[::-1])
    origin = (offset - 0.5 * slopes + 0.5) * native - 0.5
    size = slopes * np.asarray(base_shape[::-1]) * native
    fit = MapRegistration(tuple(map(float, origin)), tuple(map(float, size)), int(support.sum()),
                          float(np.median(errors) * native.max()))
    return fit, hud


def _anchors(hud: np.ndarray, points: np.ndarray) -> list:
    # Keep reference patches from spatially distributed *terrain matches*.
    # A grid or stable HUD decoration on its own cannot validate the cache.
    cells = {}
    height, width = hud.shape
    for x, y in np.rint(points).astype(int):
        if 7 <= x < width - 7 and 7 <= y < height - 7:
            cell = (6 * x // width, 6 * y // height)
            if cell not in cells:
                patch = hud[y-7:y+8, x-7:x+8]
                if patch.std() >= 6:
                    cells[cell] = (x, y, patch.copy())
    return list(cells.values())


class MapRegistrar:
    """Cache one game's basemap features, checking current terrain on every measurement."""

    def __init__(self) -> None:
        self._sift = cv2.SIFT_create(nfeatures=1800, contrastThreshold=0.012)
        self._matcher = cv2.BFMatcher(cv2.NORM_L2)
        self._key = None
        self._fit = None
        self._anchors = []

    def prepare(self, basemap_rgb: np.ndarray | None, map_key: str) -> bool:
        """Cache terrain features; the projection is fitted on a measurement's own frame."""
        if not map_key:
            return False
        if map_key != self._key:
            self._fit = None
            self._anchors = []
            if basemap_rgb is None or min(basemap_rgb.shape[:2]) < 32:
                self._key = None
                return False
            base = _gray_preview(basemap_rgb)
            self._base_points, self._base_descriptors = self._sift.detectAndCompute(base, None)
            self._base_shape = base.shape
            self._key = map_key
        return self._base_descriptors is not None and len(self._base_descriptors) >= 16

    def register(self, roi_rgb: np.ndarray, basemap_rgb: np.ndarray | None,
                 map_key: str) -> MapRegistration | None:
        if min(roi_rgb.shape[:2]) < 32 or not self.prepare(basemap_rgb, map_key):
            return None

        hud = _gray_preview(roi_rgb)
        if (self._fit is not None and self._roi_shape == roi_rgb.shape[:2]
                and len(self._anchors) >= 8):
            stable = sum(cv2.matchTemplate(hud[y-7:y+8, x-7:x+8], patch,
                                           cv2.TM_CCOEFF_NORMED)[0, 0] >= 0.97
                         for x, y, patch in self._anchors)
            if stable >= 0.70 * len(self._anchors):
                return self._fit

        self._fit = None
        points, descriptors = self._sift.detectAndCompute(hud, None)
        if descriptors is None or len(descriptors) < 16:
            return None
        pairs = self._matcher.knnMatch(descriptors, self._base_descriptors, k=2)
        # Each map location gets one vote, even if SIFT found several
        # orientations or many similar icons in the HUD match the same feature.
        locations = {}
        for first, second in pairs:
            if first.distance < 0.75 * second.distance:
                xy = self._base_points[first.trainIdx].pt
                if xy not in locations or first.distance < locations[xy].distance:
                    locations[xy] = first
        if len(locations) < 16:
            return None
        base_xy = np.float32(list(locations))
        hud_xy = np.float32([points[m.queryIdx].pt for m in locations.values()])
        result = _fit(base_xy, hud_xy, self._base_shape, hud.shape, roi_rgb.shape[:2])
        if result is None:
            return None
        self._fit, support = result
        self._roi_shape = roi_rgb.shape[:2]
        self._anchors = _anchors(hud, support)
        return self._fit
