from __future__ import annotations

import json

from wtmd.config import ConfigStore
from wtmd.models import AppConfig, format_distance


def test_distance_formatting() -> None:
    assert format_distance(126.7) == "标记距离 127 m"
    assert format_distance(1325) == "标记距离 1.32 km"


def test_config_round_trip_and_defaults_for_missing_fields() -> None:
    assert AppConfig.from_dict({}) == AppConfig()
    config = AppConfig(hotkey="<alt>+q", overlay_x_ratio=0.31, overlay_y_ratio=0.62, overlay_scale=1.45)
    assert AppConfig.from_dict(config.to_dict()) == config


def test_debug_directory_is_an_optional_persisted_setting(tmp_path) -> None:
    store = ConfigStore(tmp_path / "config.json")
    for previous in ({"hotkey": "<alt>+w"}, {"hotkey": "<alt>+w", "debug_directory": None}):
        store.path.write_text(json.dumps(previous), encoding="utf-8")
        config = store.load()
        assert config.debug_directory == "" and config.hotkey == "<alt>+w"
    config.debug_directory = str(tmp_path / "战雷 记录")
    store.save(config)
    assert store.load() == config


def test_config_store_keeps_user_preferences_when_loading_retired_fields(tmp_path) -> None:
    path = tmp_path / "config.json"
    store = ConfigStore(path)
    config = AppConfig(hotkey="<alt>+q", screen_index=2, capture_method="wgc", restrict_to_game=False,
                       debug_enabled=True, overlay_x_ratio=0.27, overlay_y_ratio=0.71,
                       overlay_scale=1.6, overlay_duration_ms=1700)
    old = dict(config.to_dict(), map_roi={"x_ratio": .8}, manual_scale_m="invalid",
               manual_grid_px=65.5, force_manual_grid=True, force_manual_scale=True)
    path.write_text(json.dumps(old), encoding="utf-8")
    loaded = store.load()
    assert loaded == config
    store.save(loaded)
    assert json.loads(path.read_text(encoding="utf-8")) == config.to_dict()
    assert store.load() == config
