"""Aspect-preserving minimap canvas with overlays in source-image coordinates."""
from __future__ import annotations

from math import isfinite

import numpy as np
from PySide6.QtCore import QLineF, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget


class MapPreview(QWidget):
    _background = QColor("#161b20")
    _player_color = QColor("#62d5bf")
    _marker_color = QColor("#f4ca65")
    _outline = QColor(10, 14, 17, 210)
    _empty_text = "点标后显示小地图"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAccessibleName("小地图预览")
        self.clear_frame()

    def sizeHint(self) -> QSize:
        return QSize(420, 280)

    def clear_frame(self) -> None:
        self._image = QImage()
        self._player = self._marker = None
        self.setAccessibleDescription(self._empty_text)
        self.update()

    def show_frame(
        self, rgb: np.ndarray, player_xy: tuple[float, float] | None = None,
        marker_xy: tuple[float, float] | None = None,
    ) -> None:
        if rgb.ndim != 3 or rgb.shape[2] != 3 or rgb.dtype != np.uint8 or rgb.size == 0:
            raise ValueError("小地图需要非空的 uint8 RGB 图像")
        pixels = np.ascontiguousarray(rgb)
        height, width = pixels.shape[:2]
        self._image = QImage(pixels.data, width, height, pixels.strides[0], QImage.Format.Format_RGB888).copy()
        self._player = self._visible_point(player_xy)
        self._marker = self._visible_point(marker_xy)
        description = [f"小地图截图，宽 {width} 像素，高 {height} 像素"]
        for label, point in (("本人", self._player), ("小队标记", self._marker)):
            if point is not None:
                description.append(f"{label}位于 ({point.x():.0f}, {point.y():.0f})")
        self.setAccessibleDescription("。".join(description))
        self.update()

    def _visible_point(self, xy) -> QPointF | None:
        if xy is None:
            return None
        x, y = xy
        if isfinite(x) and isfinite(y) and 0 <= x < self._image.width() and 0 <= y < self._image.height():
            return QPointF(x, y)
        return None

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        area = QRectF(self.contentsRect())
        painter.fillRect(self.rect(), self._background)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._image.isNull():
            self._draw_empty(painter, area)
        elif not area.isEmpty():
            scale = min(area.width() / self._image.width(), area.height() / self._image.height())
            target = QRectF(0, 0, self._image.width() * scale, self._image.height() * scale)
            target.moveCenter(area.center())
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(target, self._image)
            self._draw_marks(painter, target, scale)
        if self.hasFocus():
            painter.setPen(QPen(self._player_color, 1, Qt.PenStyle.DotLine))
            painter.drawRect(area.adjusted(2, 2, -2, -2))
        painter.end()

    def _draw_marks(self, painter: QPainter, target: QRectF, scale: float) -> None:
        # Map the center of the source pixel, while keeping outlines readable in
        # logical widget pixels on any display scale.
        def project(point):
            if point is None:
                return None
            return target.topLeft() + (point + QPointF(.5, .5)) * scale

        player, marker = project(self._player), project(self._marker)
        if player is None and marker is None:
            return
        painter.save()
        viewport, centers = QPainterPath(), QPainterPath()
        viewport.addRect(target)
        centers.setFillRule(Qt.FillRule.WindingFill)
        for center in (player, marker):
            if center is not None:
                centers.addEllipse(center, 4, 4)
        painter.setClipPath(viewport.subtracted(centers))
        if player is not None and marker is not None:
            line = QLineF(player, marker)
            if line.length() > 20:
                inset = 10 / line.length()
                shortened = QLineF(line.pointAt(inset), line.pointAt(1 - inset))
                painter.setPen(QPen(self._outline, 3.5))
                painter.drawLine(shortened)
                painter.setPen(QPen(self._marker_color, 1.5))
                painter.drawLine(shortened)
        if player is not None:
            ring = QPainterPath()
            ring.addEllipse(player, 7, 7)
            self._stroke(painter, ring, self._player_color)
        if marker is not None:
            diamond = QPainterPath(marker + QPointF(0, -9))
            for dx, dy in ((9, 0), (0, 9), (-9, 0)):
                diamond.lineTo(marker + QPointF(dx, dy))
            diamond.closeSubpath()
            self._stroke(painter, diamond, self._marker_color)
        painter.restore()

    def _stroke(self, painter: QPainter, path: QPainterPath, color: QColor) -> None:
        painter.strokePath(path, QPen(self._outline, 4))
        painter.strokePath(path, QPen(color, 2))

    def _draw_empty(self, painter: QPainter, area: QRectF) -> None:
        text_height = painter.fontMetrics().height() + 4
        center = area.center() - QPointF(0, (text_height + 12) / 2)
        painter.setPen(QPen(QColor("#697780"), 1.5))
        for sx, sy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
            corner = center + QPointF(19 * sx, 13 * sy)
            painter.drawLine(corner, corner - QPointF(7 * sx, 0))
            painter.drawLine(corner, corner - QPointF(0, 6 * sy))
        painter.setPen(QPen(QColor("#49565e"), 1))
        painter.drawLine(center - QPointF(3, 0), center + QPointF(3, 0))
        painter.drawLine(center - QPointF(0, 3), center + QPointF(0, 3))
        painter.setPen(QColor("#a5b0b8"))
        label = QRectF(area.left(), center.y() + 25, area.width(), text_height)
        painter.drawText(label, Qt.AlignmentFlag.AlignCenter, self._empty_text)
