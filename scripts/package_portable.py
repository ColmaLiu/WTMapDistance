"""Build and verify the Windows x64 portable archive."""

import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def main():
    root = Path(__file__).resolve().parents[1]
    dist = root / "dist"
    name = "WTMapDistance"
    system_root = os.environ.get("SystemRoot")
    tar = Path(system_root) / "System32" / "tar.exe" if system_root else None
    if tar is None or not tar.is_file():
        raise SystemExit("Packaging requires Windows tar.exe with 7z support.")

    subprocess.run(
        [
            sys.executable, "-s", "-m", "PyInstaller", "--noconfirm",
            "--workpath", str(root / "build" / "portable"),
            "--distpath", str(dist), str(root / f"{name}.spec"),
        ],
        cwd=root,
        env={**os.environ, "WTMD_BUILD_LAYOUT": "directory"},
        check=True,
    )
    folder = dist / name
    if not (folder / f"{name}.exe").is_file():
        raise SystemExit(f"PyInstaller did not produce {folder / (name + '.exe')}")
    shutil.copyfile(root / "LICENSE", folder / "LICENSE")

    archive = dist / f"{name}-Windows-x64.7z"
    with TemporaryDirectory(dir=dist) as staging:
        candidate = Path(staging) / archive.name
        subprocess.run(
            [
                tar, "-cf", candidate, "--format", "7zip",
                "--options", "7zip:compression=lzma2,7zip:compression-level=7",
                "-C", dist, name,
            ],
            check=True,
        )
        # Reading every payload checks the archive's CRCs before replacing a prior release.
        subprocess.run([tar, "-xOf", candidate], stdout=subprocess.DEVNULL, check=True)
        candidate.replace(archive)
    print(f"{archive} ({archive.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
