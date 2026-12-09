import os

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox

from wtmd.grid_calibration import GridCalibrationDialog


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def click(canvas, x, y):
    QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=QPoint(x, y))


def test_grid_picks_remain_in_source_pixels_and_can_be_reselected(app):
    rgb = np.full((200, 800, 3), 41, dtype=np.uint8)
    dialog = GridCalibrationDialog(rgb[:, ::2])
    canvas = dialog.image
    canvas.setFixedSize(240, 240)
    dialog.show()
    app.processEvents()
    click(canvas, 11, 10)  # letterbox above the 240 x 120 map
    click(canvas, 60, 90)  # original image (100, 50)
    assert dialog.spacing_px() == 0 and not dialog._ok_button.isEnabled()

    canvas.setFixedSize(400, 240)
    app.processEvents()
    click(canvas, 180, 73)  # original image (180, 53) on the next vertical grid line
    assert dialog.spacing_px() == pytest.approx(80)
    assert dialog._ok_button.isEnabled()

    # Both points are visibly outlined on a retina-scale rendering. The small
    # area to the right of each center contains only its ring, not its number.
    image = QImage(canvas.size() * 2, QImage.Format.Format_RGB32)
    image.setDevicePixelRatio(2)
    canvas.render(image)
    for x, y in [(100, 70), (180, 73)]:
        assert image.pixelColor(2 * x, 2 * y).name() == "#292929"
        assert image.pixelColor(2 * (x + 6), 2 * y).name() == "#f4ca65"

    click(canvas, 50, 90)  # third click starts a new pair
    assert not dialog._ok_button.isEnabled()
    click(canvas, 50, 93)
    assert dialog.spacing_px() == pytest.approx(3) and not dialog._ok_button.isEnabled()
    click(canvas, 50, 90)
    click(canvas, 52, 150)  # adjacent horizontal lines
    assert dialog.spacing_px() == pytest.approx(60)
    click(dialog._ok_button, 10, 10)
    assert dialog.result() == QDialog.DialogCode.Accepted


def test_large_source_fits_small_dialog_and_cancel_remains_reachable(app):
    dialog = GridCalibrationDialog(np.zeros((900, 1400, 3), np.uint8))
    dialog.resize(340, 250)
    dialog.show()
    app.processEvents()
    assert dialog.width() <= 340 and dialog.height() <= 250
    assert dialog.image.height() > 40 and dialog.rect().contains(dialog.image.geometry())
    buttons = dialog.findChild(QDialogButtonBox)
    assert dialog.rect().contains(buttons.geometry())
    cancel = buttons.button(QDialogButtonBox.StandardButton.Cancel)
    assert cancel.text() == "取消" and dialog._ok_button.text() == "确定"
    click(cancel, 10, 10)
    assert dialog.result() == QDialog.DialogCode.Rejected and not dialog.isVisible()
