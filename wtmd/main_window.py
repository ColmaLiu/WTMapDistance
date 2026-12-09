from __future__ import annotations

import numpy as np
from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QCloseEvent, QImage, QKeySequence, QMouseEvent, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QKeySequenceEdit,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .hotkey import hotkey_to_qt_sequence, qt_sequence_to_hotkey
from .models import AppConfig, MapRoi


def numpy_to_pixmap(rgb: np.ndarray) -> QPixmap:
    height, width = rgb.shape[:2]
    image = QImage(rgb.data, width, height, rgb.strides[0], QImage.Format.Format_RGB888)
    return QPixmap.fromImage(image.copy())


class ClickableImage(QLabel):
    clicked = Signal(QPoint)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(event.position().toPoint())
        super().mousePressEvent(event)


class GridCalibrationDialog(QDialog):
    def __init__(self, rgb: np.ndarray, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("校准地图网格")
        self._points: list[QPoint] = []
        self._source_width = rgb.shape[1]
        self._display_scale = min(1.6, 720 / max(rgb.shape[0], rgb.shape[1]))

        self.instructions = QLabel("依次点击两条相邻网格线上的对应位置。")
        self.image = ClickableImage()
        pixmap = numpy_to_pixmap(rgb)
        shown = pixmap.scaled(
            round(pixmap.width() * self._display_scale),
            round(pixmap.height() * self._display_scale),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.image.setPixmap(shown)
        self.image.setFixedSize(shown.size())
        self.image.clicked.connect(self._record_point)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self._ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)

        layout = QVBoxLayout(self)
        layout.addWidget(self.instructions)
        layout.addWidget(self.image)
        layout.addWidget(buttons)

    def _record_point(self, point: QPoint) -> None:
        if len(self._points) == 2:
            self._points.clear()
        self._points.append(point)
        self.instructions.setText(f"已选择 {len(self._points)}/2 个点")
        self._ok_button.setEnabled(len(self._points) == 2 and self.spacing_px() >= 5)

    def spacing_px(self) -> float:
        if len(self._points) != 2:
            return 0.0
        dx = abs(self._points[1].x() - self._points[0].x())
        dy = abs(self._points[1].y() - self._points[0].y())
        return max(dx, dy) / self._display_scale


class MainWindow(QMainWindow):
    monitoringToggled = Signal(bool)
    testRequested = Signal()
    previewRequested = Signal()
    calibrateRequested = Signal()
    saveRequested = Signal(object)
    closing = Signal()

    def __init__(self, config: AppConfig) -> None:
        super().__init__()
        self._hotkey_display = "Ctrl+V"
        self.setWindowTitle("WT Map Distance")
        self.resize(840, 700)
        self._build_ui()
        self.apply_config(config)

    def _build_ui(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        status_box = QGroupBox("运行状态")
        status_grid = QGridLayout(status_box)
        self.monitoring_status = QLabel("已停止")
        self.scale_status = QLabel("等待测距")
        self.region_status = QLabel("等待游戏画面")
        self.detection_status = QLabel("等待小队标记")
        status_grid.addWidget(QLabel("监听"), 0, 0)
        status_grid.addWidget(self.monitoring_status, 0, 1)
        status_grid.addWidget(QLabel("识别"), 0, 2)
        status_grid.addWidget(self.detection_status, 0, 3)
        status_grid.addWidget(QLabel("地图尺度"), 1, 0)
        status_grid.addWidget(self.scale_status, 1, 1, 1, 3)
        status_grid.addWidget(QLabel("小地图定位"), 2, 0)
        status_grid.addWidget(self.region_status, 2, 1, 1, 3)
        root.addWidget(status_box)

        settings_box = QGroupBox("地图与比例尺设置")
        settings = QFormLayout(settings_box)
        self.hotkey_edit = QKeySequenceEdit()
        self.hotkey_edit.setMaximumSequenceLength(1)
        self.hotkey_edit.setClearButtonEnabled(True)
        self.hotkey_edit.setToolTip("点击后按下游戏中设置的小队标记键")
        self.manual_scale = QDoubleSpinBox()
        self.manual_scale.setRange(10, 10000)
        self.manual_scale.setDecimals(0)
        self.manual_scale.setSuffix(" m / 格")
        self.force_manual_scale = QCheckBox("使用网格测距")
        self.force_manual_scale.setToolTip("勾选后使用填写的每格米数。两个网格选项均关闭时，优先使用 8111 地图数据自动测距。")
        self.grid_spacing = QDoubleSpinBox()
        self.grid_spacing.setRange(5, 500)
        self.grid_spacing.setDecimals(1)
        self.grid_spacing.setSuffix(" px / 格")
        self.force_manual_grid = QCheckBox("使用手动网格间距")
        self.force_manual_grid.setToolTip("直接使用填写的每格米数和像素间距；请先校准两项。")
        self.screen_index = QSpinBox()
        self.screen_index.setRange(0, 8)
        self.restrict_game = QCheckBox("仅在战争雷霆位于前台时响应小队标记键")
        self.debug_enabled = QCheckBox("保存每次标记的完整调试会话")
        settings.addRow("小队标记键", self.hotkey_edit)
        settings.addRow(
            "手动比例尺",
            self._manual_setting_row(self.manual_scale, self.force_manual_scale),
        )
        settings.addRow(
            "手动网格间距",
            self._manual_setting_row(self.grid_spacing, self.force_manual_grid),
        )
        settings.addRow("显示器编号", self.screen_index)
        settings.addRow("热键限制", self.restrict_game)
        settings.addRow("调试", self.debug_enabled)
        root.addWidget(settings_box)

        roi_box = QGroupBox("自动定位失败时使用的小地图区域（屏幕比例）")
        roi_box.setToolTip("平时在完整游戏画面中寻找 8111 地图纹理，无需填写小地图区域。")
        roi_grid = QGridLayout(roi_box)
        self.roi_x = self._ratio_spin()
        self.roi_y = self._ratio_spin()
        self.roi_w = self._ratio_spin()
        self.roi_h = self._ratio_spin()
        for column, (label, widget) in enumerate(
            (("左", self.roi_x), ("上", self.roi_y), ("宽", self.roi_w), ("高", self.roi_h))
        ):
            roi_grid.addWidget(QLabel(label), 0, column)
            roi_grid.addWidget(widget, 1, column)
        root.addWidget(roi_box)

        controls = QHBoxLayout()
        self.monitor_button = QPushButton("停止监听")
        self.monitor_button.setCheckable(True)
        self.monitor_button.setChecked(True)
        self.monitor_button.toggled.connect(self._monitor_toggled)
        test_button = QPushButton("测试当前地图")
        test_button.clicked.connect(self.testRequested.emit)
        self.preview_button = QPushButton("预览提示")
        self.preview_button.setToolTip("进入后可拖动提示框，拖动右下角可缩放")
        self.preview_button.clicked.connect(self.previewRequested.emit)
        calibrate_button = QPushButton("点击校准网格")
        calibrate_button.clicked.connect(self.calibrateRequested.emit)
        save_button = QPushButton("保存设置")
        save_button.clicked.connect(lambda: self.saveRequested.emit(self.current_config()))
        for button in (self.monitor_button, test_button, self.preview_button, calibrate_button, save_button):
            controls.addWidget(button)
        root.addLayout(controls)

        content = QHBoxLayout()
        self.preview = QLabel("地图截图预览")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(360, 300)
        self.preview.setStyleSheet("QLabel { background: #17191c; color: #a9afb7; border: 1px solid #3c4148; }")
        self.preview.setScaledContents(False)
        self.log = QTextEdit()
        self.log.setReadOnly(True)
        self.log.setPlaceholderText("运行日志")
        content.addWidget(self.preview, 3)
        content.addWidget(self.log, 2)
        root.addLayout(content, 1)

        self.setCentralWidget(central)

    @staticmethod
    def _ratio_spin() -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        spin.setRange(0.0, 1.0)
        spin.setDecimals(4)
        spin.setSingleStep(0.001)
        return spin

    @staticmethod
    def _manual_setting_row(spin: QDoubleSpinBox, checkbox: QCheckBox) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(spin, 1)
        layout.addWidget(checkbox)
        return row

    def apply_config(self, config: AppConfig) -> None:
        self.set_hotkey_display(hotkey_to_qt_sequence(config.hotkey))
        self.hotkey_edit.setKeySequence(QKeySequence(self._hotkey_display))
        self.manual_scale.setValue(config.manual_scale_m)
        self.force_manual_scale.setChecked(config.force_manual_scale)
        self.grid_spacing.setValue(config.manual_grid_px)
        self.force_manual_grid.setChecked(config.force_manual_grid)
        self.screen_index.setValue(config.screen_index)
        self.restrict_game.setChecked(config.restrict_to_game)
        self.debug_enabled.setChecked(config.debug_enabled)
        roi = config.map_roi or MapRoi()
        self.roi_x.setValue(roi.x_ratio)
        self.roi_y.setValue(roi.y_ratio)
        self.roi_w.setValue(roi.width_ratio)
        self.roi_h.setValue(roi.height_ratio)

    def current_config(self) -> AppConfig:
        return AppConfig(
            screen_index=self.screen_index.value(),
            map_roi=MapRoi(
                self.roi_x.value(),
                self.roi_y.value(),
                self.roi_w.value(),
                self.roi_h.value(),
            ),
            hotkey=qt_sequence_to_hotkey(
                self.hotkey_edit.keySequence().toString(QKeySequence.SequenceFormat.PortableText)
            ),
            manual_scale_m=self.manual_scale.value(),
            manual_grid_px=self.grid_spacing.value(),
            force_manual_scale=self.force_manual_scale.isChecked(),
            force_manual_grid=self.force_manual_grid.isChecked(),
            debug_enabled=self.debug_enabled.isChecked(),
            restrict_to_game=self.restrict_game.isChecked(),
        )

    def _monitor_toggled(self, active: bool) -> None:
        self.monitor_button.setText("停止监听" if active else "开始监听")
        self.monitoring_status.setText(f"监听 {self._hotkey_display}" if active else "已停止")
        self.monitoringToggled.emit(active)

    def set_hotkey_display(self, display: str) -> None:
        self._hotkey_display = display or "Ctrl+V"
        if hasattr(self, "monitoring_status") and self.monitor_button.isChecked():
            self.monitoring_status.setText(f"监听 {self._hotkey_display}")

    def set_detection_status(self, text: str) -> None:
        self.detection_status.setText(text)

    def set_overlay_editing(self, editing: bool) -> None:
        self.preview_button.setText("完成调整" if editing else "预览提示")

    def show_preview(self, rgb: np.ndarray) -> None:
        pixmap = numpy_to_pixmap(rgb)
        shown = pixmap.scaled(
            self.preview.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.preview.setPixmap(shown)

    def append_log(self, message: str) -> None:
        self.log.append(message)

    def closeEvent(self, event: QCloseEvent) -> None:
        self.closing.emit()
        event.accept()
