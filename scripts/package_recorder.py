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
        z.write(exe, "dist/WTMapRecorder.exe")
        for name in ("record.cmd", "record-with-map.cmd", "check-capture.cmd", "LICENSE"):
            z.write(root / name, name)
        z.write(root / "docs" / "recorder-quickstart.txt", "使用说明.txt")
    tmp.replace(archive)
    print(archive)


if __name__ == "__main__":
    main()
