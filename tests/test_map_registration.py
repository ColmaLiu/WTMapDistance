import cv2
import numpy as np
import pytest

from wtmd.map_registration import MapRegistrar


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
