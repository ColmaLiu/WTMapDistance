# -*- mode: python ; coding: utf-8 -*-

from fnmatch import fnmatchcase
from importlib.util import find_spec
import os
from pathlib import Path

from PyInstaller import isolated

project = Path(SPECPATH)
dll = project / "wtmd" / "wtmd_dxgi.dll"
if not dll.is_file():
    raise SystemExit("Build the DXGI capture DLL first (dxgi/build.cmd).")
map_http = project / "wtmd" / "wtmd_map_http.exe"
if not map_http.is_file():
    raise SystemExit("Build the 8111 HTTP reader first (map_http/build.cmd).")
layout = os.environ.get("WTMD_BUILD_LAYOUT", "file")
if layout not in {"file", "directory", "compact"}:
    raise SystemExit("WTMD_BUILD_LAYOUT must be file, directory or compact.")
expand_hook = project / "packaging" / "expand_libraries.py"

@isolated.decorate
def check_hash_fallback():
    import sys

    sys.modules["_hashlib"] = None
    sys.modules.pop("hashlib", None)
    from hashlib import sha256

    if sha256(b"abc").hexdigest() != "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad":
        raise RuntimeError("This Python build does not provide SHA-256 without OpenSSL.")


@isolated.decorate
def check_cv_extension(folder, source_root):
    import ast
    from pathlib import Path
    import sys

    sys.path.insert(0, folder)
    import cv2
    import numpy as np

    if Path(cv2.__file__).resolve() != Path(folder, "cv2.pyd"):
        raise RuntimeError(f"Unexpected OpenCV module: {cv2.__file__}")
    required = set()
    for source in Path(source_root, "wtmd").glob("*.py"):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8-sig"))):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "cv2":
                required.add(node.attr)
    missing = sorted(name for name in required if not hasattr(cv2, name))
    if missing:
        raise RuntimeError(f"The OpenCV module lacks {missing}")
    for codec in (".png", ".jpg"):
        ok, data = cv2.imencode(codec, np.zeros((8, 8, 3), dtype=np.uint8))
        if not ok or cv2.imdecode(data, cv2.IMREAD_COLOR).shape != (8, 8, 3):
            raise RuntimeError(f"OpenCV image codec unavailable: {codec}")


binaries = [(str(dll), "wtmd")]
# Ship the MSVC runtimes used by the Windows wheels at the import root. On the
# build machine the DLL scanner may otherwise satisfy these from System32.
qt_dir = Path(find_spec("PySide6").origin).parent
for name in ("concrt140.dll", "msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
    binaries.append((str((qt_dir / name).resolve(strict=True)), "."))
# The HTTP reader runs in its own process using the system .NET Framework.
datas = [(str(map_http), "wtmd")]
# PySide6 probes QtNetwork only for its optional openssl/ directory. All 8111
# requests use plain loopback HTTP. Map identities use hashlib.sha256, which
# CPython also provides directly. Let the PE dependency scan retain any DLL
# required by the binaries that remain (including Qt's touch input plugin).
check_hash_fallback()
excludes = ["PIL.AvifImagePlugin", "PIL._avif", "PySide6.QtNetwork", "ssl", "_ssl", "_hashlib"]
if os.environ.get("WTMD_CV_RUNTIME"):
    runtime = Path(os.environ["WTMD_CV_RUNTIME"]).resolve(strict=True)
    extension = (runtime / "cv2.pyd").resolve(strict=True)
    check_cv_extension(str(runtime), str(project))
    # A stand-alone CPython extension has no cv2 Python bootstrap package.
    # Bundle the actual binary at the import root and let Analysis resolve its DLLs.
    binaries.append((str(extension), "."))
    excludes.append("cv2")
    license_file = (runtime / "OpenCV-LICENSE.txt").resolve(strict=True)
    datas.append((str(license_file), "licenses/opencv"))
    if (runtime / "licenses").is_dir():
        datas.append((str(runtime / "licenses"), "licenses/opencv/third-party"))

a = Analysis(
    [str(project / "app.py")],
    pathex=[str(project)],
    binaries=binaries,
    datas=datas,
    hookspath=[str(project / "packaging" / "hooks")],
    runtime_hooks=[str(expand_hook)] if layout == "compact" else [],
    hiddenimports=["pynput.keyboard._win32", "pynput.mouse._win32"],
    excludes=excludes,
)
# Screenshots are raw pixel buffers. All controls and the overlay use Qt's
# raster QWidget paint engine, which does not create an OpenGL context.
unused = ("cv2/opencv_videoio_ffmpeg*.dll", "pyside6/opengl32sw.dll")
def used_file(entry):
    name = Path(entry[0]).as_posix().lower()
    return not any(fnmatchcase(name, pattern) for pattern in unused)

a.binaries = [entry for entry in a.binaries if used_file(entry)]
a.datas = [entry for entry in a.datas if used_file(entry)]
if layout == "compact":
    import runpy
    pack_libraries = runpy.run_path(str(project / "packaging" / "pack_libraries.py"))["pack_libraries"]
    pack_libraries(a, expand_hook, Path(workpath))
pyz = PYZ(a.pure)
if layout == "directory":
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="WTMapDistance", console=False)
    coll = COLLECT(exe, a.binaries, a.datas, name="WTMapDistance")
else:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="WTMapDistance", console=False)
