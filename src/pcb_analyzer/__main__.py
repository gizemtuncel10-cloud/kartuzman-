"""Uygulamayı başlatır: ``python -m pcb_analyzer`` veya ``pcb-analyzer``."""
from __future__ import annotations

import sys


def main() -> int:
    from PySide6.QtWidgets import QApplication

    from .config import load_config
    from .ui.main_window import MainWindow

    app = QApplication(sys.argv)
    app.setApplicationName("PCB Kart Analizi")
    window = MainWindow(load_config())
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
