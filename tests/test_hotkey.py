from __future__ import annotations

from wtmd.hotkey import hotkey_to_qt_sequence, qt_sequence_to_hotkey, validate_hotkey


def test_hotkey_format_conversion() -> None:
    assert qt_sequence_to_hotkey("Ctrl+V") == "<ctrl>+v"
    assert qt_sequence_to_hotkey("Ctrl+Shift+F8") == "<ctrl>+<shift>+<f8>"
    assert qt_sequence_to_hotkey("Alt+Space") == "<alt>+<space>"
    assert hotkey_to_qt_sequence("<ctrl>+v") == "Ctrl+V"
    assert hotkey_to_qt_sequence("<ctrl>+<shift>+<f8>") == "Ctrl+Shift+F8"


def test_hotkey_validation() -> None:
    assert validate_hotkey("<ctrl>+v")
    assert validate_hotkey("<alt>+<f8>")
    assert not validate_hotkey("<not-a-real-key>")
