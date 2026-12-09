"""Limit each grab to a verified foreground War Thunder window on the chosen screen."""
from __future__ import annotations

import ctypes as C
from ctypes import wintypes as W
from dataclasses import dataclass
from math import floor
from pathlib import PureWindowsPath

from .models import AppConfig
from .recorder_core import Sample
from .wgc import NoFrameYet, WindowFrames


class Unavailable(Exception):
    """A normal pause. The display or foreground window is unsuitable."""


class NoNewFrame(Unavailable):
    """The configured window is valid; its next WGC frame has not arrived."""


class _MonitorInfo(C.Structure):
    _fields_ = [("size", W.DWORD), ("area", W.RECT), ("work", W.RECT), ("flags", W.DWORD)]


def _api(lib, name, args, result):
    function = getattr(lib, name)
    function.argtypes = args
    function.restype = result
    return function


def _native_px(dips, dpr):
    # Qt's qRound rounds positive halves up (Python round ties to even).
    return floor(dips * dpr + .5)


class WindowAPI:
    def __init__(self):
        user, kernel = C.windll.user32, C.windll.kernel32
        self.foreground = _api(user, "GetForegroundWindow", [], W.HWND)
        self.pid = _api(user, "GetWindowThreadProcessId", [W.HWND, C.POINTER(W.DWORD)], W.DWORD)
        self.open = _api(kernel, "OpenProcess", [W.DWORD, W.BOOL, W.DWORD], W.HANDLE)
        self.path = _api(kernel, "QueryFullProcessImageNameW",
                         [W.HANDLE, W.DWORD, W.LPWSTR, C.POINTER(W.DWORD)], W.BOOL)
        self.close = _api(kernel, "CloseHandle", [W.HANDLE], W.BOOL)
        self.rect = _api(user, "GetClientRect", [W.HWND, C.POINTER(W.RECT)], W.BOOL)
        self.origin = _api(user, "ClientToScreen", [W.HWND, C.POINTER(W.POINT)], W.BOOL)
        self.monitor = _api(user, "MonitorFromWindow", [W.HWND, W.DWORD], W.HANDLE)
        self.info = _api(user, "GetMonitorInfoW", [W.HANDLE, C.POINTER(_MonitorInfo)], W.BOOL)
        self._outer = _api(user, "GetWindowRect", [W.HWND, C.POINTER(W.RECT)], W.BOOL)
        self._dwm = _api(C.windll.dwmapi, "DwmGetWindowAttribute",
                         [W.HWND, W.DWORD, C.c_void_p, W.DWORD], C.c_long)

    def window_bounds(self, hwnd):
        # WGC may include the title bar and visible window borders. Both APIs
        # report desktop pixel coordinates under Qt's per-monitor DPI awareness.
        rect = W.RECT()
        if self._dwm(hwnd, 9, C.byref(rect), C.sizeof(rect)) == 0:  # DWMWA_EXTENDED_FRAME_BOUNDS
            yield rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
        if self._outer(hwnd, C.byref(rect)):
            yield rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top

    def game(self):
        hwnd = self.foreground()
        pid = W.DWORD()
        if not hwnd or not self.pid(hwnd, C.byref(pid)):
            return None
        handle = self.open(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            size = W.DWORD(32768)
            path = C.create_unicode_buffer(size.value)
            if self.path(handle, 0, path, C.byref(size)):
                if PureWindowsPath(path.value).name.casefold() in {"aces.exe", "aces64.exe"}:
                    return hwnd, pid.value
        finally:
            self.close(handle)
        return None


@dataclass(frozen=True)
class Target:
    identity: tuple[int, int]
    client: tuple[int, int, int, int]
    rect_dip: tuple[int, int, int, int]
    screen_px: tuple[int, int]
    dpr: float

    @property
    def roi_px(self):
        return tuple(_native_px(n, self.dpr) for n in self.rect_dip)

    def metadata(self):
        return {"screen_size_px": self.screen_px, "device_pixel_ratio": self.dpr,
                "window_size_px": self.client[2:], "window_roi_dip": self.rect_dip,
                "window_roi_px": self.roi_px, "backend": "windows-graphics-capture"}


class GameScreen:
    def __init__(self, config: AppConfig, api: WindowAPI, *, full_client=False):
        self.config, self.api = config, api
        self.full_client = full_client
        self._frames = None
        self._active_target = None

    def close(self):
        frames, self._frames = self._frames, None
        self._active_target = None
        if frames is not None:
            frames.close()

    def screen(self):
        from PySide6.QtGui import QGuiApplication
        screens = QGuiApplication.screens()
        if not 0 <= self.config.screen_index < len(screens):
            raise Unavailable("屏幕编号不存在，请核对 --screen")
        return screens[self.config.screen_index]

    def target(self) -> Target:
        api, roi = self.api, self.config.map_roi
        identity = api.game()
        if not identity:
            raise Unavailable("等待战争雷霆成为前台窗口")
        hwnd, _ = identity
        client, origin, mon = W.RECT(), W.POINT(), _MonitorInfo()
        mon.size = C.sizeof(mon)
        monitor = api.monitor(hwnd, 0)
        if not (monitor and api.info(monitor, C.byref(mon))
                and api.rect(hwnd, C.byref(client)) and api.origin(hwnd, C.byref(origin))):
            raise Unavailable("无法核实游戏窗口范围")
        m = mon.area
        width, height = m.right - m.left, m.bottom - m.top
        client_px = (origin.x, origin.y, client.right, client.bottom)
        if client.right <= 0 or client.bottom <= 0:
            raise Unavailable("游戏客户区没有可用画面")
        try:
            screen = self.screen()
        except Unavailable:
            if self.full_client:
                return Target(identity, client_px, (0, 0, 0, 0), (width, height), 1.)
            raise
        geo, dpr = screen.geometry(), screen.devicePixelRatio()
        # On Windows Qt scales screen sizes, but keeps their native desktop origins.
        if ((geo.x(), geo.y()) != (m.left, m.top) or
                abs(geo.width() * dpr - width) > 2 or abs(geo.height() * dpr - height) > 2):
            if self.full_client:
                return Target(identity, client_px, (0, 0, 0, 0), (width, height), 1.)
            raise Unavailable("游戏与设置的屏幕不一致，请核对 --screen")
        # Ratios use the same screen-space convention as the overlay. Convert
        # to client-relative DIPs since Qt's grabWindow takes logical pixels.
        x = round(geo.width() * roi.x_ratio + (m.left - origin.x) / dpr)
        y = round(geo.height() * roi.y_ratio + (m.top - origin.y) / dpr)
        w, h = round(geo.width() * roi.width_ratio), round(geo.height() * roi.height_ratio)
        if (w < 1 or h < 1 or min(x, y) < 0 or
                _native_px(x, dpr) + _native_px(w, dpr) > client.right or
                _native_px(y, dpr) + _native_px(h, dpr) > client.bottom):
            if not self.full_client:
                raise Unavailable("配置的小地图区域超出游戏客户区，请核对 --roi 或使用无边框窗口")
            x = y = w = h = 0
        if not self.full_client and w * h * dpr**2 > 2_100_000:
            raise Unavailable("小地图选区超过 210 万像素，请缩小 --roi")
        return Target(identity, client_px, (x, y, w, h), (width, height), dpr)

    def _read(self, target):
        if self._active_target != target:
            self.close()
            self._frames = WindowFrames(target.identity[0])
            self._active_target = target
        return self._frames.next(timeout=0) if self.full_client else self._frames.next()

    def _client_image(self, frame, target):
        cx, cy, cw, ch = target.client
        h, w = frame.shape[:2]
        if (w, h) == (cw, ch):
            return frame
        for x, y, width, height in self.api.window_bounds(target.identity[0]):
            dx, dy = cx - x, cy - y
            if ((w, h) == (width, height) and dx >= 0 and dy >= 0
                    and dx + cw <= w and dy + ch <= h):
                return frame[dy:dy + ch, dx:dx + cw]
        raise Unavailable(f"捕获画面 {w}×{h} 与游戏客户区 {cw}×{ch} 无法对齐，请使用无边框窗口")

    def grab(self, target: Target, *, include_client=False) -> Sample:
        import cv2

        if self.target() != target:
            raise Unavailable("截图前游戏窗口发生变化")
        try:
            frame, observed = self._read(target)
        except NoFrameYet as exc:
            if self.target() != target:
                raise Unavailable("等待游戏画面期间窗口发生变化") from exc
            raise NoNewFrame(str(exc)) from exc
        except Exception as exc:
            self.close()
            raise Unavailable(f"无法取得 Windows 图形捕获帧，请检查游戏显示模式。{exc}") from exc
        if self.target() != target:
            raise Unavailable("截图期间游戏窗口发生变化")
        client = self._client_image(frame, target)
        if self.full_client:
            return Sample(observed, observed, cv2.cvtColor(client, cv2.COLOR_BGRA2RGB))
        x, y, w, h = target.roi_px
        roi = cv2.cvtColor(client[y:y+h, x:x+w], cv2.COLOR_BGRA2RGB)
        sample = Sample(observed, observed, roi)
        if include_client:
            sample.client_rgb = cv2.cvtColor(client, cv2.COLOR_BGRA2RGB)
        return sample
