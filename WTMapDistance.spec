# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path
import os

project = Path(SPECPATH)
conda_prefix = Path(os.environ.get("CONDA_PREFIX", ""))
tesseract_exe = conda_prefix / "Library" / "bin" / "tesseract.exe"
tesseract_bin = conda_prefix / "Library" / "bin"
tessdata = conda_prefix / "share" / "tessdata"
eng_traineddata = tessdata / "eng.traineddata"

binaries = []
datas = []
if tesseract_exe.is_file():
    binaries.append((str(tesseract_exe), "resources/tesseract"))
    binaries.extend((str(item), "resources/tesseract") for item in tesseract_bin.glob("*.dll"))
if eng_traineddata.is_file():
    datas.append((str(eng_traineddata), "resources/tesseract/tessdata"))
for config_dir in ("configs", "tessconfigs"):
    source = tessdata / config_dir
    if source.is_dir():
        datas.append((str(source), f"resources/tesseract/tessdata/{config_dir}"))

a = Analysis(
    [str(project / "app.py")],
    pathex=[str(project)],
    binaries=binaries,
    datas=datas,
    hiddenimports=["pynput.keyboard._win32", "pynput.mouse._win32"],
)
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
