"""Limit each grab to a verified foreground War Thunder window on the chosen screen."""
from __future__ import annotations

import ctypes as C
from ctypes import wintypes as W
from dataclasses import dataclass
from math import floor
from pathlib import PureWindowsPath
from time import monotonic

from .models import AppConfig
from .recorder_core import Sample


class Unavailable(Exception):
    """A normal pause. The display or foreground window is unsuitable."""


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

    def metadata(self):
        return {"screen_size_px": self.screen_px, "device_pixel_ratio": self.dpr,
                "window_size_px": self.client[2:], "window_roi_dip": self.rect_dip}


class GameScreen:
    def __init__(self, config: AppConfig, api: WindowAPI):
        self.config, self.api = config, api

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
        screen = self.screen()
        geo, dpr = screen.geometry(), screen.devicePixelRatio()
        m = mon.area
        width, height = m.right - m.left, m.bottom - m.top
        # On Windows Qt scales screen sizes, but keeps their native desktop origins.
        if ((geo.x(), geo.y()) != (m.left, m.top) or
                abs(geo.width() * dpr - width) > 2 or abs(geo.height() * dpr - height) > 2):
            raise Unavailable("游戏与设置的屏幕不一致，请核对 --screen")
        # Ratios use the same screen-space convention as the overlay. Convert
        # to client-relative DIPs since Qt's grabWindow takes logical pixels.
        x = round(geo.width() * roi.x_ratio + (m.left - origin.x) / dpr)
        y = round(geo.height() * roi.y_ratio + (m.top - origin.y) / dpr)
        w, h = round(geo.width() * roi.width_ratio), round(geo.height() * roi.height_ratio)
        if (w < 1 or h < 1 or min(x, y) < 0 or
                _native_px(x, dpr) + _native_px(w, dpr) > client.right or
                _native_px(y, dpr) + _native_px(h, dpr) > client.bottom):
            raise Unavailable("配置的小地图区域超出游戏客户区，请核对 --roi 或使用无边框窗口")
        if w * h * dpr**2 > 2_100_000:
            raise Unavailable("小地图选区超过 210 万像素，请缩小 --roi")
        return Target(identity, (origin.x, origin.y, client.right, client.bottom),
                      (x, y, w, h), (width, height), dpr)

    def grab(self, target: Target) -> Sample:
        from .capture import qimage_to_rgb
        if self.target() != target:
            raise Unavailable("截图前游戏窗口发生变化")
        start = monotonic()
        # Always pass the validated HWND, never zero (which would grab the desktop).
        pixmap = self.screen().grabWindow(target.identity[0], *target.rect_dip)
        end = monotonic()
        if self.target() != target:
            raise Unavailable("截图期间游戏窗口发生变化")
        if pixmap.isNull():
            raise Unavailable("截图失败，请检查游戏是否处于窗口化或无边框模式")
        w, h = target.rect_dip[2:]
        if (pixmap.width(), pixmap.height()) != (_native_px(w, target.dpr), _native_px(h, target.dpr)):
            raise Unavailable("实际截图尺寸与屏幕缩放不符，请核对显示设置")
        return Sample(start, end, qimage_to_rgb(pixmap.toImage()))
