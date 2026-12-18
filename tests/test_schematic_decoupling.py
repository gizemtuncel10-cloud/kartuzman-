"""Besleme kondansatörlerinin entegreye şematikteki yakınlıkla eşleştirilmesi (kullanıcı kararı, 2026-12-18)."""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("pypdfium2")

from pcb_analyzer import design_review as dr  # noqa: E402
from pcb_analyzer import pdf_report as pr  # noqa: E402
from pcb_analyzer import schematic_decoupling as sd  # noqa: E402


def cap(r, value, a="+3V3", b="GND"):
    return {"refdes": r, "category": "passive", "type": "Capacitor", "value": value,
            "pins": [{"pin": "1", "net": a}, {"pin": "2", "net": b}]}


def ic(r, out):
    return {"refdes": r, "category": "ic", "type": "Regulator", "mpn": "X1",
            "pins": [{"pin": "1", "net": "+3V3", "datasheet_name": "VCC"},
                     {"pin": "2", "net": "GND", "datasheet_name": "GND"},
                     {"pin": "3", "net": out, "datasheet_name": "OUT"}]}


def doc():
    return {"meta": {"board_name": "d"},
            "verified_rails": [{"net": "GND", "type": "ground", "nominal_voltage": 0},
                               {"net": "+3V3", "type": "positive_supply", "nominal_voltage": 3.3}],
            "components": [ic("U1", "A_OUT"), ic("U2", "B_OUT"), cap("C1", "100uF"), cap("C2", "100nF"),
                           cap("C3", "100uF"), cap("C4", "10nF", "A_OUT", "GND")]}


# U1 sol üstte C1 ile, U2 sağ altta C3 ile; C2 ikisinden de uzak
SCH = [[(60, 80, "U1"), (110, 100, "C1"), (480, 900, "U2"), (520, 930, "C3"), (780, 500, "C2")]]


def test_rail_capacitor_summary_and_schematic_ownership(tmp_path):
    view = dr.BoardView(doc())
    assert view.rail_caps() == {"+3V3": ["C1", "C2", "C3"]}               # C4 sinyal net'inde, sayılmaz
    assert sd.rail_capacitor_summary(view, ["C1", "C2", "C3"]).endswith("(3 kondansatör, hepsi paralel)")
    sch = pr.simple_pdf(tmp_path / "s.pdf", SCH, (842.0, 1191.0))
    near, notes = sd.decoupling_map(view, sch)
    assert [x.split(" ")[0] for x in near["U1"]["+3V3"]] == ["C1"]
    assert [x.split(" ")[0] for x in near["U2"]["+3V3"]] == ["C3"]
    assert "100" in near["U1"]["+3V3"][0] and "s.1" in near["U1"]["+3V3"][0]
    assert notes and "şematikte" in notes[0]
    view.decoupling = near
    pin = dr._pin_line(view, "U1", "1", "+3V3", True)
    assert "3 kondansatör" in pin["rail_capacitors"] and pin["schematic_decoupling"][0].startswith("C1")
    assert "rail_capacitors" not in dr._pin_line(view, "U1", "2", "GND", True)      # ground pini
    assert "rail_capacitors" not in dr._pin_line(view, "C1", "1", "+3V3", False)    # pasifin pini
    board = dr.board_netlist(view)
    assert "capacitors" in board["rails"]["+3V3"] and board["schematic_decoupling"]["U2"]
    assert "schematic_decoupling" in dr.SYSTEM_REVIEW_ALL and "schematic_decoupling" in dr.SYSTEM_REVIEW_BOARD


def test_no_schematic_gives_rail_total_only(tmp_path):
    view = dr.BoardView(doc())
    assert sd.decoupling_map(view, None) == ({}, [])
    assert sd.decoupling_map(view, tmp_path / "yok.pdf") == ({}, [])
    pin = dr._pin_line(view, "U2", "1", "+3V3", True)
    assert pin["rail_capacitors"] and "schematic_decoupling" not in pin
