from wtmd.config import DEFAULT_HOTKEY, load_hotkey
from wtmd.hotkey import qt_sequence_to_hotkey


def test_hotkey_format_conversion():
    assert qt_sequence_to_hotkey("Ctrl+V") == "<ctrl>+v"
    assert qt_sequence_to_hotkey("Ctrl+Shift+F8") == "<ctrl>+<shift>+<f8>"
    assert qt_sequence_to_hotkey("Alt+Space") == "<alt>+<space>"


def test_read_only_compatibility_with_saved_binding(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    directory = tmp_path / "WTMapDistance"
    assert load_hotkey() == DEFAULT_HOTKEY
    assert not directory.exists()
    directory.mkdir()
    path = directory / "config.json"
    path.write_text('{"hotkey":"<alt>+<f8>", "map_roi":false}', encoding="utf-8")
    assert load_hotkey() == "<alt>+<f8>"
    path.write_text('{"hotkey":42}', encoding="utf-8")
    assert load_hotkey() == DEFAULT_HOTKEY
    path.write_bytes(b"{")
    assert load_hotkey() == DEFAULT_HOTKEY
