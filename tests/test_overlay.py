from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from wtmd.overlay import OverlayEditor


def test_overlay_editor_drags_and_resizes_directly() -> None:
    app = QApplication.instance() or QApplication([])
    overlay = OverlayEditor()
    saved: list[tuple[float, float, float]] = []
    overlay.placementChanged.connect(lambda *placement: saved.append(placement))
    overlay.begin_edit("标记距离 480 m", 0, 0.5, 0.4, 1.0)
    app.processEvents()

    start_position = overlay.pos()
    center = overlay.rect().center()
    QTest.mousePress(overlay, Qt.MouseButton.LeftButton, pos=center)
    QTest.mouseMove(overlay, center + QPoint(50, 30))
    QTest.mouseRelease(
        overlay,
        Qt.MouseButton.LeftButton,
        pos=center + QPoint(50, 30),
    )
    app.processEvents()
    assert overlay.pos() != start_position
    assert saved

    start_scale = overlay._scale
    corner = QPoint(overlay.width() - 3, overlay.height() - 3)
    QTest.mousePress(overlay, Qt.MouseButton.LeftButton, pos=corner)
    QTest.mouseMove(overlay, corner + QPoint(45, 25))
    QTest.mouseRelease(
        overlay,
        Qt.MouseButton.LeftButton,
        pos=corner + QPoint(45, 25),
    )
    app.processEvents()
    assert overlay._scale > start_scale
    overlay.close()
