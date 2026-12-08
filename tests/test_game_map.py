"""Exercise the game-map client using only a loopback fixture, never the game."""
from hashlib import sha256
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
import tempfile
from threading import Thread
import time
import unittest
from unittest.mock import patch

from PIL import Image, PngImagePlugin

from wtmd import game_map as gm


INFO = {"valid": True, "map_min": [-2048, -1024], "map_max": [2048, 1024],
        "grid_steps": [200, 250], "map_generation": 1, "hud_type": 1, "private": "redacted"}
OBJECTS = [{"icon": "Player", "x": 0.3, "y": 0.4, "name": "redacted"},
           {"icon": "HeavyTank", "x": 0.12345, "y": 0.54321, "name": "redacted"}]


class TestGameMap(unittest.TestCase):
    def test_simulated_api_and_image_deduplication(self):
        image = BytesIO()
        meta = PngImagePlugin.PngInfo()
        meta.add_text("unused", "redacted")
        Image.new("RGB", (128, 64)).save(image, "PNG", pnginfo=meta)
        routes = {"/map_info.json": json.dumps(INFO).encode(),
                  "/map_obj.json": json.dumps(OBJECTS).encode(),
                  "/map.img?gen=1": image.getvalue()}
        visits = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                visits.append(self.path)
                data = routes[self.path]
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server, tempfile.TemporaryDirectory() as root:
            worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
            worker.start()
            try:
                def connect(host, port, timeout):
                    self.assertEqual((host, port), ("127.0.0.1", 8111))
                    return HTTPConnection(*server.server_address, timeout=timeout)

                with patch.object(gm, "HTTPConnection", connect):
                    sampler = gm.GameMapSampler(Path(root))
                    # Windows Python may quantize monotonic time to 15.6 ms.
                    before = time.monotonic() - 0.05
                    self.assertEqual(sampler.snapshot(before), {"status": "pending"})
                    sampler._poll()
                    sampler._poll()
                    now = time.monotonic()
                    snap = sampler.snapshot(now)
                    self.assertEqual(snap["status"], "ok")
                    self.assertEqual(snap["player_xy"], [0.3, 0.4])
                    self.assertEqual(snap["map"]["grid_steps"], [200, 250])
                    self.assertNotIn("redacted", repr(snap))
                    self.assertNotIn("0.12345", repr(snap))
                    self.assertEqual(snap["map_image_status"], "ok")
                    digest = snap["map_image_sha256"]
                    saved = (Path(root) / (digest + ".png")).read_bytes()
                    self.assertEqual(sha256(saved).hexdigest(), digest)
                    self.assertNotIn(b"redacted", saved)
                    self.assertEqual(visits.count("/map.img?gen=1"), 1)
                    self.assertEqual(sampler.snapshot(before)["status"], "pending")
                    self.assertEqual(sampler.snapshot(now + 4)["status"], "stale")
                    routes["/map_obj.json"] = b"[]"
                    sampler._poll()
                    self.assertEqual(sampler.snapshot(time.monotonic())["status"], "no_player")
                    routes["/map_info.json"] = b'{"valid":false}'
                    sampler._poll()
                    self.assertEqual(sampler.snapshot(time.monotonic())["status"], "no_active_map")
            finally:
                server.shutdown()
                worker.join()

    def test_mid_poll_map_change(self):
        sampler = gm.GameMapSampler()
        with patch.object(gm, "_json", side_effect=[INFO, OBJECTS, dict(INFO, hud_type=2)]):
            sampler._poll()
        self.assertEqual(sampler.snapshot(time.monotonic())["status"], "map_changed")

    def test_image_failure_preserves_measurement(self):
        with tempfile.TemporaryDirectory() as root:
            sampler = gm.GameMapSampler(Path(root))
            with patch.object(gm, "_json", side_effect=lambda path: INFO if "info" in path else OBJECTS), \
                    patch.object(gm, "_local_get", return_value=b"not a map") as fetch:
                sampler._poll()
                sampler._poll()
                self.assertEqual(fetch.call_count, 1)
            snap = sampler.snapshot(time.monotonic())
            self.assertEqual(snap["status"], "ok")
            self.assertIsNone(snap["map_image_sha256"])
            self.assertEqual(snap["map_image_status"], "invalid_image")
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_requires_one_unambiguous_self_and_finite_coords(self):
        for data in [[], OBJECTS * 2, [{"icon": "Player", "x": True, "y": 0.5}],
                     [{"icon": "Player", "x": 0.0, "y": float("nan")}],
                     [{"icon": "Player", "x": -0.5, "y": 1.0}], [{"color": "yellow", "x": 0, "y": 0}]]:
            self.assertIsNone(gm._player(data))
        self.assertEqual(gm._player([{"icon": "PLAYER", "x": 0.0, "y": 1.0}]), [0.0, 1.0])

    def test_oversized_redirect_and_invalid_map(self):
        for status, size, reason in [(302, 0, "http_error"), (200, 513, "oversized")]:
            with patch.object(gm, "HTTPConnection") as conn:
                resp = conn.return_value.getresponse.return_value
                resp.status, resp.length = status, size
                with self.assertRaisesRegex(gm._Unavailable, reason):
                    gm._local_get("/map_obj.json", 512)
                conn.return_value.close.assert_called_once()
        sampler = gm.GameMapSampler()
        with patch.object(gm, "_json", return_value=dict(INFO, map_max=[-2048, 0])):
            sampler._poll()
        self.assertEqual(sampler.snapshot(time.monotonic())["status"], "invalid_geometry")


if __name__ == "__main__":
    unittest.main()
