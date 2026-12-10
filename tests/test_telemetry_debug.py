import base64
import gzip
from hashlib import sha256
from io import BytesIO
import json
from threading import Event, Thread

from PIL import Image
import pytest

from wtmd import game_map as gm


INFO = b' { "valid":true, "map_min":[0,0], "map_max":[2000,2500], "map_generation":2 } '
GROUND = b'[{"type":"ground_model","icon":"Player","x":0.2,"y":0.4,"name":"extra"}]'
AIR = (b'[{"type":"aircraft","icon":"Player","x":0.1,"y":0.8},'
       b'{"type":"ground_model","icon":"Tank","color":"#fac81e","x":0.201,"y":0.4}]')


class Routes:
    def __init__(self):
        image = BytesIO()
        Image.new("RGB", (80, 96)).save(image, "PNG")
        self.bodies = {"/map_info.json": INFO, "/map_obj.json": GROUND, "/map.img?gen=2": image.getvalue()}
        self.calls = []
        self.diagnostics = {}

    def get(self, path, limit):
        self.calls.append(path)
        data = self.bodies[path]
        self.diagnostics = {"transport": "fixture", "endpoint": path, "http_status": 200,
                            "declared_bytes": len(data), "received_bytes": len(data)}
        return data


def test_raw_evidence_matches_network_without_extra_requests_and_preserves_anchor(monkeypatch):
    now = [50.0]
    monkeypatch.setattr(gm.time, "monotonic", lambda: now[0])
    routes = Routes()
    sampler = gm.GameMapSampler(transport=routes)
    sampler._poll()
    assert sampler.debug_evidence(48, 51, 50)["requests"] == []
    initial = list(routes.calls)
    routes.calls.clear()
    sampler.set_debug_enabled(True)
    sampler.set_debug_enabled(True)
    now[0] += 0.125
    sampler._poll()
    routes.bodies["/map_obj.json"] = AIR
    now[0] += 0.125
    sampler._poll()
    assert initial == ["/map_info.json", "/map_obj.json", "/map_info.json", "/map.img?gen=2", "/map_info.json"]
    assert routes.calls == ["/map_obj.json", "/map_info.json"] * 2

    evidence = sampler.debug_evidence(48, 51, 50)
    assert json.loads(gzip.decompress(gzip.compress(json.dumps(evidence).encode()))) == evidence
    for row, raw in zip(evidence["requests"], [GROUND, INFO, AIR, INFO], strict=True):
        assert row["body_state"] == "complete"
        assert row["captured_bytes"] == row["http"]["received_bytes"] == len(raw)
        assert base64.b64decode(row["body_base64"]) == raw
    assert [row["request_id"] for row in evidence["requests"]] == [1, 2, 3, 4]
    assert [row["sample_id"] for row in evidence["requests"]] == [2, 2, 3, 3]
    tank, aircraft = evidence["samples"]
    assert tank["sample_id"] == sampler.snapshot(50.125)["sample_id"]
    assert aircraft["sample_id"] == sampler.snapshot(50.25)["sample_id"]
    assert aircraft["telemetry"]["ground_vehicle_status"] == "confirmed_candidate"
    assert aircraft["telemetry"]["ground_vehicle_xy"] == [0.201, 0.4]
    assert aircraft["previous_ground_anchor"] == {"xy": [0.2, 0.4], "age_ms": 125, "observed_ms": 125}
    assert "extra" not in repr(tank["telemetry"])
    png = sampler.snapshot_map_png(tank["telemetry"])
    assert sha256(png).hexdigest() == tank["telemetry"]["map_image_sha256"]
    assert sampler.snapshot_map_png(aircraft["telemetry"]) is png
    assert sampler.snapshot_map_png(dict(tank["telemetry"], map={})) is None

    now[0] += 1.6
    sampler._poll()
    expired, = sampler.debug_evidence(51.7, 51.9, 50)["samples"]
    assert expired["telemetry"]["ground_vehicle_status"] == "no_ground_anchor"
    assert expired["previous_ground_anchor"] == {"xy": [0.201, 0.4], "observed_ms": 250, "age_ms": 1600}
    sampler.set_debug_enabled(False)
    assert sampler.debug_evidence(48, 52, 50)["samples"] == []
    sampler.set_debug_enabled(True)
    assert sampler.debug_evidence(48, 52, 50)["requests"] == []


@pytest.mark.parametrize(("payload", "code"), [
    (b"", "empty_body"), (b" \r\n\t", "whitespace_body"), (b" null ", "json_null"), (b"\xff\x00?", "bad_json"),
])
def test_invalid_payload_preserved_with_actual_lengths_and_source(payload, code):
    routes = Routes()
    routes.bodies["/map_obj.json"] = payload
    sampler = gm.GameMapSampler(transport=routes)
    sampler.set_debug_enabled(True)
    then = gm.time.monotonic()
    sampler._poll()
    evidence = sampler.debug_evidence(then, gm.time.monotonic(), then)
    row, = (r for r in evidence["requests"] if r["path"] == "/map_obj.json")
    assert row["result"] == code
    assert row["http"]["http_status"] == 200
    assert row["http"]["declared_bytes"] == row["http"]["received_bytes"] == len(payload)
    assert row["body_state"] == "complete"
    assert row["body_base64"] == base64.b64encode(payload).decode("ascii")
    sample, = evidence["samples"]
    assert sample["telemetry"]["player_status"] == code
    assert sample["sample_id"] == row["sample_id"]
    assert sample["previous_ground_anchor"] is None


def test_history_bounds_and_time_filter(monkeypatch):
    now = [1.0]
    monkeypatch.setattr(gm.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(gm._DebugHistory, "BODY_LIMIT", 7)
    monkeypatch.setattr(gm._DebugHistory, "TOTAL_BYTES", 21)
    monkeypatch.setattr(gm._DebugHistory, "SAMPLES", 2)
    sampler = gm.GameMapSampler(transport=Routes())
    sampler.set_debug_enabled(True)
    for t in (1.1, 1.2, 1.3):
        now[0] = t
        sampler._poll()
    evidence = sampler.debug_evidence(0, 2, 1)
    assert sum(row["captured_bytes"] for row in evidence["requests"]) == 21
    assert all(row["body_state"] == "truncated" for row in evidence["requests"])
    assert base64.b64decode(evidence["requests"][-1]["body_base64"]) == INFO[:7]
    assert [s["sample_id"] for s in evidence["samples"]] == [2, 3]
    assert evidence["evicted_through"] == {"requests_ms": 200, "samples_ms": 100}
    narrow = sampler.debug_evidence(1.25, 1.35, 1.3)
    assert all(row["start_ms"] == row["end_ms"] == 0 for row in narrow["requests"])
    assert [s["sample_id"] for s in narrow["samples"]] == [3]


def test_pending_request_visible_and_disable_drops_inflight_body(monkeypatch):
    routes = Routes()
    entered, release = Event(), Event()
    def read(path, limit):
        entered.set()
        assert release.wait(5)
        routes.diagnostics = {"http_status": 200, "declared_bytes": 4, "received_bytes": 4}
        return b"null"

    monkeypatch.setattr(routes, "get", read)
    sampler = gm.GameMapSampler(transport=routes)
    sampler.set_debug_enabled(True)
    start = gm.time.monotonic()
    thread = Thread(target=sampler._poll)
    thread.start()
    try:
        assert entered.wait(5)
        pending, = sampler.debug_evidence(start, gm.time.monotonic(), start)["requests"]
        assert pending["result"] == "in_progress"
        assert pending["end_ms"] is None
        sampler.set_debug_enabled(False)
        sampler.set_debug_enabled(True)
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    assert sampler.debug_evidence(start, gm.time.monotonic(), start)["requests"] == []
