from __future__ import annotations

import os
import sys
from pathlib import Path


def project_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def resource_path(relative: str) -> Path:
    bundle_root = Path(getattr(sys, "_MEIPASS", project_root()))
    return bundle_root / relative


def app_data_dir() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", project_root()))
    target = base / "WTMapDistance"
    target.mkdir(parents=True, exist_ok=True)
    return target


def debug_dir() -> Path:
    target = app_data_dir() / "debug"
    target.mkdir(parents=True, exist_ok=True)
    return target
