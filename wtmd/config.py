"""Read an existing squad-marker binding for use as the recorder default."""
import json
import os
from pathlib import Path

DEFAULT_HOTKEY = "<ctrl>+v"


def load_hotkey() -> str:
    local_data = os.environ.get("LOCALAPPDATA")
    if local_data:
        path = Path(local_data) / "WTMapDistance" / "config.json"
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            return DEFAULT_HOTKEY
        if isinstance(saved, dict):
            key = saved.get("hotkey")
            if isinstance(key, str) and key.strip():
                return key.strip()
    return DEFAULT_HOTKEY
