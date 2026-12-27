"""Kodla devre çözümlemesi (op-amp yapısı ve kazancı), pin bağlantı metni ve ayrıntılı bileşen alanları."""
import json
from outfiles import merged as merged_path, model_json, named  # noqa: F401
from pathlib import Path

import pytest

from fake_llm import responder
from mock_llm_server import MockLLMServer
from pcb_analyzer.circuit import analyse_opamp, board_connection, opamp_channels, parse_capacitance, parse_resistance
from pcb_analyzer.config import Patterns
from pcb_analyzer.datasheets.loader import DatasheetIndex, parse_datasheet
from pcb_analyzer.loading import build_board
from pcb_analyzer.netlist.loader import parse_netlist
from pcb_analyzer.pipeline.block_schema import BlockContext, check_block_response
from pcb_analyzer.pipeline.produce import write_outputs
from pcb_analyzer.rails import detect_rails, verified_rails
from synthetic import _ds
from test_produce import config_for, make_run
from test_rails import make_board
from test_robustness import BoardBuilder


@pytest.mark.parametrize("text,value", [
    ("10k", 10e3), ("4k7", 4.7e3), ("4.7k", 4.7e3), ("49.9R", 49.9), ("49R9", 49.9), ("0R", 0.0), ("1M", 1e6),
    ("100", 100.0), ("10 kΩ", 10e3), ("1K5", 1.5e3), ("abc", None), ("", None), (None, None),
])
def test_parse_resistance(text, value):
    assert parse_resistance(text) == pytest.approx(value) if value is not None else parse_resistance(text) is None


@pytest.mark.parametrize("text,value", [("10pF", 1e-11), ("100nF", 1e-7), ("4n7", 4.7e-9), ("10uF", 1e-5),
                                        ("1µF", 1e-6), ("x", None)])
def test_parse_capacitance(text, value):
    assert parse_capacitance(text) == pytest.approx(value) if value is not None else parse_capacitance(text) is None


def rails_of(board):
    cands = detect_rails(board, Patterns(), 3)
    return {r["net"]: r for r in verified_rails(cands, cands)}


def test_small_board_opamp_channels():
    board = make_board()
    a, b = analyse_opamp(board, "U3", rails_of(board))
    assert a["channel"] == "A" and a["configuration"] == "evirici yükselteç"
    assert a["gain"] == -10.0 and a["gain_db"] == 20.0 and "-R1/R2" in a["gain_expression"]
    assert a["feedback_corner_hz"] == pytest.approx(159154.9, rel=1e-4)
    assert set(a["elements"]) == {"R1", "C7", "R2"} and a["confidence"] == "medium"   # C7 değeri MPN'den
    assert b["configuration"].startswith("tampon") and b["gain"] == 1.0
    assert b["pins"] == {"out": "U3.7", "inv": "U3.6", "ninv": "U3.5"}
    assert analyse_opamp(board, "U4", rails_of(board)) == []        # op-amp değil
    assert analyse_opamp(board, "U6", rails_of(board)) == []        # datasheet'i yok


OPAMP_SHEET = _ds("SYNOPX", "Op-amp", "Yükselteç", {},
                  [("1", "1OUT", "Çıkış"), ("2", "IN1-", "Eviren"), ("3", "IN1+", "Evirmeyen"), ("4", "V-", "-"),
                   ("5", "+IN2", "Evirmeyen"), ("6", "-IN2", "Eviren"), ("7", "OUT2", "Çıkış"), ("8", "V+", "+")])


def opamp_board(ch1: dict, ch2: dict, dnp: tuple = ()):
    """İki kanallı op-amp: ch1/ch2 = {"out", "inv", "ninv"} net adları ve ek parçalar."""
    b = BoardBuilder("OPX", {"+5V", "-5V"})
    b.add("U1", None, "SYNOPX", {1: ch1["out"], 2: ch1["inv"], 3: ch1["ninv"], 4: "-5V",
                                 5: ch2["ninv"], 6: ch2["inv"], 7: ch2["out"], 8: "+5V"})
    for refdes, typ, value, a, c in ch1["parts"] + ch2["parts"]:
        b.add(refdes, typ, "SYN", {1: a, 2: c}, value)
    netlist, sheets = b.build({"SYNOPX.json": OPAMP_SHEET})
    for comp in netlist["components"]:
        if comp["refdes"] in dnp:
            comp["populated"] = False
    index = DatasheetIndex([parse_datasheet(d, Path(n)) for n, d in sheets.items()])
    return build_board(parse_netlist(netlist), index, Patterns())


def test_noninverting_tia_and_pin_name_variants():
    board = opamp_board(
        {"out": "O1", "inv": "N1", "ninv": "SIG", "parts": [("R1", "Resistor", "30k", "O1", "N1"),
                                                         ("R2", "Resistor", "10k", "N1", "GND")]},
        {"out": "O2", "inv": "N2", "ninv": "GND", "parts": [("R3", "Resistor", "1M", "O2", "N2"),
                                                         ("D1", "Diode", None, "N2", "GND")]})
    assert opamp_channels(board, "U1") == {"1": {"out": "1", "inv": "2", "ninv": "3"},
                                           "2": {"ninv": "5", "inv": "6", "out": "7"}}
    ch1, ch2 = analyse_opamp(board, "U1", rails_of(board))
    assert ch1["configuration"] == "evirmeyen yükselteç" and ch1["gain"] == 4.0
    assert ch1["gain_expression"] == "1 + R1/R2 = 1 + 30k/10k"
    assert ch2["configuration"].startswith("transempedans") and ch2["gain"] == -1e6 and ch2["gain_unit"] == "V/A"


def test_open_loop_unknown_value_and_dnp_feedback():
    board = opamp_board(
        {"out": "O1", "inv": "N1", "ninv": "SIG", "parts": []},
        {"out": "O2", "inv": "N2", "ninv": "GND", "parts": [("R3", "Resistor", "??", "O2", "N2"),
                                                         ("R4", "Resistor", "10k", "N2", "IN2"),
                                                         ("R5", "Resistor", "1k", "O2", "N2")]},
        dnp=("R5",))
    ch1, ch2 = analyse_opamp(board, "U1", rails_of(board))
    assert ch1["configuration"].startswith("geri beslemesiz") and ch1["gain"] is None
    assert ch2["configuration"] == "evirici yükselteç" and ch2["gain"] is None
    assert any("R3 değeri okunamadı" in n for n in ch2["notes"])
    assert any("R5" in n and "dizilmeyen" in n for n in ch2["notes"])   # DNP hesaba katılmaz, not düşülür


def test_board_connection_text():
    board = make_board()
    rails = rails_of(board)
    assert board_connection(board, "U3", "8", rails) == "ray: +5V_A (5 V)"
    assert board_connection(board, "U3", "1", rails) == "TIA_OUT: C7.1 (10pF), R1.1 (100k), TP4.1 (TestPoint), U4.2"
    assert "R9.1 (10k) [DNP]" in board_connection(board, "U4", "6", rails)


def _ctx(**kw):
    base = dict(block_id="B02", components={"U3", "R1"}, required_components={"U3"},
                pins={"U3": {str(i) for i in range(1, 9)}, "R1": {"1", "2"}}, discrepancies={}, dnp_refs=set(),
                board_refdes={"U3", "R1"}, board_nets={"TIA_OUT"}, datasheet_ics={"U3"})
    base.update(kw)
    return BlockContext(**base)


def _resp(component):
    return {"block_id": "B02", "name": "x", "function": "x", "summary": "x", "signal_flow": "", "claims": [],
            "components": [component], "pin_functions": [], "discrepancy_decisions": [], "test_knowledge": {}}


def test_pin_checks_and_limits_are_validated():
    good = {"refdes": "U3", "role": "r", "expected_operation": "e", "confidence": "high",
            "pin_checks": [{"pin": "8", "expected": "+V besleme", "status": "ok", "note": None}],
            "operating_limits": [{"parameter": "Besleme", "pins": ["U3.8"], "min": 5.0, "max": 12.0, "unit": "V",
                                  "source": "datasheet"}]}
    assert check_block_response(_resp(good), _ctx()) == []
    bad = json.loads(json.dumps(good))
    bad["pin_checks"][0]["pin"] = "99"
    bad["operating_limits"][0].update(pins=["U3.42", "X9.1"], min=12.0, max=5.0)
    errors = check_block_response(_resp(bad), _ctx())
    assert any("has no pin '99'" in e for e in errors) and any("min > max" in e for e in errors)
    assert sum("REFDES.PIN" in e for e in errors) == 2
    missing = {k: v for k, v in good.items() if k != "pin_checks"}
    assert any("pin_checks missing" in e for e in check_block_response(_resp(missing), _ctx()))
    assert check_block_response(_resp(missing), _ctx(datasheet_ics=set())) == []   # pinler örtüşmüyorsa istenmez
    bad_status = json.loads(json.dumps(good))
    bad_status["pin_checks"][0]["status"] = "belki"
    assert check_block_response(_resp(bad_status), _ctx())[0].startswith("schema")


def test_detailed_fields_in_board_info(tmp_path):
    with MockLLMServer(responder=responder) as srv:
        run = make_run(tmp_path, config_for(srv.url), models=("model1", "model2"))
        results = run.run()
        outputs = write_outputs(run, results)
        tasks = [json.loads(r["body"]["messages"][1]["content"]) for r in srv.requests]
        first_block_task = next(t for t in tasks if "U3" in t.get("block", {}).get("code_analysis", {}))
    assert outputs["model1"]["schema_errors"] == []
    assert first_block_task["block"]["code_analysis"]["U3"]["opamp_channels"][0]["gain"] == -10.0
    doc = json.loads(model_json(tmp_path, "model1").read_text(encoding="utf-8"))
    u3 = next(c for c in doc["components"] if c["refdes"] == "U3")
    assert [ch["gain"] for ch in u3["circuit_analysis"]] == [-10.0, 1.0]
    assert u3["datasheet_specs"] == {"Besleme": "±2.5V - ±6V", "GBW": "10MHz"}
    assert u3["key_specs"]["kazanç A"] == -10.0
    pin8 = next(p for p in u3["pins"] if p["pin"] == "8")
    assert pin8["board_connection"] == "ray: +5V_A (5 V)" and pin8["check_status"] == "ok"
    assert pin8["expected_connection"].startswith("V+") and pin8["datasheet_name"] == "V+"
    assert u3["operating_limits"][0]["pins"] == ["U3.8"]
    r1 = next(c for c in doc["components"] if c["refdes"] == "R1")
    assert r1["circuit_analysis"] == [] and r1["datasheet_specs"] == {}
    # Pasiflerde pin kaydı yalnız bağlantı (kullanıcı kararı 2026-11-03).
    assert all(set(p) == {"pin", "net", "pintype", "board_connection"} for p in r1["pins"])
    assert r1["pins"][0]["board_connection"]


def test_values_from_comma_separated_descriptions():
    """Kullanıcı bildirimi (2026-12-10): "RES,10K,1%" biçimli tanımlardan değer okunmuyordu."""
    from pcb_analyzer.circuit import parse_capacitance, parse_resistance
    assert parse_resistance("RES,10K,1%,0.1W,0603") == 10_000
    assert parse_resistance("RES,4K7,1%") == 4_700
    assert parse_resistance("4,7K") == 4_700                   # rakamlar arası virgül ondalık
    assert parse_resistance("RESISTOR,10.0K,1%") == 10_000
    assert abs(parse_capacitance("CAP,330PF(50V),C0G") - 330e-12) < 1e-18
    assert abs(parse_capacitance("4,7uF 16V") - 4.7e-6) < 1e-12
