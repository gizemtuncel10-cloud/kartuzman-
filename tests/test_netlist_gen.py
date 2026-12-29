"""Kaynak dosyalardan netlist.json üretimi (kullanıcı isteği, 2026-12-27; kod schematic-ai'den aynen alındı)."""
from __future__ import annotations

import json

import pytest

from netlist_gen_fixture import write_sources
from pcb_analyzer.config import AppConfig, Patterns
from pcb_analyzer.loading import load_board
from pcb_analyzer.netlist_gen import generate_netlist


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    """pcbai ~/.pcbai altındaki ayar ve IC kayıtlarını okur: testte boş bir ev dizini."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    for k in ("PCBAI_IC_DB_DIR", "PCBAI_API_BASE_URL", "PCBAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)


def test_generate_from_odbpp_tgz_and_bom_xlsx(tmp_path):
    tgz, xlsx = write_sources(tmp_path)
    doc, path = generate_netlist([str(tgz), str(xlsx)], str(tmp_path / "out"))
    assert path.endswith("netlist_SYNKART.json")
    saved = json.loads(open(path, encoding="utf-8").read())
    assert set(saved) >= {"board", "components", "nets", "warnings", "integrity"}     # schematic-ai biçimi, mühürlü
    assert saved["board"]["source_files"] == ["SYNKART.tgz", "SYNKART_bom_filled.xlsx"]
    comps = {c["refdes"]: c for c in saved["components"]}
    assert comps["U1"]["part_number"] == "MLZ-0001" and comps["U1"]["manufacturer_pn"] == "SYNMCU8"
    assert comps["R1"]["value"] == "10k" and comps["R1"]["description"].startswith("RES 10K")
    assert "part_number" not in comps["C2"] or comps["C2"]["part_number"] is None      # BOM'da yok
    assert any("C2" in w for w in saved["warnings"])
    nets = {n["name"]: n for n in saved["nets"]}
    assert nets["GND"]["class"] == "ground" and {"refdes": "U1", "pin": "4"} in nets["GND"]["connections"]
    # KARTAI aynı dosyayı yükler; BOM'da olmayan C2 ayarla dizili değil sayılır.
    board = load_board(path, None, Patterns(), dnp_without_part_number=True)
    assert len(board.netlist.components) == 9
    assert not board.netlist.components["C2"].populated and board.netlist.components["U1"].populated
    assert board.netlist.components["TP1"].populated                                  # test noktası dizili kalır


def test_generate_without_output_dir_returns_doc_only(tmp_path):
    tgz, xlsx = write_sources(tmp_path)
    doc, path = generate_netlist([str(tgz), str(xlsx)])
    assert path is None and len(doc["components"]) == 9 and "integrity" not in doc


def test_config_netlist_source_migration():
    assert AppConfig.from_dict({}).netlist_source == "generate"
    assert AppConfig.from_dict({"last_netlist_path": "/x/netlist.json"}).netlist_source == "file"   # eski ayar
    cfg = AppConfig.from_dict({"netlist_source": "generate", "last_source_paths": ["a.tgz", "b.xlsx"]})
    assert cfg.netlist_source == "generate" and cfg.last_source_paths == ["a.tgz", "b.xlsx"]


def test_input_page_generates_and_loads(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("PCB_ANALYZER_CONFIG_DIR", str(tmp_path / "cfg"))
    from test_ui_smoke import _wait_for_tasks
    from pcb_analyzer.ui.pages.input_page import InputPage
    from pcb_analyzer.ui.state import AppState
    tgz, xlsx = write_sources(tmp_path)
    cfg = AppConfig()
    state = AppState()
    page = InputPage(cfg, state)
    assert page.generate_mode() and "Netlist üret" in page.load_button.text()
    page.source_paths.setText("")
    page.start_load()
    assert "kaynak dosyalarını" in page.load_status.text()
    page.source_paths.setText(f"{tgz}; {xlsx}")
    page.start_load()
    assert "çıktı klasörünü" in page.load_status.text()
    page.output_dir.setText(str(tmp_path / "cikti"))
    page.start_load()
    _wait_for_tasks(app)
    assert state.board is not None and page.component_count.text() == "9"
    produced = tmp_path / "cikti" / "netlist_SYNKART.json"
    assert produced.exists() and page.netlist_path.text() == str(produced)
    assert "Netlist üretildi" in page.load_status.text()
    assert cfg.last_source_paths == [str(tgz), str(xlsx)] and cfg.last_netlist_path == str(produced)
    page.source_mode.setCurrentIndex(page.source_mode.findData("file"))           # hazır JSON yolu
    assert cfg.netlist_source == "file" and page.load_button.text() == "Yükle ve kontrol et"


def test_output_names_start_with_board_no():
    """Kullanıcı isteği 2026-12-27: <kart>_<API model adı>_analiz.json, <kart>_merged_analiz.json, <kart>_design_control.*"""
    from types import SimpleNamespace as NS
    from pcb_analyzer import design_review as dr
    from pcb_analyzer import outnames as on
    from pcb_analyzer import pdf_report as pr
    m1 = NS(model_id="model1", model_name="qwen3:235b", display_name="model1")
    m2 = NS(model_id="model2", model_name="", display_name="Yedek model")
    m3 = NS(model_id="model3", model_name="qwen3:235b", display_name="model3")
    assert on.model_label(m2, [m1, m2]) == "Yedek_model"                     # model adı boşsa görünen ad
    assert on.model_label(m1, [m1, m2]) == "qwen3_235b"                      # dosya adına uymayan ':' → _
    assert on.model_label(m1, [m1, m2, m3]) == "qwen3_235b-model1"           # aynı API adı: kimlik eklenir
    assert on.analysis_name("KART123", "qwen3_235b") == "KART123_qwen3_235b_analiz.json"
    assert on.merged_name("KART123") == "KART123_merged_analiz.json"
    assert on.doc_tag({"meta": {"board_name": "KART 12/3"}}) == "KART_12_3"
    assert on.doc_tag({"meta": {"netlist_file": "netlist_KART9.json"}}) == "KART9"
    assert on.doc_tag({}) == "kart"
    res = dr.ReviewResult([], "KART123", "x")
    assert dr.file_stem(res) == "KART123_design_control" and pr.pdf_name(res) == "KART123_design_control.pdf"


def test_empty_passive_values_filled(tmp_path):
    """Değeri boş pasifler schematic-ai'deki gibi modele sorulur; tanımdan okunmaz, kaynak dosyaya yazılmaz."""
    from types import SimpleNamespace as NS
    from openpyxl import Workbook
    import netlist_gen_fixture as fx
    tgz, _ = fx.write_sources(tmp_path)
    wb = Workbook()
    for row in [fx.BOM[0], fx.BOM[1],
                ["R1", "MLZ-0003", "SYNRES-A", "Synth", "", "RES,10K,1%,0402"],
                ["R2", "MLZ-0004", "SYNRES-B", "Synth", "", "RESISTOR SMD 0402"],
                ["C1", "MLZ-0006", "SYNCAP-C", "Synth", "", "CAPACITOR SMD"]]:
        wb.active.append(row)
    xlsx = tmp_path / "SYNKART_bom_filled.xlsx"
    wb.save(xlsx)

    class Client:
        def chat(self, messages, json_mode=True, **_):
            return NS(content="330R" if "SYNRES-B" in messages[-1]["content"] else "BİLİNMİYOR")

    sources = {}
    doc, path = generate_netlist([str(tgz), str(xlsx)], str(tmp_path / "out"), client=Client(), value_sources=sources)
    comps = {c["refdes"]: c for c in doc["components"]}
    assert comps["R2"]["value"] and sources == {"R2": "llm:SYNRES-B"}
    assert comps["R1"].get("value") is None and comps["C1"].get("value") is None       # model bilmiyor: boş kalır
    saved = json.loads(open(path, encoding="utf-8").read())
    assert set(saved) == {"board", "components", "nets", "warnings", "integrity"}      # schematic-ai'deki bölümler
    assert not any("value_source" in c for c in saved["components"])
    doc2, _ = generate_netlist([str(tgz), str(xlsx)])                                  # model yok: boş
    assert not any(c.get("value") for c in doc2["components"] if c["refdes"] in ("R1", "R2", "C1"))


# --- kullanıcı bildirimi 2026-12-29: aynı kartta BOM alanları ve pin adları boş geliyordu ---
class _NoOpenpyxl:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] == "openpyxl":
            raise ImportError(name)


def _block_openpyxl(monkeypatch):
    import sys
    for k in [k for k in sys.modules if k.split(".")[0] == "openpyxl"]:
        monkeypatch.delitem(sys.modules, k)
    monkeypatch.setattr(sys, "meta_path", [_NoOpenpyxl(), *sys.meta_path])


def test_xlsx_bom_read_without_openpyxl(tmp_path, monkeypatch):
    from openpyxl import Workbook
    from pcb_analyzer.netlist_gen.pcbai.parsers import bom
    tgz, xlsx = write_sources(tmp_path)
    wb = Workbook()                                        # BOM ikinci (etkin) sayfada; sayı, boş hücre, boş satır
    wb.active.append(["kapak"])
    ws = wb.create_sheet("BOM")
    for row in (["Refdes", None, "Malzeme Kodu", "Adet"], ["U1", None, 10062753, 1.5], [], ["R1", "Ğ & <ş>", 7, True]):
        ws.append(row)
    wb.active = 1
    other = tmp_path / "iki_sayfa.xlsx"
    wb.save(other)
    trim = lambda rows: [r for r in ([c for c in row] for row in rows) if any(r)]  # noqa: E731
    pad = lambda rows: [r + [""] * (4 - len(r)) for r in rows]  # noqa: E731
    with_lib = trim(bom._read_rows("x.xlsx", other.read_bytes()))
    ref, _ = generate_netlist([str(tgz), str(xlsx)])
    _block_openpyxl(monkeypatch)
    assert pad(trim(bom._read_rows("x.xlsx", other.read_bytes()))) == pad(with_lib)
    assert with_lib[1][2] == "10062753"
    doc, _ = generate_netlist([str(tgz), str(xlsx)])
    assert doc["components"] == ref["components"] and doc["nets"] == ref["nets"]


def test_unusable_bom_stops_generation(tmp_path):
    from pcb_analyzer.netlist_gen import BomError
    tgz, xlsx = write_sources(tmp_path)
    out = tmp_path / "out"
    bad = tmp_path / "bozuk.xlsx"
    bad.write_bytes(b"bozuk")
    no_col = tmp_path / "kolonsuz.csv"
    no_col.write_text("a,b\n1,2\n", encoding="utf-8")
    other = tmp_path / "baska.csv"
    other.write_text("Refdes,MPN\nU900,X1\n", encoding="utf-8")
    for p, msg in ((bad, "bozuk.xlsx"), (no_col, "refdes kolonu"), (other, "eşleşmiyor")):
        with pytest.raises(BomError, match=msg):
            generate_netlist([str(tgz), str(p)], str(out))
    assert not out.exists()                                # eksik netlist yazılmaz


def test_pin_names_from_datasheet_dir_only_without_own_records(tmp_path):
    def record(folder, name):
        folder.mkdir(parents=True)
        (folder / "SYNMCU8.json").write_text(json.dumps({
            "1. TEMEL BİLGİLER": {"Parça numarası (MPN)": "SYNMCU8", "Tip": "IC"}, "2. NE İŞE YARAR?": "x",
            "4. PINLER VE PIN FONKSİYONLARI": [{"Pin numarası": "1", "Pin adı": name, "Görevi": "x"}]}), encoding="utf-8")
    tgz, xlsx = write_sources(tmp_path)
    ds = tmp_path / "ds"
    record(ds, "NRST")
    pin1 = lambda **k: next(p.get("name") for c in generate_netlist([str(tgz), str(xlsx)], **k)[0]["components"]  # noqa: E731
                            if c["refdes"] == "U1" for p in c["pins"] if p["pin"] == "1")
    assert pin1() is None and pin1(datasheet_dir=str(ds)) == "NRST" and pin1() is None
    record(tmp_path / "home" / ".pcbai" / "ic_bilgi", "RESET_OWN")
    assert pin1(datasheet_dir=str(ds)) == "RESET_OWN" == pin1()                       # schematic-ai ile aynı


def test_input_page_never_drops_bom(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("PCB_ANALYZER_CONFIG_DIR", str(tmp_path / "cfg"))
    from test_ui_smoke import _wait_for_tasks
    from pcb_analyzer.ui.pages.input_page import InputPage
    from pcb_analyzer.ui.state import AppState
    tgz, xlsx = write_sources(tmp_path)
    page = InputPage(AppConfig(), AppState())
    page.output_dir.setText(str(tmp_path / "cikti"))
    page._set_sources([str(tgz)])
    page._set_sources([str(xlsx)])                         # yalnız BOM: kart dosyası silinmez
    assert page.source_list() == [str(tgz), str(xlsx)]
    page._set_sources([str(tgz)])
    assert page.source_list() == [str(tgz)]                # yeni kart: eski kartın BOM'u taşınmaz
    asked = []
    monkeypatch.setattr(page, "_ask_bom", lambda: asked.append(1) or "")
    page.start_load()
    _wait_for_tasks(app)
    assert asked and "BOM VERİLMEDİ" in page.load_status.text()
    monkeypatch.setattr(page, "_ask_bom", lambda: str(xlsx))
    page.start_load()
    _wait_for_tasks(app)
    assert page.source_list() == [str(tgz), str(xlsx)] and "BOM VERİLMEDİ" not in page.load_status.text()
    doc = json.loads((tmp_path / "cikti" / "netlist_SYNKART.json").read_text(encoding="utf-8"))
    assert next(c for c in doc["components"] if c["refdes"] == "U1")["manufacturer_pn"] == "SYNMCU8"
