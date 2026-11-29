"""Pin açıklamasındaki refdes kontrolü (kullanıcı bildirimi, 2026-11-29): U4102 önekli çekme direnci model
çıktısında "R4102" yazıldı; kartta başka bir R4102 olduğu için iki parça karıştı."""
from pcb_analyzer.blocks import split_blocks
from pcb_analyzer.config import Patterns
from pcb_analyzer.datasheets.loader import DatasheetIndex
from pcb_analyzer.loading import build_board
from pcb_analyzer.netlist.loader import parse_netlist
from pcb_analyzer.pin_text_check import direct_parts, pin_neighbourhood, wrong_mentions
from pcb_analyzer.rails import detect_rails, verified_rails


def _board():
    comps = [
        {"refdes": "U5", "part_number": "P1", "description": "BUS TRANSCEIVER", "populated": True,
         "pins": [{"pin": "1", "net": "/N$30886"}, {"pin": "2", "net": "/P3.3V"}, {"pin": "3", "net": "GND"},
                  {"pin": "4", "net": "BUS_A"}]},
        {"refdes": "U4102", "part_number": "P2", "type": "Resistor", "value": "4.75K", "populated": True,
         "pins": [{"pin": "1", "net": "/P3.3V"}, {"pin": "2", "net": "/N$30886"}]},
        {"refdes": "R4102", "part_number": "P3", "type": "Resistor", "value": "10K", "populated": True,
         "pins": [{"pin": "1", "net": "OTHER"}, {"pin": "2", "net": "GND"}]},
        {"refdes": "R7", "part_number": "P4", "type": "Resistor", "value": "33R", "populated": True,
         "pins": [{"pin": "1", "net": "BUS_A"}, {"pin": "2", "net": "BUS_A_F"}]},
        {"refdes": "J1", "part_number": "P5", "type": "Connector", "populated": True,
         "pins": [{"pin": "1", "net": "BUS_A_F"}, {"pin": "2", "net": "OTHER"}, {"pin": "3", "net": "GND"}]},
    ]
    nets = {}
    for c in comps:
        for p in c["pins"]:
            nets.setdefault(p["net"], []).append({"refdes": c["refdes"], "pin": p["pin"]})
    cls = {"GND": "ground", "/P3.3V": "power"}
    netlist = {"board": {"name": "T"}, "components": comps,
               "nets": [{"name": n, "class": cls.get(n, "signal"), "connections": m} for n, m in nets.items()]}
    board = build_board(parse_netlist(netlist), DatasheetIndex([]), Patterns())
    board.netlist.sha256 = "sha256:t"
    return board


def test_wrong_prefix_is_caught_and_correct_one_passes():
    board = _board()
    rails = {"/P3.3V", "GND"}
    near = pin_neighbourhood(board, "U5", "1", rails)
    assert near[0] == "/N$30886" and "U4102" in near[1] and "R4102" not in near[1]
    refs = set(board.netlist.components)
    assert wrong_mentions("T/R# yön kontrolü; R4102 ile /P3.3V'ye çekili", near, refs) == ["R4102"]
    assert wrong_mentions("U4102 (4.75k) ile /P3.3V'ye çekili; U4102.2'ye bağlı, U4102'nin öbür ucu rayda", near, refs) == []
    # seri direnç üzerinden ulaşılan karşı uç (R7 → J1) da bağlantı sayılır
    bus = pin_neighbourhood(board, "U5", "4", rails)
    assert wrong_mentions("R7 (33R) üzerinden J1.1'e gider", bus, refs) == []
    # raydaki pin kontrol edilmez
    assert pin_neighbourhood(board, "U5", "2", rails) is None
    assert direct_parts(board, "/N$30886", "U5") == ["U4102"]


def test_block_check_asks_for_correction_and_output_flags_it():
    from pcb_analyzer.pipeline.assemble import assemble_model_json
    from pcb_analyzer.pipeline.block_schema import BlockContext, check_block_response
    board = _board()
    cands = detect_rails(board, Patterns(), 3)
    rails = verified_rails(cands, cands)
    rail_nets = {r["net"] for r in rails}
    assert {"/P3.3V", "GND"} <= rail_nets
    near = pin_neighbourhood(board, "U5", "1", rail_nets)
    block = next(b for b in split_blocks(board, rails, 60_000).blocks if "U5" in b.components)
    comps = board.netlist.components
    ctx = BlockContext(block_id=block.block_id, components=set(block.components), required_components=set(),
                       pins={r: {p.pin for p in comps[r].pins} for r in block.components}, discrepancies={},
                       dnp_refs=set(), board_refdes=set(comps), board_nets=set(board.netlist.nets),
                       pin_near={"U5.1": (near[0], near[1], direct_parts(board, near[0], "U5"))})
    bad = "T/R# yön kontrolü; R4102 ile /P3.3V'ye çekili, A→B yönü seçili."
    resp = {"block_id": block.block_id, "name": "x", "function": "x", "summary": "x", "signal_flow": "",
            "claims": [], "components": [{"refdes": "U5", "role": "r", "expected_operation": "e", "confidence": "high",
                                          "pin_checks": [{"pin": "1", "expected": "yön girişi", "status": "ok",
                                                          "note": "R4102 ile çekili"}]}],
            "pin_functions": [{"refdes": "U5", "pin": "1", "effective_function": bad, "discrepancy_id": None}],
            "discrepancy_decisions": [], "test_knowledge": {}}
    errors = check_block_response(resp, ctx)
    assert len(errors) == 2 and all("R4102" in e and "U4102" in e for e in errors)
    good = dict(resp, pin_functions=[{"refdes": "U5", "pin": "1", "effective_function": bad.replace("R4102", "U4102"),
                                      "discrepancy_id": None}],
                components=[{**resp["components"][0], "pin_checks": [{"pin": "1", "expected": "yön girişi",
                                                                      "status": "ok", "note": "U4102 ile çekili"}]}])
    assert check_block_response(good, ctx) == []
    # Eski kayıtlarda (düzeltme turu olmadan üretilmiş) çıktı JSON'u uyarı ve belirsizlik taşır.
    blocks = split_blocks(board, rails, 60_000)
    doc = assemble_model_json(board, rails, blocks, [], "model1", "m",
                              {"blocks": {block.block_id: {"status": "ok", "response": resp}}}, test_plan=False)
    pin = next(p for c in doc["components"] if c["refdes"] == "U5" for p in c["pins"] if p["pin"] == "1")
    assert "R4102" in pin["code_warning"] and "U4102" in pin["code_warning"]
    assert any(u["kind"] == "pin_text_refdes" and u["refs"] == ["U5.1"] for u in doc["uncertainties"])
    doc2 = assemble_model_json(board, rails, blocks, [], "model1", "m",
                               {"blocks": {block.block_id: {"status": "ok", "response": good}}}, test_plan=False)
    assert not any(p.get("code_warning") for c in doc2["components"] for p in c["pins"])
