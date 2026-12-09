import json
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from wtmd.models import AppConfig, MapRoi
from wtmd.recorder import check_config, parse_args
from wtmd.recorder_core import EventBuffer, Sample, save_event
from wtmd.recorder_win import GameScreen, Target, Unavailable


def f(start, end=None):
    rgb = np.arange(36, dtype=np.uint8).reshape(3, 4, 3)
    return Sample(start, end if end is not None else start + .001, rgb)


def test_complete_event_with_late_key_preserves_order_and_excludes_straddling(tmp_path):
    saved = []
    b = EventBuffer(saved.append)
    for at in [.2, .7, .8, .9]:
        b.frame(f(at))
    b.frame(f(.99, 1.01))
    b.frame(f(1.08))
    b.mark(1., "2026-12-01T10:00:00+00:00", {"config": AppConfig().to_dict()})
    for at in [1.25, 1.4, 1.65, 1.82]:
        b.frame(f(at))
    b.advance(1.9)
    event, = saved
    assert event.quality() == ("complete", "captured")
    assert [s.start for s in event.before] == [.7, .8, .9]
    assert [s.start for s in event.after] == [1.08, 1.25, 1.4, 1.65]
    event.after[0].telemetry = {"status": "offline"}
    folder = save_event(tmp_path, event)
    trace = json.loads((folder / "trace.json").read_text(encoding="utf-8"))
    assert trace["context"]["config"]["hotkey"] == "<ctrl>+v"
    assert trace["status"] == "complete"
    assert not list(tmp_path.glob(".*.partial"))
    files = trace["files"]
    assert list(files) == ["before-00", "before-01", "baseline", "after-00", "after-01", "after-02", "after-03"]
    assert files["baseline"]["offset_ms"] == -99.5
    assert files["after-00"]["telemetry"] == {"status": "offline"}
    png = cv2.imdecode(np.fromfile(folder / "baseline.png", np.uint8), cv2.IMREAD_COLOR)
    assert np.array_equal(png[:, :, ::-1], event.before[-1].rgb)


def test_rapid_marks_are_separate_and_do_not_contaminate_earlier_event():
    saved = []
    b = EventBuffer(saved.append)
    b.frame(f(.95))
    b.mark(1., "", {})
    b.frame(f(1.15))
    b.frame(f(1.195, 1.205))
    b.frame(f(1.22))
    b.mark(1.2, "", {})  # Delivered after next frame has arrived.
    b.reset("stopped")
    first, second = saved
    assert first.reason == "next_marker" and first.quality()[0] == "partial"
    assert [s.start for s in first.after] == [1.15]
    assert [s.start for s in second.before] == [.95, 1.15]
    assert [s.start for s in second.after] == [1.22]


def test_focus_loss_clears_preroll_and_shutdown_persists_partial():
    saved = []
    b = EventBuffer(saved.append)
    b.frame(f(1.))
    b.reset("capture_interrupted")
    b.mark(1.1, "", {})
    b.reset("stopped")
    assert not saved[0].before and not saved[0].after
    assert saved[0].quality() == ("partial", "stopped, missing_baseline, missing_post")


def test_stale_preroll_or_sparse_tail_cannot_be_complete():
    saved = []
    b = EventBuffer(saved.append)
    b.frame(f(2.))
    b.mark(5., "", {})
    b.frame(f(5.1))
    b.advance(6.)
    assert saved[0].quality() == ("partial", "missing_baseline, sparse_post")


def test_blank_source_flagged_and_preserved(tmp_path):
    saved = []
    b = EventBuffer(saved.append)
    b.frame(Sample(.9, .91, np.zeros((2, 2, 3), np.uint8)))
    b.mark(1., "", {})
    for t in [1.1, 1.3, 1.5]:
        b.frame(f(t))
    b.advance(2.)
    trace = json.loads((save_event(tmp_path, saved[0]) / "trace.json").read_text("utf8"))
    assert trace["status"] == "partial" and trace["blank_frames"] == ["baseline"]
    assert "blank_frame" in trace["message"]


def test_timing_history_has_fixed_memory_bound_even_without_triggers():
    b = EventBuffer(lambda e: pytest.fail("unexpected event"))
    for i in range(1000):
        b.frame(f(i / 10))
    assert len(b.history) <= 8 and b.pending is None


@pytest.mark.parametrize("roi", [(-.1,0,.2,.2), (.8,0,.3,.3), (0,0,0,.1), (0,0,float("nan"),.1)])
def test_invalid_roi_rejected(roi):
    with pytest.raises(ValueError):
        check_config(AppConfig(map_roi=MapRoi(*roi)))


def test_cli_opt_in_only(tmp_path):
    args = parse_args(["--output", str(tmp_path), "--hotkey", "x2"])
    assert args.hotkey == "x2" and args.output == tmp_path
    assert not args.telemetry and args.roi is None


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
        with pytest.raises(Unavailable):
            game.target()
        game.full_client = True
        target = game.target()
        assert target.client == (client_x, 0, client_w, 1200) and target.roi_px == (0, 0, 0, 0)


def test_cli_capture_to_disk_with_synthetic_source(monkeypatch, tmp_path, capsys):
    """Drive the real coordinator, shutdown, writer and manifest with no real hooks/display."""
    from wtmd import config, recorder, recorder_win
    from PySide6 import QtGui
    monkeypatch.setattr(QtGui, "QGuiApplication", SimpleNamespace(instance=lambda: SimpleNamespace(processEvents=lambda: None)))
    monkeypatch.setattr(config, "ConfigStore", lambda: SimpleNamespace(load=AppConfig))
    monkeypatch.setattr(recorder_win, "WindowAPI", lambda: None)
    clock = [100.]
    monkeypatch.setattr(recorder, "monotonic", lambda: clock[0])
    callbacks = {}
    scope = Target((12, 34), (0, 0, 10, 10), (2, 2, 5, 5), (10, 10), 1.)

    class FakeGame:
        def __init__(self, *_):
            self.api = SimpleNamespace(game=lambda: scope.identity)
            self.n = 0

        def screen(self):
            return None

        def target(self):
            return scope

        def close(self):
            pass

        def grab(self, _, *, include_client=False):
            self.n += 1
            clock[0] += .08
            if self.n == 4:
                callbacks["mark"]()
            if self.n == 16:
                callbacks["stop"]()
            sample = f(clock[0] + .002)
            sample.client_rgb = sample.rgb.copy() if include_client else None
            return sample

    monkeypatch.setattr(recorder_win, "GameScreen", FakeGame)

    def make_listener(binding, fn):
        callbacks["mark"] = fn
        return SimpleNamespace(start=lambda: None, stop=lambda: None, is_alive=lambda: True, ident=None)

    monkeypatch.setattr(recorder, "make_listener", make_listener)
    monkeypatch.setattr(recorder.signal, "signal", lambda _, fn: callbacks.update(stop=fn))
    assert recorder.run(parse_args(["--output", str(tmp_path)])) == 0
    assert "已停止，共保存 1 个标记事件" in capsys.readouterr().out
    trace, = tmp_path.glob("*/event-*/trace.json")
    data = json.loads(trace.read_text(encoding="utf-8"))
    assert data["status"] == "complete" and len(data["files"]) >= 8
    assert data["full_frames"].keys() == data["files"].keys()
    assert (trace.parent / "full" / "baseline.jpg").is_file()
    assert "telemetry_at_trigger" not in data["context"] and not (trace.parent.parent / "maps").exists()
