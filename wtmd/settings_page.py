"""Editable map settings and their save feedback."""
from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QFrame, QGridLayout, QHBoxLayout,
    QKeySequenceEdit, QLabel, QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from .hotkey import hotkey_to_qt_sequence, qt_sequence_to_hotkey
from .models import AppConfig, MapRoi


def _section(parent: QVBoxLayout, title: str, hint: str = "") -> QVBoxLayout:
    section = QFrame()
    section.setObjectName("settingsSection")
    layout = QVBoxLayout(section)
    layout.setContentsMargins(16, 14, 16, 14)
    layout.setSpacing(9)
    heading = QLabel(title)
    heading.setObjectName("sectionTitle")
    layout.addWidget(heading)
    if hint:
        text = QLabel(hint)
        text.setObjectName("sectionHint")
        text.setWordWrap(True)
        layout.addWidget(text)
    parent.addWidget(section)
    return layout


def _form(section: QVBoxLayout) -> QFormLayout:
    form = QFormLayout()
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.FieldsStayAtSizeHint)
    form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
    form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    form.setHorizontalSpacing(16)
    form.setVerticalSpacing(8)
    section.addLayout(form)
    return form


def _load_number(field, config, key):
    value = getattr(config, key)
    field.setValue(value)
    if not field.minimum() <= value <= field.maximum():
        setattr(config, key, field.value())


class SettingsPage(QWidget):
    saveRequested = Signal(object)
    calibrateRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("settingsPage")
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)
        scroll = QScrollArea()
        scroll.setObjectName("settingsScroll")
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        content = QWidget()
        content.setObjectName("settingsContent")
        sections = QVBoxLayout(content)
        sections.setContentsMargins(0, 12, 4, 0)
        sections.setSpacing(10)

        basic = _form(_section(sections, "基本设置"))
        self.hotkey_edit = QKeySequenceEdit()
        self.hotkey_edit.setMaximumSequenceLength(1)
        self.hotkey_edit.setClearButtonEnabled(True)
        self.hotkey_edit.setMaximumWidth(216)
        self.hotkey_edit.setToolTip("点击后按下游戏里的小队标记键，清空后使用 Ctrl+V。")
        self.restrict_game = QCheckBox("仅在游戏位于前台时响应")
        self.capture_method = QComboBox()
        self.capture_method.addItem("无黄框 · 前台游戏画面", "dxgi")
        self.capture_method.addItem("窗口捕获 · WGC", "wgc")
        self.capture_method.setToolTip("无黄框模式读取显示器上可见的游戏客户区。游戏被其他窗口遮挡时可使用窗口捕获。")
        self.debug_enabled = QCheckBox("保存每次标记的调试会话")
        self.screen_index = QSpinBox()
        self.screen_index.setRange(0, 8)
        self.screen_index.setToolTip("显示器从 0 开始编号。游戏内距离提示和备用截图区域都使用所选显示器。")
        basic.addRow("小队标记键", self.hotkey_edit)
        basic.addRow("截图方式", self.capture_method)
        basic.addRow("热键范围", self.restrict_game)
        self.capture_method.currentIndexChanged.connect(
            lambda: basic.setRowVisible(self.restrict_game, self.capture_method.currentData() == "wgc")
        )
        basic.setRowVisible(self.restrict_game, False)
        basic.addRow("提示显示器", self.screen_index)
        basic.addRow("调试记录", self.debug_enabled)

        manual = _section(sections, "手动标定",
                          "默认使用 8111 自动测距。启用下方任一选项后，按每格米数换算距离。")
        grid = _form(manual)
        self.force_manual_scale = QCheckBox("使用网格测距")
        self.force_manual_scale.setToolTip("使用填写的每格米数。网格的像素间距默认从画面识别。")
        self.manual_scale = QDoubleSpinBox()
        self.manual_scale.setRange(10, 10000)
        self.manual_scale.setDecimals(0)
        self.manual_scale.setSuffix(" m / 格")
        self.manual_scale.setMaximumWidth(160)
        self.manual_scale.setAccessibleName("每格米数")
        self.force_manual_grid = QCheckBox("指定网格间距")
        self.force_manual_grid.setToolTip("直接使用填写的每格米数和每格像素数测距。")
        self.grid_spacing = QDoubleSpinBox()
        self.grid_spacing.setRange(5, 500)
        self.grid_spacing.setDecimals(1)
        self.grid_spacing.setSuffix(" px / 格")
        self.grid_spacing.setMaximumWidth(160)
        self.grid_spacing.setAccessibleName("每格像素数")
        grid.addRow(self.force_manual_scale, self.manual_scale)
        grid.addRow(self.force_manual_grid, self.grid_spacing)
        self.calibrate_button = QPushButton("点击校准网格")
        self.calibrate_button.setObjectName("calibrateGrid")
        self.calibrate_button.clicked.connect(self.calibrateRequested.emit)
        manual.addWidget(self.calibrate_button, 0, Qt.AlignmentFlag.AlignLeft)

        fallback = _section(sections, "备用截图区域", "自动定位失败时，按显示器宽高的比例取图。各项取值为 0 到 1。")
        coords = QGridLayout()
        coords.setHorizontalSpacing(8)
        coords.setVerticalSpacing(8)
        fallback.addLayout(coords)
        self.roi_x, self.roi_y, self.roi_w, self.roi_h = (QDoubleSpinBox() for _ in range(4))
        self._roi_inputs = {"x_ratio": self.roi_x, "y_ratio": self.roi_y,
                            "width_ratio": self.roi_w, "height_ratio": self.roi_h}
        for i, (label, field) in enumerate(zip(("左", "上", "宽", "高"), self._roi_inputs.values())):
            field.setRange(0.0, 1.0)
            field.setDecimals(4)
            field.setSingleStep(0.001)
            field.setMaximumWidth(106)
            caption = QLabel(label)
            caption.setBuddy(field)
            coords.addWidget(caption, i // 2, (i % 2) * 2)
            coords.addWidget(field, i // 2, (i % 2) * 2 + 1, Qt.AlignmentFlag.AlignLeft)
        coords.setColumnStretch(4, 1)
        sections.addStretch()
        scroll.setWidget(content)
        root.addWidget(scroll, 1)

        footer = QFrame()
        footer.setObjectName("settingsFooter")
        actions = QHBoxLayout(footer)
        actions.setContentsMargins(4, 4, 4, 4)
        self.feedback_label = QLabel()
        self.feedback_label.setObjectName("settingsFeedback")
        self.feedback_label.setWordWrap(True)
        self.feedback_label.setTextFormat(Qt.TextFormat.PlainText)
        self.save_button = QPushButton("保存设置")
        self.save_button.setObjectName("saveSettings")
        self.save_button.clicked.connect(lambda: self.saveRequested.emit(self.current_config()))
        actions.addWidget(self.feedback_label, 1)
        actions.addWidget(self.save_button)
        root.addWidget(footer)

        self.force_manual_scale.toggled.connect(self._update_manual_fields)
        self.force_manual_grid.toggled.connect(self._update_manual_fields)
        self.hotkey_edit.keySequenceChanged.connect(self._edited)
        self.capture_method.currentIndexChanged.connect(self._edited)
        for box in (self.restrict_game, self.debug_enabled, self.force_manual_scale, self.force_manual_grid):
            box.toggled.connect(self._edited)
        for spin in (self.screen_index, self.manual_scale, self.grid_spacing, *self._roi_inputs.values()):
            spin.valueChanged.connect(self._edited)
        self.apply_config(AppConfig())

    def _update_manual_fields(self) -> None:
        manual_spacing = self.force_manual_grid.isChecked()
        self.manual_scale.setEnabled(manual_spacing or self.force_manual_scale.isChecked())
        self.grid_spacing.setEnabled(manual_spacing)

    def _form_values(self) -> dict:
        sequence = self.hotkey_edit.keySequence().toString(QKeySequence.SequenceFormat.PortableText)
        return dict(hotkey=sequence, manual_scale_m=self.manual_scale.value(),
                    manual_grid_px=self.grid_spacing.value(), force_manual_scale=self.force_manual_scale.isChecked(),
                    force_manual_grid=self.force_manual_grid.isChecked(), screen_index=self.screen_index.value(),
                    restrict_to_game=self.restrict_game.isChecked(), debug_enabled=self.debug_enabled.isChecked(),
                    capture_method=self.capture_method.currentData(),
                    **{key: field.value() for key, field in self._roi_inputs.items()})

    def apply_config(self, config: AppConfig) -> None:
        self._loading = True
        try:
            self._base = replace(config, map_roi=replace(config.map_roi) if config.map_roi is not None else MapRoi())
            self.hotkey_edit.setKeySequence(QKeySequence(hotkey_to_qt_sequence(config.hotkey)))
            _load_number(self.manual_scale, self._base, "manual_scale_m")
            _load_number(self.grid_spacing, self._base, "manual_grid_px")
            self.force_manual_scale.setChecked(config.force_manual_scale)
            self.force_manual_grid.setChecked(config.force_manual_grid)
            self._update_manual_fields()
            _load_number(self.screen_index, self._base, "screen_index")
            self.restrict_game.setChecked(config.restrict_to_game)
            self.capture_method.setCurrentIndex(self.capture_method.findData(config.capture_method))
            self.debug_enabled.setChecked(config.debug_enabled)
            for key, field in self._roi_inputs.items():
                _load_number(field, self._base.map_roi, key)
            self._saved_form = self._form_values()
            self._feedback("", "idle")
        finally:
            self._loading = False

    def current_config(self) -> AppConfig:
        # Preserve untouched high-precision values from older files, including
        # other coordinates when the user edits one field of the fallback ROI.
        changed = {key: value for key, value in self._form_values().items() if value != self._saved_form[key]}
        roi_changes = {key: changed.pop(key) for key in self._roi_inputs if key in changed}
        if "hotkey" in changed:
            changed["hotkey"] = qt_sequence_to_hotkey(changed["hotkey"])
        return replace(self._base, map_roi=replace(self._base.map_roi, **roi_changes), **changed)

    def _edited(self) -> None:
        if not self._loading:
            if self._form_values() == self._saved_form:
                self._feedback("", "idle")
            else:
                self._feedback("尚未保存", "dirty")

    def set_feedback(self, message: str, error: bool = False) -> None:
        if not error:
            self.apply_config(self.current_config())
        self._feedback(message, "error" if error else "success")

    def _feedback(self, message: str, state: str) -> None:
        self.feedback_label.setText(message)
        if self.feedback_label.property("state") != state:
            self.feedback_label.setProperty("state", state)
            style = self.feedback_label.style()
            style.unpolish(self.feedback_label)
            style.polish(self.feedback_label)
