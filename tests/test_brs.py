"""BRS (DOORS HTML) okuma ve BRS'ye bağımlı soruların değerlendirilmesi (kullanıcı kararları, 2026-12-25)."""
from __future__ import annotations

import json

from brs_fixture import write_brs
from fake_llm import FakeResult
from pcb_analyzer import design_review as dr
from pcb_analyzer.brs import parse_brs
from pcb_analyzer.config import DesignReviewSettings
from test_design_review import AllReviewer, analysed  # noqa: F401 - fixture


def test_parse_by_position_and_value(tmp_path):
    d = parse_brs(write_brs(tmp_path))
    ids = [i.rid for i in d.items]
    assert ids == ["BRS-10", "BRS-11", "Table-49", "Table-52", "BRS-20"]
    assert d.lookup("BRS-11").attributes == {}                             # NA, "..." öznitelik değil           # 1. ve 4. bölüm, boş madde yok
    r10 = d.lookup("brs-10")
    assert r10.section == "2.3 Electrical Interface Requirements" and r10.part == "interface"
    assert r10.attributes == {"VerMethodLevel": "Test", "KeyParam": "J1 pin 1", "Notes": "Voltage 28V"}
    assert d.lookup("Table-49").images == ["IMG1"] and d.images["IMG1"].mime == "image/png"
    assert d.images["IMG1"].caption == "J1 Connector Pinout"
    assert "1 | CAN_H" in d.lookup("Table-52").text                       # HTML tablosu metin olarak
    assert any("kn1.wmf" in n and "desteklenmiyor (WMF" in n for n in d.notes)  # WMF okunamaz, notta
    assert any("1 gereksinim satırı boş" in n for n in d.notes)
    assert d.sections == {"interface": "2 INTERFACE REQUIREMENTS", "functional": "3 FUNCTIONAL REQUIREMENTS"}


def test_image_found_with_extension_or_in_subfolder(tmp_path):
    """Resim .htm'nin yanında yoksa uzantılı adla ya da alt klasörde aranır (kullanıcı bildirimi, 2026-12-25)."""
    path = write_brs(tmp_path)
    img = tmp_path / "OLE001106a5129Attribute-Object_Text-0"
    sub = tmp_path / "AS_files" / "x"
    sub.mkdir(parents=True)
    img.rename(sub / (img.name + ".png"))
    d = parse_brs(path)
    assert d.images["IMG1"].mime == "image/png"
    (sub / (img.name + ".png")).unlink()
    d = parse_brs(path)
    assert "IMG1" not in d.images
    assert any("dosya bulunamadı" in n and "aynı klasöre kopyalayın" in n for n in d.notes)


def test_header_names_and_type_column_may_differ(tmp_path):
    """Sütun adı "RID" olabilir, tür sütunu olmayabilir: 1. sütun kimlik, 2. sütun içerik."""
    d = parse_brs(write_brs(tmp_path, first_header="RID", typed=False))
    assert [i.rid for i in d.requirements] == ["BRS-10", "BRS-11", "BRS-20"]


def test_section_double_check(tmp_path):
    """Bölüm hem numara hem sözcükle bulunur; uyuşmazsa sözcük geçerli, notta yazar."""
    d = parse_brs(write_brs(tmp_path, swap_numbers=True))
    assert d.sections == {"interface": "3 INTERFACE REQUIREMENTS", "functional": "2 FUNCTIONAL REQUIREMENTS"}
    assert d.lookup("BRS-10").part == "interface"
    assert sum("kontrol edin" in n for n in d.notes) == 2


class BrsReviewer(AllReviewer):
    def chat(self, messages, json_mode=True, max_tokens=None):
        content = messages[1]["content"]
        if isinstance(content, list):                # BRS aşaması: JSON + etiketli resimler
            self.brs_messages = (messages[0]["content"], content)
            task = json.loads(content[0]["text"])
            return FakeResult(json.dumps({"answers": [
                {"id": q["id"], "status": "uygun_degil", "reasoning": "BRS görselinden okundu: J1.1 28V olmalı",
                 "findings": [{"text": "BRS-10: J1 28V hattı yok", "refs": []}], "label": "kritik",
                 "brs_refs": ["brs-10", "Table-49", "BRS-999"]} for q in task["questions"]]}, ensure_ascii=False))
        return super().chat(messages, json_mode, max_tokens)


def test_brs_questions_asked_with_brs_and_whole_board(analysed, tmp_path):  # noqa: F811
    from pcb_analyzer.question_sheet import template_rows
    doc, board, _ = analysed
    rows = template_rows()[:4]
    rows[1] = {**rows[1], "brs": "Evet"}
    s = DesignReviewSettings(question_list=rows, report_language="tr", brs_file=str(write_brs(tmp_path)))
    rev = BrsReviewer()
    res = dr.run_all_model_review(doc, s, board, client=rev, budget_tokens=60_000, whole_board=False)
    sent = {q["id"] for _, task in rev.calls for q in task["questions"]}
    assert "Q02" not in sent                                        # blok aşamasına gitmez
    system, parts = rev.brs_messages
    assert "BRS" in system and "brs_refs" in parts[0]["text"]
    task = json.loads(parts[0]["text"])
    assert [q["id"] for q in task["questions"]] == ["Q02"] and "board_netlist" in task
    assert task["board_connectors"] and all(isinstance(v, dict) for v in task["board_connectors"].values())
    assert [i["id"] for i in task["brs"]["items"]] == ["BRS-10", "BRS-11", "Table-49", "Table-52", "BRS-20"]
    assert parts[1] == {"type": "text", "text": "IMG1: J1 Connector Pinout"}
    assert parts[2]["image_url"]["url"].startswith("data:image/png;base64,")
    q2 = next(a for a in res.answers if a.qid == "Q02")
    assert q2.status == dr.BAD and q2.brs_refs == ["BRS-10", "Table-49"]       # BRS-999 atıldı
    assert "BRS-999" in " ".join(q2.model_notes) and "BRS-10" in q2.summary
    assert res.brs["requirements"] == 3 and res.brs_lines(q2)[0].startswith("BRS-10 – The board shall receive 28V")
    assert "İlgili BRS maddeleri" in dr.markdown(res)
    assert next(r for r in dr.rows(res) if r["qid"] == "Q02")["brs_refs"].startswith("BRS-10 –")
    assert json.loads(json.dumps(res.to_dict(), ensure_ascii=False))["brs"]["items"]["BRS-20"]
    from pcb_analyzer import pdf_report as pr
    html = pr.report_html(pr.build_report(res, doc, settings=s), {})
    assert "İLGİLİ BRS MADDESİ" in html and "BRS-10 – The board" in html


class FlakyBrsReviewer(BrsReviewer):
    """İlk BRS çağrısı hata verir; sonra Q04'e hiç cevap yazmaz."""
    def __init__(self):
        super().__init__()
        self.brs_calls = []

    def chat(self, messages, json_mode=True, max_tokens=None):
        content = messages[1]["content"]
        if isinstance(content, list):
            task = json.loads(content[0]["text"])
            self.brs_calls.append([q["id"] for q in task["questions"]])
            if len(self.brs_calls) == 1:
                raise TimeoutError("zaman aşımı")
            task["questions"] = [q for q in task["questions"] if q["id"] != "Q04"]
            content = [dict(content[0], text=json.dumps(task, ensure_ascii=False))] + content[1:]
            if not task["questions"]:
                return FakeResult(json.dumps({"answers": []}))
            messages = [messages[0], dict(messages[1], content=content)] + messages[2:]
        return super().chat(messages, json_mode, max_tokens)


def test_brs_unanswered_questions_retried_and_reason_written(analysed, tmp_path):  # noqa: F811
    """Cevapsız BRS soruları daha küçük grupla yeniden sorulur; yine gelmezse nedeni özete yazılır
    (kullanıcı bildirimi, 2026-12-25: "Değerlendirilemedi" / "No model answer")."""
    from pcb_analyzer.question_sheet import template_rows
    doc, board, _ = analysed
    rows = [{**r, "brs": "Evet"} for r in template_rows()[:4]]
    s = DesignReviewSettings(question_list=rows, report_language="tr", brs_file=str(write_brs(tmp_path)))
    rev = FlakyBrsReviewer()
    res = dr.run_all_model_review(doc, s, board, client=rev, budget_tokens=60_000, whole_board=False)
    by = {a.qid: a for a in res.answers}
    assert all(by[q].status == dr.BAD for q in ("Q01", "Q02", "Q03"))      # hata sonrası yeniden soruldu
    assert by["Q04"].status == dr.UNKNOWN and "Model cevabı alınamadı:" in by["Q04"].summary
    assert len(rev.brs_calls) > 1 and any("yeniden soruldu" in n for n in res.notes)


def test_brs_missing_file_keeps_old_behaviour(analysed):  # noqa: F811
    from pcb_analyzer.question_sheet import template_rows
    doc, board, _ = analysed
    rows = template_rows()[:3]
    rows[1] = {**rows[1], "brs": "Evet"}
    s = DesignReviewSettings(question_list=rows, brs_file="/yok/brs.htm")
    res = dr.run_all_model_review(doc, s, board, client=AllReviewer(), budget_tokens=60_000, whole_board=False)
    q2 = next(a for a in res.answers if a.qid == "Q02")
    assert q2.status == dr.UNKNOWN and q2.summary == dr.BRS_MISSING
    assert any("BRS dosyası bulunamadı" in n for n in res.notes)


def test_review_page_brs_selection(tmp_path):
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from pcb_analyzer.config import AppConfig
    from pcb_analyzer.ui.pages.review_page import ReviewPage
    page = ReviewPage(AppConfig())
    assert "seçilmedi" in page.brs_label.text()
    page._save_config = lambda: None
    assert page.choose_brs(str(write_brs(tmp_path)))
    assert "3 gereksinim" in page.brs_label.text() and page.config.design_review.brs_file
    page.choose_brs("")
    assert "seçilmedi" in page.brs_label.text()
