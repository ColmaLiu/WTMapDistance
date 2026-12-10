from __future__ import annotations

from math import hypot

import cv2
import numpy as np

from .models import MarkerCandidate


YELLOW_HSV_LOWER = (18, 180, 165)
YELLOW_HSV_UPPER = (42, 255, 255)
MARKER_MATCH_RADIUS_PX = 3.0
MIN_MARKER_SCORE = 3.0


def _restore_marker_rings(hsv: np.ndarray, strong: np.ndarray) -> None:
    # JPEG chroma subsampling can mute an entire section of a one-pixel ring.
    # Restore soft yellow only for a round outline enclosing an exclamation
    # stroke and dot, with clear space on both sides of that stroke.
    soft = cv2.inRange(hsv, (16, 90, 115), (44, 255, 255))
    contours, _ = cv2.findContours(soft, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    scale = max(strong.shape[1] / 479.0, 0.5)
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if (not 8 * scale <= min(w, h) <= max(w, h) <= 48 * scale
                or not 0.73 <= w / h <= 1.35 or cv2.contourArea(contour) < 0.55 * w * h):
            continue
        seed = strong[y:y+h, x:x+w]
        if not np.any(seed):
            continue
        patch = soft[y:y+h, x:x+w]
        glyph = cv2.resize(patch, (25, 25), interpolation=cv2.INTER_AREA)
        stroke, dot = glyph[7:14, 11:14], glyph[15:18, 10:15]
        left, right = glyph[7:17, 5:9], glyph[7:17, 16:20]
        if stroke.mean() >= 120 and dot.mean() >= 45 and max(left.mean(), right.mean()) <= 65:
            cv2.bitwise_or(seed, patch, dst=seed)


def yellow_mask(rgb: np.ndarray) -> np.ndarray:
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    lower = np.array(YELLOW_HSV_LOWER, dtype=np.uint8)
    upper = np.array(YELLOW_HSV_UPPER, dtype=np.uint8)
    mask = cv2.inRange(hsv, lower, upper)
    _restore_marker_rings(hsv, mask)
    kernel = np.ones((2, 2), np.uint8)
    # Opposite anchors keep an even-sized closing kernel from translating
    # every reported HUD point one pixel to the right and down.
    dilated = cv2.dilate(mask, kernel, anchor=(1, 1))
    return cv2.erode(dilated, kernel, anchor=(0, 0))


def _occluded_marker_ring(mask, contour, width, height, area):
    """Recover the center of a broken ring when the exclamation is still visible."""
    if area > 0.45 * width * height or not 0.8 <= width / height <= 1.25:
        return None
    (cx, cy), radius = cv2.minEnclosingCircle(contour)
    hull = cv2.convexHull(contour)
    if cv2.contourArea(hull) < 0.80 * np.pi * radius**2:
        return None
    # An overlapping player arrow can hide the bottom arc. Its outline no
    # longer encloses any area, and the contour centroid moves up the HUD.
    # Verify the stroke, dot and empty flanks inside the estimated circle
    # before allowing its hull to represent the marker.
    if min(cx - radius, cy - radius) < 0 or cx + radius >= mask.shape[1] or cy + radius >= mask.shape[0]:
        return None

    def coverage(left, top, right, bottom):
        patch = mask[round(cy + top * radius):round(cy + bottom * radius) + 1,
                     round(cx + left * radius):round(cx + right * radius) + 1]
        return float(np.count_nonzero(patch)) / patch.size

    if (coverage(-.10, -.38, .10, .08) < .60 or coverage(-.14, .22, .14, .46) < .15
            or coverage(-.62, -.38, -.32, .12) > .20 or coverage(.32, -.38, .62, .12) > .20):
        return None
    return hull, (cx, cy)


def detect_marker_candidates(rgb: np.ndarray) -> list[MarkerCandidate]:
    mask = yellow_mask(rgb)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    scale = max(rgb.shape[1] / 479.0, 0.5)
    candidates: list[MarkerCandidate] = []
    for contour in contours:
        area = float(cv2.contourArea(contour))
        _, _, width, height = cv2.boundingRect(contour)
        if not (8 * scale <= width <= 48 * scale and 8 * scale <= height <= 48 * scale):
            continue
        if area < 18 * scale * scale:
            continue
        aspect = width / max(height, 1)
        if not 0.45 <= aspect <= 1.65:
            continue
        ring = _occluded_marker_ring(mask, contour, width, height, area)
        if ring is not None:
            contour, (center_x, center_y) = ring
            area = float(cv2.contourArea(contour))
        else:
            moments = cv2.moments(contour)
            center_x = moments["m10"] / moments["m00"]
            center_y = moments["m01"] / moments["m00"]
        perimeter = cv2.arcLength(contour, True)
        circularity = 4.0 * np.pi * area / max(perimeter * perimeter, 1.0)
        fill = area / max(width * height, 1)
        size_score = max(0.0, 1.0 - abs(max(width, height) / scale - 28.0) / 28.0)
        aspect_score = max(0.0, 1.0 - abs(1.0 - aspect))
        score = 1.8 * size_score + aspect_score + min(circularity, 1.0) + 0.3 * fill
        candidates.append(MarkerCandidate(center_x, center_y, width, height, area, score))
    return sorted(candidates, key=lambda item: item.score, reverse=True)


def select_new_marker(
    before: list[MarkerCandidate],
    after: list[MarkerCandidate],
    match_radius_px: float = MARKER_MATCH_RADIUS_PX,
) -> MarkerCandidate | None:
    changed: list[MarkerCandidate] = []
    for candidate in after:
        nearest = min(
            (hypot(candidate.x - old.x, candidate.y - old.y) for old in before),
            default=float("inf"),
        )
        if nearest > match_radius_px and candidate.score >= MIN_MARKER_SCORE:
            changed.append(candidate)
    if changed:
        return max(changed, key=lambda item: item.score)
    return None


def _regular_line_spacing(gray: np.ndarray) -> float | None:
    """Measure one grid axis from long, evenly spaced bright or dark lines."""
    length = gray.shape[0]
    if length < 32:
        return None
    offset = max(2, round(length / 160))
    center = gray[offset:-offset].astype(np.float32)
    contrast = center - (gray[:-2*offset].astype(np.float32) + gray[2*offset:]) * 0.5
    profile = np.median(contrast, axis=1)
    best_quality = 0.0
    best_pitch = None
    for sign in (-1, 1):
        signal = profile * sign
        threshold = max(4.0, float(np.percentile(signal, 99)) * 0.30)
        peaks = []
        # Collapse a thick line to one center before testing periodicity.
        indices = np.flatnonzero(signal > threshold)
        groups = np.split(indices, np.flatnonzero(np.diff(indices) > 1) + 1)
        for group in groups:
            if 0 < len(group) <= 2 * offset:
                peaks.append(float(np.average(group, weights=signal[group])))
        if len(peaks) < 4:
            continue
        peaks = np.asarray(peaks)
        for i, start in enumerate(peaks):
            for pitch in peaks[i+1:] - start:
                if not max(10, length / 30) <= pitch <= length / 3:
                    continue
                slots = np.rint((peaks - start) / pitch)
                keep = np.abs(peaks - start - slots * pitch) <= max(1.5, 0.025 * pitch)
                lines, numbers = peaks[keep], slots[keep]
                # Require consecutive lines over most of the observed axis.
                if (len(lines) < 4 or lines[-1] - lines[0] < length * 0.55
                        or not np.all(np.diff(numbers) == 1)):
                    continue
                fitted, intercept = np.polyfit(numbers, lines, 1)
                residual = np.max(np.abs(lines - (intercept + numbers * fitted)))
                if residual > max(1.0, 0.02 * fitted):
                    continue
                strength = np.median(signal[np.rint(lines).astype(int)])
                quality = len(lines) * float(strength) / (1 + residual / fitted)
                if quality > best_quality:
                    best_pitch, best_quality = float(fitted), quality
    return best_pitch


def detect_regular_grid(rgb: np.ndarray) -> tuple[float, float] | None:
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    x_pitch, y_pitch = _regular_line_spacing(gray.T), _regular_line_spacing(gray)
    if x_pitch is None or y_pitch is None:
        return None
    return x_pitch, y_pitch


def detect_grid_spacing(rgb: np.ndarray) -> float | None:
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    gray = cv2.GaussianBlur(gray, (3, 3), 0)
    edges = cv2.Canny(gray, 35, 100)
    min_length = int(min(rgb.shape[:2]) * 0.45)
    lines = cv2.HoughLinesP(
        edges,
        1,
        np.pi / 180,
        threshold=max(30, min_length // 4),
        minLineLength=min_length,
        maxLineGap=12,
    )
    if lines is None:
        return None
    vertical: list[float] = []
    horizontal: list[float] = []
    for x1, y1, x2, y2 in lines[:, 0]:
        dx, dy = abs(x2 - x1), abs(y2 - y1)
        if dx <= 4 and dy >= min_length:
            vertical.append((x1 + x2) / 2.0)
        elif dy <= 4 and dx >= min_length:
            horizontal.append((y1 + y2) / 2.0)

    def representative(values: list[float]) -> list[float]:
        result: list[float] = []
        for value in sorted(values):
            if not result or value - result[-1] > 5:
                result.append(value)
            else:
                result[-1] = (result[-1] + value) / 2.0
        return result

    spacings: list[float] = []
    for values in (representative(vertical), representative(horizontal)):
        diffs = np.diff(values)
        spacings.extend(float(item) for item in diffs if 25 <= item <= 140)
    if not spacings:
        return None
    median = float(np.median(spacings))
    close = [value for value in spacings if abs(value - median) <= max(8, median * 0.18)]
    return float(np.median(close or spacings))


def annotate_detection(
    rgb: np.ndarray,
    candidates: list[MarkerCandidate],
    selected: MarkerCandidate | None,
    player: tuple[float, float] | None,
) -> np.ndarray:
    image = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    for candidate in candidates:
        x = round(candidate.x - candidate.width / 2)
        y = round(candidate.y - candidate.height / 2)
        color = (0, 255, 0) if candidate == selected else (0, 180, 255)
        cv2.rectangle(image, (x, y), (x + candidate.width, y + candidate.height), color, 2)
    if player:
        cv2.drawMarker(image, (round(player[0]), round(player[1])), (255, 255, 255), cv2.MARKER_CROSS, 18, 2)
    return image
