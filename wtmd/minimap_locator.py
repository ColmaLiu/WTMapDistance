"""Find the visible War Thunder minimap viewport inside a full client RGB frame."""
from __future__ import annotations

from math import ceil, dist

import cv2
import numpy as np

from .map_registration import MapRegistration, _anchors, _fit, _gray_preview


def same_minimap_rect(first, second):
    if first is None or second is None:
        return False
    x, y, w, h = first
    u, v, s, t = second
    return max(abs(x-u), abs(y-v), abs(x+w-u-s), abs(y+h-v-t)) <= 2


def same_minimap_view(first_rect, first_fit, second_rect, second_fit):
    """Check that a pixel in the first viewport still denotes the same terrain."""
    if not same_minimap_rect(first_rect, second_rect):
        return False
    if first_fit is None or second_fit is None:
        return False
    x, y, w, h = first_rect
    for point in ((x, y), (x+w-1, y+h-1)):
        normalized = tuple((v-origin)/size for v, origin, size in
                           zip(point, first_fit.origin_xy, first_fit.size_px))
        if dist(point, second_fit.project(normalized)) > 3:
            return False
    return True


def _axis_limits(observed, expected, inner_start, inner_end):
    """Find the connected span of columns containing correlated terrain.

    Compare detail *along* each column so a sharp viewport boundary is not
    smeared by a horizontal filter. Repeat on transposed images for the rows.
    """
    obs = np.ascontiguousarray(observed[inner_start:inner_end], dtype=np.float32)
    ref = np.ascontiguousarray(expected[inner_start:inner_end], dtype=np.float32)
    if len(obs) < 20:
        return None
    # Local contrast removes the HUD's tint and the translucent background.
    # Limit the influence of text, markers or grid lines crossing a column.
    obs = np.clip(obs - cv2.GaussianBlur(obs, (1, 13), 0), -24, 24)
    ref = np.clip(ref - cv2.GaussianBlur(ref, (1, 13), 0), -24, 24)
    def correlation(a, b):
        norm = np.sqrt(np.sum(a*a, axis=0) * np.sum(b*b, axis=0))
        return np.sum(a*b, axis=0) / np.maximum(norm, 1), norm

    score, norm = correlation(obs, ref)
    # The HUD scale or a bright scene behind a translucent map can obscure
    # part of an edge. Compare separate strips so the remaining terrain can
    # support that edge. Discount strip scores, which use fewer samples.
    strips = min(8, len(obs) // 40)
    if strips >= 3:
        local = [correlation(a, b)[0] for a, b in
                 zip(np.array_split(obs, strips), np.array_split(ref, strips))]
        score = np.maximum(score, np.quantile(local, .6, axis=0) - .12)
    good = ((score >= 0.23) & (norm > len(obs)*2)).astype(np.uint8)[None, :]
    # Text can occlude a few adjacent columns. Do not bridge distinct regions.
    opened = cv2.morphologyEx(good, cv2.MORPH_OPEN, np.ones((1, 3), np.uint8))
    max_gap = max(3, min(15, round(len(obs) * .05))) | 1
    closed = cv2.morphologyEx(opened, cv2.MORPH_CLOSE, np.ones((1, max_gap), np.uint8))
    starts, = np.where(np.diff(np.r_[0, closed[0], 0].astype(int)) == 1)
    ends, = np.where(np.diff(np.r_[0, closed[0], 0].astype(int)) == -1)
    if not len(starts):
        return None
    i = int(np.argmax(ends - starts))
    start, end = int(starts[i]), int(ends[i])
    if end-start < 28 or good[0, start:end].mean() < .65 or np.median(score[start:end]) < .48:
        return None
    # Closing bridges HUD labels, but can also join a few accidental matches
    # immediately outside a cropped viewport. Locate the change from noise to
    # sustained terrain agreement within each end of the connected component.
    middle = (start + end) // 2
    evidence = score - .4 * np.median(score[start:end])
    if start > 0:
        start += int(np.argmin(np.r_[0, np.cumsum(evidence[start:middle])]))
    if end < len(score):
        end -= int(np.argmin(np.r_[0, np.cumsum(evidence[middle:end][::-1])]))
    return start, end


def _viewport_limits(observed, expected, inner_x, inner_y):
    def supported_axis(image, reference, strip, landmarks):
        span = _axis_limits(image, reference, *strip)
        if span and span[0] <= landmarks[0] < landmarks[1] <= span[1]:
            return span
        return None

    xs = supported_axis(observed, expected, inner_y, inner_x)
    ys = supported_axis(observed.T, expected.T, inner_x, inner_y)
    # The landmark strip can miss terrain along one edge of a translucent HUD.
    # Use the wider verified span to remeasure the other axis from the pixels.
    width = xs[1] - xs[0] if xs else 0
    height = ys[1] - ys[0] if ys else 0
    if height > width:
        xs = supported_axis(observed, expected, ys, inner_x) or xs
    elif width > height:
        ys = supported_axis(observed.T, expected.T, xs, inner_y) or ys
    return xs, ys


class MiniMapLocator:
    """Full-window terrain search with current-frame checks of the visible edges."""

    def __init__(self):
        self.registration: MapRegistration | None = None
        self._map_key = None
        self._map_features = cv2.SIFT_create(nfeatures=1800, contrastThreshold=.012)
        self._scene_features = cv2.SIFT_create(contrastThreshold=.015)
        self._matcher = cv2.BFMatcher(cv2.NORM_L2)
        self._rect = None
        self._screen_shape = None

    def _match_level(self, base, points, base_descriptors, scene, scene_points, descriptors, full):
        if base_descriptors is None or len(base_descriptors) < 16:
            return None
        pairs = self._matcher.knnMatch(base_descriptors, descriptors, k=2)
        by_location = {}
        for first, second in pairs:
            if first.distance < .75 * second.distance:
                pt = scene_points[first.trainIdx].pt
                if pt not in by_location or first.distance < by_location[pt].distance:
                    by_location[pt] = first
        if len(by_location) < 16:
            return None
        src = np.float32([points[m.queryIdx].pt for m in by_location.values()])
        dst = np.float32(list(by_location))
        result = _fit(src, dst, base.shape, scene.shape, full.shape[:2], full_window=True)
        if result is None:
            return None
        fit, support = result
        factor = np.asarray(full.shape[1::-1]) / np.asarray(scene.shape[::-1])
        return fit, (support + .5) * factor - .5

    def _discover(self, full):
        scene = _gray_preview(full, max_dimension=1152)
        # A detailed battlefield can exhaust a global SIFT budget before any
        # lower-contrast terrain on the HUD is selected. Reserve features in
        # every part of the window, including HUDs that straddle cell edges.
        cells = {}
        for point in self._scene_features.detect(scene, None):
            cell = (int(point.pt[0]) // 160, int(point.pt[1]) // 160)
            cells.setdefault(cell, []).append(point)
        scene_points = [point for group in cells.values()
                        for point in sorted(group, key=lambda p: -p.response)[:180]]
        scene_points, descriptors = self._scene_features.compute(scene, scene_points)
        if descriptors is None or len(descriptors) < 16:
            return None
        # Fine terrain detail can disappear on a small HUD. Match a second
        # basemap scale when full-detail descriptors have insufficient support.
        for base, points, base_descriptors in self._levels:
            result = self._match_level(base, points, base_descriptors, scene,
                                       scene_points, descriptors, full)
            if result is not None:
                return result
        return None

    def _visible_rect(self, full, fit, support):
        # Clip the projected full-map extent to the client. This bounds the
        # comparison only; the actual viewport may display a much smaller crop.
        height, width = full.shape[:2]
        ox, oy = fit.origin_xy
        sx, sy = fit.size_px
        x, y = max(0, ceil(ox)), max(0, ceil(oy))
        right, bottom = min(width, ceil(ox+sx)), min(height, ceil(oy+sy))
        if right-x < 32 or bottom-y < 32:
            return None
        observed = _gray_preview(full[y:bottom, x:right], max_dimension=850)
        rh, rw = observed.shape
        scale = np.array([rw / (right-x), rh / (bottom-y)])
        slopes = np.asarray(fit.size_px) / self._base.shape[::-1]
        origin = (np.array([ox-x, oy-y]) + slopes*.5 + .5)*scale-.5
        ax, ay = slopes * scale
        warp = np.float64([[ax, 0, origin[0]], [0, ay, origin[1]]])
        expected = cv2.warpAffine(self._base, warp, (rw, rh), borderMode=cv2.BORDER_REPLICATE)

        points = (support - [x, y] + .5) * scale - .5
        low, high = np.rint(np.quantile(points, [.12, .88], axis=0)).astype(int)
        xl, xh = int(max(0, low[0])), int(min(rw, high[0]+1))
        yl, yh = int(max(0, low[1])), int(min(rh, high[1]+1))
        xs, ys = _viewport_limits(observed, expected, (xl, xh), (yl, yh))
        if xs is None or ys is None:
            return None
        left = x + round(xs[0]/scale[0])
        top = y + round(ys[0]/scale[1])
        right = x + round(xs[1]/scale[0])
        bottom = y + round(ys[1]/scale[1])
        return left, top, right-left, bottom-top

    def locate(self, full_rgb, basemap_rgb, map_key):
        """Return (x, y, width, height) in native client pixels, or None."""
        shape = full_rgb.shape[:2]
        if map_key != self._map_key or shape != self._screen_shape or not map_key:
            self.registration = self._rect = None
        self._screen_shape = shape
        if not map_key or min(shape) < 32:
            self.registration = self._rect = None
            return None
        if map_key != self._map_key:
            self._map_key = None
            if basemap_rgb is None or min(basemap_rgb.shape[:2]) < 32:
                return None
            self._base = _gray_preview(basemap_rgb, max_dimension=576)
            self._levels = [(base, *self._map_features.detectAndCompute(base, None))
                            for base in (self._base, cv2.pyrDown(self._base))]
            self._map_key = map_key
        if self.registration is not None and self._stable_landmarks(full_rgb):
            rect = self._visible_rect(full_rgb, self.registration, self._support)
            if same_minimap_rect(rect, self._rect):
                return self._rect
            # A moved or resized viewport requires new landmark evidence.
        self.registration = self._rect = None
        fitted = self._discover(full_rgb)
        if fitted is not None:
            fit, support = fitted
            rect = self._visible_rect(full_rgb, fit, support)
            if rect is not None:
                self.registration, self._support, self._rect = fit, support, rect
                x, y, w, h = rect
                gray = cv2.cvtColor(full_rgb[y:y+h, x:x+w], cv2.COLOR_RGB2GRAY)
                self._anchors = _anchors(gray, support - (x, y))
        return self._rect

    def _stable_landmarks(self, full):
        x, y, w, h = self._rect
        gray = cv2.cvtColor(full[y:y+h, x:x+w], cv2.COLOR_RGB2GRAY)
        stable = sum(cv2.matchTemplate(gray[v-7:v+8, u-7:u+8], patch,
                                       cv2.TM_CCOEFF_NORMED)[0, 0] >= .97
                     for u, v, patch in self._anchors)
        return len(self._anchors) >= 8 and stable >= .65 * len(self._anchors)
