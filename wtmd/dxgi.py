"""Desktop Duplication client crop with a native presentation timestamp."""
from __future__ import annotations

import ctypes as C
from pathlib import Path
from time import monotonic, perf_counter

import numpy as np

from .wgc import NoFrameYet


class DesktopFrames:
    def __init__(self, hwnd: int, client: tuple[int, int, int, int]):
        self.client = client
        path = Path(__file__).with_name("wtmd_dxgi.dll")
        try:
            self.dll = C.CDLL(str(path))
        except OSError as exc:
            raise RuntimeError("无法加载 DXGI 截图组件，请检查安装包或在设置中选择窗口捕获") from exc
        self.dll.wtmd_dxgi_open.argtypes = [C.c_void_p, C.POINTER(C.c_void_p)]
        self.dll.wtmd_dxgi_open.restype = C.c_int32
        self.dll.wtmd_dxgi_read.argtypes = [C.c_void_p, C.c_int32, C.c_int32, C.c_int32, C.c_int32,
                                            C.c_void_p, C.POINTER(C.c_int64)]
        self.dll.wtmd_dxgi_read.restype = C.c_int32
        self.dll.wtmd_dxgi_close.argtypes = [C.c_void_p]
        self.dll.wtmd_dxgi_close.restype = None
        frequency = C.c_int64()
        if not C.windll.kernel32.QueryPerformanceFrequency(C.byref(frequency)) or frequency.value <= 0:
            raise RuntimeError("无法读取系统帧时钟")
        self.frequency = frequency.value
        self.buffer = np.empty((client[3], client[2], 4), dtype=np.uint8)
        self.handle = C.c_void_p()
        self._check(self.dll.wtmd_dxgi_open(hwnd, C.byref(self.handle)))

    @staticmethod
    def _check(result: int) -> None:
        if result < 0:
            raise RuntimeError(f"DXGI 捕获不可用（0x{result & 0xffffffff:08X}），可在设置中改选窗口捕获")

    def next(self, timeout=0):
        # Baseline and hotkey timers poll on the UI thread.
        stamp = C.c_int64()
        result = self.dll.wtmd_dxgi_read(self.handle, *self.client, self.buffer.ctypes.data, C.byref(stamp))
        self._check(result)
        age = perf_counter() - stamp.value / self.frequency
        if result == 1 or not -.005 <= age <= .15:
            raise NoFrameYet("暂未收到新的 DXGI 画面")
        return self.buffer, monotonic() - max(0.0, age)

    def close(self) -> None:
        if self.handle.value:
            self.dll.wtmd_dxgi_close(self.handle)
            self.handle = C.c_void_p()
