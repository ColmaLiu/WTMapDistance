from threading import Event

import cv2
import numpy as np
import pytest

from wtmd.live_minimap import LiveFrame, prepare_map_cache
from wtmd.map_registration import MapRegistrar
from wtmd.minimap_locator import MiniMapLocator
from wtmd.models import Sample


def terrain(seed):
    rng = np.random.default_rng(seed)
    noise = rng.integers(0, 255, (160, 200, 3), np.uint8)
    return cv2.resize(noise, (600, 480), interpolation=cv2.INTER_CUBIC)


def test_cropped_8111_map_tracks_pan_zoom_and_does_not_reuse_stale_registration():
    base = terrain(29)
    registrar = MapRegistrar()
    for width, height, left, top in [(450, 360, 83, 46), (675, 540, 190, 98)]:
        scene = cv2.resize(base, (width, height), interpolation=cv2.INTER_AREA)
        roi = scene[top:top+275, left:left+340].copy()
        # Simulate HUD shading, a fixed overlay and a vehicle icon.
        roi = (roi * 0.68).astype(np.uint8)
        roi[80:110, 130:170] = (245, 182, 8)
        fit = registrar.register(roi, base, "first map")
        assert fit is not None
        assert fit.size_px == pytest.approx((width, height), abs=1.0)
        assert fit.project((0.4, 0.6)) == pytest.approx(
            (0.4*width-0.5-left, 0.6*height-0.5-top), abs=0.7
        )
        assert fit.meters_per_pixel((2*width, 3*height)) == pytest.approx((2., 3.), abs=.01)
        next_frame = roi.copy()
        next_frame[10:20, 150:175] = (50, 255, 220)
        assert registrar.register(next_frame, None, "first map") is fit

    assert registrar.register(roi, terrain(37), "different map") is None
    assert registrar.register(np.zeros_like(roi), base, "first map") is None


def test_reject_rotated_or_small_repeated_terrain_patch():
    base = terrain(82)
    registrar = MapRegistrar()
    rotated = cv2.warpAffine(base, cv2.getRotationMatrix2D((250, 200), 9, 1), (600, 480))
    assert registrar.register(rotated, base, "north-up map") is None
    masked = np.zeros_like(base)
    masked[100:165, 200:320] = base[100:165, 200:320]
    assert registrar.register(masked, None, "north-up map") is None


def test_background_map_preparation_matches_cold_registration_on_selected_frame():
    base = terrain(29)
    scene = cv2.resize(base, (450, 360), interpolation=cv2.INTER_AREA)
    baseline = (scene[46:321, 83:423] * .68).astype(np.uint8)
    full = np.full((540, 800, 3), 35, np.uint8)
    full[120:395, 300:640] = baseline
    # This small visual shift still passes the cached terrain-anchor checks.
    # Fitting the baseline during preparation would therefore bias the result.
    selected = cv2.warpAffine(baseline, np.float32([[1, 0, .125], [0, 1, 0]]), (340, 275))
    frame = LiveFrame(Sample(1, 1, full, {"map_image_sha256": "map"}), "game", base)
    prepared = MapRegistrar()
    assert prepare_map_cache(MiniMapLocator(), prepared, frame, Event())
    warmed_fit = prepared.register(selected, base, "map")
    cold_fit = MapRegistrar().register(selected, base, "map")
    assert warmed_fit is not None and cold_fit is not None
    assert warmed_fit.origin_xy == pytest.approx(cold_fit.origin_xy, abs=1e-7)
    assert warmed_fit.size_px == pytest.approx(cold_fit.size_px, abs=1e-7)
    assert warmed_fit.project((.4, .6)) == pytest.approx(cold_fit.project((.4, .6)), abs=1e-7)
    assert warmed_fit.meters_per_pixel((3000, 4000)) == pytest.approx(
        cold_fit.meters_per_pixel((3000, 4000)), abs=1e-7)
