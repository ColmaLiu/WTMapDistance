from __future__ import annotations

import re
from time import monotonic

from pynput import keyboard
from PySide6.QtCore import QObject, Signal


QT_TO_PYNPUT = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "alt": "alt",
    "shift": "shift",
    "meta": "cmd",
    "win": "cmd",
    "space": "space",
    "tab": "tab",
    "backtab": "tab",
    "enter": "enter",
    "return": "enter",
    "esc": "esc",
    "escape": "esc",
    "backspace": "backspace",
    "delete": "delete",
    "insert": "insert",
    "home": "home",
    "end": "end",
    "pageup": "page_up",
    "pagedown": "page_down",
    "up": "up",
    "down": "down",
    "left": "left",
    "right": "right",
    "capslock": "caps_lock",
    "numlock": "num_lock",
    "scrolllock": "scroll_lock",
    "print": "print_screen",
    "pause": "pause",
}

PYNPUT_TO_QT = {
    "ctrl": "Ctrl",
    "alt": "Alt",
    "shift": "Shift",
    "cmd": "Meta",
    "space": "Space",
    "tab": "Tab",
    "enter": "Enter",
    "esc": "Esc",
    "backspace": "Backspace",
    "delete": "Delete",
    "insert": "Insert",
    "home": "Home",
    "end": "End",
    "page_up": "PageUp",
    "page_down": "PageDown",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "caps_lock": "CapsLock",
    "num_lock": "NumLock",
    "scroll_lock": "ScrollLock",
    "print_screen": "Print",
    "pause": "Pause",
}


def qt_sequence_to_hotkey(sequence: str) -> str:
    text = sequence.strip()
    if not text:
        return "<ctrl>+v"
    parts = [part.strip() for part in text.split("+") if part.strip()]
    converted: list[str] = []
    for part in parts:
        key = part.casefold().replace(" ", "")
        mapped = QT_TO_PYNPUT.get(key)
        if mapped:
            converted.append(f"<{mapped}>")
        elif re.fullmatch(r"f\d{1,2}", key):
            converted.append(f"<{key}>")
        elif len(part) == 1:
            converted.append(part.casefold())
        else:
            converted.append(f"<{key.replace('-', '_')}>")
    return "+".join(converted) or "<ctrl>+v"


def hotkey_to_qt_sequence(hotkey: str) -> str:
    tokens = re.findall(r"<([^>]+)>|([^+]+)", hotkey)
    parts: list[str] = []
    for special, literal in tokens:
        key = (special or literal).strip().casefold()
        if not key:
            continue
        if key in PYNPUT_TO_QT:
            parts.append(PYNPUT_TO_QT[key])
        elif re.fullmatch(r"f\d{1,2}", key):
            parts.append(key.upper())
        elif len(key) == 1:
            parts.append(key.upper())
        else:
            parts.append(key.replace("_", " ").title().replace(" ", ""))
    return "+".join(parts) or "Ctrl+V"


def validate_hotkey(hotkey: str) -> bool:
    try:
        keyboard.HotKey.parse(hotkey)
    except (ValueError, TypeError):
        return False
    return True


class HotkeyListener(QObject):
    activated = Signal(float)
    failed = Signal(str)

    def __init__(self, hotkey: str = "<ctrl>+v") -> None:
        super().__init__()
        self.hotkey = hotkey
        self._listener: keyboard.GlobalHotKeys | None = None

    def start(self) -> None:
        self.stop()
        try:
            self._listener = keyboard.GlobalHotKeys({self.hotkey: lambda: self.activated.emit(monotonic())})
            self._listener.start()
        except (ValueError, OSError) as exc:
            self._listener = None
            self.failed.emit(str(exc))

    def stop(self) -> None:
        if self._listener is not None:
            self._listener.stop()
            self._listener = None
