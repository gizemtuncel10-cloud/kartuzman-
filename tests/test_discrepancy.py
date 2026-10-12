from pathlib import Path

import pytest

from pcb_analyzer.blocks import split_blocks
from pcb_analyzer.config import Patterns
from pcb_analyzer.datasheets.loader import DatasheetIndex, parse_datasheet
from pcb_analyzer.discrepancy import find_discrepancies, parse_voltage_range
from pcb_analyzer.loading import build_board
from pcb_analyzer.netlist.loader import parse_netlist
from pcb_analyzer.rails import detect_rails, verified_rails
from synthetic import small_board


def analyze(mutate_netlist=None, mutate_sheets=None, extra_rails=()):
    netlist, sheets = small_board()
    if mutate_netlist:
        mutate_netlist(netlist)
    if mutate_sheets:
        mutate_sheets(sheets)
    index = DatasheetIndex([parse_datasheet(d, Path(n)) for n, d in sheets.items()])
    board = build_board(parse_netlist(netlist), index, Patterns())
    cands = detect_rails(board, Patterns(), 3)
    rails = verified_rails(cands, cands) + list(extra_rails)
    return board, rails, find_discrepancies(board, rails, Patterns())


def kinds(found, refdes=None):
    return sorted((d.kind, tuple(d.pins)) for d in found if refdes is None or d.refdes == refdes)


def comp(netlist, refdes):
    return next(c for c in netlist["components"] if c["refdes"] == refdes)


def pin(netlist, refdes, number):
    return next(p for p in comp(netlist, refdes)["pins"] if p["pin"] == number)


def add_net(netlist, name, cls, members):
    netlist["nets"].append({"name": name, "class": cls,
                            "connections": [{"refdes": r, "pin": p} for r, p in members]})


def test_small_board_planted_discrepancies():
    _, _, found = analyze()
    assert kinds(found) == [
        ("floating_pin", ("U6.7",)),          # WP: tek çekme direnci R11 DNP
        ("nc_pin_connected", ("U4.6",)),      # datasheet NC, netlist CTRL_B
        ("nc_pin_connected", ("U4.8",)),
        ("supply_polarity", ("U4.4",)),       # V+ -> -5V
        ("supply_polarity", ("U4.7",)),       # V- -> +5V_A
        ("type_mismatch", ()),                # SPST / SPDT
    ]
    assert [d.id for d in found] == [f"D{i:03d}" for i in range(1, 7)]
    floating = next(d for d in found if d.kind == "floating_pin")
    assert "DNP: R11" in floating.netlist_evidence
    nc = next(d for d in found if d.pins == ["U4.6"])
    assert "R10.2" in nc.netlist_evidence and "bağlantısız" in nc.datasheet_claim
    typ = next(d for d in found if d.kind == "type_mismatch")
    assert "SPST" in typ.datasheet_claim and "SPDT" in typ.netlist_evidence
    # Karar alanları boş: modeller doldurur.
    assert all(d.model_decision is None and d.severity is None and d.reasoning is None for d in found)


def test_no_false_positives_on_correct_parts():
    _, _, found = analyze()
    assert not [d for d in found if d.refdes in ("U1", "U2", "U3", "U5")]


def test_supply_out_of_range_and_output_mismatch():
    def mutate(nl):
        pin(nl, "U5", "1")["net"] = "+12V_IN"          # LDO girişi 2.5-6 V, 12 V verildi
        pin(nl, "U1", "3")["net"] = "3V3"              # 5 V regülatör çıkışı 3V3 rayında
    _, _, found = analyze(mutate)
    u5 = next(d for d in found if d.refdes == "U5")
    assert u5.kind == "supply_out_of_range" and "12 V" in u5.netlist_evidence
    u1 = next(d for d in found if d.refdes == "U1")
    assert u1.kind == "output_voltage_mismatch" and "3V3" in u1.netlist_evidence


def test_dual_supply_range():
    def sheets(sh):
        sh["SYNOPA2.json"]["3. TEKNİK ÖZELLİKLER"]["Besleme"] = "±1.5V - ±2.75V"
    _, _, found = analyze(mutate_sheets=sheets)
    u3 = [d for d in found if d.refdes == "U3"]
    assert [d.kind for d in u3] == ["supply_out_of_range"]
    assert "±1.5V" in u3[0].datasheet_claim


def test_logic_level_only_when_determinable():
    def mutate(nl):
        comp(nl, "R8")["populated"] = False            # CTRL_A'da yalnız R7 kalsın
        pin(nl, "R7", "2")["net"] = "1V8"              # R7: CTRL_A -> 1.8 V
        add_net(nl, "1V8", "power", [("R7", "2")])
    _, _, found = analyze(mutate)
    logic = [d for d in found if d.kind == "logic_level"]
    assert len(logic) == 1 and logic[0].pins == ["U4.5"]
    assert "2.4V" in logic[0].datasheet_claim and "R7" in logic[0].netlist_evidence


def test_ic_without_supply_and_pin_count():
    def mutate(nl):
        nl["components"].append({"refdes": "U9", "populated": True, "manufacturer_pn": "SYNREG5",
                                 "pins": [{"pin": "1", "net": "TIA_OUT"}, {"pin": "2", "net": "SIG_IN"}]})
        comp(nl, "U2")["pins"].append({"pin": "6", "net": "N$1"})
    _, _, found = analyze(mutate)
    assert ("ic_without_supply", ()) in kinds(found, "U9")
    assert ("pin_count_mismatch", ()) in kinds(found, "U9")   # datasheet 3, netlist 2
    u2 = kinds(found, "U2")
    assert ("pin_count_mismatch", ()) in u2 and ("unknown_pin", ("U2.6",)) in u2


def test_supply_pin_not_on_rail_and_vss_ambiguity():
    def sheets(sh):
        pins = sh["SYNOPA2.json"]["4. PINLER VE PIN FONKSİYONLARI"]
        pins[3]["Pin adı"] = "VSS"                     # VSS -> -5V: kabul edilebilir
    _, _, found = analyze(mutate_sheets=sheets)
    assert not [d for d in found if d.refdes == "U3"]

    def mutate(nl):
        pin(nl, "U3", "8")["net"] = "N$99"
    _, _, found = analyze(mutate)
    d = next(d for d in found if d.refdes == "U3")
    assert d.kind == "supply_pin_not_on_rail" and "N$99" in d.netlist_evidence


@pytest.mark.parametrize("text,expected", [
    ("4.5V - 5.5V", (4.5, 5.5, False)),
    ("±2.5V - ±6V", (2.5, 6.0, True)),
    ("2,7 V ~ 3,6 V", (2.7, 3.6, False)),
    ("1.5 to 5.5 V", (1.5, 5.5, False)),
    ("5V", (5.0, 5.0, False)),
    ("±5V", (5.0, 5.0, True)),
    ("Datasheet'te bulunmuyor", None),
    ("10MHz", None),
])
def test_parse_voltage_range(text, expected):
    assert parse_voltage_range(text) == expected


def test_blocks_get_discrepancies():
    board, rails, found = analyze()
    result = split_blocks(board, rails, 60_000, discrepancies=found)
    analog = result.block_of["U4"]
    assert {d.block_id for d in found if d.refdes == "U4"} == {analog}
    assert next(d for d in found if d.refdes == "U6").block_id == result.block_of["U6"]
    without = split_blocks(board, rails, 60_000)
    est = {b.block_id: b.est_tokens for b in without.blocks}
    with_d = {b.block_id: b.est_tokens for b in result.blocks}
    assert with_d[analog] > est[analog]          # uyumsuzluklar tahmine dahil


def test_input_with_only_test_point_is_floating():
    def mutate(nl):
        comp(nl, "R7")["populated"] = False
        comp(nl, "R8")["populated"] = False           # CTRL_A'da yalnız U4.5 ve TP7 kalır
    _, _, found = analyze(mutate)
    d = next(d for d in found if d.pins == ["U4.5"])
    assert d.kind == "floating_pin" and "R7" in d.netlist_evidence and "R8" in d.netlist_evidence
