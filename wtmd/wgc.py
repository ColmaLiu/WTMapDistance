"""Native Windows Graphics Capture for a single explicit HWND."""
from __future__ import annotations

from threading import Condition
from time import monotonic, perf_counter


class NoFrameYet(Exception):
    pass


class WindowFrames:
    """Keep only the newest native frame. Each WGC timestamp is consumed once."""

    def __init__(self, hwnd: int):
        import sys
        from windows_capture import WindowsCapture

        if not hwnd:
            raise ValueError("缺少游戏窗口句柄")
        self._changed = Condition()
        self._latest = None
        self._last_timestamp = -1
        self._closed = False
        # Earlier Windows versions do not implement the optional update interval.
        build = sys.getwindowsversion().build
        self._capture = WindowsCapture(
            window_hwnd=hwnd, cursor_capture=False if build >= 19041 else None,
            minimum_update_interval=40 if build >= 26100 else None,
        )
        self._capture.frame_handler = self._arrived
        self._capture.closed_handler = self._ended
        try:
            self._control = self._capture.start_free_threaded()
        except Exception:
            self._release_callbacks()
            raise

    def _arrived(self, frame, _control):
        with self._changed:
            if not self._closed and frame.timespan > self._last_timestamp:
                # windows-capture 2.0.1 retains the mapped texture via the
                # ndarray's buffer owner even after the callback returns.
                self._latest = frame
                self._last_timestamp = frame.timespan
                self._changed.notify()

    def _ended(self):
        with self._changed:
            self._closed = True
            self._latest = None
            self._changed.notify_all()

    def next(self, timeout=.10):
        deadline = perf_counter() + timeout
        with self._changed:
            while True:
                if self._closed or self._control.is_finished():
                    raise RuntimeError("Windows 图形捕获会话已停止")
                if self._latest is not None:
                    frame, self._latest = self._latest, None
                    # SystemRelativeTime uses QPC units of 100 ns. The hotkey
                    # listener uses time.monotonic (GetTickCount64 on Python
                    # 3.11/3.12), so bridge the clocks using the delivery age.
                    age = perf_counter() - frame.timespan * 1e-7
                    if -.005 <= age <= .15:
                        return frame.frame_buffer, monotonic() - max(0.0, age)
                remaining = deadline - perf_counter()
                if remaining <= 0:
                    raise NoFrameYet("Windows 图形捕获暂未收到新的游戏画面")
                self._changed.wait(remaining)

    def close(self):
        self._ended()
        try:
            self._control.stop()
        finally:
            self._release_callbacks()

    def _release_callbacks(self):
        # The native bridge owns bound methods of its Python WindowsCapture
        # wrapper. Break their cycle when a focus/geometry change retires it.
        self._capture.frame_handler = self._capture.closed_handler = None
        self._capture.capture = None
        self._capture = None
