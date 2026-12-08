from __future__ import annotations

import numpy as np
from PySide6.QtGui import QImage, QScreen
from PySide6.QtWidgets import QApplication

from .models import MapRoi


def screen_for_index(index: int) -> QScreen | None:
    screens = QApplication.screens()
    if not 0 <= index < len(screens):
        return None
    return screens[index]


def qimage_to_rgb(image: QImage) -> np.ndarray:
    converted = image.convertToFormat(QImage.Format.Format_RGBA8888)
    height, width = converted.height(), converted.width()
    stride = converted.bytesPerLine()
    buffer = np.frombuffer(converted.bits(), dtype=np.uint8, count=height * stride)
    rgba = buffer.reshape((height, stride))[:, : width * 4].reshape((height, width, 4))
    return rgba[:, :, :3].copy()


def capture_map_roi(screen_index: int, roi: MapRoi) -> np.ndarray | None:
    screen = screen_for_index(screen_index)
    if screen is None or not roi.is_valid():
        return None
    geometry = screen.geometry()
    x = round(geometry.width() * roi.x_ratio)
    y = round(geometry.height() * roi.y_ratio)
    width = max(1, round(geometry.width() * roi.width_ratio))
    height = max(1, round(geometry.height() * roi.height_ratio))
    pixmap = screen.grabWindow(0, x, y, width, height)
    if pixmap.isNull():
        return None
    return qimage_to_rgb(pixmap.toImage())
