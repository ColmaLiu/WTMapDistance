"""Common Windows console setup for scripts with Chinese output."""
import os
import sys


def configure_console() -> None:
    # Python uses the ANSI code page when stdout is redirected on Windows.
    # Preserve interactive console behavior and write reproducible UTF-8 pipes.
    if os.name == "nt":
        for stream in (sys.stdout, sys.stderr):
            if stream is not None and not stream.isatty() and hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="backslashreplace")
