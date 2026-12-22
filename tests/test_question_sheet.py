"""Tasarım kontrolü soru listesi Excel'den (kullanıcı kararları, 2026-12-08)."""
import json

import pytest

from pcb_analyzer import design_review as dr
from pcb_analyzer import question_sheet as qs
from pcb_analyzer.config import AppConfig, DesignReviewSettings, load_config, save_config


def test_template_round_trip(tmp_path):
    path = qs.write_template(tmp_path / "sablon.xlsx")
    res = qs.read_question_sheet(path)
    assert len(res.questions) == len(qs.TEMPLATE) == 53 and not res.warnings
    assert {q["criticality"] for q in res.questions} == {"Tavsiye/Orta", "Hata/Orta", "Hata/Yüksek"}
    assert all(q["how_to_check"] and q["good_example"] and q["bad_example"] for q in res.questions)
    assert res.questions[46]["question"].startswith("Test point kullanılan hatlarda")
    assert {q["brs"] for q in res.questions} == {"Hayır"}


def test_brs_column_yes_no_and_empty_is_no(tmp_path):
    """Kullanıcı kararı (2026-12-09): "BRS Bağımlı Kurallar" sütunu Evet / Hayır; boş hücre Hayır."""
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Kategori", "Kontrol sorusu", "Kritiklik", "Nasıl doğrulanır", "BRS Bağımlı Kurallar"])
    ws.append(["Güç", "Giriş gerilimi BRS'ye uygun mu?", "Kritik", "bak", "EVET"])
    ws.append(["Güç", "Sigorta var mı?", "Orta", "bak", "hayır"])
    ws.append(["Güç", "Dekuplaj var mı?", "Orta", "bak", None])
    ws.append(["Güç", "Pull-up var mı?", "Orta", "bak", "belki"])
    path = tmp_path / "brs.xlsx"
    wb.save(path)
    res = qs.read_question_sheet(path)
    assert [q["brs"] for q in res.questions] == ["Evet", "Hayır", "Hayır", "Hayır"]
    assert "Satır 5: BRS bağımlı kurallar 'belki' tanınmadı" in "\n".join(res.warnings)
    assert not any("BRS" in w for w in res.warnings if "Bulunamayan" in w)
    qsn = dr.review_questions(DesignReviewSettings(question_list=res.questions))
    assert [q.brs for q in qsn] == [True, False, False, False]


def test_excel_made_sheet_shared_strings_reordered_columns_and_warnings(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Liste"
    ws.append(["Tasarım kontrol listesi"])                                # başlık satırı üstte bir satır
    ws.append(["Kontrol Sorusu", "KATEGORİ", "Nasıl doğrulanır?", "Kritiklik", "Kötü örnek", "İyi örnek"])
    ws.append(["Dekuplaj var mı?", "Güç", "VDD pinlerine bak\nikinci satır", "kritik", "yok", "100 nF"])
    ws.append(["Sigorta var mı?", None, "", "yuksek", None, None])         # birleştirilmiş kategori hücresi
    ws.append(["Dekuplaj  var mı ?", "Güç", "", "Orta", None, None])       # aynı soru (boşluk/noktalama farkı)
    ws.append(["Pull-up uygun mu?", "Sinyal", "R değerine bak", "Düşük", None, None])
    ws.append([None, "Sinyal", "soru yok", None, None, None])
    ws.append([None, None, None, None, None, None])
    path = tmp_path / "liste.xlsx"
    wb.save(path)
    res = qs.read_question_sheet(path)
    assert res.sheet == "Liste" and [q["question"] for q in res.questions] == [
        "Dekuplaj var mı?", "Sigorta var mı?", "Pull-up uygun mu?"]
    first, second, third = res.questions
    assert first["category"] == "Güç" and first["criticality"] == "Yüksek" and "ikinci satır" in first["how_to_check"]
    assert first["good_example"] == "100 nF" and first["bad_example"] == "yok"
    assert second["category"] == "Güç" and second["criticality"] == "Yüksek"
    assert third["criticality"] == "Düşük"
    text = "\n".join(res.warnings)
    assert "Satır 5: aynı soru satır 3" in text and "'kritik' tam tanınmadı" in text and "'Yüksek' olarak alındı" in text
    assert "Satır 7: kontrol sorusu boş" in text and "Satır 4: 'Nasıl doğrulanır' boş" in text


def test_unreadable_and_headerless_files(tmp_path):
    bad = tmp_path / "eski.xls"
    bad.write_bytes(b"\xd0\xcf\x11\xe0 eski excel")
    with pytest.raises(qs.QuestionSheetError, match=".xlsx"):
        qs.read_question_sheet(bad)
    from pcb_analyzer.pipeline.test_plan import write_xlsx
    other = write_xlsx([{"a": "x"}], tmp_path / "baska.xlsx", columns=[("a", "Parça")], widths=[10])
    with pytest.raises(qs.QuestionSheetError, match="Kontrol sorusu"):
        qs.read_question_sheet(other)


def test_question_key_and_compare():
    assert qs.question_key("Güç  hatları tutarlı mı?") == qs.question_key("GÜÇ HATLARI TUTARLI MI")
    old = [{"question": "A var mı?"}, {"question": "B var mı?"}]
    new = [{"question": "a VAR mı"}, {"question": "C var mı?"}]
    assert qs.compare_lists(old, new) == (["C var mı?"], ["B var mı?"])


def test_excel_list_is_the_question_source_and_reaches_the_model(tmp_path):
    rows = qs.template_rows()
    s = DesignReviewSettings(question_list=rows, unchecked_questions=[qs.question_key(rows[0]["question"])])
    questions = dr.review_questions(s)
    assert len(questions) == 52 and questions[0].qid == "Q02" and questions[-1].qid == "Q53"
    assert all(q.method == "model" and q.criticality for q in questions)
    entry = dr._question_entry(questions[0])
    assert set(entry) == {"id", "group", "question", "criticality", "how_to_check", "good_example", "bad_example"}
    assert "how_to_check" in dr.SYSTEM_REVIEW_ALL and "never search the board" in dr.SYSTEM_REVIEW_ALL
    a = dr.Answer(questions[0].qid, questions[0].group, questions[0].text, "model", status=dr.BAD, source="model",
                  criticality="Hata/Yüksek", how_to_check="yöntem")
    res = dr.ReviewResult([a], "KART", "test", "m1", [])
    row = dr.rows(res)[0]
    assert row["criticality"] == "Hata/Yüksek" and row["how_to_check"] == "yöntem"
    md = dr.markdown(res)
    assert "Kritiklik: Hata/Yüksek" in md and "*Nasıl doğrulanır:* yöntem" in md
    assert json.loads(json.dumps(res.to_dict()))["answers"][0]["criticality"] == "Hata/Yüksek"
    assert dr.review_questions(DesignReviewSettings()) == dr.active_questions(DesignReviewSettings())


def test_question_list_saved_in_config(tmp_path):
    cfg = AppConfig()
    cfg.design_review.question_list = qs.template_rows()[:3]
    cfg.design_review.unchecked_questions = ["x"]
    cfg.design_review.question_list_file = "C:/sorular.xlsx"
    path = tmp_path / "config.json"
    save_config(cfg, path)
    back = load_config(path)
    assert back.design_review.question_list == qs.template_rows()[:3]
    assert back.design_review.unchecked_questions == ["x"] and back.design_review.question_list_file == "C:/sorular.xlsx"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["design_review"]["question_list"] = [{"question": 5}]         # bozuk kayıt: varsayılan (boş) kalır
    path.write_text(json.dumps(data), encoding="utf-8")
    assert load_config(path).design_review.question_list == []


def test_criticality_kind_and_level_and_classified_output():
    """Kullanıcı kararları (2026-12-09, 2026-12-14): Kritiklik sütununda "Tavsiye/Yüksek", "Hata/Düşük" (düzey
    Yüksek / Orta / Düşük); uygun olmayan sorular çıktıda bu sınıflara göre gruplanır. Eski "Kritik" Yüksek olur."""
    assert qs.parse_criticality("Hata/Kritik") == ("Hata", "Yüksek", False)
    assert qs.parse_criticality("Hata/Düşük") == ("Hata", "Düşük", True)
    assert qs.parse_criticality("tavsiye - yüksek") == ("Tavsiye", "Yüksek", True)
    assert qs.parse_criticality("Yüksek / HATA") == ("Hata", "Yüksek", True)
    assert qs.parse_criticality("Orta") == ("", "Orta", True)
    assert qs.parse_criticality("Hata/Acil")[2] is False
    mk = lambda qid, crit, status: dr.Answer(qid, "G", f"soru {qid}", "model", status=status, source="model",
                                            criticality=crit)
    res = dr.ReviewResult([mk("Q1", "Tavsiye/Yüksek", dr.BAD), mk("Q2", "Hata/Yüksek", dr.PARTIAL),
                           mk("Q3", "Hata/Yüksek", dr.OK), mk("Q4", "Hata/Düşük", dr.BAD), mk("Q5", "Orta", dr.BAD),
                           mk("Q6", "Hata/Kritik", dr.BAD)], "KART")
    got = [(label, [a.qid for a in items]) for label, items in res.classified()]
    assert got == [("Hata/Yüksek", ["Q2", "Q6"]), ("Hata/Düşük", ["Q4"]), ("Tavsiye/Yüksek", ["Q1"]),
                   ("Sınıfsız", ["Q5"])]
    assert res.to_dict()["classified"]["Hata/Yüksek"] == ["Q2", "Q6"]
    rows = {r["qid"]: r for r in dr.rows(res)}
    assert rows["Q2"]["finding_class"] == "Hata/Yüksek" and rows["Q3"]["finding_class"] == ""
    md = dr.markdown(res)
    # Checklist sonuçları (kullanıcı kararı, 2026-12-22): Tavsiye → tavsiye, Hata → kritik/warning (etiketsizse
    # Excel düzeyinden), türsüz → warning
    assert "## Checklist sonuçları" in md and md.index("### Kritik (2)") < md.index("### Warning (2)") \
        < md.index("### Tavsiye (1)") < md.index("### Uygun (1)")
    assert [(k, [a.qid for a in items]) for k, items in res.labelled()] == [
        ("kritik", ["Q6", "Q2"]), ("warning", ["Q4", "Q5"]), ("tavsiye", ["Q1"])]
    # Model etiketi: Hata sorusunda kritik/warning geçerli, tavsiye → warning; Tavsiye sorusu her zaman tavsiye
    res.answers[1].label, res.answers[0].label, res.answers[3].label = "warning", "Kritik", "tavsiye"
    assert [dr.answer_label(a) for a in res.answers] == ["tavsiye", "warning", "", "warning", "warning", "kritik"]
    assert dr.parse_label("Critical") == "kritik" and dr.parse_label("uyarı") == "warning" and dr.parse_label("x") == ""


def test_saved_kritik_criticality_upgraded(tmp_path):
    """Kayıtlı listedeki eski "Kritik" düzeyi yüklemede "Yüksek" olur (kullanıcı, 2026-12-14)."""
    cfg = AppConfig()
    cfg.design_review.question_list = [{"question": "a?", "criticality": "Hata/Kritik"},
                                       {"question": "b?", "criticality": "Tavsiye/Orta"}]
    path = tmp_path / "config.json"
    save_config(cfg, path)
    assert [r["criticality"] for r in load_config(path).design_review.question_list] == ["Hata/Yüksek", "Tavsiye/Orta"]
