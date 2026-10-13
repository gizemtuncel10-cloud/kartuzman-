"""Sentetik test kartı üreticisi (SPEC 10). Gerçek veri içermez.

Küçük kart (44 parça): 3 regülatör, op-amp, analog anahtar, EEPROM, pasifler, 2 konnektör,
7 test noktası, 3 DNP. Gerçek netlist'teki gibi entegrelerde ``type`` alanı yoktur (U3 hariç).

Bilerek konan uyumsuzluklar (Aşama 5 için):
  - U4: datasheet SPST diyor, netlist açıklaması SPDT.
  - U4: datasheet pin 6 "NC (bağlantısız)", netlist'te CTRL_B sinyali bağlı.
  - U4: datasheet V+ (pin 4) / V- (pin 7); netlist'te ters bağlı (pin 4 -> -5V, pin 7 -> +5V_A).
  - U6 (EEPROM): datasheet'i yok.

Dosyaları yeniden üretmek için:  python tests/synthetic.py
"""
from __future__ import annotations

import json
from pathlib import Path

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "small_board"
POWER_NETS = {"+12V_IN", "+5V", "-5V", "3V3", "+5V_A"}
GROUND_NETS = {"GND"}

# refdes: (type, mpn, value, description, {pin: net}, populated)
_ICS = {
    "U1": (None, "SYNREG5-TR", None, "REG(LIN,5V,1A)", {"1": "+12V_IN", "2": "GND", "3": "+5V"}),
    "U2": (None, "SYNINV5", None, "CHARGE PUMP INV(-5V)",
           {"1": "+5V", "2": "GND", "3": "-5V", "4": "N$1", "5": "N$2"}),
    "U3": ("Op-Amp", "SYNOPA2-REEL", None, "OPAMP(DUAL,RRIO)",
           {"1": "TIA_OUT", "2": "TIA_INV", "3": "VREF", "4": "-5V",
            "5": "SW_OUT", "6": "BUF_FB", "7": "SIG_OUT_BUF", "8": "+5V_A"}),
    "U4": (None, "SYNSW449DS-T1-E3", None, "ASW(SING,SPDT,155NS)",
           {"1": "SW_OUT", "2": "TIA_OUT", "3": "GND", "4": "-5V",
            "5": "CTRL_A", "6": "CTRL_B", "7": "+5V_A", "8": "VREF"}),
    "U5": (None, "SYNLDO33-T1", None, "LDO(3.3V,300MA)", {"1": "+5V", "2": "GND", "3": "3V3"}),
    "U6": (None, "SYNEE24C02", None, "EEPROM(I2C,2KBIT)",
           {"1": "GND", "2": "GND", "3": "GND", "4": "GND", "5": "SDA", "6": "SCL", "7": "WP", "8": "3V3"}),
}

_CAPS = {  # refdes: (net1, net2, value)
    "C1": ("+12V_IN", "GND", "10uF"), "C2": ("+5V", "GND", "10uF"), "C3": ("N$1", "N$2", "1uF"),
    "C4": ("-5V", "GND", "10uF"), "C5": ("3V3", "GND", "1uF"), "C6": ("+5V_A", "GND", "10uF"),
    "C7": ("TIA_OUT", "TIA_INV", "10pF"), "C8": ("VREF", "GND", "100nF"), "C9": ("3V3", "GND", "100nF"),
    "C10": ("+5V_A", "GND", "100nF"), "C11": ("-5V", "GND", "100nF"), "C12": ("+5V_A", "GND", "100nF"),
    "C13": ("-5V", "GND", "100nF"), "C14": ("SIG_OUT", "GND", "1nF"),
}
_RES = {
    "R1": ("TIA_OUT", "TIA_INV", "100k"), "R2": ("SIG_IN", "TIA_INV", "10k"),
    "R3": ("+5V_A", "VREF", "10k"), "R4": ("VREF", "GND", "10k"), "R5": ("BUF_FB", "SIG_OUT_BUF", "0R"),
    "R6": ("SIG_OUT_BUF", "SIG_OUT", "49.9R"), "R7": ("CTRL_A", "GND", "100k"),
    "R8": ("CTRL_A_IN", "CTRL_A", "1k"), "R9": ("CTRL_B", "3V3", "10k"), "R10": ("CTRL_B_IN", "CTRL_B", "1k"),
    "R11": ("WP", "GND", "0R"), "R12": ("SDA", "3V3", "4.7k"), "R13": ("SCL", "3V3", "4.7k"),
}
_DNP = {"R9": "BOM durum kolonu: dizili değil", "R11": "BOM durum kolonu: dizili değil",
        "C14": "BOM durum kolonu: dizili değil"}
_VALUE_FROM_MPN = {"C3", "C7", "R5", "R6"}

_CONNECTORS = {
    "J1": {"1": "+12V_IN", "2": "GND", "3": "SIG_IN", "4": "SIG_OUT", "5": "CTRL_A_IN", "6": "CTRL_B_IN"},
    "J2": {"1": "3V3", "2": "GND", "3": "SDA", "4": "SCL"},
}
_TEST_POINTS = {"TP1": "+5V", "TP2": "-5V", "TP3": "3V3", "TP4": "TIA_OUT", "TP5": "SIG_OUT",
                "TP6": "GND", "TP7": "CTRL_A"}


def _net_class(net: str) -> str:
    if net in GROUND_NETS:
        return "ground"
    if net in POWER_NETS:
        return "power"
    return "signal"


def _pin(number: str, net: str, passive: bool) -> dict:
    pin = {"pin": number, "net": net}
    # Dönüştürücü gibi: pintype çıkarımla, yalnız bazı pinlerde.
    if passive:
        pin["pintype"] = "passive"
    elif _net_class(net) in ("power", "ground"):
        pin["pintype"] = "power_in"
    return pin


def small_board() -> tuple[dict, dict[str, dict]]:
    components = []
    for refdes, (typ, mpn, _value, desc, pins) in _ICS.items():
        comp = {"refdes": refdes, "part_number": f"SYN-{refdes}", "manufacturer_pn": mpn}
        if typ:
            comp["type"] = typ
        comp.update({"manufacturer": "SENTETIK", "description": desc, "populated": True,
                     "pins": [_pin(n, net, False) for n, net in pins.items()]})
        components.append(comp)
    for table, typ, unit in ((_CAPS, "Capacitor", "CAP"), (_RES, "Resistor", "RES")):
        for refdes, (n1, n2, value) in table.items():
            comp = {"refdes": refdes, "part_number": f"SYN-{refdes}", "manufacturer_pn": f"SYN{unit}{value.upper()}",
                    "type": typ, "value": value}
            if refdes in _VALUE_FROM_MPN:
                comp["value_source"] = "mpn"
            comp.update({"manufacturer": "SENTETIK", "description": f"{unit}({value})",
                         "populated": refdes not in _DNP})
            if refdes in _DNP:
                comp["dnp_note"] = _DNP[refdes]
            comp["pins"] = [_pin("1", n1, True), _pin("2", n2, True)]
            components.append(comp)
    components.append({"refdes": "FB1", "part_number": "SYN-FB1", "manufacturer_pn": "SYNFB600R",
                       "type": "FerriteBead", "manufacturer": "SENTETIK", "description": "FB(600R@100MHZ)",
                       "populated": True, "pins": [_pin("1", "+5V", True), _pin("2", "+5V_A", True)]})
    components.append({"refdes": "D1", "part_number": "SYN-D1", "manufacturer_pn": "SYNTVS5V",
                       "type": "Diode", "manufacturer": "SENTETIK", "description": "TVS(5V)",
                       "populated": True, "pins": [_pin("1", "SIG_OUT", True), _pin("2", "GND", True)]})
    for refdes, pins in _CONNECTORS.items():
        components.append({"refdes": refdes, "part_number": f"SYN-{refdes}", "manufacturer_pn": f"SYNHDR{len(pins)}",
                           "manufacturer": "SENTETIK", "description": f"HEADER({len(pins)}P)", "populated": True,
                           "pins": [_pin(n, net, True) for n, net in pins.items()]})
    for refdes, net in _TEST_POINTS.items():
        components.append({"refdes": refdes, "type": "TestPoint", "populated": True,
                           "pins": [{"pin": "1", "net": net}]})

    members: dict[str, list[dict]] = {}
    for comp in components:
        for p in comp["pins"]:
            members.setdefault(p["net"], []).append({"refdes": comp["refdes"], "pin": p["pin"]})
    nets = [{"name": n, "class": _net_class(n), "connections": conns} for n, conns in sorted(members.items())]

    netlist = {
        "board": {
            "name": "SYNBOARD-SMALL",
            "source_files": ["SYNBOARD-SMALL.tgz", "SYNBOARD-SMALL_bom_filled.xlsx"],
            "generated_at": "2026-01-01T00:00:00+00:00",
            "schema_version": "1.0",
            "stats": {"components": len(components), "nets": len(nets), "circuits": 1,
                      "pins": sum(len(c["pins"]) for c in components)},
        },
        "components": components,
        "nets": nets,
        "warnings": [
            f"BOM: {len(_DNP)} parça DİZİLMİYOR olarak işaretlendi (populated=false) — gerekçe dnp_note alanında",
            f"{len(_VALUE_FROM_MPN)} pasifin değeri üretici parça numarasından çıkarıldı (value_source: mpn)",
        ],
    }
    return netlist, _datasheets()


def _ds(mpn: str, kind: str, purpose: str, specs: dict, pins: list[tuple[str, str, str]]) -> dict:
    return {
        "1. TEMEL BİLGİLER": {"Üretici": "SENTETIK", "Parça numarası (MPN)": mpn, "Tip": kind,
                              "Ürün ailesi": "Sentetik", "Tanım": kind},
        "2. NE İŞE YARAR?": purpose,
        "3. TEKNİK ÖZELLİKLER": specs,
        "4. PINLER VE PIN FONKSİYONLARI": [
            {"Pin numarası": n, "Pin adı": name, "Görevi": duty, "Elektriksel karakteristiği": "Datasheet'te bulunmuyor",
             "Bağlantı şekli": "Datasheet'te bulunmuyor", "Önemli diğer elektriksel ayrıntılar": "Datasheet'te bulunmuyor"}
            for n, name, duty in pins
        ],
    }


def _datasheets() -> dict[str, dict]:
    return {
        "SYNREG5.json": _ds("SYNREG5", "Lineer regülatör", "Girişi 5V'a düşürür.",
                            {"Giriş gerilimi": "7V - 25V", "Çıkış gerilimi": "5V", "Sıcaklık": "Datasheet'te bulunmuyor"},
                            [("1", "IN", "Giriş"), ("2", "GND", "Toprak"), ("3", "OUT", "Çıkış")]),
        "SYNINV5.json": _ds("SYNINV5", "Şarj pompalı evirici", "+5V'tan -5V üretir.",
                            {"Besleme": "1.5V - 5.5V"},
                            [("1", "V+", "Besleme"), ("2", "GND", "Toprak"), ("3", "OUT", "Negatif çıkış"),
                             ("4", "CAP+", "Pompa kondansatörü +"), ("5", "CAP-", "Pompa kondansatörü -")]),
        "SYNOPA2.json": _ds("SYNOPA2", "Çift op-amp", "İki kanallı işlemsel yükselteç.",
                            {"Besleme": "±2.5V - ±6V", "GBW": "10MHz"},
                            [("1", "OUTA", "Çıkış A"), ("2", "-INA", "Eviren giriş A"), ("3", "+INA", "Evirmeyen giriş A"),
                             ("4", "V-", "Negatif besleme"), ("5", "+INB", "Evirmeyen giriş B"),
                             ("6", "-INB", "Eviren giriş B"), ("7", "OUTB", "Çıkış B"), ("8", "V+", "Pozitif besleme")]),
        "SYNSW449.json": _ds("SYNSW449", "SPST analog anahtar", "Tek kutuplu tek yollu analog anahtar.",
                             {"Besleme": "±4.5V - ±6V", "Lojik HIGH": "2.4V", "Lojik LOW": "0.8V"},
                             [("1", "D", "Ortak uç"), ("2", "S", "Kaynak"), ("3", "GND", "Toprak"),
                              ("4", "V+", "Pozitif besleme"), ("5", "IN", "Lojik kontrol girişi"),
                              ("6", "NC", "NC (bağlantısız)"), ("7", "V-", "Negatif besleme"),
                              ("8", "NC", "NC (bağlantısız)")]),
        "SYNLDO33.json": _ds("SYNLDO33", "LDO regülatör", "5V'tan 3.3V üretir.",
                             {"Giriş gerilimi": "2.5V - 6V", "Çıkış gerilimi": "3.3V"},
                             [("1", "IN", "Giriş"), ("2", "GND", "Toprak"), ("3", "OUT", "Çıkış")]),
        "SYNUNUSED.json": _ds("SYNUNUSED", "Kullanılmayan parça", "Bu kartta yok.", {}, [("1", "X", "-")]),
    }


def large_board(channels: int = 300, seed: int = 0) -> tuple[dict, dict[str, dict]]:
    """Binlerce parçalık kart: kanallar zincir hâlinde bağlı (tek dev küme), ortak kontrol hatları,
    her 20 kanalda bir konnektör, her kanalda dekuplaj. Blok ayırma ve bütçe testleri için."""
    import random
    rnd = random.Random(seed)
    mpns = [f"SYNAMP{i}" for i in range(5)]
    comps: list[dict] = []

    def add(refdes, typ, mpn, pins, value=None):
        comp = {"refdes": refdes, "manufacturer_pn": mpn, "populated": True,
                "pins": [{"pin": n, "net": net} for n, net in pins.items()]}
        if typ:
            comp["type"] = typ
        if value:
            comp["value"] = value
        comps.append(comp)

    r = c = 0
    for ch in range(channels):
        u = f"U{ch + 1}"
        inp = f"CH{ch}_OUT" if ch else "CH_IN"
        out, inv, mid = f"CH{ch + 1}_OUT", f"CH{ch + 1}_INV", f"CH{ch + 1}_MID"
        add(u, None, rnd.choice(mpns), {"1": out, "2": inv, "3": mid, "4": "-5V", "5": f"CTRL_BUS{ch // 10}",
                                        "8": "+5V"})
        for a, b in ((inp, mid), (inv, out), (inv, "GND"), (mid, "GND")):
            r += 1
            add(f"R{r}", "Resistor", "SYNRES", {"1": a, "2": b}, "10k")
        for a, b in (("+5V", "GND"), ("-5V", "GND")):
            c += 1
            add(f"C{c}", "Capacitor", "SYNCAP", {"1": a, "2": b}, "100nF")
        if ch % 20 == 0:
            add(f"J{ch // 20 + 1}", None, "SYNHDR",
                {"1": inp, "2": "GND", "3": f"CTRL_BUS{ch // 10}", "4": "+5V"})
            add(f"TP{ch // 20 + 1}", "TestPoint", None, {"1": out})

    members: dict[str, list[dict]] = {}
    for comp in comps:
        for p in comp["pins"]:
            members.setdefault(p["net"], []).append({"refdes": comp["refdes"], "pin": p["pin"]})
    nets = [{"name": n, "class": _net_class(n), "connections": v} for n, v in members.items()]
    netlist = {"board": {"name": "SYNBOARD-LARGE"}, "components": comps, "nets": nets, "warnings": []}
    sheets = {
        f"{m}.json": _ds(m, "Op-amp", "Sentetik yükselteç.", {"Besleme": "±5V"},
                         [("1", "OUT", "Çıkış"), ("2", "-IN", "Eviren giriş"), ("3", "+IN", "Evirmeyen giriş"),
                          ("4", "V-", "Negatif besleme"), ("5", "EN", "Etkinleştirme"), ("8", "V+", "Pozitif besleme")])
        for m in mpns
    }
    return netlist, sheets


FPGA_POWER_NETS = {"VCCINT", "VCCAUX", "3V3", "+5V", "+12V", "-5V"}


def fpga_board() -> tuple[dict, dict[str, dict]]:
    """Merkez entegreli kart (177 parça): 484 pinli FPGA (U1) ADC/DAC analog zincirine, SDRAM'e (U30),
    Ethernet PHY'ye (U40), RS-232'ye (U50), konfigürasyon flash'ına (U60), osilatöre (Y1), 16 LED'e ve
    40 pinli GPIO konnektörüne (J1) bağlı. Merkez entegre ayrımı (blok ayırma 2b) testleri için."""
    comps: list[dict] = []
    fpga_pins: dict[str, str] = {}
    io_numbers = iter(range(1, 400))
    count = {"R": 0, "C": 0}

    def add(refdes, typ, mpn, pins, value=None, desc=None):
        comp = {"refdes": refdes, "manufacturer_pn": mpn, "populated": True,
                "pins": [{"pin": str(n), "net": net} for n, net in pins.items()]}
        for key, val in (("type", typ), ("value", value), ("description", desc)):
            if val:
                comp[key] = val
        comps.append(comp)

    def passive(prefix, typ, mpn, a, b, value):
        count[prefix] += 1
        add(f"{prefix}{count[prefix]}", typ, mpn, {1: a, 2: b}, value)

    def res(a, b, value="33R"):
        passive("R", "Resistor", "SYNRES", a, b, value)

    def cap(a, b="GND", value="100nF"):
        passive("C", "Capacitor", "SYNCAP", a, b, value)

    def fpga_io(net):
        fpga_pins[f"IO{next(io_numbers)}"] = net

    def via_resistor(signals):
        """FPGA pini -> 33R seri direnç -> çevre birimi."""
        for sig in signals:
            res(sig, sig + "_F")
            fpga_io(sig + "_F")

    # FPGA besleme pinleri ve dekuplaj
    for name, net, n in (("VCCINT", "VCCINT", 20), ("VCCAUX", "VCCAUX", 10), ("VCCO", "3V3", 16), ("GND", "GND", 40)):
        for i in range(n):
            fpga_pins[f"{name}{i}"] = net
    for i in range(60):
        cap(("VCCINT", "VCCAUX", "3V3")[i % 3])
    # Regülatörler
    add("U90", None, "SYNBUCK1V0", {1: "+12V", 2: "GND", 3: "VCCINT", 4: "SW1"})
    add("L1", "Inductor", "SYNL", {1: "SW1", 2: "VCCINT"})
    add("U91", None, "SYNLDO1V8", {1: "3V3", 2: "GND", 3: "VCCAUX"})
    add("U92", None, "SYNBUCK3V3", {1: "+12V", 2: "GND", 3: "3V3", 4: "SW2"})
    add("L2", "Inductor", "SYNL", {1: "SW2", 2: "3V3"})
    # ADC ve analog ön kat
    via_resistor(("ADC_SCLK", "ADC_MISO", "ADC_CS", "ADC_DRDY"))
    add("U10", None, "SYNADC24", {1: "ADC_SCLK", 2: "ADC_MISO", 3: "ADC_CS", 4: "ADC_DRDY", 5: "AIN_P",
                                  6: "AIN_N", 7: "+5V", 8: "GND", 9: "VREF"})
    add("U11", "Op-Amp", "SYNOPA", {1: "AIN_P", 2: "AFE_INV", 3: "AFE_IN", 4: "-5V", 8: "+5V"})
    res("AFE_INV", "AIN_P", "10k")
    res("AFE_IN", "ANALOG_IN", "1k")
    cap("AIN_P", "AIN_N", "1nF")
    cap("VREF")
    add("U12", None, "SYNREF25", {1: "+5V", 2: "GND", 3: "VREF"})
    # DAC ve çıkış yükselteci
    via_resistor(("DAC_SCLK", "DAC_MOSI", "DAC_CS"))
    add("U20", None, "SYNDAC16", {1: "DAC_SCLK", 2: "DAC_MOSI", 3: "DAC_CS", 4: "DAC_OUT", 5: "+5V", 6: "GND",
                                  7: "VREF"})
    add("U21", "Op-Amp", "SYNOPA", {1: "AOUT", 2: "DAC_FB", 3: "DAC_OUT", 4: "-5V", 8: "+5V"})
    res("AOUT", "DAC_FB", "10k")
    res("AOUT", "ANALOG_OUT", "49R9")
    # 16 bit SDRAM: 39 hat doğrudan FPGA'ya
    sdram = {"VDD": "3V3", "VSS": "GND"}
    for pin in [f"DQ{i}" for i in range(16)] + [f"A{i}" for i in range(13)] + [
            "CLK", "CKE", "CS", "RAS", "CAS", "WE", "BA0", "BA1", "DQML", "DQMH"]:
        sdram[pin] = f"SD_{pin}"
        fpga_io(f"SD_{pin}")
    add("U30", None, "SYNSDRAM256", sdram)
    # Ethernet PHY (RMII), trafo, RJ45
    phy = {"TXP": "TXP", "TXN": "TXN", "RXP": "RXP", "RXN": "RXN", "VDD": "3V3", "GND": "GND"}
    for pin in ("TXD0", "TXD1", "TX_EN", "RXD0", "RXD1", "CRS_DV", "MDC", "MDIO", "REFCLK", "RST"):
        phy[pin] = f"ETH_{pin}"
        fpga_io(f"ETH_{pin}")
    add("U40", None, "SYNPHY", phy)
    add("T1", "Transformer", "SYNMAG", {1: "TXP", 2: "TXN", 3: "RXP", 4: "RXN", 5: "J_TXP", 6: "J_TXN",
                                        7: "J_RXP", 8: "J_RXN"})
    add("J4", None, "SYNRJ45", {1: "J_TXP", 2: "J_TXN", 3: "J_RXP", 6: "J_RXN"})
    for sig in ("TXP", "TXN", "RXP", "RXN"):
        res(sig, "3V3", "49R9")
    # Konfigürasyon flash'ı, RS-232, osilatör
    for net in ("FL_CLK", "FL_MOSI", "FL_MISO", "FL_CS", "UART_TX", "UART_RX", "CLK50"):
        fpga_io(net)
    add("U60", None, "SYNFLASH", {1: "FL_CS", 2: "FL_MISO", 5: "FL_MOSI", 6: "FL_CLK", 8: "3V3", 4: "GND"})
    add("U50", None, "SYNRS232", {1: "UART_TX", 2: "UART_RX", 3: "RS_TX", 4: "RS_RX", 5: "3V3", 6: "GND"})
    add("J5", None, "SYNDB9", {2: "RS_RX", 3: "RS_TX", 5: "GND"})
    add("Y1", None, "SYNOSC50", {1: "3V3", 2: "GND", 3: "CLK50"})
    # LED'ler
    for i in range(16):
        fpga_io(f"LED{i}")
        res(f"LED{i}", f"LED{i}_K", "330R")
        add(f"D{i + 1}", "Diode", "SYNLED", {1: "3V3", 2: f"LED{i}_K"})
    # 40 pinli GPIO konnektörü, seri dirençlerle
    via_resistor([f"GPIO{i}" for i in range(40)])
    header = {i + 1: f"GPIO{i}" for i in range(40)}
    header[41] = "GND"
    add("J1", None, "SYNHDR40", header)
    add("J2", None, "SYNPWR", {1: "+12V", 2: "GND", 3: "+5V", 4: "-5V", 5: "ANALOG_IN", 6: "ANALOG_OUT"})
    add("U1", None, "SYNFPGA484", fpga_pins, desc="FPGA 484BGA")
    for i, net in enumerate(("ADC_MISO", "AIN_P", "DAC_OUT", "AOUT", "CLK50", "SD_CLK", "ETH_REFCLK"), start=1):
        add(f"TP{i}", "TestPoint", None, {1: net})

    members: dict[str, list[dict]] = {}
    for comp in comps:
        for p in comp["pins"]:
            members.setdefault(p["net"], []).append({"refdes": comp["refdes"], "pin": p["pin"]})

    def net_class(net):
        return "ground" if net == "GND" else "power" if net in FPGA_POWER_NETS else "signal"

    nets = [{"name": n, "class": net_class(n), "connections": v} for n, v in members.items()]
    netlist = {"board": {"name": "SYN-FPGA"}, "components": comps, "nets": nets, "warnings": []}
    # FPGA datasheet'i 484 pin; kartta bağlı olmayan G/Ç pinleri de listede.
    names = list(fpga_pins) + [f"IO{k}" for k in range(400, 400 + 484 - len(fpga_pins))]
    sheets = {"SYNFPGA484.json": _ds("SYNFPGA484", "FPGA", "Programlanabilir lojik.",
                                     {"Çekirdek": "1.0V", "G/Ç": "3.3V"},
                                     [(n, n, "Genel amaçlı G/Ç" if n.startswith("IO") else "Besleme/toprak")
                                      for n in names])}
    for mpn, kind in (("SYNADC24", "ADC"), ("SYNOPA", "Op-amp"), ("SYNDAC16", "DAC"), ("SYNSDRAM256", "SDRAM"),
                      ("SYNPHY", "Ethernet PHY"), ("SYNFLASH", "SPI Flash"), ("SYNRS232", "RS-232"),
                      ("SYNREF25", "Referans")):
        sheets[f"{mpn}.json"] = _ds(mpn, kind, kind, {"Besleme": "3.3V"}, [("1", "P1", "x")])
    return netlist, sheets


def write_fixtures(target: Path = FIXTURE_DIR) -> None:
    netlist, datasheets = small_board()
    ds_dir = target / "datasheets"
    ds_dir.mkdir(parents=True, exist_ok=True)
    (target / "synthetic_board.json").write_text(json.dumps(netlist, ensure_ascii=False, indent=2), encoding="utf-8")
    for name, data in datasheets.items():
        (ds_dir / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    write_fixtures()
    print(f"Yazıldı: {FIXTURE_DIR}")
