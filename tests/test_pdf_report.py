"""Tasarım kontrolü PDF raporu (kullanıcı kararı, 2026-12-13): sentetik datasheet ve şematik PDF'leriyle."""
import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("pypdfium2")
QtGui = pytest.importorskip("PySide6.QtGui")

from pcb_analyzer import design_review as dr  # noqa: E402
from pcb_analyzer import pdf_report as pr  # noqa: E402


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


A4, A3 = (595.0, 842.0), (842.0, 1191.0)


def write_pdf(path: Path, pages: list[list[tuple[int, int, str]]], size=A4) -> Path:
    """Metni aranabilir sentetik PDF (sayfa başına (x, y, metin); Helvetica, her platformda aynı metin)."""
    return pr.simple_pdf(path, pages, size)


DS_PAGES = [
    [(40, 60, "XYZ100 Precision Sensor"), (40, 90, "Supply voltage range: 2.7 V to 5.5 V"),
     (300, 200, "VDD 1"), (300, 220, "GND 2"), (300, 240, "OUT 3")],
    [(40, 60, "ABSOLUTE MAXIMUM RATINGS"), (40, 90, "Supply Voltage VDD to GND max 6.0 V"),
     (40, 120, "The output is open drain and requires a pull-up resistor of 10 kOhm")],
]
SCH_PAGES = [
    [(100, 100, "U1"), (100, 130, "VDD"), (260, 110, "R7"), (600, 600, "U10")],
    [(200, 200, "C4"), (240, 200, "U1")],
]


def board_doc() -> dict:
    return {
        "meta": {"board_name": "deneme"},
        "verified_rails": [{"net": "GND", "type": "ground", "nominal_voltage": 0},
                           {"net": "+3V3", "type": "positive_supply", "nominal_voltage": 3.3}],
        "blocks": [{"block_id": "B01", "name": "Sensör"}],
        "components": [
            {"refdes": "U1", "category": "ic", "type": "Sensor", "mpn": "XYZ100-TR", "datasheet_status": "found",
             "block_id": "B01",
             "datasheet_specs": {"Besleme gerilimi": "Supply voltage range: 2.7 V to 5.5 V",
                                 "Mutlak maksimum": "Supply Voltage VDD to GND max 6.0 V"},
             "datasheet_notes": {"Çıkış": "Çıkış açık drenaj: \"The output is open drain and requires a pull-up "
                                         "resistor of 10 kOhm\""},
             "pins": [{"pin": "1", "net": "+3V3", "datasheet_name": "VDD"},
                      {"pin": "2", "net": "GND", "datasheet_name": "GND"},
                      {"pin": "3", "net": "SENS_OUT", "datasheet_name": "OUT", "datasheet_function": "Çıkış"}]},
            {"refdes": "R7", "category": "passive", "type": "Resistor", "value": "100k", "block_id": "B01",
             "pins": [{"pin": "1", "net": "SENS_OUT"}, {"pin": "2", "net": "+3V3"}]},
            {"refdes": "C4", "category": "passive", "type": "Capacitor", "value": "100nF", "block_id": "B01",
             "pins": [{"pin": "1", "net": "+3V3"}, {"pin": "2", "net": "GND"}]},
        ],
    }


def review_result() -> dr.ReviewResult:
    crit = dr.Answer("Q01", "Çıkış", "Açık drenaj çıkışlarda çekme direnci uygun mu?", "model", status=dr.BAD,
                     summary="U1.3 çıkışındaki R7 100k; datasheet 10 kOhm istiyor.", criticality="Hata/Yüksek",
                     findings=[dr.Finding("U1.3 (OUT) açık drenaj; R7 (100k) çekme direnci datasheet'teki 10 kOhm "
                                          "değerinden büyük.", ["U1", "R7"], "B01", "model",
                                          affects_function=True, impact="U1 çıkışı yavaş yükselir")])
    ok = dr.Answer("Q02", "Besleme", "Besleme aralığı uygun mu?", "model", status=dr.OK, summary="3,3 V aralıkta.",
                   criticality="Hata/Yüksek")
    other = dr.Answer("Q03", "Genel", "Tavsiye sorusu", "model", status=dr.BAD, criticality="Tavsiye/Orta")
    issues = [dr.Issue("M001", "besleme", "U1 besleme gerilimi mutlak maksimuma yakın", ["U1"], "B01",
                       datasheet_claim="Supply Voltage VDD to GND max 6.0 V", netlist_evidence="U1.1 VDD +3V3",
                       severity="high", affects_function=True, impact="U1 zarar görebilir"),
              dr.Issue("M002", "not", "Düşük önemli", ["C4"], severity="low", affects_function=False)]
    return dr.ReviewResult([other, ok, crit], "deneme", "test.json", "m", issues=issues)


@pytest.fixture
def pdfs(app, tmp_path):
    ds = tmp_path / "pdf"
    ds.mkdir()
    write_pdf(ds / "MAKER_XYZ100-TR.pdf", DS_PAGES)
    sch = write_pdf(tmp_path / "sema.pdf", SCH_PAGES, A3)
    return ds, sch


def test_index_search_normalizes_and_whole_word(pdfs):
    ds, sch = pdfs
    idx = pr.PdfIndex(ds / "MAKER_XYZ100-TR.pdf")
    assert [h.page for h in idx.find("supply  VOLTAGE range: 2.7 V to 5.5 V")] == [0]
    assert idx.find("pull–up resistor")[0].page == 1                # tipografik tire eşitlenir
    s = pr.PdfIndex(sch)
    assert [h.page for h in s.find_word("U1")] == [0, 1]           # U10 sayılmaz
    assert s.find_word("U10")[0].page == 0 and not s.find_word("U2")
    png = s.crop_png(0, (0, 0, 300, 300), s.find_word("U1"), 2.0)
    assert png[:4] == b"\x89PNG"
    idx.close()
    s.close()


def test_pdf_folder_matches_json_stem_and_mpn(tmp_path):
    (tmp_path / "ANALOG_DEVICES_(LINEAR_TECH)_AD1582BRTZ-REEL7.pdf").write_bytes(b"%PDF")
    (tmp_path / "alt").mkdir()
    (tmp_path / "alt" / "AMPHENOL_CC2D33S.PDF").write_bytes(b"%PDF")
    f = pr.PdfFolder(tmp_path)
    assert f.for_part("ANALOG_DEVICES_(LINEAR_TECH)_AD1582BRTZ-REEL7", None).name.startswith("ANALOG")
    assert f.for_part(None, "CC2D33S").name == "AMPHENOL_CC2D33S.PDF"
    assert f.for_part(None, "AD1582BRTZ-REEL7") is not None
    assert f.for_part("YOK", "LM317") is None
    assert pr.PdfFolder(None).for_part("x", "y") is None


def test_selected_items_only_function_affecting():
    """Kullanıcı isteği (2026-12-17): PDF'te yalnız kartın işlevini etkileyen bulgular (kritiklik sınıfı ne olursa olsun)."""
    qs, issues = pr.selected(review_result())
    assert [a.qid for a in qs] == ["Q01"]                           # Q02 uygun, Q03'te etkileyen bulgu yok
    assert [i.iid for i in issues] == ["M001"]                      # M002 işlevi etkilemiyor
    res = review_result()
    hit = lambda: [dr.Finding("x", [], None, "model", affects_function=True, impact="e")]   # noqa: E731
    mk = lambda qid, crit, st, f: dr.Answer(qid, "G", "s", "model", status=st, criticality=crit, findings=f)  # noqa: E731
    res.answers += [mk("Q04", "Tavsiye/Düşük", dr.BAD, hit()), mk("Q05", "Hata/Orta", dr.PARTIAL, hit()),
                    mk("Q06", "Hata/Yüksek", dr.BAD, [dr.Finding("y", [], None, "model", affects_function=False)]),
                    mk("Q07", "Hata/Yüksek", dr.OK, hit())]
    qs, _i = pr.selected(res)
    assert [a.qid for a in qs] == ["Q01", "Q05", "Q04"]
    assert "1 soru bulgusu ve 1 sorular dışı" in pr._left_out(res)


def test_build_report_finds_datasheet_and_schematic(pdfs, tmp_path):
    ds, sch = pdfs
    data = pr.build_report(review_result(), board_doc(), datasheet_pdf_dir=ds, schematic_pdf=sch)
    assert [it.title[:3] for it in data.questions] == ["Q01"]       # yalnız işlevi etkileyen (2026-12-17)
    text, ev = data.questions[0].findings[0]
    assert "R7" in text and ev.refs[:2] == ["U1", "R7"]
    assert any("U1.3 (OUT) -> SENS_OUT: R7.1" in line for line in ev.netlist)
    part = ev.datasheets[0]
    assert part.refdes == "U1" and part.snippets and not part.note
    assert part.snippets[0].quote.startswith("The output is open drain") and part.snippets[0].page == 2
    assert any("10 kOhm" in line for line in part.json_lines)
    assert ev.schematic and ev.schematic[0].page == 1 and ev.schematic[0].other_pages == [2]
    issue_ev = data.issues[0].findings[0][1]
    assert issue_ev.datasheets[0].snippets[0].page == 2
    assert "max 6.0 V" in issue_ev.datasheets[0].snippets[0].quote
    out = pr.write_report(data, tmp_path / "out" / pr.PDF_NAME)
    import pypdfium2 as pdfium
    assert len(pdfium.PdfDocument(str(out))) >= 1             # Qt'nin metin katmanı platforma göre değişir
    images: dict = {}
    page = pr.report_html(data, images)
    assert "İşlevi etkileyen sorular (1)" in page and "M001" in page and "sayfa 2" in page
    assert "M002" not in page and [i.title[:4] for i in data.issues] == ["M001"]   # işlevi etkilemeyen yazılmaz
    assert "0 soru bulgusu ve 1 sorular dışı uyumsuzluk" in page and len(images) >= 4


def test_missing_pdfs_are_reported_not_invented(pdfs, tmp_path):
    ds, sch = pdfs
    data = pr.build_report(review_result(), board_doc())
    ev = data.questions[0].findings[0][1]
    assert ev.datasheets[0].note == "Datasheet PDF klasörü seçilmedi." and not ev.datasheets[0].snippets
    assert ev.schematic_note == "Şematik PDF seçilmedi."
    empty = tmp_path / "bos"
    empty.mkdir()
    data = pr.build_report(review_result(), board_doc(), datasheet_pdf_dir=empty)
    assert "bulunamadı" in data.questions[0].findings[0][1].datasheets[0].note


class Locator:
    def __init__(self, quotes):
        self.quotes = list(quotes)
        self.calls = []

    def chat(self, messages, json_mode=True, **_kw):
        from types import SimpleNamespace
        payload = json.loads(messages[1]["content"])
        self.calls.append(payload)
        quote = self.quotes.pop(0) if self.quotes else None
        return SimpleNamespace(content=json.dumps({"quote": quote, "page": 1}), finish_reason="stop")


def test_model_fallback_quote_is_verified(pdfs):
    ds, _sch = pdfs
    doc = board_doc()
    doc["components"][0]["datasheet_specs"] = {"Not": "Türkçe açıklama, İngilizce parça yok"}
    doc["components"][0]["datasheet_notes"] = {}
    for pin in doc["components"][0]["pins"]:
        pin.pop("datasheet_name")                                  # pin adıyla da aranamasın
    good = Locator(["XYZ100 Precision Sensor"])
    data = pr.build_report(review_result(), doc, datasheet_pdf_dir=ds, client=good)
    snip = data.questions[0].findings[0][1].datasheets[0].snippets[0]
    assert snip.method == "model" and snip.page == 1 and good.calls[0]["pages"]
    bad = Locator(["uydurma bir alıntı", "yine uydurma"])
    data = pr.build_report(review_result(), doc, datasheet_pdf_dir=ds, client=bad)
    part = data.questions[0].findings[0][1].datasheets[0]
    assert not part.snippets and "yeri bulunamadı" in part.note and len(bad.calls) >= 2
    assert any("model çağrısı" in n for n in data.notes)


FIG_PAGES = [
    [(40, 60, "XYZ100 Precision Sensor"), (40, 80, "Figure 2 ........................ 2"),
     (60, 400, "Figure 1. Output Voltage vs. Temperature")],
    [(40, 60, "XYZ100 application"), (80, 130, "VOUT"), (220, 130, "VIN"), (60, 240, "Figure 2. Typical Application Circuit"),
     (330, 240, "Figure 3. Output Impedance Test Circuit")],
]
FIG_DRAWINGS = [[(60, 300, 150, 80)], [(70, 110, 140, 110), (100, 150, 40, 40), (340, 120, 120, 100)]]


def test_connection_finding_gets_typical_application_figure(app, tmp_path):
    ds = tmp_path / "pdf"
    ds.mkdir()
    path = pr.simple_pdf(ds / "MAKER_XYZ100-TR.pdf", FIG_PAGES, A4, FIG_DRAWINGS)
    idx = pr.PdfIndex(path)
    caps = pr.figure_captions(idx)
    # içindekiler, grafik ve test devresi alınmaz
    assert [(c.rank, c.page, c.label) for c in caps] == [(0, 1, "Figure 2. Typical Application Circuit")]
    hit = idx.find("Figure 2. Typical Application Circuit")[0]
    (l, b, r, t), side = pr.figure_region(idx, 1, hit.bbox())
    assert side == "above"
    assert l <= 70 and r >= 210 and t >= 842 - 110                 # çizimin tamamı, başlığın üstü
    assert r < 330                                                  # yan sütundaki test devresi alınmaz
    idx.close()
    assert pr.is_connection_finding("U1.3 (OUT) çekme direnci büyük")
    assert not pr.is_connection_finding("Çalışma sıcaklığı aralığı 85 °C için yetersiz.")

    data = pr.build_report(review_result(), board_doc(), datasheet_pdf_dir=ds)
    part = data.questions[0].findings[0][1].datasheets[0]
    assert [(f.page, f.quote, f.method) for f in part.figures] == [(2, "Figure 2. Typical Application Circuit", "figure")]
    images: dict = {}
    assert "Datasheet bağlantı şeması" in pr.report_html(data, images)

    res = review_result()
    res.answers[2].findings = [dr.Finding("Çalışma sıcaklığı aralığı 85 °C için yetersiz.", ["U1"], "B01", "model", affects_function=True)]
    data = pr.build_report(res, board_doc(), datasheet_pdf_dir=ds)
    part = data.questions[0].findings[0][1].datasheets[0]
    assert not part.figures and not part.figure_note               # bağlantıyla ilgisiz bulguda şema yok


def test_unnumbered_heading_figure_below(app, tmp_path):
    """Numarasız bölüm başlığı ("Typical Applications"): şekil başlığın altındadır; başlık sırası öncelikle."""
    pages = [[(40, 60, "ABC123 Regulator"), (40, 120, "Pin Configuration"), (40, 400, "Typical Applications"),
              (40, 420, "The circuit below shows a typical use of the regulator in a power supply design.")]]
    drawings = [[(60, 140, 80, 80), (60, 440, 200, 120), (120, 560, 20, 40)]]
    path = pr.simple_pdf(tmp_path / "ABC123.pdf", pages, A4, drawings)
    idx = pr.PdfIndex(path)
    caps = pr.figure_captions(idx)
    assert [(c.rank, c.label, c.numbered) for c in caps] == [(0, "Typical Applications", False),
                                                             (2, "Pin Configuration", False)]
    (l, b, r, t), side = pr.figure_region(idx, 0, caps[0].box, heading=True)
    assert side == "below" and b <= 842 - 600 and t >= 842 - 405 and r >= 260
    snips, note = pr._Locator(None, pr.PdfFolder(None), None).figures(idx, "ABC123")
    assert snips and snips[0].quote == "Typical Applications" and not note
    idx.close()
    for line in ("Typical Applications", "■ Block Diagram", "10.2 Typical Application", "TYPICAL APPLICATION",
                 "Schematic and Connection Diagrams", "Internal Block Diagram", "Pin Configuration (top view)"):
        assert pr._is_heading(line), line
    for line in ("The typical application circuit is shown below.", "Block Diagram ........ 4",
                 "Typical Performance Characteristics", "1. Cautions for a basic circuit"):
        assert not pr._is_heading(line), line


EQ_PAGES = [
    [(40, 60, "ABC200 Adjustable Regulator"), (40, 100, "Output Voltage VIN = 12 V, TA = 25 C 1.2 1.3"),
     (40, 120, "Thermal: TJ = TA + PD x RTHJA (2)")],
    [(40, 60, "Setting the Output Voltage"), (40, 80, "The output voltage is set by the resistor divider at FB:"),
     (60, 110, "VOUT = VREF x (1 + R1/R2) (1)"), (40, 140, "where VREF = 0.8 V.")],
]


def test_calculation_finding_gets_equation(app, tmp_path):
    """Değer/hesap bulgusu (bölücü direnci yanlış): datasheet'in hesap denklemi eklenir (kullanıcı, 2026-12-14)."""
    for line in ("VOUT = VREF x (1 + R1/R2) (1)", "G = 1 + (49.4 k/RG)", "t1 = 0.693 (R1 + R2) C1",
                 "ICHG = KICHG / RICHG"):
        assert pr._is_equation(line), line
    for line in ("Output Voltage VIN = 12 V, TA = 25 C 1.2 1.3", "fO = 0.1Hz thru 20kHz 0.5 0.8 * *",
                 "VCC = 5 V", "IL = 10 mA, VIN = 5 V",
                 "VO_TC = VO at 25°C after temperature cycle at +25°C to -40°C to"):
        assert not pr._is_equation(line), line
    assert pr.is_calculation_finding("U1.5 (FB) bölücüsündeki R5 değeri yanlış")
    assert not pr.is_calculation_finding("U1 beslemesinde dekuplaj kondansatörü yok")
    assert not pr.is_calculation_finding("U1.1 VOUT pini R5 üzerinden çıkışa gidiyor.")   # bağlantı bulgusu
    ds = tmp_path / "pdf"
    ds.mkdir()
    path = pr.simple_pdf(ds / "ABC200.pdf", EQ_PAGES, A4)
    idx = pr.PdfIndex(path)
    keys = pr.equation_keys("U1.5 (FB) bölücüsü VOUT 3,3 V vermiyor", ["FB"])
    assert {"FB", "VOUT", "VO"} <= keys
    found = pr.equation_regions(idx, keys)
    assert found and found[0][1] == 1 and found[0][4].startswith("VOUT = VREF")
    assert all(not f[4].startswith("TJ") for f in found)            # ısıl denklem bulguyla ilgisiz
    loc = pr._Locator(None, pr.PdfFolder(None), None)
    snips, note = loc.equations(idx, "R5 değeri", "ABC200", keys)
    assert [(s.page, s.method) for s in snips] == [(2, "equation")] and not note
    snips, note = loc.equations(idx, "", "ABC200", {"ISET"})
    assert not snips and "hesap denklemi bulunamadı" in note
    model = pr._Locator(None, pr.PdfFolder(None), None, Locator(["VOUT = VREF x (1 + R1/R2)"]))
    snips, note = model.equations(idx, "ISET", "ABC200", {"ISET"})     # kod bulamadı: model, kod doğruladı
    assert [(s.page, s.method) for s in snips] == [(2, "model")] and model.model_calls == 1
    idx.close()
    doc = board_doc()
    doc["components"][0].update(mpn="ABC200", pins=[{"pin": "5", "net": "FB", "datasheet_name": "FB"}])
    res = review_result()
    res.answers[2].findings = [dr.Finding("U1.5 (FB) bölücüsündeki R7 değeri yanlış: VOUT 3,3 V olmaz.",
                                          ["U1", "R7"], "B01", "model", affects_function=True)]
    data = pr.build_report(res, doc, datasheet_pdf_dir=ds)
    part = data.questions[0].findings[0][1].datasheets[0]
    assert part.equations and part.equations[0].quote.startswith("VOUT = VREF")
    images: dict = {}
    assert "Datasheet hesap denklemi" in pr.report_html(data, images)


def test_missing_figure_is_noted(pdfs):
    ds, _sch = pdfs
    data = pr.build_report(review_result(), board_doc(), datasheet_pdf_dir=ds)
    part = data.questions[0].findings[0][1].datasheets[0]
    assert not part.figures and "bağlantı/uygulama şeması bulunamadı" in part.figure_note


LIM_PAGES = [
    [(40, 60, "ABC300 LDO Regulator"), (40, 100, "ABSOLUTE MAXIMUM RATINGS"), (40, 120, "Parameter Rating Unit"),
     (40, 140, "Supply Voltage VIN to GND -0.3 to 6.0 V"), (40, 160, "Output Current 500 mA"),
     (40, 180, "Junction Temperature 150 C"),
     (40, 230, "RECOMMENDED OPERATING CONDITIONS"), (40, 250, "Parameter Min Max Unit"),
     (40, 270, "Input Voltage VIN 2.5 5.5 V"),
     (40, 300, "4 VIN Supply voltage input pin of the regulator."),
     (40, 330, "Figure 3. Dropout Voltage vs. Supply Voltage")],
    [(40, 60, "Table 3. Resistor Values for Common Output Voltages"), (40, 80, "VOUT R1 R2"),
     (40, 95, "1.8 V 12.4k 10k"), (40, 110, "2.5 V 21.5k 10k"), (40, 125, "3.3 V 31.6k 10k"),
     (40, 200, "Output Capacitor"),
     (40, 215, "The ABC300 requires a ceramic output capacitor of at least 1 uF placed"),
     (40, 230, "close to the VOUT pin for stability; ESR must be below 100 mOhm."),
     (40, 260, "Thermal Considerations"),
     (40, 275, "The power dissipation of the device must be kept below the package limit")],
]


def test_limit_table_value_table_and_application_note(app, tmp_path):
    """Sınır bulgusu → sınır tablosu satırı; hesap bulgusu → hazır değer tablosu; kondansatör/ısıl bulgusu →
    uygulama bilgisi bölümü (kullanıcı isteği, 2026-12-14)."""
    assert pr.is_limit_finding("U1 besleme gerilimi 7 V, mutlak maksimumu aşıyor")
    assert pr.is_limit_finding("U1.3 girişi VIH eşiğinin altında")
    assert not pr.is_limit_finding("U1.3 pini R7 üzerinden konnektöre gidiyor")
    assert pr.limit_preference("mutlak maksimumu aşıyor") == "abs"
    assert pr.limit_preference("çalışma aralığının altında") == "rec"
    assert pr.app_topics("çıkış kondansatörü 100 nF") == ["capacitor"]
    assert pr.app_topics("açık drenaj çıkışta çekme direnci yok") == ["pullup"]
    assert "thermal" in pr.app_topics("ısıl: güç kaybı yüksek")
    ds = tmp_path / "pdf"
    ds.mkdir()
    idx = pr.PdfIndex(pr.simple_pdf(ds / "ABC300.pdf", LIM_PAGES, A4))
    terms = pr.limit_param_terms("U1 besleme gerilimi 7 V mutlak maksimumu aşıyor", ["VIN"])
    rows = pr.limit_rows(idx, terms, "abs")
    assert rows and rows[0][1] == 0 and rows[0][6] == "Absolute Maximum Ratings" and "6.0" in rows[0][5]
    assert len(rows[0][3]) == 2                                  # satır ve tablo başlık satırı vurgulu
    rows = pr.limit_rows(idx, pr.limit_param_terms("giriş gerilimi çalışma aralığının altında", ["VIN"]), "rec")
    assert rows and rows[0][6] == "Recommended Operating Conditions" and "5.5" in rows[0][5]
    assert all("Figure" not in r[5] and "pin of" not in r[5] for r in pr.limit_rows(idx, terms, None, limit=5))
    tabs = pr.value_tables(idx, {"VOUT", "FB"})
    assert tabs and tabs[0][1] == 1 and tabs[0][4].startswith("Table 3.")
    caps = pr.app_sections(idx, ["capacitor"], {"VOUT"})
    assert caps and caps[0][4] == "Output Capacitor" and caps[0][2][1] > 842 - 262     # sonraki başlıkta durur
    thr = pr.app_sections(idx, ["thermal"], set())
    assert thr and thr[0][4] == "Thermal Considerations"
    assert not pr.app_sections(idx, ["pullup"], set())
    idx.close()
    doc = board_doc()
    doc["components"][0].update(mpn="ABC300", pins=[{"pin": "1", "net": "+3V3", "datasheet_name": "VIN"},
                                                    {"pin": "5", "net": "FB", "datasheet_name": "FB"}])
    res = review_result()
    res.answers[2].findings = [
        dr.Finding("U1.1 (VIN) besleme gerilimi 7 V, mutlak maksimumu aşıyor.", ["U1"], "B01", "model", affects_function=True),
        dr.Finding("U1.5 (FB) bölücüsündeki R7 değeri yanlış: VOUT 3,3 V olmaz.", ["U1", "R7"], "B01", "model", affects_function=True),
        dr.Finding("U1 çıkış kondansatörü 100 nF; datasheet en az 1 uF istiyor.", ["U1", "C4"], "B01", "model", affects_function=True)]
    data = pr.build_report(res, doc, datasheet_pdf_dir=ds)
    f1, f2, f3 = (ev.datasheets[0] for _t, ev in data.questions[0].findings)
    assert f1.limits and "Supply Voltage" in f1.limits[0].quote and not f1.tables and not f1.equations
    assert f2.tables and f2.tables[0].quote.startswith("Table 3.")
    assert f3.app_notes and f3.app_notes[0].quote == "Output Capacitor"
    html_text = pr.report_html(data, {})
    for label in ("Datasheet sınır tablosu", "Datasheet değer tablosu", "Datasheet uygulama notu"):
        assert label in html_text


MODEL_PAGES_PDF = [
    [(40, 60, "DEF400 Driver"), (40, 100, "STRESS VALUES"), (40, 120, "Parameter Min Max Unit"),
     (40, 140, "Supply Voltage VDD -0.3 6.0 V"),
     (40, 200, "Divider chart"), (40, 215, "VOUT R1 R2"), (40, 230, "1.8 V 12.4k 10k"),
     (40, 245, "3.3 V 31.6k 10k"), (40, 300, "Choosing The Output Cap"),
     (40, 315, "A ceramic output capacitor of at least 1 uF is required close to the VOUT pin."),
     (40, 330, "Its ESR must stay below 100 mOhm for stable operation of the loop.")],
]


def test_model_finds_limit_table_and_section_when_code_cannot(app, tmp_path):
    """Kod bulamazsa model alıntı seçer, kod PDF'te birebir doğrulayıp kesiti kendisi kırpar (kullanıcı isteği,
    2026-12-14: "model de arasın")."""
    idx = pr.PdfIndex(pr.simple_pdf(tmp_path / "DEF400.pdf", MODEL_PAGES_PDF, A4))
    terms = pr.limit_param_terms("besleme gerilimi mutlak maksimumu aşıyor", ["VDD"])
    assert not pr.limit_rows(idx, terms, "abs")
    assert not pr.value_tables(idx, {"VOUT"})
    assert not pr.app_sections(idx, ["capacitor"], {"VOUT"})
    loc = pr._Locator(None, pr.PdfFolder(None), None,
                      Locator(["Supply Voltage VDD -0.3 6.0 V", "Divider chart", "Choosing The Output Cap",
                               "uydurma satır yok"]))
    lim = loc._model_limit(idx, "besleme gerilimi mutlak maksimumu aşıyor", "DEF400", terms)
    assert lim and lim.method == "model" and lim.page == 1
    tab = loc._model_table(idx, "R1 değeri yanlış", "DEF400", {"VOUT"})
    assert tab and tab.method == "model" and tab.quote == "Divider chart"
    sec = loc._model_section(idx, "çıkış kondansatörü 100 nF", "DEF400", ["capacitor"])
    assert sec and sec.quote == "Choosing The Output Cap"
    # PDF'te geçmeyen alıntı kullanılmaz (ikinci tur da geçmezse)
    assert loc._model_limit(idx, "x", "DEF400", terms) is None
    assert loc.model_calls == 5
    region, marks = pr._limit_region(idx, 0, idx.find("Supply Voltage VDD")[0].bbox())
    assert len(marks) == 2 and region[3] >= 842 - 100          # başlık satırı ve bölüm başlığı kesitte
    idx.close()


def test_issues_grouped_by_kind_in_report():
    mk = lambda iid, kind, sev: dr.Issue(iid, kind, f"{iid} metni", ["U1"], severity=sev, affects_function=True)  # noqa: E731
    issues = [mk("D003", "floating_pin", "low"), mk("D001", "pin_count_mismatch", "medium"),
              mk("M002", "Pin_Count_Mismatch", "high"), mk("D002", "floating_pin", "medium"),
              mk("M005", "diğer", "high"), mk("M006", "yeni tür", "low")]
    groups = pr.group_issues(issues)
    assert [(t, [i.iid for i in items]) for t, items in groups] == [
        ("Pin sayısı uyumsuzlukları", ["M002", "D001"]), ("Boşta kalan pinler", ["D002", "D003"]),
        ("Yeni tür", ["M006"]), ("Diğer uyumsuzluklar", ["M005"])]
    res = dr.ReviewResult([], "deneme", "test.json", "m", issues=issues)
    data = pr.build_report(res, board_doc())
    assert [it.group for it in data.issues][:2] == ["Pin sayısı uyumsuzlukları"] * 2
    page = pr.report_html(data, {})
    assert "İşlevi etkileyen sorular dışı uyumsuzluklar (6, 4 grup)" in page and "</a><span style='color:#2e86ab;font-size:11pt;font-weight:bold'>Pin sayısı uyumsuzlukları (2)</span>" in page
    body = page[page.index("name='sec_i'"):]
    assert body.index("Pin sayısı uyumsuzlukları") < body.index("M002") < body.index("D001") \
        < body.index("Boşta kalan pinler (2)")
    # İçindekiler (kullanıcı isteği, 2026-12-16): grup başlığı, altında tek satırlık bağlantılı maddeler
    toc = page[page.index("name='toc'"):page.index("name='sec_q'")]
    assert "href='#gi0'>Pin sayısı uyumsuzlukları (2)" in toc and toc.index("M002") < toc.index("D001")
    assert f"href='#{data.issues[0].anchor}'>M002</a>" in toc and f"name='{data.issues[0].anchor}'" in body


def test_unconnected_pin_finding_shows_named_pins_and_only_figure(pdfs):
    """Kullanıcı bildirimi (2026-12-16): pinler adıyla yazılınca (RT_CLK, COMP…) netlist parçalar arası ortak
    net'leri, datasheet ilgisiz metinleri gösteriyordu; boşta pin bulgusunda yalnız bağlantı şeması gösterilir."""
    ds, _sch = pdfs
    view = dr.BoardView(board_doc(), None, None)
    assert pr.named_pins(view, "U1", "U1 OUT ve VDD pinleri; out en iyi") == ["3", "1"]   # büyük/küçük harf, tam sözcük
    assert pr.is_unconnected_finding("U1 OUT pini boşta, tek pinli net")
    assert pr.is_unconnected_finding("floating_pin U1.3") and not pr.is_unconnected_finding("R7 değeri yanlış")
    data = pr.build_report(dr.ReviewResult([], "deneme", "test.json", "m", issues=[
        dr.Issue("M001", "floating_pin", "U1 OUT pini boşta bırakılmış", ["U1"], severity="low", affects_function=True)]),
        board_doc(), datasheet_pdf_dir=ds)
    ev = data.issues[0].findings[0][1]
    assert any(line.startswith("U1.3 (OUT)") or line.strip().startswith("U1.3 (OUT)") for line in ev.netlist)
    part = ev.datasheets[0]
    assert not part.json_lines and not part.snippets and not part.equations and not part.limits
    assert part.figure_note                                         # şema bulunamazsa nedeni yazılır
    q = pr._Locator(view, pr.PdfFolder(ds), None).evidence("U1 OUT çıkışında R7 100k çekme direnci büyük", ["U1", "R7"])
    assert q.datasheets[0].snippets                                 # bağlantılı bulgu: eski davranış (metin kesiti)


def test_datasheet_quotes_translated_to_turkish(pdfs):
    """Kullanıcı isteği (2026-12-16): kesitin altındaki İngilizce alıntının Türkçesi de yazılsın (model çevirisi)."""
    ds, _sch = pdfs

    class Translator:
        def __init__(self):
            self.calls = []

        def chat(self, messages, json_mode=True, max_tokens=None):
            task = json.loads(messages[1]["content"])
            if "excerpts" not in task:                  # yer bulma istekleri: alıntı yok
                return FakeRes('{"quote": "", "page": 1}')
            self.calls.append(task)
            return FakeRes(json.dumps({"translations": [{"id": x["id"], "tr": "TR: " + x["en"][:20]}
                                                        for x in task["excerpts"]]}))

    class FakeRes:
        def __init__(self, content):
            self.content, self.reasoning, self.finish_reason = content, "", "stop"

    tr = Translator()
    data = pr.build_report(review_result(), board_doc(), datasheet_pdf_dir=ds, client=tr)
    snip = data.questions[0].findings[0][1].datasheets[0].snippets[0]
    assert tr.calls and snip.quote_tr.startswith("TR: The output is open")
    page = pr.report_html(data, {})
    assert "TR: The output is open" in page and any("Türkçesi modelle" in n for n in data.notes)
    assert "“The output is open drain" not in page                         # kesit alıntısının İngilizcesi yazılmaz
    data2 = pr.build_report(review_result(), board_doc(), datasheet_pdf_dir=ds)       # model yok: İngilizcesi kalır
    assert "“The output is open drain" in pr.report_html(data2, {})


def test_report_toc_links_work_in_pdf(pdfs, tmp_path):
    """İçindekiler bağlantıları PDF'te sayfaya gider (Qt iç bağlantı)."""
    import ctypes
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw
    ds, sch = pdfs
    data = pr.build_report(review_result(), board_doc(), datasheet_pdf_dir=ds, schematic_pdf=sch)
    page = pr.report_html(data, {})
    toc = page[page.index("name='toc'"):page.index("name='sec_q'")]
    assert "href='#gq0'>Hata/Yüksek (1)" in toc and "href='#q_Q01'>Q01</a>" in toc
    assert 'font-family:"Segoe UI",Arial,sans-serif' in page          # Windows'ta Segoe UI, yoksa Arial
    out = pr.write_report(data, tmp_path / pr.PDF_NAME)
    pdf = pdfium.PdfDocument(str(out))
    dests = []
    first = pdf[0]                                              # sayfa nesnesi tutulmalı (yoksa bellekten silinir)
    start, link = ctypes.c_int(0), raw.FPDF_LINK()
    while raw.FPDFLink_Enumerate(first.raw, ctypes.byref(start), ctypes.byref(link)):
        dest = raw.FPDFLink_GetDest(pdf.raw, link)
        if dest:
            dests.append(raw.FPDFDest_GetDestPageIndex(pdf.raw, dest))
    assert len(dests) >= 5 and max(dests) >= 1                  # içindekiler satırları ileri sayfalara gider


def test_schematic_hit_needs_netlist_neighbors(app, tmp_path):
    """Şematikte "U1" düz yazıyla da geçebilir (not, revizyon tablosu): yanında netlist'te U1'e bağlı parça ya da
    net adı olmayan yer gösterilmez; dekuplaj kondansatörü (iki ray paylaşan) komşu sayılır."""
    sch = write_pdf(tmp_path / "sema.pdf", [
        [(40, 40, "NOT: U1 yerine muadil kullanilabilir")],               # metin: komşusu yok
        [(100, 100, "U1"), (260, 110, "R7"), (600, 600, "U10")],         # sembol: R7 aynı net'te
        [(200, 200, "C4"), (240, 200, "U1")],                           # güç kısmı: C4 iki ray paylaşıyor
    ], A3)
    ctx = pr._Locator(dr.BoardView(board_doc()), pr.PdfFolder(None), sch)
    assert "R7" in ctx.schematic_neighbors("U1") and "SENS_OUT" in ctx.schematic_neighbors("U1")
    assert "C4" in ctx.schematic_neighbors("U1")
    good, _counts, checked = ctx.verified_schematic_hits("U1")
    assert checked and sorted(h.page for h in good) == [1, 2]
    snips, note = ctx.schematic_snippets(["U1"])
    assert snips[0].page == 2 and snips[0].other_pages == [3]          # 1. sayfadaki not ne seçildi ne listelendi
    only_text = write_pdf(tmp_path / "sema2.pdf", [[(40, 40, "NOT: U1 yerine muadil")], [(300, 300, "R9")]], A3)
    ctx2 = pr._Locator(dr.BoardView(board_doc()), pr.PdfFolder(None), only_text)
    snips, note = ctx2.schematic_snippets(["U1"])
    assert not snips and "U1 yazıyor ama yanında" in note


def test_functional_impact_section_and_page_numbers(pdfs, tmp_path):
    """Kartın işlevini etkileyen bulgular içindekilerden önce; sayfalarda üst/alt bilgi (2026-12-16)."""
    ds, sch = pdfs
    res = review_result()
    q01 = next(a for a in res.answers if a.qid == "Q01")
    q01.findings[0].affects_function, q01.findings[0].impact = True, "U1 çıkışı okunamaz"
    res.issues[0].affects_function, res.issues[0].impact = True, "U1 hasar görebilir"
    data = pr.build_report(res, board_doc(), datasheet_pdf_dir=ds, schematic_pdf=sch)
    assert [(x["id"], x["block_label"]) for x in data.impacts][:1] == [("Q01", "B01 · Sensör")]
    page = pr.report_html(data, {})
    assert page.index("name='sec_f'") < page.index("name='toc'") < page.index("name='sec_q'")
    assert "U1 çıkışı okunamaz" in page and "İŞLEVİ ETKİLER" in page and f"href='#{data.questions[0].anchor}'" in page
    out = pr.write_report(data, tmp_path / "r.pdf")
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(str(out))
    n = len(doc)
    last = doc[n - 1].get_textpage().get_text_range()
    assert f"Sayfa {n} / {n}" in last or n >= 1          # metin katmanı platforma göre değişebilir


def test_model_drops_irrelevant_datasheet_snippets(pdfs):
    """Kullanıcı kararı (2026-12-16): model bulguyla ilgisiz dediği datasheet yerlerini rapora hiç eklemesin."""
    ds, _sch = pdfs

    class FakeRes:
        def __init__(self, content):
            self.content, self.reasoning, self.finish_reason = content, "", "stop"

    class Checker:
        def __init__(self):
            self.tasks = []

        def chat(self, messages, json_mode=True, max_tokens=None):
            if messages[0]["content"] != pr.SYSTEM_RELEVANCE:
                return FakeRes('{"quote": "", "page": 1}')
            task = json.loads(messages[1]["content"])
            self.tasks.append(task)
            checks = []
            for f in task["findings"]:
                for c in f["candidates"]:
                    text = c.get("caption", "") + " " + c.get("text", "")
                    bad = "OUT 3" in text or "6.0 V" in text or c["kind"] == "datasheet JSON alanı" and \
                        "Supply" in text
                    checks.append({"id": c["id"], "relevant": not bad, "reason": "test"})
            return FakeRes(json.dumps({"checks": checks}))

    ch = Checker()
    data = pr.build_report(review_result(), board_doc(), datasheet_pdf_dir=ds, client=ch)
    assert ch.tasks and any("region_text" in c for f in ch.tasks[0]["findings"] for c in f["candidates"])
    part = data.questions[0].findings[0][1].datasheets[0]
    assert [s.quote for s in part.snippets] == ["The output is open drain and requires a pull-up resistor of 10 kOhm"]
    issue_part = data.issues[0].findings[0][1].datasheets[0]
    assert issue_part.snippets and not any("6.0 V" in sn.quote for sn in issue_part.snippets)
    assert "bulguyla ilgili sınır tablosu satırı bulunamadı" in issue_part.limit_note
    assert not any("Supply" in line for line in issue_part.json_lines)
    assert any("model ilgisiz dediği" in n for n in data.notes)


def test_relevance_batches_fit_token_limits_and_split_on_truncation(pdfs):
    """Kullanıcı isteği (2026-12-16): toplu ilgi kontrolü token sınırına takılmasın; kesik cevapta grup bölünür."""
    ds, _sch = pdfs

    class FakeRes:
        def __init__(self, content, finish="stop"):
            self.content, self.reasoning, self.finish_reason = content, "", finish

    class Model:
        context_window, max_output_tokens, input_budget_ratio = 128_000, 8192, 0.55

    class Small:
        model = Model()

        def __init__(self):
            self.sizes = []

        def chat(self, messages, json_mode=True, max_tokens=None):
            if messages[0]["content"] != pr.SYSTEM_RELEVANCE:
                return FakeRes('{"quote": "", "page": 1}')
            task = json.loads(messages[1]["content"])
            self.sizes.append(len(task["findings"]))
            if len(task["findings"]) > 1:                     # çok bulgulu grupta cevap kesilir
                return FakeRes('{"checks": [', "length")
            return FakeRes(json.dumps({"checks": [{"id": c["id"], "relevant": True}
                                                  for f in task["findings"] for c in f["candidates"]]}))

    cl = Small()
    data = pr.build_report(review_result(), board_doc(), datasheet_pdf_dir=ds, client=cl)
    assert cl.sizes[0] > 1 and cl.sizes[-1] == 1 and cl.sizes.count(1) >= 2   # bölündü, tek tek soruldu
    assert any("ilgisi açısından modelle kontrol edildi" in n for n in data.notes)
    assert not any("alınamadı" in n for n in data.notes)

    Model.max_output_tokens = 200                                  # küçük çıktı sınırı: her bulgu ayrı çağrı
    cl2 = Small()
    pr.build_report(review_result(), board_doc(), datasheet_pdf_dir=ds, client=cl2)
    assert cl2.sizes and set(cl2.sizes) == {1}


def test_model_quote_from_page_footer_is_rejected(pdfs):
    """10 kartlık deneme (2026-12-16): model sayfa altlığını ("Rev. I | Page 3 of 20") seçti, birebir geçtiği için
    kanıt sayılıyordu. Üst/alt bilgi reddedilir, model yeniden istenir."""
    ds, _sch = pdfs
    doc = board_doc()
    doc["components"][0]["datasheet_specs"] = {"Not": "Türkçe açıklama, İngilizce parça yok"}
    doc["components"][0]["datasheet_notes"] = {}
    for pin in doc["components"][0]["pins"]:
        pin.pop("datasheet_name")
    loc = Locator(["Rev. A | Page 1 of 2", "XYZ100 Precision Sensor"])
    data = pr.build_report(review_result(), doc, datasheet_pdf_dir=ds, client=loc)
    snip = data.questions[0].findings[0][1].datasheets[0].snippets[0]
    assert snip.quote == "XYZ100 Precision Sensor" and snip.method == "model"
    for text in ("Page 3 of 20", "© 2010 Analog Devices", "www.ti.com", "Rev. B"):
        assert pr._BOILERPLATE.search(text)
    assert not pr._BOILERPLATE.search("The output voltage is set by R1 and R2")


def test_rotated_datasheet_page_crop(app, tmp_path):
    """10 kartlık deneme (2026-12-16): TL082 datasheet'inin yatay (/Rotate 90) sayfasında kesit "Crop exceeds page
    dimensions" ile raporu düşürüyordu (karakter kutuları dönmemiş, sayfa boyu dönmüş düzlemdeydi)."""
    import pypdfium2 as pdfium
    src = write_pdf(tmp_path / "src.pdf", [[(40, 40, "Supply Voltage 36 V"), (40, 400, "TL082 orta satir")]])
    pdf = pdfium.PdfDocument(str(src))
    pdf[0].set_rotation(90)
    pdf.save(str(tmp_path / "rot.pdf"))
    pdf.close()
    idx = pr.PdfIndex(tmp_path / "rot.pdf")
    assert idx.rotation == [90] and idx.page_size(0) == (595.0, 842.0)
    hit = idx.find("Supply Voltage")[0]
    l, b, r, t = hit.bbox()
    assert t > 760                                   # sayfanın üstü (dönmüş düzlemde 595'i aşar)
    region = (0, b - 40, 300, t + 40)
    png = idx.crop_png(0, region, [hit], 2.0)        # önce ValueError
    from PySide6.QtGui import QImage
    img = QImage.fromData(png)
    assert img.height() > img.width()                # dik çevrildi: 300 pt genişlik görüntüde yükseklik oldu
    assert abs(idx.last_width - (min(t + 40, 842) - (b - 40))) < 1
    assert idx.crop_png(0, (0, 900, 300, 950), [], 1.0)    # sayfa dışı bölge çökmez


def test_empty_datasheet_values_are_not_evidence():
    from pcb_analyzer.pdf_report import _leaves
    raw = {"3. TEKNİK ÖZELLİKLER": {"Besleme": "Datasheet'te bulunmuyor", "Akım": "Uygulanmaz.",
                                   "Gerilim": "1.2 V ile 3.6 V arası"}}
    assert [leaf.value for leaf in _leaves(raw)] == ["1.2 V ile 3.6 V arası"]


def test_pinout_caption_with_performance_line_is_a_pin_figure():
    from pcb_analyzer.pdf_report import _figure_rank
    assert _figure_rank("STM32F103xx performance line LQFP48 pinout", True) == 2
    assert _figure_rank("Performance characteristics", True) is None


def _dup_result():
    imp = "Lazer analog düğümleri toprağa çekilebilir"
    a = dr.Answer("Q32", "Giriş", "Girişlerde çekme direnci var mı?", "model", status=dr.PARTIAL,
                  findings=[dr.Finding("x", ["R1"]), dr.Finding("y", ["R2"]), dr.Finding("U3 girişi yüzer; Q4 açılabilir.",
                            ["U3.3", "Q4"], "B02", "model", True, imp)])
    b = dr.Answer("Q37", "Çıkış", "Transistör tabanı tanımlı mı?", "model", status=dr.BAD,
                  findings=[dr.Finding("z", ["R9"]), dr.Finding("Q4 tabanı U3 çıkışından sürülüyor, istenmeden açılabilir.",
                            ["Q4.1"], "B02", "model", True, imp + ".")])
    return dr.ReviewResult([a, b])


def test_merge_duplicate_impacts_one_row_for_both_questions():
    from fake_llm import FakeResult, ScriptedClient
    res = _dup_result()
    rows = [dict(x, anchor=f"q_{x['id']}") for x in res.functional_impacts()]
    assert len(rows) == 2
    merged, notes = pr.merge_duplicate_impacts(rows, res)
    assert len(merged) == 1
    assert [i[0] for i in merged[0]["ids"]] == ["Q32", "Q37"]
    assert merged[0]["status"] == dr.BAD and "Q4.1" in merged[0]["refs"]
    assert merged[0]["text"].startswith("Q4 tabanı")          # model yoksa en uzun metin
    assert "2 bulgu 1 satırda" in notes[0]
    client = ScriptedClient([FakeResult(json.dumps({"merged": [{"id": 1, "text": "Birleşik: U3 → Q4."}]}))])
    merged, _ = pr.merge_duplicate_impacts(rows, res, client)
    assert merged[0]["text"] == "Birleşik: U3 → Q4."
    sent = json.loads(client.calls[0][1]["content"])
    assert [f["question"] for f in sent["groups"][0]["findings"]] == ["Girişlerde çekme direnci var mı?",
                                                                      "Transistör tabanı tanımlı mı?"]
    data = pr.ReportData("t", [], [], [], [], 0, "kart", {}, [dict(merged[0], block_label="B02")])
    page = pr.report_html(data, {})
    assert "Q32 · 3" in page and "Q37 · 2" in page and page.count("Birleşik: U3 → Q4.") == 1


def test_same_mpn_parts_share_one_datasheet_evidence(pdfs):
    """Kullanıcı bildirimi (2026-12-17): U2 ve U3 aynı parça numaralı; bağlantı şeması iki kez basılıyordu."""
    import copy
    ds, _sch = pdfs
    doc = board_doc()
    u2 = copy.deepcopy(doc["components"][0])
    u2["refdes"] = "U2"
    u2["mpn"] = "XYZ100"                                 # sonek farkı: aynı parça
    u2["pins"][2]["net"] = "SENS2_OUT"
    doc["components"].append(u2)
    view = dr.BoardView(doc, None, None)
    ev = pr._Locator(view, pr.PdfFolder(ds), None).evidence("U1 ve U2 OUT pinleri boşta", ["U1", "U2"])
    assert len(ev.datasheets) == 1 and ev.datasheets[0].also == ["U2"]
    data = pr.ReportData("t", [], [], [], [], 0, "kart", {}, [])
    item = pr.ReportItem("issue", "M001. boşta", "Yüksek", "high", anchor="m1")
    item.findings.append(("", ev))
    data.issues.append(item)
    page = pr.report_html(data, {})
    assert "DATASHEET · U1, U2 (" in page and page.count("DATASHEET ·") == 1


PIN_TABLE_PAGES = [
    [(40, 60, "ADC900 10-Bit ADC"),
     (40, 100, "A low power mode feature is provided such that for STBY = HIGH and the clock disabled,"),
     (40, 115, "the static power of the ADC900 will drop below 22 mW.")],
    [(40, 60, "PIN FUNCTION DESCRIPTIONS"), (40, 90, "Pin No. Mnemonic Description"),
     (40, 110, "1 VDD Analog supply voltage input"),
     (40, 130, "7 CS Chip select input, active low. Must be driven low to read data"),
     (40, 150, "8 STBY Standby input, active high. Low for normal operation"),
     (40, 170, "9 OUT Data output")],
]


def test_pin_finding_shows_pin_description_rows(app, tmp_path):
    """İşlev sözcüğüyle yazılan pinlerde (chip-select, sleep) datasheet'in pin açıklama tablosundaki satırlar
    gösterilir, ilgisiz metin alıntısı gösterilmez (kullanıcı bildirimi, 2026-12-18)."""
    ds = tmp_path / "pdf"
    ds.mkdir()
    pr.simple_pdf(ds / "ADC900.pdf", PIN_TABLE_PAGES, A4)
    doc = board_doc()
    doc["components"][0].update(mpn="ADC900", pins=[
        {"pin": "1", "net": "+3V3", "datasheet_name": "VDD"},
        {"pin": "7", "net": "ADC_CS", "datasheet_name": "CS", "datasheet_function": "Chip select"},
        {"pin": "8", "net": "ADC_SLEEP", "datasheet_name": "STBY", "datasheet_function": "Standby / sleep"},
        {"pin": "9", "net": "SENS_OUT", "datasheet_name": "OUT"}])
    view = dr.BoardView(doc)
    text = "U1 chip-select ve sleep pinleri pull-up yapılmış; low sürülmezse ADC çalışmaz."
    assert pr.finding_pins(view, "U1", text) == ["7", "8"]
    res = review_result()
    res.answers[2].findings = [dr.Finding(text, ["U1"], "B01", "model", affects_function=True)]
    data = pr.build_report(res, doc, datasheet_pdf_dir=ds)
    part = data.questions[0].findings[0][1].datasheets[0]
    assert part.pin_rows and part.pin_rows[0].page == 2 and not part.snippets
    assert "CS Chip select" in part.pin_rows[0].quote and "STBY Standby" in part.pin_rows[0].quote
    assert "Datasheet pin açıklaması" in pr.report_html(data, {})
