"""Kart hakkında soru-cevap: soru çözümleme, bağlam seçimi, cevap denetimi (sahte sunucuyla)."""
import json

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
    doc = load_board_info(tmp / "out" / "merged_best.json")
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
