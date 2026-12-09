"""Pick two adjacent grid lines on a resizable view of the original screenshot."""
from __future__ import annotations

import numpy as np
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QSizePolicy, QVBoxLayout, QWidget

from .window_theme import apply_window_theme


class _GridImage(QWidget):
    selectionChanged = Signal()

    def __init__(self, rgb: np.ndarray, parent: QWidget) -> None:
        super().__init__(parent)
        pixels = np.ascontiguousarray(rgb)
        if pixels.ndim != 3 or pixels.shape[2] != 3 or pixels.dtype != np.uint8 or not pixels.size:
            raise ValueError("校准需要非空的 uint8 RGB 小地图")
        height, width = pixels.shape[:2]
        self._image = QImage(pixels.data, width, height, pixels.strides[0], QImage.Format.Format_RGB888).copy()
        self.points: list[QPointF] = []
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setAccessibleName("小地图网格选点")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def sizeHint(self) -> QSize:
        return self._image.size() * 1.5

    def _image_rect(self) -> QRectF:
        area = QRectF(self.contentsRect())
        size = QRectF(self._image.rect()).size().scaled(area.size(), Qt.AspectRatioMode.KeepAspectRatio)
        rect = QRectF(QPointF(), size)
        rect.moveCenter(area.center())
        return rect

    def mousePressEvent(self, event: QMouseEvent) -> None:
        rect = self._image_rect()
        if event.button() != Qt.MouseButton.LeftButton or rect.isEmpty() or not rect.contains(event.position()):
            super().mousePressEvent(event)
            return
        # Both the event and painted rectangle use Qt logical pixels. Store the
        # inverse projection immediately so resizing or changing DPI keeps picks intact.
        source = (event.position() - rect.topLeft()) * (self._image.width() / rect.width())
        if len(self.points) == 2:
            self.points.clear()
        self.points.append(source)
        self.update()
        self.selectionChanged.emit()
        event.accept()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#161b20"))
        rect = self._image_rect()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(rect, self._image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setClipRect(rect)
        scale = rect.width() / self._image.width()
        gold, dark = QColor("#f4ca65"), QColor("#252119")
        for index, point in enumerate(self.points):
            center = rect.topLeft() + point * scale
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for color, width in ((dark, 4), (gold, 2)):
                painter.setPen(QPen(color, width))
                painter.drawEllipse(center, 6, 6)
            # Prefer opposite corners and flip at the edge so the number does
            # not cover a point near the top or bottom of the screenshot.
            above = center.y() - 23 >= rect.top()
            below = center.y() + 23 <= rect.bottom()
            if not (above or below):
                continue
            offset = -23 if above and (index == 0 or not below) else 7
            x = max(rect.left(), min(center.x() + offset, rect.right() - 16))
            y = center.y() + offset
            badge = QRectF(x, y, 16, 16)
            painter.setPen(QPen(dark, 1))
            painter.setBrush(gold)
            painter.drawRoundedRect(badge, 3, 3)
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, str(index + 1))
        painter.end()


class GridCalibrationDialog(QDialog):
    def __init__(self, rgb: np.ndarray, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("校准地图网格")
        apply_window_theme(self)
        self.instructions = QLabel("在相邻的两条竖线上同高各点一次，或在两条相邻横线上同列各点一次。")
        self.instructions.setWordWrap(True)
        self.image = _GridImage(rgb, self)
        self.image.selectionChanged.connect(self._update_selection)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self._ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self._ok_button.setText("确定")
        self._ok_button.setEnabled(False)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(8)
        layout.addWidget(self.instructions)
        layout.addWidget(self.image, 1)
        layout.addWidget(buttons)
        screen = parent.screen() if parent is not None else self.screen()
        available = screen.availableGeometry().size() - QSize(24, 56)
        self.resize(self.sizeHint().boundedTo(available))

    def _update_selection(self) -> None:
        spacing = self.spacing_px()
        self._ok_button.setEnabled(spacing >= 5)
        if len(self.image.points) == 1:
            message = "已选第一个点，请在相邻的网格线上点击对应位置。"
        elif spacing < 5:
            message = "两点间距小于 5 像素，请重新点选两条相邻网格线。"
        else:
            message = f"每格 {spacing:.1f} 像素。点击确定应用，或再次点图重选。"
        self.instructions.setText(message)
        self.image.setAccessibleDescription(message)

    def spacing_px(self) -> float:
        if len(self.image.points) != 2:
            return 0.0
        delta = self.image.points[1] - self.image.points[0]
        return max(abs(delta.x()), abs(delta.y()))
