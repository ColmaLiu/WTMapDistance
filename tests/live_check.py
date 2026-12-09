"""Opt-in Windows foreground test. Temporarily opens two solid-color test windows."""
import argparse
import _winapi
import ctypes
from ctypes import wintypes as W
import json
import msvcrt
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


def inspect_event(path, telemetry, switched=False):
    trace = json.loads(path.read_text("utf-8-sig"))
    assert trace["schema_version"] == 2 and (switched or trace["status"] == "complete"), trace["message"]
    assert trace["context"]["capture"]["backend"] == "DXGI Desktop Duplication"
    assert trace["context"]["capture"]["client_px"][2:] == [480, 320]
    assert trace["context"]["trigger_to_dispatch_ms"] >= 0 and trace["context"]["capture_status_at_dispatch"]
    assert ("telemetry_at_trigger" in trace["context"]) == telemetry
    frames = trace["files"]
    centers, offsets = set(), []
    assert "baseline" in frames, trace["message"]
    imdir = path.parent
    def close_color(observed, reference):
        return max(abs(a-b) for a,b in zip(observed, reference)) < 14
    for entry in frames.values():
        assert entry["shape"] == [320, 480, 3] and ("telemetry" in entry) == telemetry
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
    assert offsets == sorted(set(offsets)) and min(offsets) < 0
    if not switched:
        assert centers == {"red","blue"} and max(offsets) > 0
    print(f"Live schema v2 capture: {len(frames)} different-presentation-time frames; "
          f"offsets {min(offsets)}..{max(offsets)} ms; 480x320 fixture colors verified.")


def run(exe, folder, log_read, log_write, block_output, telemetry):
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
        args = [str(exe), "--hotkey", "F24", "--output", str(out)]
        if not telemetry:
            args.append("--no-telemetry")
        recorder = subprocess.Popen(args,
                                    stdout=log_write, stderr=subprocess.STDOUT,
                                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        wait_for(lambda: out.exists() and any(out.iterdir()), 5, "Recorder failed to start.")
        output = bytearray()
        def logged(message):
            available = _winapi.PeekNamedPipe(msvcrt.get_osfhandle(log_read.fileno()), 0)[0]
            if available:
                output.extend(log_read.read(available))
            return message.encode() in output
        wait_for(lambda: logged("等待前台游戏窗口"), 5, "Recorder did not enter its capture loop.")
        # A full console pipe deterministically stalls the next status write,
        # just as selecting text in a classic console can do. Keep it full
        # until both the events and the graceful shutdown have been verified.
        if block_output:
            log_write.write(bytes(4096))
        game = subprocess.Popen([str(game_app)])
        windows.append((game, "Recorder QA - simulated game"))
        game_hwnd = bring_forward(*windows[-1])
        time.sleep(2.3)  # Warm up the capture session and the pre-roll.
        press_f24(game_hwnd)
        first = wait_for(lambda: next(out.glob("*/event-000001/trace.json"), None), 5,
                         "No event was published while the recorder was running.")
        inspect_event(first, telemetry)
        if not block_output:
            wait_for(lambda: logged("event-000001  complete"), 2, "Missing live event confirmation.")
        press_f24(game_hwnd)
        decoy = subprocess.Popen([str(decoy_app), "decoy"])
        windows.append((decoy, "Recorder QA - other application"))
        decoy_hwnd = bring_forward(*windows[-1], handoff=game_hwnd)
        time.sleep(.35)
        press_f24(decoy_hwnd)
        second = wait_for(lambda: next(out.glob("*/event-000002/trace.json"), None), 5,
                          "No event was published for the mark just before the focus switch.")
        inspect_event(second, telemetry, switched=True)
        time.sleep(1)
        assert recorder.poll() is None
        recorder.send_signal(signal.CTRL_BREAK_EVENT)
        recorder.wait(5)
        assert recorder.returncode == 0
        assert len(list(out.glob("*/event-*/trace.json"))) == 2
        print(f"Both events published before stop; blocked output={block_output}; non-game key ignored; exit 0.")
    finally:
        if recorder:
            if recorder.poll() is None:
                recorder.kill()
            recorder.wait(5)
            log_write.close()
            log = log_read.read().lstrip(b"\0").decode("utf-8", "replace")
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
    parser.add_argument("--block-output", action="store_true", help="Keep console output blocked during capture and exit.")
    parser.add_argument("--telemetry", action="store_true", help="Keep default 8111 sampling enabled.")
    args = parser.parse_args()
    exe = args.recorder.resolve(strict=True)
    scratch = Path(__file__).resolve().parents[1] / "build" / "capture-check"
    scratch.mkdir(parents=True, exist_ok=True)
    read, write = _winapi.CreatePipe(None, 4096)
    with os.fdopen(msvcrt.open_osfhandle(read, os.O_RDONLY | os.O_BINARY), "rb", buffering=0) as log_read, \
         os.fdopen(msvcrt.open_osfhandle(write, os.O_WRONLY | os.O_BINARY), "wb", buffering=0) as log_write, \
         tempfile.TemporaryDirectory(prefix="foreground-", dir=scratch) as stage:
        run(exe, Path(stage), log_read, log_write, args.block_output, args.telemetry)
