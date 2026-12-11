from __future__ import annotations

import os
import sys
from pathlib import Path


def project_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def app_data_dir(*, create: bool = True) -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or project_root())
    target = base / "WTMapDistance"
    if create:
        target.mkdir(parents=True, exist_ok=True)
    return target


def debug_dir(root: str | Path | None = None, *, create: bool = True) -> Path:
    target = Path(root) if root else app_data_dir(create=False) / "debug"
    if not target.is_absolute():
        raise ValueError(f"调试记录目录需要使用绝对路径：{target}")
    if create:
        target.mkdir(parents=True, exist_ok=True)
    return target
