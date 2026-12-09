import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QScrollArea

from wtmd.models import AppConfig, MapRoi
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


@pytest.mark.parametrize("scale,grid", [(False, False), (True, False), (False, True), (True, True)])
def test_existing_settings_round_trip_through_one_field_edit(page, scale, grid):
    config = AppConfig(
        hotkey="<alt>+<f10>", force_manual_scale=scale, force_manual_grid=grid,
        manual_scale_m=137.25, manual_grid_px=67.425, screen_index=2,
        debug_enabled=True, restrict_to_game=False, overlay_x_ratio=.31, overlay_y_ratio=.64,
        overlay_duration_ms=1325, overlay_scale=1.6, map_roi=MapRoi(.12555, .22222, .32515, .4),
    )
    page.apply_config(config)
    assert page.current_config() == config
    assert page.manual_scale.isEnabled() == (scale or grid)
    assert page.grid_spacing.isEnabled() == grid and page.calibrate_button.isEnabled()
    assert page.feedback_label.property("state") == "idle"
    page.roi_h.setValue(.43)
    result = page.current_config()
    assert result.map_roi == MapRoi(.12555, .22222, .32515, .43)
    assert config.map_roi.height_ratio == .4
    result.map_roi.height_ratio = .4
    assert result == config
    assert page.feedback_label.text() == "尚未保存"


def test_manual_fields_follow_checkboxes_and_retain_their_values(page):
    page.force_manual_grid.setChecked(True)
    assert page.manual_scale.isEnabled() and page.grid_spacing.isEnabled()
    page.manual_scale.setValue(175)
    page.grid_spacing.setValue(44.2)
    page.force_manual_scale.setChecked(True)
    page.force_manual_grid.setChecked(False)
    assert page.manual_scale.isEnabled() and not page.grid_spacing.isEnabled()
    page.force_manual_scale.setChecked(False)
    assert not page.manual_scale.isEnabled() and not page.grid_spacing.isEnabled()
    assert page.calibrate_button.isEnabled()
    assert (page.current_config().manual_scale_m, page.current_config().manual_grid_px) == (175, 44.2)
    page.force_manual_grid.setChecked(True)
    assert (page.manual_scale.value(), page.grid_spacing.value()) == (175, 44.2)


def test_key_capture_and_save_emit_edit_without_assuming_success(page):
    saved, calibrations = [], []
    page.saveRequested.connect(saved.append)
    page.calibrateRequested.connect(lambda: calibrations.append(True))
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
    page.calibrate_button.click()
    assert calibrations == [True] and len(saved) == 2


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
    page.resize(330, 300)
    page.show()
    QApplication.processEvents()
    scroll = page.findChild(QScrollArea, "settingsScroll")
    assert scroll.verticalScrollBar().maximum() > 0
    assert scroll.horizontalScrollBar().maximum() == 0
    basic = page.hotkey_edit.parentWidget()
    assert page.screen_index.parentWidget() is basic
    assert any(label.text() == "提示显示器" for label in basic.findChildren(QLabel))
    position = page.save_button.mapTo(page, QPoint())
    scroll.ensureWidgetVisible(page.roi_h)
    assert scroll.verticalScrollBar().value() > 0
    assert page.save_button.mapTo(page, QPoint()) == position
    assert page.rect().contains(page.save_button.mapTo(page, page.save_button.rect().bottomRight()))
