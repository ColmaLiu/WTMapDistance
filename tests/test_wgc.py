"""Set WTMD_TEST_WGC=1 to include the real HWND / Direct3D 11 smoke test."""
import ctypes
from ctypes import wintypes
import os
from threading import Condition
from time import perf_counter, sleep
from types import SimpleNamespace

import numpy as np
import pytest

from wtmd.models import AppConfig, MapRoi
from wtmd.game_capture import GameScreen, NoNewFrame, Target, Unavailable, WindowAPI
from wtmd import dxgi
from wtmd.wgc import NoFrameYet, WindowFrames


def test_native_timestamps_are_delivered_once_and_expired_frames_are_skipped():
    source = WindowFrames.__new__(WindowFrames)
    source._changed = Condition()
    source._control = SimpleNamespace(is_finished=lambda: False)
    source._latest = None
    source._last_timestamp = -1
    source._closed = False
    stamp = int(perf_counter() * 10_000_000)
    frame = SimpleNamespace(timespan=stamp, frame_buffer=object())
    source._arrived(frame, None)
    assert source.next(0)[0] is frame.frame_buffer
    source._arrived(frame, None)
    with pytest.raises(NoFrameYet):
        source.next(0)
    source._last_timestamp = -1
    frame.timespan -= 10_000_000
    source._arrived(frame, None)
    with pytest.raises(NoFrameYet):
        source.next(0)


def test_dxgi_uses_present_qpc_and_skips_cursor_only_or_stale_frames(monkeypatch):
    source = dxgi.DesktopFrames.__new__(dxgi.DesktopFrames)
    source.frequency = 10_000_000
    source.handle = ctypes.c_void_p(1)
    source.client = (20, 30, 40, 50)
    source.buffer = np.empty((50, 40, 4), dtype=np.uint8)
    monkeypatch.setattr(dxgi, "perf_counter", lambda: 50)
    monkeypatch.setattr(dxgi, "monotonic", lambda: 42)
    stamps = iter([(0, 49.96), (1, 0), (0, 49)])

    def read(handle, x, y, w, h, data, out):
        assert (x, y, w, h) == source.client and data == source.buffer.ctypes.data
        status, stamp = next(stamps)
        out._obj.value = round(stamp * source.frequency)
        return status

    source.dll = SimpleNamespace(wtmd_dxgi_read=read)
    pixels, observed = source.next()
    assert pixels is source.buffer and observed == pytest.approx(41.96)
    for _ in range(2):
        with pytest.raises(NoFrameYet):
            source.next()


def test_framed_window_crops_relative_to_client_in_physical_pixels(monkeypatch):
    t = Target((1, 2), (-20, 40, 80, 60), (2, 4, 12, 16), (300, 200), 1.5)
    bgra = np.zeros((85, 84, 4), np.uint8)
    bgra[22:82, 2:82, :3] = (0, 0, 255)
    bgra[28:52, 5:23, :3] = (200, 150, 80)
    api = SimpleNamespace(window_bounds=lambda _: [(-22, 18, 84, 85)])
    game = GameScreen(AppConfig(), api)
    monkeypatch.setattr(game, "target", lambda: t)
    monkeypatch.setattr(game, "_read", lambda _: (bgra, 5.0))
    sample = game.grab(t)
    assert sample.start == sample.end == 5.0
    assert sample.rgb.shape == (60, 80, 3)
    assert sample.rgb[0, 0].tolist() == [255, 0, 0]
    x, y, w, h = t.roi_px
    assert np.all(sample.rgb[y:y+h, x:x+w] == [80, 150, 200])
    with pytest.raises(Unavailable):
        game._client_image(bgra[:-1], t)


@pytest.mark.parametrize("focus_changed_at,grabs", [(0, 0), (1, 1)])
def test_grab_discards_on_focus_change(monkeypatch, focus_changed_at, grabs):
    t = Target((10, 100), (0, 0, 200, 200), (40, 40, 20, 20), (200, 200), 1.)
    changed = Target((20, 200), (0, 0, 200, 200), (40, 40, 20, 20), (200, 200), 1.)
    game = GameScreen(AppConfig(), None)
    queried = iter([changed] if focus_changed_at == 0 else [t, changed])
    monkeypatch.setattr(game, "target", lambda: next(queried))
    calls = []
    def read(target):
        calls.append(target)
        return None, 1.0
    monkeypatch.setattr(game, "_read", read)
    with pytest.raises(Unavailable):
        game.grab(t)
    assert calls == [t] * grabs


def test_non_game_has_no_capture_target():
    game = GameScreen(AppConfig(), SimpleNamespace(game=lambda: None))
    with pytest.raises(Unavailable):
        game.target()


@pytest.mark.parametrize("x0,client_x,client_w,expected", [
    (-1920, -1920, 1920, (800, 480, 320, 160)),  # secondary display, 150% DPI
    (-1920, -1770, 1770, (700, 480, 320, 160)),  # windowed, game starts 150 px right
    (-1920, -1920, 900, None),                    # screen ROI would include the desktop
    (0, -1920, 1920, None),                       # index selects a different monitor
])
def test_game_client_bounds_and_monitor_dpi(monkeypatch, x0, client_x, client_w, expected):
    def info(h, ptr):
        ptr._obj.area.left, ptr._obj.area.top = -1920, 0
        ptr._obj.area.right, ptr._obj.area.bottom = 0, 1200
        return True

    def rect(h, ptr):
        ptr._obj.right, ptr._obj.bottom = client_w, 1200
        return True

    def origin(h, ptr):
        ptr._obj.x, ptr._obj.y = client_x, 0
        return True

    api = SimpleNamespace(game=lambda: (1, 2), monitor=lambda *_: 3, info=info, rect=rect, origin=origin)
    geo = SimpleNamespace(x=lambda: x0, y=lambda: 0, width=lambda: 1280, height=lambda: 800)
    screen = SimpleNamespace(geometry=lambda: geo, devicePixelRatio=lambda: 1.5)
    game = GameScreen(AppConfig(map_roi=MapRoi(.625, .6, .25, .2)), api)
    monkeypatch.setattr(game, "screen", lambda: screen)
    if expected:
        assert game.target().rect_dip == expected
    else:
        target = game.target()
        assert target.client == (client_x, 0, client_w, 1200) and target.roi_px == (0, 0, 0, 0)
    if game.config.capture_method == "dxgi":
        def partly_outside(h, ptr):
            ptr._obj.x, ptr._obj.y = client_x, -1
            return True
        api.origin = partly_outside
        with pytest.raises(Unavailable, match="同一块显示器"):
            game.target()


@pytest.mark.skipif(os.name != "nt" or os.getenv("WTMD_TEST_WGC") != "1",
                    reason="requires an interactive Windows desktop and D3D11")
@pytest.mark.parametrize("capture_method", ["wgc", "dxgi"])
def test_native_capture_tracks_a_changing_direct3d_window(monkeypatch, capture_method):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QGuiApplication
    from PySide6.QtQuick import QQuickWindow, QSGRendererInterface

    app = QGuiApplication.instance() or QGuiApplication([])
    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)
    window = QQuickWindow()
    window.setFlags(Qt.WindowType.Window | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.WindowStaysOnTopHint)
    window.setTitle(f"WTMapDistance {capture_method} check")
    window.resize(320, 200)
    window.show()
    app.processEvents()
    hwnd = int(window.winId())
    api = WindowAPI()
    rect, origin = wintypes.RECT(), wintypes.POINT()
    assert api.rect(hwnd, ctypes.byref(rect)) and api.origin(hwnd, ctypes.byref(origin))
    dpr = window.devicePixelRatio()
    t = Target((hwnd, os.getpid()), (origin.x, origin.y, rect.right, rect.bottom),
               (0, 0, 0, 0), (rect.right, rect.bottom), dpr)
    game = GameScreen(AppConfig(capture_method=capture_method), api)
    # The fixture passes only this process's freshly created window handle.
    monkeypatch.setattr(game, "target", lambda: t)
    stamps = []
    try:
        for color in ((30, 60, 200), (200, 55, 20), (40, 180, 70)):
            deadline = perf_counter() + 4
            tick = 0
            latest = None
            while perf_counter() < deadline:
                # Keep presenting new D3D frames even during the WGC warm-up.
                # A window changing just once may stop presenting entirely.
                window.setColor(QColor(color[0] + tick % 3, color[1], color[2]))
                tick += 1
                window.requestUpdate()
                app.processEvents()
                try:
                    sample = game.grab(t)
                except NoNewFrame:
                    # Live captures are timer driven. Let the render thread
                    # present before polling the nonblocking full-client path.
                    sleep(.016)
                    continue
                assert sample.rgb.shape == (rect.bottom, rect.right, 3)
                h, w = sample.rgb.shape[:2]
                center = sample.rgb[h//2, w//2].astype(int)
                latest = center.tolist()
                if np.max(np.abs(center - color)) <= 4:
                    stamps.append(sample.start)
                    break
                sleep(.01)
            else:
                pytest.fail(f"RGB {color} expected; latest received {latest} after {tick} ticks")
        assert stamps[0] < stamps[1] < stamps[2]
        assert window.rendererInterface().graphicsApi() == QSGRendererInterface.GraphicsApi.Direct3D11
    finally:
        game.close()
        window.close()
        app.processEvents()
