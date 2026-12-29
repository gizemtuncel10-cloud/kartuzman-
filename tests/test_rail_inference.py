"""Ray onayına yapay zekâ önerisi: modele giden profil, cevap doğrulama ve listeye işleme."""
import json

from fake_llm import FakeResult, ScriptedClient, responder
from mock_llm_server import MockLLMServer
from pcb_analyzer.config import ModelConfig, Patterns
from pcb_analyzer.llm.client import LLMClient, LLMError
from pcb_analyzer.rail_inference import (
    MODEL_SOURCE, apply_suggestions, is_auto_name, net_profiles, parse_suggestions, run_rail_inference,
)
from pcb_analyzer.rails import MAIN, NEGATIVE, POSITIVE, detect_rails, diff_rails, verified_rails
from test_rails import make_board


def setup():
    board = make_board()
    return board, detect_rails(board, Patterns(), 3)


def test_profiles_skip_settled_nets_and_carry_evidence():
    board, cands = setup()
    profiles = {p["net"]: p for p in net_profiles(board, cands)}
    settled = {c.net for c in cands if c.checked}
    assert not settled & set(profiles)                       # +5V, GND… sorulmaz
    assert "VREF" in profiles and "CTRL_B" in profiles       # olası ve hiç tespit edilmemiş net'ler sorulur
    assert not any("$" in n for n in profiles)               # otomatik adlar ("N$2") sorulmaz
    vref = profiles["VREF"]
    assert "U4.8 (NC)" in vref["ic_pins"] and vref["other_parts"]["Resistor"] == 2
    assert all(p["connections"] >= 2 for p in profiles.values())
    assert "R9" not in json.dumps(profiles["CTRL_B"])        # DNP parça profile girmez


def test_auto_names():
    for n in ("$11N6624", "/N$13935", "/PWR/$6N3306", "$NONE$", "Net-(U1-Pad3)", "Net-(U1-A/B)", "NetU1_5", "N13935", "XSIG0102"):
        assert is_auto_name(n), n
    for n in ("PWR_12V", "PWR_3V3", "N5V", "N12V", "N150V", "/A/VREF", "NET_5V", "NVCC", "JTAG_TCK", "VLOCAL"):
        assert not is_auto_name(n), n


def test_parse_suggestions_validates():
    out = parse_suggestions({"rails": [
        {"net": "VREF", "type": "positive_supply", "nominal_voltage": 2.5, "confidence": "high", "reason": "x"},
        {"net": "VREF", "type": "ground"},                                    # tekrar
        {"net": "YOK", "type": "ground"},                                     # sorulmadı
        {"net": "N$2", "type": "not_rail"},                                   # geçersiz tür
        {"net": "N$1", "type": "ground", "nominal_voltage": 5, "confidence": "kesin"},
        "çöp",
    ]}, {"VREF", "N$1", "N$2"})
    accepted = [s for s in out if s.accepted]
    assert [(s.net, s.kind, s.nominal_voltage) for s in accepted] == [("VREF", POSITIVE, 2.5), ("N$1", "ground", 0.0)]
    assert accepted[1].confidence is None
    assert {s.note for s in out if not s.accepted} == {"sorulmayan veya tekrarlanan net", "geçersiz tür"}
    assert parse_suggestions({"rails": "x"}, {"VREF"}) == [] and parse_suggestions([], set()) == []


def test_apply_suggestions_adds_unchecked_rows_and_keeps_user_choices():
    board, cands = setup()
    suggestions = parse_suggestions({"rails": [
        {"net": "VREF", "type": "positive_supply", "confidence": "low", "reason": "dekuplajlı"},
        {"net": "N$2", "type": "negative_supply", "confidence": "medium", "reason": "şarj pompası"},
    ]}, {"VREF", "N$2"})
    original = {c.net: c for c in cands}
    out = {c.net: c for c in apply_suggestions(board, cands, suggestions)}
    assert MODEL_SOURCE not in original["VREF"].detected_by        # girdi değişmez
    new = out["N$2"]
    assert new.kind == NEGATIVE and not new.checked and new.section == MAIN and new.detected_by == [MODEL_SOURCE]
    assert new.ic_pins == ["U2.5"] and "orta güven" in new.model_note and "şarj pompası" in new.model_note
    vref = out["VREF"]
    assert MODEL_SOURCE in vref.detected_by and vref.checked == original["VREF"].checked
    assert vref.kind == original["VREF"].kind and "model pozitif besleme diyor" in (vref.warning or "")
    # Başlangıç listesi de güncellenirse, modelin satırını işaretlemek "elle eklendi" değil "işaretlendi" olur.
    baseline = apply_suggestions(board, cands, suggestions)
    final = apply_suggestions(board, cands, suggestions)
    next(c for c in final if c.net == "N$2").checked = True
    edits = diff_rails(baseline, final)
    assert [(e.net, e.field) for e in edits] == [("N$2", "checked")]
    rec = next(r for r in verified_rails(baseline, final) if r["net"] == "N$2")
    assert rec["detected_by"] == ["model"] and rec["model_note"].startswith("Model: negatif besleme")
    # Önerisiz raylarda "model_note" anahtarı yok (eski çalışmaların parmak izi değişmesin).
    assert all("model_note" not in r for r in verified_rails(cands, cands))


def test_run_with_mock_server_batches_and_reports_errors():
    board, cands = setup()
    with MockLLMServer(responder=responder) as srv:
        client = LLMClient(ModelConfig(api_url=srv.url, model_name="hallucin", max_retries=0), None)
        progress = []
        suggestions, errors = run_rail_inference(board, cands, client, batch_size=5,
                                                 report=lambda d, t, m: progress.append(m))
    asked = len(net_profiles(board, cands))
    assert len(srv.requests) == -(-asked // 5) and not errors
    assert {s.net for s in suggestions if s.accepted} == {"VREF", "CTRL_B"}
    assert any(not s.accepted and s.net == "UYDURMA_NET" for s in suggestions)
    assert progress[-1] == "Ray önerisi bitti"
    failing = ScriptedClient([LLMError("Zaman aşımı"), FakeResult("bozuk {")])
    suggestions, errors = run_rail_inference(board, cands, failing, batch_size=asked)
    assert suggestions == [] and errors == ["Grup 1: Zaman aşımı"]
