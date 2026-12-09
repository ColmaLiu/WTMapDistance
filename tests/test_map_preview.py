import os

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from wtmd.map_preview import MapPreview


@pytest.fixture
def canvas():
    app = QApplication.instance() or QApplication([])
    widget = MapPreview()
    yield widget
    widget.close()
    app.processEvents()


def render(widget, dpr=1):
    image = QImage(widget.size() * dpr, QImage.Format.Format_RGB32)
    image.setDevicePixelRatio(dpr)
    widget.render(image)
    return image


def test_preview_refits_and_owns_rgb_frame(canvas):
    pixels = np.zeros((20, 80, 3), dtype=np.uint8)
    pixels[:, :40] = [209, 37, 41]
    pixels[:, 40:] = [23, 93, 181]
    canvas.show_frame(pixels[:, ::2])
    pixels[:] = 0

    canvas.resize(200, 200)
    square = render(canvas)
    assert square.pixelColor(20, 25).name() == "#161b20"
    assert square.pixelColor(20, 70).name() == "#d12529"
    assert square.pixelColor(180, 130).name() == "#175db5"
    assert square.pixelColor(180, 175).name() == "#161b20"
    canvas.resize(300, 100)
    wide = render(canvas)
    assert wide.pixelColor(25, 50).name() == "#161b20"
    assert wide.pixelColor(60, 5).name() == "#d12529"
    assert wide.pixelColor(240, 95).name() == "#175db5"
    assert wide.pixelColor(275, 50).name() == "#161b20"


def test_annotations_high_dpi_keep_both_centers_and_clear(canvas):
    pixels = np.full((50, 100, 3), 42, dtype=np.uint8)
    canvas.resize(200, 160)
    canvas.show_frame(pixels, (20, 25), (70, 25))
    assert canvas.focusPolicy() == Qt.FocusPolicy.TabFocus
    assert canvas.accessibleName() == "小地图预览"
    assert "(20, 25)" in canvas.accessibleDescription()
    image = render(canvas, dpr=2)
    # At 2x source zoom and 2x display scale, the pixel centers are at (82,162)
    # and (282,162). The image itself starts 30 logical pixels below the canvas.
    assert image.pixelColor(82, 162).name() == image.pixelColor(282, 162).name() == "#2a2a2a"
    assert image.pixelColor(96, 162).name() == "#62d5bf"
    assert image.pixelColor(282, 145).name() == "#f4ca65"
    assert image.pixelColor(180, 162).name() == "#f4ca65"

    canvas.show_frame(pixels, (20, 25), (23.5, 25))
    close = render(canvas, dpr=2)
    assert close.pixelColor(82, 162).name() == close.pixelColor(96, 162).name() == "#2a2a2a"
    canvas.clear_frame()
    assert canvas.accessibleDescription() == "点标后显示小地图"
    assert render(canvas).pixelColor(7, 7).name() == "#161b20"
