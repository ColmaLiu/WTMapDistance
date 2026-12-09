"""Convert user-entered key names to pynput bindings."""
import re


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
