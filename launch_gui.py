# -*- coding: utf-8 -*-
"""FeiMao Music GUI launcher with explicit Qt plugin path and crash recovery."""
import os
import subprocess
import sys
import traceback

ROOT = os.path.dirname(os.path.abspath(__file__))
os.chdir(ROOT)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

LOG = os.path.join(ROOT, "launch_error.log")


def run_gui():
    import PyQt5
    _qt5 = os.path.join(os.path.dirname(PyQt5.__file__), "Qt5")
    _plugins = os.path.join(_qt5, "plugins")
    _platforms = os.path.join(_plugins, "platforms")
    _bin = os.path.join(_qt5, "bin")

    # Force Qt to use this PyQt5 installation's own plugins / DLLs.
    os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = _platforms
    os.environ["QT_PLUGIN_PATH"] = _plugins
    os.environ.pop("QT_QPA_PLATFORM", None)
    os.environ["PATH"] = _bin + os.pathsep + os.environ.get("PATH", "")

    from PyQt5.QtWidgets import QApplication
    from feimao_gui import MusicDLApp

    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    gui = MusicDLApp()
    gui.showFullScreen()
    sys.exit(app.exec_())


def main():
    if "--gui-child" in sys.argv:
        try:
            run_gui()
        except Exception:
            err = traceback.format_exc()
            with open(LOG, "w", encoding="utf-8") as f:
                f.write(err)
            print(err)
            try:
                import ctypes
                ctypes.windll.user32.MessageBoxW(
                    0, err[-1500:], "FeiMao Music Launch Error", 0x10
                )
            except Exception:
                pass
            sys.exit(1)
        return

    # PyQt5/Qt on Windows occasionally segfaults during QApplication init.
    # Restart the child process on crash; normal window close (exit 0) stops here.
    for _ in range(6):
        proc = subprocess.run([sys.executable, os.path.abspath(__file__), "--gui-child"])
        code = proc.returncode
        if code == 0 or code == 1:
            sys.exit(code)
    sys.exit(code)


if __name__ == "__main__":
    main()
