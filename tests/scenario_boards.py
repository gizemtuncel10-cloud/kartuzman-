"""Senaryo kartları (sentetik): gerçek kartlarda görülen yapılar ve bozukluklar. Her fonksiyon
(netlist, datasheet'ler, beklentiler) döndürür. Bkz. test_board_scenarios.py."""
from __future__ import annotations


def ds(mpn, kind, purpose, specs, pins):
    return {
        "1. TEMEL BİLGİLER": {"Üretici": "SENTETIK", "Parça numarası (MPN)": mpn, "Tip": kind,
                              "Ürün ailesi": "Sentetik", "Tanım": kind},
        "2. NE İŞE YARAR?": purpose,
        "3. TEKNİK ÖZELLİKLER": specs,
        "4. PINLER VE PIN FONKSİYONLARI": [
            {"Pin numarası": n, "Pin adı": name, "Görevi": duty, "Elektriksel karakteristiği": "Datasheet'te bulunmuyor",
             "Bağlantı şekli": "Datasheet'te bulunmuyor", "Önemli diğer elektriksel ayrıntılar": "Datasheet'te bulunmuyor"}
            for n, name, duty in pins],
    }


class B:
    def __init__(self, name, power=(), ground=("GND",)):
        self.name, self.power, self.ground = name, set(power), set(ground)
        self.comps = []
        self.n = {}

    def nxt(self, p):
        self.n[p] = self.n.get(p, 0) + 1
        return f"{p}{self.n[p]}"

    def add(self, refdes, pins, typ=None, mpn=None, value=None, desc=None, populated=True, **extra):
        c = {"refdes": refdes, "populated": populated,
             "pins": [{"pin": str(k), "net": v} for k, v in pins.items()]}
        for k, v in (("type", typ), ("manufacturer_pn", mpn), ("value", value), ("description", desc)):
            if v is not None:
                c[k] = v
        c.update(extra)
        self.comps.append(c)
        return refdes

    def r(self, a, b, value, refdes=None, typed=True, **kw):
        refdes = refdes or self.nxt("R")
        return self.add(refdes, {1: a, 2: b}, "Resistor" if typed else None, f"RES-{value}", value,
                        f"RES {value} 1% 0402", **kw)

    def c(self, a, b="GND", value="100nF", refdes=None, typed=True, **kw):
        refdes = refdes or self.nxt("C")
        return self.add(refdes, {1: a, 2: b}, "Capacitor" if typed else None, f"CAP-{value}", value,
                        f"CAP CER {value} 50V X7R 0402", **kw)

    def build(self, warnings=()):
        members = {}
        for comp in self.comps:
            for p in comp["pins"]:
                if p["net"]:
                    members.setdefault(p["net"], []).append({"refdes": comp["refdes"], "pin": p["pin"]})

        def cls(n):
            return "ground" if n in self.ground else "power" if n in self.power else "signal"
        nets = [{"name": n, "class": cls(n), "connections": v} for n, v in members.items()]
        stats = {"components": len(self.comps), "nets": len(nets), "circuits": 1,
                 "pins": sum(len(c["pins"]) for c in self.comps)}
        return {"board": {"name": self.name, "stats": stats}, "components": self.comps, "nets": nets,
                "warnings": list(warnings)}


# --- A: buck + MCU + EEPROM -------------------------------------------------------------------

def board_a():
    b = B("KART-A-BUCK-MCU", power={"VIN_24V", "VIN_F", "/PWR/+3V3"})
    V33 = "/PWR/+3V3"
    b.add("J1", {1: "VIN_24V", 2: "GND"}, None, "HDR-2", desc="CONN HEADER 2P 5.08MM")
    b.add("F1", {1: "VIN_24V", 2: "VIN_F"}, None, "FUSE-2A", desc="FUSE 2A 1206 FAST")
    b.add("D1", {1: "VIN_F", 2: "GND"}, None, "TVS33", desc="TVS DIODE 33V SMB")
    b.c("VIN_F", value="10uF")
    b.add("U1", {1: "VIN_F", 2: "GND", 3: "EN_BUCK", 4: "FB_BUCK", 5: "SW", 6: "BST"}, None, "SYNBUCK",
          desc="IC REG BUCK 28V 2A")
    b.r("VIN_F", "EN_BUCK", "100k")
    b.r("EN_BUCK", "GND", "20k")
    b.c("BST", "SW", "100nF")
    b.add("L1", {1: "SW", 2: V33}, "Inductor", "IND-10UH", "10uH", "IND 10UH 3A")
    b.r(V33, "FB_BUCK", "45.3k")
    b.r("FB_BUCK", "GND", "10k")
    b.c(V33, value="22uF")
    b.c(V33, value="22uF")
    # MCU, VDDA ferritten sonra adsız yerel besleme
    b.add("U2", {1: V33, 2: "GND", 3: "NRST", 4: "PA0", 5: "PA1", 6: "SCL", 7: "SDA", 8: "OSC_IN", 9: "OSC_OUT",
                 10: "SWDIO", 11: "SWCLK", 12: "BOOT0", 13: "N$12", 14: "GND"}, None, "SYNMCU", desc="IC MCU 32BIT")
    b.add("FB1", {1: V33, 2: "N$12"}, "FerriteBead", "FB600", "600R", "FERRITE BEAD 600R 0603")
    b.c("N$12", value="1uF", typed=False)
    b.c("N$12", value="0.1μF", typed=False)          # Yunanca mu (U+03BC)
    b.r(V33, "NRST", "10k")
    b.c("NRST", value="100nF")
    b.r("BOOT0", "GND", "10k")
    b.add("J2", {1: V33, 2: "SWDIO", 3: "SWCLK", 4: "NRST", 5: "GND"}, None, "HDR-5", desc="CONN HEADER 5P SWD")
    b.r(V33, "SCL", "4k7")
    b.r(V33, "SDA", "4K7")
    b.add("U3", {1: "GND", 2: "GND", 3: "GND", 4: "GND", 5: "SDA", 6: "SCL", 7: "GND", 8: V33}, None, "SYNEE",
          desc="IC EEPROM 256KBIT I2C")
    b.add("Y1", {1: "OSC_IN", 2: "OSC_OUT"}, None, "XTAL8M", desc="XTAL 8MHZ 20PF SMD")
    b.c("OSC_IN", value="20pF")
    b.c("OSC_OUT", value="20pF")
    b.r("PA0", "LED_A", "330R")
    b.add("D2", {1: "LED_A", 2: "GND"}, None, "LED-G", desc="LED GREEN 0603")
    b.r("PA1", "J3_1", "1k", typed=False)
    b.add("J3", {1: "J3_1", 2: "GND"}, None, "HDR-2", desc="CONN HEADER 2P")
    for i, net in enumerate(("/PWR/+3V3", "VIN_F", "SCL", "EN_BUCK", "FB_BUCK"), 1):
        b.add(f"TP{i}", {1: net}, "TestPoint")
    sheets = {
        "SYNBUCK.json": ds("SYNBUCK", "Senkron buck DC/DC dönüştürücü", "24V girişten ayarlı çıkış üretir.",
                           {"Giriş gerilimi": "4.5V - 28V", "Geri besleme gerilimi (VFB)": "0.6V",
                            "Lojik HIGH (EN)": "1.2V", "Lojik LOW (EN)": "0.4V"},
                           [("1", "VIN", "Giriş"), ("2", "GND", "Toprak"), ("3", "EN", "Etkinleştirme girişi"),
                            ("4", "FB", "Geri besleme"), ("5", "SW", "Anahtarlama düğümü"), ("6", "BST", "Bootstrap")]),
        "SYNMCU.json": ds("SYNMCU", "32 bit mikrodenetleyici", "Kartı yönetir.",
                          {"Besleme gerilimi": "1.7V - 3.6V", "Lojik HIGH": "2.0V", "Lojik LOW": "0.8V"},
                          [("1", "VDD", "Dijital besleme"), ("2", "VSS", "Toprak"), ("3", "NRST", "Reset girişi (aktif düşük)"),
                           ("4", "PA0", "GPIO"), ("5", "PA1", "GPIO"), ("6", "PB6", "I2C SCL"), ("7", "PB7", "I2C SDA"),
                           ("8", "OSC_IN", "Osilatör girişi"), ("9", "OSC_OUT", "Osilatör çıkışı"),
                           ("10", "SWDIO", "Hata ayıklama veri"), ("11", "SWCLK", "Hata ayıklama saat"),
                           ("12", "BOOT0", "Önyükleme seçimi girişi"), ("13", "VDDA", "Analog besleme"),
                           ("14", "VSSA", "Analog toprak")]),
        "SYNEE.json": ds("SYNEE", "I2C EEPROM", "Ayar saklar.",
                         {"Besleme gerilimi": "1.7V - 5.5V"},
                         [("1", "A0", "Adres girişi"), ("2", "A1", "Adres girişi"), ("3", "A2", "Adres girişi"),
                          ("4", "GND", "Toprak"), ("5", "SDA", "Seri veri"), ("6", "SCL", "Seri saat"),
                          ("7", "WP", "Yazma koruma girişi"), ("8", "VCC", "Besleme")]),
    }
    expect = {
        "rail_voltages": {"VIN_24V": 24.0, "VIN_F": 24.0, V33: 3.3},
        "dc": {"EN_BUCK": 4.0},
        "regulator": {"U1": 3.318},
        "control": {"U1.3": "HIGH", "U2.12": "LOW", "U2.3": "HIGH", "U3.7": "LOW"},
        "types": {"F1": "Fuse", "D1": "TVS-Diode", "Y1": "Crystal", "J1": "Connector", "C6": "Capacitor"},
        "no_disc_kinds_on": {"U2": ["supply_pin_not_on_rail"]},   # VDDA ferritten sonra: gerçek sorun değil
    }
    return b.build(), sheets, expect


# --- B: analog ön kat --------------------------------------------------------------------------

def board_b():
    b = B("KART-B-AFE", power={"+12V", "-12V", "+5V", "VREF_2V5"})
    b.add("J1", {1: "+12V", 2: "GND", 3: "-12V"}, "Connector", "HDR3", desc="CONN 3P POWER")
    b.add("U3", {1: "+12V", 2: "GND", 3: "+5V"}, None, "SYNLDO5", desc="IC REG LDO 5V")
    b.c("+5V", value="10uF")
    # U1 çift op-amp: A evirici (-4.7, Cf 100pF), B evirmeyen (1+9.1)
    b.add("U1", {1: "OUTA", 2: "INA_N", 3: "GND", 4: "-12V", 5: "OUTA", 6: "INB_N", 7: "OUTB", 8: "+12V"}, None,
          "SYNOPA2", desc="IC OPAMP DUAL")
    b.add("J2", {1: "AIN", 2: "GND"}, None, "BNC", desc="CONN BNC 50R")
    b.r("AIN", "INA_N", "10k")
    b.r("OUTA", "INA_N", "47k")
    b.c("OUTA", "INA_N", "100pF")
    b.r("OUTB", "INB_N", "9K1")
    b.r("INB_N", "GND", "1k0")
    b.r("OUTB", "INB_N", "10k", populated=False, dnp_note="kazanç seçeneği")
    # U2 tampon: VMID = 2.5 V (bölücü), V- GND'de (tek besleme)
    b.add("U2", {1: "VMID_BUF", 2: "VMID_BUF", 3: "VMID", 4: "GND", 8: "+5V"}, None, "SYNOPA1", desc="IC OPAMP RRIO")
    b.r("+5V", "VMID", "10k")
    b.r("VMID", "GND", "10k")
    b.c("VMID", value="1uF")
    # U4 alçak geçiren: Cf Yunanca mu ile
    b.add("U4", {1: "LP_OUT", 2: "LP_N", 3: "GND", 4: "-12V", 8: "+12V"}, None, "SYNOPA1", desc="IC OPAMP RRIO")
    b.r("OUTB", "LP_N", "10k")
    b.r("LP_OUT", "LP_N", "10k")
    b.c("LP_OUT", "LP_N", "0.1μF")
    # U5 analog anahtar: netlist SPST, datasheet SPDT
    b.add("U5", {1: "LP_OUT", 2: "ADC_IN", 3: "GND", 4: "+5V", 5: "SEL", 6: "VMID_BUF", 7: "GND"}, None,
          "SYNSW", desc="IC ANALOG SWITCH SPST")
    b.r("+5V", "SEL", "10k")
    # U6 ADC + U7 referans
    b.add("U7", {1: "+5V", 2: "GND", 3: "VREF_2V5"}, None, "SYNREF25", desc="IC VREF 2.5V")
    b.c("VREF_2V5", value="1uF")
    b.add("U6", {1: "+5V", 2: "GND", 3: "ADC_IN", 4: "VREF_2V5", 5: "CS", 6: "SCLK", 7: "DOUT", 8: "DIN"}, None,
          "SYNADC", desc="IC ADC 16BIT SPI")
    b.add("J3", {1: "CS", 2: "SCLK", 3: "DOUT", 4: "DIN", 5: "GND"}, None, "HDR5", desc="CONN HEADER 5P SPI")
    for i, net in enumerate(("OUTA", "OUTB", "ADC_IN", "VMID_BUF", "-12V"), 1):
        b.add(f"TP{i}", {1: net}, "TestPoint")
    opa1 = [("1", "OUT", "Çıkış"), ("2", "-IN", "Eviren giriş"), ("3", "+IN", "Evirmeyen giriş"),
            ("4", "V-", "Negatif besleme"), ("8", "V+", "Pozitif besleme")]
    sheets = {
        "SYNLDO5.json": ds("SYNLDO5", "LDO regülatör", "12V'tan 5V üretir.",
                           {"Giriş gerilimi": "6V - 16V", "Çıkış gerilimi": "5V"},
                           [("1", "IN", "Giriş"), ("2", "GND", "Toprak"), ("3", "OUT", "Çıkış")]),
        "SYNOPA2.json": ds("SYNOPA2", "Çift op-amp", "İki kanallı yükselteç.", {"Besleme": "±2.5V - ±18V"},
                           [("1", "OUTA", "Çıkış A"), ("2", "-INA", "Eviren A"), ("3", "+INA", "Evirmeyen A"),
                            ("4", "V-", "Negatif besleme"), ("5", "+INB", "Evirmeyen B"), ("6", "-INB", "Eviren B"),
                            ("7", "OUTB", "Çıkış B"), ("8", "V+", "Pozitif besleme")]),
        "SYNOPA1.json": ds("SYNOPA1", "Tek op-amp", "Raydan raya yükselteç.", {"Besleme": "2.7V - 36V"}, opa1),
        "SYNSW.json": ds("SYNSW", "SPDT analog anahtar", "Tek kutuplu çift yollu anahtar.",
                         {"Besleme": "2.7V - 12V", "Lojik HIGH": "2.0V", "Lojik LOW": "0.8V"},
                         [("1", "NO", "Normalde açık uç"), ("2", "COM", "Ortak uç"), ("3", "GND", "Toprak"),
                          ("4", "V+", "Besleme"), ("5", "IN", "Lojik kontrol girişi"), ("6", "NC", "Normalde kapalı uç"),
                          ("7", "GND", "Toprak")]),
        "SYNREF25.json": ds("SYNREF25", "Gerilim referansı", "2.5V referans.",
                            {"Giriş gerilimi": "2.7V - 15V", "Çıkış gerilimi": "2.5V"},
                            [("1", "VIN", "Giriş"), ("2", "GND", "Toprak"), ("3", "VOUT", "Referans çıkışı")]),
        "SYNADC.json": ds("SYNADC", "16 bit ADC", "Analog girişi sayısallaştırır.",
                          {"Besleme gerilimi": "4.75V - 5.25V", "Lojik HIGH": "2.0V", "Lojik LOW": "0.8V"},
                          [("1", "AVDD", "Analog besleme"), ("2", "GND", "Toprak"), ("3", "AIN", "Analog giriş"),
                           ("4", "REFIN", "Referans girişi"), ("5", "CS", "Seçim girişi (aktif düşük)"),
                           ("6", "SCLK", "Seri saat girişi"), ("7", "DOUT", "Seri veri çıkışı"),
                           ("8", "DIN", "Seri veri girişi")]),
    }
    expect = {
        "rail_voltages": {"+12V": 12.0, "-12V": -12.0, "+5V": 5.0, "VREF_2V5": 2.5},
        "dc": {"VMID": 2.5},
        "gain": {("U1", "A"): -4.7, ("U1", "B"): 10.1, ("U2", None): 1.0, ("U4", None): -1.0},
        "corner": {("U1", "A"): 33862.75, ("U4", None): 159.15},
        "control": {"U5.5": "HIGH"},
        "disc_kinds": {"U5": "type_mismatch"},
        "no_disc_kinds_on": {"U2": ["supply_polarity", "supply_pin_not_on_rail"]},  # tek beslemeli kullanım
    }
    return b.build(), sheets, expect


# --- C: röle / konnektör kartı ------------------------------------------------------------------

def board_c():
    b = B("KART-C-ROLE", power={"+24V"}, ground=("GND", "CHASSIS"))
    b.add("J1", {1: "+24V_RAW", 2: "GND"}, None, "PWR2", desc="CONN TERMINAL 2P")
    b.add("F1", {1: "+24V_RAW", 2: "+24V"}, None, "FUSE5A", desc="FUSE 5A")
    b.add("J3", {i: f"CTRL{i}" for i in range(1, 5)} | {5: "GND"}, None, "HDR5", desc="CONN HEADER 5P")
    for i in range(1, 5):
        b.r(f"CTRL{i}", f"BASE{i}", "1k")
        b.r(f"BASE{i}", "GND", "10k")
        b.add(f"Q{i}", {1: f"BASE{i}", 2: "GND", 3: f"COIL{i}"}, None, "NPN40", desc="TRANS NPN 40V SOT23")
        b.add(f"K{i}", {1: "+24V", 2: f"COIL{i}", 3: f"COM{i}", 4: f"NO{i}", 5: f"NC{i}"}, "Relay", "RLY24",
              desc="RELAY SPDT 24VDC 10A")
        b.add(f"D{i}", {1: f"COIL{i}", 2: "+24V"}, None, "1N4148", desc="DIODE SWITCHING 100V")
    b.add("J2", {i: f"COM{i}" for i in range(1, 5)}, None, "TERM4", desc="CONN TERMINAL 4P")
    b.add("J4", {i: f"NO{i}" for i in range(1, 5)} | {5: "NC1", 6: "NC2", 7: "NC3", 8: "NC4"}, None, "TERM8",
          desc="CONN TERMINAL 8P")
    # konnektörden konnektöre: J5 <-> J6 doğrudan ve 0R / ferrit üzerinden
    b.add("J5", {1: "LINE1", 2: "LINE2_A", 3: "LINE3_A", 4: "CHASSIS"}, None, "DB9", desc="CONN DSUB 9P")
    b.add("J6", {1: "LINE1", 2: "LINE2_B", 3: "LINE3_B", 4: "GND"}, None, "DB9", desc="CONN DSUB 9P")
    b.r("LINE2_A", "LINE2_B", "0R")
    b.add("FB1", {1: "LINE3_A", 2: "LINE3_B"}, None, "FB120", desc="FERRITE BEAD 120R")
    b.c("CHASSIS", "GND", "4.7nF")
    b.r("CHASSIS", "GND", "1M")
    b.add("MH1", {1: "CHASSIS"}, None, None, desc="MOUNTING HOLE M3")
    b.add("FID1", {}, None, None, desc="FIDUCIAL")
    for i, net in enumerate(("+24V", "COIL1", "CTRL1"), 1):
        b.add(f"TP{i}", {1: net}, "TestPoint")
    expect = {
        "rail_voltages": {"+24V": 24.0},
        "dc": {},                 # BASE1: Q1 akım yolu, tahmin yok (tasarım gereği)
        "no_ic": True,
        "categories": {"Q1": "discrete", "K1": "discrete", "MH1": "discrete", "FID1": "discrete", "D1": "passive",
                       "F1": "discrete"},
    }
    return b.build(), {}, expect


# --- D: bozuk / sıra dışı netlist ----------------------------------------------------------------

def board_d():
    b = B("KART-D-BOZUK", power={"VCC"})
    b.add("U1", {1: "VCC", 2: "GND", 3: "SIG A", 4: None, "A1": "/SAYFA 1/ADC_IN+", "B12": "CLK"}, "unknown",
          "SYNX-T1-E3", desc="IC" + " ÇOK UZUN AÇIKLAMA" * 40)
    b.r("SIG A", "GND", "10K 1%")
    b.r("/SAYFA 1/ADC_IN+", "GND", "10m", refdes="R2")
    b.r("CLK", "GND", "DNP", refdes="R3")
    b.r("VCC", "SIG A", "10k", refdes="R1")
    b.r("VCC", "GND", "1k", refdes="R1")                 # aynı refdes iki kez
    b.add("r10", {1: "VCC", 2: "CLK"}, "Resistor", value="4k7")
    b.add("CHASSIS_R1", {1: "GND", 2: "GND"}, "Resistor", value="0R")
    b.add("U2.A", {1: "VCC", 2: "GND"}, None, None, desc="?")
    b.add("X1", {}, "?")
    b.add("C1", {1: "VCC", 2: "GND"}, "N/A", value="100nF", populated="false")
    b.add("TP1", {1: "SIG A"}, "TestPoint")
    nl = b.build(warnings=["sentetik uyarı"])
    nl["nets"].append({"name": "HAYALET", "class": "signal", "connections": [{"refdes": "U99", "pin": "1"}]})
    nl["nets"][0]["connections"] = nl["nets"][0]["connections"][1:]      # bir bağlantı eksik
    nl["board"]["stats"]["components"] += 5
    sheets = {
        "synx.json": ds("synx", "Karışık sinyal IC", "Test.", {"Besleme": "3V - 3.6V"},
                        [("1", "VCC", "Besleme"), ("2", "GND", "Toprak"), ("3", "IN", "Giriş"), ("4", "NC", "NC"),
                         ("A1", "AIN+", "Analog giriş"), ("B12", "CLK", "Saat girişi"), ("", "", "")]),
    }
    return nl, sheets, {}



# --- E: kullanıcının örneği (2026-11-03): MCU GPIO → MOSFET → LDO EN → yerel ray → sıcaklık sensörü --------

def board_e():
    b = B("KART-E-YEREL-RAY", power={"VIN_12V", "3V3"})
    b.add("J1", {1: "VIN_12V", 2: "GND"}, None, "HDR-2", desc="CONN HEADER 2P")
    b.add("U1", {1: "VIN_12V", 2: "GND", 3: "VIN_12V", 4: "3V3"}, None, "SYNLDO", desc="IC REG LDO 3.3V")
    b.c("3V3", value="10uF")
    mcu = {1: "3V3", 2: "GND", 3: "SENS_PWR_ON", 4: "SCL", 5: "SDA"}
    for i in range(6, 32):
        mcu[i] = f"GPIO{i}"
    mcu[32] = "VDDA_U2"
    b.add("U2", mcu, None, "SYNMCU2", desc="IC MCU 32BIT")
    b.add("FB1", {1: "3V3", 2: "VDDA_U2"}, "FerriteBead", "FB600", "600R", "FERRITE BEAD 600R")
    b.c("VDDA_U2", value="1uF", refdes="C201")
    b.c("VDDA_U2", value="100nF", refdes="C202")
    for i in range(9, 32):                       # LED'ler: merkezin kendi bloğunda kalır
        b.r(f"GPIO{i}", f"LED{i}", "330R")
        b.add(f"D{i}", {1: f"LED{i}", 2: "GND"}, None, "LED-G", desc="LED GREEN 0603")
    for n, gpio in ((5, "GPIO6"), (6, "GPIO7"), (7, "GPIO8")):   # merkezin sürdüğü üç tampon
        b.add(f"U{n}", {1: "3V3", 2: "GND", 3: gpio, 4: f"OUT{n}"}, None, "SYNBUF", desc="IC BUFFER")
        b.add(f"J{n}", {1: f"OUT{n}", 2: "GND"}, None, "HDR-2", desc="CONN HEADER 2P")
    # Sensör besleme zinciri
    b.r("SENS_PWR_ON", "Q1_G", "100R", refdes="R101")
    b.r("Q1_G", "GND", "100k", refdes="R102")
    b.add("Q1", {1: "Q1_G", 2: "GND", 3: "EN_SENS"}, None, "NMOS-SOT23", desc="MOSFET N-CH 30V 0.5A")
    b.r("VIN_12V", "EN_SENS", "100k", refdes="R103")
    b.add("U3", {1: "VIN_12V", 2: "GND", 3: "EN_SENS", 4: "3V3_SENS"}, None, "SYNLDO", desc="IC REG LDO 3.3V")
    b.c("3V3_SENS", value="1uF", refdes="C101")
    b.c("3V3_SENS", value="100nF", refdes="C102")
    b.add("U4", {1: "3V3_SENS", 2: "GND", 3: "SCL", 4: "SDA", 5: "ALERT"}, None, "SYNTMP",
          desc="IC TEMP SENSOR I2C")
    b.r("3V3", "SCL", "4k7", refdes="R104")
    b.r("3V3", "SDA", "4k7", refdes="R105")
    b.r("3V3_SENS", "ALERT", "10k", refdes="R106")
    sheets = {
        "SYNLDO.json": ds("SYNLDO", "LDO regülatör", "Girişten sabit 3,3 V çıkış üretir.",
                          {"Giriş gerilimi": "2.5V - 16V", "Çıkış gerilimi": "3.3V"},
                          [("1", "VIN", "Giriş"), ("2", "GND", "Toprak"), ("3", "EN", "Etkinleştirme girişi"),
                           ("4", "VOUT", "Çıkış")]),
        "SYNMCU2.json": ds("SYNMCU2", "32 bit mikrodenetleyici", "Kartı yönetir.",
                           {"Besleme gerilimi": "1.7V - 3.6V"},
                           [("1", "VDD", "Besleme"), ("2", "VSS", "Toprak"), ("3", "PA0", "GPIO"),
                            ("4", "PB6", "I2C SCL"), ("5", "PB7", "I2C SDA")]
                           + [(str(i), f"P{i}", "GPIO") for i in range(6, 32)] + [("32", "VDDA", "Analog besleme")]),
        "SYNBUF.json": ds("SYNBUF", "Tampon", "Sinyali tamponlar.", {"Besleme gerilimi": "1.65V - 5.5V"},
                          [("1", "VCC", "Besleme"), ("2", "GND", "Toprak"), ("3", "A", "Giriş"), ("4", "Y", "Çıkış")]),
        "SYNTMP.json": ds("SYNTMP", "Sıcaklık sensörü", "Sıcaklığı I2C ile bildirir.",
                          {"Besleme gerilimi": "1.4V - 3.6V"},
                          [("1", "VDD", "Besleme"), ("2", "GND", "Toprak"), ("3", "SCL", "Seri saat"),
                           ("4", "SDA", "Seri veri"), ("5", "ALERT", "Alarm çıkışı")]),
    }
    expect = {"rail_voltages": {"VIN_12V": 12.0, "3V3": 3.3, "3V3_SENS": 3.3, "VDDA_U2": 3.3},
              "chain": ["R101", "R102", "Q1", "R103", "U3", "C101", "C102", "U4", "R106"]}
    return b.build(), sheets, expect
