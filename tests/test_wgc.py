"""Set WTMD_TEST_WGC=1 to include the real HWND / Direct3D 11 smoke test."""
import ctypes
from ctypes import wintypes
import os
from threading import Condition
from time import perf_counter, sleep
from types import SimpleNamespace

import numpy as np
import pytest

from wtmd.models import AppConfig
from wtmd.recorder_win import GameScreen, NoNewFrame, Target, Unavailable, WindowAPI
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


def test_framed_window_crops_relative_to_client_in_physical_pixels(monkeypatch):
    t = Target((1, 2), (-20, 40, 80, 60), (2, 4, 12, 16), (300, 200), 1.5)
    bgra = np.zeros((85, 84, 4), np.uint8)
    bgra[22:82, 2:82, :3] = (0, 0, 255)
    bgra[28:52, 5:23, :3] = (200, 150, 80)
    api = SimpleNamespace(window_bounds=lambda _: [(-22, 18, 84, 85)])
    game = GameScreen(AppConfig(), api)
    monkeypatch.setattr(game, "target", lambda: t)
    monkeypatch.setattr(game, "_read", lambda _: (bgra, 5.0))
    sample = game.grab(t, include_client=True)
    assert sample.start == sample.end == 5.0
    assert sample.client_rgb.shape == (60, 80, 3)
    assert sample.client_rgb[0, 0].tolist() == [255, 0, 0]
    assert np.all(sample.rgb == [80, 150, 200])
    assert np.array_equal(sample.rgb, sample.client_rgb[6:30, 3:21])
    assert not np.shares_memory(sample.rgb, sample.client_rgb)
    assert game.grab(t).client_rgb is None
    game.full_client = True
    full_sample = game.grab(t)
    assert full_sample.start == full_sample.end == sample.start
    assert np.array_equal(full_sample.rgb, sample.client_rgb)
    with pytest.raises(Unavailable):
        game._client_image(bgra[:-1], t)


@pytest.mark.skipif(os.name != "nt" or os.getenv("WTMD_TEST_WGC") != "1",
                    reason="requires an interactive Windows desktop and D3D11")
@pytest.mark.parametrize("full_client", [False, True])
def test_native_wgc_tracks_a_changing_direct3d_window(monkeypatch, full_client):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QGuiApplication
    from PySide6.QtQuick import QQuickWindow, QSGRendererInterface

    app = QGuiApplication.instance() or QGuiApplication([])
    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)
    window = QQuickWindow()
    window.setFlags(Qt.WindowType.Window | Qt.WindowType.WindowDoesNotAcceptFocus)
    window.setTitle("WTMapRecorder WGC check")
    window.resize(320, 200)
    window.show()
    app.processEvents()
    hwnd = int(window.winId())
    api = WindowAPI()
    rect, origin = wintypes.RECT(), wintypes.POINT()
    assert api.rect(hwnd, ctypes.byref(rect)) and api.origin(hwnd, ctypes.byref(origin))
    dpr = window.devicePixelRatio()
    region = (0, 0, 0, 0) if full_client else (48, 30, 60, 40)
    t = Target((hwnd, os.getpid()), (origin.x, origin.y, rect.right, rect.bottom),
               region, (rect.right, rect.bottom), dpr)
    game = GameScreen(AppConfig(), api, full_client=full_client)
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
                    sample = game.grab(t, include_client=True)
                except NoNewFrame:
                    # Live captures are timer driven. Let the render thread
                    # present before polling the nonblocking full-client path.
                    sleep(.016)
                    continue
                if full_client:
                    assert sample.rgb.shape == (rect.bottom, rect.right, 3)
                else:
                    x, y, w, h = t.roi_px
                    assert np.array_equal(sample.rgb, sample.client_rgb[y:y+h, x:x+w])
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
