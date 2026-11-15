"""Uygulamayı başlatır: ``python -m pcb_analyzer`` veya ``pcb-analyzer``."""
from __future__ import annotations

import sys


def main(trace=None) -> int:
    """``trace``: .exe başlatma günlüğüne aşama yazar (packaging/launcher.py)."""
    trace = trace or (lambda msg: None)
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from .config import load_config
    from .ui.main_window import MainWindow

    from .ui.workers import shutdown

    app = QApplication(sys.argv)
    app.setApplicationName("KARTAI Şematik Analiz Asistanı")
    app.aboutToQuit.connect(shutdown)      # pencere kapanırken süren arka plan işleri iptal edilir
    trace("Qt başlatıldı")
    config = load_config()
    trace("ayarlar okundu")
    window = MainWindow(config)
    trace("ana pencere kuruldu")
    window.show()
    QTimer.singleShot(0, lambda: trace("pencere açıldı ve çiziliyor"))
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
