# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

project = Path(SPECPATH)
a = Analysis(
    [str(project / "run_recorder.py")],
    pathex=[str(project)],
    hiddenimports=["pynput.keyboard._win32", "pynput.mouse._win32"],
    # The recorder never runs detection or OCR.
    excludes=["pytesseract", "pytest", "tkinter", "PySide6.QtTest"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [],
          name="WTMapRecorder", console=True)
