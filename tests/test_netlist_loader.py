import copy
import json

import pytest

from pcb_analyzer.config import Patterns
from pcb_analyzer.netlist.classify import CONNECTOR, DISCRETE, IC, PASSIVE, TEST_POINT, classify_component
from pcb_analyzer.netlist.graph import build_graph, component_clusters
from pcb_analyzer.netlist.loader import Component, NetlistFormatError, Pin, load_netlist, parse_netlist
from synthetic import small_board


@pytest.fixture
def data():
    return small_board()[0]


def kinds(netlist):
    return [i.kind for i in netlist.issues]


def test_small_board_loads_clean(data):
    nl = parse_netlist(data)
    assert len(nl.components) == 44
    assert {c.refdes for c in nl.dnp()} == {"R9", "R11", "C14"}
    assert nl.issues == []
    assert nl.nets["GND"].net_class == "ground"
    assert nl.nets["+5V"].net_class == "power"
    assert ("U4", "6") in nl.nets["CTRL_B"].members
    r5 = nl.components["R5"]
    assert (r5.value, r5.value_source) == ("0R", "mpn")
    assert nl.board["name"] == "SYNBOARD-SMALL"
    assert len(nl.warnings) == 2


def test_missing_fields_stay_none(data):
    nl = parse_netlist(data)
    tp = nl.components["TP7"]
    assert tp.mpn is None and tp.manufacturer is None and tp.value is None
    assert nl.components["U1"].type is None
    assert nl.components["U4"].pin_map()["6"].pintype is None


def test_cross_check_reports_conflicts(data):
    d = copy.deepcopy(data)
    # Parça pininde net değişti ama net listesi eski hali gösteriyor.
    u4 = next(c for c in d["components"] if c["refdes"] == "U4")
    next(p for p in u4["pins"] if p["pin"] == "6")["net"] = "CTRL_X"
    # Net listesinde bilinmeyen parça ve olmayan pin.
    gnd = next(n for n in d["nets"] if n["name"] == "GND")
    gnd["connections"] += [{"refdes": "U99", "pin": "1"}, {"refdes": "U1", "pin": "42"}]
    nl = parse_netlist(d)
    k = kinds(nl)
    assert "pin_net_conflict" in k
    assert "net_not_listed" in k          # CTRL_X yalnız parça pininde
    assert "unknown_refdes_in_net" in k
    assert "unknown_pin_in_net" in k
    # Parça listesi esas alınır.
    assert ("U4", "6") in nl.nets["CTRL_X"].members
    assert ("U4", "6") not in nl.nets["CTRL_B"].members


def test_stats_mismatch_and_duplicates(data):
    d = copy.deepcopy(data)
    d["board"]["stats"]["nets"] += 1
    d["components"].append(copy.deepcopy(d["components"][0]))
    d["components"].append({"type": "Resistor", "pins": []})
    nl = parse_netlist(d)
    k = kinds(nl)
    assert "duplicate_refdes" in k
    assert "missing_refdes" in k
    assert k.count("stats_mismatch") == 1  # net sayısı; atlanan iki kayıt bileşen sayısını değiştirmez


def test_bad_format_raises(tmp_path):
    with pytest.raises(NetlistFormatError):
        parse_netlist({"parts": []})
    bad = tmp_path / "x.json"
    bad.write_text("{", encoding="utf-8")
    with pytest.raises(NetlistFormatError):
        load_netlist(bad)


def test_load_netlist_hash(tmp_path, data):
    path = tmp_path / "board.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    nl = load_netlist(path)
    assert nl.sha256.startswith("sha256:") and len(nl.sha256) == 71
    assert nl.source_file == "board.json"


def _part(refdes, **kw):
    return Component(refdes, pins=[Pin("1", "N1")], **kw)


@pytest.mark.parametrize("comp,has_ds,expected", [
    (Component("C134", type="Capacitor"), False, PASSIVE),
    (Component("FB3", type="FerriteBead"), False, PASSIVE),
    (Component("FB4", type="Ferrite-Bead"), False, PASSIVE),
    (Component("D2", type="Diode"), False, PASSIVE),
    (Component("TP9", type="TestPoint"), False, TEST_POINT),
    (Component("X5", type="TestPoint"), False, TEST_POINT),
    (Component("J3"), False, CONNECTOR),
    (_part("U7"), True, IC),
    (_part("U8"), False, IC),
    (_part("R315"), False, PASSIVE),
    (_part("U9", type="Op-Amp"), False, IC),
    # Ayrık parçalar entegre sayılmaz (datasheet'i olsa bile).
    (_part("Q4"), True, DISCRETE),
    (_part("Y1"), False, DISCRETE),
    (_part("LED2"), False, DISCRETE),
    (_part("RN1"), False, DISCRETE),
    (_part("U5", type="Transistor"), False, DISCRETE),
    (_part("Q7", type="Op-Amp"), False, IC),          # tür önekten önce gelir
    (Component("FID1"), False, DISCRETE),              # hiç bağlantısı yok
    (Component("MH1", pins=[Pin("1", None)]), False, DISCRETE),
])
def test_classification(comp, has_ds, expected):
    assert classify_component(comp, Patterns(), has_ds).category == expected


def test_graph_excludes_dnp_and_rails(data):
    nl = parse_netlist(data)
    g = build_graph(nl)
    assert "C:R9" not in g
    assert g.edges["C:U6", "N:GND"]["pins"] == ["1", "2", "3", "4"]
    assert len(component_clusters(g)) == 1   # GND üzerinden her şey tek küme

    rails = {"GND", "+12V_IN", "+5V", "-5V", "3V3", "+5V_A"}
    split = component_clusters(build_graph(nl, exclude_nets=rails))
    assert len(split) > 1
    analog = next(c for c in split if "U3" in c)
    assert {"U4", "R1", "C7", "TP4"} <= analog
    assert "U6" not in analog
