from dataclasses import replace
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QFileDialog, QLabel, QPushButton, QScrollArea

from wtmd.models import AppConfig
from wtmd.paths import debug_dir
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


@pytest.fixture
def screens(page, monkeypatch):
    displays = [SimpleNamespace(name=lambda i=i: rf"\\.\DISPLAY{i}") for i in (1, 2, 3)]
    monkeypatch.setattr(QApplication, "screens", lambda: displays)
    monkeypatch.setattr(QApplication, "primaryScreen", lambda: displays[0])
    page._refresh_screens()
    return displays


def test_existing_settings_round_trip_through_one_field_edit(page, screens):
    config = AppConfig(
        hotkey="<alt>+<f10>", screen_index=2,
        debug_enabled=True, capture_method="wgc", restrict_to_game=False,
        overlay_x_ratio=.314159, overlay_y_ratio=.642424, overlay_duration_ms=1325, overlay_scale=1.6,
    )
    page.apply_config(config)
    assert page.current_config() == config
    assert page.feedback_label.property("state") == "idle"
    page.screen_index.setCurrentIndex(1)
    assert page.current_config() == replace(config, screen_index=1)
    assert page.feedback_label.text() == "尚未保存"


def test_mouse_selection_uses_connected_screen_and_refreshes_after_unplug(page, screens):
    apply_window_theme(page)
    page.resize(640, 480)
    page.show()
    assert QTest.qWaitForWindowExposed(page)
    selector = page.screen_index
    assert [selector.itemText(i) for i in range(selector.count())] == [
        "DISPLAY1（主显示器）", "DISPLAY2", "DISPLAY3",
    ]
    QTest.mouseClick(selector, Qt.MouseButton.LeftButton,
                     pos=QPoint(selector.width() - 8, selector.height() // 2))
    view = selector.view()
    assert QTest.qWaitForWindowExposed(view.window())
    QTest.qWait(QApplication.doubleClickInterval())
    option = view.model().index(2, 0)
    view.scrollTo(option)
    point = view.visualRect(option).center()
    assert view.viewport().rect().contains(point) and view.indexAt(point) == option
    QTest.mouseMove(view.viewport(), point)
    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=point)
    assert page.current_config().screen_index == 2
    del screens[1]
    page._refresh_screens()
    assert selector.currentText() == "DISPLAY3" and page.current_config().screen_index == 1
    selected_screen = screens.pop()
    page._refresh_screens()
    assert selector.count() == 1 and not selector.isEnabled()
    assert page.current_config(connected_screen=True).screen_index == 0
    assert page.current_config().screen_index == 1
    screens.append(selected_screen)
    page._refresh_screens()
    assert selector.currentText() == "DISPLAY3" and page.current_config(connected_screen=True).screen_index == 1


def test_disconnected_saved_screen_survives_unrelated_save(page, screens):
    external = screens.pop()
    page._refresh_screens()
    page.apply_config(AppConfig(screen_index=2))
    page.debug_enabled.setChecked(True)
    saved = []
    page.saveRequested.connect(saved.append)
    page.save_button.click()
    assert saved[0].screen_index == 2 and saved[0].debug_enabled
    assert page.current_config(connected_screen=True).screen_index == 0
    page.set_feedback("设置已保存")
    screens.append(external)
    page._refresh_screens()
    assert page.screen_index.currentText() == "DISPLAY3"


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


def test_choose_open_and_restore_debug_directory(page, tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    custom = tmp_path / "本局 记录"
    custom.mkdir()
    selected = [str(custom), ""]
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: selected.pop(0))
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(Path(url.toLocalFile())) or True)
    choose = next(b for b in page.findChildren(QPushButton) if b.text() == "选择目录")
    browse = next(b for b in page.findChildren(QPushButton) if b.text() == "打开记录目录")
    choose.click()
    assert page.current_config().debug_directory == str(custom)
    assert page.feedback_label.property("state") == "dirty"
    assert list(custom.iterdir()) == []
    browse.click()
    assert opened == [custom]
    page.set_feedback("设置已保存")
    choose.click()  # Cancel in the directory picker preserves the saved choice and feedback.
    assert page.current_config().debug_directory == str(custom)
    assert page.feedback_label.property("state") == "success"
    page.reset_debug_directory.click()
    assert page.current_config().debug_directory == "" and not page.reset_debug_directory.isEnabled()
    assert not debug_dir(create=False).exists()
    browse.click()
    assert opened[-1] == debug_dir(create=False) and opened[-1].is_dir()


def test_unavailable_debug_directory_shows_error_and_keeps_previous_selection(page, tmp_path, monkeypatch):
    original = tmp_path / "之前的目录"
    original.mkdir()
    page.apply_config(AppConfig(debug_directory=str(original)))
    invalid = tmp_path / "已经变成普通文件"
    invalid.write_text("", encoding="utf-8")
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(invalid))
    page._choose_debug_dir()
    assert page.feedback_label.property("state") == "error"
    assert page.current_config().debug_directory == str(original)
    page.apply_config(AppConfig(debug_directory=str(invalid)))
    page._open_debug_dir()
    assert page.feedback_label.property("state") == "error"
    assert "无法打开" in page.feedback_label.text()


def test_failed_desktop_open_displays_chosen_path(page, tmp_path, monkeypatch):
    page.apply_config(AppConfig(debug_directory=str(tmp_path)))
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda _: False)
    page._open_debug_dir()
    assert page.feedback_label.property("state") == "error"
    assert str(tmp_path) in page.feedback_label.text()
