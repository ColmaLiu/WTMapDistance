from __future__ import annotations

import numpy as np
from PySide6.QtGui import QImage, QScreen
from PySide6.QtWidgets import QApplication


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


def capture_screen(screen_index: int) -> np.ndarray | None:
    screen = screen_for_index(screen_index)
    if screen is None:
        return None
    pixmap = screen.grabWindow(0)
    if pixmap.isNull():
        return None
    return qimage_to_rgb(pixmap.toImage())
