"""Kart hakkında soru-cevap: soru çözümleme, bağlam seçimi, cevap denetimi (sahte sunucuyla)."""
import json
from outfiles import merged as merged_path, model_json, named  # noqa: F401

import pytest

from fake_llm import FakeResult, ScriptedClient, responder
from mock_llm_server import MockLLMServer
from pcb_analyzer import cli
from pcb_analyzer.chat import BoardKnowledge, ChatSession, load_board_info, net_short
from pcb_analyzer.config import AppConfig, ModelConfig
from pcb_analyzer.llm.client import LLMClient
from synthetic import small_board
from test_end_to_end import config_for, write_board


@pytest.fixture(scope="module")
def analysed(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("chat")
    nl, ds = write_board(tmp / "in", small_board)
    with MockLLMServer(responder=responder) as srv:
        result = cli.run_all(nl, ds, tmp / "out", config_for(srv.url, ("good", "good", "good")),
                             ["model1", "model2"], log=lambda *_: None)
    doc = load_board_info(merged_path(tmp / "out"))
    return doc, result["board"], tmp


@pytest.fixture
def kb(analysed):
    doc, board, _ = analysed
    return BoardKnowledge(doc, board)


def test_find_mentions(kb):
    m = kb.find_mentions("u4'ün görevi ne, U4in 3. pini nereye gider? R1 ve C7 de var mı?")
    assert m.refdes == ["U4", "R1", "C7"] and not m.not_found
    m = kb.find_mentions("+5V_A ile -5V rayına bağlı entegreler? B02 bloğu")
    assert m.nets == ["+5V_A", "-5V"]            # '+5V_A' içindeki '+5V' ayrıca sayılmaz
    assert m.blocks == ["B02"] and "power" in m.topics
    m = kb.find_mentions("U99 ne iş yapar?")
    assert m.not_found == ["U99"] and not m.refdes
    assert kb.find_mentions("Kartın genel işlevi ne?").topics == ["general"]
    assert kb.find_mentions("Arıza olursa neyi ölçeyim?").topics == ["test", "fault"]
    assert kb.find_mentions("3V3 ve SIG_IN").nets == ["3V3", "SIG_IN"]
    assert net_short("/ANALOG/VREF") == "VREF" and net_short("GND") == "GND"


def test_component_context_uses_exact_connectivity(kb, analysed):
    doc, board, _ = analysed
    ctx = kb.component_context("U4", with_datasheet=True)
    nl = board.netlist
    by_pin = {p["pin"]: p for p in ctx["pins"]}
    for pin in nl.components["U4"].pins:
        entry = by_pin[pin.pin]
        assert entry["net"] == pin.net
        if pin.net in kb.rails:
            assert "connected_to" not in entry and entry["connection_count"] == len(kb.net_members[pin.net])
        else:
            expected = {f"{r}.{p}" for r, p in nl.nets[pin.net].members if r != "U4"}
            assert {x.split(" ")[0] for x in entry["connected_to"]} == expected
    assert any("(Capacitor)" in x for p in ctx["pins"] for x in p.get("connected_to", []))
    assert {d["refdes"] for d in ctx["discrepancies"]} == {"U4"}
    assert ctx["datasheet"]["pins"] and ctx["block_name"]
    # Başka kartın analiz dosyası: datasheet eklenmez.
    other = dict(doc, meta=dict(doc["meta"], netlist_hash="sha256:baska"))
    assert "datasheet" not in BoardKnowledge(other, board).component_context("U4", True)


def test_net_and_topic_context(kb):
    net = kb.net_context("CTRL_A")
    assert {c.split(" ")[0] for c in net["connections"]} == {f"{r}.{p}" for r, p in kb.net_members["CTRL_A"]}
    assert net["test_points"] == ["TP7"] and net["blocks"]
    power = kb.topic_context("power", kb.find_mentions("besleme"))
    assert {r["net"] for r in power["verified_rails"]} == set(kb.rails)
    dnp = kb.topic_context("dnp", kb.find_mentions("dnp"))
    assert {d["refdes"] for d in dnp["dnp_components"]} == {c["refdes"] for c in kb.comps.values()
                                                             if not c["populated"]}


def test_build_context_respects_budget(kb):
    m = kb.find_mentions("U4, U3, U2 ve B01 nedir?")
    full, omitted = kb.build_context(m, 100_000)
    assert not omitted and [c["refdes"] for c in full["components"]] == ["U4", "U3", "U2"]
    assert "datasheet" in full["components"][0] and full["blocks"][0]["block_id"] == "B01"
    base = len(json.dumps({"board": kb.overview()}, ensure_ascii=False)) / 3
    tight, omitted = kb.build_context(m, int(base) + 600)
    assert omitted and tight["omitted_for_size"] == omitted
    assert all("datasheet" not in c for c in tight.get("components", []))
    # Hiçbir şey bulunamazsa genel özet verilir.
    ctx, _ = kb.build_context(kb.find_mentions("merhaba"), 100_000)
    assert ctx["topics"][0]["topic"] == "general"


def test_unknown_refdes_check(kb):
    assert kb.unknown_refdes("U4 ve U999 bağlı; C0G kondansatör, B02 bloğu, CTRL_A, R1'in ucu") == ["U999"]
    assert kb.unknown_refdes("u999 küçük harf sayılmaz") == []


def test_session_with_mock_server(kb):
    with MockLLMServer(responder=responder) as srv:
        client = LLMClient(ModelConfig(api_url=srv.url, model_name="good", max_retries=0), None)
        session = ChatSession(kb)
        t1 = session.ask("U4 nereye bağlı?", client, context_window=128_000)
        assert "U4.4 -> -5V" in t1.answer and t1.mentions.refdes == ["U4"] and not t1.warnings
        t2 = session.ask("Peki görevi ne?", client, context_window=128_000)   # devam sorusu
        assert t2.mentions.inherited and t2.mentions.refdes == ["U4"] and "U4" in t2.answer
        sent = srv.requests[-1]["body"]
        assert "response_format" not in sent                                     # düz metin cevap
        roles = [m["role"] for m in sent["messages"]]
        assert roles == ["system", "user", "assistant", "user"]
        assert sent["messages"][1]["content"] == "U4 nereye bağlı?"               # geçmişte bağlam yok
        t3 = session.ask("Kartın besleme noktaları neler?", client, context_window=128_000)
        assert not t3.mentions.inherited and "-5V" in t3.answer
        t4 = session.ask("U99 ne iş yapar?", client, context_window=128_000)
        assert "U99 bu kartta yok" in t4.answer and not t4.warnings          # sorulanı "yok" demek hata değil
        assert "topics" not in json.loads(srv.requests[-1]["body"]["messages"][-1]["content"])["board_data"]
        client.model.model_name = "hallucin"
        t5 = session.ask("U3 nedir?", client, context_window=128_000)
        assert any("U999" in w for w in t5.warnings)
    md = session.transcript_markdown()
    assert md.count("**Soru:**") == 5 and "önceki sorudan devam" in md and "U999" in md
    session.clear()
    assert session.turns == []


def test_truncated_and_empty_answers(kb):
    client = ScriptedClient([FakeResult("U4 bir anahtar", finish="length"), FakeResult("  ")])
    session = ChatSession(kb)
    assert any("kesildi" in w for w in session.ask("U4?", client, 128_000).warnings)
    assert "boş cevap" in session.ask("U4?", client, 128_000).answer


def test_load_board_info_rejects_other_json(tmp_path):
    bad = tmp_path / "x.json"
    bad.write_text('{"a": 1}', encoding="utf-8")
    with pytest.raises(ValueError, match="kart bilgi"):
        load_board_info(bad)


def _path_doc():
    """Regülatör PH → L1 → FB3 → 5V; op-amp geri besleme direnci; çekme direnci; DNP ferrit; kondansatör."""
    def comp(ref, typ, cat, pins, value=None, populated=True, block="B01"):
        return {"refdes": ref, "type": typ, "category": cat, "value": value, "populated": populated,
                "block_id": block, "pins": [{"pin": str(i), "net": n} for i, n in enumerate(pins, 1)]}
    comps = [
        comp("U5", "Regulator", "ic", ["VIN_12V", "SW", "GND", "EN5"]),
        comp("L1", "Inductor", "passive", ["SW", "N_L1"], "10uH"),
        comp("FB3", "FerriteBead", "passive", ["N_L1", "5V"], "600R@100MHz"),
        comp("C9", "Capacitor", "passive", ["SW", "BOOT"], "100nF"),
        comp("R20", "Resistor", "passive", ["EN5", "3V3"], "10k"),
        comp("U2", "Op-Amp", "ic", ["OUTA", "INA-", "INA+", "5V", "GND"], block="B02"),
        comp("R12", "Resistor", "passive", ["OUTA", "INA-"], "10k", block="B02"),
        comp("R13", "Resistor", "passive", ["INA-", "SIG"], "1k", block="B02"),
        comp("J1", "Connector", "connector", ["SIG", "GND"], block="B02"),
        comp("FB9", "FerriteBead", "passive", ["OUTA", "OUT_F"], populated=False, block="B02"),
        comp("U7", "ADC", "ic", ["OUT_F", "5V", "GND"], block="B02"),
    ]
    rails = [{"net": "5V", "type": "positive_supply", "nominal_voltage": 5.0},
             {"net": "3V3", "type": "positive_supply", "nominal_voltage": 3.3},
             {"net": "VIN_12V", "type": "positive_supply", "nominal_voltage": 12.0},
             {"net": "GND", "type": "ground", "nominal_voltage": 0.0}]
    blocks = [{"block_id": "B01", "name": "5V buck", "function": "12V'tan 5V üretir", "signal_flow": "VIN → U5 → L1 → 5V",
               "components": ["U5", "L1", "FB3", "C9", "R20"]},
              {"block_id": "B02", "name": "Analog ön kat", "function": "SIG yükseltilir",
               "components": ["U2", "R12", "R13", "J1", "FB9", "U7"]}]
    return {"meta": {}, "components": comps, "blocks": blocks, "verified_rails": rails, "discrepancies": [],
            "test_knowledge": {}}


def test_series_paths_follow_inductor_and_ferrite_to_rail():
    """Kullanıcı bildirimi 2026-11-13: PH → bobin → ferrit → 5V yolu ilk soruda görülmüyordu."""
    kb = BoardKnowledge(_path_doc())
    pins = {p["pin"]: p for p in kb.component_context("U5", False)["pins"]}
    assert pins["2"]["path"] == ["→ L1 (10uH) → FB3 (600R@100MHz) → 5V (ray, 5 V)"]   # PH/SW
    assert pins["4"]["path"] == ["→ R20 (10k) → 3V3 (ray, 3.3 V)"]                    # çekme direnci: dirençte durur
    assert pins["1"]["rail_voltage"] == 12.0 and "path" not in pins["1"]               # ray pini
    assert all("C9" not in x for x in pins["2"]["path"])                               # kondansatörden geçmez


def test_series_paths_stop_at_resistor_and_dnp():
    kb = BoardKnowledge(_path_doc())
    pins = {p["pin"]: p for p in kb.component_context("U2", False)["pins"]}
    out = pins["1"]["path"]
    assert "→ R12 (10k) → INA-: U2.2 (Op-Amp)" not in out          # kendi pinine dönen yol: U2 atlanır
    assert "→ R12 (10k) → INA-: U2.2 (aynı parçanın pini)" in out    # geri besleme: kendi pininde durur
    assert not any("J1" in x or "SIG" in x for x in out)            # R12 → R13 → J1 zinciri izlenmez
    assert "→ FB9 (FerriteBead) [DNP, dizili değil] → OUT_F" in out  # DNP ferrit: yol açık, U7'ye gidilmez


def test_series_paths_continue_past_resistor_to_bare_net():
    """Kullanıcı bildirimi (2026-12-17): RST → R1 → /N$77075 → R2 → 3V3_ADJ; yol R1'de bitiyordu."""
    doc = _path_doc()
    def comp(ref, typ, cat, pins, value=None):
        return {"refdes": ref, "type": typ, "category": cat, "value": value, "populated": True, "block_id": "B01",
                "pins": [{"pin": str(i), "net": n} for i, n in enumerate(pins, 1)]}
    doc["components"] += [comp("U9", "Supervisor", "ic", ["RST", "3V3", "GND"]),
                          comp("R1", "Resistor", "passive", ["RST", "/N$77075"], "1k"),
                          comp("R2", "Resistor", "passive", ["/N$77075", "3V3_ADJ"], "10k"),
                          comp("U8", "Regulator", "ic", ["3V3_ADJ", "5V", "GND"]),
                          comp("R3", "Resistor", "passive", ["RST", "/N$9"], "1k"),
                          comp("C3", "Capacitor", "passive", ["/N$9", "GND"], "100nF")]
    kb = BoardKnowledge(doc)
    out = {p["pin"]: p for p in kb.component_context("U9", False)["pins"]}["1"]["path"]
    assert "→ R1 (1k) → /N$77075 → R2 (10k) → 3V3_ADJ: U8.1 (Regulator)" in out, out
    assert "→ R3 (1k) → /N$9 (net'te: C3.1 (Capacitor))" in out, out


def test_component_blocks_added_once():
    kb = BoardKnowledge(_path_doc())
    ctx, omitted = kb.build_context(kb.find_mentions("U5 ve L1 nedir, U2?"), 100_000)
    assert not omitted
    assert [b["block_id"] for b in ctx["component_blocks"]] == ["B01", "B02"]
    assert ctx["component_blocks"][0]["signal_flow"] == "VIN → U5 → L1 → 5V"
    ctx, _ = kb.build_context(kb.find_mentions("B01 bloğunda U5"), 100_000)
    assert "component_blocks" not in ctx and ctx["blocks"][0]["block_id"] == "B01"   # blok zaten tam verildi


def _review(doc):
    return {"board": "kart", "netlist_hash": doc["meta"]["netlist_hash"], "model": "model1",
            "counts": {"uygun_degil": 1, "uygun": 1},
            "classified": {"Hata/Yüksek": ["Q02"]},
            "answers": [
                {"qid": "Q01", "group": "Güç", "question": "Dekuplaj var mı?", "status": "uygun",
                 "status_label": "Uygun", "summary": "Var.", "findings": []},
                {"qid": "Q02", "group": "Bağlantı", "question": "Boştaki giriş var mı?", "status": "uygun_degil",
                 "status_label": "Uygun değil", "criticality": "Hata/Yüksek", "summary": "U4 girişi boşta.",
                 "how_to_check": "Girişleri izle.",
                 "findings": [{"text": "U4.3 boşta", "refs": ["U4.3", "R1"], "block_id": "B01",
                               "affects_function": True, "impact": "anahtar çalışmaz"}]}],
            "other_issues": [{"iid": "M001", "kind": "nc_pin_connected", "text": "C7 yanlış", "refs": ["C7"],
                              "severity": "high", "source": "model"}],
            "functional_impacts": [{"id": "Q02", "impact": "anahtar çalışmaz", "text": "U4.3 boşta"}]}


def test_review_items_in_chat_context(kb, analysed):
    doc = analysed[0]
    assert kb.attach_review(_review(doc)) is None
    m = kb.find_mentions("Q02 neden uygun değil?")
    assert m.review_items == ["Q02"] and m.refdes == ["U4", "R1"] and not m.not_found
    ctx, _ = kb.build_context(m, 60_000)
    rec = ctx["design_review"][0]
    assert rec["record"] == "question" and rec["findings"][0]["impact"] == "anahtar çalışmaz"
    assert {c["refdes"] for c in ctx["components"]} == {"U4", "R1"}
    m = kb.find_mentions("m001'i açıkla")
    assert m.review_items == ["M001"] and m.refdes == ["C7"]
    # Parça sorusunda o parçanın bulguları kısa olarak; uygun ve bulgusuz soru gelmez
    ctx, _ = kb.build_context(kb.find_mentions("U4 nereye bağlı?"), 60_000)
    assert [x["id"] for x in ctx["design_review_for_parts"][0]["items"]] == ["Q02"]
    m = kb.find_mentions("Kartın işlevini etkileyen bulgular neler?")
    assert "review" in m.topics
    topic = kb.build_context(m, 60_000)[0]["topics"][-1]
    assert topic["functional_impacts"][0]["id"] == "Q02" and topic["other_issues"][0]["id"] == "M001"
    assert kb.unknown_refdes("M001 ve Q02 bulguları") == []
    wrong = dict(_review(doc), netlist_hash="sha256:baska")
    assert "başka bir netlist" in kb.attach_review(wrong)
    assert "doğrulanamadı" in kb.attach_review(dict(_review(doc), netlist_hash=""))
    kb.attach_review(None)
    assert "review" not in kb.find_mentions("bulgular neler?").topics


def test_focus_review_item_drives_follow_ups(kb, analysed):
    kb.attach_review(_review(analysed[0]))
    session = ChatSession(kb)
    assert not session.focus_review_item("Q99")
    assert session.focus_review_item("q02")
    m = session.mentions_for("Bence uygun, neden sorun olsun?")
    assert m.inherited and m.review_items == ["Q02"] and "U4" in m.refdes
    client = ScriptedClient([FakeResult("Önerilen yeni sonuç: Uygun — R1 çekiyor")])
    turn = session.ask("Bence uygun, R1 var", client, 128_000)
    assert turn.mentions.review_items == ["Q02"] and session.focus is None
    sent = json.loads(client.calls[-1][-1]["content"])
    assert sent["board_data"]["design_review"][0]["qid"] == "Q02"
    assert "Önerilen yeni sonuç" in turn.answer
    assert turn.mentions.refdes[0] == "R1" and "U4" in turn.mentions.refdes
    assert not session.mentions_for("Kartın besleme rayları neler?").review_items     # kart geneli: kayıt düşer
