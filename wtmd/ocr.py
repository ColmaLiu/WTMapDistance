from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

import cv2
import numpy as np
import pytesseract
from pytesseract import TesseractError

from .paths import resource_path


SCALE_PATTERN = re.compile(r"(?P<value>\d+(?:[.,]\d+)?)\s*(?P<unit>km|m)?", re.IGNORECASE)


def parse_scale_text(text: str) -> float | None:
    compact = text.replace("O", "0").replace("o", "0")
    matches = list(SCALE_PATTERN.finditer(compact))
    if not matches:
        return None
    match = max(matches, key=lambda item: len(item.group("value")))
    value = float(match.group("value").replace(",", "."))
    unit = match.group("unit")
    if unit and unit.casefold() == "km":
        value *= 1000.0
    if not unit and value > 1000:
        return None
    return value if 10 <= value <= 10000 else None


def find_tesseract() -> str | None:
    candidates = [resource_path("resources/tesseract/tesseract.exe")]
    conda_prefix = os.environ.get("CONDA_PREFIX")
    if conda_prefix:
        candidates.extend(
            [
                Path(conda_prefix) / "Library" / "bin" / "tesseract.exe",
                Path(conda_prefix) / "Scripts" / "tesseract.exe",
            ]
        )
    discovered = shutil.which("tesseract")
    if discovered:
        candidates.append(Path(discovered))
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def isolate_scale_text(rgb: np.ndarray, right_ratio: float = 0.975) -> np.ndarray:
    height, width = rgb.shape[:2]
    crop_left = int(width * 0.78)
    # Recording overlays are anchored to the extreme bottom-right and can be
    # read as extra digits. The game's scale label ends before this edge band.
    crop_right = max(crop_left + 1, int(width * right_ratio))
    crop = rgb[int(height * 0.925) : height, crop_left:crop_right]
    gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
    scale = max(width / 479.0, 0.5)
    kernel_size = max(9, round(19 * scale))
    if kernel_size % 2 == 0:
        kernel_size += 1
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (kernel_size, kernel_size))
    blackhat = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, kernel)
    _, foreground = cv2.threshold(blackhat, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    text = cv2.bitwise_not(foreground)
    text = cv2.copyMakeBorder(text, 14, 14, 14, 14, cv2.BORDER_CONSTANT, value=255)
    return cv2.resize(text, None, fx=8, fy=8, interpolation=cv2.INTER_CUBIC)


def read_scale_meters(rgb: np.ndarray) -> tuple[float | None, str]:
    executable = find_tesseract()
    if not executable:
        return None, "未找到环境内的 Tesseract"
    pytesseract.pytesseract.tesseract_cmd = executable
    tessdata = Path(executable).parent / "tessdata"
    if tessdata.is_dir():
        os.environ["TESSDATA_PREFIX"] = str(tessdata)
    texts: list[str] = []
    try:
        for right_ratio in (0.975, 0.93):
            text = pytesseract.image_to_string(
                isolate_scale_text(rgb, right_ratio),
                config="--psm 7 -c tessedit_char_whitelist=0123456789.mMkK",
                timeout=2,
            ).strip()
            texts.append(text)
            value = parse_scale_text(text)
            if value is not None:
                return value, text
    except (TesseractError, RuntimeError, OSError) as exc:
        return None, f"Tesseract 运行失败: {exc}"
    return None, " / ".join(filter(None, texts))


def detect_scale_bar_length(rgb: np.ndarray) -> float | None:
    height, width = rgb.shape[:2]
    crop_x = int(width * 0.78)
    crop_y = int(height * 0.88)
    crop = rgb[crop_y:height, crop_x:width]
    gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
    scale = max(width / 479.0, 0.5)
    masks = [cv2.inRange(gray, 0, 85), cv2.inRange(gray, 190, 255)]
    kernel_width = max(15, round(28 * scale))
    best: tuple[float, float] | None = None
    for mask in masks:
        horizontal = cv2.morphologyEx(
            mask,
            cv2.MORPH_OPEN,
            cv2.getStructuringElement(cv2.MORPH_RECT, (kernel_width, 1)),
        )
        contours, _ = cv2.findContours(horizontal, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            x, y, item_width, item_height = cv2.boundingRect(contour)
            if not (30 * scale <= item_width <= 130 * scale):
                continue
            if item_height > 8 * scale:
                continue
            bottom_bias = y / max(crop.shape[0], 1)
            if bottom_bias < 0.6:
                continue
            score = item_width + 15 * bottom_bias
            if best is None or score > best[0]:
                best = (score, float(item_width))
    return best[1] if best else None
