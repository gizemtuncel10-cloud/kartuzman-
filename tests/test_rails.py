import copy

import pytest

from pcb_analyzer.config import Patterns
from pcb_analyzer.datasheets.loader import DatasheetIndex, parse_datasheet
from pcb_analyzer.loading import build_board
from pcb_analyzer.netlist.loader import parse_netlist
from pcb_analyzer.rails import (
    GROUND, MAIN, NEGATIVE, NOT_RAIL, POSITIVE, REJECTED, RailMatcher, default_ground_kind,
    detect_rails, diff_rails, manual_candidate, parse_voltage, strip_hierarchy, verified_rails,
)
from synthetic import small_board


def make_board(mutate=None, threshold_patterns=None):
    netlist, sheets = small_board()
    if mutate:
        mutate(netlist)
    index = DatasheetIndex([parse_datasheet(d, __import__("pathlib").Path(n)) for n, d in sheets.items()])
    return build_board(parse_netlist(netlist), index, threshold_patterns or Patterns())


def by_net(cands):
    return {c.net: c for c in cands}


@pytest.mark.parametrize("name,expected", [
    ("/BLOK/+5V", "+5V"), ("/-5V", "-5V"), ("GND", "GND"), ("/A/B/VCC_A", "VCC_A"),
])
def test_strip_hierarchy(name, expected):
    assert strip_hierarchy(name) == expected


@pytest.mark.parametrize("name,kind,possible", [
    ("/+5V", POSITIVE, False), ("/PWR/3V3_FILT", POSITIVE, False), ("-12V", NEGATIVE, False),
    ("/AGND", GROUND, False), ("0V", GROUND, False), ("vee", NEGATIVE, False),
    ("VREF_2V5", None, True), ("TIA_GAIN_SELECT_IN", None, False), ("/N$13935", None, False),
])
def test_net_name_kinds(name, kind, possible):
    assert RailMatcher.from_patterns(Patterns()).net_kind(name) == (kind, possible)


def test_custom_pattern_from_settings():
    p = Patterns()
    p.positive_supply.append("PWR_3P3")
    assert RailMatcher.from_patterns(p).net_kind("/PWR_3P3")[0] == POSITIVE


@pytest.mark.parametrize("name,volts", [
    ("+5V", 5.0), ("-5V", -5.0), ("3V3", 3.3), ("1V8", 1.8), ("+3.3V", 3.3), ("12V", 12.0),
    ("/+12V_IN", 12.0), ("VCC", None), ("-12V", -12.0),
])
def test_parse_voltage(name, volts):
    assert parse_voltage(name) == volts


def test_ground_kinds():
    assert default_ground_kind("AGND") == "analog"
    assert default_ground_kind("/DGND") == "digital"
    assert default_ground_kind("CHASSIS") == "chassis"
    assert default_ground_kind("GND") is None


def test_small_board_rails():
    cands = by_net(detect_rails(make_board(), Patterns(), 3))
    assert {n for n, c in cands.items() if c.checked} == {"+5V", "+5V_A", "3V3", "+12V_IN", "-5V", "GND"}
    gnd = cands["GND"]
    assert (gnd.kind, gnd.nominal_voltage, gnd.ic_count) == (GROUND, 0.0, 5)
    assert "ic_count" in gnd.detected_by
    vin = cands["+12V_IN"]   # "+12V_IN": 12V + _IN eki, ad desenine uyar
    assert vin.checked and vin.detected_by[:2] == ["name_regex", "net_class"] and vin.nominal_voltage == 12.0
    # VREF "olası": listede ama işaretsiz.
    assert cands["VREF"].possible and not cands["VREF"].checked and cands["VREF"].section == MAIN
    # Sinyal net'leri listede değil.
    assert "TIA_OUT" not in cands and "CTRL_B" not in cands


def test_class_only_power_net_is_checked():
    # Ad desenine uymayan ama net sınıfı power olan net işaretli gelir (kullanıcı kararı).
    cand = by_net(detect_rails(make_board(lambda d: _rename_net(d, "+12V_IN", "RAIL_IN")), Patterns(), 3))["RAIL_IN"]
    assert cand.checked and cand.detected_by[0] == "net_class" and cand.kind == POSITIVE


def test_unnamed_filtered_supply_detected_from_pins():
    """Ferritten sonraki adsız yerel besleme: bağlı tüm entegre pinleri V+ ise işaretli ray adayı."""
    def mutate(d):
        _rename_net(d, "+5V_A", "N$77")
        u4 = next(c for c in d["components"] if c["refdes"] == "U4")
        next(p for p in u4["pins"] if p["pin"] == "7")["net"] = "+5V"    # U4'ün V- pini artık bu net'te değil
        next(p for p in u4["pins"] if p["pin"] == "4")["net"] = "N$77"   # U4 V+ -> N$77
        for n in d["nets"]:
            if n["name"] == "N$77":
                n["class"] = "signal"
    cand = by_net(detect_rails(make_board(mutate), Patterns(), 3))["N$77"]
    assert cand.checked and cand.kind == POSITIVE and "supply_pins_only" in cand.detected_by
    # Sinyal pini de olan net otomatik işaretlenmez.
    cands = by_net(detect_rails(make_board(), Patterns(), 3))
    assert "supply_pins_only" not in cands["VREF"].detected_by and not cands["VREF"].checked


def test_reversed_supply_is_warned():
    cands = by_net(detect_rails(make_board(), Patterns(), 3))
    assert "U4.4 (V+)" in cands["-5V"].warning
    assert "U4.7 (V-)" in cands["+5V_A"].warning
    assert cands["+5V"].warning is None


def test_dnp_and_passives_not_counted():
    cands = by_net(detect_rails(make_board(), Patterns(), 3))
    assert cands["3V3"].ic_pins == ["U5.3", "U6.8"]   # R9 (DNP), R12, C5, TP3 sayılmaz


def _rename_net(d, old, new):
    for n in d["nets"]:
        if n["name"] == old:
            n["name"] = new
    for c in d["components"]:
        for p in c["pins"]:
            if p["net"] == old:
                p["net"] = new


def test_class_power_with_negative_pins_becomes_negative():
    def mutate(d):
        _rename_net(d, "-5V", "RAIL_N")
        u4 = next(c for c in d["components"] if c["refdes"] == "U4")
        next(p for p in u4["pins"] if p["pin"] == "4")["net"] = "+5V_A"   # U4 düzgün bağlı
    cand = by_net(detect_rails(make_board(mutate), Patterns(), 3))["RAIL_N"]
    assert cand.checked and cand.detected_by[:2] == ["net_class", "datasheet_pin"]
    assert cand.kind == NEGATIVE and cand.warning is None   # yalnız U3.4 (V-)


def test_mixed_pins_on_unnamed_power_net_warns_and_stays_positive():
    cand = by_net(detect_rails(make_board(lambda d: _rename_net(d, "-5V", "RAIL_N")), Patterns(), 3))["RAIL_N"]
    assert cand.kind == POSITIVE                                  # eşitlik: sınıf kararı kalır
    assert "farklı türler" in cand.warning and "U4.4 (V+)" in cand.warning and "U3.4 (V-)" in cand.warning


def test_rejected_section_for_pin_only_evidence():
    def mutate(d):
        _rename_net(d, "+5V_A", "N$77")
        for n in d["nets"]:
            if n["name"] == "N$77":
                n["class"] = "signal"
        for c in d["components"]:
            for p in c["pins"]:
                if p["net"] == "N$77":
                    p.pop("pintype", None)
    cand = by_net(detect_rails(make_board(mutate), Patterns(), 3))["N$77"]
    assert cand.section == REJECTED and not cand.checked
    assert cand.detected_by == ["datasheet_pin"]
    assert "datasheet pinleri farklı" in cand.warning  # U3.8 V+, U4.7 V-


def test_ic_threshold_candidate():
    def mutate(d):
        for c in d["components"]:
            if c["refdes"] in ("U1", "U2", "U5", "U6"):
                c["pins"].append({"pin": "99", "net": "SHARED_BUS"})
        d["nets"].append({"name": "SHARED_BUS", "class": "signal", "connections": [
            {"refdes": r, "pin": "99"} for r in ("U1", "U2", "U5", "U6")]})
    cand = by_net(detect_rails(make_board(mutate), Patterns(), 3))["SHARED_BUS"]
    assert cand.section == MAIN and not cand.checked and cand.kind == NOT_RAIL
    assert cand.detected_by == ["ic_count"]


def test_verified_rails_and_edit_log():
    board = make_board()
    original = detect_rails(board, Patterns(), 3)
    final = copy.deepcopy(original)
    f = by_net(final)
    f["GND"].ground_kind = "analog"
    f["+5V_A"].nominal_voltage = 5.1
    f["VREF"].checked = True
    f["VREF"].kind = POSITIVE
    f["VREF"].nominal_voltage = 2.5
    final.append(manual_candidate(board, "TIA_OUT"))  # tür seçilmedi -> ray değil, listeye girmez

    edits = diff_rails(original, final)
    described = [e.describe() for e in edits]
    assert "GND: ground türü - -> Analog" in described
    assert "+5V_A: gerilim 5.0 -> 5.1" in described
    assert "TIA_OUT: elle eklendi" in described

    rails = {r["net"]: r for r in verified_rails(original, final)}
    assert set(rails) == {"+5V", "+5V_A", "3V3", "+12V_IN", "-5V", "GND", "VREF"}
    assert rails["GND"]["ground_kind"] == "analog" and rails["GND"]["user_changed"]
    assert not rails["+5V"]["user_changed"] and rails["+5V"]["user_confirmed"]
    assert rails["-5V"]["warning"] and rails["-5V"]["type"] == NEGATIVE
    assert set(rails["+5V"]) == {"net", "type", "nominal_voltage", "ground_kind", "ic_count", "ic_pins",
                                 "detected_by", "user_confirmed", "user_changed", "warning"}
