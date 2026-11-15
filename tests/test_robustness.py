"""Sağlamlık testleri: gerçek kartlarda karşılaşılabilecek zorlayıcı yapılar (sentetik).

- Ferritten sonra adı olmayan yerel besleme (N$77): ray olarak tanınmazsa kanallar tek bloğa yapışır
  ve her entegre için yanlış "besleme pini raya bağlı değil" uyumsuzluğu çıkar.
- Türü yazılmamış ayrık parçalar (Q, Y, F, K, LED, RN, MH, FID): entegre sayılmamalı.
- Datasheet dosyası bozuklukları: cp1254 kodlaması, liste kökü, aynı MPN'e birden fazla dosya.
Ray adı çeşitleri ve sinyal adlarının ray sanılmaması için bkz. test_config.py.
"""
import json
from pathlib import Path

from pcb_analyzer.blocks import split_blocks
from pcb_analyzer.config import Patterns
from pcb_analyzer.datasheets.loader import DatasheetIndex, parse_datasheet, scan_datasheets
from pcb_analyzer.datasheets.matching import DatasheetMatcher
from pcb_analyzer.discrepancy import find_discrepancies
from pcb_analyzer.loading import build_board
from pcb_analyzer.netlist.classify import DISCRETE, IC
from pcb_analyzer.netlist.loader import parse_netlist
from pcb_analyzer.rails import detect_rails, verified_rails
from synthetic import _ds, small_board

OPA = _ds("SYNOPA", "Op-amp", "Yükselteç", {"Besleme": "±5V"},
          [("1", "OUT", "Çıkış"), ("2", "-IN", "Eviren"), ("3", "+IN", "Evirmeyen"),
           ("4", "V-", "Negatif besleme"), ("8", "V+", "Pozitif besleme")])


class BoardBuilder:
    def __init__(self, name: str, power: set[str]) -> None:
        self.name, self.power = name, power
        self.comps: list[dict] = []
        self.counts: dict[str, int] = {}

    def add(self, refdes, typ, mpn, pins, value=None):
        comp = {"refdes": refdes, "populated": True,
                "pins": [{"pin": str(n), "net": net} for n, net in pins.items()]}
        for key, val in (("type", typ), ("manufacturer_pn", mpn), ("value", value)):
            if val:
                comp[key] = val
        self.comps.append(comp)

    def next(self, prefix: str) -> str:
        self.counts[prefix] = self.counts.get(prefix, 0) + 1
        return f"{prefix}{self.counts[prefix]}"

    def res(self, a, b, value="10k"):
        self.add(self.next("R"), "Resistor", "SYNRES", {1: a, 2: b}, value)

    def cap(self, a, b="GND", value="100nF"):
        self.add(self.next("C"), "Capacitor", "SYNCAP", {1: a, 2: b}, value)

    def build(self, sheets: dict | None = None):
        members: dict[str, list[dict]] = {}
        for comp in self.comps:
            for p in comp["pins"]:
                if p["net"]:
                    members.setdefault(p["net"], []).append({"refdes": comp["refdes"], "pin": p["pin"]})

        def net_class(net):
            return "ground" if net == "GND" else "power" if net in self.power else "signal"

        nets = [{"name": n, "class": net_class(n), "connections": v} for n, v in members.items()]
        return {"board": {"name": self.name}, "components": self.comps, "nets": nets, "warnings": []}, sheets or {}


def filtered_rail():
    """+5V -> ferrit -> adsız N$77 -> 6 kanal op-amp V+ pini ve dekuplaj."""
    b = BoardBuilder("FILTRELI", {"+5V", "-5V"})
    b.add("FB1", "FerriteBead", "SYNFB", {1: "+5V", 2: "N$77"})
    b.cap("N$77", value="10uF")
    for ch in range(6):
        b.add(b.next("U"), None, "SYNOPA", {1: f"OUT{ch}", 2: f"INV{ch}", 3: f"IN{ch}", 4: "-5V", 8: "N$77"})
        b.cap("N$77")
        b.res(f"OUT{ch}", f"INV{ch}")
        b.res(f"IN{ch}", f"SRC{ch}")
        b.add(b.next("J"), None, "SYNHDR", {1: f"SRC{ch}", 2: f"OUT{ch}", 3: "GND"})
    return b.build({"SYNOPA.json": OPA})


def discretes():
    """Türü yazılmamış transistör, kristal, sigorta, röle, LED, direnç dizisi, montaj deliği, fiducial."""
    b = BoardBuilder("AYRIK", {"+12V", "3V3"})
    b.add("U1", None, "SYNMCU", {1: "XTAL1", 2: "XTAL2", 3: "RELAY_DRV", 4: "LED_DRV", 5: "3V3", 6: "GND",
                                 7: "PU1", 8: "PU2"})
    b.add("Y1", None, "SYNXTAL", {1: "XTAL1", 2: "XTAL2"})
    b.add("Q1", None, "SYNNPN", {1: "Q1_B", 2: "RELAY_COIL", 3: "GND"})
    b.res("RELAY_DRV", "Q1_B", "1k")
    b.add("RLY1", None, "SYNRELAY", {1: "+12V", 2: "RELAY_COIL", 3: "COM", 4: "NO"})
    b.add("F1", None, "SYNFUSE", {1: "+12V_IN", 2: "+12V"})
    b.add("LED1", None, "SYNLED", {1: "LED_A", 2: "GND"})
    b.res("LED_DRV", "LED_A", "330R")
    b.add("RN1", None, "SYNRARRAY", {1: "PU1", 2: "PU2", 3: "3V3", 4: "3V3"})
    b.add("MH1", None, None, {1: "GND"})
    b.add("FID1", None, None, {})
    b.add("J1", None, "SYNHDR", {1: "+12V_IN", 2: "GND", 3: "COM", 4: "NO"})
    b.cap("3V3")
    return b.build()


def load(builder):
    netlist, sheets = builder()
    index = DatasheetIndex([parse_datasheet(d, Path(n)) for n, d in sheets.items()])
    board = build_board(parse_netlist(netlist), index, Patterns())
    cands = detect_rails(board, Patterns(), 3)
    return board, cands, verified_rails(cands, cands)


def test_unnamed_filtered_supply_keeps_channels_apart():
    board, cands, rails = load(filtered_rail)
    n77 = next(c for c in cands if c.net == "N$77")
    assert n77.checked and "supply_pins_only" in n77.detected_by
    found = find_discrepancies(board, rails, Patterns())
    assert not [d for d in found if d.kind == "supply_pin_not_on_rail"]
    channels = [b for b in split_blocks(board, rails, 60_000).blocks if b.ics]
    assert len(channels) == 6 and all(len(b.ics) == 1 for b in channels)


def test_untyped_discretes_are_not_ics():
    board, _, rails = load(discretes)
    assert [r for r, c in board.categories().items() if c == IC] == ["U1"]
    assert {board.category(r) for r in ("Y1", "Q1", "RLY1", "F1", "LED1", "RN1", "MH1", "FID1")} == {DISCRETE}
    assert not [d for d in find_discrepancies(board, rails, Patterns()) if d.kind == "ic_without_supply"]
    assert "+12V_IN" in {r["net"] for r in rails}


def test_datasheet_file_anomalies(tmp_path):
    _, sheets = small_board()
    good = next(d for n, d in sheets.items() if "SYNINV5" in n)
    (tmp_path / "a_pinsiz.json").write_text(json.dumps({k: v for k, v in good.items() if not k.startswith("4")}),
                                            encoding="utf-8")
    (tmp_path / "liste.json").write_text(json.dumps([good]), encoding="utf-8")
    (tmp_path / "turkce.json").write_bytes(json.dumps(good, ensure_ascii=False).encode("cp1254"))
    (tmp_path / "bozuk.json").write_text("{ bozuk", encoding="utf-8")
    index = scan_datasheets(tmp_path)
    kinds = {(i.kind, i.file) for i in index.issues}
    assert ("encoding", "turkce.json") in kinds and ("unreadable", "bozuk.json") in kinds
    assert any(kind == "duplicate_mpn" for kind, _ in kinds)
    assert {d.path.name for d in index.datasheets} == {"a_pinsiz.json", "liste.json", "turkce.json"}
    chosen = DatasheetMatcher(index.datasheets).match("SYNINV5-TR")
    assert chosen.datasheet.pins and chosen.needs_review     # pinsiz kopya seçilmez; gözden geçirmeye düşer
