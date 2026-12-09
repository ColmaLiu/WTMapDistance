from pathlib import Path

from PyInstaller.utils.hooks.qt import pyside6_library_info


hiddenimports, binaries, datas = pyside6_library_info.collect_module("PySide6.QtGui")

# The app uses QWidget controls and the Windows system input method. The optional
# Qt Virtual Keyboard plugin uses a separate QML UI. Skip its entry point before
# PyInstaller resolves DLL imports, so the retained plugins keep all their DLLs.
# PDF rendering is likewise independent of the game's PNG and JPEG images.
unused_plugins = {"qtvirtualkeyboardplugin.dll", "qpdf.dll"}
binaries = [(source, dest) for source, dest in binaries if Path(source).name.lower() not in unused_plugins]
