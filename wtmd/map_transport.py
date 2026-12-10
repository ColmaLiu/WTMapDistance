"""Read War Thunder's loopback map endpoints over a persistent .NET HTTP connection."""
from __future__ import annotations

from pathlib import Path
import re
import subprocess


HELPER = Path(__file__).with_name("wtmd_map_http.exe")
_IMAGE_PATH = re.compile(r"/map\.img(?:\?gen=([0-9]{1,10}))?\Z")
_RESULTS = {"ok", "connection_error", "timeout", "http_error", "incomplete", "oversized"}


class TransportError(Exception):
    """A short failure code suitable for an offline trace."""

    def __init__(self, code, *, partial_body=None):
        super().__init__(code)
        self.partial_body = partial_body


class FrameworkMapTransport:
    """Owned by the sampler thread. Launch the helper on the first request."""

    def __init__(self, port: int = 8111):
        if type(port) is not int or not 0 < port <= 65535:
            raise ValueError("invalid loopback port")
        self._port = port
        self._process = None
        self.diagnostics = {}

    def _start(self):
        return subprocess.Popen(
            [str(HELPER), str(self._port)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def close(self):
        proc, self._process = self._process, None
        if proc is None:
            return
        try:
            proc.stdin.close()  # EOF releases the helper and its connection pool.
        except OSError:
            pass
        proc.stdout.close()
        try:
            proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

    def get(self, path: str, limit: int, *, error_prefix: int = 0) -> bytes:
        if path in ("/map_info.json", "/map_obj.json"):
            maximum = 512 * 1024
        else:
            match = _IMAGE_PATH.fullmatch(path)
            if not match or int(match.group(1) or "0") > 2**31 - 1:
                raise ValueError("unknown map endpoint")
            maximum = 4 * 1024 * 1024
        if type(limit) is not int or not 0 < limit <= maximum:
            raise ValueError("invalid map response limit")
        if type(error_prefix) is not int or not 0 <= error_prefix <= limit:
            raise ValueError("invalid error response prefix")

        self.diagnostics = {"transport": "framework_http", "endpoint": path.split("?")[0],
                            "http_status": None, "declared_bytes": None, "received_bytes": 0}
        try:
            if self._process is not None and self._process.poll() is not None:
                self.close()
            if self._process is None:
                self._process = self._start()
            proc = self._process
            suffix = f" {error_prefix}" if error_prefix else ""
            proc.stdin.write(f"{limit} {path}{suffix}\n".encode("ascii"))
            proc.stdin.flush()
            header = proc.stdout.readline(192)
            if not header.endswith(b"\n"):
                raise ValueError("missing reply")
            status, http, declared, received, detail = header.decode("ascii").rstrip("\n").split(" ")
            http, declared, received = int(http), int(declared), int(received)
            if status not in _RESULTS or received < 0 or not re.fullmatch(r"[a-zA-Z0-9_-]+", detail):
                raise ValueError("invalid reply")
            self.diagnostics.update(http_status=http or None, declared_bytes=declared if declared >= 0 else None,
                                    received_bytes=received)
            if detail != "-":
                self.diagnostics["error_detail"] = detail
            if status != "ok":
                size = min(received, error_prefix)
                prefix = proc.stdout.read(size) if size else None
                if size and len(prefix) != size:
                    raise ValueError("short error prefix")
                raise TransportError(status, partial_body=prefix)
            if http != 200 or received > limit or declared not in (-1, received):
                raise ValueError("inconsistent reply")
            body = proc.stdout.read(received)
            if len(body) != received:
                raise ValueError("short pipe read")
            return body
        except (OSError, ValueError) as exc:
            self.diagnostics["error_detail"] = type(exc).__name__
            self.close()
            raise TransportError("transport_unavailable") from exc
