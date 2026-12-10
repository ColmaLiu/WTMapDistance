"""War Thunder localhost map observations and the corresponding HUD base maps."""
from __future__ import annotations

from base64 import b64encode
from collections import deque
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from http.client import HTTPConnection, HTTPException, RemoteDisconnected
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
from threading import Event, Lock, Thread
import time

import numpy as np
from PIL import Image

from .map_transport import FrameworkMapTransport, TransportError as _Unavailable


class _PythonMapTransport:
    """One worker owns this connection. HTTPConnection reconnects after close()."""

    def __init__(self):
        self.connection = HTTPConnection("127.0.0.1", 8111, timeout=1.0)
        self.diagnostics = {}

    def close(self):
        self.connection.close()

    def _response(self, path):
        self.connection.request("GET", path, headers={"Connection": "keep-alive"})
        return self.connection.getresponse()

    def get(self, path: str, limit: int, *, error_prefix: int = 0) -> bytes:
        diag = self.diagnostics = {"transport": "python_http", "endpoint": path,
                                   "received_bytes": 0, "declared_bytes": None, "http_status": None}
        deadline = time.monotonic() + 1.5
        reused = self.connection.sock is not None
        data = bytearray()
        try:
            try:
                response = self._response(path)
            except (RemoteDisconnected, BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                # The server may have already retired a previously idle socket.
                if not reused:
                    raise
                self.close()
                response = self._response(path)
            with response:
                diag.update(http_status=response.status, declared_bytes=response.length)
                if response.status != 200:
                    raise _Unavailable("http_error")
                if response.length is not None and response.length > limit:
                    raise _Unavailable("oversized")
                while len(data) <= limit:
                    if time.monotonic() > deadline:
                        raise _Unavailable("timeout")
                    block = response.read1(min(65536, limit + 1 - len(data)))
                    if not block:
                        if response.length:
                            raise _Unavailable("incomplete")
                        return bytes(data)
                    data.extend(block)
                    diag["received_bytes"] = len(data)
                raise _Unavailable("oversized")
        except _Unavailable as exc:
            self.close()
            if error_prefix and data:
                exc.partial_body = bytes(data[:error_prefix])
            raise
        except (OSError, HTTPException) as exc:
            self.close()
            diag["error_detail"] = type(exc).__name__
            if isinstance(exc, OSError) and exc.errno is not None:
                diag["error_detail"] += f" ({exc.errno})"
            partial = bytes(data[:error_prefix]) if error_prefix and data else None
            raise _Unavailable("timeout" if isinstance(exc, TimeoutError) else "connection_error",
                               partial_body=partial) from exc


class _LocalMapClient:
    def __init__(self, transport=None):
        if transport is None:
            # The Windows distribution includes the framework client. Source
            # checkouts can still run before the optional helper is compiled.
            use_framework = os.name == "nt" and (getattr(sys, "frozen", False) or
                            Path(__file__).with_name("wtmd_map_http.exe").is_file())
            transport = FrameworkMapTransport() if use_framework else _PythonMapTransport()
        self.transport = transport
        self.debug = None
        self.sample_id = 0

    @property
    def diagnostics(self):
        return self.transport.diagnostics

    def close(self):
        self.transport.close()

    def get(self, path, limit):
        return self._read(path, limit, decode_json=False)

    def json(self, path: str):
        return self._read(path, 512 * 1024, decode_json=True)

    def _read(self, path, limit, *, decode_json):
        debug = self.debug
        if debug is None:
            data = self.transport.get(path, limit)
            return self._decode_json(data) if decode_json else data

        debug.begin_request(self.sample_id, path, time.monotonic())
        data, result, complete = None, "ok", False
        try:
            if isinstance(self.transport, (_PythonMapTransport, FrameworkMapTransport)):
                data = self.transport.get(path, limit, error_prefix=min(limit, debug.BODY_LIMIT))
            else:
                data = self.transport.get(path, limit)
            complete = True
            return self._decode_json(data) if decode_json else data
        except _Unavailable as exc:
            result = str(exc)
            if not complete:
                data = exc.partial_body
            raise
        finally:
            if self.debug is debug:
                debug.finish_request(time.monotonic(), result, self.diagnostics, data, complete)

    @staticmethod
    def _decode_json(data):
        if not data:
            raise _Unavailable("empty_body")
        if not data.strip():
            raise _Unavailable("whitespace_body")
        try:
            value = json.loads(data)
        except (ValueError, UnicodeError, RecursionError) as exc:
            raise _Unavailable("bad_json") from exc
        if value is None:
            raise _Unavailable("json_null")
        return value


def _number(value) -> bool:
    return type(value) in (int, float) and abs(value) <= 1e12 and math.isfinite(value)


def _pair(value) -> bool:
    return isinstance(value, list) and len(value) == 2 and all(_number(v) for v in value)


def _map_info(raw) -> dict:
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


def same_map_geometry(first, second):
    """HUD mode can change when the driver takes control of a scout drone."""
    return isinstance(first, dict) and isinstance(second, dict) and all(
        first.get(key) == second.get(key)
        for key in ("map_generation", "map_min", "map_max", "grid_steps", "grid_size", "grid_zero")
    )


GROUND_VEHICLE_COLOR = "#fac81e"


def _object_xy(row):
    xy = [row.get("x"), row.get("y")]
    return xy if _pair(xy) and all(0 <= value <= 1 for value in xy) else None


def _object_icon(row):
    icon = row.get("icon")
    return icon.strip() if isinstance(icon, str) else ""


def ground_vehicle_candidate(row):
    """Return only the recorded fields of a matching non-Player ground object."""
    if not isinstance(row, dict):
        return None
    kind = row.get("type")
    if not isinstance(kind, str) or kind.strip().casefold() != "ground_model":
        return None
    icon = _object_icon(row)
    if icon.casefold() == "player":
        return None
    color = row.get("color")
    if color is None:
        if row.get("color[]") != [250, 200, 30]:
            return None
    elif not isinstance(color, str) or color.strip().lower() != GROUND_VEHICLE_COLOR:
        return None
    xy = _object_xy(row)
    if xy is None:
        return None
    return {"type": "ground_model", "icon": icon, "color": GROUND_VEHICLE_COLOR,
            "x": xy[0], "y": xy[1]}


def _map_objects(raw):
    if isinstance(raw, dict):
        if raw.get("valid") is False:
            raise _Unavailable("objects_unavailable")
        raw = raw.get("objects")
    if not isinstance(raw, list):
        raise _Unavailable("bad_objects")
    found = [o for o in raw if isinstance(o, dict) and _object_icon(o).casefold() == "player"]
    candidates = [candidate for obj in raw if (candidate := ground_vehicle_candidate(obj)) is not None]
    if len(found) == 1:
        xy = _object_xy(found[0])
        if xy is not None:
            # The type belongs to the unique local object. Map-wide hud_type
            # cannot distinguish a tank from its scout drone.
            kind = found[0].get("type")
            kind = kind.strip().lower() if isinstance(kind, str) else None
            kind = kind if kind and re.fullmatch(r"[a-z0-9_]{1,48}", kind) else None
            return xy, kind, candidates
    return None, None, candidates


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


def _unavailable_sample(status):
    return {"status": status, "player_xy": None, "player_object_type": None,
            "ground_vehicle_xy": None, "ground_vehicle_status": "no_player", "ground_vehicle_candidates": []}


class _DebugHistory:
    # Ordinary JSON responses fit the same 512 KiB bound used by the live reader.
    # A byte budget separately bounds retention if every response is large.
    BODY_LIMIT = 512 * 1024
    TOTAL_BYTES = 32 * 1024 * 1024
    SECONDS = 16
    REQUESTS = 256
    SAMPLES = 128

    def __init__(self, enabled_since):
        self.enabled_since = enabled_since
        self._lock = Lock()
        self._requests = deque()
        self._samples = deque()
        self._bytes = 0
        self._sequence = 0
        self._last_removed_request = None
        self._last_removed_sample = None
        self._pending = None

    def begin_request(self, sample_id, path, started):
        with self._lock:
            self._sequence += 1
            self._pending = (self._sequence, sample_id, path, started)

    def finish_request(self, finished, result, diagnostics, body, complete):
        prefix = body[:self.BODY_LIMIT] if body is not None else None
        size = len(prefix) if prefix is not None else 0
        if prefix is None:
            state = "unavailable"
        elif len(body) > size or diagnostics.get("received_bytes", 0) > size:
            state = "truncated" if complete else "partial_truncated"
        else:
            state = "complete" if complete else "partial"
        with self._lock:
            request_id, sample_id, path, started = self._pending
            self._pending = None
            row = {"request_id": request_id, "sample_id": sample_id, "path": path, "result": result,
                   "http": dict(diagnostics), "body_state": state, "captured_bytes": size}
            self._requests.append((started, finished, row, prefix))
            self._bytes += size
            while self._requests and (len(self._requests) > self.REQUESTS or self._bytes > self.TOTAL_BYTES
                                      or self._requests[0][1] < finished - self.SECONDS):
                _, self._last_removed_request, previous, _ = self._requests.popleft()
                self._bytes -= previous["captured_bytes"]

    def sample(self, observed, completed, sample, previous_anchor):
        with self._lock:
            self._samples.append((observed, completed, sample, previous_anchor))
            while self._samples and (len(self._samples) > self.SAMPLES or self._samples[0][1] < completed - self.SECONDS):
                _, self._last_removed_sample, _, _ = self._samples.popleft()

    def export(self, start, end, origin):
        def offset(stamp):
            return round((stamp - origin) * 1000, 3) if stamp is not None else None

        # The worker publishes immutable bytes and snapshots. Serialization and
        # normalization of their timestamps run outside the sampling lock.
        with self._lock:
            requests = [r for r in self._requests if r[1] >= start and r[0] <= end]
            samples = [s for s in self._samples if start <= s[1] <= end]
            pending = self._pending
            evicted = {"requests_ms": offset(self._last_removed_request), "samples_ms": offset(self._last_removed_sample)}
        rows = []
        for started, finished, row, body in requests:
            rows.append({**row, "http": dict(row["http"]), "start_ms": offset(started), "end_ms": offset(finished),
                         "body_base64": b64encode(body).decode("ascii") if body is not None else None})
        if pending is not None and pending[3] <= end:
            seq, sample_id, path, started = pending
            rows.append({"request_id": seq, "sample_id": sample_id, "path": path, "start_ms": offset(started),
                         "end_ms": None, "result": "in_progress", "http": None, "body_base64": None,
                         "captured_bytes": 0, "body_state": "in_progress"})
        return {"schema_version": 1, "window_ms": [offset(start), offset(end)],
                "enabled_since_ms": offset(self.enabled_since), "evicted_through": evicted,
                "limits": {"seconds": self.SECONDS, "requests": self.REQUESTS, "samples": self.SAMPLES,
                           "bytes_per_body": self.BODY_LIMIT, "total_body_bytes": self.TOTAL_BYTES},
                "requests": rows,
                "samples": [{"sample_id": sample["sample_id"], "observed_ms": offset(observed),
                             "completed_ms": offset(completed), "telemetry": deepcopy(sample),
                             "previous_ground_anchor": None if anchor is None else {
                                 "xy": list(anchor[0]), "observed_ms": offset(anchor[1]),
                                 "age_ms": round((observed - anchor[1]) * 1000, 3)}}
                            for observed, completed, sample, anchor in samples]}


class GameMapSampler:
    """Read-only snapshots of recent 8111 samples. No requests before start()."""

    def __init__(self, map_dir: Path | None = None, *, poll_interval: float = 1 / 8, transport=None):
        if not math.isfinite(poll_interval) or poll_interval <= 0:
            raise ValueError("poll_interval must be positive")
        self._directory = map_dir
        self._poll_interval = poll_interval
        self._client = _LocalMapClient(transport)
        self._stop = Event()
        self._lock = Lock()
        self._history = deque(maxlen=32)
        self._images: deque[_MapImage] = deque(maxlen=2)
        self._thread: Thread | None = None
        self._geometry = None
        self._ground_anchor: tuple[list, float] | None = None
        self._digest = None
        self._image_status = "pending"
        self._image_failure = None
        self._retry_image_at = 0.0

    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("GameMapSampler already started")
        self._thread = Thread(target=self._run, name="wtmd-game-map", daemon=True)
        self._thread.start()

    def set_debug_enabled(self, enabled: bool) -> None:
        with self._lock:
            if enabled and self._client.debug is None:
                self._client.debug = _DebugHistory(time.monotonic())
            elif not enabled:
                self._client.debug = None

    def debug_evidence(self, start: float, end: float, origin: float) -> dict:
        """Export the requested monotonic time window with offsets relative to origin."""
        if not all(map(math.isfinite, (start, end, origin))) or end < start:
            raise ValueError("invalid debug time window")
        with self._lock:
            debug = self._client.debug
        return (debug or _DebugHistory(None)).export(start, end, origin)

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
        else:
            self._client.close()

    def snapshot(self, at: float) -> dict:
        """Return the last completed observation at or before monotonic time at."""
        with self._lock:
            for completed, observed, sample in reversed(self._history):
                if completed <= at:
                    age = round((at - observed) * 1000)
                    if age > 1500:
                        return {**_unavailable_sample("stale"), "age_ms": age, "sample_id": sample["sample_id"]}
                    return {**deepcopy(sample), "age_ms": age}
        return _unavailable_sample("pending")

    def _image_for(self, snapshot: dict | None) -> _MapImage | None:
        digest = _image_digest(snapshot)
        if digest is None:
            return None
        with self._lock:
            return next((image for image in reversed(self._images)
                         if image.digest == digest and same_map_geometry(image.geometry, snapshot.get("map"))), None)

    def map_image(self, snapshot: dict | None) -> np.ndarray | None:
        """Get the read-only RGB map associated with a timestamped snapshot."""
        image = self._image_for(snapshot)
        return image.rgb if image is not None else None

    def snapshot_map_png(self, snapshot: dict | None) -> bytes | None:
        """Pin the immutable PNG matching this sample for deferred debug writes."""
        image = self._image_for(snapshot)
        return image.png if image is not None else None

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
        next_poll = time.monotonic()
        try:
            while not self._stop.is_set():
                self._poll()
                now = time.monotonic()
                if self._geometry is None:
                    next_poll = now + 0.4
                else:
                    next_poll += self._poll_interval
                    if next_poll < now:
                        missed = math.ceil((now - next_poll) / self._poll_interval)
                        next_poll += missed * self._poll_interval
                self._stop.wait(max(0, next_poll - now))
        finally:
            self._client.close()

    def _read_info(self):
        return _map_info(self._client.json("/map_info.json"))

    def _ground_vehicle(self, player, kind, candidates, observed, info):
        if player is None or kind not in ("ground_model", "aircraft"):
            self._ground_anchor = None
            return None, "no_player" if player is None else "unknown_vehicle"
        if kind == "ground_model":
            self._ground_anchor = (player, observed)
            return player, "controlled_ground"

        if self._ground_anchor and not 0 <= observed - self._ground_anchor[1] <= 1.5:
            self._ground_anchor = None
        if not candidates:
            return None, "no_candidate"
        if len(candidates) != 1:
            return None, "ambiguous_candidates"
        if self._ground_anchor is None:
            return None, "no_ground_anchor"

        previous, then = self._ground_anchor
        point = [candidates[0]["x"], candidates[0]["y"]]
        dx, dy = ((new - old) * (high - low) for new, old, low, high in
                  zip(point, previous, info["map_min"], info["map_max"]))
        if math.hypot(dx, dy) > 10.0 + 45.0 * (observed - then):
            return None, "discontinuous"
        self._ground_anchor = (point, observed)
        return point, "confirmed_candidate"

    def _poll(self):
        self._client.sample_id += 1
        previous_anchor = self._ground_anchor
        try:
            # The last successful post-request map check is also the first
            # bound on this object request. Discard the sample on any change.
            info = self._geometry or self._read_info()
            if self._stop.is_set():
                return
            start = time.monotonic()
            player_error = None
            try:
                player, kind, candidates = _map_objects(self._client.json("/map_obj.json"))
            except _Unavailable as exc:
                player, kind, candidates = None, None, []
                player_error = str(exc)
            end = time.monotonic()
            # The map check below is a different request on the same connection.
            objects_request = dict(self._client.diagnostics)
            if self._stop.is_set():
                return
            current_info = self._read_info()
            if not same_map_geometry(current_info, info):
                raise _Unavailable("map_changed")
            if not same_map_geometry(current_info, self._geometry):
                self._reset_map(current_info)
            else:
                self._geometry = current_info
            observed = (start + end) / 2
            previous_anchor = self._ground_anchor
            ground_xy, ground_status = self._ground_vehicle(player, kind, candidates, observed, current_info)
            sample = {"status": "ok" if player is not None else "no_player",
                      "map": current_info, "player_xy": player, "player_object_type": kind,
                      "ground_vehicle_candidates": candidates,
                      "ground_vehicle_xy": ground_xy, "ground_vehicle_status": ground_status,
                      "request_ms": round((end - start) * 1000),
                      "map_image_sha256": self._digest, "map_image_status": self._image_status}
            if player_error is not None:
                sample["player_status"] = player_error
            sample["request_diagnostics"] = objects_request
            if self._image_failure:
                sample["map_image_request"] = self._image_failure
        except _Unavailable as exc:
            self._reset_map(None)
            observed = time.monotonic()
            sample = _unavailable_sample(str(exc))
            sample["request_diagnostics"] = dict(self._client.diagnostics)
        with self._lock:
            sample["sample_id"] = self._client.sample_id
            completed = time.monotonic()
            self._history.append((completed, observed, sample))
            if self._client.debug is not None:
                self._client.debug.sample(observed, completed, sample, previous_anchor)
        if (self._geometry and not self._digest
                and time.monotonic() >= self._retry_image_at and not self._stop.is_set()):
            self._update_image()

    def _reset_map(self, info):
        self._geometry = info
        self._ground_anchor = None
        self._digest = None
        self._image_status = "pending"
        self._image_failure = None
        self._retry_image_at = 0.0

    def _update_image(self):
        gen = self._geometry.get("map_generation")
        path = "/map.img" if gen is None else f"/map.img?gen={gen}"
        retry_after = 30
        try:
            data = self._client.get(path, 4 * 1024 * 1024)
            image_request = dict(self._client.diagnostics)
            if self._stop.is_set():
                return
            try:
                if not same_map_geometry(self._read_info(), self._geometry):
                    raise _Unavailable("map_changed")
            except _Unavailable:
                self._reset_map(None)
                raise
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
            self._image_failure = None
        except _Unavailable as exc:
            self._image_status = str(exc)
            self._image_failure = dict(self._client.diagnostics)
            if self._image_status in ("unsupported_image", "invalid_image"):
                self._image_failure = image_request
            if self._image_status in ("connection_error", "timeout", "incomplete", "map_changed"):
                retry_after = 1
        except (ImportError, OSError):
            self._image_status = "cache_error"
        self._retry_image_at = time.monotonic() + retry_after
