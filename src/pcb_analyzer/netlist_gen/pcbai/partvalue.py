"""Üretici parça numarasından değer çıkarımı — pasiflerin boş ``value`` alanı.

ODB++/BOM çoğu zaman direnç/kondansatör **değerini** vermez ama **üretici parça
numarasını** verir. Endüstri standardı seri kodlamalarında değer parça
numarasının içindedir:

    CRCW0402100RFKED   → 100 Ω     (Vishay CRCW: 100R)
    CRCW040210K0FKED   → 10 kΩ     (10K0)
    TNPW04021K24BEEA   → 1.24 kΩ   (1K24)
    ERJ2RKF1002X       → 10 kΩ     (EIA: 100 × 10²)
    RC0402FR-0710KL    → 10 kΩ     (Yageo)
    C0603C103K1RECAUTO → 10 nF     (KEMET: 10 × 10³ pF)
    GRM155R61A105KE15  → 1 µF      (Murata: 10 × 10⁵ pF)
    08056C106KAT2A     → 10 µF     (AVX/Kyocera)
    LQH32CN470K53L     → 47 µH     (Murata bobin)

**İlke: emin değilsen yazma.** Yalnız tanınan seri önekleri çözülür; kalıba
uymayan parça numarasında değer BOŞ bırakılır (uydurma yapılmaz). Çıkarılan her
değer ``extra["value_source"] = "mpn"`` ile işaretlenir, böylece netlist/BOM'dan
gelen gerçek değerlerden ayırt edilebilir.
"""
from __future__ import annotations

import re

from .classify import refdes_prefix
from .model import Board

# ---------------------------------------------------------------- yardımcılar
_R_MULT = {"R": 1.0, "L": 1.0, "K": 1e3, "M": 1e6}


def _fmt_r(ohm: float) -> str:
    """Ohm → okunur direnç metni (100R, 4.7K, 1M, 0R)."""
    if ohm == 0:
        return "0R"
    if ohm >= 1e6:
        v = ohm / 1e6
        unit = "M"
    elif ohm >= 1e3:
        v = ohm / 1e3
        unit = "K"
    else:
        v = ohm
        unit = "R"
    txt = f"{v:.10g}"
    return f"{txt}{unit}"


def _fmt_c(pf: float) -> str:
    """pF → okunur kondansatör metni (22PF, 100NF, 10UF)."""
    if pf >= 1e6:
        return f"{pf / 1e6:.10g}UF"
    if pf >= 1e3:
        return f"{pf / 1e3:.10g}NF"
    return f"{pf:.10g}PF"


def _fmt_l(uh: float) -> str:
    """µH → okunur bobin metni (47UH, 1MH, 470NH)."""
    if uh >= 1e3:
        return f"{uh / 1e3:.10g}MH"
    if uh < 1:
        return f"{uh * 1e3:.10g}NH"
    return f"{uh:.10g}UH"


def _eia3(code: str) -> float | None:
    """3 haneli EIA kodu: ilk 2 anlamlı + çarpan (103 → 10×10³)."""
    if not re.fullmatch(r"\d{3}", code):
        return None
    return float(code[:2]) * (10 ** int(code[2]))


def _eia4(code: str) -> float | None:
    """4 haneli EIA kodu: ilk 3 anlamlı + çarpan (1002 → 100×10²)."""
    if not re.fullmatch(r"\d{4}", code):
        return None
    return float(code[:3]) * (10 ** int(code[3]))


def _rkm(code: str) -> float | None:
    """RKM (IEC 60062) kodu: harf ondalık ayracıdır — 10K0, 1R00, 2K61, 100R."""
    m = re.fullmatch(r"(\d*)([RKML])(\d*)", code.upper())
    if not m:
        return None
    whole, letter, frac = m.group(1), m.group(2), m.group(3)
    if not whole and not frac:
        return None
    try:
        value = float(f"{whole or '0'}.{frac or '0'}")
    except ValueError:
        return None
    return value * _R_MULT[letter]


# ---------------------------------------------------------------- dirençler
def resistance_from_mpn(mpn: str) -> str | None:
    """Direnç parça numarasından değer metni (bilinen serilerde)."""
    if not mpn:
        return None
    t = mpn.upper().replace(" ", "")

    # Vishay CRCW / TNPW / PAT / CRCW-e3: seri + 4 hane kılıf + değer(RKM|EIA4)
    m = re.match(r"^(?:CRCW|TNPW|PAT|PNM|RCWE)(\d{4})([0-9RKML]{3,4})", t)
    if m:
        ohm = _rkm(m.group(2)) or _eia4(m.group(2))
        if ohm is not None:
            return _fmt_r(ohm)

    # Vishay P/PLT ince film: P0402E1500BGPT → 1500 = 150×10⁰
    m = re.match(r"^P(\d{4})[A-Z](\d{4})", t)
    if m:
        ohm = _eia4(m.group(2))
        if ohm is not None:
            return _fmt_r(ohm)

    # Yageo RC/RT/AC: RC0402FR-0710KL, RT0402BRE071K5L
    m = re.match(r"^(?:RC|RT|AC|AF)(\d{4})[A-Z]{1,3}-?\d{0,2}([0-9RKML]{3,4})", t)
    if m:
        ohm = _rkm(m.group(2)) or _eia4(m.group(2))
        if ohm is not None:
            return _fmt_r(ohm)

    # Panasonic ERJ: ERJ2RKF1002X (F=%1 → EIA4), ERJ3GEYJ103V (J=%5 → EIA3)
    m = re.match(r"^ERJ[0-9A-Z]{2,4}([FJDGB])(\d{3,4})", t)
    if m:
        code = m.group(2)
        ohm = _eia4(code) if len(code) == 4 else _eia3(code)
        if ohm is not None:
            return _fmt_r(ohm)

    # TE Connectivity CPF: CPF0402B15RE1, CPF0402B210RE1
    m = re.match(r"^CPF(\d{4})[A-Z]([0-9RKML]{2,5})E", t)
    if m:
        ohm = _rkm(m.group(2)) or _eia4(m.group(2))
        if ohm is not None:
            return _fmt_r(ohm)

    # KOA RK73 / Susumu RG: RK73H1JTTD1002F, RG1608P-1002-B-T5
    m = re.match(r"^(?:RK73|RG|RR)[0-9A-Z]{2,8}-?(\d{4})[-A-Z]", t)
    if m:
        ohm = _eia4(m.group(1))
        if ohm is not None:
            return _fmt_r(ohm)
    return None


# ------------------------------------------------------------ kondansatörler
def capacitance_from_mpn(mpn: str) -> str | None:
    """Kondansatör parça numarasından değer metni (bilinen serilerde)."""
    if not mpn:
        return None
    t = mpn.upper().replace(" ", "")

    # KEMET/TDK C serisi: C0603C103K1RECAUTO, C3225X7R1C226K
    m = re.match(r"^C(\d{4})[A-Z]?(?:[A-Z0-9]{0,6})?(?:X[5-8][RS]|NPO|C0G|Y5V|Z5U)"
                 r"[0-9A-Z]{0,3}(\d{3})[A-Z]", t)
    if m:
        pf = _eia3(m.group(2))
        if pf is not None:
            return _fmt_c(pf)
    m = re.match(r"^C(\d{4})C(\d{3})[A-Z]", t)          # KEMET kısa biçim
    if m:
        pf = _eia3(m.group(2))
        if pf is not None:
            return _fmt_c(pf)

    # Murata GRM/GCM/GRT: GRM155R61A105KE15, GCM155R71H104KE02
    m = re.match(r"^(?:GRM|GCM|GRT|GJM|GA[0-9])[0-9A-Z]{5,8}(\d{3})[A-Z]", t)
    if m:
        pf = _eia3(m.group(1))
        if pf is not None:
            return _fmt_c(pf)

    # AVX/Kyocera: 08056C106KAT2A, 0805ZC105KAT2A (kılıf + dielektrik + kod)
    m = re.match(r"^(\d{4})[A-Z0-9]{2}(\d{3})[A-Z]", t)
    if m:
        pf = _eia3(m.group(2))
        if pf is not None:
            return _fmt_c(pf)

    # Kyocera/AVX KGM: KGM15AR71H223JT, KGM31DR72H103MU, KGM21AR71A105KU
    m = re.match(r"^KGM(\d{2})[A-Z](?:R\d{2}|X\d[RS]|NP0|C0G)[0-9A-Z]{1,2}"
                 r"(\d{3})[A-Z]", t)
    if m:
        pf = _eia3(m.group(2))
        if pf is not None:
            return _fmt_c(pf)

    # Vishay VJ / Samsung CL: VJ0402A220FXAAP, CL10B104KB8NNNC
    m = re.match(r"^(?:VJ|CL)(\d{2,4})[A-Z](\d{3})[A-Z]", t)
    if m:
        pf = _eia3(m.group(2))
        if pf is not None:
            return _fmt_c(pf)
    return None


# ------------------------------------------------------------------ bobinler
def inductance_from_mpn(mpn: str) -> str | None:
    """Bobin parça numarasından değer metni (µH tabanlı EIA kodu)."""
    if not mpn:
        return None
    t = mpn.upper().replace(" ", "")
    # Murata LQH/LQM: LQH32CN470K53L → 470 = 47×10⁰ µH
    # Vishay IHLP: IHLP2020CZER100M01 → 100 = 10×10⁰ µH
    m = re.match(r"^(?:LQH|LQM|LQG|IHLP|SRN|SRR|NLV|MLZ|ML|DFE)"
                 r"[0-9A-Z]{2,10}?(\d{3})[A-Z]", t)
    if m:
        uh = _eia3(m.group(1))
        if uh is not None:
            return _fmt_l(uh)
    return None


# ------------------------------------------------------------------- toplu
def value_from_mpn(mpn: str, refdes: str = "", type_: str | None = None
                   ) -> str | None:
    """Parça numarasından değer çıkarır; parça türüne göre doğru çözücüyü seçer.

    Tür bilinmiyorsa refdes önekinden çıkarılır (R→direnç, C→kondansatör,
    L/FB→bobin). Hiçbir kalıp uymazsa None (uydurma yapılmaz).
    """
    if not mpn:
        return None
    kind = (type_ or "").lower()
    pref = refdes_prefix(refdes) if refdes else ""
    if kind.startswith("resistor") or pref == "R":
        return resistance_from_mpn(mpn)
    if kind.startswith("capacitor") or pref == "C":
        return capacitance_from_mpn(mpn)
    if kind.startswith("inductor") or pref in ("L", "FB"):
        return inductance_from_mpn(mpn)
    # tür bilinmiyor: sırayla dene (yalnız biri eşleşirse kabul)
    hits = [f(mpn) for f in (resistance_from_mpn, capacitance_from_mpn,
                             inductance_from_mpn)]
    found = [h for h in hits if h]
    return found[0] if len(found) == 1 else None


# --------------------------------------------- serbest metin değeri (LLM/DB)
# "10 kΩ", "4u7", "100 nF", "4K7", "47uH", "0.1uF" gibi cevapları kanonik
# biçime çevirir. LLM cevabı SÜZGEÇTEN geçmeden asla kabul edilmez.
_UNIT_KIND = {"OHM": "R", "OHMS": "R", "Ω": "R", "R": "R",
              "F": "C", "FARAD": "C", "H": "H", "HENRY": "H"}
_PRE_R = {"": 1.0, "R": 1.0, "L": 1.0, "K": 1e3, "M": 1e6, "MEG": 1e6, "G": 1e9}
_PRE_C = {"P": 1e-12, "N": 1e-9, "U": 1e-6, "Μ": 1e-6, "µ": 1e-6, "M": 1e-3}
_PRE_L = {"P": 1e-12, "N": 1e-9, "U": 1e-6, "Μ": 1e-6, "µ": 1e-6, "M": 1e-3}

_VAL_PLAIN = re.compile(
    r"^(\d+(?:\.\d+)?)(MEG|[PNUΜµMKGRL])?(OHMS?|Ω|FARAD|HENRY|[FHR])?$")
# RKM/IEC 60062: harf ondalık ayracıdır — 4K7, 1R00, 4U7, 100R
_VAL_RKM = re.compile(r"^(\d*)(MEG|[PNUΜµMKGRL])(\d+)(OHMS?|Ω|[FHR])?$")


def normalize_value_text(text: str, kind: str) -> str | None:
    """Serbest metin değeri kanonik biçime çevirir (tanınmazsa None).

    ``kind``: ``R`` direnç, ``C`` kondansatör, ``H`` bobin. Metinde birimden
    çelişkili bir işaret varsa (dirence 'F' yazılmış gibi) None döner.
    """
    if not text or kind not in ("R", "C", "H"):
        return None
    t = str(text).strip().upper().replace(",", ".").replace(" ", "")
    t = t.replace("OHMS", "OHM")
    for m, groups in ((_VAL_PLAIN.match(t), "plain"), (_VAL_RKM.match(t), "rkm")):
        if not m:
            continue
        if groups == "plain":
            num, pre, unit = m.group(1), m.group(2) or "", m.group(3) or ""
        else:
            whole, pre, frac, unit = m.groups()
            num, unit = f"{whole or '0'}.{frac}", unit or ""
        # birim yazılmışsa parça türüyle uyuşmalı
        if unit and _UNIT_KIND.get(unit, "") not in ("", kind, "R" if kind == "R" else ""):
            if _UNIT_KIND.get(unit) != kind:
                return None
        if not pre and not unit:
            return None                    # çıplak sayı — birimsiz kabul etmeyiz
        try:
            value = float(num)
        except ValueError:
            return None
        if kind == "R":
            mult = _PRE_R.get(pre)
            return _fmt_r(value * mult) if mult is not None else None
        if kind == "C":
            mult = _PRE_C.get(pre, 1.0 if unit else None)
            return _fmt_c(value * mult * 1e12) if mult is not None else None
        mult = _PRE_L.get(pre, 1.0 if unit else None)
        return _fmt_l(value * mult * 1e6) if mult is not None else None
    return None


def value_kind(refdes: str = "", type_: str | None = None) -> str | None:
    """Parça türü → değer sınıfı (``R``/``C``/``H``); değeri olmayanlarda None."""
    kind = (type_ or "").lower()
    pref = refdes_prefix(refdes) if refdes else ""
    if kind.startswith("resistor") or pref in ("R", "RN"):
        return "R"
    if kind.startswith("capacitor") or pref == "C":
        return "C"
    if kind.startswith(("inductor", "ferrite")) or pref in ("L", "FB"):
        return "H"
    return None


def fill_missing_values(board: Board) -> dict:
    """Değeri boş pasiflerin ``value`` alanını parça numarasından doldurur.

    Üretici parça numarası (``manufacturer_pn``) öncelikli, yoksa kurum içi
    ``part_number`` denenir. Dolu değerlerin ÜSTÜNE YAZILMAZ.
    Dönüş: ``{"filled": [...], "count": n}``
    """
    filled: list[dict] = []
    for comp in board.components.values():
        if comp.value:
            continue
        for source_field in ("manufacturer_pn", "part_number"):
            mpn = getattr(comp, source_field, None)
            val = value_from_mpn(mpn or "", comp.refdes, comp.type)
            if not val:
                continue
            comp.value = val
            comp.extra["value_source"] = f"mpn:{source_field}"
            filled.append({"refdes": comp.refdes, "value": val,
                           "from": mpn, "field": source_field})
            break
    result = {"filled": filled, "count": len(filled)}
    board.analysis["value_fill"] = result
    if filled:
        board.warnings.append(
            f"{len(filled)} pasifin değeri üretici parça numarasından çıkarıldı "
            f"(value_source: mpn) — netlist/BOM değeri yoktu")
    return result
