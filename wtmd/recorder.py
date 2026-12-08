"""Record short, local minimap samples on the game's squad-marker binding."""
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
from .models import MapRoi
from .recorder_core import AFTER, BEFORE, INTERVAL, EventBuffer, save_event


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="仅在战争雷霆前台时，随小队标记键录下前后的小地图。Ctrl+C 停止。")
    p.add_argument("--output", type=Path, default=Path("recordings"), help="本地输出根目录（默认 recordings）")
    p.add_argument("--hotkey", help="游戏绑定，如 Ctrl+V、F8、middle、x1 或 x2")
    p.add_argument("--screen", type=int, help="屏幕编号，从 0 开始")
    p.add_argument("--roi", type=float, nargs=4, metavar=("X", "Y", "W", "H"), help="小地图在所选屏幕上的比例")
    p.add_argument("--telemetry", action="store_true", help="附带本机游戏地图和自身位置快照")
    return p.parse_args(argv)


def check_config(config):
    if config.screen_index < 0 or not config.map_roi.is_valid():
        raise ValueError("请指定有效的屏幕编号与位于屏幕内的 --roi X Y W H 比例")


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
    from PySide6.QtGui import QGuiApplication
    from .config import ConfigStore
    from .recorder_win import GameScreen, Unavailable, WindowAPI

    # Set up Qt before pynput: process DPI awareness must match Qt's screen coordinates.
    qt = QGuiApplication.instance() or QGuiApplication(["WTMapDistance Recorder"])
    config = ConfigStore().load()
    if args.hotkey is not None:
        if not args.hotkey.strip():
            raise ValueError("标记键不能为空")
        config.hotkey = args.hotkey
    if args.screen is not None:
        config.screen_index = args.screen
    if args.roi is not None:
        config.map_roi = MapRoi(*args.roi)
    config.restrict_to_game = True
    check_config(config)
    game = GameScreen(config, WindowAPI())
    game.screen()  # Fail immediately for an unavailable display index.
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

    listener = make_listener(config.hotkey, on_mark)
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8]
    root = args.output.resolve() / run_id
    root.mkdir(parents=True, exist_ok=False)
    sampler = None
    if args.telemetry:
        from .game_map import GameMapSampler
        sampler = GameMapSampler(map_dir=root / "maps")
    print(f"输出目录  {root}\n标记键  {config.hotkey}   屏幕  {config.screen_index}\n"
          "仅保存标记前后的小地图，Ctrl+C 停止并写完已有样本。", flush=True)

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="wtmd-png") as pool:
        writes = deque()

        def submit(event):
            # Bound RAM in case the output drive falls behind. Never silently
            # discard a marked event. Timestamp checks expose gaps as partial.
            if len(writes) >= 2:
                writes.popleft().result()
            writes.append(pool.submit(save_event, root, event))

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
                    # Preserve the key as a partial sample when focus/ROI was
                    # lost before it was serviced, but never attach stale pixels.
                    buffer.reset("game_window_changed")
                    buffer.mark(at, utc, {"config": config.to_dict()})
                    buffer.reset("no_verified_window")
                    continue
                context = {"config": config.to_dict(), "capture": current.metadata(),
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
                qt.processEvents()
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
                except Unavailable as exc:
                    drain_keys()
                    buffer.reset("capture_interrupted")
                    current = None
                    message(str(exc))
                else:
                    if sampler is not None:
                        sample.telemetry = sampler.snapshot((sample.start + sample.end) / 2)
                    buffer.frame(sample)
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
