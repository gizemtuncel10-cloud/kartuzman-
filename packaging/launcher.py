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
        "keyring": _keyring() is not None,
        "dpapi": _dpapi_check(),
        "analiz": _pipeline_check(),
        "pdf": _pdf_check(),
        "netlist": _netlist_check(),
    }
    window.close()
    for name, ok in checks.items():
        print(f"{name}: {'tamam' if ok else 'HATA'}")
    return 0 if all(checks.values()) else 1


def _dpapi_check() -> bool:
    """Şifreli anahtar dosyası yolu: DPAPI ile şifreleyip çözme (Windows'ta; başka sistemde atlanır)."""
    if not sys.platform.startswith("win"):
        return True
    from pcb_analyzer.keystore import _file_delete, _file_get, _file_set, _protect, _unprotect
    enc = _protect(b"deneme-anahtar")
    if not enc or enc == b"deneme-anahtar" or _unprotect(enc) != b"deneme-anahtar":
        return False
    try:                                    # ayar klasöründeki dosyaya yazıp geri okuma
        return _file_set("oz-denetim", "deneme-anahtar") and _file_get("oz-denetim") == "deneme-anahtar"
    finally:
        _file_delete("oz-denetim")


def _netlist_check() -> bool:
    """Netlist üretimi (schematic-ai kodu): ODB++ (.tgz) + BOM (.xlsx, openpyxl) → netlist; IC veritabanı paketlendi mi."""
    import tarfile
    import tempfile
    from pathlib import Path

    from openpyxl import Workbook

    from pcb_analyzer.netlist_gen import generate_netlist
    from pcb_analyzer.netlist_gen.pcbai.knowledge.icdb import bundled_dir
    tmp = Path(tempfile.mkdtemp())
    step = tmp / "odb" / "steps" / "pcb"
    (step / "eda").mkdir(parents=True)
    (step / "layers" / "comp_+_top").mkdir(parents=True)
    (tmp / "odb" / "matrix").mkdir()
    (tmp / "odb" / "matrix" / "matrix").write_text("STEP { NAME=pcb }\n")
    (step / "eda" / "data").write_text("HDR ODB++\nNET GND ;;\nNET P3V3 ;;\n")
    (step / "layers" / "comp_+_top" / "components").write_text(
        "UNITS = MM\n# CMP 0\nCMP 0 1.0 1.0 0 N C1 CAP0603 ;\nTOP 0 1.0 1.0 0 N 1 0 1\nTOP 1 1.1 1.0 0 N 0 0 2\n")
    tgz = tmp / "kart.tgz"
    with tarfile.open(tgz, "w:gz") as t:
        t.add(tmp / "odb", arcname="kart")
    wb = Workbook()
    wb.active.append(["Refdes", "Malzeme Kodu", "Üretici Parça No", "Değer"])
    wb.active.append(["C1", "MLZ-1", "GRM155", "100nF"])
    wb.save(tmp / "kart_bom.xlsx")
    doc, path = generate_netlist([str(tgz), str(tmp / "kart_bom.xlsx")], str(tmp / "out"))
    c1 = (doc.get("components") or [{}])[0]
    return bool(path) and Path(path).exists() and c1.get("part_number") == "MLZ-1" and bundled_dir() is not None


def _pdf_check() -> bool:
    """PDF raporu: Qt ile PDF yazılır, pypdfium2 (pdfium.dll) ile açılıp aranır ve kesit çizilir."""
    import tempfile
    import traceback
    from pathlib import Path
    try:
        from pcb_analyzer.pdf_report import PdfIndex, ReportData, simple_pdf, write_report
        with tempfile.TemporaryDirectory() as tmp:
            src = simple_pdf(Path(tmp) / "ds.pdf", [[(40, 60, "Supply voltage range: 2.7 V to 5.5 V")]])
            idx = PdfIndex(src)
            hits = idx.find("supply voltage range")
            ok = bool(hits) and idx.crop_png(0, (0, 0, 300, 300), hits, 1.0)[:4] == b"\x89PNG"
            idx.close()
            out = write_report(ReportData("Oz denetim raporu", ["KARTAI"], [], []), Path(tmp) / "rapor.pdf")
            rep = PdfIndex(out)
            ok = ok and len(rep) >= 1
            rep.close()
            return ok
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return False


def _pipeline_check() -> bool:
    """Modelsiz hat .exe içinde çalışıyor mu: küçük bir kart yüklenir, raylar, bloklar, uyumsuzluklar,
    DC çözümü, test planı ve blok Markdown dosyaları üretilir (yalnız içeri aktarma değil, gerçek çalışma)."""
    import tempfile
    import traceback
    from pathlib import Path
    try:
        from pcb_analyzer.blocks import split_blocks
        from pcb_analyzer.blocks_report import write_blocks_markdown
        from pcb_analyzer.chat import BoardKnowledge
        from pcb_analyzer.config import Patterns
        from pcb_analyzer.datasheets.loader import DatasheetIndex
        from pcb_analyzer.dc_analysis import analysis_for
        from pcb_analyzer.discrepancy import find_discrepancies
        from pcb_analyzer.loading import build_board
        from pcb_analyzer.netlist.loader import parse_netlist
        from pcb_analyzer.pipeline.test_plan import build_test_plan, write_csv, write_xlsx
        from pcb_analyzer.rails import detect_rails, verified_rails

        def comp(refdes, typ, pins, value=None):
            return {"refdes": refdes, "type": typ, "value": value, "populated": True,
                    "pins": [{"pin": str(i), "net": n} for i, n in enumerate(pins, 1)]}
        comps = [comp("R1", "Resistor", ["+5V", "MID"], "10k"), comp("R2", "Resistor", ["MID", "GND"], "10k"),
                 comp("C1", "Capacitor", ["MID", "GND"], "0.1μF"), comp("J1", "Connector", ["+5V", "GND", "MID"]),
                 comp("U1", None, ["+5V", "GND", "OUT"]), comp("TP1", "TestPoint", ["MID"])]
        members = {}
        for c in comps:
            for p in c["pins"]:
                members.setdefault(p["net"], []).append({"refdes": c["refdes"], "pin": p["pin"]})
        nl = {"board": {"name": "OZ-DENETIM"}, "components": comps, "warnings": [],
              "nets": [{"name": n, "class": "ground" if n == "GND" else "power" if n == "+5V" else "signal",
                        "connections": v} for n, v in members.items()]}
        board = build_board(parse_netlist(nl), DatasheetIndex([]), Patterns())
        cands = detect_rails(board, Patterns(), 3)
        rails = verified_rails(cands, cands)
        found = find_discrepancies(board, rails, Patterns())
        blocks = split_blocks(board, rails, 60_000, discrepancies=found)
        dc = analysis_for(board, {r["net"]: r for r in rails})
        plan = build_test_plan(dc, dc.power_tree(), blocks.block_of, [])
        with tempfile.TemporaryDirectory() as tmp:
            files = write_blocks_markdown(Path(tmp) / "bloklar", board, blocks, found, rails=rails)
            write_csv(plan, Path(tmp) / "p.csv")
            write_xlsx(plan, Path(tmp) / "p.xlsx")
        BoardKnowledge({"components": [{"refdes": "U1", "pins": []}], "blocks": [], "verified_rails": []})
        return abs(dc.dc["MID"].voltage - 2.5) < 1e-6 and len(files) == len(blocks.blocks) + 1
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return False


def _start_trace():
    """Her açılışta ayar klasörüne ``baslatma_gunlugu.log`` yazılır: hangi aşamaya kadar gelindiği ve
    Python'un yakalayamadığı çökmeler (Qt/sürücü kaynaklı) ile 60 sn'yi aşan donmalarda iş parçacığı
    dökümü (faulthandler). Dosya yoksa .exe hiç çalışmamıştır (virüs koruması, SmartScreen). Önceki açılışın
    günlüğü ``baslatma_gunlugu_onceki.log`` olarak saklanır."""
    import faulthandler
    import time
    try:
        from pcb_analyzer.config import config_dir
        folder = config_dir()
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "baslatma_gunlugu.log"
        # Program kendiliğinden kapandıktan sonra yeniden açılınca çökmenin kaydı silinmesin
        # (kullanıcı bildirimi, 2026-12-09): önceki açılışın günlüğü ayrı dosyada kalır.
        try:
            if path.exists():
                path.replace(folder / "baslatma_gunlugu_onceki.log")
        except OSError:
            pass
        log = open(path, "w", encoding="utf-8", buffering=1)  # noqa: SIM115
    except Exception:  # noqa: BLE001
        return lambda msg: None
    faulthandler.enable(log, all_threads=True)
    faulthandler.dump_traceback_later(60, repeat=False, file=log)

    def trace(msg: str) -> None:
        try:
            log.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
            if msg.startswith("pencere açıldı"):
                faulthandler.cancel_dump_traceback_later()
        except Exception:  # noqa: BLE001
            pass
    import platform
    trace(f"başladı: {platform.platform()}, Python {platform.python_version()}, {sys.executable}")
    return trace


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        # Sonuç kontrollerden gelir; Windows'ta Qt kapanırken ara sıra çıkan çökme (0xC0000409/0xC0000005,
        # bkz. tests/conftest.py) öz-denetimi yanlışlıkla başarısız göstermesin diye Qt temizlenmeden çıkılır.
        import os
        try:
            code = self_test()
        except BaseException:  # noqa: BLE001 - konsolsuz .exe'de yakalanmayan hata pencere açıp CI'ı kilitler
            import traceback
            if sys.stderr is not None:
                traceback.print_exc()
            code = 2
        for stream in (sys.stdout, sys.stderr):   # konsolsuz .exe'de ikisi de None
            if stream is not None:
                stream.flush()
        os._exit(code)
    trace = _start_trace()
    sys.excepthook = _report
    try:
        from pcb_analyzer.__main__ import main
        trace("modüller yüklendi")
        code = main(trace)
        trace(f"kapandı (çıkış kodu {code})")
    except Exception:  # noqa: BLE001
        trace("hata: " + "".join(traceback.format_exception(*sys.exc_info()))[-2000:])
        _report(*sys.exc_info())
        code = 1
    sys.exit(code)
