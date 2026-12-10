from unittest.mock import patch

import pytest

from wtmd import game_map as gm


MAP = {"valid": True, "map_generation": 1, "hud_type": 1,
       "map_min": [-512, -1024], "map_max": [512, 1024]}
TANK = {"icon": "Player", "type": "ground_model", "x": 0.25, "y": 0.25}
DRONE = {"icon": "Player", "type": "aircraft", "x": 0.9, "y": 0.8}


def candidate(dx=0, dy=0):
    """Position relative to TANK in metres on the 1024 x 2048 m map."""
    return {"type": "ground_model", "icon": "HeavyTank", "color": "#fac81e",
            "x": TANK["x"] + dx / 1024, "y": TANK["y"] + dy / 2048}


@pytest.fixture
def poll():
    sampler = gm.GameMapSampler()

    def sample(at, objects, info=MAP):
        def read(path):
            if path == "/map_info.json":
                return info
            assert path == "/map_obj.json"
            if isinstance(objects, Exception):
                raise objects
            return objects

        with patch.object(sampler._client, "json", side_effect=read), patch.object(sampler, "_update_image"), \
                patch.object(gm.time, "monotonic", return_value=at):
            sampler._poll()
            return sampler.snapshot(at)
    return sample


def test_object_list_retains_only_valid_ground_candidate_fields():
    raw = candidate()
    rgb = dict(raw)
    del rgb["color"]
    rgb["color[]"] = [250, 200, 30]
    alt = {**rgb, "type": "GROUND_MODEL", "icon": None, "name": "private"}
    other = {**raw, "color": "#FAC81E"}
    ignored = [{**rgb, "color": "#ff0000"}, {**rgb, "color": ""}, {**rgb, "color[]": [250, 200, 30, 0]},
               {**rgb, "color[]": [250, 200, 31]}, {**rgb, "color[]": "250,200,30"},
               {**rgb, "icon": "pLaYeR"}, {**rgb, "type": "aircraft"}, {**rgb, "x": True},
               {**rgb, "x": -0.1}, {**rgb, "y": float("inf")}]
    assert all(gm.ground_vehicle_candidate(row) is None for row in ignored)
    xy, kind, candidates = gm._map_objects({"objects": [DRONE, alt, other]})
    assert xy == [DRONE["x"], DRONE["y"]] and kind == "aircraft"
    assert candidates == [{**raw, "icon": ""}, raw]


def test_unique_air_candidate_must_follow_recent_ground_track(poll):
    assert poll(1, [DRONE, candidate()])["ground_vehicle_status"] == "no_ground_anchor"
    ground = poll(2, [TANK, candidate(), candidate(50)])
    assert ground["ground_vehicle_status"] == "controlled_ground"
    assert ground["ground_vehicle_xy"] == [TANK["x"], TANK["y"]]

    # Exactly 10 m at zero elapsed and 77.5 m after 1.5 s are inclusive.
    for at, dx, dy in [(2, 10, 0), (3.5, 10, 77.5), (5.0, 87.5, 77.5)]:
        point = candidate(dx, dy)
        snap = poll(at, [DRONE, point], dict(MAP, hud_type=2))
        assert snap["ground_vehicle_status"] == "confirmed_candidate"
        assert snap["ground_vehicle_xy"] == [point["x"], point["y"]]
        assert snap["ground_vehicle_xy"] != snap["player_xy"]


def test_indeterminate_samples_never_supply_or_refresh_ground_positions(poll):
    poll(0, [TANK])
    for at, candidates, expected in [
        (0.125, [], "no_candidate"),
        (0.25, [candidate(), candidate(200)], "ambiguous_candidates"),
        (0.5, [candidate(dy=33)], "discontinuous"),  # >32.5 m on the longer map axis.
        (1.5001, [candidate()], "no_ground_anchor"),
    ]:
        snap = poll(at, [DRONE, *candidates])
        assert snap["ground_vehicle_status"] == expected
        assert snap["ground_vehicle_xy"] is None
        assert snap["ground_vehicle_candidates"] == candidates
    # The next directly observed ground position starts a fresh track.
    poll(2, [TANK])
    assert poll(2.1, [DRONE])["ground_vehicle_xy"] is None
    assert poll(2.2, [DRONE, candidate(10)])["ground_vehicle_status"] == "confirmed_candidate"


@pytest.mark.parametrize(("objects", "status"), [
    ([], "no_player"), ([DRONE, DRONE], "no_player"), ([dict(DRONE, x=None)], "no_player"),
    ([dict(DRONE, type="other")], "unknown_vehicle"), ([dict(DRONE, type=None)], "unknown_vehicle"),
    (gm._Unavailable("timeout"), "no_player"),
])
def test_unknown_controlled_object_clears_the_anchor(poll, objects, status):
    poll(0, [TANK])
    missing = poll(0.1, objects)
    assert missing["ground_vehicle_status"] == status and missing["ground_vehicle_xy"] is None
    assert poll(0.2, [DRONE, candidate()])["ground_vehicle_status"] == "no_ground_anchor"


@pytest.mark.parametrize("new_map", [
    dict(MAP, map_generation=2), dict(MAP, map_min=[0, -1024]), dict(MAP, grid_steps=[200, 200]),
])
def test_map_change_clears_the_anchor(poll, new_map):
    poll(0, [TANK])
    changed = poll(0.1, [DRONE, candidate()], new_map)
    assert changed["status"] == "map_changed" and changed["ground_vehicle_xy"] is None
    assert poll(0.2, [DRONE, candidate()], new_map)["ground_vehicle_status"] == "no_ground_anchor"


def test_inactive_map_clears_the_anchor_even_if_same_generation_returns(poll):
    poll(0, [TANK])
    assert poll(0.1, [], {"valid": False})["status"] == "no_active_map"
    assert poll(0.2, [DRONE, candidate()])["ground_vehicle_status"] == "no_ground_anchor"


def test_map_change_detected_while_fetching_basemap_also_clears_anchor():
    sampler = gm.GameMapSampler()
    other_map = dict(MAP, map_generation=2)
    with patch.object(sampler._client, "json", side_effect=[MAP, [TANK], MAP, other_map]), \
            patch.object(sampler._client, "get", return_value=b"image for another generation"), \
            patch.object(gm.time, "monotonic", return_value=1):
        sampler._poll()
    with patch.object(sampler._client, "json", side_effect=[MAP, [DRONE, candidate()], MAP]), \
            patch.object(sampler, "_update_image"), patch.object(gm.time, "monotonic", return_value=1.1):
        sampler._poll()
        assert sampler.snapshot(1.1)["ground_vehicle_status"] == "no_ground_anchor"
