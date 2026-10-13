"""PyInstaller giriş noktası (tek dosya .exe).

Konsolsuz .exe'de hata görünmeyeceği için yakalanmayan hatalar ayar klasöründeki
``baslatma_hatasi.log`` dosyasına yazılır ve kullanıcıya pencereyle gösterilir.
"""
import sys
import traceback


def _report(exc_type, exc, tb) -> None:
    text = "".join(traceback.format_exception(exc_type, exc, tb))
    path = None
    try:
        from pcb_analyzer.config import config_dir
        folder = config_dir()
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "baslatma_hatasi.log"
        path.write_text(text, encoding="utf-8")
    except Exception:  # noqa: BLE001 - raporlama hiçbir zaman ikinci hata üretmesin
        pass
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
        app = QApplication.instance() or QApplication(sys.argv)  # noqa: F841
        where = f"\n\nAyrıntı: {path}" if path else ""
        QMessageBox.critical(None, "PCB Kart Analizi", f"Beklenmeyen hata: {exc}{where}")
    except Exception:  # noqa: BLE001
        pass


def self_test() -> int:
    """Derleme kontrolü: paketin parçaları .exe içinde yükleniyor mu (CI'da kullanılır)."""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from pcb_analyzer.config import AppConfig
    from pcb_analyzer.keystore import _keyring
    from pcb_analyzer.llm.client import ssl_verify
    from pcb_analyzer.pipeline.assemble import validate_board_info
    from pcb_analyzer.ui.main_window import STEP_TITLES, MainWindow

    app = QApplication(sys.argv)  # noqa: F841
    window = MainWindow(AppConfig())
    checks = {
        "arayuz": window.step_list.count() == len(STEP_TITLES),
        "sema": len(validate_board_info({})) > 0,
        "ssl": not isinstance(ssl_verify(AppConfig().models[0]), bool),
        "keyring": _keyring()[0] is not None,
    }
    window.close()
    for name, ok in checks.items():
        print(f"{name}: {'tamam' if ok else 'HATA'}")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        sys.exit(self_test())
    sys.excepthook = _report
    try:
        from pcb_analyzer.__main__ import main
        code = main()
    except Exception:  # noqa: BLE001
        _report(*sys.exc_info())
        code = 1
    sys.exit(code)
