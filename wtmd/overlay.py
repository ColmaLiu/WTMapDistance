from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QRect, QTimer, Qt, Signal
from PySide6.QtGui import QCloseEvent, QFont, QKeyEvent, QMouseEvent, QPaintEvent, QWheelEvent
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

from .platform_win import set_window_click_through


def _style_label(label: QLabel, scale: float) -> None:
    font_size = max(10, round(20 * scale))
    padding_y = max(4, round(7 * scale))
    padding_x = max(8, round(14 * scale))
    radius = max(2, round(4 * scale))
    label.setFont(QFont("Microsoft YaHei UI", font_size, QFont.Weight.DemiBold))
    label.setStyleSheet(
        "QLabel { color: white; background: rgba(0, 0, 0, 155); "
        f"border: 1px solid rgba(255, 214, 64, 220); padding: {padding_y}px {padding_x}px; "
        f"border-radius: {radius}px; }}"
    )


def _screen_for_index(index: int):
    screens = QApplication.screens()
    return screens[max(0, min(index, len(screens) - 1))] if screens else None


def _screen_point(geometry: QRect, x_ratio: float, y_ratio: float) -> QPoint:
    return geometry.topLeft() + QPoint(round(geometry.width() * x_ratio),
                                       round(geometry.height() * y_ratio))


class DistanceOverlay(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self.label = QLabel()
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.label)

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._fade_out)
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setDuration(240)
        self._fade.setEasingCurve(QEasingCurve.Type.InOutSine)
        self._fade.finished.connect(self.dismiss)
        self._awaiting_paint = False
        self._reveal_timer = QTimer(self)
        self._reveal_timer.setSingleShot(True)
        self._reveal_timer.timeout.connect(self._reveal)

    def dismiss(self) -> None:
        self._hide_timer.stop()
        self._fade.stop()
        self._reveal_timer.stop()
        self._awaiting_paint = False
        self.hide()
        self.label.clear()

    def show_message(
        self,
        text: str,
        screen_index: int = 0,
        x_ratio: float = 0.5,
        y_ratio: float = 0.43,
        duration_ms: int = 2500,
        scale: float = 1.0,
    ) -> None:
        self.dismiss()
        screen = _screen_for_index(screen_index)
        if screen is None:
            return
        # A layered Windows window can still have its previous backing image
        # when it is shown again. Keep it transparent until this label is painted.
        self.setWindowOpacity(0.0)
        self.setScreen(screen)
        self.label.setText(text)
        _style_label(self.label, max(0.6, min(3.0, scale)))
        self.adjustSize()
        self.move(_screen_point(screen.geometry(), x_ratio, y_ratio) - self.rect().center())
        self._hide_timer.setInterval(max(300, duration_ms - self._fade.duration()))
        self._awaiting_paint = True
        self.show()
        self.raise_()
        set_window_click_through(int(self.winId()), True)
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        if self._awaiting_paint:
            self._awaiting_paint = False
            # Let Qt finish painting children and flush the new backing image.
            self._reveal_timer.start(0)

    def _reveal(self) -> None:
        if self.isVisible():
            self.setWindowOpacity(1.0)
            self._hide_timer.start()

    def _fade_out(self) -> None:
        self._fade.setStartValue(self.windowOpacity())
        self._fade.setEndValue(0.0)
        self._fade.start()


class OverlayEditor(QLabel):
    saveRequested = Signal()
    editModeChanged = Signal(bool)

    def __init__(self) -> None:
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip("拖动移动，滚轮缩放。按 Enter 保存，按 Esc 取消。")
        self._editing = False
        self._dragging = False
        self._resizing = False
        self._press_global = QPoint()
        self._start_position = QPoint()
        self._start_size = self.size()
        self._start_scale = 1.0
        self._scale = 1.0
        self._screen_geometry = QRect()
        self._initial_ratios = (0.5, 0.43)

    @property
    def editing(self) -> bool:
        return self._editing

    def _apply_scale(self, scale: float) -> None:
        self._scale = max(0.6, min(3.0, scale))
        _style_label(self, self._scale)
        self.adjustSize()

    def begin_edit(
        self,
        text: str,
        screen_index: int,
        x_ratio: float,
        y_ratio: float,
        scale: float,
    ) -> None:
        screen = _screen_for_index(screen_index)
        if screen is None:
            return
        self.setScreen(screen)
        self._screen_geometry = screen.geometry()
        self._initial_ratios = (x_ratio, y_ratio)
        self.setText(text)
        self._apply_scale(scale)
        self.move(_screen_point(self._screen_geometry, x_ratio, y_ratio) - self.rect().center())
        self._editing = True
        self.show()
        self.raise_()
        set_window_click_through(int(self.winId()), False)
        self.activateWindow()
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        self.editModeChanged.emit(True)

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._editing:
            self._editing = False
            self._dragging = False
            self._resizing = False
            self.editModeChanged.emit(False)
        super().closeEvent(event)

    def placement(self) -> tuple[float, float, float]:
        geometry = self._screen_geometry
        center = self.pos() + self.rect().center()
        original = _screen_point(geometry, *self._initial_ratios)
        x, y = self._initial_ratios
        # Keep the exact saved ratio on axes that never moved, including scale-only edits.
        if center.x() != original.x():
            x = max(0.0, min(1.0, (center.x() - geometry.x()) / geometry.width()))
        if center.y() != original.y():
            y = max(0.0, min(1.0, (center.y() - geometry.y()) / geometry.height()))
        return x, y, self._scale

    def _near_resize_corner(self, point: QPoint) -> bool:
        handle = max(14, round(18 * self._scale))
        return point.x() >= self.width() - handle and point.y() >= self.height() - handle

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self._editing and event.button() == Qt.MouseButton.LeftButton:
            self._press_global = event.globalPosition().toPoint()
            self._start_position = self.pos()
            self._start_size = self.size()
            self._start_scale = self._scale
            self._resizing = self._near_resize_corner(event.position().toPoint())
            self._dragging = not self._resizing
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._resizing:
            delta = event.globalPosition().toPoint() - self._press_global
            width_factor = (self._start_size.width() + delta.x()) / max(self._start_size.width(), 1)
            height_factor = (self._start_size.height() + delta.y()) / max(self._start_size.height(), 1)
            self._apply_scale(self._start_scale * (width_factor + height_factor) / 2.0)
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            event.accept()
            return
        if self._dragging:
            self.move(self._start_position + event.globalPosition().toPoint() - self._press_global)
            self.setCursor(Qt.CursorShape.SizeAllCursor)
            event.accept()
            return
        if self._editing:
            self.setCursor(
                Qt.CursorShape.SizeFDiagCursor
                if self._near_resize_corner(event.position().toPoint())
                else Qt.CursorShape.SizeAllCursor
            )
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._editing and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self._resizing = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if not self._editing or not delta or self._resizing:
            event.ignore()
            return
        center = self.rect().center()
        self._apply_scale(round(self._scale + delta / 120 * 0.1, 6))
        shift = center - self.rect().center()
        self.move(self.pos() + shift)
        if self._dragging:
            self._start_position += shift
        event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self._editing and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.saveRequested.emit()
            event.accept()
            return
        if self._editing and event.key() == Qt.Key.Key_Escape:
            self.close()
            event.accept()
            return
        super().keyPressEvent(event)
