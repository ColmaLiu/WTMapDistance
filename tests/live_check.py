"""Opt-in Windows foreground test. Temporarily opens two solid-color test windows."""
import argparse
import ctypes
from ctypes import wintypes as W
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time

from PIL import Image


user32 = ctypes.WinDLL("user32", use_last_error=True)
def api(name, result, *arguments):
    function = getattr(user32, name)
    function.restype, function.argtypes = result, arguments
    return function


foreground = api("GetForegroundWindow", W.HWND)
activate = api("SetForegroundWindow", W.BOOL, W.HWND)
pid_of = api("GetWindowThreadProcessId", W.DWORD, W.HWND, ctypes.POINTER(W.DWORD))
find_window = api("FindWindowW", W.HWND, W.LPCWSTR, W.LPCWSTR)
post = api("PostMessageW", W.BOOL, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
key = api("keybd_event", None, W.BYTE, W.BYTE, W.DWORD, ctypes.c_size_t)
window_at = api("WindowFromPoint", W.HWND, W.POINT)
get_rect = api("GetWindowRect", W.BOOL, W.HWND, ctypes.POINTER(W.RECT))
api("SetThreadDpiAwarenessContext", W.HANDLE, W.HANDLE)(-4)


def owns(hwnd, process):
    pid = W.DWORD()
    return hwnd and pid_of(hwnd, ctypes.byref(pid)) and pid.value == process.pid


def wait_for(predicate, seconds, message):
    limit = time.monotonic() + seconds
    while time.monotonic() < limit:
        result = predicate()
        if result:
            return result
        time.sleep(.05)
    raise RuntimeError(message)


def bring_forward(process, title, handoff=0):
    hwnd = wait_for(lambda: find_window(None, title), 4, "Test window did not appear.")
    if not owns(hwnd, process):
        raise RuntimeError("Test title belongs to another process.")
    if handoff and foreground() == handoff:
        post(handoff, 0x8031, hwnd, 0)
    activate(hwnd)
    wait_for(lambda: foreground() == hwnd, 3, "The real input desktop did not grant foreground to the test.")
    return hwnd


def verify_test_surface(hwnd):
    rect = W.RECT()
    if foreground() != hwnd or not get_rect(hwnd, ctypes.byref(rect)):
        raise RuntimeError("Test window lost foreground, no test key sent.")
    for x in (rect.left+8, (rect.left+rect.right)//2, rect.right-8):
        for y in (rect.top+8, (rect.top+rect.bottom)//2, rect.bottom-8):
            if window_at(W.POINT(x,y)) != hwnd:
                raise RuntimeError("Test surface is occluded, no test key sent.")


def press_f24(hwnd):
    verify_test_surface(hwnd)
    key(0x87, 0, 0, 0)
    try:
        time.sleep(.065)
    finally:
        key(0x87, 0, 2, 0)


def inspect_event(folder):
    traces = list(folder.glob("*/event-*/trace.json"))
    if len(traces) != 1:
        raise AssertionError(f"Expected one real foreground key event, observed {len(traces)}.")
    trace = json.loads(traces[0].read_text("utf-8-sig"))
    assert trace["status"] == "complete" and trace["schema_version"] == 2, trace["message"]
    assert trace["context"]["capture"]["backend"] == "DXGI Desktop Duplication"
    assert trace["context"]["capture"]["client_px"][2:] == [480, 320]
    frames = trace["files"]
    centers, offsets = set(), []
    imdir = traces[0].parent
    def close_color(observed, reference):
        return max(abs(a-b) for a,b in zip(observed, reference)) < 14
    for entry in frames.values():
        assert entry["shape"] == [320, 480, 3] and "telemetry" not in entry
        offsets.append(entry["offset_ms"])
        with Image.open(imdir / entry["path"]) as raw:
            assert raw.format == "JPEG" and raw.size == (480,320)
            im = raw.convert("RGB")
            for y in range(8, 320, 16):
                for x in range(8, 480, 16):
                    color = im.getpixel((x,y))
                    if 64 <= x < 416 and 64 <= y < 256:
                        red, blue = close_color(color,(226,68,38)), close_color(color,(44,84,218))
                        assert red or blue, "Unexpected pixels in the simulated game area."
                        centers.add("red" if red else "blue")
                    else:
                        assert close_color(color, (34,184,98)), "Unexpected content at the client edges."
    assert centers == {"red","blue"} and offsets == sorted(set(offsets))
    assert min(offsets) < 0 < max(offsets)
    print(f"Live schema v2 capture: {len(frames)} different-presentation-time frames; "
          f"offsets {min(offsets)}..{max(offsets)} ms; 480x320 fixture colors verified.")


def run(exe, folder):
    # Limit the game-name whitelist to our own fixture during the check.
    for game_name in ("aces.exe","aces64.exe"):
        listing = subprocess.check_output(["tasklist", "/fo", "csv", "/nh", "/fi",
                                           "imagename eq " + game_name])
        if (b'"'+game_name.encode()+b'"') in listing.lower():
            raise RuntimeError("Close existing game windows before running the synthetic test.")
    previous = foreground()
    game_app, decoy_app = folder/"aces.exe", folder/"ColorWitness.exe"
    compiler = Path(os.environ["WINDIR"])/"Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run([str(compiler),"/nologo","/platform:x64","/target:winexe","/optimize+",
                    "/r:System.Drawing.dll","/r:System.Windows.Forms.dll","/out:"+str(game_app),
                    str(Path(__file__).with_name("TestWindow.cs").resolve())],check=True)
    shutil.copyfile(game_app, decoy_app)
    out = folder/"output"
    windows = []
    recorder = None
    try:
        recorder = subprocess.Popen([str(exe), "--hotkey", "F24", "--no-telemetry", "--output", str(out)],
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        wait_for(lambda: out.exists() and any(out.iterdir()), 5, "Recorder failed to start.")
        game = subprocess.Popen([str(game_app)])
        windows.append((game, "Recorder QA - simulated game"))
        game_hwnd = bring_forward(*windows[-1])
        time.sleep(2.3)  # Warm up the capture session and the pre-roll.
        press_f24(game_hwnd)
        wait_for(lambda: list(out.glob("*/event-*/trace.json")), 5, "No event was published for the game key.")
        decoy = subprocess.Popen([str(decoy_app), "decoy"])
        windows.append((decoy, "Recorder QA - other application"))
        decoy_hwnd = bring_forward(*windows[-1], handoff=game_hwnd)
        time.sleep(.35)
        press_f24(decoy_hwnd)
        time.sleep(1.2)
        assert recorder.poll() is None
        recorder.send_signal(signal.CTRL_BREAK_EVENT)
        recorder.wait(5)
        assert recorder.returncode == 0
        inspect_event(out)
        print("Non-game F24 produced zero extra events; normal Ctrl+Break exit 0.")
    finally:
        if recorder:
            if recorder.poll() is None:
                recorder.kill()
            log = recorder.communicate(timeout=5)[0].decode("utf-8", "replace")
            print(log.encode("ascii","backslashreplace").decode("ascii"))
        restore = previous and any(owns(foreground(),p) for p,_ in windows)
        for process, title in reversed(windows):
            hwnd = find_window(None, title)
            if owns(hwnd, process):
                post(hwnd, 0x10, 0, 0)
            try:
                process.wait(2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(3)
        if restore:
            activate(previous)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recorder", type=Path)
    args = parser.parse_args()
    exe = args.recorder.resolve(strict=True)
    scratch = Path(__file__).resolve().parents[1] / "build" / "capture-check"
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="foreground-", dir=scratch) as stage:
        run(exe, Path(stage))
