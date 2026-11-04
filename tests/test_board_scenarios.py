"""Senaryo kartlarıyla bulunan hataların kalıcı testleri (2026-11-02 kart denemeleri).

A: buck + MCU + EEPROM (ferrit arkası VDDA, GND'ye bağlı kontrol pinleri, VFB alanı)
B: analog ön kat (tek beslemeli op-amp, "normalde kapalı" NC ucu, Yunanca μ ile kondansatör)
C: röle sürücü kartı (entegresiz; transistör/röle kanalları)
D: bozuk netlist (metin populated, tekrar eden refdes, noktalı/alt çizgili refdes)
"""
from pathlib import Path

import pytest

import scenario_boards as sb
from pcb_analyzer.blocks import split_blocks
from pcb_analyzer.chat import BoardKnowledge
from pcb_analyzer.circuit import analyse_opamp, parse_capacitance, parse_resistance
from pcb_analyzer.component_types import description_rule
from pcb_analyzer.config import Patterns
from pcb_analyzer.datasheets.loader import DatasheetIndex, parse_datasheet
from pcb_analyzer.dc_analysis import analysis_for
from pcb_analyzer.discrepancy import find_discrepancies
from pcb_analyzer.loading import build_board
from pcb_analyzer.netlist.loader import parse_netlist
from pcb_analyzer.pipeline.test_plan import build_test_plan
from pcb_analyzer.rails import detect_rails, parse_voltage, verified_rails


def prepared(name):
    nl, sheets, exp = getattr(sb, f"board_{name}")()
    index = DatasheetIndex([parse_datasheet(d, Path(n)) for n, d in sheets.items()])
    board = build_board(parse_netlist(nl), index, Patterns())
    cands = detect_rails(board, Patterns(), 3)
    rails = []
    for r in verified_rails(cands, cands):
        if r["net"] in exp.get("rail_voltages", {}):
            r = dict(r, nominal_voltage=exp["rail_voltages"][r["net"]])
        rails.append(r)
    return board, cands, rails, exp


# --- değer ayrıştırma ---------------------------------------------------------------------------

@pytest.mark.parametrize("text,value", [
    ("10K 1%", 1e4), ("RES 10K 1% 0402", 1e4), ("10K/1%", 1e4), ("100k 0.1%", 1e5), ("10mR", 0.01), ("22mΩ", 0.022),
    ("470E", 470.0), ("1MEG", 1e6), ("1G", 1e9),
    ("10m", None), ("4E7", None), ("DNP", None), ("DNP 0402", None),   # belirsiz: tahmin yok
])
def test_resistance_formats(text, value):
    assert parse_resistance(text) == (pytest.approx(value) if value is not None else None)


@pytest.mark.parametrize("text,value", [
    ("0.1μF", 1e-7), ("0.1µF", 1e-7), ("22pF 50V", 2.2e-11), ("10uF/25V", 1e-5), ("4.7uF 10% 16V", 4.7e-6),
    ("CAP 100NF 50V X7R", 1e-7), ("1n0", 1e-9), ("10mF", 1e-2),
    ("10MF", None), ("100", None),
])
def test_capacitance_formats(text, value):
    assert parse_capacitance(text) == (pytest.approx(value) if value is not None else None)


@pytest.mark.parametrize("name,volts", [("VIN_24V", 24.0), ("VREF_2V5", 2.5), ("VCC_3V3_IO", 3.3), ("P3V3", 3.3),
                                        ("N5V", -5.0), ("AVDD_1P8", 1.8), ("VDD_1V2", 1.2), ("VCC", None),
                                        ("VCC5", None), ("V_BAT", None)])
def test_rail_voltage_from_name(name, volts):
    assert parse_voltage(name) == volts


# --- A: buck + MCU ------------------------------------------------------------------------------

def test_board_a_filtered_vdda_and_no_false_discrepancies():
    board, cands, rails, exp = prepared("a")
    n12 = next(c for c in cands if c.net == "N$12")
    assert n12.checked and n12.nominal_voltage == 3.3 and "filtered_branch" in n12.detected_by
    assert n12.to_verified(False)["filtered_from"] == "/PWR/+3V3 (FB1)"
    # VFB (0.6 V) besleme aralığı sanılmaz; VDDA ferrit arkasında ray olarak tanınır.
    assert find_discrepancies(board, rails, Patterns()) == []
    dc = analysis_for(board, {r["net"]: r for r in rails})
    assert dc.regulators["U1"]["expected_output"] == pytest.approx(3.318)
    assert dc.dc["EN_BUCK"].voltage == pytest.approx(4.0)
    assert {c["pin"]: c["state"] for c in dc.controls["U2"]}["U2.12"] == "LOW"


def test_board_a_test_plan_has_no_rows_for_pins_tied_to_rails():
    board, _, rails, _ = prepared("a")
    dc = analysis_for(board, {r["net"]: r for r in rails})
    plan = build_test_plan(dc, dc.power_tree(), {}, [])
    control = [r for r in plan if r["category"] == "kontrol"]
    assert "GND" not in {r["net"] for r in control}            # WP/A0..A2 doğrudan GND'de: ray satırı yeter
    assert len({r["net"] for r in control}) == len(control)    # net başına tek satır


def test_board_a_description_rules():
    board, _, _, exp = prepared("a")
    for ref, typ in exp["types"].items():
        rule = description_rule(board.netlist.components[ref])
        assert rule is not None and rule.type == typ, ref


# --- B: analog ön kat ---------------------------------------------------------------------------

def test_board_b_only_the_real_discrepancy():
    board, cands, rails, _ = prepared("b")
    gnd = next(c for c in cands if c.net == "GND")
    assert gnd.warning is None                      # tek beslemeli op-amp'ın V- pini GND'de: çelişki değil
    found = find_discrepancies(board, rails, Patterns())
    assert [(d.refdes, d.kind) for d in found] == [("U5", "type_mismatch")]


def test_board_b_gains_with_greek_mu_capacitor():
    board, _, rails, exp = prepared("b")
    rmap = {r["net"]: r for r in rails}
    for (ref, ch), gain in exp["gain"].items():
        got = next(c for c in analyse_opamp(board, ref, rmap) if c["channel"] == ch)
        assert got["gain"] == pytest.approx(gain, rel=1e-3), (ref, ch)
    for (ref, ch), corner in exp["corner"].items():
        got = next(c for c in analyse_opamp(board, ref, rmap) if c["channel"] == ch)
        assert got["feedback_corner_hz"] == pytest.approx(corner, rel=1e-3), (ref, ch)


def test_nc_text_still_flags_unconnected_pin():
    """"NC (bağlantısız)" yazan pinde sinyal varsa yine bildirilir (DG449 örneği)."""
    board, _, rails, _ = prepared("b")
    ds = board.datasheet_for("U5")
    pin = next(p for p in ds.pins if p.number == "6")
    pin.function = "NC (bağlantısız)"
    assert [d.kind for d in find_discrepancies(board, rails, Patterns()) if d.refdes == "U5"] \
        == ["nc_pin_connected", "type_mismatch"]


# --- C: röle kartı ------------------------------------------------------------------------------

def test_board_c_relay_channels_are_functional_blocks():
    board, _, rails, exp = prepared("c")
    for ref, cat in exp["categories"].items():
        assert board.category(ref) == cat, ref
    blocks = split_blocks(board, rails, 60_000)
    kinds = {b.name: b.kind for b in blocks.blocks}
    assert kinds["K1, Q1 çevresi"] == "functional" and kinds["K4, Q4 çevresi"] == "functional"
    passthrough = next(b for b in blocks.blocks if b.kind == "passthrough")
    assert set(passthrough.components) == {"FB1", "J5", "J6", "R9"}


# --- D: bozuk netlist ---------------------------------------------------------------------------

def test_board_d_populated_text_and_issue_dedup():
    board, _, _, _ = prepared("d")
    nl = board.netlist
    assert nl.components["C1"].populated is False                # "false" metni
    msgs = [i.message for i in nl.issues]
    assert len(msgs) == len(set(msgs))
    assert any("(2 kez)" in m for m in msgs if m.startswith("R1 birden fazla"))


def test_chat_finds_refdes_with_underscore_and_dot():
    board, _, rails, _ = prepared("d")
    doc = {"components": [{"refdes": r, "pins": []} for r in board.netlist.components],
           "blocks": [], "verified_rails": []}
    k = BoardKnowledge(doc)
    assert k.find_mentions("CHASSIS_R1 ne işe yarar?").refdes == ["CHASSIS_R1"]
    assert k.find_mentions("u2.a'nın görevi").refdes == ["U2.A"]
    assert k.unknown_refdes("CHASSIS_R1 ve U2.A ile R77") == ["R77"]


# --- büyük kart ---------------------------------------------------------------------------------

def test_large_board_blocks_fit_the_budget():
    from synthetic import large_board
    nl, sheets = large_board(300)
    index = DatasheetIndex([parse_datasheet(d, Path(n)) for n, d in sheets.items()])
    board = build_board(parse_netlist(nl), index, Patterns())
    cands = detect_rails(board, Patterns(), 3)
    result = split_blocks(board, verified_rails(cands, cands), 60_000)
    assert max(b.est_tokens for b in result.blocks) <= 60_000
    assert any("katsayıyla" in n for n in result.notes)


def test_bga_with_only_connected_pins_listed_is_not_a_pin_count_mismatch():
    from synthetic import fpga_board
    nl, sheets = fpga_board()
    index = DatasheetIndex([parse_datasheet(d, Path(n)) for n, d in sheets.items()])
    board = build_board(parse_netlist(nl), index, Patterns())
    cands = detect_rails(board, Patterns(), 3)
    found = find_discrepancies(board, verified_rails(cands, cands), Patterns())
    assert not [d for d in found if d.refdes == "U1" and d.kind == "pin_count_mismatch"]   # 484 pinli FPGA, 205 bağlı
    # Küçük parçada eksik pin hâlâ bildirilir (farklı kılıf olabilir).
    board_b, _, rails_b, _ = prepared("b")
    del board_b.netlist.components["U2"].pins[-1]
    assert any(d.refdes == "U2" and d.kind == "pin_count_mismatch" for d in find_discrepancies(board_b, rails_b, Patterns()))


# --- E: yerel ray (kullanıcının örneği 2026-11-03) ----------------------------------------------

def test_local_rail_keeps_enable_chain_and_sensor_together():
    from pcb_analyzer.local_rails import analyse_local_rails
    board, _, rails, exp = prepared("e")
    info = analyse_local_rails(board, rails, 3)
    assert info["3V3_SENS"].local and info["3V3_SENS"].producers == ["U3"] and info["3V3_SENS"].consumers == ["U4"]
    assert not info["3V3"].local and "4 parça" in info["3V3"].reason          # dağıtım rayı
    assert not info["VIN_12V"].local and "konnektör" in info["VIN_12V"].reason   # kart dışı
    assert not info["GND"].local

    linked = split_blocks(board, rails, 60_000, local_rail_max=3)
    chain = {linked.block_of[r] for r in exp["chain"]}
    assert len(chain) == 1                          # GPIO → MOSFET → LDO EN → 3V3_SENS → sensör tek blok
    bid = chain.pop()
    block = next(b for b in linked.blocks if b.block_id == bid)
    assert "U2" not in block.components and "U1" not in block.components
    assert "3V3_SENS" in block.supply_rails         # ray bilgi olarak yine yazılır
    assert linked.link_rails == ["3V3_SENS"]
    assert any(n.startswith("3V3_SENS yerel ray") for n in linked.notes)

    cut = split_blocks(board, rails, 60_000, local_rail_max=0)
    assert cut.block_of["U3"] != cut.block_of["U4"]   # eski kural: ray kesilince sensör ayrı düşüyordu


def test_user_choice_overrides_local_rail_suggestion():
    board, _, rails, exp = prepared("e")
    off = [dict(r, block_link=False) if r["net"] == "3V3_SENS" else r for r in rails]
    result = split_blocks(board, off, 60_000, local_rail_max=3)
    assert result.block_of["U3"] != result.block_of["U4"] and not result.link_rails
    on = [dict(r, block_link=True) if r["net"] == "3V3" else r for r in rails]
    result = split_blocks(board, on, 60_000, local_rail_max=3)
    assert "3V3" in result.link_rails


def test_local_rail_that_overflows_budget_is_cut():
    board, _, rails, exp = prepared("e")
    result = split_blocks(board, rails, 900, local_rail_max=3)
    assert "3V3_SENS" not in result.link_rails
    assert any("ortak sayıldı" in n for n in result.notes)


def test_supply_check_with_unknown_rail_voltage_does_not_crash():
    """10 kartlık karşılaştırmada bulundu (2026-11-04): bir besleme pininin rayına gerilim girilmemişse
    besleme aralığı kanıtı yazılırken çöküyordu."""
    b = sb.B("KART-GERILIMSIZ-RAY", power={"1V0", "VCCPLL", "3V3"})
    b.add("U1", {1: "1V0", 2: "VCCPLL", 3: "3V3", 4: "GND"}, None, "SYNFPGA0", desc="IC FPGA")
    b.add("J1", {1: "3V3", 2: "GND"}, None, "HDR-2", desc="CONN HEADER")
    sheets = {"SYNFPGA0.json": sb.ds("SYNFPGA0", "FPGA", "Mantık dizisi.", {"Besleme gerilimi": "0.95V - 3.465V"},
                                     [("1", "VCCINT", "Çekirdek besleme"), ("2", "VCCPLL", "PLL besleme"),
                                      ("3", "VCCO", "G/Ç besleme"), ("4", "GND", "Toprak")])}
    index = DatasheetIndex([parse_datasheet(d, Path(n)) for n, d in sheets.items()])
    board = build_board(parse_netlist(b.build()), index, Patterns())
    cands = detect_rails(board, Patterns(), 3)
    rails = [dict(r, nominal_voltage={"1V0": 1.0, "3V3": 3.3}.get(r["net"])) for r in verified_rails(cands, cands)]
    assert any(r["net"] == "VCCPLL" and r["nominal_voltage"] is None for r in rails)
    found = find_discrepancies(board, rails, Patterns())       # çökmemeli
    assert all("None" not in d.netlist_evidence for d in found)


def test_filter_on_rail_that_feeds_only_the_hub_stays_with_the_hub():
    """10 kartlık karşılaştırmada bulundu (2026-11-04): işlemcinin VDDA ferriti ve kondansatörleri güç bloğuna
    düşüyordu (FPGA'da PLL filtresi regülatörün bloğuna yapışıyordu)."""
    board, _, rails, _ = prepared("e")
    result = split_blocks(board, rails, 60_000, local_rail_max=3)
    hub_block = result.block_of["U2"]
    assert {result.block_of[r] for r in ("FB1", "C201", "C202")} == {hub_block}
    assert "VDDA_U2" not in result.link_rails
    assert any("VDDA_U2 yalnız merkez entegreyi" in n for n in result.notes)


def test_power_path_without_ic_goes_to_power_block():
    """Sigorta → ters polarite MOSFET'i gibi yalnız yerel raylarla bağlı entegresiz güç yolu ayrı küçük blok
    olmamalı (2026-11-04)."""
    b = sb.B("KART-GUC-YOLU", power={"VIN_24V", "VIN_F", "VIN_P", "5V"})
    b.add("J1", {1: "VIN_24V", 2: "GND"}, None, "HDR-2", desc="CONN POWER")
    b.add("F1", {1: "VIN_24V", 2: "VIN_F"}, None, "FUSE", desc="FUSE 2A")
    b.add("Q1", {1: "GND", 2: "VIN_P", 3: "VIN_F"}, None, "PMOS", desc="MOSFET P-CH REVERSE POLARITY")
    b.add("U1", {1: "VIN_P", 2: "GND", 3: "VIN_P", 4: "5V"}, None, "SYNLDO", desc="IC REG LDO")
    for n in ("U2", "U3", "U4", "U5"):
        b.add(n, {1: "5V", 2: "GND", 3: f"S_{n}"}, None, "SYNX", desc="IC LOGIC")
        b.add(f"J{n}", {1: f"S_{n}", 2: "GND"}, None, "HDR-2", desc="CONN HEADER")
    sheets = {"SYNLDO.json": sb.ds("SYNLDO", "LDO regülatör", "Sabit çıkış üretir.", {"Giriş gerilimi": "2.5V - 30V"},
                                   [("1", "VIN", "Giriş"), ("2", "GND", "Toprak"), ("3", "EN", "Etkinleştirme girişi"),
                                    ("4", "VOUT", "Çıkış")])}
    index = DatasheetIndex([parse_datasheet(d, Path(n)) for n, d in sheets.items()])
    board = build_board(parse_netlist(b.build()), index, Patterns())
    cands = detect_rails(board, Patterns(), 3)
    rails = verified_rails(cands, cands)
    result = split_blocks(board, rails, 60_000, local_rail_max=3)
    power = next(blk for blk in result.blocks if blk.kind == "power")
    assert {"F1", "Q1"} <= set(power.components)
