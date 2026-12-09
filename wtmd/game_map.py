"""War Thunder localhost map observations and the corresponding HUD base maps."""
from __future__ import annotations

from collections import deque
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
from io import BytesIO
import json
import math
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Event, Lock, Thread
import time

import numpy as np
from PIL import Image


class _Unavailable(Exception):
    """Reasons are fixed strings safe to save in a dataset."""


def _local_get(path: str, limit: int) -> bytes:
    # No proxy settings, redirects, remote hosts, auth headers or request body.
    conn = HTTPConnection("127.0.0.1", 8111, timeout=1.0)
    deadline = time.monotonic() + 1.5
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        if response.status != 200:
            raise _Unavailable("http_error")
        if response.length is not None and response.length > limit:
            raise _Unavailable("oversized")
        data = bytearray()
        while len(data) <= limit:
            if time.monotonic() > deadline:
                raise _Unavailable("timeout")
            block = response.read1(min(65536, limit + 1 - len(data)))
            if not block:
                if response.length:
                    raise _Unavailable("incomplete")
                return bytes(data)
            data.extend(block)
        raise _Unavailable("oversized")
    except (OSError, HTTPException) as exc:
        raise _Unavailable("connection_error") from exc
    finally:
        conn.close()


def _json(path: str):
    try:
        return json.loads(_local_get(path, 512 * 1024))
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise _Unavailable("bad_json") from exc


def _number(value) -> bool:
    return type(value) in (int, float) and abs(value) <= 1e12 and math.isfinite(value)


def _pair(value) -> bool:
    return isinstance(value, list) and len(value) == 2 and all(_number(v) for v in value)


def _map_info() -> dict:
    raw = _json("/map_info.json")
    if not isinstance(raw, dict) or raw.get("valid") is not True:
        raise _Unavailable("no_active_map")
    info = {k: raw[k] for k in ("map_min", "map_max", "grid_steps", "grid_size", "grid_zero")
            if _pair(raw.get(k))}
    if ("map_min" not in info or "map_max" not in info
            or any(b <= a for a, b in zip(info["map_min"], info["map_max"]))):
        raise _Unavailable("invalid_geometry")
    for k in ("grid_steps", "grid_size"):
        if k in info and min(info[k]) <= 0:
            del info[k]
    for k in ("hud_type", "map_generation"):
        if type(raw.get(k)) is int and 0 <= raw[k] < 2**31:
            info[k] = raw[k]
    return info


def _player(raw):
    if not isinstance(raw, list):
        raise _Unavailable("bad_objects")
    found = [o for o in raw if isinstance(o, dict) and str(o.get("icon", "")).casefold() == "player"]
    if len(found) == 1:
        xy = [found[0].get("x"), found[0].get("y")]
        if _pair(xy) and all(0 <= v <= 1 for v in xy):
            return xy
    return None


def _decode_image(data: bytes, formats: tuple[str, ...]) -> Image.Image:
    try:
        with Image.open(BytesIO(data)) as image:
            if (image.format not in formats or min(image.size) < 64
                    or max(image.size) > 2048 or getattr(image, "n_frames", 1) != 1):
                raise _Unavailable("unsupported_image")
            pixels = image.convert("RGB")
            pixels.info.clear()
            return pixels
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise _Unavailable("invalid_image") from exc


def _store_png(directory: Path, digest: str, png: bytes) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    dest = directory / (digest + ".png")
    if not dest.is_file():
        if sum(1 for _ in directory.glob("*.png")) >= 24:
            raise _Unavailable("cache_limit")
        handle = NamedTemporaryFile(dir=directory, suffix=".tmp", delete=False)
        tmp = Path(handle.name)
        try:
            with handle:
                handle.write(png)
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)


def _image_digest(snapshot: dict | None) -> str | None:
    if not isinstance(snapshot, dict) or snapshot.get("map_image_status") != "ok":
        return None
    if snapshot.get("status") not in ("ok", "no_player"):
        return None
    digest = snapshot.get("map_image_sha256")
    return digest if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest) else None


_MAX_MAP_PNG = 16 * 1024 * 1024


@lru_cache(maxsize=2)
def _load_verified_rgb(path: Path, digest: str, mtime_ns: int, size: int) -> np.ndarray:
    # Include the file revision in the cache key. Check the digest on first use
    # and again if a user replaces the image while working on a recording.
    with path.open("rb") as stream:
        png = stream.read(min(size, _MAX_MAP_PNG) + 1)
    if len(png) != size or sha256(png).hexdigest() != digest:
        raise _Unavailable("image_digest_mismatch")
    return np.asarray(_decode_image(png, ("PNG",)))


def load_recorded_map(event_folder: Path, snapshot: dict | None, *,
                      debug_session: bool = False) -> np.ndarray | None:
    """Read a map stored with a recorder run or an individual GUI debug session."""
    digest = _image_digest(snapshot)
    if digest is None:
        return None
    try:
        folder = event_folder.resolve()
        run = folder if debug_session else folder.parent
        directory = run / "maps"
        path = (directory / (digest + ".png")).resolve()
        if directory.resolve() != directory or path.parent != directory:
            return None
        stat = path.stat()
        if not 0 < stat.st_size <= _MAX_MAP_PNG or not path.is_file():
            return None
        return _load_verified_rgb(path, digest, stat.st_mtime_ns, stat.st_size)
    except (OSError, RuntimeError, _Unavailable):
        return None


@dataclass
class _MapImage:
    geometry: dict
    digest: str
    png: bytes
    rgb: np.ndarray


class GameMapSampler:
    """Read-only snapshots of recent 8111 samples. No requests before start()."""

    def __init__(self, map_dir: Path | None = None, *, poll_interval: float = 0.4):
        if not math.isfinite(poll_interval) or poll_interval <= 0:
            raise ValueError("poll_interval must be positive")
        self._directory = map_dir
        self._poll_interval = poll_interval
        self._stop = Event()
        self._lock = Lock()
        self._history = deque(maxlen=32)
        self._images: deque[_MapImage] = deque(maxlen=2)
        self._thread: Thread | None = None
        self._geometry = None
        self._digest = None
        self._image_status = "pending"
        self._retry_image_at = 0.0

    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("GameMapSampler already started")
        self._thread = Thread(target=self._run, name="wtmd-game-map", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)

    def snapshot(self, at: float) -> dict:
        """Return the last completed observation at or before monotonic time at."""
        with self._lock:
            for completed, observed, sample in reversed(self._history):
                if completed <= at:
                    age = round((at - observed) * 1000)
                    if age > 1500:
                        return {"status": "stale", "age_ms": age}
                    return {**deepcopy(sample), "age_ms": age}
        return {"status": "pending"}

    def _image_for(self, snapshot: dict | None) -> _MapImage | None:
        digest = _image_digest(snapshot)
        if digest is None:
            return None
        with self._lock:
            return next((image for image in reversed(self._images)
                         if image.digest == digest and image.geometry == snapshot.get("map")), None)

    def map_image(self, snapshot: dict | None) -> np.ndarray | None:
        """Get the read-only RGB map associated with a timestamped snapshot."""
        image = self._image_for(snapshot)
        return image.rgb if image is not None else None

    def save_snapshot_map(self, snapshot: dict | None, directory: Path) -> bool:
        image = self._image_for(snapshot)
        if image is None:
            return False
        try:
            _store_png(directory, image.digest, image.png)
            return True
        except (OSError, _Unavailable):
            return False

    def _run(self):
        while not self._stop.is_set():
            self._poll()
            self._stop.wait(self._poll_interval)

    def _poll(self):
        try:
            info = _map_info()
            if self._stop.is_set():
                return
            start = time.monotonic()
            player = _player(_json("/map_obj.json"))
            end = time.monotonic()
            if self._stop.is_set():
                return
            if _map_info() != info:
                raise _Unavailable("map_changed")
            if info != self._geometry:
                self._reset_map(info)
            observed = (start + end) / 2
            sample = {"status": "ok" if player is not None else "no_player",
                      "map": info, "player_xy": player,
                      "request_ms": round((end - start) * 1000),
                      "map_image_sha256": self._digest, "map_image_status": self._image_status}
        except _Unavailable as exc:
            self._reset_map(None)
            observed = time.monotonic()
            sample = {"status": str(exc)}
        with self._lock:
            self._history.append((time.monotonic(), observed, sample))
        if (self._geometry and not self._digest
                and time.monotonic() >= self._retry_image_at and not self._stop.is_set()):
            self._update_image()

    def _reset_map(self, info):
        self._geometry = info
        self._digest = None
        self._image_status = "pending"
        self._retry_image_at = 0.0

    def _update_image(self):
        gen = self._geometry.get("map_generation")
        path = "/map.img" if gen is None else f"/map.img?gen={gen}"
        try:
            data = _local_get(path, 4 * 1024 * 1024)
            if self._stop.is_set():
                return
            if _map_info() != self._geometry:
                raise _Unavailable("map_changed")
            pixels = _decode_image(data, ("PNG", "JPEG"))
            encoded = BytesIO()
            pixels.save(encoded, format="PNG", compress_level=3)
            png = encoded.getvalue()
            digest = sha256(png).hexdigest()
            if self._directory is not None:
                _store_png(self._directory, digest, png)
            image = _MapImage(self._geometry, digest, png, np.asarray(pixels))
            with self._lock:
                self._images.append(image)
            self._digest = digest
            self._image_status = "ok"
        except _Unavailable as exc:
            self._image_status = str(exc)
        except (ImportError, OSError):
            self._image_status = "cache_error"
        self._retry_image_at = time.monotonic() + 30
