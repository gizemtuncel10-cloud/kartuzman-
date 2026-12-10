"""Kodla devre çözümlemesi: op-amp kazancı ve pinlerin kartta nereye bağlandığı.

Model kullanılmaz; sonuçlar netlist'teki bağlantı ve ``value`` alanlarından hesaplanır, modele
"code_analysis" olarak verilir ve kart bilgi JSON'una ``circuit_analysis`` olarak yazılır.

Op-amp kanalları datasheet pin adlarından bulunur (OUT/OUTA/1OUT, -IN/-INA/IN1-, +IN/+INA/IN1+).
Tanınan yapılar:
  - tampon: -IN doğrudan (veya 0 Ω ile) çıkışa bağlı -> kazanç +1
  - evirici: Rf (çıkış–(-IN)), Rin ((-IN)–sinyal), +IN raya/referansa -> kazanç -Rf/Rin
  - evirmeyen: Rf (çıkış–(-IN)), Rg ((-IN)–ground), +IN sinyal -> kazanç 1 + Rf/Rg
  - transempedans: Rf var, (-IN)'de başka direnç yok -> kazanç Rf (V/A)
  - geri beslemesiz: çıkış ile -IN arasında eleman yok (karşılaştırıcı olabilir)
Geri beslemedeki kondansatör için köşe frekansı 1/(2π·Rf·Cf) yazılır. Birden fazla paralel eleman,
DNP veya değeri okunamayan parça varsa kazanç hesaplanmaz ve neden notlara yazılır.
"""
from __future__ import annotations

import math
import re

from .loading import LoadedBoard
from .netlist.classify import IC
from .text import natural_key

_CH = r"([A-D]|[1-4])?"
_OPAMP_PIN = [
    (re.compile(rf"^(?:V?OUT|OUTPUT){_CH}$"), "out"),
    (re.compile(r"^([1-4])OUT$"), "out"),
    (re.compile(rf"^[-−](?:IN|INPUT){_CH}$"), "inv"),
    (re.compile(rf"^(?:IN|INPUT){_CH}[-−]$"), "inv"),
    (re.compile(r"^([1-4])IN[-−]$"), "inv"),
    (re.compile(rf"^\+(?:IN|INPUT){_CH}$"), "ninv"),
    (re.compile(rf"^(?:IN|INPUT){_CH}\+$"), "ninv"),
    (re.compile(r"^([1-4])IN\+$"), "ninv"),
]
_R_VALUE = re.compile(r"^(\d+(?:[.,]\d+)?)(R|K|M|MEG|G|m|Ω|OHM|E)?(\d+)?(?:Ω|OHMS?|R)?$", re.IGNORECASE)
_R_MULT = {"": 1.0, "R": 1.0, "Ω": 1.0, "OHM": 1.0, "K": 1e3, "M": 1e6, "MEG": 1e6, "G": 1e9, "m": 1e-3}
_C_VALUE = re.compile(r"^(\d+(?:[.,]\d+)?)([pnum])(\d+)?F?$|^(\d+(?:[.,]\d+)?)F$", re.IGNORECASE)
_C_MULT = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3}
# Değerin ardından gelebilen tolerans, gerilim, kılıf ve tür sözcükleri: "10K 1% 0402", "4.7uF/16V X7R".
# Virgül ve parantez de ayırıcıdır ("RES,10K,1%", "CAP,330PF(50V)"; kullanıcı bildirimi, 2026-12-10); iki rakam
# arasındaki virgül ondalıktır ("4,7uF").
_SPLIT = re.compile(r"(?:[\s/;()\[\]]|,(?!\d)|(?<!\d),)+")
_LEAD_WORDS = {"RES", "RESISTOR", "CAP", "CAPACITOR", "CER", "CERAMIC", "MLCC", "SMD", "THICK", "THIN", "FILM",
               "TANT", "TANTALUM", "ELEC", "CHIP", "RES.", "CAP.", "FIX", "FIXED", "METAL", "OXIDE", "GEN", "GENERAL",
               "PURPOSE", "PRECISION"}


def _normalize(text: str) -> str:
    # µ (U+00B5, mikro işareti) ve μ (U+03BC, Yunanca mu) -> u
    return text.replace("µ", "u").replace("μ", "u").replace("Ω", "Ω").strip()


def _candidates(text: str):
    """Önce bütün metin (boşluksuz), sonra rakam içeren ilk sözcük ve gerekirse ardından gelen birim
    sözcüğüyle birlikte. Daha sonraki sözcüklere (kılıf "0402", gerilim "50V") bakılmaz: değer
    okunamazsa tahmin yapılmaz."""
    yield text.replace(" ", "")
    words = [w for w in _SPLIT.split(text) if w]
    for i, w in enumerate(words):
        if any(ch.isdigit() for ch in w):
            yield w
            if i + 1 < len(words):
                yield w + words[i + 1]
            if "," in w:                      # "4K7,1%": rakamlar arasındaki virgül burada ayırıcı
                yield w.split(",")[0]
            return
        if w.upper() not in _LEAD_WORDS:      # "DNP 0402": değer değil, kılıf
            return


def _resistance(text: str) -> float | None:
    m = _R_VALUE.match(text)
    if not m:
        return None
    number, unit, frac = m.group(1).replace(",", "."), m.group(2) or "", m.group(3)
    if unit == "m":
        # küçük m: yalnız "10mR", "22mΩ", "10mOhm" miliohm; tek başına "10m" belirsiz (miliohm mu, megaohm mu?)
        if not re.search(r"m(R|Ω|OHM)", text, re.IGNORECASE):
            return None
        mult = 1e-3
    elif unit.upper() == "E":
        # "470E" (Avrupa BOM'larında ohm) kabul; "4E7" bilimsel gösterimle karışır, okunmaz
        if frac:
            return None
        mult = 1.0
    else:
        mult = _R_MULT.get(unit.upper() if unit.upper() != "OHM" else "OHM", _R_MULT.get(unit, 1.0))
    if frac:   # 4k7, 49R9: birim harfi ondalık ayırıcı
        if "." in number or not unit:
            return None
        number = f"{number}.{frac}"
    return float(number) * mult


def _capacitance(text: str) -> float | None:
    m = _C_VALUE.match(text)
    if not m:
        return None
    if m.group(4):                                  # "1F"
        return float(m.group(4).replace(",", "."))
    number, unit, frac = m.group(1).replace(",", "."), m.group(2), m.group(3)
    if unit == "M":
        return None                                  # "10MF": eski "MF" = mikrofarad mı, milifarad mı? belirsiz
    if frac:
        if "." in number:
            return None
        number = f"{number}.{frac}"
    return float(number) * _C_MULT[unit.lower()]


def parse_resistance(text: str | None) -> float | None:
    """'10k' -> 10000, '4k7' -> 4700, '49.9R' / '49R9' -> 49.9, '0R' -> 0, '1M' -> 1e6, '10mR' -> 0.01,
    '10K 1% 0402' -> 10000. Okunamazsa veya belirsizse ('10m') None."""
    if not text:
        return None
    for cand in _candidates(_normalize(text)):
        value = _resistance(cand)
        if value is not None:
            return value
    return None


def parse_capacitance(text: str | None) -> float | None:
    """'10pF' -> 1e-11, '100nF' -> 1e-7, '4n7' -> 4.7e-9, '10uF' / '10µF' / '10μF' -> 1e-5,
    '4.7uF 10% 16V' -> 4.7e-6. Birimsiz sayı ('100') ve belirsiz '10MF' None."""
    if not text:
        return None
    for cand in _candidates(_normalize(text)):
        value = _capacitance(cand)
        if value is not None:
            return value
    return None


def format_ohm(value: float) -> str:
    for limit, suffix in ((1e6, "M"), (1e3, "k")):
        if value >= limit:
            return f"{value / limit:g}{suffix}"
    return f"{value:g}Ω"


def opamp_channels(board: LoadedBoard, refdes: str) -> dict[str, dict[str, str]]:
    """Datasheet pin adlarından kanal -> {"out"/"inv"/"ninv": pin numarası}. Üçü de olan kanallar döner."""
    ds = board.datasheet_for(refdes)
    if ds is None:
        return {}
    channels: dict[str, dict[str, str]] = {}
    for p in ds.pins:
        name = (p.name or "").strip().upper().replace(" ", "")
        for pattern, role in _OPAMP_PIN:
            m = pattern.match(name)
            if m and p.number:
                channels.setdefault(m.group(1) or "", {}).setdefault(role, p.number)
                break
    return {ch: pins for ch, pins in channels.items() if {"out", "inv", "ninv"} <= pins.keys()}


class _Nets:
    def __init__(self, board: LoadedBoard, rails: dict[str, dict]) -> None:
        self.board, self.rails = board, rails
        nl = board.netlist
        self.net_of = {(c.refdes, p.pin): p.net for c in nl.components.values() for p in c.pins}
        self.members = {n.name: n.members for n in nl.nets.values()}

    def comp(self, refdes):
        return self.board.netlist.components[refdes]

    def two_pin_between(self, a: str, b: str) -> list[str]:
        """İki net arasındaki iki pinli parçalar (direnç, kondansatör)."""
        out = []
        for refdes, _pin in self.members.get(a, []):
            c = self.comp(refdes)
            nets = {p.net for p in c.pins}
            if c.populated and len(c.pins) == 2 and nets == {a, b}:
                out.append(refdes)
        return sorted(set(out), key=natural_key)

    def resistors_on(self, net: str) -> list[tuple[str, str]]:
        """(direnç, diğer uçtaki net)."""
        out = []
        for refdes, pin in self.members.get(net, []):
            c = self.comp(refdes)
            if c.populated and self.board.category(refdes) == "passive" and _is_resistor(c) and len(c.pins) == 2:
                other = next((p.net for p in c.pins if p.pin != pin), None)
                out.append((refdes, other))
        return sorted(set(out), key=lambda x: natural_key(x[0]))

    def dnp_on(self, net: str) -> list[str]:
        return sorted({r for r, _ in self.members.get(net, []) if not self.comp(r).populated}, key=natural_key)

    def is_rail(self, net: str | None) -> bool:
        return net in self.rails


def _is_resistor(comp) -> bool:
    t = (comp.type or "").lower()
    return t == "resistor" or (not t and comp.refdes.upper().startswith("R") and not comp.refdes.upper().startswith("RN"))


def _is_capacitor(comp) -> bool:
    t = (comp.type or "").lower()
    return t == "capacitor" or (not t and comp.refdes.upper().startswith("C"))


def analyse_opamp(board: LoadedBoard, refdes: str, rails: dict[str, dict]) -> list[dict]:
    """Op-amp'ın her kanalı için yapı ve kazanç. Kanal bulunamazsa boş liste."""
    channels = opamp_channels(board, refdes)
    if not channels:
        return []
    nets = _Nets(board, rails)
    out = []
    for ch in sorted(channels):
        pins = channels[ch]
        n_out, n_inv, n_ninv = (nets.net_of.get((refdes, pins[k])) for k in ("out", "inv", "ninv"))
        entry = {"channel": ch or None,
                 "pins": {k: f"{refdes}.{pins[k]}" for k in ("out", "inv", "ninv")},
                 "nets": {"out": n_out, "inv": n_inv, "ninv": n_ninv},
                 "configuration": None, "gain": None, "gain_db": None, "gain_unit": None, "gain_expression": None,
                 "feedback_corner_hz": None, "elements": [], "notes": [], "basis": "netlist", "confidence": "high"}
        out.append(entry)
        if not (n_out and n_inv and n_ninv):
            entry["configuration"] = "bağlantısı eksik"
            entry["notes"].append("Çıkış veya girişlerden biri bir net'e bağlı değil.")
            entry["confidence"] = "low"
            continue
        _classify_channel(entry, nets, n_out, n_inv, n_ninv)
    return out


def _value(nets: _Nets, refdes: str, entry: dict, kind: str) -> float | None:
    comp = nets.comp(refdes)
    value = parse_resistance(comp.value) if kind == "R" else parse_capacitance(comp.value)
    if value is None:
        entry["notes"].append(f"{refdes} değeri okunamadı ({comp.value!r}).")
    elif comp.value_source == "mpn":
        entry["notes"].append(f"{refdes} değeri MPN'den çıkarıldı ({comp.value}), kesin değil.")
        entry["confidence"] = "medium"
    return value


def _classify_channel(entry: dict, nets: _Nets, n_out: str, n_inv: str, n_ninv: str) -> None:
    dnp = nets.dnp_on(n_inv)
    if dnp:
        entry["notes"].append(f"-IN net'inde dizilmeyen parça var ({', '.join(dnp)}); hesaba katılmadı.")
    if n_out == n_inv:
        entry.update(configuration="tampon (gerilim izleyici)", gain=1.0, gain_db=0.0, gain_unit="V/V",
                     gain_expression="çıkış doğrudan -IN'e bağlı")
        return
    between = nets.two_pin_between(n_out, n_inv)
    rf = [r for r in between if _is_resistor(nets.comp(r))]
    cf = [c for c in between if _is_capacitor(nets.comp(c))]
    entry["elements"] = rf + cf
    others = [(r, n) for r, n in nets.resistors_on(n_inv) if r not in rf]
    if not rf and not cf:
        entry.update(configuration="geri beslemesiz (karşılaştırıcı olabilir)", confidence="medium")
        entry["notes"].append("Çıkış ile -IN arasında eleman yok.")
        return
    if len(rf) != 1:
        entry["configuration"] = "yalnız kapasitif geri besleme (integratör olabilir)" if not rf else "karmaşık geri besleme"
        entry["notes"].append("Kazanç kodla hesaplanamadı; geri beslemede " +
                              (f"{len(rf)} direnç var." if rf else "direnç yok."))
        entry["confidence"] = "low"
        return
    rf_val = _value(nets, rf[0], entry, "R")
    if rf_val == 0:
        entry.update(configuration="tampon (gerilim izleyici)", gain=1.0, gain_db=0.0, gain_unit="V/V",
                     gain_expression=f"{rf[0]} = 0 Ω, çıkış -IN'e kısa devre")
        return
    if cf and rf_val:
        c_val = _value(nets, cf[0], entry, "C")
        if c_val:
            entry["feedback_corner_hz"] = round(1 / (2 * math.pi * rf_val * c_val), 1)
    to_rail = [(r, n) for r, n in others if nets.is_rail(n)]
    to_signal = [(r, n) for r, n in others if not nets.is_rail(n)]
    if not others:
        entry.update(configuration="transempedans yükselteç (akım-gerilim)", gain_unit="V/A")
        if rf_val is not None:
            entry["gain"] = -rf_val
            entry["gain_expression"] = f"Vout = -I · {rf[0]} ({format_ohm(rf_val)})"
        return
    if len(others) != 1:
        entry["configuration"] = "çok girişli (toplayıcı/fark yükselteci olabilir)"
        entry["elements"] += [r for r, _ in others]
        entry["notes"].append("-IN'de birden fazla direnç var; kazanç kodla hesaplanmadı.")
        entry["confidence"] = "low"
        return
    r2, net2 = others[0]
    entry["elements"].append(r2)
    r2_val = _value(nets, r2, entry, "R")
    if to_rail and not nets.is_rail(n_ninv):
        entry.update(configuration="evirmeyen yükselteç", gain_unit="V/V")
        if rf_val is not None and r2_val:
            entry["gain"] = round(1 + rf_val / r2_val, 4)
            entry["gain_expression"] = f"1 + {rf[0]}/{r2} = 1 + {format_ohm(rf_val)}/{format_ohm(r2_val)}"
    elif to_signal:
        entry.update(configuration="evirici yükselteç", gain_unit="V/V")
        if not nets.is_rail(n_ninv):
            entry["notes"].append(f"+IN ({n_ninv}) bir ray değil; referans/öngerilim olabilir, fark yükselteci de olabilir.")
            entry["confidence"] = "medium"
        if rf_val is not None and r2_val:
            entry["gain"] = round(-rf_val / r2_val, 4)
            entry["gain_expression"] = f"-{rf[0]}/{r2} = -{format_ohm(rf_val)}/{format_ohm(r2_val)} (giriş: {net2})"
    else:
        entry["configuration"] = "belirlenemedi"
        entry["confidence"] = "low"
    if entry["gain"] not in (None, 0) and entry["gain_unit"] == "V/V":
        entry["gain_db"] = round(20 * math.log10(abs(entry["gain"])), 2)


def board_connection(board: LoadedBoard, refdes: str, pin: str, rails: dict[str, dict], limit: int = 8) -> str | None:
    """Pinin kartta neye bağlı olduğu, okunur metin: 'ray: +5V_A (5 V)' veya 'R1 (100k), C7 (10pF), TP4'."""
    comp = board.netlist.components[refdes]
    net = next((p.net for p in comp.pins if p.pin == pin), None)
    if not net:
        return "bağlantısız"
    if net in rails:
        r = rails[net]
        volt = r.get("nominal_voltage")
        return f"ray: {net}" + (f" ({volt:g} V)" if isinstance(volt, (int, float)) else "")
    parts = []
    for other, other_pin in board.netlist.nets[net].members if net in board.netlist.nets else []:
        if other == refdes and other_pin == pin:
            continue
        oc = board.netlist.components[other]
        label = f"{other}.{other_pin}"
        detail = oc.value or (oc.type if board.category(other) != IC else None)
        if detail:
            label += f" ({detail})"
        if not oc.populated:
            label += " [DNP]"
        parts.append(label)
    parts.sort(key=natural_key)
    if not parts:
        return f"{net} (başka parça yok)"
    more = len(parts) - limit
    return f"{net}: " + ", ".join(parts[:limit]) + (f" … (+{more})" if more > 0 else "")
