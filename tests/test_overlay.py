from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from wtmd import controller as module
from wtmd.config import ConfigStore
from wtmd.models import AppConfig, DistanceResult


@pytest.fixture
def controller(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication([])
    store = ConfigStore(tmp_path / "config.json")
    store.save(AppConfig(overlay_x_ratio=.413257, overlay_y_ratio=.476319, overlay_scale=1.25))
    monkeypatch.setattr(module, "ConfigStore", lambda: store)
    obj = module.ApplicationController(app)
    yield obj
    obj.shutdown()
    obj.window.deleteLater()
    obj.deleteLater()


def drag(editor, point, offset):
    QTest.mousePress(editor, Qt.MouseButton.LeftButton, pos=point)
    QTest.mouseMove(editor, point + offset)
    QTest.mouseRelease(editor, Qt.MouseButton.LeftButton, pos=point + offset)


def scroll(editor, delta):
    point = editor.rect().center()
    event = QWheelEvent(point, editor.mapToGlobal(point), QPoint(), QPoint(0, delta),
                        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                        Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(editor, event)
    assert event.isAccepted()


@pytest.mark.parametrize("cancel", ["button", "escape", "close"])
def test_cancel_discards_all_edits_even_after_game_updates(controller, monkeypatch, cancel):
    window, editor = controller.window, controller.overlay_editor
    saved = controller.store.load()
    original_bytes = controller.store.path.read_bytes()
    window.preview_button.click()
    assert window.preview_button.text() == "取消调整"
    assert not window.overlay_save_button.isHidden()
    initial = editor.placement()
    scroll(editor, 240)
    drag(editor, editor.rect().center(), QPoint(45, -30))
    assert all(a != b for a, b in zip(initial, editor.placement()))

    monkeypatch.setattr(controller.overlay, "show_message", lambda *_: pytest.fail("overlapping message"))
    controller._show_result(DistanceResult(123, "8111", (1, 1), (2, 2)))
    controller._fail("测试失败")
    assert editor.editing and window.detection_status.text() == "测试失败"
    if cancel == "button":
        window.preview_button.click()
    elif cancel == "escape":
        QTest.keyClick(editor, Qt.Key.Key_Escape)
    else:
        editor.close()
    assert not editor.editing and window.preview_button.text() == "调整游戏内提示"
    assert window.overlay_save_button.isHidden()
    assert controller.config == saved
    assert controller.store.path.read_bytes() == original_bytes
    window.preview_button.click()
    assert editor.placement() == initial


def test_wheel_scales_about_center_and_saves_only_on_confirmation(controller):
    window, editor = controller.window, controller.overlay_editor
    original = controller.store.load()
    window.preview_button.click()
    start_center = editor.geometry().center()
    start_size = editor.size()
    scroll(editor, 60)
    scroll(editor, 60)
    assert editor.placement() == (original.overlay_x_ratio, original.overlay_y_ratio, 1.35)
    assert editor.width() > start_size.width() and editor.height() > start_size.height()
    scroll(editor, 12000)
    assert editor.placement()[2] == 3.0
    scroll(editor, -12000)
    assert editor.placement()[2] == 0.6
    assert editor.geometry().center() == start_center
    assert controller.store.load() == original

    window.overlay_save_button.click()
    assert not editor.editing
    saved = controller.store.load()
    assert saved == controller.config and saved.overlay_scale == 0.6
    assert (saved.overlay_x_ratio, saved.overlay_y_ratio) == (original.overlay_x_ratio, original.overlay_y_ratio)
    window.preview_button.click()
    scroll(editor, 120)
    window.preview_button.click()
    assert controller.store.load() == saved


def test_drag_resize_save_can_retry_after_disk_failure(controller, monkeypatch):
    window, editor = controller.window, controller.overlay_editor
    window.preview_button.click()
    original = controller.store.load()
    drag(editor, editor.rect().center(), QPoint(50, 30))
    drag(editor, QPoint(editor.width() - 3, editor.height() - 3), QPoint(45, 25))
    x, y, scale = editor.placement()
    assert x > original.overlay_x_ratio and y > original.overlay_y_ratio and scale > original.overlay_scale
    assert controller.config == controller.store.load() == original

    def disk_error(_):
        raise OSError("只读")

    with monkeypatch.context() as patch:
        patch.setattr(controller.store, "save", disk_error)
        window.overlay_save_button.click()
        assert editor.editing and "只读" in window.overlay_hint.text()
        assert controller.config == controller.store.load() == original
    QTest.keyClick(editor, Qt.Key.Key_Return)
    assert not editor.editing
    saved = controller.store.load()
    assert (saved.overlay_x_ratio, saved.overlay_y_ratio, saved.overlay_scale) == (x, y, scale)
    controller._show_result(DistanceResult(123, "8111", (1, 1), (2, 2)))
    assert controller.overlay.isVisible() and controller.overlay.label.text()
    assert controller.overlay.windowFlags() & Qt.WindowType.WindowTransparentForInput
    assert controller.overlay.geometry().center() == editor.geometry().center()
