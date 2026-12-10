from __future__ import annotations

import numpy as np
from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QCloseEvent, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .hotkey import hotkey_to_qt_sequence
from .map_preview import MapPreview
from .models import AppConfig, DistanceResult, distance_display_parts
from .settings_page import SettingsPage
from .window_theme import apply_window_theme, heading, map_icon, style_state


class MainWindow(QMainWindow):
    monitoringToggled = Signal(bool)
    testRequested = Signal()
    previewRequested = Signal()
    overlaySaveRequested = Signal()
    saveRequested = Signal(object)
    closing = Signal()

    def __init__(self, config: AppConfig) -> None:
        super().__init__()
        self.setWindowTitle("WT Map Distance")
        icon = map_icon()
        self.setWindowIcon(icon)
        self._hotkey_display = hotkey_to_qt_sequence(config.hotkey)
        self._build_ui(icon)
        self.apply_config(config)
        available = self.screen().availableGeometry().size()
        self.resize(min(900, available.width() - 24), min(590, available.height() - 56))

    def _build_ui(self, icon: QIcon) -> None:
        central = QWidget()
        central.setObjectName("workspace")
        apply_window_theme(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(22, 14, 22, 18)
        root.setSpacing(12)

        header = QHBoxLayout()
        header.setSpacing(10)
        logo = QLabel()
        logo.setPixmap(icon.pixmap(QSize(34, 34), self.devicePixelRatioF()))
        header.addWidget(logo)
        title = QLabel("小队标记测距")
        title.setObjectName("windowHeading")
        header.addWidget(title)
        header.addStretch()
        self.monitoring_status = QLabel()
        self.monitoring_status.setObjectName("monitorState")
        header.addWidget(self.monitoring_status)
        self.monitor_button = QPushButton("暂停监听")
        self.monitor_button.setCheckable(True)
        self.monitor_button.setChecked(True)
        self.monitor_button.toggled.connect(self._monitor_toggled)
        header.addWidget(self.monitor_button)
        root.addLayout(header)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("pages")
        self.tabs.setAccessibleName("主导航")
        self.tabs.tabBar().setExpanding(False)
        self.tabs.addTab(self._measurement_page(), "测距")
        self.settings = SettingsPage()
        self.settings.saveRequested.connect(self.saveRequested)
        self.tabs.addTab(self.settings, "设置")
        self.log = QPlainTextEdit()
        self.log.setObjectName("eventLog")
        self.log.setReadOnly(True)
        self.log.setAccessibleName("运行日志")
        self.log.setPlaceholderText("监听和测距事件将显示在这里")
        self.log.setMaximumBlockCount(1500)
        log_page = QWidget()
        log_layout = QVBoxLayout(log_page)
        log_layout.setContentsMargins(0, 14, 0, 0)
        log_layout.addWidget(self.log)
        self.tabs.addTab(log_page, "运行日志")
        root.addWidget(self.tabs, 1)
        self.setCentralWidget(central)
        self.tabs.tabBar().setFocus()

    def _measurement_page(self) -> QWidget:
        page = QWidget()
        group = QHBoxLayout(page)
        group.setContentsMargins(0, 14, 0, 0)
        group.setSpacing(14)

        map_panel = QFrame()
        map_panel.setObjectName("mapPanel")
        layout = QVBoxLayout(map_panel)
        layout.setContentsMargins(13, 10, 13, 10)
        layout.setSpacing(8)
        map_header = QHBoxLayout()
        map_header.addWidget(heading("小地图"))
        map_header.addStretch()
        test_button = QPushButton("测试当前地图")
        test_button.clicked.connect(self.testRequested)
        map_header.addWidget(test_button)
        layout.addLayout(map_header)
        self.preview = MapPreview()
        layout.addWidget(self.preview, 1)
        self.legend = QLabel('<span style="color:#62d5bf;font-size:17px">○</span>&nbsp; 本人位置'
                             '&nbsp;&nbsp;&nbsp;&nbsp;<span style="color:#f4ca65;font-size:17px">◇</span>'
                             '&nbsp; 小队黄标')
        self.legend.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.legend.setObjectName("mapLegend")
        self.legend.setVisible(False)
        layout.addWidget(self.legend)
        group.addWidget(map_panel, 3)

        result_panel = QFrame()
        result_panel.setObjectName("resultPanel")
        result = QVBoxLayout(result_panel)
        result.setContentsMargins(18, 17, 18, 14)
        result.setSpacing(3)
        result.addWidget(heading("标记距离"))
        metric = QHBoxLayout()
        metric.setContentsMargins(0, 0, 0, 0)
        metric.setSpacing(7)
        self.distance_value = QLabel("—")
        self.distance_value.setObjectName("distanceValue")
        self.distance_value.setAccessibleName("标记距离")
        self.distance_unit = QLabel()
        self.distance_unit.setObjectName("distanceUnit")
        self.distance_unit.setContentsMargins(0, 0, 0, 6)
        metric.addWidget(self.distance_value, 0, Qt.AlignmentFlag.AlignBottom)
        metric.addWidget(self.distance_unit, 0, Qt.AlignmentFlag.AlignBottom)
        metric.addStretch()
        result.addLayout(metric)
        self.detection_status = QLabel()
        self.detection_status.setObjectName("readingState")
        self.detection_status.setTextFormat(Qt.TextFormat.PlainText)
        self.detection_status.setWordWrap(True)
        result.addWidget(self.detection_status)
        result.addSpacing(7)
        divider = QFrame()
        divider.setObjectName("divider")
        divider.setFixedHeight(1)
        result.addWidget(divider)
        self.region_status = self._source_row(result, "小地图定位")
        self.player_status = self._source_row(result, "本人位置来源")
        self.scale_status = self._source_row(result, "地图尺度来源")
        result.addStretch(1)
        self.overlay_hint = QLabel()
        self.overlay_hint.setObjectName("fieldCaption")
        self.overlay_hint.setWordWrap(True)
        result.addWidget(self.overlay_hint)
        actions = QHBoxLayout()
        self.preview_button = QPushButton()
        self.preview_button.clicked.connect(self.previewRequested)
        actions.addWidget(self.preview_button)
        self.overlay_save_button = QPushButton("保存调整")
        self.overlay_save_button.clicked.connect(self.overlaySaveRequested)
        actions.addWidget(self.overlay_save_button)
        result.addLayout(actions)
        self.cancel_overlay_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self.cancel_overlay_shortcut.activated.connect(self.previewRequested)
        self.set_overlay_editing(False)
        group.addWidget(result_panel, 2)
        self.begin_measurement(self._waiting_text())
        scroll = QScrollArea()
        scroll.setObjectName("measurementScroll")
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setWidget(page)
        return scroll

    @staticmethod
    def _source_row(layout: QVBoxLayout, title: str) -> QLabel:
        layout.addSpacing(5)
        label = QLabel(title)
        label.setObjectName("fieldCaption")
        layout.addWidget(label)
        value = QLabel("—")
        value.setAccessibleName(title)
        value.setWordWrap(True)
        value.setObjectName("fieldValue")
        layout.addWidget(value)
        return value

    def current_config(self) -> AppConfig:
        return self.settings.current_config()

    def apply_config(self, config: AppConfig) -> None:
        self.settings.apply_config(config)
        self.set_hotkey_display(hotkey_to_qt_sequence(config.hotkey))

    def _monitor_toggled(self, active: bool) -> None:
        self.set_hotkey_display(self._hotkey_display)
        self.monitoringToggled.emit(active)

    def _waiting_text(self) -> str:
        return f"回到游戏，按 {self._hotkey_display} 放置小队标记。"

    def set_hotkey_display(self, display: str) -> None:
        listener_error = self.monitoring_status.property("state") == "error"
        waiting = self.detection_status.text() in (self._waiting_text(), "监听已暂停")
        self._hotkey_display = display or "Ctrl+V"
        active = self.monitor_button.isChecked()
        self.monitor_button.setText("暂停监听" if active else "开始监听")
        if listener_error and not active:
            return
        state = f"监听中  ·  {self._hotkey_display}" if active else "已暂停"
        self.monitoring_status.setText(state)
        style_state(self.monitoring_status, "active" if active else "idle")
        if waiting or listener_error:
            self.set_detection_status(self._waiting_text() if active else "监听已暂停")

    def listener_failed(self) -> None:
        self.monitor_button.setChecked(False)
        self.monitoring_status.setText("热键监听失败")
        style_state(self.monitoring_status, "error")

    def begin_measurement(self, status: str) -> None:
        self.distance_value.setText("—")
        self.distance_unit.clear()
        for value in (self.region_status, self.player_status, self.scale_status):
            value.setText("—")
        self.preview.clear_frame()
        self.legend.hide()
        self.set_detection_status(status)

    def set_detection_status(self, text: str, *, error: bool = False) -> None:
        self.detection_status.setText(text)
        style_state(self.detection_status, "error" if error else "idle")

    def set_distance(self, distance_m: float, *, preview: bool = False) -> None:
        value, unit = distance_display_parts(distance_m)
        self.distance_value.setText(value)
        self.distance_unit.setText(unit)
        self.set_detection_status("地图测试 · 平面距离" if preview else "地图平面距离")

    def set_overlay_editing(self, editing: bool) -> None:
        self.preview_button.setText("取消调整" if editing else "调整游戏内提示")
        self.preview_button.setToolTip("恢复调整前的位置和大小" if editing else "预览并调整提示框的位置和大小")
        self.overlay_save_button.setVisible(editing)
        self.overlay_hint.setText("拖动提示框移动，滚动鼠标滚轮缩放。")
        self.overlay_hint.setVisible(editing)
        self.cancel_overlay_shortcut.setEnabled(editing)

    def show_preview(self, rgb: np.ndarray, result: DistanceResult | None = None) -> None:
        if result is None:
            self.preview.show_frame(rgb)
        else:
            self.preview.show_frame(rgb, result.player_xy, result.marker_xy)
        self.legend.setVisible(result is not None)

    def append_log(self, message: str) -> None:
        self.log.appendPlainText(message)

    def closeEvent(self, event: QCloseEvent) -> None:
        self.closing.emit()
        event.accept()
