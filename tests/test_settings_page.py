from dataclasses import replace
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QScrollArea

from wtmd.models import AppConfig
from wtmd.settings_page import SettingsPage
from wtmd.window_theme import apply_window_theme


@pytest.fixture
def page():
    app = QApplication.instance() or QApplication([])
    widget = SettingsPage()
    yield widget
    widget.close()
    widget.deleteLater()
    app.processEvents()


def test_existing_settings_round_trip_through_one_field_edit(page):
    config = AppConfig(
        hotkey="<alt>+<f10>", screen_index=2,
        debug_enabled=True, capture_method="wgc", restrict_to_game=False,
        overlay_x_ratio=.314159, overlay_y_ratio=.642424, overlay_duration_ms=1325, overlay_scale=1.6,
    )
    page.apply_config(config)
    assert page.current_config() == config
    assert page.feedback_label.property("state") == "idle"
    page.screen_index.setValue(1)
    assert page.current_config() == replace(config, screen_index=1)
    assert page.feedback_label.text() == "尚未保存"


def test_key_capture_and_save_emit_edit_without_assuming_success(page):
    saved = []
    page.saveRequested.connect(saved.append)
    page.show()
    page.hotkey_edit.setFocus()
    QTest.keyClick(page.hotkey_edit, Qt.Key.Key_F8, Qt.KeyboardModifier.ShiftModifier)
    assert page.current_config().hotkey == "<shift>+<f8>"
    page.save_button.click()
    assert len(saved) == 1 and saved[0].hotkey == "<shift>+<f8>"
    assert page.feedback_label.property("state") == "dirty"
    page.set_feedback("无法保存", error=True)
    assert page.feedback_label.text() == "无法保存" and page.feedback_label.property("state") == "error"
    page.debug_enabled.setChecked(True)
    assert page.feedback_label.property("state") == "dirty"
    page.save_button.click()
    page.set_feedback("设置已保存")
    assert page.feedback_label.property("state") == "success"
    page.debug_enabled.setChecked(False)
    page.debug_enabled.setChecked(True)
    assert page.feedback_label.property("state") == "idle"
    assert len(saved) == 2


def test_clearing_hotkey_displays_default_after_save(page):
    page.hotkey_edit.clear()
    assert page.feedback_label.property("state") == "dirty"
    assert page.current_config().hotkey == "<ctrl>+v"
    page.set_feedback("设置已保存")
    assert page.hotkey_edit.keySequence().toString() == "Ctrl+V"


def test_capture_mode_preserves_explicit_desktop_test_setting(page):
    assert AppConfig.from_dict({}).capture_method == "dxgi"
    saved = AppConfig.from_dict({"restrict_to_game": False})
    assert saved.capture_method == "wgc" and not saved.game_only
    page.apply_config(saved)
    page.capture_method.setCurrentIndex(page.capture_method.findData("dxgi"))
    assert page.restrict_game.isHidden() and page.current_config().game_only
    assert AppConfig.from_dict(page.current_config().to_dict()).capture_method == "dxgi"
    page.capture_method.setCurrentIndex(page.capture_method.findData("wgc"))
    assert not page.restrict_game.isHidden() and not page.current_config().game_only


def test_small_window_scrolls_with_save_always_visible(page):
    apply_window_theme(page)
    page.resize(330, 150)
    page.show()
    QApplication.processEvents()
    scroll = page.findChild(QScrollArea, "settingsScroll")
    assert scroll.verticalScrollBar().maximum() > 0
    assert scroll.horizontalScrollBar().maximum() == 0
    basic = page.hotkey_edit.parentWidget()
    assert page.screen_index.parentWidget() is basic
    assert any(label.text() == "提示显示器" for label in basic.findChildren(QLabel))
    position = page.save_button.mapTo(page, QPoint())
    scroll.ensureWidgetVisible(page.debug_enabled)
    assert scroll.verticalScrollBar().value() > 0
    assert page.save_button.mapTo(page, QPoint()) == position
    assert page.rect().contains(page.save_button.mapTo(page, page.save_button.rect().bottomRight()))


@pytest.mark.parametrize("width", [330, 896])
def test_debug_directory_button_has_its_own_row(page, width):
    apply_window_theme(page)
    page.resize(width, 540)
    page.show()
    QApplication.processEvents()
    checkbox = page.debug_enabled
    button = next(b for b in page.findChildren(QPushButton) if b.text() == "打开记录目录")
    assert button.x() == checkbox.x()
    assert button.y() - (checkbox.y() + checkbox.height()) >= 8
    assert checkbox.width() >= checkbox.sizeHint().width()
