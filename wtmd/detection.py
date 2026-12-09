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


def yellow_mask(rgb: np.ndarray, *, include_marker_edges: bool = True) -> np.ndarray:
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    lower = np.array(YELLOW_HSV_LOWER, dtype=np.uint8)
    upper = np.array(YELLOW_HSV_UPPER, dtype=np.uint8)
    mask = cv2.inRange(hsv, lower, upper)
    if include_marker_edges:
        _restore_marker_rings(hsv, mask)
    kernel = np.ones((2, 2), np.uint8)
    # Opposite anchors keep an even-sized closing kernel from translating
    # every reported HUD point one pixel to the right and down.
    dilated = cv2.dilate(mask, kernel, anchor=(1, 1))
    return cv2.erode(dilated, kernel, anchor=(0, 0))


def detect_marker_candidates(rgb: np.ndarray) -> list[MarkerCandidate]:
    mask = yellow_mask(rgb)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    scale = max(rgb.shape[1] / 479.0, 0.5)
    candidates: list[MarkerCandidate] = []
    for contour in contours:
        area = float(cv2.contourArea(contour))
        x, y, width, height = cv2.boundingRect(contour)
        if not (8 * scale <= width <= 48 * scale and 8 * scale <= height <= 48 * scale):
            continue
        if area < 18 * scale * scale:
            continue
        aspect = width / max(height, 1)
        if not 0.45 <= aspect <= 1.65:
            continue
        perimeter = cv2.arcLength(contour, True)
        circularity = 4.0 * np.pi * area / max(perimeter * perimeter, 1.0)
        fill = area / max(width * height, 1)
        size_score = max(0.0, 1.0 - abs(max(width, height) / scale - 28.0) / 28.0)
        aspect_score = max(0.0, 1.0 - abs(1.0 - aspect))
        score = 1.8 * size_score + aspect_score + min(circularity, 1.0) + 0.3 * fill
        moments = cv2.moments(contour)
        if moments["m00"]:
            center_x = moments["m10"] / moments["m00"]
            center_y = moments["m01"] / moments["m00"]
        else:
            center_x, center_y = x + width / 2.0, y + height / 2.0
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


def _bright_player_core(rgb, yellow, scale, exclude):
    # The player's pale core may split the yellow outline into two contours.
    # Look for a single compact light core bordered by yellow on the same frame.
    core = ((rgb.min(axis=2) > 155) & (rgb.max(axis=2) > 220)).astype(np.uint8)
    _, labels, stats, centers = cv2.connectedComponentsWithStats(core)
    radius = max(2, round(3 * scale))
    kernel = np.ones((2 * radius + 1, 2 * radius + 1), np.uint8)
    candidates = []
    for idx, (x, y, w, h, area) in enumerate(stats[1:], 1):
        if not (3 * scale <= w <= 18 * scale and 3 * scale <= h <= 18 * scale
                and 6 * scale**2 <= area <= 100 * scale**2):
            continue
        cx, cy = centers[idx]
        if exclude and hypot(cx - exclude.x, cy - exclude.y) < 16 * scale:
            continue
        left, top = max(0, x - radius), max(0, y - radius)
        region = np.s_[top:y+h+radius, left:x+w+radius]
        near = cv2.dilate((labels[region] == idx).astype(np.uint8), kernel)
        ys, xs = np.nonzero((near > 0) & (yellow[region] > 0))
        if len(xs) < max(6 * scale**2, 0.5 * area):
            continue
        rim_x, rim_y = left + xs.mean(), top + ys.mean()
        if hypot(rim_x - cx, rim_y - cy) <= 3 * scale:
            candidates.append((float((rim_x + cx) / 2), float((rim_y + cy) / 2)))
    return candidates[0] if len(candidates) == 1 else None


def detect_player_arrow(rgb: np.ndarray, exclude: MarkerCandidate | None = None) -> tuple[float, float] | None:
    mask = yellow_mask(rgb, include_marker_edges=False)
    scale = max(rgb.shape[1] / 479.0, 0.5)
    player = _bright_player_core(rgb, mask, scale, exclude)
    if player is not None:
        return player

    def find_best(candidate_mask: np.ndarray) -> tuple[float, float] | None:
        contours, _ = cv2.findContours(
            candidate_mask,
            cv2.RETR_EXTERNAL,
            cv2.CHAIN_APPROX_SIMPLE,
        )
        best: tuple[float, tuple[float, float]] | None = None
        for contour in contours:
            area = cv2.contourArea(contour)
            x, y, width, height = cv2.boundingRect(contour)
            if not (5 * scale <= width <= 24 * scale and 5 * scale <= height <= 24 * scale):
                continue
            if area > 280 * scale * scale:
                continue
            moments = cv2.moments(contour)
            if not moments["m00"]:
                continue
            center = (moments["m10"] / moments["m00"], moments["m01"] / moments["m00"])
            if exclude and hypot(center[0] - exclude.x, center[1] - exclude.y) < 20 * scale:
                continue
            perimeter = cv2.arcLength(contour, True)
            vertices = len(cv2.approxPolyDP(contour, 0.08 * perimeter, True))
            fill = area / max(width * height, 1)
            triangle_score = 2.0 if 3 <= vertices <= 5 else 0.0
            score = triangle_score + min(area / (90 * scale * scale), 1.5) + fill
            if best is None or score > best[0]:
                best = (score, center)
        return best[1] if best else None

    player = find_best(mask)
    if player is not None:
        return player

    # A blue vehicle icon can split the yellow arrow outline into two short
    # strokes. Merge only vertically close strokes after normal detection fails.
    kernel_width = max(2, round(3 * scale))
    kernel_height = max(3, round(4 * scale))
    merged = cv2.morphologyEx(
        mask,
        cv2.MORPH_CLOSE,
        np.ones((kernel_height, kernel_width), np.uint8),
    )
    return find_best(merged)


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
