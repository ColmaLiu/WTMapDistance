from __future__ import annotations

import pytest

from wtmd.config import ConfigStore
from wtmd.models import AppConfig, MapRoi, distance_from_normalized, format_distance


def test_distance_from_normalized_uses_each_map_axis() -> None:
    distance = distance_from_normalized((0.1, 0.2), (0.4, 0.6), 2000, 1000)
    assert distance == pytest.approx(721.1102550927978)


def test_distance_formatting() -> None:
    assert format_distance(126.7) == "标记距离 127 m"
    assert format_distance(1325) == "标记距离 1.32 km"


def test_map_roi_defaults_survive_empty_config() -> None:
    assert MapRoi.from_dict({}) == MapRoi()


def test_config_round_trip_and_defaults_for_missing_fields() -> None:
    config = AppConfig(
        hotkey="<alt>+q",
        force_manual_scale=True,
        force_manual_grid=True,
        overlay_x_ratio=0.31,
        overlay_y_ratio=0.62,
        overlay_scale=1.45,
    )
    assert AppConfig.from_dict(config.to_dict()) == config

    partial_config = AppConfig.from_dict({"manual_scale_m": 225})
    assert partial_config.force_manual_scale is False
    assert partial_config.force_manual_grid is False
    assert partial_config.overlay_scale == 1.0


def test_config_store_persists_overlay_placement_and_manual_overrides(tmp_path) -> None:
    store = ConfigStore(tmp_path / "config.json")
    config = AppConfig(
        overlay_x_ratio=0.27,
        overlay_y_ratio=0.71,
        overlay_scale=1.6,
        force_manual_scale=True,
        force_manual_grid=True,
    )
    store.save(config)
    assert store.load() == config
