"""Read game-recording files and check that their metadata matches the image."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from PIL import Image


def event_file(folder: Path, filename: str) -> Path:
    path = (folder / filename).resolve()
    if path.parent != folder.resolve():
        raise ValueError(f"文件不在事件目录内: {filename}")
    return path


def read_json_object(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} 应包含 JSON 对象")
    return value


def read_rgb_frame(folder: Path, key: str, entry: dict) -> np.ndarray:
    if entry.get("path") != f"{key}.png":
        raise ValueError(f"{key} PNG 文件名无效")
    with Image.open(event_file(folder, entry["path"])) as image:
        if image.format != "PNG" or image.mode != "RGB":
            raise ValueError(f"{key} 不是 RGB PNG")
        if entry.get("shape") != [image.height, image.width, 3]:
            raise ValueError(f"{key} 图片尺寸与清单不一致")
        return np.array(image)


def read_client_frame(folder: Path, key: str, shape: list | None = None) -> np.ndarray:
    path = event_file(event_file(folder, "full"), f"{key}.jpg")
    with Image.open(path) as image:
        if image.format != "JPEG":
            raise ValueError(f"{key} 完整画面格式错误")
        if shape is not None and shape != [image.height, image.width, 3]:
            raise ValueError(f"{key} 完整画面尺寸与清单不一致")
        return np.asarray(image.convert("RGB"))
