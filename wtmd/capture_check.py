"""Short check of the actual game window and ROI before playing a match."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

import numpy as np
from PIL import Image

from . import __version__


def change_fraction(first, second):
    """Fraction of sampled RGB pixels whose largest channel change exceeds six levels."""
    a, b = (np.asarray(frame)[::8, ::8].astype(np.int16) for frame in (first, second))
    return float((np.abs(a - b).max(axis=2) > 6).mean())


def check_capture(game, qt, output: Path, *, timeout=45.0, interval=1.0):
    from .recorder_win import NoNewFrame, Unavailable

    root = output.resolve() / ("check-" + datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid4().hex[:6])
    root.mkdir(parents=True, exist_ok=False)
    print(f"WTMapRecorder {__version__}  预检输出  {root}\n"
          "请切回游戏并持续移动视角两三秒。预检只保存同一游戏窗口的两次画面，不监听热键。", flush=True)
    until = monotonic() + timeout
    first = None
    target1 = None
    last_message = ""
    report = {"version": __version__, "backend": "Windows Graphics Capture", "status": "timeout"}
    while monotonic() < until:
        qt.processEvents()
        try:
            target = game.target()
            if target != target1:
                first, target1 = None, target
            if first is None or monotonic() - first.end >= interval:
                shot = game.grab(target, include_client=True)
                if shot.client_rgb is None:
                    raise Unavailable("没有收到完整客户区画面")
                n = 1 if first is None else 2
                Image.fromarray(shot.client_rgb).save(root / f"game-{n}.png")
                Image.fromarray(shot.rgb).save(root / f"roi-{n}.png")
                if first is None:
                    first = shot
                else:
                    fraction = change_fraction(first.client_rgb, shot.client_rgb)
                    report.update(status="changed" if fraction >= 0.002 else "no_visible_change",
                                  changed_pixel_fraction=fraction,
                                  interval_ms=round(1000 * (shot.end - first.end)),
                                  capture=target.metadata())
                    break
        except NoNewFrame as exc:
            last_message = str(exc)
        except Unavailable as exc:
            last_message = str(exc)
            first, target1 = None, None
            game.close()
        sleep(0.04)
    if report["status"] == "timeout":
        report["last_message"] = last_message
    (root / "check.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if report["status"] == "changed":
        print("已确认窗口画面有变化。请打开 game-2.png 和 roi-2.png 核对游戏场景和小地图范围。", flush=True)
        return 0
    print(f"尚未确认画面更新。{last_message} 请检查已生成的图片、切到无边框窗口，并在移动视角时预检。", flush=True)
    return 1
