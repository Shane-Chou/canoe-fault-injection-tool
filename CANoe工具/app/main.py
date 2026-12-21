"""程序入口。运行方式（在项目根目录）：python -m app.main"""
from __future__ import annotations

import sys
from pathlib import Path
from PyQt6.QtGui import QIcon

from PyQt6.QtWidgets import QApplication

from app import __version__
from app.ui.main_window import MainWindow
from app.utils.logger import configure_logging


def main() -> int:
    configure_logging()
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("FaultBench.CAN.SignalTool.V270")
    app = QApplication(sys.argv)
    app.setApplicationVersion(__version__)
    app.setWindowIcon(QIcon(str(Path(__file__).parent / "ui" / "assets" / "pulse.ico")))
    window = MainWindow()
    window.show()
    if '--tx' in sys.argv:
        from PyQt6.QtCore import QTimer
        QTimer.singleShot(180, window.tx.open)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())