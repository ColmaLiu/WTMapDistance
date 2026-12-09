"""Group late-loaded PE libraries for the optional single-file layout."""
from hashlib import sha256
import lzma
from pathlib import Path


def pack_libraries(analysis, hook, work):
    payload = work / "wtmd-libs.xz"
    grouped = []
    retained = []
    for dest, source, kind in analysis.binaries:
        path = Path(dest)
        package = path.parts[0].lower()
        library = package in {"pyside6", "shiboken6", "numpy", "numpy.libs", "cv2", "cv2.pyd"}
        vc_runtime = path.name.lower().startswith(("msvcp", "vcruntime", "api-ms-win", "ucrtbase"))
        if (library and not vc_runtime and path.suffix.lower() in {".dll", ".pyd"}
                and kind in {"BINARY", "EXTENSION"} and Path(source).stat().st_size >= 65536):
            grouped.append((path.as_posix(), Path(source)))
        else:
            retained.append((dest, source, kind))
    if not grouped:
        raise ValueError("No runtime libraries selected for the compact layout")

    members = []
    filters = [{"id": lzma.FILTER_X86}, {"id": lzma.FILTER_LZMA2, "preset": 6}]
    with lzma.open(payload, "wb", filters=filters) as stream:
        for name, src in sorted(grouped):
            data = src.read_bytes()
            stream.write(data)
            members.append((name, len(data), sha256(data).hexdigest()))
    # The file names and expected hashes belong to the executable's code. The
    # compressed stream contains bytes only, never archive-supplied paths.
    source = hook.read_text(encoding="utf-8")
    generated = work / "expand_libraries.py"
    marker = "restore(Path(sys._MEIPASS), (), '')"
    if source.count(marker) != 1:
        raise ValueError("Could not generate library manifest")
    checksum = sha256(payload.read_bytes()).hexdigest()
    generated.write_text(source.replace(marker, f"restore(Path(sys._MEIPASS), {members!r}, {checksum!r})"), encoding="utf-8")
    matches = [i for i, (_, src, _) in enumerate(analysis.scripts) if Path(src).resolve() == hook]
    if len(matches) != 1:
        raise ValueError("The extraction hook must run exactly once")
    index = matches[0]
    name, _, kind = analysis.scripts[index]
    analysis.scripts[index] = (name, str(generated), kind)
    analysis.binaries = retained
    analysis.datas.append(("wtmd-libs.xz", str(payload), "DATA"))
