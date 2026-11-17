import time
from pathlib import Path

import pytest

from pcb_analyzer.blocks import FUNCTIONAL, INTERFACE, POWER, split_blocks
from pcb_analyzer.config import AppConfig, Patterns
from pcb_analyzer.datasheets.loader import DatasheetIndex, parse_datasheet
from pcb_analyzer.loading import build_board
from pcb_analyzer.netlist.loader import parse_netlist
from pcb_analyzer.payload import block_payload, compact_datasheet
from pcb_analyzer.rails import detect_rails, verified_rails
from pcb_analyzer.tokens import PROMPT_RESERVE_TOKENS, TokenCalibrator, block_budget, estimate_tokens
from synthetic import fpga_board, large_board, small_board


def board_and_rails(builder, *args):
    netlist, sheets = builder(*args)
    index = DatasheetIndex([parse_datasheet(d, Path(n)) for n, d in sheets.items()])
    board = build_board(parse_netlist(netlist), index, Patterns())
    cands = detect_rails(board, Patterns(), 3)
    return board, verified_rails(cands, cands)


@pytest.fixture(scope="module")
def small():
    return board_and_rails(small_board)


@pytest.fixture(scope="module")
def large():
    return board_and_rails(large_board, 300)


def assert_partition(board, result):
    populated = {c.refdes for c in board.netlist.populated()}
    seen = [r for b in result.blocks for r in b.components]
    assert len(seen) == len(set(seen)), "bir parça birden fazla blokta"
    assert set(seen) == populated
    assert not ({c.refdes for c in board.netlist.dnp()} & set(seen))


def test_small_board_blocks(small):
    board, rails = small
    result = split_blocks(board, rails, 60_000)
    assert_partition(board, result)
    by_kind = {b.kind: b for b in result.blocks}
    power = by_kind[POWER]
    assert {"U1", "U2", "U5", "C3", "FB1", "TP1", "TP6"} <= set(power.components)   # U2: şarj pompası
    analog = next(b for b in result.blocks if "U3" in b.components)
    assert analog.kind == FUNCTIONAL and "U4" in analog.components
    assert {"J1", "TP4", "R1", "D1"} <= set(analog.components)   # J1 yalnız bu bloğa gidiyor
    assert {"+5V_A", "-5V"} <= set(analog.supply_rails) and analog.ground == ["GND"]
    eeprom = next(b for b in result.blocks if "U6" in b.components)
    assert set(eeprom.components) == {"U6", "R12", "R13", "J2"}
    assert [b.block_id for b in result.blocks] == ["B01", "B02", "B03"]
    assert result.blocks[0].kind == POWER
    assert any("U2" in n for n in result.notes)


def test_unconfirmed_vref_stays_in_signal_block(small):
    board, rails = small
    result = split_blocks(board, rails, 60_000)
    assert result.block_of["R3"] == result.block_of["U3"]    # VREF bölücü


def test_rails_removed_from_graph_else_single_block(small):
    board, _ = small
    result = split_blocks(board, [], 60_000)
    functional = [b for b in result.blocks if b.kind == FUNCTIONAL]
    assert len(functional) == 1 and len(result.blocks) == 1   # GND üzerinden her şey tek küme


def test_large_board_respects_limits_and_is_fast(large):
    board, rails = large
    start = time.time()
    result = split_blocks(board, rails, 20_000, max_ics=6)
    assert time.time() - start < 10
    assert_partition(board, result)
    assert all(len(b.ics) <= 6 for b in result.blocks)
    assert not result.over_budget()
    assert len([b for b in result.blocks if b.kind == FUNCTIONAL]) >= 50
    assert [b.kind for b in result.blocks].count(POWER) >= 2      # dekuplaj grubu bütçe için bölündü
    assert result.blocks[0].name.endswith("(1/2)")
    assert result.blocks[-1].kind == INTERFACE


def test_large_board_interfaces(large):
    board, rails = large
    result = split_blocks(board, rails, 20_000, max_ics=6)
    total = {"inputs": 0, "outputs": 0, "control": 0}
    for b in result.blocks:
        for key in total:
            total[key] += len(b.interfaces[key])
        for item in b.interfaces["outputs"]:
            for other in item["to_block"]:
                assert other in {x.block_id for x in result.blocks}
    assert all(total.values())
    # Zincir: bir bloğun çıkışı, diğer bloğun girişi olarak görünür.
    outs = {(i["net"], b.block_id) for b in result.blocks for i in b.interfaces["outputs"]}
    ins = {i["net"] for b in result.blocks for i in b.interfaces["inputs"]}
    assert {net for net, _ in outs} & ins
    ctrl = next(i for b in result.blocks for i in b.interfaces["control"])
    assert ctrl["net"].startswith("CTRL_BUS") and ctrl["kind"] is None


@pytest.fixture(scope="module")
def fpga():
    return board_and_rails(fpga_board)


def test_hub_ic_gets_own_block_and_peripherals_stay_with_their_circuits(fpga):
    board, rails = fpga
    result = split_blocks(board, rails, 60_000)
    assert_partition(board, result)
    assert result.hubs == ["U1"]
    block = {r: b for b in result.blocks for r in b.components}
    hub = block["U1"]
    assert hub.name == "U1 merkez entegre ve çevresi"
    # Yalnız merkeze hizmet edenler merkez bloğunda: osilatör, konfigürasyon flash'ı, LED'ler, GPIO dirençleri.
    assert {"Y1", "U60", "D1", "D16"} <= set(hub.components)
    # FPGA'den GPIO konnektörüne giden hatlar (konnektör + seri dirençler) kendi bloğunda.
    gpio = block["J1"]
    assert gpio.kind == "hub_io" and gpio.name == "U1 ↔ J1 hatları" and gpio is not hub
    assert "U1" not in gpio.components and any(r.startswith("R") for r in gpio.components)
    assert set(hub.ics) == {"U1", "U60"}                        # Y1 (osilatör) ayrık parça, entegre sayılmaz
    # Çevre birimleri kendi devreleriyle: ADC ön katı ADC'den, PHY trafosundan kopmaz; SDRAM ayrı.
    assert block["U10"] is block["U11"] is block["U12"] and block["U10"] is not hub
    assert block["U40"] is block["T1"] is block["J4"] and block["U40"] is not hub
    assert block["U30"] is not hub and block["U30"] is not block["U40"]
    assert block["U50"] is block["J5"] and block["U50"] is not hub
    # Merkez ile çevre arasındaki net'ler arayüz: seri direncin FPGA tarafı ADC bloğunda değil arayüzde.
    hub_iface = {i["net"] for kind in hub.interfaces.values() for i in kind}
    assert {"ADC_SCLK_F", "SD_DQ0", "ETH_TXD0"} <= hub_iface
    assert block["R1"] is block["U10"]                       # ADC_SCLK seri direnci ADC tarafında
    assert any("U1 merkez entegre" in n for n in result.notes)


def test_hub_detection_thresholds(fpga, small, large):
    board, rails = fpga
    assert split_blocks(board, rails, 60_000, hub_min_nets=500).hubs == []
    assert split_blocks(board, rails, 60_000, hub_min_ics=50).hubs == []
    for b, r in (small, large):                              # merkezsiz kartlar etkilenmez
        assert split_blocks(b, r, 60_000).hubs == []


def test_large_datasheet_sends_only_connected_pins(fpga):
    board, rails = fpga
    result = split_blocks(board, rails, 60_000)
    hub = next(b for b in result.blocks if "U1" in b.components)
    payload = block_payload(board, hub, {r["net"] for r in rails})
    ds = next(d for d in payload["datasheets"] if d["mpn"] == "SYNFPGA484")
    connected = {p.pin for p in board.netlist.components["U1"].pins if p.net}
    assert {p["pin"] for p in ds["pins"]} == connected and len(connected) < 484
    assert ds["omitted_pins"].startswith(f"{484 - len(connected)} pin")
    # Küçük datasheet'ler tam gider.
    assert "omitted_pins" not in compact_datasheet(board.datasheet_for("U10"))


def test_tiny_budget_warns(small):
    board, rails = small
    result = split_blocks(board, rails, 50)
    assert result.over_budget()
    assert all(b.warnings for b in result.over_budget())
    assert_partition(board, result)


def test_payload_compacts_datasheets_once(small):
    board, rails = small
    result = split_blocks(board, rails, 60_000)
    analog = next(b for b in result.blocks if "U3" in b.components)
    payload = block_payload(board, analog, {r["net"] for r in rails})
    mpns = [d["mpn"] for d in payload["datasheets"]]
    assert sorted(mpns) == ["SYNOPA2", "SYNSW449"]
    text = str(payload)
    assert "Datasheet'te bulunmuyor" not in text
    u4 = next(c for c in payload["components"] if c["refdes"] == "U4")
    assert ["4", "-5V", True] in u4["pins"] and ["6", "CTRL_B", False] in u4["pins"]
    ds = compact_datasheet(board.datasheet_for("U4"))
    assert "electrical" not in ds["pins"][0]


def test_token_estimate_and_calibration():
    assert estimate_tokens("x" * 300, 3.0) == 100
    cal = TokenCalibrator(3.0)
    cal.observe(3_000, 1_500)          # 2 karakter/token: daha muhafazakâr, hemen kabul
    assert cal.chars_per_token == 2.0
    cal.observe(4_000, 1_000)          # 4 karakter/token: yavaş yaklaşır
    assert 2.0 < cal.chars_per_token < 2.5
    assert cal.observe(0, 10) == cal.chars_per_token


def test_block_budget_uses_smallest_selected_model():
    cfg = AppConfig()
    cfg.model("model1").context_window = 256_000
    cfg.model("model2").context_window = 128_000
    cfg.model("model3").context_window = 32_000
    assert block_budget(cfg) == (int(32_000 * 0.55) - PROMPT_RESERVE_TOKENS, "model3")
    assert block_budget(cfg, ["model1", "model2"])[1] == "model2"   # 2 model modunda üçüncü sayılmaz
    for m in cfg.models:
        m.enabled = False
    assert block_budget(cfg) == (0, None)


def test_connector_to_connector_lines_get_own_block():
    """J1 ↔ J2 doğrudan ve seri direnç + ESD diyotuyla bağlı; entegreye gitmiyor: 'Konnektörler arası hatlar'."""
    from pathlib import Path
    from pcb_analyzer.config import Patterns
    from pcb_analyzer.datasheets.loader import DatasheetIndex
    from pcb_analyzer.loading import build_board
    from pcb_analyzer.netlist.loader import parse_netlist
    from pcb_analyzer.rails import detect_rails, verified_rails
    from test_robustness import OPA, BoardBuilder
    from pcb_analyzer.datasheets.loader import parse_datasheet
    b = BoardBuilder("C2C", {"+5V", "-5V"})
    b.add("J1", None, "SYNHDR", {1: "LINK_A", 2: "LINK_B_J1", 3: "GND"})
    b.add("J2", None, "SYNHDR", {1: "LINK_A", 2: "LINK_B_J2", 3: "GND"})
    b.res("LINK_B_J1", "LINK_B_J2", "0R1")
    b.add("D1", "Diode", "SYNTVS", {1: "LINK_B_J1", 2: "GND"})
    b.add("U1", None, "SYNOPA", {1: "OUT", 2: "INV", 3: "IN", 4: "-5V", 8: "+5V"})
    b.res("OUT", "INV")
    b.add("J3", None, "SYNHDR", {1: "IN", 2: "OUT", 3: "GND"})
    netlist, sheets = b.build({"SYNOPA.json": OPA})
    board = build_board(parse_netlist(netlist), DatasheetIndex([parse_datasheet(d, Path(n)) for n, d in sheets.items()]),
                        Patterns())
    cands = detect_rails(board, Patterns(), 3)
    result = split_blocks(board, verified_rails(cands, cands), 60_000)
    block = {r: blk for blk in result.blocks for r in blk.components}
    c2c = block["J1"]
    assert c2c.kind == "passthrough" and c2c.name == "J1 ↔ J2 hatları"
    assert {"J1", "J2", "R1", "D1"} == set(c2c.components)
    assert block["J3"] is block["U1"]                       # entegreye giden konnektör kendi devresinde


def test_ic_count_limit_is_off_by_default(large):
    board, rails = large
    from pcb_analyzer.config import Thresholds
    assert Thresholds().block_max_ics == 0
    unlimited = split_blocks(board, rails, 10_000_000, max_ics=0)
    limited = split_blocks(board, rails, 10_000_000, max_ics=6)
    assert max(len(b.ics) for b in unlimited.blocks) > 6 >= max(len(b.ics) for b in limited.blocks)


def test_rail_only_indicator_leds_share_one_block():
    """Kullanıcı bildirimi 2026-11-15: yalnız raylara giden gösterge LED'i + direnç tek başına blok oluyordu.
    Bu küçük devreler tek bir blokta toplanır; entegrenin sürdüğü LED entegrenin bloğunda kalır."""
    from pcb_analyzer.blocks import INDICATOR

    def with_leds():
        nl, sheets = small_board()
        def add(ref, typ, pins, value=None):
            nl["components"].append({"refdes": ref, "type": typ, "value": value, "populated": True,
                                     "part_number": f"PN-{ref}",
                                     "pins": [{"pin": str(i), "net": n} for i, n in enumerate(pins, 1)]})
        add("R90", "Resistor", ["+5V", "LED5_A"], "1k"); add("D90", "LED", ["LED5_A", "GND"])
        add("R91", "Resistor", ["3V3", "LED3_A"], "470"); add("D91", "LED", ["LED3_A", "GND"])
        add("R92", "Resistor", ["CTRL_A", "LEDC_A"], "1k"); add("D92", "LED", ["LEDC_A", "GND"])  # entegre sürüyor
        for c in nl["components"]:
            for p in c["pins"]:
                net = next((n for n in nl["nets"] if n["name"] == p["net"]), None)
                if net is None:
                    net = {"name": p["net"], "class": "signal", "connections": []}
                    nl["nets"].append(net)
                if {"refdes": c["refdes"], "pin": p["pin"]} not in net["connections"]:
                    net["connections"].append({"refdes": c["refdes"], "pin": p["pin"]})
        return nl, sheets

    board, rails = board_and_rails(with_leds)
    result = split_blocks(board, rails, 60_000)
    assert_partition(board, result)
    ind = [b for b in result.blocks if b.kind == INDICATOR]
    assert len(ind) == 1 and set(ind[0].components) == {"R90", "D90", "R91", "D91"}
    assert ind[0].name == "Besleme gösterge LED'leri ve küçük devreler"
    ctrl = next(b for b in result.blocks if "D92" in b.components)
    assert ctrl.kind != INDICATOR and any(b.ics for b in [ctrl])


def test_interface_paths_cross_series_resistor_in_other_block(fpga):
    """Kullanıcı isteği (2026-11-16): FPGA → 33 Ω seri direnç (ADC'nin bloğunda) → ADC hattında karşı uç
    eskiden modele hiç görünmüyordu; blok girdisine seri parçalar üzerinden yol eklenir."""
    board, rails = fpga
    result = split_blocks(board, rails, 41_800)
    rail_map = {r["net"]: r for r in rails}
    hub = next(b for b in result.blocks if "U1" in b.components)
    payload = block_payload(board, hub, rail_map)
    paths = payload["interface_paths"]
    assert any("R1 (33R)" in p and "U10.1" in p for p in paths["ADC_SCLK_F"])
    assert "ADC_SCLK_F" not in payload.get("interface_pins", {})       # tek adımda karşı uç yoktu
    assert all(p.startswith("→ ") for found in paths.values() for p in found)


def test_interface_paths_rules_and_capacitor_is_not_a_connector_line():
    """Bobin/ferrit üzerinden devam eder, dirençte durur, kondansatörden geçmez, DNP'de durur; konnektörler
    arası hat kondansatör üzerinden sayılmaz."""
    from types import SimpleNamespace as N
    from pcb_analyzer.payload import interface_context

    def comp(ref, typ, pins, value=None, populated=True):
        return {"refdes": ref, "type": typ, "value": value, "populated": populated, "part_number": "x",
                "pins": [{"pin": str(i), "net": n} for i, n in enumerate(pins, 1)]}
    comps = [comp("J1", "Connector", ["A", "B", "C", "D"]),
             comp("L1", "Inductor", ["A", "A2"], "10uH"), comp("FB1", "FerriteBead", ["A2", "A3"], "600R"),
             comp("U2", None, ["A3", "GND", "+5V"]),
             comp("R1", "Resistor", ["B", "B2"], "1k"), comp("U3", None, ["B2", "GND", "+5V"]),
             comp("C1", "Capacitor", ["C", "C2"], "100nF"), comp("J2", "Connector", ["C2", "D2"]),
             comp("R2", "Resistor", ["D", "D2"], "0R", populated=False)]
    members = {}
    for c in comps:
        for p in c["pins"]:
            members.setdefault(p["net"], []).append({"refdes": c["refdes"], "pin": p["pin"]})
    nl = {"board": {"name": "YOL"}, "components": comps, "warnings": [],
          "nets": [{"name": n, "class": "ground" if n == "GND" else "power" if n == "+5V" else "signal",
                    "connections": v} for n, v in members.items()]}
    board = build_board(parse_netlist(nl), DatasheetIndex([]), Patterns())
    rails = {"GND": {"net": "GND", "type": "ground"}, "+5V": {"net": "+5V", "type": "positive_supply",
                                                              "nominal_voltage": 5.0}}
    iface = {"inputs": [], "outputs": [], "control": [],
             "unknown": [{"net": n, "blocks": []} for n in ("A", "B", "C", "D")]}
    ctx = interface_context(board, N(components=["J1"], interfaces=iface), rails)
    paths = ctx["interface_paths"]
    assert paths["A"] == ["→ L1 (10uH) → FB1 (600R) → A3: U2.1"]
    assert paths["B"] == ["→ R1 (1k) → B2: U3.1"]
    assert "C" not in paths                                              # kondansatörden geçmez
    assert paths["D"] == ["→ R2 (0R) [DNP, dizili değil] → D2"]
    assert not ctx.get("connector_links")                                # C1 üzerinden hat sayılmaz


def test_connector_lines_grouped_by_connectors_and_packed_by_connectivity():
    """Kullanıcı bildirimi (2026-11-17): bütün konnektör hatları tek blokta toplanıp refdes sırasıyla
    bölünüyordu (önce bütün C'ler, sonra R'ler); hattın direnci ve kondansatörü ayrı bloklara düşüyor, arayüz
    kayıtları girdiyi bütçenin üstüne çıkarıyordu. Hatlar konnektörlerine göre ayrı bloklarda, bölme bağlantı
    sırasıyla."""
    from pcb_analyzer.config import Patterns
    from pcb_analyzer.datasheets.loader import DatasheetIndex
    from pcb_analyzer.loading import build_board
    from pcb_analyzer.netlist.loader import parse_netlist
    comps = []

    def add(ref, typ, pins, value=None):
        comps.append({"refdes": ref, "type": typ, "value": value, "populated": True, "part_number": "PN",
                      "pins": [{"pin": str(i), "net": n} for i, n in enumerate(pins, 1)]})
    n_conn, lines = 4, 60
    for k in range(n_conn):
        ins = [f"M{k - 1}_{i}" for i in range(lines)] if k else []
        outs = [f"L{k}_{i}" for i in range(lines)] if k < n_conn - 1 else []
        add(f"J{k + 1}", "Connector", ins + outs + ["GND"])
    r = 0
    for k in range(n_conn - 1):
        for i in range(lines):
            r += 1
            add(f"R{r}", "Resistor", [f"L{k}_{i}", f"M{k}_{i}"], "33R")
            add(f"C{r}", "Capacitor", [f"M{k}_{i}", "GND"], "100pF")
    members = {}
    for c in comps:
        for p in c["pins"]:
            members.setdefault(p["net"], []).append({"refdes": c["refdes"], "pin": p["pin"]})
    nl = {"board": {"name": "ARKA"}, "components": comps, "warnings": [],
          "nets": [{"name": n, "class": "ground" if n == "GND" else "signal", "connections": v}
                   for n, v in members.items()]}
    board = build_board(parse_netlist(nl), DatasheetIndex([]), Patterns())
    rails = [{"net": "GND", "type": "ground", "nominal_voltage": 0.0}]
    big = split_blocks(board, rails, 1_000_000)
    names = sorted(b.name for b in big.blocks if b.kind == "passthrough")
    assert names and all("↔" in n for n in names)
    small = split_blocks(board, rails, 6_000)
    assert len([b for b in small.blocks if b.kind == "passthrough"]) > 1
    broken = [f"R{i}" for i in range(1, r + 1) if small.block_of[f"R{i}"] != small.block_of[f"C{i}"]]
    assert not broken
