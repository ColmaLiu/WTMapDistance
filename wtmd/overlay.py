from __future__ import annotations

from PySide6.QtCore import QEvent, QEasingCurve, QPoint, QPropertyAnimation, QRect, QTimer, Qt, Signal
from PySide6.QtGui import QFont, QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

from .platform_win import set_window_click_through


class DistanceOverlay(QWidget):
    placementChanged = Signal(float, float, float)
    editModeChanged = Signal(bool)

    def __init__(self) -> None:
        super().__init__()
        self._base_flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setWindowFlags(
            self._base_flags
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)

        self.label = QLabel()
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.label.setMouseTracking(True)
        self.label.installEventFilter(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.label)

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._fade_out)
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setDuration(240)
        self._fade.setEasingCurve(QEasingCurve.Type.InOutSine)
        self._fade.finished.connect(self._on_fade_finished)
        self._fading_out = False
        self._editing = False
        self._dragging = False
        self._resizing = False
        self._press_global = QPoint()
        self._start_position = QPoint()
        self._start_size = self.size()
        self._start_scale = 1.0
        self._scale = 1.0
        self._screen_geometry = QRect()
        self._last_placement: tuple[float, float, float] | None = None
        self._apply_scale(1.0)

    @property
    def editing(self) -> bool:
        return self._editing

    def _apply_scale(self, scale: float) -> None:
        self._scale = max(0.6, min(3.0, float(scale)))
        font_size = max(10, round(20 * self._scale))
        padding_y = max(4, round(7 * self._scale))
        padding_x = max(8, round(14 * self._scale))
        radius = max(2, round(4 * self._scale))
        self.label.setFont(QFont("Microsoft YaHei UI", font_size, QFont.Weight.DemiBold))
        self.label.setStyleSheet(
            "QLabel { color: white; background: rgba(0, 0, 0, 155); "
            f"border: 1px solid rgba(255, 214, 64, 220); padding: {padding_y}px {padding_x}px; "
            f"border-radius: {radius}px; }}"
        )
        self.adjustSize()

    def _set_editing(self, editing: bool) -> None:
        if self._editing == editing:
            return
        self._editing = editing
        self.hide()
        flags = self._base_flags
        if not editing:
            flags |= Qt.WindowType.WindowTransparentForInput | Qt.WindowType.WindowDoesNotAcceptFocus
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not editing)
        self.label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not editing)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, not editing)
        self.editModeChanged.emit(editing)

    def eventFilter(self, watched, event) -> bool:
        if watched is self.label and getattr(self, "_editing", False):
            if event.type() == QEvent.Type.MouseButtonPress:
                self.mousePressEvent(event)
                return event.isAccepted()
            if event.type() == QEvent.Type.MouseMove:
                self.mouseMoveEvent(event)
                return event.isAccepted()
            if event.type() == QEvent.Type.MouseButtonRelease:
                self.mouseReleaseEvent(event)
                return event.isAccepted()
        return super().eventFilter(watched, event)

    def _screen(self, screen_index: int):
        screens = QApplication.screens()
        if not screens:
            return None
        return screens[max(0, min(screen_index, len(screens) - 1))]

    def _place(self, screen_index: int, x_ratio: float, y_ratio: float) -> bool:
        screen = self._screen(screen_index)
        if screen is None:
            return False
        geometry = screen.geometry()
        self._screen_geometry = QRect(geometry)
        x = geometry.x() + round(geometry.width() * x_ratio) - self.width() // 2
        y = geometry.y() + round(geometry.height() * y_ratio) - self.height() // 2
        self.move(x, y)
        return True

    def show_message(
        self,
        text: str,
        screen_index: int = 0,
        x_ratio: float = 0.5,
        y_ratio: float = 0.43,
        duration_ms: int = 2500,
        scale: float = 1.0,
    ) -> None:
        self._set_editing(False)
        self.label.setText(text)
        self._apply_scale(scale)
        if not self._place(screen_index, x_ratio, y_ratio):
            return
        self._hide_timer.stop()
        self._fade.stop()
        self._fading_out = False
        self.setWindowOpacity(1.0)
        self.show()
        self.raise_()
        set_window_click_through(int(self.winId()), True)
        self._hide_timer.start(max(300, duration_ms - 240))

    def begin_edit(
        self,
        text: str,
        screen_index: int,
        x_ratio: float,
        y_ratio: float,
        scale: float,
    ) -> None:
        self._hide_timer.stop()
        self._fade.stop()
        self._fading_out = False
        self.setWindowOpacity(1.0)
        self.label.setText(text)
        self._apply_scale(scale)
        self._set_editing(True)
        if not self._place(screen_index, x_ratio, y_ratio):
            self._set_editing(False)
            return
        self._last_placement = self._current_placement()
        self.setToolTip("拖动移动；拖动右下角缩放")
        self.show()
        self.raise_()
        set_window_click_through(int(self.winId()), False)
        self.activateWindow()
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def finish_edit(self) -> None:
        if not self._editing:
            return
        self._emit_placement()
        self._set_editing(False)
        self.hide()

    def _emit_placement(self) -> None:
        placement = self._current_placement()
        if placement is None or placement == self._last_placement:
            return
        self._last_placement = placement
        self.placementChanged.emit(*placement)

    def _current_placement(self) -> tuple[float, float, float] | None:
        geometry = self._screen_geometry
        if geometry.isEmpty():
            return None
        center = self.frameGeometry().center()
        x_ratio = (center.x() - geometry.x()) / max(geometry.width(), 1)
        y_ratio = (center.y() - geometry.y()) / max(geometry.height(), 1)
        return (
            max(0.0, min(1.0, x_ratio)),
            max(0.0, min(1.0, y_ratio)),
            self._scale,
        )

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
        if not self._editing:
            super().mouseMoveEvent(event)
            return
        point = event.position().toPoint()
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
        self.setCursor(
            Qt.CursorShape.SizeFDiagCursor
            if self._near_resize_corner(point)
            else Qt.CursorShape.SizeAllCursor
        )
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._editing and event.button() == Qt.MouseButton.LeftButton:
            changed = self._dragging or self._resizing
            self._dragging = False
            self._resizing = False
            if changed:
                self._emit_placement()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self._editing and event.key() == Qt.Key.Key_Escape:
            self.finish_edit()
            event.accept()
            return
        super().keyPressEvent(event)

    def _fade_out(self) -> None:
        self._fading_out = True
        self._fade.stop()
        self._fade.setStartValue(self.windowOpacity())
        self._fade.setEndValue(0.0)
        self._fade.start()

    def _on_fade_finished(self) -> None:
        if self._fading_out:
            self.hide()
            self._fading_out = False


class OverlayEditor(QLabel):
    placementChanged = Signal(float, float, float)
    editModeChanged = Signal(bool)

    def __init__(self) -> None:
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip("拖动移动；拖动右下角缩放")
        self._editing = False
        self._dragging = False
        self._resizing = False
        self._press_global = QPoint()
        self._start_position = QPoint()
        self._start_size = self.size()
        self._start_scale = 1.0
        self._scale = 1.0
        self._screen_geometry = QRect()
        self._last_placement: tuple[float, float, float] | None = None
        self._apply_scale(1.0)

    @property
    def editing(self) -> bool:
        return self._editing

    def _apply_scale(self, scale: float) -> None:
        self._scale = max(0.6, min(3.0, float(scale)))
        font_size = max(10, round(20 * self._scale))
        padding_y = max(4, round(7 * self._scale))
        padding_x = max(8, round(14 * self._scale))
        radius = max(2, round(4 * self._scale))
        self.setFont(QFont("Microsoft YaHei UI", font_size, QFont.Weight.DemiBold))
        self.setStyleSheet(
            "QLabel { color: white; background: rgba(0, 0, 0, 155); "
            f"border: 1px solid rgba(255, 214, 64, 220); padding: {padding_y}px {padding_x}px; "
            f"border-radius: {radius}px; }}"
        )
        self.adjustSize()

    def begin_edit(
        self,
        text: str,
        screen_index: int,
        x_ratio: float,
        y_ratio: float,
        scale: float,
    ) -> None:
        screens = QApplication.screens()
        if not screens:
            return
        screen = screens[max(0, min(screen_index, len(screens) - 1))]
        self._screen_geometry = QRect(screen.geometry())
        self.setText(text)
        self._apply_scale(scale)
        x = self._screen_geometry.x() + round(self._screen_geometry.width() * x_ratio) - self.width() // 2
        y = self._screen_geometry.y() + round(self._screen_geometry.height() * y_ratio) - self.height() // 2
        self.move(x, y)
        self._editing = True
        self._last_placement = self._current_placement()
        self.show()
        self.raise_()
        set_window_click_through(int(self.winId()), False)
        self.activateWindow()
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        self.editModeChanged.emit(True)

    def finish_edit(self) -> None:
        if not self._editing:
            return
        self._emit_placement()
        self._editing = False
        self._dragging = False
        self._resizing = False
        self.hide()
        self.editModeChanged.emit(False)

    def _current_placement(self) -> tuple[float, float, float] | None:
        if self._screen_geometry.isEmpty():
            return None
        center = self.frameGeometry().center()
        x_ratio = (center.x() - self._screen_geometry.x()) / max(self._screen_geometry.width(), 1)
        y_ratio = (center.y() - self._screen_geometry.y()) / max(self._screen_geometry.height(), 1)
        return (
            max(0.0, min(1.0, x_ratio)),
            max(0.0, min(1.0, y_ratio)),
            self._scale,
        )

    def _emit_placement(self) -> None:
        placement = self._current_placement()
        if placement is None or placement == self._last_placement:
            return
        self._last_placement = placement
        self.placementChanged.emit(*placement)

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
            changed = self._dragging or self._resizing
            self._dragging = False
            self._resizing = False
            if changed:
                self._emit_placement()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.finish_edit()
            event.accept()
            return
        super().keyPressEvent(event)
