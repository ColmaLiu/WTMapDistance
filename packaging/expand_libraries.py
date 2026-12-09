"""First PyInstaller runtime hook for the compact Windows single-file layout."""
from hashlib import sha256
import errno
import importlib
import lzma
import msvcrt
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import sys
from tempfile import TemporaryDirectory
import time


def attributes(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"Unexpected link at {path}")
    return info


def destinations(root, members):
    paths = {}
    for name, size, digest in members:
        path = root
        for part in name.split("/"):
            if (not re.fullmatch(r"[A-Za-z0-9_.-]+", part) or part.endswith(".")
                    or PureWindowsPath(part).is_reserved()):
                raise ValueError(f"Invalid library path: {name}")
            path /= part
            attributes(path)
        if path in paths or size <= 0 or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError(f"Invalid library manifest: {name}")
        paths[path] = (size, digest)
    return paths


def checksum(source):
    digest = sha256()
    with source.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def restore(root, members, expected):
    root_info = attributes(root)
    if not members or not root.is_absolute() or not root_info or not stat.S_ISDIR(root_info.st_mode):
        raise ValueError("Missing bundle directory or library manifest")
    lock_path = root / "wtmd-libs.lock"
    lock_info = attributes(lock_path)
    if lock_info and (not stat.S_ISREG(lock_info.st_mode) or lock_info.st_nlink != 1 or lock_info.st_size):
        raise ValueError("Conflicting bundle lock file")
    with lock_path.open("a+b") as lock:
        deadline = time.monotonic() + 60
        while True:
            try:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as error:
                if error.errno != errno.EACCES or time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
        paths = destinations(root, members)
        if any(attributes(path) is not None for path in paths):
            # A PyInstaller subprocess may inherit a fully restored directory.
            for path, (size, digest) in paths.items():
                info = attributes(path)
                if (not info or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or info.st_size != size or checksum(path) != digest):
                    raise ValueError(f"Conflicting library in bundle: {path}")
            return
        payload = root / "wtmd-libs.xz"
        info = attributes(payload)
        if not info or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or checksum(payload) != expected:
            raise ValueError("Library payload failed its integrity check")
        with TemporaryDirectory(dir=root) as scratch:
            with lzma.open(payload, "rb") as stream:
                for i, (path, (size, digest)) in enumerate(paths.items()):
                    staged = Path(scratch, str(i))
                    h = sha256()
                    with staged.open("xb") as output:
                        remaining = size
                        while remaining:
                            block = stream.read(min(remaining, 1024 * 1024))
                            if not block:
                                raise ValueError(f"Incomplete library: {path}")
                            remaining -= len(block)
                            output.write(block)
                            h.update(block)
                    if h.hexdigest() != digest:
                        raise ValueError(f"Invalid library: {path}")
                if stream.read(1):
                    raise ValueError("Trailing data in library stream")
            placed = []
            try:
                for i, path in enumerate(destinations(root, members)):
                    path.parent.mkdir(exist_ok=True, parents=True)
                    # On Windows rename refuses an existing target.
                    os.rename(Path(scratch, str(i)), path)
                    placed.append(path)
            except OSError:
                for path in reversed(placed):
                    path.unlink()
                raise
        try:
            payload.unlink()
        except PermissionError:
            # A scanner may briefly hold the file; the bootloader also cleans it.
            pass


if getattr(sys, "frozen", False):
    restore(Path(sys._MEIPASS), (), '')
    importlib.invalidate_caches()
