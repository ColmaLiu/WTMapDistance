"""Editable map settings and their save feedback."""
from __future__ import annotations

from dataclasses import replace
from tempfile import TemporaryFile

from PySide6.QtCore import QSignalBlocker, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout,
    QKeySequenceEdit, QLabel, QLineEdit, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from .hotkey import hotkey_to_qt_sequence, qt_sequence_to_hotkey
from .models import AppConfig
from .paths import debug_dir


class SettingsPage(QWidget):
    saveRequested = Signal(object)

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

        section = QFrame()
        section.setObjectName("settingsSection")
        basic = QFormLayout(section)
        basic.setContentsMargins(16, 14, 16, 14)
        basic.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        basic.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        basic.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        basic.setHorizontalSpacing(16)
        basic.setVerticalSpacing(8)
        sections.addWidget(section)
        self.hotkey_edit = QKeySequenceEdit()
        self.hotkey_edit.setMaximumSequenceLength(1)
        self.hotkey_edit.setClearButtonEnabled(True)
        self.hotkey_edit.setMaximumWidth(216)
        self.hotkey_edit.setToolTip("点击后按下游戏里的小队标记键，清空后使用 Ctrl+V。")
        self.restrict_game = QCheckBox("仅在游戏位于前台时响应")
        self.capture_method = QComboBox()
        self.capture_method.addItem("前台游戏画面", "dxgi")
        self.capture_method.addItem("窗口捕获 · WGC", "wgc")
        self.capture_method.setToolTip("前台游戏画面只截取屏幕上可见的游戏区域。游戏被其他窗口遮挡时可使用窗口捕获。")
        self.debug_enabled = QCheckBox("记录点标和地图测试")
        self.debug_enabled.setToolTip("每次点标或地图测试都保存调试记录。测距成功时也能核对选中的黄标。")
        self.screen_index = QComboBox()
        self.screen_index.setAccessibleName("提示显示器")
        self.screen_index.setToolTip("选择游戏内距离提示出现的显示器。")
        basic.addRow("小队标记键", self.hotkey_edit)
        basic.addRow("截图方式", self.capture_method)
        basic.addRow("热键范围", self.restrict_game)
        self.capture_method.currentIndexChanged.connect(
            lambda: basic.setRowVisible(self.restrict_game, self.capture_method.currentData() == "wgc")
        )
        basic.setRowVisible(self.restrict_game, False)
        basic.addRow("提示显示器", self.screen_index)
        basic.addRow("调试记录", self.debug_enabled)
        self.debug_directory = QLineEdit()
        self.debug_directory.setReadOnly(True)
        self.debug_directory.setAccessibleName("记录目录")
        self.debug_directory.setPlaceholderText(str(debug_dir(create=False)))
        self.debug_directory.setMinimumWidth(60)
        choose_debug = QPushButton("选择目录")
        choose_debug.clicked.connect(self._choose_debug_dir)
        directory = QHBoxLayout()
        directory.addWidget(self.debug_directory, 1)
        directory.addWidget(choose_debug)
        basic.addRow("记录目录", directory)
        open_debug = QPushButton("打开记录目录")
        open_debug.clicked.connect(self._open_debug_dir)
        self.reset_debug_directory = QPushButton("恢复默认")
        self.reset_debug_directory.clicked.connect(lambda: self._set_debug_directory(""))
        directory_actions = QHBoxLayout()
        directory_actions.addWidget(open_debug)
        directory_actions.addWidget(self.reset_debug_directory)
        directory_actions.addStretch()
        basic.setLayout(basic.rowCount(), QFormLayout.ItemRole.FieldRole, directory_actions)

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

        self.hotkey_edit.keySequenceChanged.connect(self._edited)
        self.capture_method.currentIndexChanged.connect(self._edited)
        self.restrict_game.toggled.connect(self._edited)
        self.debug_enabled.toggled.connect(self._edited)
        self._loading = True
        self._screen_preference = 0
        self._screen_name = None
        self._refresh_screens()
        app = QApplication.instance()
        app.screenAdded.connect(self._refresh_screens)
        app.screenRemoved.connect(self._refresh_screens)
        app.primaryScreenChanged.connect(self._refresh_screens)
        self.screen_index.currentIndexChanged.connect(self._choose_screen)
        self.screen_index.activated.connect(self._choose_screen)
        self.apply_config(AppConfig())

    def _refresh_screens(self) -> None:
        screens = QApplication.screens()
        primary = QApplication.primaryScreen()
        with QSignalBlocker(self.screen_index):
            self.screen_index.clear()
            for i, screen in enumerate(screens):
                name = screen.name()
                label = name.removeprefix("\\\\.\\") or f"显示器 {i + 1}"
                if screen == primary:
                    label += "（主显示器）"
                self.screen_index.addItem(label, name)
            self._select_preferred_screen()
            self.screen_index.setEnabled(len(screens) > 1)
        self._edited()

    def _select_preferred_screen(self) -> None:
        index = (self.screen_index.findData(self._screen_name) if self._screen_name is not None
                 else self._screen_preference)
        if 0 <= index < self.screen_index.count():
            self._screen_preference = index
            self._screen_name = self.screen_index.itemData(index)
        else:
            index = 0
        self.screen_index.setCurrentIndex(index)

    def _choose_screen(self, index: int) -> None:
        self._screen_preference = index
        self._screen_name = self.screen_index.itemData(index)
        self._edited()

    def _form_values(self) -> dict:
        return {
            "hotkey": self.hotkey_edit.keySequence().toString(QKeySequence.SequenceFormat.PortableText),
            "screen_index": self._screen_preference,
            "restrict_to_game": self.restrict_game.isChecked(),
            "debug_enabled": self.debug_enabled.isChecked(),
            "debug_directory": self.debug_directory.text(),
            "capture_method": self.capture_method.currentData(),
        }

    def apply_config(self, config: AppConfig) -> None:
        self._loading = True
        try:
            if config.screen_index != self._screen_preference:
                self._screen_preference = config.screen_index
                self._screen_name = None
            with QSignalBlocker(self.screen_index):
                self._select_preferred_screen()
            self._base = config
            self.hotkey_edit.setKeySequence(QKeySequence(hotkey_to_qt_sequence(config.hotkey)))
            self.restrict_game.setChecked(config.restrict_to_game)
            self.capture_method.setCurrentIndex(self.capture_method.findData(config.capture_method))
            self.debug_enabled.setChecked(config.debug_enabled)
            self._set_debug_directory(config.debug_directory)
            self._saved_form = self._form_values()
            self._feedback("", "idle")
        finally:
            self._loading = False

    def current_config(self, *, connected_screen: bool = False) -> AppConfig:
        changed = {key: value for key, value in self._form_values().items() if value != self._saved_form[key]}
        if "hotkey" in changed:
            changed["hotkey"] = qt_sequence_to_hotkey(changed["hotkey"])
        if connected_screen:
            changed["screen_index"] = max(0, self.screen_index.currentIndex())
        return replace(self._base, **changed)

    def _set_debug_directory(self, directory: str) -> None:
        self.debug_directory.setText(directory)
        self.debug_directory.setToolTip(directory or self.debug_directory.placeholderText())
        self.reset_debug_directory.setEnabled(bool(directory))
        self._edited()

    def _choose_debug_dir(self) -> None:
        current = self.debug_directory.text() or self.debug_directory.placeholderText()
        selected = QFileDialog.getExistingDirectory(self, "选择调试记录目录", current)
        if not selected:
            return
        try:
            path = debug_dir(selected, create=False)
            with TemporaryFile(dir=path):
                pass
        except (OSError, ValueError) as exc:
            self._feedback(f"无法写入所选记录目录：{exc}", "error")
            return
        self._set_debug_directory("" if path == debug_dir(create=False) else str(path))

    def _open_debug_dir(self) -> None:
        try:
            path = debug_dir(self.debug_directory.text())
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
                self._feedback(f"请在文件资源管理器打开 {path}", "error")
        except (OSError, ValueError) as exc:
            self._feedback(f"无法打开调试记录目录：{exc}", "error")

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
