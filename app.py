from __future__ import annotations

import signal
import sys

from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication

from wtmd.controller import ApplicationController


def main() -> int:
    QCoreApplication.setOrganizationName("WTTools")
    QCoreApplication.setApplicationName("WTMapDistance")

    app = QApplication(sys.argv)
    app.setApplicationDisplayName("战争雷霆地图测距")
    app.setQuitOnLastWindowClosed(False)

    controller = ApplicationController(app)
    controller.start()
    signal.signal(signal.SIGINT, lambda *_: app.quit())
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
