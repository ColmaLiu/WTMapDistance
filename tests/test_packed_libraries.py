from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
import lzma
from pathlib import Path
import runpy

import pytest


pytest.importorskip("msvcrt")
restore = runpy.run_path(str(Path(__file__).resolve().parents[1] / "packaging" / "expand_libraries.py"))["restore"]


def write_payload(root):
    files = {"Qt/gui.dll": b"first library" * 2000, "vision.pyd": b"second library"}
    members = [(name, len(data), sha256(data).hexdigest()) for name, data in files.items()]
    packed = lzma.compress(b"".join(files.values()))
    (root / "wtmd-libs.xz").write_bytes(packed)
    return files, members, sha256(packed).hexdigest()


def restore_in_child(root, members, digest):
    restore(root, members, digest)


def test_round_trip_and_concurrent_reuse(tmp_path):
    files, members, digest = write_payload(tmp_path)
    with ProcessPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(restore_in_child, tmp_path, members, digest) for _ in range(2)]
        for done in futures:
            done.result()
    assert not (tmp_path / "wtmd-libs.xz").exists()
    restore(tmp_path, members, digest)
    assert all((tmp_path / name).read_bytes() == data for name, data in files.items())


@pytest.mark.parametrize("problem", ["truncated", "content", "file hash", "conflict", "path", "absolute", "duplicate"])
def test_rejects_bad_payload_before_install(tmp_path, problem):
    files, members, digest = write_payload(tmp_path)
    payload = tmp_path / "wtmd-libs.xz"
    name, length, file_hash = members[-1]
    if problem == "truncated":
        payload.write_bytes(payload.read_bytes()[:20])
    elif problem == "content":
        payload.write_bytes(lzma.compress(b"x" * sum(len(data) for data in files.values())))
        digest = sha256(payload.read_bytes()).hexdigest()
    elif problem == "file hash":
        members[-1] = (name, length, "0" * 64)
    elif problem == "conflict":
        (tmp_path / name).write_bytes(b"user data")
    elif problem in {"path", "absolute"}:
        members[-1] = ("../outside" if problem == "path" else "/outside", length, file_hash)
    else:
        members.append(members[-1])
    with pytest.raises(ValueError):
        restore(tmp_path, members, digest)
    assert not (tmp_path / "Qt/gui.dll").exists()
    if problem == "conflict":
        assert (tmp_path / name).read_bytes() == b"user data"


def test_rejects_directory_junction(tmp_path):
    import _winapi

    root, unrelated = tmp_path / "bundle", tmp_path / "elsewhere"
    root.mkdir()
    unrelated.mkdir()
    _, members, digest = write_payload(root)
    try:
        _winapi.CreateJunction(str(unrelated), str(root / "Qt"))
    except PermissionError:
        pytest.skip("The test directory does not permit junction creation")
    try:
        with pytest.raises(ValueError, match="Unexpected link"):
            restore(root, members, digest)
        assert not list(unrelated.iterdir())
    finally:
        (root / "Qt").rmdir()
