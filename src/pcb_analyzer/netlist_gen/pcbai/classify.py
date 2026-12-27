"""Komponent tip sınıflandırma + IC filtre kuralı (yol haritası Bölüm 4.1).

Deterministik: refdes ön eki + parça-numarası kalıpları. LLM gerekmez.
"""
from __future__ import annotations

import re

from .model import Board, Component

# refdes ön ekine göre kaba tip
_REFDES_TYPE = {
    "U": "IC",
    "IC": "IC",
    # analog kartlarda entegreler işlevine göre adlandırılır (OP101, REG101,
    # ASW401, MUX201); yalnız U/IC beklemek bunları "Unknown" bırakıyordu —
    # IC veritabanına bakılmıyor, op-amp analizine girmiyorlardı
    "OP": "OpAmp",
    "AMP": "IC",
    "REG": "Regulator",
    "LDO": "Regulator",
    "ASW": "IC",
    "MUX": "IC",
    "KN": "Connector",
    "Q": "Transistor",
    "D": "Diode",
    # bazı kurumların adlandırması: SD = (Schottky/sinyal) diyot, ZD = zener
    # diyot, CR = diyot, TVS = geçici gerilim bastırıcı diyot
    "SD": "Diode",
    "ZD": "Diode",
    "CR": "Diode",
    "TVS": "Diode",
    "R": "Resistor",
    "RN": "ResistorNetwork",
    "C": "Capacitor",
    "CB": "Capacitor",
    "TR": "Transistor",
    "L": "Inductor",
    "FB": "FerriteBead",
    "Y": "Crystal",
    "X": "Crystal",
    "J": "Connector",
    "P": "Connector",
    "CN": "Connector",
    "SW": "Switch",
    "S": "Switch",
    "F": "Fuse",
    # T: test noktası (tek/çift pinli). Transformatör de T ile adlandırılır;
    # 3+ pinli ya da açıklaması trafo diyen T parçası transformatör sayılır
    # (bkz. classify_component).
    "T": "TestPoint",
    "TP": "TestPoint",
    "LED": "LED",
    "K": "Relay",
    "BT": "Battery",
    "M": "MountingHole",
    "AE": "Antenna",
    "ANT": "Antenna",
}

# parça numarası kalıbı → daha spesifik IC kategorisi
# NOT: programlanabilir mantık/işlemci kalıpları listenin başında olmalı —
# XC95xx bir CPLD'dir, Regulator satırındaki XC\d{4} kalıbına kaçmamalı;
# STM32MP bir uygulama işlemcisidir, MCU satırındaki STM32'den önce eşleşmeli.
_IC_CATEGORY_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"XC95\d{2}|XC2C\d|EPM[37]?\d{2,3}|ATF15\d|LC4\d{3}|ISPLSI|M4A[35]", re.I), "CPLD"),
    (re.compile(r"XC7[AKVZ]|XC6[SV]LX|XC[345]S\d|XCKU|XCVU|XCZU|XCAU|LFE5|ICE40"
                r"|LCMXO|EP[1-4]CE?\d|EP\dA?GX|5C[SGE]\w|10CL\d|10M\d{2}"
                r"|A3PN?\d|M2S\d|AGL\d|MPF\d|ZYNQ|VIRTEX|ARTIX|SPARTAN|KINTEX", re.I), "FPGA"),
    (re.compile(r"TMS320|ADSP-?\d|DSP56\d|DSPIC|SHARC|C674\d", re.I), "DSP"),
    (re.compile(r"STM32MP\d|MCIMX|I\.?MX[678]|AM33[35]\d|AM57\d|AM62\d|OMAP\d"
                r"|MPC8\d{2,3}|LS10[124]\d|T10[24]\d|SAMA5|S32G|TDA4", re.I), "CPU"),
    (re.compile(r"STM32|ATMEGA|ATTINY|PIC\d|MSP430|ESP32|ESP8266|RP2040|NRF5", re.I), "MCU"),
    # Karşılaştırıcı ve op-amp AİLELERİ regülatörden ÖNCE: LM393/LM358 gibi
    # parçalar genel "LM\d{3,4}" kalıbına düşüp regülatör sayılıyordu (güç
    # ağacında hayalet regülatör + yanlış blok tipi). Aile numaraları tek tek
    # yazılır — LM317/LM1117/LM2596 gerçekten regülatördür.
    (re.compile(r"LM(?:111|119|139|193|211|239|293|311|319|339|393|397|2901|2903)"
                r"(?![0-9])|TL331|TLV3\d{3}|LMV3(?:31|93)(?![0-9])"
                r"|MAX9(?:0[0-9]|1[0-9])(?![0-9])|MCP65\d|ADCMP\d|NCS2\d{3}",
     re.I), "Comparator"),
    (re.compile(r"LM(?:301|308|321|324|348|358|741|833|837|1458|2902|2904|4562"
                r"|6132|7301|8261)(?![0-9])|LMV(?:321|324|358)(?![0-9])"
                r"|TL0[678]\d|TLC2\d{2}|TLV2\d{3}|OPA\d|MCP6\d|AD8\d{3}"
                r"|NE553\d|OP0?7|OP27", re.I), "OpAmp"),
    # Gerilim denetleyicileri (supervisor/reset IC) regülatörden ÖNCE: TPS3808
    # genel "TPS\d" kalıbına düşüp regülatör sayılıyordu — güç ağacı SENSE
    # girişini "giriş rayı", VDD'yi "çıkış rayı" yapıyordu.
    (re.compile(r"TPS3\d{3}|TLV80\d|MAX8(?:0\d|1\d|2\d)(?![0-9])|ADM8\d\d(?![0-9])"
                r"|LTC29\d\d|APX80\d|NCP30[0-5](?![0-9])|MCP1(?:00|01|02|03|30|31|32)"
                r"(?![0-9])|STM6\d\d(?![0-9])|TCM8\d\d(?![0-9])", re.I), "Supervisor"),
    # sol sınır şart: "TMP100" içindeki "MP100" regülatör sanılıyordu
    (re.compile(r"(?<![A-Z])(?:AMS1117|LM\d{3,4}|LD1117|MIC\d|TPS\d|MP\d{3,4}|NCP\d|"
                r"RT\d{4}|XC\d{4})", re.I), "Regulator"),
    # 78xx/79xx sabit regülatörler önekli ya da ÇIPLAK yazılır ("7805", "L7812CV",
    # "MC7905"). Önünde harf/rakam olmaması şartı "74HC7805" gibi yanlış
    # eşleşmeyi engeller; kod yalnız standart çıkış gerilimleridir.
    (re.compile(r"(?<![0-9A-Z])(?:L|LM|MC|UA|KA|NJM)?7[89][LM]?"
                r"(?:05|06|08|09|10|12|15|18|24)(?![0-9])", re.I), "Regulator"),
    (re.compile(r"74[A-Z]*\d{2,3}|74LVC|74HC|74AHC|CD40\d{2}", re.I), "Logic"),
    (re.compile(r"24[A-Z]*C\d|24LC|AT24|M24|FM24|W25Q|MX25|SST\d|MT4|K4[AB]|IS4\d", re.I), "Memory"),
    (re.compile(r"MAX232|MAX485|SN65|SP\d{3,4}|ADM\d|ISO\d|FT23|CP210|CH340", re.I), "Transceiver"),
    (re.compile(r"DRV\d|A4988|TB6\d|L298|L293|BTS\d|IR2\d{3}|UCC\d", re.I), "Driver"),
    (re.compile(r"ADS\d|MCP3\d|ADC\d|AD7\d{3}", re.I), "ADC"),
    (re.compile(r"DAC\d|MCP4\d|AD5\d{3}", re.I), "DAC"),
    (re.compile(r"PCA9|TCA9|PCF85|MCP230|MCP23S", re.I), "IO-Expander"),
    (re.compile(r"DS\d{4}|RV\d{4}|PCF8563|MCP794", re.I), "RTC"),
    (re.compile(r"LAN\d|KSZ\d|DP83|W5\d{3}|ENC28", re.I), "Ethernet"),
    (re.compile(r"NRF24|CC\d{4}|SX\d{4}|RFM\d", re.I), "RF"),
    (re.compile(r"WS2812|APA102|SK68", re.I), "LED-Driver"),
]

# IC kabul edilen tipler (refdes/parça bunlardan birine işaret ederse)
_IC_TYPES = {
    "IC", "MCU", "Regulator", "OpAmp", "Comparator", "Logic", "Memory",
    "Transceiver",
    "Driver", "ADC", "DAC", "IO-Expander", "RTC", "Ethernet", "RF", "LED-Driver",
    "FPGA", "CPLD", "DSP", "CPU", "Supervisor",
}


# is_ic: tipi ne olursa olsun entegre sayılan refdes önekleri
_IC_PREFIXES = {"U", "IC", "OP", "AMP", "REG", "LDO", "ASW", "MUX"}


def refdes_prefix(refdes: str) -> str:
    m = re.match(r"^([A-Za-z]+)", refdes or "")
    return m.group(1).upper() if m else ""


# Refdes'i ayrık/pasif bir parçayı gösteren tipler: parça numarası kalıpları
# bunları EZEMEZ. Kalıplar entegre aileleri için yazıldı ve rastgele bir
# alt dizgede eşleşir — Yageo direnci RC0402FR-07402RL'deki "7402" 74xx lojik
# kalıbına uyuyor, 402 Ω'luk R1805 "Logic" (ENTEGRE) sayılıyordu: entegre
# bilgisi aranıyor, güç ağacına tüketici, arayüzlere uç olarak giriyordu.
_DISCRETE_TYPES = {
    "Diode", "Resistor", "ResistorNetwork", "Capacitor", "Inductor",
    "FerriteBead", "Crystal", "Connector", "Switch", "Fuse", "Transformer",
    "TestPoint", "LED", "Relay", "Battery", "MountingHole", "Antenna",
    "Transistor",
}
_TRAFO = re.compile(r"trafo|transformat|transformer|xfmr", re.I)
_ZENER = re.compile(r"zener|\bznr\b|\(znr|bzx|bzt|bzv|mmsz|mm3z|nz9f|1n47\d\d|"
                    r"1n52\d\d|1n53\d\d|plvz|tzmc|\bzd\d", re.I)


def is_zener(comp: Component) -> bool:
    """Zener diyot mu? (ZD refdes'i ya da parça no/açıklama/değer kalıbı)"""
    if refdes_prefix(comp.refdes) == "ZD":
        return True
    metin = " ".join(x for x in (comp.manufacturer_pn, comp.part_number,
                                 comp.description, comp.value) if x)
    return (comp.type in (None, "Diode")) and bool(_ZENER.search(metin))


# Refdes öneki tanınmıyorsa (Antmicro FTDI toolkit: LED'ler '1V8_A1', 'TX_A1'
# adlı) değer ya da sembol kütüphane adı ayrık türü söyler: LED_G_0603_…,
# Device:LED, R_10k_0402, C_100n_0402
_DEGER_TURU = (
    (re.compile(r"^(LED|Device:LED)([_\-: ]|$)", re.I), "LED"),
    (re.compile(r"^(R|Device:R)(_[0-9]|_Small|$)", re.I), "Resistor"),
    (re.compile(r"^(C|Device:C)(_[0-9]|_Small|_Pol|$)", re.I), "Capacitor"),
    (re.compile(r"^(L|Device:L)(_[0-9]|_Small|$)", re.I), "Inductor"),
)


def _degerden_tur(comp: Component) -> str | None:
    for metin in (comp.value, (comp.extra or {}).get("lib_part")):
        metin = (metin or "").strip()
        for pat, tur in _DEGER_TURU:
            if metin and pat.search(metin):
                return tur
    return None


def classify_component(comp: Component) -> str:
    """Komponent tipini (mümkünse spesifik IC kategorisini) belirler."""
    prefix = refdes_prefix(comp.refdes)
    base = _REFDES_TYPE.get(prefix, "Unknown")
    if base == "Unknown":
        base = _degerden_tur(comp) or base
    if prefix == "T":
        aciklama = " ".join(x for x in (comp.description, comp.value,
                                        comp.part_number) if x)
        if comp.pin_count >= 3 or _TRAFO.search(aciklama):
            return "Transformer"
    if base in _DISCRETE_TYPES:
        return base

    # önce üretici PN (kalıplar üretici numaralarına göre), sonra kurum no
    for pn in ((comp.manufacturer_pn or "").strip(),
               (comp.part_number or "").strip()):
        if not pn:
            continue
        for pat, cat in _IC_CATEGORY_PATTERNS:
            if pat.search(pn):
                return cat

    # value alanı bazen parça numarası gibi davranır (regülatör vb.)
    val = (comp.value or "").strip()
    if base in ("IC", "Unknown") and val:
        for pat, cat in _IC_CATEGORY_PATTERNS:
            if pat.search(val):
                return cat

    return base


def is_ic(comp: Component) -> bool:
    """IC filtre kuralı: refdes U*/IC* VEYA sınıf entegre devre.

    Pasifler (R/C/L), konnektörler (J/P), ayrık Q/D hariç.
    """
    t = comp.type or classify_component(comp)
    if t in _IC_TYPES:
        return True
    prefix = refdes_prefix(comp.refdes)
    if prefix in _IC_PREFIXES:
        return True
    return False


def annotate_types(board: Board) -> None:
    """Tüm komponentlere tip atar (yerinde günceller)."""
    for comp in board.components.values():
        if not comp.type:
            comp.type = classify_component(comp)


# parça numarasına benzer value: harf+rakam karışımı (ör. BL4054B-42TPRN);
# '100nF', 'LED', 'DNP' gibi değerleri elemek için ≥5 karakter de aranır
_PN_LIKE = re.compile(r"(?=.*[A-Za-z])(?=.*\d)")


def part_key(comp: Component) -> str | None:
    """Bilgi aramada (IC DB / datasheet / LLM) kullanılacak parça numarası.

    Sıra: BOM üretici PN → tasarım PN → (yalnız IC'lerde) value alanı.
    KiCad şematiklerde entegrenin parça numarası çoğu zaman value'dadır
    (ör. Olimex netlist'inde U1 value='BL4054B-42TPRN').
    """
    if comp.manufacturer_pn:
        return comp.manufacturer_pn
    if comp.part_number:
        return comp.part_number
    v = (comp.value or "").strip()
    if is_ic(comp) and len(v) >= 5 and _PN_LIKE.search(v):
        return v
    return None


def ic_db_key(comp: Component, have_bom: bool = False) -> str | None:
    """ENTEGRE bilgi veritabanında aranacak anahtar.

    Entegrede bilginin kimliği **BOM'daki üretici parça numarasıdır**. BOM
    varsa yalnız o kullanılır:

    - üretici PN var  → veritabanı bu numarayla aranır (kayıt yoksa alanlar
      boş kalır — ``ic_db_only``),
    - üretici PN yok  → hiç aranmaz, alanlar **boş kalır**.

    Kurum içi parça numarası ya da ``value`` alanı yedek anahtar OLARAK
    KULLANILMAZ: bunlar kılıf/kütüphane adı ("LQFP100_KUTUPHANE") veya kaba bir
    aile adı olabilir ve entegreye yanlış kaydın bilgisini yazdırır. BOM hiç
    verilmediyse elde başka kimlik olmadığı için eski sıraya (``part_key``)
    düşülür — KiCad şematiklerinde parça numarası ``value`` alanındadır.
    """
    if comp.manufacturer_pn:
        return comp.manufacturer_pn
    return None if have_bom else part_key(comp)
