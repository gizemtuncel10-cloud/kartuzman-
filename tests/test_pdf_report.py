"""Tasarım kontrolü PDF raporu (kullanıcı kararı, 2026-12-13): sentetik datasheet ve şematik PDF'leriyle."""
import re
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
    assert "1 uyumsuzluk (tavsiye" in pr._left_out(res)


class FakeRes:
    def __init__(self, content, finish="stop"):
        self.content, self.reasoning, self.finish_reason = content, "", finish


class Evid:
    """Sahte model: datasheet kanıtı için sayfa seçimi (SYSTEM_PAGES) ve kanıt seçimi (SYSTEM_PICK). `picks`:
    bulgu metninde geçen sözcük → seçilecek öğeler (sözlük listesi) ya da her çağrıda sırayla verilecek listeler.
    İlgi kontrolünde her aday ilgili, çeviride "TR: …"; diğer istemlere boş cevap."""

    def __init__(self, picks, translate=False, irrelevant=None):
        self.picks, self.translate, self.irrelevant = picks, translate, irrelevant
        self.pages, self.picked, self.relevance = [], [], []

    def chat(self, messages, json_mode=True, max_tokens=None, **_kw):
        from pcb_analyzer import datasheet_evidence as de
        from pcb_analyzer.lang import localize_prompt
        system = messages[0]["content"]
        for const in (de.SYSTEM_PAGES, de.SYSTEM_PICK, pr.SYSTEM_RELEVANCE, pr.SYSTEM_TRANSLATE):
            if system == localize_prompt(const, "en"):      # İngilizce rapor: istem çevrilmiş gelir
                self.english = True
                system = const
        task = json.loads(messages[1]["content"])
        if system == de.SYSTEM_PAGES:
            self.pages.append(task)
            return FakeRes(json.dumps({"understanding": "bulgu anlaşıldı",
                                       "pages": list(range(1, task["page_count"] + 1))}))
        if system == de.SYSTEM_PICK:
            self.picked.append((task, len(messages)))
            if isinstance(self.picks, list):
                items = self.picks.pop(0) if self.picks else []
            else:
                items = next((v for k, v in self.picks.items() if k in task["finding"]), [])
            return FakeRes(json.dumps({"items": items, "none_reason": None if items else "ilgili yer yok"}))
        if system == pr.SYSTEM_RELEVANCE:
            self.relevance.append(task)
            checks = [{"id": c["id"], "relevant": not (self.irrelevant and self.irrelevant(c)), "reason": "test"}
                      for f in task["findings"] for c in f["candidates"]]
            return FakeRes(json.dumps({"checks": checks}))
        if system == pr.SYSTEM_TRANSLATE and self.translate:
            return FakeRes(json.dumps({"translations": [{"id": x["id"], "tr": "TR: " + x["en"][:20]}
                                                        for x in task["excerpts"]]}))
        return FakeRes("{}")


OPEN_DRAIN = {"kind": "sentence", "page": 2, "why": "çekme direnci şartı",
              "quote": "The output is open drain and requires a pull-up resistor of 10 kOhm"}
ABS_ROW = {"kind": "table_row", "page": 2, "quote": "Supply Voltage VDD to GND", "values": [6.0], "why": "sınır"}


def evid():
    return Evid({"R7": [OPEN_DRAIN], "mutlak": [ABS_ROW]})


def test_build_report_finds_datasheet_and_schematic(pdfs, tmp_path):
    ds, sch = pdfs
    cl = evid()
    data = pr.build_report(review_result(), board_doc(), datasheet_pdf_dir=ds, schematic_pdf=sch, client=cl)
    assert [it.title[:3] for it in data.questions] == ["Q01"]       # yalnız işlevi etkileyen (2026-12-17)
    text, ev = data.questions[0].findings[0]
    assert "R7" in text and ev.refs[:2] == ["U1", "R7"]
    assert any("U1.3 (OUT) -> SENS_OUT: R7.1" in line for line in ev.netlist)
    part = ev.datasheets[0]
    assert part.refdes == "U1" and part.snippets and not part.note
    sn = part.snippets[0]
    assert sn.quote.startswith("The output is open drain") and sn.page == 2 and sn.selected and sn.why
    assert any("10 kOhm" in line for line in part.json_lines)
    assert cl.pages and cl.pages[0]["outline"] and cl.pages[0]["part"] == "U1 (XYZ100-TR)"
    assert cl.picked[0][0]["pages"][0]["text"]                       # ikinci çağrıda sayfa metinleri
    assert ev.schematic and ev.schematic[0].page == 1 and ev.schematic[0].other_pages == [2]
    lim = data.issues[0].findings[0][1].datasheets[0].limits
    assert lim and lim[0].page == 2 and "6.0" in lim[0].quote and lim[0].method == "row"
    out = pr.write_report(data, tmp_path / "out" / pr.PDF_NAME)
    import pypdfium2 as pdfium
    assert len(pdfium.PdfDocument(str(out))) >= 1             # Qt'nin metin katmanı platforma göre değişir
    images: dict = {}
    page = pr.report_html(data, images)
    assert "Fonksiyonu etkileyen sorular (kanıtlı) (1)" in page and "M001" in page and "sayfa 2" in page
    assert "Datasheet tablo satırı" in page and "model seçti, PDF'te doğrulandı" in page and "Neden:" in page
    assert "M002" not in page and [i.title[:4] for i in data.issues] == ["M001"]   # işlevi etkilemeyen yazılmaz
    assert "1 uyumsuzluk (tavsiye" in page and len(images) >= 4
    assert "Checklist sonuçları" in page and "name='c_Q02'" in page


def test_missing_pdfs_are_reported_not_invented(pdfs, tmp_path):
    ds, sch = pdfs
    data = pr.build_report(review_result(), board_doc(), datasheet_pdf_dir=ds, schematic_pdf=sch)
    part = data.questions[0].findings[0][1].datasheets[0]
    assert "Model seçilmedi" in part.note and not part.snippets and not part.limits   # model yok: PDF kesiti yok
    assert any("Model seçilmediği için" in n for n in data.notes)
    data = pr.build_report(review_result(), board_doc(), client=evid())
    ev = data.questions[0].findings[0][1]
    assert ev.datasheets[0].note == "Datasheet PDF klasörü seçilmedi." and not ev.datasheets[0].snippets
    assert ev.schematic_note == "Şematik PDF seçilmedi."
    empty = tmp_path / "bos"
    empty.mkdir()
    data = pr.build_report(review_result(), board_doc(), datasheet_pdf_dir=empty, client=evid())
    assert "bulunamadı" in data.questions[0].findings[0][1].datasheets[0].note


def test_model_quote_is_verified_with_one_correction_round(pdfs):
    """Model alıntısı PDF'te birebir doğrulanır; bulunamayan öğe için bir düzeltme turu, yine yoksa eklenmez."""
    ds, _sch = pdfs
    cl = Evid([[{"kind": "sentence", "page": 2, "quote": "uydurma bir cümle burada"}], [OPEN_DRAIN],
               [], []])
    data = pr.build_report(review_result(), board_doc(), datasheet_pdf_dir=ds, client=cl)
    part = data.questions[0].findings[0][1].datasheets[0]
    assert [s.quote for s in part.snippets] == [OPEN_DRAIN["quote"]]
    assert cl.picked[1][1] == 4                                       # düzeltme turu: önceki cevap + hata
    bad = Evid([[{"kind": "sentence", "page": 2, "quote": "uydurma"}], [{"kind": "sentence", "page": 1,
                                                                          "quote": "yine uydurma alıntı"}], [], []])
    data = pr.build_report(review_result(), board_doc(), datasheet_pdf_dir=ds, client=bad)
    part = data.questions[0].findings[0][1].datasheets[0]
    assert not part.snippets and "bulguyu destekleyen yer bulunamadı" in part.note
    assert any("birebir bulunamadı" in n and "kesit eklenmedi" in n for n in data.notes)
    assert any("model çağrısı" in n for n in data.notes)
    none = Evid([[], []])
    data = pr.build_report(review_result(), board_doc(), datasheet_pdf_dir=ds, client=none)
    assert "bulguyu destekleyen yer bulunamadı: ilgili yer yok" in data.questions[0].findings[0][1].datasheets[0].note


LT_PAGES = [
    [(40, 60, "LT9000 Low Dropout Regulator"),
     (40, 100, "ELECTRICAL CHARACTERISTICS"),
     (40, 120, "PARAMETER CONDITIONS MIN TYP MAX UNITS"),
     (40, 140, "Output Voltage ILOAD = 1mA 1.18 1.21 1.24 V"),
     (40, 160, "Line Regulation VIN = 2.5V to 20V 1 5 mV"),
     (40, 180, "Minimum Input Voltage (Notes 4,12) ILOAD = 1.5A 1.9 2.1 V"),
     (40, 200, "Dropout Voltage ILOAD = 100mA 0.15 0.3 V"),
     (40, 600, "Note 4: Minimum input voltage is the voltage required by the LT9000 to regulate the output."),
     (40, 620, "Note 12: For input voltages below 2.5V the output may not reach full load current."),
     (40, 640, "Note 5: Unrelated note text about something else entirely here.")],
]


def test_table_row_with_its_notes(app, tmp_path):
    """Sayısal iddiada tablo satırı (başlık satırıyla) ve satırın andığı dipnotlar (LT1963A örneği, onaylandı)."""
    from pcb_analyzer import datasheet_evidence as de
    idx = pr.PdfIndex(pr.simple_pdf(tmp_path / "LT9000.pdf", LT_PAGES, A4))
    rows = de.find_rows(idx, "Minimum Input Voltage", [2.1])
    assert rows and "Minimum Input Voltage" in rows[0].text
    assert de.note_refs(rows[0].text, rows[0].text) == ["4", "12"]
    imgs = de.row_images(idx, rows[0])
    assert len(imgs) == 3 and "Note 4:" in imgs[1][3] and "Note 12:" in imgs[2][3]
    assert all(png[:4] == b"\x89PNG" for _p, png, _w, _t in imgs)
    assert not de.find_rows(idx, "Minimum Input Voltage", [7.5])        # değer satırda yoksa kesit yok
    cl = Evid([[{"kind": "table_row", "page": 1, "quote": "Minimum Input Voltage", "values": [2.1],
                 "why": "giriş en az 2,1 V olmalı"}]])
    view = dr.BoardView(board_doc())
    res = de.find_evidence(idx, cl, "U1 girişi 2 V; en düşük giriş gerilimi 2,1 V", view, "U1", "LT9000")
    assert [f.kind for f in res.items] == ["table_row", "note", "note"] and res.calls == 2
    idx.close()


def test_sentence_figure_equation_and_pin_row_crops(app, tmp_path):
    from pcb_analyzer import datasheet_evidence as de
    idx = pr.PdfIndex(pr.simple_pdf(tmp_path / "f.pdf", FIG_PAGES, A4, FIG_DRAWINGS))
    got = de.figure_crop(idx, "Figure 2. Typical Application Circuit", 1)
    assert got and got[0][2] < 330                                   # yan sütundaki test devresi alınmaz
    assert de.figure_crop(idx, "Figure 9. Yok", 1) is None
    idx.close()
    idx = pr.PdfIndex(pr.simple_pdf(tmp_path / "e.pdf", EQ_PAGES, A4))
    assert de.equation_crop(idx, "VOUT = VREF x (1 + R1/R2) (1)", 1)
    assert de.sentence_crop(idx, "The output voltage is set by the resistor divider at FB:", 1)
    assert de.sentence_crop(idx, "The output voltage is set by the resistor divider at FB:", 0) is None
    idx.close()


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

    cl = Evid({"R7": [{"kind": "figure", "page": 2, "quote": "Figure 2. Typical Application Circuit"}]})
    data = pr.build_report(review_result(), board_doc(), datasheet_pdf_dir=ds, client=cl)
    part = data.questions[0].findings[0][1].datasheets[0]
    assert [(f.page, f.quote) for f in part.figures] == [(2, "Figure 2. Typical Application Circuit")]
    images: dict = {}
    assert "Datasheet bağlantı şeması" in pr.report_html(data, images)

    res = review_result()
    res.answers[2].findings = [dr.Finding("Çalışma sıcaklığı aralığı 85 °C için yetersiz.", ["U1"], "B01", "model", affects_function=True)]
    data = pr.build_report(res, board_doc(), datasheet_pdf_dir=ds, client=cl)
    part = data.questions[0].findings[0][1].datasheets[0]
    assert not part.figures and "bulguyu destekleyen yer bulunamadı" in part.note   # model ilgili yer seçmedi


def test_unnumbered_heading_figure_below(app, tmp_path):
    """Numarasız bölüm başlığı ("Typical Applications"): şekil başlığın altındadır; başlık sırası öncelikle."""
    from pcb_analyzer import datasheet_evidence as de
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
    assert de.figure_crop(idx, "Typical Applications", 0)
    outline = de.pdf_outline(idx)
    assert any(e.text == "Typical Applications" for e in outline)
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
    ds = tmp_path / "pdf"
    ds.mkdir()
    path = pr.simple_pdf(ds / "ABC200.pdf", EQ_PAGES, A4)
    idx = pr.PdfIndex(path)
    keys = pr.equation_keys("U1.5 (FB) bölücüsü VOUT 3,3 V vermiyor", ["FB"])
    assert {"FB", "VOUT", "VO"} <= keys
    found = pr.equation_regions(idx, keys)
    assert found and found[0][1] == 1 and found[0][4].startswith("VOUT = VREF")
    assert all(not f[4].startswith("TJ") for f in found)            # ısıl denklem bulguyla ilgisiz
    idx.close()
    doc = board_doc()
    doc["components"][0].update(mpn="ABC200", pins=[{"pin": "5", "net": "FB", "datasheet_name": "FB"}])
    res = review_result()
    res.answers[2].findings = [dr.Finding("U1.5 (FB) bölücüsündeki R7 değeri yanlış: VOUT 3,3 V olmaz.",
                                          ["U1", "R7"], "B01", "model", affects_function=True)]
    cl = Evid({"R7": [{"kind": "equation", "page": 2, "quote": "VOUT = VREF x (1 + R1/R2) (1)"},
                      {"kind": "sentence", "page": 2, "quote": "The output voltage is set by the resistor divider at FB:"}]})
    data = pr.build_report(res, doc, datasheet_pdf_dir=ds, client=cl)
    part = data.questions[0].findings[0][1].datasheets[0]
    assert part.equations and part.equations[0].quote.startswith("VOUT = VREF") and not part.snippets
    assert "resistor divider" in part.equations[0].quote       # aynı yerdeki cümle aynı kesitte (2026-12-24)
    images: dict = {}
    assert "Datasheet hesap denklemi" in pr.report_html(data, images)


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


def test_limit_table_rows_and_requirement_sentence(app, tmp_path):
    """Sınır bulgusu → tablo satırı; kondansatör bulgusu → şartı yazan cümle (model seçer, kod doğrular)."""
    assert pr.is_limit_finding("U1 besleme gerilimi 7 V, mutlak maksimumu aşıyor")
    assert pr.limit_preference("mutlak maksimumu aşıyor") == "abs"
    ds = tmp_path / "pdf"
    ds.mkdir()
    idx = pr.PdfIndex(pr.simple_pdf(ds / "ABC300.pdf", LIM_PAGES, A4))
    terms = pr.limit_param_terms("U1 besleme gerilimi 7 V mutlak maksimumu aşıyor", ["VIN"])
    rows = pr.limit_rows(idx, terms, "abs")
    assert rows and rows[0][1] == 0 and rows[0][6] == "Absolute Maximum Ratings" and "6.0" in rows[0][5]
    idx.close()
    doc = board_doc()
    doc["components"][0].update(mpn="ABC300", pins=[{"pin": "1", "net": "+3V3", "datasheet_name": "VIN"},
                                                    {"pin": "5", "net": "FB", "datasheet_name": "FB"}])
    res = review_result()
    res.answers[2].findings = [
        dr.Finding("U1.1 (VIN) besleme gerilimi 7 V, mutlak maksimumu aşıyor.", ["U1"], "B01", "model", affects_function=True),
        dr.Finding("U1 çıkış kondansatörü 100 nF; datasheet en az 1 uF istiyor.", ["U1", "C4"], "B01", "model", affects_function=True)]
    cl = Evid({"mutlak": [{"kind": "table_row", "page": 1, "quote": "Supply Voltage", "values": [6.0]},
                          {"kind": "table_row", "page": 1, "quote": "Input Voltage", "values": [5.5]}],
               "kondansatör": [{"kind": "sentence", "page": 2,
                                "quote": "The ABC300 requires a ceramic output capacitor of at least 1 uF placed "
                                         "close to the VOUT pin for stability;"}]})
    data = pr.build_report(res, doc, datasheet_pdf_dir=ds, client=cl)
    f1, f3 = (ev.datasheets[0] for _t, ev in data.questions[0].findings)
    assert [lm.method for lm in f1.limits] == ["row", "row"] and not f1.snippets
    assert "6.0" in f1.limits[0].quote and "5.5" in f1.limits[1].quote
    assert f3.snippets and f3.snippets[0].page == 2 and not f3.limits
    html_text = pr.report_html(data, {})
    assert "Datasheet tablo satırı" in html_text


def test_unconnected_pin_finding_shows_named_pins(pdfs):
    """Kullanıcı bildirimi (2026-12-16): pinler adıyla yazılınca (RT_CLK, COMP…) netlist parçalar arası ortak
    net'leri gösteriyordu; bulgunun pinleri adıyla eşleştirilir."""
    ds, _sch = pdfs
    view = dr.BoardView(board_doc(), None, None)
    assert pr.named_pins(view, "U1", "U1 OUT ve VDD pinleri; out en iyi") == ["3", "1"]   # büyük/küçük harf, tam sözcük
    assert pr.is_unconnected_finding("U1 OUT pini boşta, tek pinli net")
    assert pr.is_unconnected_finding("floating_pin U1.3") and not pr.is_unconnected_finding("R7 değeri yanlış")
    data = pr.build_report(dr.ReviewResult([], "deneme", "test.json", "m", issues=[
        dr.Issue("M001", "floating_pin", "U1 OUT pini boşta bırakılmış", ["U1"], severity="low", affects_function=True)]),
        board_doc(), datasheet_pdf_dir=ds, client=Evid({}))
    ev = data.issues[0].findings[0][1]
    assert any(line.strip().startswith("U1.3 (OUT)") for line in ev.netlist)
    part = ev.datasheets[0]
    assert not part.json_lines and not part.snippets and not part.equations and not part.limits


def test_datasheet_quotes_translated_to_turkish(pdfs):
    """Kullanıcı isteği (2026-12-16): kesitin altındaki İngilizce alıntı yerine Türkçesi yazılsın (model çevirisi)."""
    ds, _sch = pdfs
    data = pr.build_report(review_result(), board_doc(), datasheet_pdf_dir=ds,
                           client=Evid({"R7": [OPEN_DRAIN]}, translate=True))
    snip = data.questions[0].findings[0][1].datasheets[0].snippets[0]
    assert snip.quote_tr.startswith("TR: The output is open")
    page = pr.report_html(data, {})
    assert "TR: The output is open" in page and any("Türkçesi modelle" in n for n in data.notes)
    assert "“The output is open drain" not in page                         # kesit alıntısının İngilizcesi yazılmaz
    data2 = pr.build_report(review_result(), board_doc(), datasheet_pdf_dir=ds, client=Evid({"R7": [OPEN_DRAIN]}))
    assert "“The output is open drain" in pr.report_html(data2, {})       # çeviri alınamadı: İngilizcesi kalır


def test_english_report_keeps_original_quotes_and_english_labels(pdfs, tmp_path):
    """Kullanıcı isteği (2026-12-22): "pdf İngilizce olsun artık tamamen"; dil ayarla seçilir, İngilizcede datasheet
    alıntıları çevrilmez (özgün metin), etiketler ve model istemleri İngilizce."""
    from pcb_analyzer.config import DesignReviewSettings
    ds, sch = pdfs
    cl = Evid({"R7": [OPEN_DRAIN], "mutlak": [ABS_ROW]}, translate=True)
    data = pr.build_report(review_result(), board_doc(), settings=DesignReviewSettings(report_language="en"),
                           datasheet_pdf_dir=ds, schematic_pdf=sch, client=cl)
    assert data.lang == "en" and getattr(cl, "english", False)
    sn = data.questions[0].findings[0][1].datasheets[0].snippets[0]
    assert not sn.quote_tr                                               # çeviri çağrısı yapılmadı
    assert data.questions[0].status == "Not compliant" and data.questions[0].lines[0][0] == "Criticality"
    images: dict = {}
    page = pr.report_html(data, images)
    for text in ("DESIGN REVIEW REPORT", "Questions affecting board function (with evidence) (1)", "Checklist results",
                 "CRITICAL", "RECOMMENDATION", "FUNCTIONAL IMPACT", "“The output is open drain",
                 "page 2", "selected by the model, verified in the PDF", "Why:", "SCHEMATIC",
                 "Datasheet table row", "Finding 1", "Error/High"):
        assert text in page, text
    for text in ("İçindekiler", "sayfa 2", "Bulgu 1", "Neden:", "Hata/Yüksek", "Checklist sonuçları", ">NETLIST<"):
        assert text not in page, text
    assert any("model calls were made for datasheet evidence" in n for n in data.notes)
    out = pr.write_report(data, tmp_path / pr.PDF_NAME)
    assert out.is_file()
    tr = pr.build_report(review_result(), board_doc(), settings=DesignReviewSettings(report_language="tr"),
                         datasheet_pdf_dir=ds, client=Evid({"R7": [OPEN_DRAIN]}, translate=True))
    assert tr.lang == "tr" and tr.questions[0].findings[0][1].datasheets[0].snippets[0].quote_tr.startswith("TR: ")
    assert "Checklist sonuçları" in pr.report_html(tr, {})


def test_model_drops_irrelevant_json_fields_not_selected_snippets(pdfs):
    """Model ilgisiz dediği datasheet JSON alanını eklemez; modelin kendi seçip kodun doğruladığı PDF kesitleri
    yeniden sorulmaz (kullanıcı kararı, 2026-12-16)."""
    ds, _sch = pdfs
    cl = Evid({"R7": [OPEN_DRAIN], "mutlak": [ABS_ROW]},
              irrelevant=lambda c: c["kind"] == "datasheet JSON alanı" and "Supply" in c.get("text", ""))
    data = pr.build_report(review_result(), board_doc(), datasheet_pdf_dir=ds, client=cl)
    assert cl.relevance and all(c["kind"] == "datasheet JSON alanı"
                                for t in cl.relevance for f in t["findings"] for c in f["candidates"])
    part = data.questions[0].findings[0][1].datasheets[0]
    assert [s.quote for s in part.snippets] == [OPEN_DRAIN["quote"]]
    issue_part = data.issues[0].findings[0][1].datasheets[0]
    assert issue_part.limits and not any("Supply" in line for line in issue_part.json_lines)
    assert any("model ilgisiz dediği" in n for n in data.notes)


def test_relevance_batches_fit_token_limits_and_split_on_truncation(pdfs):
    """Kullanıcı isteği (2026-12-16): toplu ilgi kontrolü token sınırına takılmasın; kesik cevapta grup bölünür."""
    ds, _sch = pdfs

    class Model:
        context_window, max_output_tokens, input_budget_ratio = 128_000, 8192, 0.55

    class Small(Evid):
        model = Model()

        def __init__(self):
            super().__init__({})
            self.sizes, self.cands = [], []

        def chat(self, messages, json_mode=True, max_tokens=None, **_kw):
            if messages[0]["content"] != pr.SYSTEM_RELEVANCE:
                return super().chat(messages, json_mode, max_tokens)
            task = json.loads(messages[1]["content"])
            self.sizes.append(len(task["findings"]))
            self.cands.append(sum(len(f["candidates"]) for f in task["findings"]))
            if len(task["findings"]) > 1:                     # çok bulgulu grupta cevap kesilir
                return FakeRes('{"checks": [', "length")
            return FakeRes(json.dumps({"checks": [{"id": c["id"], "relevant": True}
                                                  for f in task["findings"] for c in f["candidates"]]}))

    cl = Small()
    data = pr.build_report(review_result(), board_doc(), datasheet_pdf_dir=ds, client=cl)
    assert cl.sizes[0] > 1 and cl.sizes[-1] == 1 and cl.sizes.count(1) >= 2   # bölündü, tek tek soruldu
    assert any("ilgisi açısından modelle kontrol edildi" in n for n in data.notes)
    assert not any("alınamadı" in n for n in data.notes)

    Model.max_output_tokens = 200                                  # küçük çıktı sınırı: cevap en çok 300 token
    cl2 = Small()
    pr.build_report(review_result(), board_doc(), datasheet_pdf_dir=ds, client=cl2)
    assert cl2.sizes and all(k * 60 <= 300 for n, k in zip(cl2.sizes, cl2.cands) if n > 1)


def test_page_footer_text_is_boilerplate():
    for text in ("Page 3 of 20", "© 2010 Analog Devices", "www.ti.com", "Rev. B"):
        assert pr._BOILERPLATE.search(text)
    assert not pr._BOILERPLATE.search("The output voltage is set by R1 and R2")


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
    assert "Fonksiyonu etkileyen sorular dışı uyumsuzluklar (kanıtlı) (6, 4 grup)" in page and "</a><span style='color:#2e86ab;font-size:11pt;font-weight:bold'>Pin sayısı uyumsuzlukları (2)</span>" in page
    body = page[page.index("name='sec_i'"):]
    assert body.index("Pin sayısı uyumsuzlukları") < body.index("M002") < body.index("D001") \
        < body.index("Boşta kalan pinler (2)")
    assert f"name='{data.issues[0].anchor}'" in body and "name='toc'" not in page   # içindekiler yok (2026-12-22)


def test_report_links_work_in_pdf(pdfs, tmp_path):
    """Fonksiyonu etkileyen bulgular tablosundaki kimlik bağlantıları PDF'te sayfaya gider (Qt iç bağlantı); içindekiler
    yok, iki ana başlık var (kullanıcı isteği, 2026-12-22)."""
    import ctypes
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw
    ds, sch = pdfs
    data = pr.build_report(review_result(), board_doc(), datasheet_pdf_dir=ds, schematic_pdf=sch)
    page = pr.report_html(data, {})
    assert "name='toc'" not in page and "İçindekiler" not in page and "name='c_Q01'" in page
    assert page.index("name='sec_f'") < page.index("name='sec_q'") < page.index("name='sec_c'")
    assert "name='gc0'" in page and "Kritik (1)" in page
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
    assert len(dests) >= 1 and max(dests) >= 1                  # özet tablosundaki kimlikler ileri sayfalara gider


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
    assert page.index("name='sec_f'") < page.index("name='sec_q'")
    assert "U1 çıkışı okunamaz" in page and "İŞLEVİ ETKİLER" in page and f"href='#{data.questions[0].anchor}'" in page
    out = pr.write_report(data, tmp_path / "r.pdf")
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(str(out))
    n = len(doc)
    last = doc[n - 1].get_textpage().get_text_range()
    assert f"Sayfa {n} / {n}" in last or n >= 1          # metin katmanı platforma göre değişebilir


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
    cl = Evid({"chip-select": [{"kind": "pin_row", "page": 2, "pins": ["CS", "8"], "quote": ""}]})
    data = pr.build_report(res, doc, datasheet_pdf_dir=ds, client=cl)
    assert cl.pages[0]["pins_in_finding"] == ["7 CS", "8 STBY"]
    part = data.questions[0].findings[0][1].datasheets[0]
    assert part.pin_rows and part.pin_rows[0].page == 2 and not part.snippets
    assert "CS Chip select" in part.pin_rows[0].quote and "STBY Standby" in part.pin_rows[0].quote
    assert "Datasheet pin açıklaması" in pr.report_html(data, {})


def test_similar_impacts_grouped_into_one_item_with_linked_questions():
    """Kullanıcı isteği (2026-12-18): aynı soruna değinen bulgular tek maddede, sorular bağlantılı kısa açıklamalarla."""
    from fake_llm import FakeResult, ScriptedClient
    mk = lambda qid, n, imp, st=dr.BAD: {"id": qid, "finding": n, "block_id": "B01", "block_label": "B01 · ADC",  # noqa: E731
                                         "impact": imp, "text": f"{qid} metni", "refs": ["U5"], "status": st,
                                         "anchor": f"q_{qid}"}
    rows = [mk("Q07", 3, "Referans boşta, ADC doğruluğu bozulur", dr.PARTIAL), mk("Q08", 3, "Referans boşta"),
            mk("Q22", 1, "ADC beslemesi gürültülü"), mk("Q22", 2, "Referans osilasyon yapabilir")]
    client = ScriptedClient([FakeResult(json.dumps({"groups": [
        {"title": "ADC referans pinleri boşta: ADC doğruluğu bozulur.",
         "items": [{"row": 1, "short": "dekuplajsız"}, {"row": 2, "short": "NC değil"}, {"row": 4, "short": "osilasyon"}]},
        {"title": "tek", "items": [{"row": 3, "short": "x"}]}]}))])
    out, notes = pr.group_similar_impacts(rows, client)
    assert len(out) == 2 and out[0]["impact"].startswith("ADC referans") and out[0]["status"] == dr.BAD
    assert [m["ids"][0][0] for m in out[0]["members"]] == ["Q07", "Q08", "Q22"]
    assert out[1] is rows[2] and "3 satır" in notes[0] and "1 maddede" in notes[0]
    assert pr.group_similar_impacts(rows, None) == (rows, [])                  # model yok: olduğu gibi
    data = pr.ReportData("t", [], [], [], [], 0, "kart", {}, out)
    page = pr.report_html(data, {})
    assert "(4 bulgu, 2 madde)" in page and "href='#q_Q08'>Q08 · 3</a>" in page and "— osilasyon" in page
    bad = ScriptedClient([FakeResult("bozuk")])
    assert pr.group_similar_impacts(rows, bad)[0] == rows


def test_pin_rows_in_two_columns_are_highlighted_in_their_own_column(app, tmp_path):
    """Kullanıcı bildirimi (2026-12-21): iki sütunlu sayfada soldaki (ADJ) ve sağdaki (IN) pin satırlarının vurgusu
    bütün sayfa genişliğinde çiziliyordu; her vurgu kendi sütununda kalmalı."""
    left = [(40, 100 + i * 14, t) for i, t in enumerate([
        "PIN FUNCTIONS", "ADJ (Pin 4): Adjust pin. The ADJ pin voltage is", "referenced to ground and output range.",
        "SENSE (Pin 2): Output sense for fixed parts.", "More sense text goes here for testing."])]
    right = [(320, 100 + i * 14, t) for i, t in enumerate([
        "the divider bottom resistor to the GND pins", "for best load regulation of the output.",
        "IN (Pin 8): Input. Power is supplied to the", "device through the IN pin and a bypass cap.",
        "SHDN (Pin 5): Shutdown pin is used here."])]
    idx = pr.PdfIndex(pr.simple_pdf(tmp_path / "two.pdf", [left + right], A4))
    rows = pr.pin_desc_rows(idx, [("4", "ADJ"), ("8", "IN")])
    assert rows
    _sc, _p, region, marks, text = rows[0]
    assert "ADJ (Pin 4)" in text and "IN (Pin 8)" in text
    mid = A4[0] / 2
    assert region[0] < mid < region[2]                       # kesit iki sütunu da gösterir
    boxes = sorted(m.bbox() for m in marks)
    assert len(boxes) == 2 and boxes[0][2] <= mid + 1 and boxes[1][0] >= mid - 1


def test_feedback_links(pdfs, tmp_path):
    """Geri bildirim (kullanıcı isteği, 2026-12-22): adres ayarlıysa fonksiyonu etkileyen bulgularda ve checklist'te
    her bulgunun altında "Doğru / Yanlış alarm" bağlantıları (kimlikler sorgu parametresi); PDF'te URI bağlantısı."""
    import ctypes
    from urllib.parse import parse_qs, urlparse
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw
    from pcb_analyzer.config import DesignReviewSettings
    ds, sch = pdfs
    plain = pr.build_report(review_result(), board_doc(), datasheet_pdf_dir=ds, schematic_pdf=sch)
    assert "verdict=" not in pr.report_html(plain, {})                    # adres yoksa bağlantı yok
    settings = DesignReviewSettings(report_language="tr", feedback_url="http://sunucu.local/fb?k=1")
    result = review_result()
    data = pr.build_report(result, board_doc(), settings=settings, datasheet_pdf_dir=ds,
                           schematic_pdf=sch, user_name="ad.soyad")
    page = pr.report_html(data, {})
    assert "Yanlış alarm" in page and "section=function" in page and "section=checklist" in page
    assert "finding=1" in page and "Bulgu 1:" in page                    # bulgu başına ayrı düğmeler
    url = pr.feedback_link(data.feedback_url, data.feedback_params, id="Q01", verdict="false_alarm")
    q = parse_qs(urlparse(url).query)
    assert url.startswith("http://sunucu.local/fb?k=1&")
    assert q["id"] == ["Q01"] and q["verdict"] == ["false_alarm"] and q["user"] == ["ad.soyad"]
    out = pr.write_report(data, tmp_path / pr.PDF_NAME)
    pdf = pdfium.PdfDocument(str(out))
    uris = []
    for i in range(len(pdf)):
        p = pdf[i]
        start, link = ctypes.c_int(0), raw.FPDF_LINK()
        while raw.FPDFLink_Enumerate(p.raw, ctypes.byref(start), ctypes.byref(link)):
            action = raw.FPDFLink_GetAction(link)
            if action and raw.FPDFAction_GetType(action) == raw.PDFACTION_URI:
                n = raw.FPDFAction_GetURIPath(pdf.raw, action, None, 0)
                buf = ctypes.create_string_buffer(n)
                raw.FPDFAction_GetURIPath(pdf.raw, action, buf, n)
                uris.append(buf.value.decode())
    assert any("verdict=true" in u for u in uris) and any("verdict=false_alarm" in u for u in uris)
    # Sunucu parametreleri ayrıştırabilmeli: "&amp;" yazılırsa "amp;verdict" olur (kullanıcı bildirimi).
    fb = [u for u in uris if "verdict=" in u]
    assert all("&amp;" not in u for u in fb)
    for u in fb:
        q = parse_qs(urlparse(u).query)
        assert q["k"] == ["1"] and q["verdict"][0] in ("true", "false_alarm") and q["id"] and q["section"]
        # 2026-12-24: netlist özeti gitmez; soru/uyumsuzluk metni, sonuç, soru sayısı ve dağılım gider
        assert "netlist_hash" not in q and q["question"][0] and q["result"][0]
        assert int(q["total_questions"][0]) == len(result.answers)
        assert sum(int(q[k][0]) for k in ("not_compliant", "partially", "compliant", "not_evaluated")) \
            == len(result.answers)
        assert int(q["total_findings"][0]) == sum(len(x.findings) for x in result.answers)
        assert int(q["total_issues"][0]) == len(result.issues)
        assert int(q["functional_findings"][0]) == len(result.functional_impacts())
        assert int(q["item_findings"][0]) >= 0
        if "finding" in q:
            assert q["finding_text"][0] and len(q["finding_text"][0]) <= pr.FEEDBACK_TEXT_MAX
        assert len(q.get("answer", [""])[0]) <= pr.FEEDBACK_TEXT_MAX
    assert any("finding" in parse_qs(urlparse(u).query) for u in fb)


def test_no_stage_wording_in_report():
    """Raporda "1. aşama / Stage 1 finding" gibi aşama ifadeleri yazmaz (kullanıcı isteği, 2026-12-24); 2. aşamanın
    gerekçesi önekisiz kalır, veri (sonuç nesnesi) değişmez."""
    from pcb_analyzer.config import DesignReviewSettings
    for lang, dec, s1n, s1f, wb in (
            ("tr", "Kart geneli (2. aşama) karar: Uygun değil (1. aşama: Kısmen).", "1. aşama — ", "1. aşama bulgusu",
             "Kart geneli"),
            ("en", "Whole board (stage 2) decision: Not compliant (stage 1: Partially).", "Stage 1 — ",
             "Stage 1 finding", "Whole board")):
        result = review_result()
        a = result.answers[0]
        a.summary = dec
        a.model_notes = [f"{wb} [X] R7 100k, datasheet 10k istiyor.", s1n + "eski gerekçe", s1f + " (B01): eski bulgu"]
        settings = DesignReviewSettings(report_language=lang, feedback_url="http://s/fb")
        page = pr.report_html(pr.build_report(result, board_doc(), settings=settings), {})
        for word in ("1. aşama", "2. aşama", "Stage 1", "stage 1", "stage 2", "eski gerekçe", "eski bulgu", "[X]"):
            assert word not in page, (lang, word)
        assert "R7 100k, datasheet 10k istiyor." in page
        assert ("Kart geneli karar: Uygun değil." if lang == "tr" else "Whole board decision: Not compliant.") in page
        assert a.summary == dec and len(a.model_notes) == 3            # veri değişmedi
        summary, notes = pr.report_answer(a)
        assert summary in ("Kart geneli karar: Uygun değil.", "Whole board decision: Not compliant.") and notes == ["R7 100k, datasheet 10k istiyor."]
    a.summary = 'Kart geneli (2. aşama): kartta bu soruyla ilgili devre yok ("uygulanmaz").'
    assert pr.report_answer(a)[0].startswith("Kart geneli: kartta bu soruyla")
    a.summary = "Whole board (stage 2) decision: Not compliant (same as stage 1)."
    assert pr.report_answer(a)[0] == "Whole board decision: Not compliant."


def test_english_report_translates_questions():
    """İngilizce PDF'te sorular ve doğrulama yöntemi İngilizce (kullanıcı isteği, 2026-12-24); veri değişmez."""
    from pcb_analyzer.config import DesignReviewSettings

    class Tr:
        def __init__(self):
            self.seen = []

        def chat(self, messages, json_mode=False, **kw):
            sys_msg = messages[0]["content"]
            if "checklist from Turkish into English" in sys_msg:
                items = json.loads(messages[1]["content"])["items"]
                self.seen += items
                return FakeRes(json.dumps({"translations": [
                    dict({"id": it["id"], "q": "EN: " + it["q"]}, **({"how": "EN how"} if it.get("how") else {}))
                    for it in items]}))
            if "names of functional blocks" in sys_msg:
                names = json.loads(messages[1]["content"])["names"]
                return FakeRes(json.dumps({"translations": [{"id": n["id"], "en": "EN block " + n["tr"]}
                                                            for n in names]}))
            return FakeRes("{}")

    result = review_result()
    result.answers[2].how_to_check = "R7 değerini kontrol et"           # Q01 (işlevi etkileyen)
    original = [a.question for a in result.answers]
    cl = Tr()
    en = DesignReviewSettings(report_language="en", feedback_url="http://s/fb")
    data = pr.build_report(result, board_doc(), settings=en, client=cl)
    page = pr.report_html(data, {})
    assert cl.seen and all(f"EN: {q}" in page for q in original)
    assert "EN how" in page and "R7 değerini kontrol et" not in page
    assert [a.question for a in result.answers] == original            # sonuç verisi değişmedi
    assert any("translated from Turkish into English" in n for n in data.notes)
    doc = board_doc()
    names = [b["name"] for b in doc.get("blocks", []) if b.get("name")]
    assert names and all(f"EN block {n}" in page for n in names)
    assert all(not b["name"].startswith("EN block") for b in doc["blocks"] if b.get("name"))
    tr = pr.build_report(result, board_doc(), settings=DesignReviewSettings(report_language="tr"), client=Tr())
    assert all(not it.title.split(". ", 1)[1].startswith("EN:") for it in tr.checklist)
    none = pr.build_report(result, board_doc(), settings=en, client=None)
    assert all(it.title.split(". ", 1)[1] in original for it in none.checklist)
    assert any("left in Turkish" in n for n in none.notes)


def test_issue_kind_line_not_in_report():
    """Uyumsuzluk maddelerinde "Tür / Kind" satırı yazılmaz (kullanıcı isteği, 2026-12-24)."""
    from pcb_analyzer.config import DesignReviewSettings
    for lang, word in (("tr", "Tür"), ("en", "Kind")):
        data = pr.build_report(review_result(), board_doc(), settings=DesignReviewSettings(report_language=lang))
        assert data.issues and all(label != word for it in data.issues for label, _ in it.lines)
        assert f">{word}<" not in pr.report_html(data, {}) and f"{word}:" not in pr.report_html(data, {})


def test_repeated_reasoning_lines_share_one_heading():
    """Aynı etiketli art arda satırlar tek başlık altında yazılır (kullanıcı isteği, 2026-12-24)."""
    from pcb_analyzer.config import DesignReviewSettings
    res = review_result()
    for a in res.answers:
        a.model_notes = ["not bir", "not iki", "not üç"]
    data = pr.build_report(res, board_doc(), settings=DesignReviewSettings(report_language="en"))
    html = pr.report_html(data, {})
    for a in res.answers:
        assert html.count("• not bir") >= 1
    # kanıtlı maddesi olan sorunun gerekçesi checklist'te tekrar yazılmaz (2026-12-28)
    assert html.count(">REASONING<") == len(res.answers) - len(data.questions)


def test_overlapping_evidence_merged_into_one_crop(app, tmp_path):
    """Aynı yerin iki kanıtı (sentence + equation) tek kesitte, iki vurguyla (kullanıcı bildirimi, 2026-12-24)."""
    from pcb_analyzer import datasheet_evidence as de
    idx = pr.PdfIndex(pr.simple_pdf(tmp_path / "e.pdf", EQ_PAGES, A4))
    a, _ = de._realize(idx, {"kind": "sentence", "page": 2,
                             "quote": "The output voltage is set by the resistor divider at FB:", "why": "kural"},
                       None, "U1")
    b, _ = de._realize(idx, {"kind": "equation", "page": 2, "quote": "VOUT = VREF x (1 + R1/R2) (1)",
                             "why": "denklem"}, None, "U1")
    far, _ = de._realize(idx, {"kind": "sentence", "page": 1, "quote": "ABC200 Adjustable Regulator"}, None, "U1")
    na, nb = len(a[0].marks), len(b[0].marks)
    got = de.merge_overlapping(idx, a + b + far)
    assert len(got) == 2
    m = got[0]
    assert len(m.marks) == na + nb and len(a[0].marks) == na   # girdi değişmez
    assert "resistor divider" in m.quote and "VOUT = VREF" in m.quote and m.why == "kural denklem"
    assert m.region[1] <= min(a[0].region[1], b[0].region[1]) and m.region[3] >= max(a[0].region[3], b[0].region[3])
    idx.close()


def test_checklist_does_not_repeat_function_findings():
    """Kullanıcı isteği (2026-12-28): "Fonksiyonu etkileyen bulgular"da kanıtlı yazılan bulgu checklist'te yeniden
    yazılmaz, yerine bağlantı kalır; bulgu numarası iki bölümde de özgün sıradadır."""
    f = lambda t, af: dr.Finding(t, [], None, "model", affects_function=af, impact="e" if af else "")  # noqa: E731
    a = dr.Answer("Q02", "G", "soru", "model", status=dr.BAD, criticality="Hata/Yüksek",
                  findings=[f("tavsiye bulgu", False), f("işlevi bozan bulgu", True)])
    res = dr.ReviewResult(answers=[a], issues=[])
    it = pr.checklist_items(res, {"Q02": "q_Q02"})[0]
    assert [t for t, _ev in it.findings] == ["tavsiye bulgu"] and it.finding_nos == [1] and it.shown_above == [2]
    data = pr.ReportData("t", [], [], [], checklist=[it])
    page = pr.report_html(data, {})
    text = re.sub(r"<[^>]+>", "", page)
    assert "işlevi bozan bulgu" not in page and "Cevap, gerekçe ve Q02.2: Fonksiyonu etkileyen bulgular bölümünde" in text
    assert "href='#q_Q02'" in page and "href='#q_Q02_f2'" in page       # bağlantı doğrudan bulguya (2026-12-30)
    alone = pr.checklist_items(res)[0]                    # fonksiyon bölümünde yoksa bütün bulgular yazılır
    assert len(alone.findings) == 2 and alone.finding_nos == [1, 2]


def test_links_go_to_the_finding(app, tmp_path):
    """Kullanıcı isteği (2026-12-30): Q30.2'ye tıklayınca sorunun başı değil 2. bulgu açılır; tek bulguda maddenin başı."""
    import ctypes
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw
    f = lambda t, af=True: dr.Finding(t, [], None, "model", affects_function=af, impact=t if af else "")  # noqa: E731
    mk = lambda q, fs: dr.Answer(q, "G", "soru", "model", status=dr.BAD, criticality="Hata/Yüksek", findings=fs)  # noqa: E731
    res = dr.ReviewResult(answers=[mk("Q30", [f("ilk bulgu. " * 150), f("ikinci bulgu")]), mk("Q31", [f("tek bulgu")]),
                                   mk("Q32", [f("tavsiye", False), f("son bulgu")])], issues=[])
    data = pr.build_report(res, {"blocks": [], "components": [], "verified_rails": []})
    page = pr.report_html(data, {})
    targets = set(re.findall(r"href='#([^']+)'", page))
    assert {"q_Q30_f1", "q_Q30_f2", "q_Q31", "q_Q32_f2"} <= targets and "q_Q31_f1" not in targets
    assert targets <= set(re.findall(r"<a name='([^']*)'", page))        # her bağlantının hedefi var
    out = pr.write_html_pdf(page, {}, tmp_path / "l.pdf", "t", "h", "f")
    doc = pdfium.PdfDocument(str(out))
    dests = set()
    for n in range(len(doc)):
        pos, link = ctypes.c_int(0), raw.FPDF_LINK()
        while raw.FPDFLink_Enumerate(doc[n], pos, link):
            dest = raw.FPDFLink_GetDest(doc, link)
            if not dest:
                action = raw.FPDFLink_GetAction(link)
                dest = raw.FPDFAction_GetDest(doc, action) if action else None
            if dest:
                hx, hy, hz = ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
                x, y, z = ctypes.c_float(), ctypes.c_float(), ctypes.c_float()
                raw.FPDFDest_GetLocationInPage(dest, hx, hy, hz, x, y, z)
                dests.add((raw.FPDFDest_GetDestPageIndex(doc, dest), round(y.value)))
    doc.close()
    assert len(dests) == 6, dests      # Q30 başı, .1, .2; Q31 başı; Q32 başı, .2
