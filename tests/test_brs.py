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
    """Eşleştirme çağrısında ``matches``; BRS maddeli soruları "uygun değil" ve brs_refs ile cevaplar."""
    def __init__(self, matches=None):
        super().__init__()
        self.matches = {"Q02": ["brs-10", "Table-49", "BRS-999"]} if matches is None else matches
        self.match_tasks, self.brs_calls = [], []

    def chat(self, messages, json_mode=True, max_tokens=None):
        content = messages[1]["content"]
        if isinstance(content, str) and '"brs_index"' in content:          # ilgili BRS maddelerini seçme
            task = json.loads(content)
            self.match_tasks.append((messages[0]["content"], task))
            return FakeResult(json.dumps({"matches": [
                {"id": q["id"], "brs_refs": self.matches.get(q["id"], []), "reason": "test"}
                for q in task["questions"]]}))
        if isinstance(content, list):                # BRS maddeli istek: JSON + etiketli resimler
            task = json.loads(content[0]["text"])
            self.brs_calls.append((messages[0]["content"], content, task))
            res = super().chat([messages[0], dict(messages[1], content=content[0]["text"])] + messages[2:],
                               json_mode, max_tokens)
            body = json.loads(res.content)
            for a in body["answers"]:
                if a["id"] in task["brs_context"]["by_question"]:
                    a.update(status="uygun_degil", reasoning="BRS görselinden okundu: J1.1 28V olmalı",
                             findings=[{"text": "BRS-10: J1 28V hattı yok", "refs": []}], label="kritik",
                             brs_refs=["brs-10", "Table-49", "BRS-999"])
            return FakeResult(json.dumps(body, ensure_ascii=False))
        return super().chat(messages, json_mode, max_tokens)


def _brs_settings(tmp_path, brs=True, n=4, which=(1,)):
    from pcb_analyzer.question_sheet import template_rows
    rows = template_rows()[:n]
    for i in which:
        rows[i] = {**rows[i], "brs": "Evet"}
    return DesignReviewSettings(question_list=rows, report_language="tr",
                                brs_file=str(write_brs(tmp_path)) if brs else "")


def test_brs_relevant_items_found_by_model_and_sent_with_question(analysed, tmp_path):  # noqa: F811
    """Kullanıcı kararı (2026-12-27): model BRS'de ilgili maddeleri seçer; soru normal akışta (blok blok) bu
    maddeler ve resimleriyle sorulur; cevabın dayandığı maddeler raporda yazar."""
    doc, board, _ = analysed
    s = _brs_settings(tmp_path)
    rev = BrsReviewer()
    res = dr.run_all_model_review(doc, s, board, client=rev, budget_tokens=60_000, whole_board=False)
    system, task = rev.match_tasks[0]
    assert system == dr.SYSTEM_BRS_MATCH and [q["id"] for q in task["questions"]] == ["Q02"]
    assert [i["id"] for i in task["brs_index"]] == ["BRS-10", "BRS-11", "Table-49", "Table-52", "BRS-20"]
    assert any("BRS'de olmayan kimlikler atıldı: BRS-999" in n for n in res.notes)
    assert rev.brs_calls                                                # blok blok, BRS maddeleriyle
    for system, parts, t in rev.brs_calls:
        assert [q["id"] for q in t["questions"]] == ["Q02"]           # BRS'li soru kendi grubunda
        assert t["brs_context"]["by_question"] == {"Q02": ["BRS-10", "Table-49"]}
        assert [i["id"] for i in t["brs_context"]["items"]] == ["BRS-10", "Table-49"]
        assert "brs_refs" in json.dumps(t["response_template"]) and "brs_context" in system
        assert parts[1] == {"type": "text", "text": "IMG1: J1 Connector Pinout"}
        assert parts[2]["image_url"]["url"].startswith("data:image/png;base64,")
    plain = [t for _, t in rev.calls if "brs_context" not in t]
    assert plain and all("Q02" not in {q["id"] for q in t["questions"]} for t in plain)
    assert all("brs_context" not in sysm for sysm, t in rev.calls if "brs_context" not in t)   # kural yalnız BRS'li
    q2 = next(a for a in res.answers if a.qid == "Q02")
    assert q2.status == dr.BAD and q2.brs_refs == ["BRS-10", "Table-49"]       # BRS-999 atıldı
    assert "BRS-999" in " ".join(q2.model_notes)
    assert "BRS'de ilgili bulunan maddeler: BRS-10, Table-49" in q2.summary
    assert res.brs["requirements"] == 3 and res.brs_lines(q2)[0].startswith("BRS-10 – The board shall receive 28V")
    assert "İlgili BRS maddeleri" in dr.markdown(res)
    assert next(r for r in dr.rows(res) if r["qid"] == "Q02")["brs_refs"].startswith("BRS-10 –")
    from pcb_analyzer import pdf_report as pr
    html = pr.report_html(pr.build_report(res, doc, settings=s), {})
    assert "İLGİLİ BRS MADDESİ" in html and "BRS-10 – The board" in html


def test_brs_question_without_relevant_items_evaluated_without_brs(analysed, tmp_path):  # noqa: F811
    doc, board, _ = analysed
    rev = BrsReviewer(matches={})
    res = dr.run_all_model_review(doc, _brs_settings(tmp_path), board, client=rev, budget_tokens=60_000,
                                  whole_board=False)
    assert rev.match_tasks and not rev.brs_calls
    assert "Q02" in {q["id"] for _, t in rev.calls for q in t["questions"]}
    q2 = next(a for a in res.answers if a.qid == "Q02")
    assert q2.status == dr.OK and dr.BRS_NO_MATCH in q2.summary and not q2.brs_refs
    assert any("İlgili madde bulunmayan (BRS'siz değerlendirildi): Q02" in n for n in res.notes)


def test_brs_missing_file_evaluated_without_brs(analysed):  # noqa: F811
    from pcb_analyzer.question_sheet import template_rows
    doc, board, _ = analysed
    rows = template_rows()[:3]
    rows[1] = {**rows[1], "brs": "Evet"}
    s = DesignReviewSettings(question_list=rows, report_language="tr", brs_file="/yok/brs.htm")
    rev = AllReviewer()
    res = dr.run_all_model_review(doc, s, board, client=rev, budget_tokens=60_000, whole_board=False)
    assert "Q02" in {q["id"] for _, t in rev.calls for q in t["questions"]}
    q2 = next(a for a in res.answers if a.qid == "Q02")
    assert q2.status == dr.OK and dr.BRS_NOT_LOADED in q2.summary
    assert any("BRS dosyası bulunamadı" in n for n in res.notes)


def test_brs_question_goes_to_board_stage_with_brs(analysed, tmp_path):  # noqa: F811
    """Uygun değil çıkan BRS sorusu kart geneli aşamasında da ilgili maddeler ve konnektör pin → net ile sorulur."""
    doc, board, _ = analysed
    rev = BrsReviewer()
    res = dr.run_all_model_review(doc, _brs_settings(tmp_path), board, client=rev, budget_tokens=60_000)
    stage2 = [(sysm, t) for sysm, _p, t in rev.brs_calls if "board_netlist" in t]
    assert stage2
    system, t = stage2[0]
    assert "Q02" in {q["id"] for q in t["questions"]} and t["brs_context"]["by_question"]["Q02"]
    assert t["board_connectors"] and "SECOND, BOARD-WIDE" in system and "brs_context" in system
    q2 = next(a for a in res.answers if a.qid == "Q02")
    assert q2.brs_refs == ["BRS-10", "Table-49"] and "Kart geneli" in q2.summary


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
