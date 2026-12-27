"""Şematik analiz PDF raporu (kullanıcı isteği, 2026-12-24)."""
from __future__ import annotations

import pytest

from pcb_analyzer import analysis_report as ar
from pcb_analyzer.lang import use_lang


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def analysis_doc() -> dict:
    return {
        "meta": {"board_name": "TESTKART", "generated_at": "2026-12-24T10:00:00", "netlist_file": "x/board.json",
                 "component_count": 5, "dnp_count": 1, "datasheet_count": 1, "complete": True,
                 "model": {"id": "merged", "name": "", "role": "merged"}},
        "board_summary": {"executive": "Kart bir sensör ön katıdır.", "technical": "U1 op-amp ile yükseltir.",
                          "risks": None},
        "verified_rails": [{"net": "/GND", "type": "ground", "nominal_voltage": 0.0, "ic_count": 1,
                            "ic_pins": ["U1.4"]},
                           {"net": "/5V", "type": "positive_supply", "nominal_voltage": 5.0, "ic_count": 1,
                            "ic_pins": ["U1.8"]}],
        "blocks": [{"block_id": "B01", "name": "Sensör yükselteci", "function": "Sinyali yükseltir.",
                    "summary": "Op-amp kazancı 10.", "signal_flow": "J1 → R1 → U1 → J1",
                    "components": ["U1", "R1", "J1", "TP1"], "supply_rails": ["/5V"], "ground": ["/GND"],
                    "interfaces": {"inputs": [{"net": "/SENS_IN"}], "outputs": [], "control": [], "unknown": []}}],
        "components": [
            {"refdes": "U1", "block_id": "B01", "category": "ic", "type": "Op-Amp", "mpn": "OPA1", "populated": True,
             "datasheet_status": "found", "role": "Evirmeyen yükselteç", "expected_operation": "Kazanç 10",
             "key_specs": {"GBW": "1 MHz"},
             "pins": [{"pin": "1", "net": "/OUT", "datasheet_name": "OUT", "effective_function": "Çıkış"},
                      {"pin": "2", "net": "/N$1", "datasheet_name": "-IN", "check_status": "mismatch",
                       "check_note": "Geri besleme direnci yok"},
                      {"pin": "8", "net": "/5V", "datasheet_name": "V+"}]},
            {"refdes": "R1", "block_id": "B01", "category": "passive", "type": "Resistor", "value": "10k",
             "populated": True, "role": "PASIF_ROL"},
            {"refdes": "J1", "block_id": "B01", "category": "connector", "type": "Connector", "populated": True,
             "datasheet_status": "missing", "role": "Sensör girişi"},
            {"refdes": "TP1", "block_id": "B01", "category": "test_point", "populated": True, "role": "TP_ROL"},
            {"refdes": "U9", "block_id": None, "category": "ic", "populated": False, "role": "DNP_ROL"},
        ],
    }


def test_analysis_html_content():
    with use_lang("tr"):
        h = ar.analysis_html(analysis_doc())
    for s in ("ŞEMATİK ANALİZ RAPORU", "TESTKART", "Kart bir sensör ön katıdır.", "/5V", "5 V", "Pozitif besleme",
              "B01 · Sensör yükselteci", "J1 → R1 → U1 → J1", "/SENS_IN", "Evirmeyen yükselteç", "GBW: 1 MHz",
              "Çıkış", "[uyumsuz] Geri besleme direnci yok", "Sensör girişi", "datasheet yok", "Entegreler",
              "Konnektörler"):
        assert s in h, s
    for s in ("PASIF_ROL", "TP_ROL", "DNP_ROL", "RİSKLER"):        # pasif, test noktası, DNP, boş bölüm yok
        assert s not in h, s
    assert h.index("/5V") < h.index("/GND")                          # pozitif raylar önce
    with use_lang("en"):
        e = ar.analysis_html(analysis_doc())
    assert "SCHEMATIC ANALYSIS REPORT" in e and "Integrated circuits" in e and "Kart bir sensör" in e


def test_write_analysis_pdf(app, tmp_path):
    import pypdfium2 as pdfium
    path = ar.write_analysis_pdf(analysis_doc(), tmp_path / ar.FILE_NAME, "en")
    pdf = pdfium.PdfDocument(str(path))
    assert len(pdf) >= 1                       # Qt'nin metin katmanı platforma göre değişir (Windows'ta boş)
    text = pdf[0].get_textpage().get_text_range()
    assert not text or ("TESTKART" in text and "Schematic analysis" in text and "Page 1 /" in text)
    pdf.close()


def test_results_page_writes_pdf(app, tmp_path):
    from pcb_analyzer.config import AppConfig
    from pcb_analyzer.ui.pages.results_page import ResultsPage
    from pcb_analyzer.ui.state import AppState
    state = AppState()
    page = ResultsPage(AppConfig(), state)
    assert page.write_analysis_pdf() is None and not page.analysis_pdf_button.isEnabled()
    state.production = {"out_dir": tmp_path, "single": "model1", "single_reason": "selected",
                        "single_doc": analysis_doc()}
    state.production_finished.emit()                                  # analiz bitince kendiliğinden
    assert (tmp_path / ("TESTKART_" + ar.FILE_NAME)).exists() and page.analysis_pdf_button.isEnabled()
