"""Record full game client frames around the game's squad-marker binding."""
from __future__ import annotations

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event as StopFlag
from time import monotonic
import signal
import sys
import uuid

from .cli import configure_console
from . import __version__
from .recorder_core import AFTER, BEFORE, INTERVAL, EventBuffer, RecordedFrame, save_event


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="在战争雷霆前台点小队标记时，记录按键前后的完整游戏客户区。Ctrl+C 停止。")
    p.add_argument("--output", type=Path, default=Path("recordings"), help="本地输出根目录（默认 recordings）")
    p.add_argument("--hotkey", help="游戏绑定，如 Ctrl+V、F8、middle、x1 或 x2")
    p.add_argument("--telemetry", action=argparse.BooleanOptionalAction, default=True,
                   help="采集本机 8111 地图和本人位置快照（默认开启）")
    p.add_argument("--full-frames", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--check", action="store_true", help="仅做画面预检，保存两张完整游戏图后退出")
    p.add_argument("--version", action="version", version=f"WTMapRecorder {__version__}")
    return p.parse_args(argv)


def make_listener(binding, on_mark):
    mouse_name = binding.strip().lower()
    if mouse_name in ("middle", "x1", "x2"):
        from pynput import mouse
        button = getattr(mouse.Button, mouse_name)

        def on_click(x, y, clicked, pressed, *extra):
            if clicked == button and pressed:
                on_mark()

        return mouse.Listener(on_click=on_click, suppress=False)
    from pynput import keyboard
    from .hotkey import qt_sequence_to_hotkey
    key = binding.strip()
    key = key if "<" in key else qt_sequence_to_hotkey(key)
    return keyboard.GlobalHotKeys({key: on_mark}, suppress=False)


def run(args):
    from .config import load_hotkey
    from .recorder_win import GameScreen, NoNewFrame, Unavailable, WindowAPI
    from .capture_quality import StaticSequence

    game = GameScreen(WindowAPI())
    if args.check:
        from .capture_check import check_capture
        try:
            return check_capture(game, args.output)
        finally:
            game.close()
    signals = Queue(maxsize=32)
    overflow, stop = StopFlag(), StopFlag()

    def on_mark():
        instant = monotonic()
        utc = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        game_id = game.api.game()
        if game_id:
            try:
                signals.put_nowait((instant, utc, game_id))
            except Full:
                overflow.set()

    hotkey = load_hotkey() if args.hotkey is None else args.hotkey.strip()
    if not hotkey:
        raise ValueError("标记键不能为空")
    listener = make_listener(hotkey, on_mark)
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8]
    root = args.output.resolve() / run_id
    root.mkdir(parents=True, exist_ok=False)
    sampler = None
    if args.telemetry:
        from .game_map import GameMapSampler
        sampler = GameMapSampler(map_dir=root / "maps")
    telemetry_state = "开启" if args.telemetry else "关闭"
    print(f"WTMapRecorder {__version__}   Windows Graphics Capture\n输出目录  {root}\n"
          f"标记键  {hotkey}   8111 地图采集  {telemetry_state}\n保存完整游戏画面 JPG。Ctrl+C 停止。", flush=True)

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="wtmd-write") as pool:
        writes = deque()
        history = StaticSequence()

        def submit(event):
            # Bound RAM in case the output drive falls behind. Never silently
            # discard a marked event. Timestamp checks expose gaps as partial.
            if len(writes) >= 2:
                writes.popleft().result()
            writes.append(pool.submit(save_event, root, event, history))

        buffer = EventBuffer(submit)
        current = None
        state = None

        def message(value):
            nonlocal state
            if value != state:
                print(value, flush=True)
                state = value

        def drain_keys():
            while True:
                try:
                    at, utc, identity = signals.get_nowait()
                except Empty:
                    return
                if current is None or current.identity != identity:
                    # Preserve the key as a partial sample when focus was
                    # lost before it was serviced, but never attach stale pixels.
                    buffer.reset("game_window_changed")
                    buffer.mark(at, utc, {"config": {"hotkey": hotkey}, "image_mode": "full"})
                    buffer.reset("no_verified_window")
                    continue
                context = {"config": {"hotkey": hotkey}, "capture": current.metadata(), "image_mode": "full",
                           "timing_ms": {"interval": INTERVAL*1000, "pre": BEFORE*1000, "post": AFTER*1000}}
                if sampler is not None:
                    context["telemetry_at_trigger"] = sampler.snapshot(at)
                buffer.mark(at, utc, context)

        previous_sigint = signal.signal(signal.SIGINT, lambda *_: stop.set())
        try:
            if sampler is not None:
                sampler.start()
            listener.start()
            while not stop.is_set():
                tick = monotonic()
                if overflow.is_set():
                    raise RuntimeError("标记键事件队列已满，请使用更快的输出磁盘")
                if not listener.is_alive():
                    listener.join(timeout=0)  # Surface a hook exception without waiting on a failed startup.
                    raise RuntimeError("全局标记键监听已停止")
                while writes and writes[0].done():
                    writes.popleft().result()
                try:
                    target = game.target()
                    if target != current:
                        buffer.reset("game_window_changed")
                        current = target
                    drain_keys()
                    sample = game.grab(target)
                except NoNewFrame as exc:
                    drain_keys()
                    buffer.advance(monotonic())
                    message(str(exc))
                except Unavailable as exc:
                    drain_keys()
                    buffer.reset("capture_interrupted")
                    current = None
                    game.close()
                    message(str(exc))
                else:
                    snapshot = sampler.snapshot((sample.start + sample.end) / 2) if sampler else None
                    buffer.frame(RecordedFrame.from_sample(sample, snapshot))
                    drain_keys()  # Handles keys arriving during the grab.
                    buffer.advance(monotonic())
                    message("正在采样，等待标记键")
                stop.wait(max(0, INTERVAL - (monotonic() - tick)))
        finally:
            try:
                listener.stop()
                if listener.ident is not None:
                    listener.join(timeout=2)
            finally:
                try:
                    drain_keys()
                    buffer.reset("stopped")
                    while writes:
                        writes.popleft().result()
                finally:
                    try:
                        game.close()
                    finally:
                        if sampler is not None:
                            sampler.stop()
                        signal.signal(signal.SIGINT, previous_sigint)
        print(f"已停止，共保存 {buffer.count} 个标记事件。目录  {root}", flush=True)
    return 0


def main(argv=None) -> int:
    configure_console()
    args = parse_args(argv)
    if sys.platform != "win32":
        print("采集需要 Windows，已录制数据可以在其他平台上回放。", file=sys.stderr)
        return 2
    try:
        return run(args)
    except Exception as exc:
        print(f"采集失败  {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
