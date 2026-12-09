"""Zip the local Windows recorder build and its double-click launchers."""
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile


def main():
    root = Path(__file__).resolve().parents[1]
    exe = root / "dist" / "WTMapRecorder.exe"
    if not exe.is_file():
        raise SystemExit("Build WTMapRecorder.spec first.")
    archive = exe.with_name("WTMapRecorder-Windows-x64.zip")
    tmp = archive.with_suffix(".zip.tmp")
    with ZipFile(tmp, "w", compression=ZIP_STORED) as z:
        z.write(exe, "WTMapRecorder.exe")
        # The historical Python ZIP keeps its own WGC launcher; the source
        # checkout's record.cmd starts the native experiment.
        z.writestr("record.cmd", '@echo off\r\ncd /d "%~dp0"\r\n"%~dp0WTMapRecorder.exe" %*\r\nif errorlevel 1 (pause & exit /b 1)\r\n')
        for name in ("record-with-map.cmd", "check-capture.cmd", "LICENSE"):
            z.write(root / name, name)
        z.write(root / "docs" / "recorder-quickstart.txt", "使用说明.txt")
    tmp.replace(archive)
    print(archive)


if __name__ == "__main__":
    main()
