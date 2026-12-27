"""Tasarım kontrolü (7. ekran): kod soruları, model soruları (blok bazlı, bütçeyle bölme), dosyalar, ayarlar."""
import json
from outfiles import merged as merged_path, model_json, named  # noqa: F401
import zipfile

import pytest

from fake_llm import FakeResult, responder
from mock_llm_server import MockLLMServer
from pcb_analyzer import cli
from pcb_analyzer import design_review as dr
from pcb_analyzer.config import AppConfig, DesignReviewSettings
from synthetic import small_board
from test_end_to_end import config_for, write_board


# --- elle kurulan küçük kart ----------------------------------------------------------------------------------

def comp(refdes, category, pins, block="B01", typ=None, value=None, desc=None, mpn=None, ds_names=None, **extra):
    names = ds_names or {}
    c = {"refdes": refdes, "category": category, "type": typ, "value": value, "description": desc, "mpn": mpn or f"MPN-{refdes}",
         "populated": True, "block_id": block, "datasheet_status": "found" if names else "missing",
         "pins": [{"pin": str(p), "net": n, "datasheet_name": names.get(str(p))} for p, n in pins.items()]}
    c.update(extra)
    return c


def doc_of(components, rails, blocks=None):
    blocks = blocks or {}
    for c in components:
        blocks.setdefault(c["block_id"], [])
        blocks[c["block_id"]].append(c["refdes"])
    return {"meta": {"board_name": "ELLE", "netlist_hash": "sha256:x"}, "components": components,
            "verified_rails": [{"net": n, "type": t, "nominal_voltage": v} for n, (t, v) in rails.items()],
            "blocks": [{"block_id": b, "name": f"Blok {b}", "components": refs} for b, refs in blocks.items()],
            "discrepancies": [], "test_knowledge": {}, "board_summary": {}}


RAILS = {"GND": ("ground", 0.0), "+3V3": ("positive_supply", 3.3), "+5V": ("positive_supply", 5.0)}


def answers_of(doc, settings=None, only=None):
    settings = settings or DesignReviewSettings(report_language="tr")
    out = dr.run_code_checks(doc, settings)
    return {a.qid: a for a in out if only is None or a.qid in only}


def test_block_numbering_prefixes_and_tp_series_resistor():
    parts = [
        comp("TR450", "discrete", {1: "A", 2: "B", 3: "GND"}, "B01", typ="Transistor"),
        comp("R450", "passive", {1: "A", 2: "+5V"}, "B01", typ="Resistor", value="10k"),
        comp("R451", "passive", {1: "B", 2: "GND"}, "B01", typ="Resistor", value="1k"),
        comp("R999", "passive", {1: "B", 2: "GND"}, "B01", typ="Resistor", value="1k"),
        comp("U48", "ic", {1: "X", 2: "+3V3", 3: "GND"}, "B02"),
        comp("R487", "passive", {1: "X", 2: "Y"}, "B02", typ="Resistor", value="10K", mpn="10023677-457"),
        comp("TP488", "test_point", {1: "Y"}, "B02", typ="TestPoint"),
        comp("TP489", "test_point", {1: "X"}, "B02", typ="TestPoint"),
        comp("R488", "passive", {1: "X", 2: "Z"}, "B02", typ="Resistor", value="1k", mpn="BASKA-PN"),
        comp("TP490", "test_point", {1: "Z"}, "B02", typ="TestPoint"),
        comp("XY1", "passive", {1: "X", 2: "GND"}, "B02", typ="Capacitor", value="100n"),
    ]
    a = answers_of(doc_of(parts, RAILS), only={"Q05", "Q06", "Q48"})
    assert a["Q06"].status == dr.PARTIAL
    texts = " ".join(f.text for f in a["Q06"].findings)
    assert "R999" in texts and "B01" in texts and "XY1" in texts and "R450" not in texts
    q05 = " ".join(f.text for f in a["Q05"].findings)
    assert a["Q05"].status == dr.BAD and "'XY'" in q05 and "'TR'" not in q05      # TR transistör (kullanıcı, 2026-12-07)
    q48 = {f.refs[0]: f.text for f in a["Q48"].findings}
    assert "TP488" not in q48                                  # 10K (parça numarasına bakılmaz, 2026-12-10)
    assert "TP489" in q48 and "seri 10 kΩ direnç yok" in q48["TP489"]
    assert "1k" in q48["TP490"] and "10023677-457" not in q48["TP490"]
    assert a["Q48"].status == dr.PARTIAL


def test_pullups_termination_jtag_and_diff_pairs():
    jt = {"1": "TCK", "2": "TMS", "3": "TDI", "4": "TDO", "5": "VCC", "6": "GND"}
    tr = {"1": "A", "2": "B", "3": "VCC", "4": "GND", "5": "RO"}
    parts = [
        comp("U1", "ic", {1: "JTCK", 2: "JTMS", 3: "JTDI", 4: "CHAIN", 5: "+3V3", 6: "GND"}, ds_names=jt, typ="FPGA"),
        comp("U2", "ic", {1: "JTCK", 2: "JTMS", 3: "CHAIN", 4: "JTDO", 5: "+3V3", 6: "GND"}, ds_names=jt, typ="CPLD"),
        comp("J1", "connector", {1: "JTCK", 2: "JTMS", 3: "JTDI", 4: "JTDO", 5: "GND"}),
        comp("R1", "passive", {1: "JTMS", 2: "+3V3"}, typ="Resistor", value="10k"),
        comp("U3", "ic", {1: "RS485_P", 2: "RS485_N", 3: "+5V", 4: "GND", 5: "RX_OUT"}, ds_names=tr,
             typ="RS-485 transceiver", desc="RS-485 TRANSCEIVER"),
        comp("R2", "passive", {1: "RS485_P", 2: "RS485_N"}, typ="Resistor", value="120R"),
        comp("U4", "ic", {1: "SDA", 2: "SCL", 3: "+3V3", 4: "GND"}, ds_names={"1": "SDA", "2": "SCL", "3": "VCC", "4": "GND"}),
        comp("R3", "passive", {1: "SDA", 2: "+3V3"}, typ="Resistor", value="4.7k"),
        comp("R4", "passive", {1: "SCL", 2: "+3V3"}, typ="Resistor", value="47k"),
        comp("J2", "connector", {1: "LVDS_CLKP", 2: "LVDS_CLK-", 3: "GND"}),
        comp("U5", "ic", {1: "LVDS_CLKP", 2: "LVDS_CLK-"}, ds_names={"1": "CLK+", "2": "CLK-"}),
    ]
    a = answers_of(doc_of(parts, RAILS), only={"Q04", "Q30", "Q32", "Q46", "Q12"})
    assert a["Q30"].status == dr.OK and "R2" in a["Q30"].findings[0].text
    q32 = " ".join(f.text for f in a["Q32"].findings)
    assert "R4 47k" in q32 and "1–10 kΩ" in q32 and a["Q32"].status == dr.PARTIAL
    assert "U1 → U2 → konnektör J1" in a["Q46"].summary
    q46 = " ".join(f.text for f in a["Q46"].findings)
    assert "U1.TMS" not in q46 and "BSDL" in q46 and a["Q46"].status == dr.PARTIAL
    assert a["Q12"].status == dr.OK
    q04 = " ".join(f.text for f in a["Q04"].findings)
    assert "LVDS_CLKP" in q04 and "_P/_N" in q04


def test_power_input_protection_and_output_short():
    parts = [
        comp("J1", "connector", {1: "VIN_RAW", 2: "GND", 3: "+3V3"}),
        comp("F1", "discrete", {1: "VIN_RAW", 2: "VIN_F"}, typ="Fuse"),
        comp("D1", "passive", {1: "VIN_F", 2: "+5V"}, typ="Schottky-Diode"),
        comp("U1", "ic", {1: "+5V", 2: "GND", 3: "+3V3"}, ds_names={"1": "IN", "2": "GND", "3": "OUT"}, typ="LDO regülatör",
             regulator_analysis={"input_net": "+5V", "output_net": "+3V3"}),
        comp("C1", "passive", {1: "+3V3", 2: "GND"}, typ="Capacitor", value="100n", desc="CAP 100nF 6.3V"),
    ]
    doc = doc_of(parts, dict(RAILS, VIN_RAW=("positive_supply", 5.0)))
    doc["test_knowledge"]["power_tree_code"] = [{"rail": "VIN_RAW", "source": "J1.1", "source_kind": "giriş konnektörü"}]
    a = answers_of(doc, only={"Q18", "Q19", "Q22", "Q42"})
    assert a["Q18"].status == dr.OK and "F1" in a["Q18"].findings[0].text and "D1" in a["Q18"].findings[0].text
    assert a["Q19"].status == dr.BAD and "J1.3" in a["Q19"].findings[0].text
    assert a["Q22"].status == dr.PENDING and a["Q22"].evidence[0]["ic"]["refdes"] == "U1"
    assert a["Q42"].status == dr.BAD and "C1" in a["Q42"].findings[0].text      # 3.3 V > 6.3 V × %50


def test_settings_disable_rename_and_custom_questions():
    s = DesignReviewSettings(disabled_questions=["Q01", "q02"], question_texts=["Q03=Raylar tutarlı mı?"],
                             custom_questions=["Kartta watchdog var mı?"])
    qs = {q.qid: q for q in dr.active_questions(s)}
    assert "Q01" not in qs and "Q02" not in qs and qs["Q03"].text == "Raylar tutarlı mı?"
    assert qs["E01"].method == "model" and qs["E01"].group == "Ek sorular"
    assert "10 kΩ" in qs["Q48"].text and "10023677" not in qs["Q48"].text
    cfg = AppConfig.from_dict(json.loads(json.dumps(AppConfig(design_review=s).to_dict())))
    assert cfg.design_review == s
    assert AppConfig.from_dict({"design_review": {"block_number_digits": "x"}}).design_review.block_number_digits == 2


# --- sentetik kart + sahte model ------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def analysed(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("review")
    nl, ds = write_board(tmp / "in", small_board)
    with MockLLMServer(responder=responder) as srv:
        result = cli.run_all(nl, ds, tmp / "out", config_for(srv.url, ("good", "good", "good")),
                             ["model1", "model2"], log=lambda *_: None)
    doc = json.loads(merged_path(tmp / "out").read_text(encoding="utf-8"))
    return doc, result["board"], tmp


def test_code_checks_on_synthetic_board(analysed):
    doc, board, _ = analysed
    res = dr.run_review(doc, DesignReviewSettings(report_language="tr"), board)
    a = {x.qid: x for x in res.answers}
    assert len(a) == len(dr.QUESTIONS) and not any("Kod kontrolü yapılamadı" in x.summary for x in res.answers)
    assert not res.notes                                       # aynı kartın netlist'i yüklü
    assert a["Q05"].status == dr.OK
    assert {"D002", "D004"} <= {f.text.split(":")[0] for f in a["Q09"].findings}
    assert a["Q19"].status == dr.BAD and "J2.1" in a["Q19"].findings[0].text
    assert any("+12V_IN" in f.text for f in a["Q43"].findings if "yok" in f.text)
    assert a["Q32"].status == dr.OK                            # SDA/SCL 4.7k → 3V3
    assert a["Q48"].status == dr.BAD
    # Model seçilmeyince model soruları "Değerlendirilemedi"
    assert a["Q20"].status == dr.UNKNOWN and "Model seçilmediği" in a["Q20"].summary


class Reviewer:
    def __init__(self, drop=None, bad_status=False):
        self.calls, self.drop, self.bad_status = [], drop, bad_status

    def chat(self, messages, json_mode=True, max_tokens=None):
        task = json.loads(messages[1]["content"])
        self.calls.append((task, len(messages)))
        out = []
        for q in task["questions"]:
            if self.drop and q["id"] == self.drop and len(messages) == 2:
                continue                                   # ilk turda bir cevap eksik: düzeltme turu
            status = "belki" if self.bad_status and len(messages) == 2 else "uygun_degil" if q["id"] == "Q22" else "uygun"
            out.append({"id": q["id"], "status": status, "reasoning": "gerekçe",
                        "findings": [{"text": "bulgu", "refs": ["U1", "U1.1", "QQ77"]}]})
        return FakeResult(json.dumps({"answers": out}, ensure_ascii=False))


def test_model_checks_blockwise_budget_split_and_validation(analysed):
    doc, board, _ = analysed
    big = Reviewer()
    res = dr.run_review(doc, DesignReviewSettings(report_language="tr"), board, client=big, budget_tokens=60_000)
    small = Reviewer()
    res2 = dr.run_review(doc, DesignReviewSettings(report_language="tr"), board, client=small, budget_tokens=1_200)
    assert len(small.calls) > len(big.calls)
    scopes = {t["scope"].get("block_id", "KART") for t, _n in big.calls}
    assert "KART" in scopes and any(s.startswith("B") for s in scopes)
    assert [(a.qid, a.status) for a in res.answers] == [(a.qid, a.status) for a in res2.answers]
    q22 = next(a for a in res.answers if a.qid == "Q22")
    assert q22.status == dr.BAD                               # bloklardan biri "uygun değil" → uygun değil
    model_f = [f for f in q22.findings if f.source == "model"]
    assert model_f and model_f[0].refs == ["U1", "U1.1"] and "QQ77" in model_f[0].text
    assert not any(a.status == dr.PENDING for a in res.answers)
    # Eksik cevap ve geçersiz durum düzeltme turunda istenir.
    fixer = Reviewer(drop="Q20")
    dr.run_review(doc, DesignReviewSettings(report_language="tr"), board, client=fixer, budget_tokens=60_000)
    assert any(n == 4 for _t, n in fixer.calls)
    bad = Reviewer(bad_status=True)
    out = dr.run_review(doc, DesignReviewSettings(report_language="tr"), board, client=bad, budget_tokens=60_000)
    assert not any(a.status == dr.PENDING for a in out.answers) and any(n == 4 for _t, n in bad.calls)


def test_model_failure_and_cancel_leave_no_pending(analysed):
    doc, board, _ = analysed

    class Broken:
        def chat(self, *_a, **_k):
            raise RuntimeError("bağlantı yok")

    res = dr.run_review(doc, DesignReviewSettings(report_language="tr"), board, client=Broken())
    assert res.notes and "bağlantı yok" in " ".join(res.notes)
    assert all(a.status != dr.PENDING for a in res.answers)
    res = dr.run_review(doc, DesignReviewSettings(report_language="tr"), board, client=Reviewer(), cancelled=lambda: True)
    assert res.calls == 0 and any("durdurdu" in n for n in res.notes)


def test_write_outputs(analysed, tmp_path):
    doc, board, _ = analysed
    res = dr.run_review(doc, DesignReviewSettings(report_language="tr"), board, client=Reviewer(), source="merged_best.json", model_name="m1")
    paths = dr.write_outputs(res, tmp_path / "k")
    data = json.loads(paths[0].read_text(encoding="utf-8"))
    assert data["model"] == "m1" and len(data["answers"]) == len(dr.QUESTIONS)
    assert data["answers"][0]["status_label"] and "evidence" not in data["answers"][0]
    md = paths[1].read_text(encoding="utf-8")
    assert "# Tasarım kontrolü" in md and "### Q48." in md and "| Uygun değil |" in md
    with zipfile.ZipFile(paths[2]) as z:
        sheet = z.read("xl/worksheets/sheet1.xml").decode("utf-8")
    assert "Sonuç" in sheet and "Q48" in sheet


def test_tr_prefix_and_rs232_defaults():
    """Kullanıcı, 2026-12-07: TR transistör; kritik sinyallere RS-232 ve UART TX/RX. Eski kayıtlı varsayılan yükseltilir."""
    from pcb_analyzer.config import Patterns, _LEGACY_CRITICAL_SIGNALS, _LEGACY_REVIEW_PREFIXES
    assert "TR" in Patterns().discrete_prefixes and "TR" in DesignReviewSettings(report_language="tr").refdes_prefixes
    cfg = AppConfig.from_dict({"design_review": {"refdes_prefixes": list(_LEGACY_REVIEW_PREFIXES),
                                                 "critical_signals": list(_LEGACY_CRITICAL_SIGNALS)}})
    assert cfg.design_review == DesignReviewSettings()
    kept = AppConfig.from_dict({"design_review": {"refdes_prefixes": ["R", "C"]}})
    assert kept.design_review.refdes_prefixes == ["R", "C"]
    v = dr.BoardView.__new__(dr.BoardView)
    v.settings = DesignReviewSettings(report_language="tr")
    assert all(v.is_critical(n) for n in ("RS232_TX", "/UART1_RXD", "RS-485_A", "TXD0"))
    assert not v.is_critical("CONTEXT")


def test_board_datasheets_fill_missing_and_need_same_netlist(analysed):
    """Kullanıcı isteği (2026-12-07): tasarım kontrolüne netlist + datasheet klasörü verilebilir. Datasheet'i analiz
    dosyasında olmayan parçaya klasörden eşleşen datasheet eklenir; yalnız aynı kartın netlist'iyle."""
    import copy
    doc, board, _ = analysed
    ic = next(c for c in doc["components"] if c.get("datasheet_status") == "found" and c.get("category") == "ic")
    stripped = copy.deepcopy(doc)
    sc = next(c for c in stripped["components"] if c["refdes"] == ic["refdes"])
    sc.update(datasheet_status="missing", datasheet_specs={}, datasheet_purpose=None)
    for p in sc["pins"]:
        p["datasheet_name"] = None
    out, added = dr.with_board_datasheets(stripped, board)
    assert added == [ic["refdes"]] and stripped["components"] is not out["components"]     # analiz dosyası değişmez
    oc = next(c for c in out["components"] if c["refdes"] == ic["refdes"])
    assert oc["datasheet_status"] == "found" and oc["datasheet_source"] == "review_datasheet_dir"
    assert [p["datasheet_name"] for p in oc["pins"]] == [p["datasheet_name"] for p in ic["pins"]]
    assert sc["datasheet_status"] == "missing"
    res = dr.code_result(stripped, DesignReviewSettings(report_language="tr"), board)
    assert any(ic["refdes"] in n and "datasheet klasöründen" in n for n in res.notes)
    other = copy.deepcopy(stripped)
    other["meta"]["netlist_hash"] = "sha256:baska"
    assert dr.with_board_datasheets(other, board) == (other, [])
    assert any("netlist'i yüklü değil" in n for n in dr.code_result(other, DesignReviewSettings(report_language="tr"), board).notes)


class AllReviewer:
    """Tüm sorular modelle: bloklarda Q33 için boşta pinleri kendisi arar; KART dışında Q05 uygulanmaz."""
    def __init__(self):
        self.calls = []
        self.board_calls = []

    def chat(self, messages, json_mode=True, max_tokens=None):
        task = json.loads(messages[1]["content"])
        if "impacts" in (task.get("response_template") or {}):   # uyumsuzlukların işlev etkisi
            self.impact_calls = getattr(self, "impact_calls", []) + [task]
            return FakeResult(json.dumps({"impacts": [
                {"id": x["id"], "affects_function": x["severity"] == "high",
                 "impact": "test: işlev etkilenir" if x["severity"] == "high" else ""} for x in task["issues"]]},
                ensure_ascii=False))
        if "board_netlist" in task:                  # 2. aşama (kart geneli): 1. aşamanın en kötü sonucunu korur
            self.board_calls.append((messages[0]["content"], task))
            out = []
            for q in task["questions"]:
                st = [s["status"] for s in q["stage1"]] or ["degerlendirilemedi"]
                worst = next((x for x in ("uygun_degil", "kismen", "degerlendirilemedi") if x in st), "uygun")
                out.append({"id": q["id"], "status": worst, "reasoning": "kart geneli",
                            "findings": [f for s in q["stage1"] for f in s["findings"]]})
            return FakeResult(json.dumps({"answers": out}, ensure_ascii=False))
        self.calls.append((messages[0]["content"], task))
        scope = task["scope"]
        out = []
        for q in task["questions"]:
            if q["id"] == "Q05" and scope["scope"] != "kart":
                out.append({"id": "Q05", "status": "uygulanmaz", "reasoning": "", "findings": []})
                continue
            loose = [f"{c['refdes']}.{p['pin']}" for c in scope.get("components", []) for p in c["pins"]
                     if p["connection"] in ("bağlantısız", "net'te başka dizili parça yok")]
            if q["id"] == "Q33" and loose:
                out.append({"id": "Q33", "status": "uygun_degil", "reasoning": "boşta giriş",
                            "findings": [{"text": f"{x} boşta", "refs": [x]} for x in loose]})
            else:
                out.append({"id": q["id"], "status": "uygun", "reasoning": "tamam", "findings": []})
        body = {"answers": out}
        if task.get("report_other_issues") and scope.get("components"):
            first = scope["components"][0]["refdes"]
            body["other_issues"] = [{"kind": "pin_function_mismatch", "text": f"{first} pin işlevi farklı",
                                     "refs": [first, "QQ77"], "datasheet_claim": "NC", "netlist_evidence": "sinyal var",
                                     "reasoning": "gerekçe", "severity": "Yüksek"},
                                    {"text": f"{first} pin işlevi farklı", "refs": [first]}]    # aynısı: tekrar sayılmaz
        return FakeResult(json.dumps(body, ensure_ascii=False))


def test_all_questions_by_model_from_netlist_only(analysed):
    """Kullanıcı isteği (2026-12-07): analiz dosyası olmadan netlist + datasheet ile, kod değerlendirmesi yapmadan
    bütün sorular modelle. Kod yalnız veriyi hazırlar; uyumsuzluk/çözümleme bulguları modele gitmez."""
    _doc, board, _ = analysed
    cfg = AppConfig()
    doc, notes = dr.board_document(board, cfg)
    assert doc["meta"]["netlist_hash"] == board.netlist.sha256 and doc["blocks"]
    assert any("varsayılan işaretli" in n for n in notes)
    rev = AllReviewer()
    res = dr.run_all_model_review(doc, DesignReviewSettings(report_language="tr"), board, client=rev, budget_tokens=60_000,
                                  max_output_tokens=4096, notes=notes)
    a = {x.qid: x for x in res.answers}
    assert len(a) == len(dr.QUESTIONS) and all(x.source == "model" and x.method == "model" for x in res.answers)
    assert not any(x.status == dr.PENDING for x in res.answers)
    assert a["Q05"].status == dr.OK and "uygulanmaz" in a["Q05"].summary     # bloklarda uygulanmaz, KART'ta uygun
    assert not any(f.source == "code" for x in res.answers for f in x.findings)
    sent = json.dumps([t for _s, t in rev.calls], ensure_ascii=False)
    assert "discrepancies" not in sent and "control_pins" not in sent and "code_findings" not in sent
    scopes = {t["scope"].get("block_id", "KART") for _s, t in rev.calls}
    assert "KART" in scopes and len(scopes) == len(doc["blocks"]) + 1
    per_call = {len(t["questions"]) for _s, t in rev.calls}
    assert max(per_call) < len(dr.QUESTIONS)                    # çıktı sınırına göre soru grupları
    assert all("uygulanmaz" in s for s, _t in rev.calls)
    # Sorular dışı uyumsuzluklar: parça grubu başına bir kez istenir, kartta olmayan refdes atılır.
    asked = [t for _s, t in rev.calls if t["report_other_issues"]]
    assert len(asked) == len(doc["blocks"]) and "other_issues" in asked[0]["response_template"]
    assert res.issues and all(i.source == "model" and i.block_id for i in res.issues)
    first = res.issues[0]
    assert first.severity == "high" and "QQ77" not in first.refs and "QQ77" in first.text and first.iid == "M001"
    assert len({(tuple(i.refs), i.kind) for i in res.issues}) == len(res.issues) == len(doc["blocks"])
    md = dr.markdown(res)
    assert "## Sorular dışındaki uyumsuzluklar" in md and "M001" in md
    assert any(r["qid"] == "M001" for r in dr.rows(res)) and dr.ReviewResult([]).to_dict()["other_issues"] == []
    # Sentetik kartta bilerek boşta bırakılmış giriş pini modele "bağlantısız/başka parça yok" diye gider.
    assert a["Q33"].status == dr.BAD and a["Q33"].findings
    # Küçük bütçe: blok parça gruplarına bölünür, sonuçlar aynı.
    small = AllReviewer()
    res2 = dr.run_all_model_review(doc, DesignReviewSettings(report_language="tr"), board, client=small, budget_tokens=2_500,
                                   max_output_tokens=4096)
    assert len(small.calls) > len(rev.calls)
    assert any("part" in t["scope"] for _s, t in small.calls)
    assert {x.qid: x.status for x in res2.answers} == {x.qid: x.status for x in res.answers}
    # Durdurma: çağrı yok, bekleyen soru kalmaz.
    stopped = dr.run_all_model_review(doc, DesignReviewSettings(report_language="tr"), board, client=AllReviewer(), cancelled=lambda: True)
    assert stopped.calls == 0 and all(x.status == dr.UNKNOWN for x in stopped.answers)


def test_datasheet_pins_missing_from_netlist_go_to_model(analysed):
    doc, board, _ = analysed
    import copy
    ic = next(c for c in doc["components"] if c.get("datasheet_status") == "found" and c.get("category") == "ic"
              and len(c["pins"]) > 2)
    cut = copy.deepcopy(doc)
    cc = next(c for c in cut["components"] if c["refdes"] == ic["refdes"])
    gone = cc["pins"].pop(0)["pin"]
    view = dr.BoardView(cut, board, DesignReviewSettings(report_language="tr"))
    ds = dr._datasheet_entry(view, ic["refdes"], board)
    assert gone in [p["pin"] for p in ds["pins_not_in_netlist"]]


def test_hybrid_lists_analysis_discrepancies_as_other_issues(analysed):
    doc, board, _ = analysed
    res = dr.run_review(doc, DesignReviewSettings(report_language="tr"), board)
    assert len(res.issues) == len(doc["discrepancies"]) and all(i.source == "analiz" for i in res.issues)
    i = res.issues[0]
    assert i.iid == doc["discrepancies"][0]["id"] and i.netlist_evidence and i.refs
    assert "Karar:" in i.reasoning                      # modelin kararı gerekçede


def test_all_model_review_lists_analysis_discrepancies(analysed):
    """Kullanıcı isteği (2026-12-07): analiz dosyasındaki uyumsuzluklar da sorular dışı listesinde."""
    doc, board, _ = analysed
    res = dr.run_all_model_review(doc, DesignReviewSettings(report_language="tr"), board, client=AllReviewer(), budget_tokens=60_000)
    analiz = [i for i in res.issues if i.source == "analiz"]
    model = [i for i in res.issues if i.source == "model"]
    assert len(analiz) == len(doc["discrepancies"]) and model
    assert [i.iid for i in analiz] == [d["id"] for d in doc["discrepancies"]]
    assert res.issues[:len(analiz)] == analiz and "Karar:" in analiz[0].reasoning
    built, _ = dr.board_document(board, AppConfig())
    res2 = dr.run_all_model_review(built, DesignReviewSettings(report_language="tr"), board, client=AllReviewer(), budget_tokens=60_000)
    assert all(i.source == "model" for i in res2.issues)      # netlist'ten kurulan belgede analiz yok


def test_brs_dependent_questions_without_brs_are_evaluated_normally(analysed):
    """Kullanıcı kararı (2026-12-27): BRS yüklenmediyse BRS'ye bağımlı sorular BRS'siz değerlendirilir."""
    from pcb_analyzer.question_sheet import template_rows
    doc, board, _ = analysed
    rows = template_rows()[:6]
    rows[1] = {**rows[1], "brs": "Evet"}
    s = DesignReviewSettings(question_list=rows, report_language="tr")
    rev = AllReviewer()
    res = dr.run_all_model_review(doc, s, board, client=rev, budget_tokens=60_000)
    sent = {q["id"] for _, task in rev.calls for q in task["questions"]}
    assert {"Q01", "Q02", "Q03"} <= sent
    q2 = next(a for a in res.answers if a.qid == "Q02")
    assert q2.brs and q2.status == dr.OK and dr.BRS_NOT_LOADED in q2.summary
    assert any("BRS'siz değerlendirildi" in n for n in res.notes)
    row = next(r for r in dr.rows(res) if r["qid"] == "Q02")
    assert row["brs"] == "Evet" and "BRS'ye bağımlı" in dr.markdown(res)


def test_thinking_model_out_of_tokens_splits_questions(analysed):
    """Kullanıcı bildirimi (2026-12-10): düşünen model 27 soruluk grupta 32.256 çıktı token'ını düşünmeye harcadı,
    cevap yazmadı. Çağrı başına soru sınırlı; yine sığmazsa sorular ikiye bölünüp yeniden sorulur."""
    doc, board, _ = analysed

    class Thinker(AllReviewer):
        def chat(self, messages, json_mode=True, max_tokens=None):
            task = json.loads(messages[1]["content"])
            if "board_netlist" not in task and len(task["questions"]) > 3:
                self.calls.append((messages[0]["content"], task))
                res = FakeResult("", finish="length", completion=32_256)
                res.reasoning = "düşünce " * 1000
                return res
            return super().chat(messages, json_mode, max_tokens)

    rev = Thinker()
    res = dr.run_all_model_review(doc, DesignReviewSettings(report_language="tr"), board, client=rev, budget_tokens=60_000,
                                  max_output_tokens=32_256)
    sizes = [len(t["questions"]) for _s, t in rev.calls]
    assert max(sizes) <= dr.MAX_QUESTIONS_PER_CALL
    assert not any(a.status == dr.PENDING for a in res.answers)
    assert sum(a.status == dr.UNKNOWN for a in res.answers) == 0      # bölünen sorular cevaplandı
    assert any("ikiye bölünüp" in n for n in res.notes)
    assert not any("cevap metni yazmadı" in n for n in res.notes)
    issues_calls = [t for _s, t in rev.calls if t["report_other_issues"] and len(t["questions"]) <= 3]
    assert len(issues_calls) == len(doc["blocks"])                   # sorular dışı liste blok başına bir kez


def test_passive_value_from_description_and_card_scope_note(analysed):
    """Kullanıcı bildirimi (2026-12-10): değer alanı boş, tanımda 10K yazan dirençler için model "direnç değerleri
    verilmemiş" dedi. Değer tanımdan okunup modele açık yazılır; KART kapsamında parça değeri olmadığı söylenir."""
    import copy
    doc, board, _ = analysed
    cut = copy.deepcopy(doc)
    r = next(c for c in cut["components"] if c.get("type") == "Resistor" and len(c["pins"]) == 2)
    c = next(c for c in cut["components"] if c.get("type") == "Capacitor" and len(c["pins"]) == 2)
    r["value"], r["description"] = None, "RES,10K,1%,0.1W,0603"
    c["value"], c["description"] = None, "CAP,330PF,50V,C0G,0603"
    view = dr.BoardView(cut, None, DesignReviewSettings(report_language="tr"))
    e = dr._component_entry(view, r["refdes"])
    assert e["value"] == "10kΩ" and e["value_source"] == "description"
    assert dr._component_entry(view, c["refdes"])["value"] == "330 pF"
    net = r["pins"][0]["net"]
    other = next(x for x, _p in view.others(net, r["refdes"]))
    line = next(p for p in dr._component_entry(view, other)["pins"] if p.get("net") == net)
    if not view.is_rail(net):
        assert any(f"{r['refdes']}." in x and "(10kΩ)" in x for x in line["connection"])
    assert "uygulanmaz" in dr._card_scope(view)["note"]


def test_old_tp_part_number_removed_from_saved_question_list():
    """Kullanıcı isteği (2026-12-10): TP seri direnç sorusunda parça numarası olmayacak, yalnız 10 kΩ."""
    from pcb_analyzer.question_sheet import question_key
    old_q = ("Test point kullanılan hatlarda, ölçüm sırasında yanlış kısa devre riskini azaltmak için 10 kΩ seri "
             "direnç (10023677-457) kullanılmış mı?")
    data = {"design_review": {"tp_series_part_number": "10023677-457", "unchecked_questions": [question_key(old_q)],
                              "question_list": [{"category": "Test", "question": old_q, "criticality": "Hata/Orta",
                                                 "how_to_check": "direncin değerini ve parça numarasını "
                                                                 "(tp_series_part_number) kontrol et.",
                                                 "good_example": "TP20 → R120 10k (10023677-457) → ADC_CLK."}]}}
    r = AppConfig.from_dict(data).design_review
    row = r.question_list[0]
    assert "10023677" not in json.dumps(row, ensure_ascii=False) and "parça numarası" not in row["how_to_check"]
    assert row["question"].endswith("10 kΩ seri direnç kullanılmış mı?")
    assert r.unchecked_questions == [question_key(row["question"])]
    assert not hasattr(r, "tp_series_part_number")
    from pcb_analyzer.question_sheet import template_rows
    assert "10023677" not in json.dumps(template_rows(), ensure_ascii=False)


def test_dnp_parts_shown_to_model_but_marked(analysed):
    """Kullanıcı isteği (2026-12-11): dizili olmayan parçalar hesaba katılmaz ama modele gösterilir ve
    cevapta belirtilir (10 paralel kondansatörden 2'si dizili değilse)."""
    doc, board, _ = analysed
    dnp = {c["refdes"] for c in doc["components"] if c.get("populated") is False}
    assert dnp
    rev = AllReviewer()
    dr.run_all_model_review(doc, DesignReviewSettings(report_language="tr"), board, client=rev, budget_tokens=60_000)
    system = rev.calls[0][0]
    assert "DNP" in system and "parallel capacitance" in system
    blocks = [t["scope"] for _s, t in rev.calls if t["scope"]["scope"] == "blok"]
    shown = {d["refdes"] for sc in blocks for d in sc.get("dnp_parts", [])}
    assert shown and shown <= dnp
    assert all(d.get("populated") is False for sc in blocks for d in sc.get("dnp_parts", []))
    marks = [x for sc in blocks for c in sc["components"] for p in c["pins"] for x in p.get("dnp_on_net", [])]
    assert marks and all("[DNP, dizili değil]" in x for x in marks)
    conns = [x for sc in blocks for c in sc["components"] for p in c["pins"]
             if isinstance(p.get("connection"), list) for x in p["connection"]]
    assert not any(x.split(".")[0] in dnp for x in conns)       # hesaba girecek listede DNP yok


def test_pin_paths_cross_blocks_and_dnp_parts():
    """Kullanıcı bildirimi (2026-12-11): saat girişi DNP bir 0 Ω'un arkasında, kaynağı başka blokta; model "blok
    verisiyle kesinleştirilemez" dedi. Pin yolları kartın tamamında, DNP parçanın öbür ucuna da geçer."""
    parts = [
        comp("U1", "ic", {1: "CLK_IN", 2: "+3V3", 3: "GND"}, "B01"),
        comp("R1", "passive", {1: "CLK_IN", 2: "OSC_A"}, None, typ="Resistor", value="0R", populated=False),
        comp("R2", "passive", {1: "CLK_IN", 2: "OSC_B"}, "B01", typ="Resistor", value="33"),
        comp("Y1", "discrete", {1: "OSC_A", 2: "+3V3", 3: "GND"}, "B05"),
        comp("U9", "ic", {1: "OSC_B", 2: "+3V3", 3: "GND"}, "B06"),
    ]
    doc = doc_of(parts, RAILS)
    view = dr.BoardView(doc, None, DesignReviewSettings(report_language="tr"))
    paths = dr.board_paths(view, "U1", "CLK_IN")
    text = " | ".join(paths)
    assert "R1" in text and "[DNP, dizili değil]" in text and "Y1.1" in text and "[B05]" in text
    assert "R2" in text and "U9.1" in text and "[B06]" in text
    entry = dr._component_entry(view, "U1")
    pin1 = next(p for p in entry["pins"] if p["pin"] == "1")
    assert pin1["paths"] == paths and "R1.1" in pin1["dnp_on_net"][0]
    assert dr.board_paths(view, "U1", "+3V3") == []                 # raylar izlenmez
    assert "WHOLE board" in dr.SYSTEM_REVIEW_ALL


def test_pin_paths_continue_past_resistor_to_bare_net():
    """Kullanıcı bildirimi (2026-12-17): RST → R1 → /N$77075 → R2 → 3V3_ADJ; yol R1'de bitiyordu, model
    "/N$77075 başka yere bağlı değil" dedi."""
    parts = [
        comp("U1", "ic", {1: "RST", 2: "+3V3", 3: "GND"}, "B01"),
        comp("R1", "passive", {1: "RST", 2: "/N$77075"}, "B01", typ="Resistor", value="1k"),
        comp("R2", "passive", {1: "/N$77075", 2: "3V3_ADJ"}, "B01", typ="Resistor", value="10k"),
        comp("U5", "ic", {1: "3V3_ADJ", 2: "+3V3", 3: "GND"}, "B02"),
        comp("R3", "passive", {1: "RST", 2: "/N$9"}, "B01", typ="Resistor", value="1k"),
        comp("C3", "passive", {1: "/N$9", 2: "GND"}, "B01", typ="Capacitor", value="100nF"),
        comp("R4", "passive", {1: "RST", 2: "/N$8"}, "B01", typ="Resistor", value="1k"),
    ]
    view = dr.BoardView(doc_of(parts, RAILS), None, DesignReviewSettings(report_language="tr"))
    paths = dr.board_paths(view, "U1", "RST")
    assert any("R1" in p and "/N$77075" in p and "R2" in p and "U5.1" in p for p in paths), paths
    assert any("/N$9 (net'te: C3.1" in p for p in paths), paths
    assert any("/N$8 (net'te başka parça yok)" in p for p in paths), paths
    chain = [comp("U1", "ic", {1: "A0", 2: "+3V3", 3: "GND"}, "B01")]
    chain += [comp(f"R{i}", "passive", {1: f"A{i - 1}", 2: f"A{i}"}, "B01", typ="Resistor", value="1k")
              for i in range(1, 7)]
    long = dr.board_paths(dr.BoardView(doc_of(chain, RAILS), None, DesignReviewSettings(report_language="tr")), "U1", "A0")
    assert len(long) == 1 and "kesildi" in long[0] and "R4 (1k)" in long[0] and "R5 (1k)" not in long[0]


class StageReviewer(AllReviewer):
    """1. aşamada Q01 belirsiz ("başka blokta olabilir") ama uygun, Q02 kısmen; 2. aşamada ikisi de uygun.
    ``need`` verilirse 2. aşamanın ilk çağrısında o parçanın datasheet'i istenir."""
    def __init__(self, need=None, stage2=None):
        super().__init__()
        self.need = need
        self.stage2 = stage2 or {}

    def chat(self, messages, json_mode=True, max_tokens=None):
        task = json.loads(messages[1]["content"])
        if "board_netlist" in task:
            self.board_calls.append((messages[0]["content"], task))
            body = {"answers": [{"id": q["id"], "status": self.stage2.get(q["id"], "uygun"),
                                 "reasoning": "kart geneli: kaynak bulundu", "findings": []} for q in task["questions"]]}
            if self.need and len(self.board_calls) == 1:
                body["need_datasheets"] = [self.need, "QQ99"]
            return FakeResult(json.dumps(body, ensure_ascii=False))
        self.calls.append((messages[0]["content"], task))
        out = []
        for q in task["questions"]:
            if q["id"] == "Q01" and task["scope"].get("block_id"):
                out.append({"id": "Q01", "status": "uygun", "findings": [],
                            "reasoning": "Saat kaynağının başka blokta olup olmadığı bu blok verisiyle belirlenemez."})
            elif q["id"] == "Q02" and task["scope"].get("block_id"):
                out.append({"id": "Q02", "status": "kismen", "reasoning": "eksik", "findings": [
                    {"text": "kaynak görünmüyor", "refs": [self.ref]}]})
            else:
                out.append({"id": q["id"], "status": "uygun", "reasoning": "tamam", "findings": []})
        return FakeResult(json.dumps({"answers": out}, ensure_ascii=False))


def _ds_refs(doc):
    return [c["refdes"] for c in doc["components"] if c.get("datasheet_status") == "found"
            and c.get("category") != "passive"]


def test_board_stage_reasks_uncertain_questions_with_whole_board(analysed):
    """Kullanıcı kararı (2026-12-11): "uygun değil"/"kısmen"/"değerlendirilemedi" ya da "başka blokta olabilir"
    diyen sorular kartın tamamıyla bir kez daha sorulur; karar 1. aşamanın yerine geçer."""
    doc, board, _ = analysed
    refs = _ds_refs(doc)
    rev = StageReviewer()
    rev.ref = refs[0]
    res = dr.run_all_model_review(doc, DesignReviewSettings(report_language="tr"), board, client=rev, budget_tokens=60_000)
    asked = {q["id"] for _s, t in rev.board_calls for q in t["questions"]}
    assert asked == {"Q01", "Q02"}                       # uygun ve kesin olanlar yeniden sorulmaz
    task = rev.board_calls[0][1]
    bn = task["board_netlist"]
    assert set(bn["parts"]) == {c["refdes"] for c in doc["components"]}          # kartın tamamı
    dnp = next(c["refdes"] for c in doc["components"] if c.get("populated") is False)
    assert "[DNP, dizili değil]" in bn["parts"][dnp]
    pins = sum(len(v.split()) for v in bn["nets"].values()) + sum(len(r["pins"].split()) for r in bn["rails"].values())
    assert pins == sum(1 for c in doc["components"] for p in c["pins"] if p.get("net"))   # hiçbir bağlantı kırpılmaz
    assert {d["mpn"] for d in task["datasheet_digests"]} >= {doc_c["mpn"] for doc_c in doc["components"]
                                                          if doc_c["refdes"] in refs and doc_c.get("mpn")}
    q2 = next(q for _s, t in rev.board_calls for q in t["questions"] if q["id"] == "Q02")
    assert q2["stage1"] and all(s["status"] != "uygulanmaz" for s in q2["stage1"])
    sent = {r for _s, t in rev.board_calls for d in t["datasheets"] for r in d["refdes"]}
    assert rev.ref in sent                               # 1. aşama bulgusundaki parçanın tam datasheet'i
    assert "kartta yok" in rev.board_calls[0][0]
    a = {x.qid: x for x in res.answers}
    assert a["Q02"].status == dr.OK and "1. aşama: Kısmen" in a["Q02"].summary
    assert a["Q02"].model_notes[0].startswith("Kart geneli") and any(n.startswith("1. aşama") for n in a["Q02"].model_notes)
    assert not a["Q02"].findings
    assert any("Q02: Kısmen → Uygun" in n for n in res.notes)
    # Kapatılabilir (kütüphane): 2. aşama yok.
    off = StageReviewer()
    off.ref = refs[0]
    res2 = dr.run_all_model_review(doc, DesignReviewSettings(report_language="tr"), board, client=off, budget_tokens=60_000,
                                   whole_board=False)
    assert not off.board_calls and {x.qid: x for x in res2.answers}["Q02"].status == dr.PARTIAL


def test_board_stage_model_requests_datasheet(analysed):
    """Model eksik datasheet'i ``need_datasheets`` ile ister; kod ekleyip yeniden sorar."""
    doc, board, _ = analysed
    refs = _ds_refs(doc)
    mpn = {c["refdes"]: c.get("mpn") for c in doc["components"]}
    need = next(r for r in refs if mpn[r] != mpn[refs[0]])
    rev = StageReviewer(need=need)
    rev.ref = refs[0]
    res = dr.run_all_model_review(doc, DesignReviewSettings(report_language="tr"), board, client=rev, budget_tokens=60_000)
    first = {r for d in rev.board_calls[0][1]["datasheets"] for r in d["refdes"]}
    later = {r for _s, t in rev.board_calls[1:] for d in t["datasheets"] for r in d["refdes"]}
    assert need not in first and need in later and any("datasheet istedi, eklenip" in n for n in res.notes)
    assert any("QQ99" not in n for n in res.notes)
    assert {x.qid: x for x in res.answers}["Q02"].status == dr.OK


def test_board_stage_splits_datasheets_and_skips_when_board_too_big(analysed, monkeypatch):
    doc, board, _ = analysed
    refs = _ds_refs(doc)
    view = dr.BoardView(doc, board, DesignReviewSettings(report_language="tr"))
    st = dr._BoardStage(view, DesignReviewSettings(report_language="tr"), board, 60_000, 3.0, 8192, {}, [])
    keys = {st.ds_key[r] for r in refs}
    sizes = sorted(st.est(st.ds(k)) for k in keys)
    assert len(sizes) >= 2
    # Bütçe: kart + soru + en büyük datasheet sığar, hepsi birden sığmaz → datasheet'ler çağrılara bölünür.
    item = {"id": "Q01", "question": "?", "stage1": []}
    budget = st.base_tokens + st.est([item]) + 500 + sizes[-1] + 10
    st.budget = budget
    calls = st.plan([(item, keys)])
    assert len(calls) > 1 and all(c["part"] for c in calls)
    assert sorted(k for c in calls for k in c["keys"]) == sorted(keys)        # hiçbir datasheet kaybolmaz
    assert any("çağrıya bölündü" in n for n in st.notes)
    # Tek başına sığmayan datasheet: gönderilemedi diye yazılır.
    st.notes, st.budget = [], st.base_tokens + st.est([item]) + 500 + sizes[0] + 5
    calls = st.plan([(item, keys)])
    assert calls[0]["not_sent"] and any("gönderilemedi" in n for n in st.notes)
    # "uygun" çıkıp gönderilemeyen datasheet'e dayanan soru "kısmen" olur; en kötü durum birleşir.
    assert dr._stage2_status([{"status": "uygun"}, {"status": "uygun_degil"}]) == dr.BAD
    # Kart girdi bütçesine sığmazsa 2. aşama yapılmaz.
    monkeypatch.setattr(dr, "BOARD_NETLIST_SHARE", 0.001)
    rev = StageReviewer()
    rev.ref = refs[0]
    res = dr.run_all_model_review(doc, DesignReviewSettings(report_language="tr"), board, client=rev, budget_tokens=60_000)
    assert not rev.board_calls and any("2. aşama) yapılmadı" in n for n in res.notes)


def test_board_stage_downgrades_ok_based_on_unsent_datasheet(analysed, monkeypatch):
    doc, board, _ = analysed
    refs = _ds_refs(doc)
    rev = StageReviewer()
    rev.ref = refs[0]

    def plan(self, entries, depth=0):
        return [{"items": [it], "keys": [], "depth": depth, "not_sent": [refs[0]], "part": None} for it, _k in entries]
    monkeypatch.setattr(dr._BoardStage, "plan", plan)
    orig = rev.chat

    def chat(messages, json_mode=True, max_tokens=None):
        res = orig(messages, json_mode, max_tokens)
        task = json.loads(messages[1]["content"])
        if "board_netlist" in task:
            assert task["datasheets_not_sent"] == [refs[0]]
            body = json.loads(res.content)
            for x in body["answers"]:
                x["reasoning"] = f"{refs[0]} beslemesi uygun"
            return FakeResult(json.dumps(body, ensure_ascii=False))
        return res
    rev.chat = chat
    res = dr.run_all_model_review(doc, DesignReviewSettings(report_language="tr"), board, client=rev, budget_tokens=60_000)
    q = {x.qid: x for x in res.answers}["Q02"]
    assert q.status == dr.PARTIAL and "Gönderilemeyen datasheet" in q.summary


def test_issues_only_review_asks_no_questions(analysed, tmp_path):
    """Kullanıcı isteği (2026-12-16): yüklenen sorular olmadan yalnız sorular dışı uyumsuzluklar."""
    doc, board, _ = analysed
    rev = AllReviewer()
    res = dr.run_issues_review(doc, DesignReviewSettings(report_language="tr"), board, client=rev, budget_tokens=60_000)
    assert res.answers == [] and rev.calls and not rev.board_calls
    assert all(task["questions"] == [] and task["report_other_issues"] for _, task in rev.calls)
    assert all(task["scope"]["scope"] == "blok" for _, task in rev.calls)     # KART kapsamı yok
    assert all(system == dr.SYSTEM_REVIEW_ISSUES for system, _ in rev.calls)
    analiz = [i for i in res.issues if i.source == "analiz"]
    model = [i for i in res.issues if i.source == "model"]
    assert len(analiz) == len(doc["discrepancies"]) and model and model[0].iid == "M001"
    assert all(i.block_id for i in model) and all("QQ77" not in i.refs for i in model)
    assert "Yalnız uyumsuzluk kontrolü" in dr.markdown(res)
    written = dr.write_outputs(res, tmp_path)
    assert all(p.exists() for p in written)


def test_assess_impacts_and_functional_impact_list():
    """Kartın işlevini etkileyen bulgular (kullanıcı isteği, 2026-12-16): model karar verir, eksik cevapta düzeltme."""
    assert dr._impact({"affects_function": "Evet", "impact": "çıkış yok"}) == (True, "çıkış yok")
    assert dr._impact({"affects_function": False, "impact": "x"}) == (False, "")
    assert dr._impact({"impact": "x"}) == (None, "")
    bad = dr.Answer("Q01", "G", "Soru", "model", status=dr.BAD,
                    findings=[dr.Finding("U1 EN boşta", ["U1"], "B01", "model", affects_function=True,
                                         impact="U1 açılmaz"), dr.Finding("küçük", ["R1"], "B01", "model")])
    ok = dr.Answer("Q02", "G", "Soru", "model", status=dr.OK,
                   findings=[dr.Finding("uygun", ["U1"], "B01", "model", affects_function=True, impact="-")])
    issues = [dr.Issue("D001", "floating_pin", "U2 pin 3 boşta", ["U2"], "B02"),
              dr.Issue("D002", "pin_count_mismatch", "U3 pin sayısı", ["U3"])]
    res = dr.ReviewResult([bad, ok], "k", "a.json", "m", issues=issues)

    class Client:
        def __init__(self):
            self.n = 0

        def chat(self, messages, json_mode=False):
            self.n += 1
            assert messages[0]["content"] == dr.SYSTEM_IMPACT
            if self.n == 1:          # D002 eksik: düzeltme turu
                body = {"impacts": [{"id": "D001", "affects_function": True, "impact": "U2 yanlış okur"}]}
            else:
                body = {"impacts": [{"id": "D002", "affects_function": "hayır"}]}
            return type("R", (), {"content": json.dumps(body, ensure_ascii=False), "finish_reason": "stop",
                                  "reasoning": "", "usage": None})()

    client = Client()
    assert dr.assess_impacts(res, client) == 2
    assert issues[0].affects_function is True and issues[0].impact == "U2 yanlış okur"
    assert issues[1].affects_function is False
    imp = res.functional_impacts()
    assert [(x["id"], x.get("finding")) for x in imp] == [("Q01", 1), ("D001", None)]   # uygun soru girmez
    assert "functional_impacts" in res.to_dict()
    md = dr.markdown(res)
    assert "## Kartın işlevini etkileyen bulgular" in md and "U2 yanlış okur" in md


def test_datasheet_folder_without_netlist(analysed):
    """Kullanıcı kararı (2026-12-17): sayfada netlist yok; datasheet klasörü analiz dosyasının MPN'leriyle eşleşir."""
    doc, board, tmp = analysed
    folder = dr.DatasheetFolder(doc, tmp / "in" / "datasheets" if (tmp / "in" / "datasheets").exists()
                                else next(p for p in (tmp / "in").iterdir() if p.is_dir()))
    assert dr.same_board(doc, folder) and folder.file_count and folder.matches
    passive = {c["refdes"] for c in doc["components"] if c.get("category") == "passive"}
    assert not passive & set(folder.matches)
    stripped = json.loads(json.dumps(doc))
    for c in stripped["components"]:
        c.pop("datasheet", None)
        c["datasheet_status"] = "missing"
    out, notes = dr.with_board_datasheets(stripped, folder)
    assert notes and any(c.get("datasheet_source") == "review_datasheet_dir" for c in out["components"])
    res = dr.run_all_model_review(out, DesignReviewSettings(report_language="tr"), folder, client=AllReviewer(), budget_tokens=60_000,
                                  max_output_tokens=4096)
    assert res.answers and not any("netlist'i yüklü değil" in n for n in res.notes)


def test_connector_bias_rule_in_review_prompts():
    for p in (dr.SYSTEM_REVIEW_ALL, dr.SYSTEM_REVIEW_ISSUES, dr.SYSTEM_REVIEW_BOARD):
        assert dr.CONNECTOR_BIAS_RULE in p
        assert "affects_function" in p
    assert "karşı kartta olabilir" in dr.CONNECTOR_BIAS_RULE
    assert "parts driven by that signal" in dr.CONNECTOR_BIAS_RULE
    assert "FPGA / MCU" in dr.CONNECTOR_BIAS_RULE                      # kullanıcı isteği, 2026-12-18


def test_connector_fed_bias_findings_are_warnings_not_errors():
    """Kullanıcı kararı (2026-12-18): konnektörden gelen girişte (FPGA/MCU dahil, bütün girişler) eksik
    pull-up/pull-down uyarıdır: "UYARI:" ile yazılır, tek başına "uygun değil" yapmaz, en çok "kısmen"."""
    warn = {"text": "Sinyal J5.3'ten geliyor; pull-up karşı kartta olabilir.", "refs": ["U1.3"], "warning": True}
    obj = {"answers": [
        {"id": "Q01", "status": "uygun_degil", "reasoning": "r", "findings": [warn]},
        {"id": "Q02", "status": "uygun_degil", "reasoning": "r",
         "findings": [warn, {"text": "U1 beslemesi yok", "refs": ["U1"]}]},
        {"id": "Q03", "status": "uygun_degil", "findings": [{"text": "UYARI: J2.1'den geliyor", "refs": []}]}]}
    got, errors = dr._parse_answers(obj, {"Q01", "Q02", "Q03"}, {"U1"})
    assert not errors
    assert got["Q01"]["status"] == dr.PARTIAL and "kısmen" in got["Q01"]["reasoning"]
    assert got["Q01"]["findings"][0]["text"].startswith("UYARI: Sinyal J5.3")
    assert got["Q02"]["status"] == dr.BAD                     # uyarı dışında gerçek bulgu var
    assert got["Q03"]["status"] == dr.PARTIAL and got["Q03"]["findings"][0]["text"].count("UYARI") == 1
    assert "WARNING, not an error" in dr.CONNECTOR_BIAS_RULE and "UYARI:" in dr.CONNECTOR_BIAS_RULE


def test_english_review_localizes_prompts_and_code_texts(analysed):
    """Kullanıcı isteği (2026-12-22): "kontrol baştan İngilizce". İstemler İngilizce cevap ister (Türkçe örnek ve
    şablonlar çevrilir), kodun yazdığı metinler İngilizce; Excel soruları değişmez."""
    from pcb_analyzer.lang import T, localize_prompt, use_lang

    doc, board, _ = analysed
    seen = []

    class Rev(AllReviewer):
        def chat(self, messages, json_mode=True, max_tokens=None):
            seen.append(messages)
            for const in (dr.SYSTEM_REVIEW_ALL, dr.SYSTEM_REVIEW_ISSUES, dr.SYSTEM_REVIEW_BOARD, dr.SYSTEM_IMPACT):
                if messages[0]["content"] == localize_prompt(const, "en"):
                    messages = [dict(messages[0], content=const)] + messages[1:]
            return super().chat(messages, json_mode, max_tokens)

    res = dr.run_all_model_review(doc, DesignReviewSettings(), board, client=Rev(), budget_tokens=60_000,
                                  max_output_tokens=4096)
    assert seen and all("in Turkish" not in m[0]["content"] and "in English" in m[0]["content"] for m in seen)
    assert all("Türkçe" not in m[1]["content"] for m in seen)            # cevap şablonları da İngilizce
    assert "WARNING:" in localize_prompt(dr.SYSTEM_REVIEW_ALL, "en") and "UYARI:" not in localize_prompt(
        dr.SYSTEM_REVIEW_ALL, "en")
    a = {x.qid: x for x in res.answers}
    assert a["Q05"].summary.startswith("Model evaluated") and a["Q01"].question == dr.QUESTIONS[0].text
    assert any(i.reasoning.startswith("Decision: ") for i in res.issues if i.source == "analiz")
    with use_lang("en"):
        got, _ = dr._parse_answers({"answers": [{"id": "Q1", "status": "not_ok", "findings": [
            {"text": "J5.3 floating", "refs": ["U1"], "warning": True}]}]}, {"Q1"}, {"U1"})
        assert got["Q1"]["findings"][0]["text"].startswith("WARNING: ") and got["Q1"]["status"] == dr.PARTIAL
        assert "[code:" in got["Q1"]["reasoning"] and T("a", "b") == "b"
    assert dr._is_warning({}, "WARNING: x") and dr._is_warning({}, "UYARI: x")
    assert localize_prompt("All text values in Turkish", "tr") == "All text values in Turkish"


def test_parse_answers_reads_label_only_for_failed_questions():
    """Checklist etiketi (kullanıcı kararı, 2026-12-22): yalnız uygun değil / kısmen cevapta okunur."""
    got, errors = dr._parse_answers({"answers": [
        {"id": "Q1", "status": "uygun_degil", "label": "Kritik", "reasoning": "r"},
        {"id": "Q2", "status": "uygun", "label": "kritik", "reasoning": "r"},
        {"id": "Q3", "status": "kismen", "label": "uyarı", "reasoning": "r"}]}, {"Q1", "Q2", "Q3"}, set())
    assert not errors and [got[q]["label"] for q in ("Q1", "Q2", "Q3")] == ["kritik", "", "warning"]
    assert "label" in dr.SYSTEM_REVIEW_ALL and "\"kritik\"" in dr.SYSTEM_REVIEW_BOARD
    assert "label" in dr.RESPONSE_TEMPLATE_ALL["answers"][0]
