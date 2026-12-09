# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

project = Path(SPECPATH)
a = Analysis(
    [str(project / "run_recorder.py")],
    pathex=[str(project)],
    hiddenimports=["pynput.keyboard._win32", "pynput.mouse._win32"],
    excludes=["pytest", "tkinter", "PySide6", "PyQt5", "PyQt6", "PySide2"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [],
          name="WTMapRecorder", console=True)
