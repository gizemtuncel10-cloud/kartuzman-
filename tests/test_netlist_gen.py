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
