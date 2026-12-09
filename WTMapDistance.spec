# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path
from fnmatch import fnmatchcase

project = Path(SPECPATH)
dll = project / "wtmd" / "wtmd_dxgi.dll"
if not dll.is_file():
    raise SystemExit("Build the DXGI capture DLL first (native/build.cmd).")

a = Analysis(
    [str(project / "app.py")],
    pathex=[str(project)],
    binaries=[(str(dll), "wtmd")],
    hiddenimports=["pynput.keyboard._win32", "pynput.mouse._win32"],
    excludes=["PIL.AvifImagePlugin", "PIL._avif"],
)
# HUD capture and the 8111 map reader consume raw pixels, JPEG and PNG.
unused = ("cv2/opencv_videoio_ffmpeg*.dll", "pyside6/plugins/imageformats/qpdf.dll", "pyside6/qt6pdf.dll")
def used_file(entry):
    name = Path(entry[0]).as_posix().lower()
    return not any(fnmatchcase(name, pattern) for pattern in unused)

a.binaries = [entry for entry in a.binaries if used_file(entry)]
a.datas = [entry for entry in a.datas if used_file(entry)]
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="WTMapDistance",
    console=False,
)
