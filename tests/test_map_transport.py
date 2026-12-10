from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import subprocess
from threading import Thread

import pytest

from wtmd import game_map, map_transport


pytestmark = pytest.mark.skipif(os.name != "nt", reason="requires Windows .NET Framework")


@pytest.fixture(scope="module")
def helper(tmp_path_factory):
    root = Path(__file__).resolve().parents[1]
    exe = tmp_path_factory.mktemp("map-helper") / "wtmd_map_http.exe"
    subprocess.run([str(root / "map_http" / "build.cmd"), str(exe)], check=True)
    return exe


@contextmanager
def endpoint(routes, visits):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            visits.append((self.path, self.client_address))
            status, headers, body = routes[self.path]
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            if body:
                self.wfile.write(body)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()


def test_one_helper_reuses_http_connection_and_recovers_on_next_request(helper, monkeypatch):
    monkeypatch.setattr(map_transport, "HELPER", helper)
    pixels = bytes(range(256)) * 1024
    objects = b'[{"icon":"Player","type":"ground_model","x":0.2,"y":0.3}]'
    routes = {path: (200, {"Content-Length": str(len(body))}, body) for path, body in [
        ("/map_info.json", b'{"valid":true}'), ("/map_obj.json", objects), ("/map.img?gen=3", pixels)]}
    visits = []
    with endpoint(routes, visits) as port:
        client = map_transport.FrameworkMapTransport(port)
        try:
            for path, (_, _, body) in routes.items():
                assert client.get(path, len(body)) == body
                assert client.diagnostics == {
                    "transport": "framework_http", "endpoint": path.split("?")[0], "http_status": 200,
                    "received_bytes": len(body), "declared_bytes": len(body),
                }
            assert len({address for _, address in visits}) == 1
            first = client._process
            first.kill()
            first.wait(timeout=3)
            assert client.get("/map_obj.json", 512 * 1024) == objects
            replacement = client._process
        finally:
            client.close()
        assert replacement.returncode == 0
        assert [path for path, _ in visits] == [*routes, "/map_obj.json"]


def test_bad_response_lengths_redirects_and_empty_bodies(helper, monkeypatch):
    monkeypatch.setattr(map_transport, "HELPER", helper)
    routes, visits = {}, []
    path = "/map_obj.json"
    with endpoint(routes, visits) as port:
        client = map_transport.FrameworkMapTransport(port)
        try:
            routes[path] = 200, {"Content-Length": "0"}, b""
            assert client.get(path, 10) == b""
            assert client.diagnostics["received_bytes"] == client.diagnostics["declared_bytes"] == 0
            routes[path] = 200, {"Content-Length": "12"}, b" " * 12
            with pytest.raises(map_transport.TransportError, match="^oversized$"):
                client.get(path, 10)
            assert client.diagnostics["declared_bytes"] == 12
            routes[path] = 302, {"Location": "/map.img", "Content-Length": "0"}, b""
            with pytest.raises(map_transport.TransportError, match="^http_error$"):
                client.get(path, 10)
            assert client.diagnostics["http_status"] == 302
            routes[path] = 200, {"Content-Length": "12", "Connection": "close"}, b"1234"
            with pytest.raises(map_transport.TransportError, match="^(incomplete|connection_error)$"):
                client.get(path, 100)
            assert client.diagnostics["declared_bytes"] == 12
            assert client.diagnostics["received_bytes"] == 4
            with pytest.raises(map_transport.TransportError) as exc:
                client.get(path, 100, error_prefix=2)
            assert exc.value.partial_body == b"12"
            routes[path] = 200, {"Connection": "close"}, b"[]"
            assert client.get(path, 100) == b"[]"
            assert client.diagnostics["declared_bytes"] is None
            assert client.diagnostics["received_bytes"] == 2
            with pytest.raises(ValueError):
                client.get("/other-endpoint", 100)
            assert all(sent == path for sent, _ in visits)
        finally:
            client.close()


def test_both_transports_report_partial_and_failed_http_evidence(helper, monkeypatch):
    monkeypatch.setattr(map_transport, "HELPER", helper)
    routes, visits = {}, []
    path = "/map_info.json"
    with endpoint(routes, visits) as port:
        monkeypatch.setattr(game_map, "HTTPConnection", lambda host, _, timeout: HTTPConnection(host, port, timeout))
        for transport in (map_transport.FrameworkMapTransport(port), game_map._PythonMapTransport()):
            sampler = game_map.GameMapSampler(transport=transport)
            try:
                sampler.set_debug_enabled(True)
                start = game_map.time.monotonic()
                routes[path] = 200, {"Content-Length": "12", "Connection": "close"}, b"1234"
                sampler._poll()
                routes[path] = 503, {"Content-Length": "0"}, b""
                sampler._poll()
                partial, failure = sampler.debug_evidence(start, game_map.time.monotonic(), start)["requests"]
                assert partial["result"] in {"incomplete", "connection_error"}
                assert partial["http"]["declared_bytes"] == 12
                assert partial["http"]["received_bytes"] == 4
                assert partial["captured_bytes"] == 4
                assert partial["body_state"] == "partial"
                assert partial["body_base64"] == "MTIzNA=="
                assert failure["result"] == "http_error"
                assert failure["http"]["http_status"] == 503
                assert failure["body_state"] == "unavailable"
                assert failure["body_base64"] is None
            finally:
                sampler.stop()
