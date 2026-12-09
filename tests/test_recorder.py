import json
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from wtmd.recorder import parse_args
from wtmd.recorder_core import EventBuffer, Sample, RecordedFrame, save_event
from wtmd.recorder_win import GameScreen, Target, Unavailable


def raw_sample(start, end=None):
    rgb = np.arange(36, dtype=np.uint8).reshape(3, 4, 3)
    return Sample(start, end if end is not None else start + .001, rgb)


def f(start, end=None):
    return RecordedFrame.from_sample(raw_sample(start, end))


def test_complete_event_with_late_key_preserves_order_and_excludes_straddling(tmp_path):
    saved = []
    b = EventBuffer(saved.append)
    for at in [.2, .7, .8, .9]:
        b.frame(f(at))
    b.frame(f(.99, 1.01))
    b.frame(f(1.08))
    b.mark(1., "2026-12-01T10:00:00+00:00", {"config": {"hotkey": "<ctrl>+v"}})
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
    assert trace["schema_version"] == 2
    assert files["baseline"]["path"] == "full/baseline.jpg"
    assert files["baseline"]["shape"] == [3, 4, 3]
    assert (folder / files["baseline"]["path"]).read_bytes() == event.before[-1].jpeg
    image = cv2.imread(str(folder / files["baseline"]["path"]))
    assert image.shape == (3, 4, 3)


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
    b.frame(RecordedFrame.from_sample(Sample(.9, .91, np.zeros((2, 2, 3), np.uint8))))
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


def test_cli_records_map_by_default_and_keeps_existing_full_frame_switch(tmp_path):
    args = parse_args(["--output", str(tmp_path), "--hotkey", "x2"])
    assert args.hotkey == "x2" and args.output == tmp_path
    assert args.telemetry
    assert parse_args(["--full-frames", "--telemetry"]).telemetry
    assert not parse_args(["--no-telemetry"]).telemetry


@pytest.mark.parametrize("focus_changed_at,grabs", [(0, 0), (1, 1)])
def test_grab_discards_on_focus_change(monkeypatch, focus_changed_at, grabs):
    t = Target((10, 100), (0, 0, 200, 200))
    changed = Target((20, 200), (0, 0, 200, 200))
    game = GameScreen(None)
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
    game = GameScreen(SimpleNamespace(game=lambda: None))
    with pytest.raises(Unavailable):
        game.target()


@pytest.mark.parametrize("client_x,client_w", [(-1920, 1920), (-1770, 1770), (160, 900)])
def test_game_client_bounds_are_independent_of_display_and_roi(client_x, client_w):
    def rect(h, ptr):
        ptr._obj.right, ptr._obj.bottom = client_w, 1200
        return True

    def origin(h, ptr):
        ptr._obj.x, ptr._obj.y = client_x, 0
        return True

    api = SimpleNamespace(game=lambda: (1, 2), rect=rect, origin=origin)
    target = GameScreen(api).target()
    assert target.client == (client_x, 0, client_w, 1200)
    assert target.metadata()["window_size_px"] == (client_w, 1200)


@pytest.mark.parametrize("telemetry", [True, False])
def test_cli_capture_to_disk_with_synthetic_source(monkeypatch, tmp_path, capsys, telemetry):
    """Drive the real coordinator, shutdown, writer and manifest with no real hooks/display."""
    from wtmd import config, game_map, recorder, recorder_win
    monkeypatch.setattr(config, "load_hotkey", lambda: "<ctrl>+v")
    monkeypatch.setattr(game_map, "GameMapSampler", lambda **kw: SimpleNamespace(
        start=lambda: None, stop=lambda: None, snapshot=lambda at: {"at": at, "status": "ok"}))
    monkeypatch.setattr(recorder_win, "WindowAPI", lambda: None)
    clock = [100.]
    monkeypatch.setattr(recorder, "monotonic", lambda: clock[0])
    callbacks = {}
    scope = Target((12, 34), (0, 0, 4, 3))

    class FakeGame:
        def __init__(self, *_):
            self.api = SimpleNamespace(game=lambda: scope.identity)
            self.n = 0

        def target(self):
            return scope

        def close(self):
            pass

        def grab(self, _):
            self.n += 1
            clock[0] += .08
            if self.n == 4:
                callbacks["mark"]()
            if self.n == 16:
                callbacks["stop"]()
            return raw_sample(clock[0] + .002)

    monkeypatch.setattr(recorder_win, "GameScreen", FakeGame)

    def make_listener(binding, fn):
        callbacks["mark"] = fn
        return SimpleNamespace(start=lambda: None, stop=lambda: None, is_alive=lambda: True, ident=None)

    monkeypatch.setattr(recorder, "make_listener", make_listener)
    monkeypatch.setattr(recorder.signal, "signal", lambda _, fn: callbacks.update(stop=fn))
    args = ["--output", str(tmp_path)]
    if not telemetry:
        args.append("--no-telemetry")
    assert recorder.run(parse_args(args)) == 0
    assert "已停止，共保存 1 个标记事件" in capsys.readouterr().out
    trace, = tmp_path.glob("*/event-*/trace.json")
    data = json.loads(trace.read_text(encoding="utf-8"))
    assert data["status"] == "complete" and len(data["files"]) >= 8
    assert {p.relative_to(trace.parent).as_posix() for p in trace.parent.rglob("*") if p.is_file()} == {
        "trace.json", *(f"full/{key}.jpg" for key in data["files"])}
    assert ("telemetry_at_trigger" in data["context"]) == telemetry
    if telemetry:
        trigger_time = data["context"]["telemetry_at_trigger"]["at"]
        for key, entry in data["files"].items():
            assert entry["telemetry"]["at"] == pytest.approx(trigger_time + entry["offset_ms"] / 1000)
            assert entry["path"] == f"full/{key}.jpg"
    else:
        assert all("telemetry" not in e for e in data["files"].values())
