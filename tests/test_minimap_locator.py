import cv2
import numpy as np

from wtmd.map_registration import MapRegistration
from wtmd.minimap_locator import MiniMapLocator, same_minimap_rect, same_minimap_view


def terrain(seed):
    rng = np.random.default_rng(seed)
    noise = rng.integers(0, 255, (140, 140, 3), np.uint8)
    return cv2.resize(noise, (512, 512), interpolation=cv2.INTER_CUBIC)


def scene(base, window, rect, rendered=0, crop=(0, 0)):
    x, y, w, h = rect
    u, v = crop
    background = cv2.resize(terrain(131), window)
    scaled = cv2.resize(base, (rendered or w, rendered or h))
    background[y:y+h, x:x+w] = (scaled[v:v+h, u:u+w] * .74).astype(np.uint8)
    cv2.circle(background, (x+w//2, y+h//3), 8, (20, 220, 120), -1)
    return background


def test_locate_reacquires_moved_and_resized_hud_across_client_resolutions():
    base = terrain(27)
    finder = MiniMapLocator()
    for window, rect in [((1280, 720), (57, 35, 182, 182)),
                         ((1280, 720), (480, 263, 267, 267)),
                         ((1680, 1000), (642, 83, 315, 315))]:
        full = scene(base, window, rect)
        assert same_minimap_rect(rect, finder.locate(full, base, "base"))
        registered = finder.registration
        assert registered is not None
        assert same_minimap_rect(rect, finder.locate(full, None, "base"))
        assert finder.registration is registered
    assert finder.locate(full, terrain(553), "different map") is None
    assert finder.registration is None
    assert finder.locate(np.zeros_like(full), base, "base") is None
    assert same_minimap_rect(rect, finder.locate(full, base, "base"))


def test_zoomed_minimap_returns_only_visible_viewport_and_rejects_changed_terrain():
    base = terrain(587)
    rect = (711, 239, 264, 264)
    window = (1260, 780)
    finder = MiniMapLocator()
    first = scene(base, window, rect, rendered=583, crop=(133, 71))
    found = finder.locate(first, base, "map")
    assert same_minimap_rect(found, rect)
    before = finder.registration
    # The same viewport can pan even when its bounds stay fixed.
    second = scene(base, window, rect, rendered=583, crop=(69, 93))
    current = finder.locate(second, base, "map")
    assert same_minimap_rect(current, rect)
    assert not same_minimap_view(found, before, current, finder.registration)
    # Keep terrain at exactly the same screen coordinates but move all four
    # clipping boundaries inwards. Interior cache landmarks can still match.
    smaller = (rect[0]+31, rect[1]+31, rect[2]-62, rect[3]-62)
    clipped = scene(base, window, smaller, rendered=583, crop=(100, 124))
    assert same_minimap_rect(finder.locate(clipped, base, "map"), smaller)


def test_view_comparison_accepts_only_small_screen_displacements():
    rect = (100, 50, 200, 200)
    def at(x, y, size):
        return MapRegistration((x, y), (size, size), 40, .1)
    fit = at(100, 50, 200)
    assert same_minimap_view(rect, None, rect, None)
    assert not same_minimap_view(rect, None, rect, fit)
    assert same_minimap_view(rect, fit, (101, 50, 200, 200), at(101, 50, 200))
    assert not same_minimap_view(rect, fit, rect, at(100, 50, 220))
