"""IC veritabanı kaydının metninden simülasyon sayıları — ``electrical`` alanına.

Veritabanı kayıtları sayısal özellikleri ``teknik_ozellikler`` (kart JSON'unda
``key_specs``) altında **serbest Türkçe metin** olarak taşır::

    "… · Eğim Hızı (Slew Rate)": "80 V/µs (G = +1, 2V adım)"
    "Giriş Parametreleri · Giriş Ofset Gerilimi (VOS)": "Tipik 1.0 mV (Maksimum 2.5 mV)"
    "Düşüm Gerilimi (Dropout Voltage)": "Tam yükte (500 mA) tipik 500 mV"

LTspice-Sim-Generator (``ltsim``) op-amp makromodelini ve LDO modelini
``ic_knowledge[<PN>].electrical`` içindeki **yapılandırılmış** sayılardan
kurar (``gbw_hz``, ``slew_v_per_us``, ``vos_mv``, ``aol_db``, ``v_out``,
``dropout_v``, ``quiescent_ma``); bulamazsa aile tablosuna ya da "tipik"
varsayılana düşer. Bu modül metindeki sayıyı o alanlara çevirir.

Kurallar — amaç DOĞRU sayı, çok sayı değil:

* Yalnız ``knowledge_source == "ic-db"`` (elle derlenmiş veri sayfası kaydı)
  işlenir. ``ltsim`` ``electrical`` alanını kaynağına bakmadan kullanır; dil
  modelinin ürettiği bir kayıttan (``ic-db-llm``) buraya sayı yazmak tahmini
  veri sayfası değeri gibi gösterirdi.
* Kayıtta zaten olan alan EZİLMEZ — elle girilmiş değer önceliklidir.
* Tipik değer tercih edilir; yalnız maksimum yazıyorsa o kullanılır ve not
  düşülür. Belirsiz metinden (ayarlanabilir çıkış, iki farklı gerilim)
  sayı çıkarılmaz.
* Op-amp sayıları yalnız op-amp/karşılaştırıcı kayıtlarına, regülatör
  sayıları yalnız regülatör kayıtlarına yazılır.
* Her sayı alıntısıyla ``electrical.sources[alan]`` altında durur: raporu
  okuyan kişi sayının hangi metinden geldiğini görür.
"""
from __future__ import annotations

import copy
import math
import re

_PREFIX = {"G": 1e9, "M": 1e6, "k": 1e3, "K": 1e3, "": 1.0, "m": 1e-3,
           "µ": 1e-6, "μ": 1e-6, "u": 1e-6, "n": 1e-9, "p": 1e-12}
_NUM = r"([-+]?\d+(?:[.,]\d+)?)"

_OPAMP_CAT = re.compile(r"işlemsel|op[- ]?amp|yükselteç|amplifier|"
                        r"karşılaştırıcı|komparat|comparator", re.I)
_REG_CAT = re.compile(r"regülatör|regulator|\bLDO\b", re.I)

_GBW_KEY = re.compile(r"\bGBW|\bGBP|kazanç[- ]?bant|gain[- ]?band|"
                      r"birim kazanç bant|unity[- ]?gain band", re.I)
_F3DB = re.compile(r"(?<![\d.])-?\s*3\s*dB", re.I)
_UNITY = re.compile(r"G\s*=\s*\+?1(?![0-9.])")
_SLEW_KEY = re.compile(r"slew|eğim hızı|yükselme hızı", re.I)
_VOS_KEY = re.compile(r"ofset|offset|\bVOS\b", re.I)
_VOS_SKIP = re.compile(r"sürüklen|kayma|drift|akım|current|°C", re.I)
_AOL_KEY = re.compile(r"açık[- ]?çevrim|open[- ]?loop|\bA_?OL\b|\bAVOL\b|"
                      r"büyük sinyal kazancı", re.I)
_DROPOUT_KEY = re.compile(r"dropout|düşüm", re.I)
_VOUT_KEY = re.compile(r"çıkış gerilimi|cikis|output voltage|\bVOUT\b", re.I)
_VOUT_SKIP = re.compile(r"ayarlan|ayarlı|adjust|aralı|ile|-|–|/", re.I)
_IQ_KEY = re.compile(r"durgun|quiescent|sükûnet", re.I)


def _quantities(text: str, unit: str) -> list[tuple[float, int]]:
    """``<sayı> <önek><birim>`` değerleri → ``[(SI değer, konum)]``.

    Önek harf duyarlıdır: "M" mega, "m" mili ("8 MHz" ≠ "8 mHz").
    """
    pat = re.compile(_NUM + r"\s*([GMkKmµμunp]?)\s*(?:" + unit + r")(?![A-Za-z])")
    return [(float(m.group(1).replace(",", ".")) * _PREFIX[m.group(2)], m.start())
            for m in pat.finditer(text)]


def _typical(text: str, unit: str) -> tuple[float, str] | None:
    """Tipik değer varsa o, yoksa ilk değer → ``(değer, not)``."""
    qs = _quantities(text, unit)
    if not qs:
        return None
    for m in re.finditer(r"tipik|typ", text, re.I):
        after = [q for q in qs if q[1] >= m.end()]
        if after:
            return after[0][0], ""
    note = ""
    if re.search(r"maks|max", text[:qs[0][1]], re.I):
        note = "yalnız maksimum değer yazıyor, tipik değil"
    return qs[0][0], note


def _segments(specs: dict, key_pat: re.Pattern, skip: re.Pattern | None = None):
    """Anahtarı ya da metni kalıba uyan ``(alan, metin parçası)`` çiftleri.

    Bir alanda birden çok büyüklük ";" ile yazılmışsa ("Ofset Gerilimi: …;
    Kutuplama Akımı: …") yalnız kalıba uyan parça döner.
    """
    for key, value in specs.items():
        text = str(value)
        if key_pat.search(str(key)):
            if skip is None or not skip.search(str(key)):
                yield key, text
            continue
        for part in re.split(r";|\n", text):
            if key_pat.search(part) and (skip is None or not skip.search(part)):
                yield key, part.strip()


def _first(specs, key_pat, unit, skip=None):
    for key, text in _segments(specs, key_pat, skip):
        hit = _typical(text, unit)
        if hit is not None:
            return hit[0], f"{key}: {text}", hit[1]
    return None


def _gbw(specs: dict):
    hit = _first(specs, _GBW_KEY, "Hz")
    if hit:
        return hit
    # GBW açıkça yoksa: birim kazançta (G = +1) −3 dB bant genişliği ≈ GBW
    for key, value in specs.items():
        text = f"{key} {value}"
        if _F3DB.search(text) and _UNITY.search(str(value)):
            qs = _quantities(str(value), "Hz")
            if qs:
                return (qs[0][0], f"{key}: {value}",
                        "GBW yazmıyor; birim kazançtaki −3 dB bant genişliğinden "
                        "(tek kutup yaklaşıklaması)")
    return None


def _slew(specs: dict):
    for key, text in _segments(specs, _SLEW_KEY):
        for unit, scale in (("V/µs|V/μs|V/us", 1.0), ("V/ms", 1e-3),
                            ("V/ns", 1e3)):
            hit = _typical(text, unit)
            if hit is not None:
                # değer V/µs cinsine çevrilir (birim kalıbı öneki içerdiği
                # için _typical'ın SI çarpanı burada 1'dir)
                return hit[0] * scale, f"{key}: {text}", hit[1]
    return None


def _vos(specs: dict):
    hit = _first(specs, _VOS_KEY, "V", skip=_VOS_SKIP)
    if hit is None:
        return None
    return abs(hit[0]) * 1e3, hit[1], hit[2]       # V → mV


def _aol(specs: dict):
    for key, text in _segments(specs, _AOL_KEY):
        hit = _typical(text, "dB")
        if hit is not None:
            return hit[0], f"{key}: {text}", hit[1]
        hit = _typical(text, "V/mV")
        if hit is not None and hit[0] > 0:
            return 20 * math.log10(hit[0] * 1e3), f"{key}: {text}", hit[1]
    return None


def _dropout(specs: dict):
    return _first(specs, _DROPOUT_KEY, "V")


def _vout(specs: dict):
    for key, text in _segments(specs, _VOUT_KEY):
        qs = _quantities(text, "V")
        if len(qs) == 1 and not _VOUT_SKIP.search(text.replace(
                f"{qs[0][0]:g}", "")):
            return qs[0][0], f"{key}: {text}", ""
    return None


def _quiescent(specs: dict):
    hit = _first(specs, _IQ_KEY, "A")
    if hit is None:
        return None
    return hit[0] * 1e3, hit[1], hit[2]            # A → mA


_OPAMP_FIELDS = (("gbw_hz", _gbw), ("slew_v_per_us", _slew),
                 ("vos_mv", _vos), ("aol_db", _aol))
_REG_FIELDS = (("dropout_v", _dropout), ("v_out", _vout),
               ("quiescent_ma", _quiescent))


def sim_numbers(entry: dict) -> dict[str, dict]:
    """Kayıttan çıkarılabilen simülasyon sayıları: ``{alan: {value, quote, note}}``."""
    specs = entry.get("key_specs") or entry.get("teknik_ozellikler") or {}
    if not isinstance(specs, dict) or not specs:
        return {}
    category = " ".join(str(entry.get(k) or "") for k in
                        ("category", "summary"))
    fields = []
    if _OPAMP_CAT.search(category):
        fields += _OPAMP_FIELDS
    if _REG_CAT.search(category):
        fields += _REG_FIELDS
    out = {}
    for name, fn in fields:
        hit = fn(specs)
        if hit is None or hit[0] is None or hit[0] != hit[0]:
            continue
        value, quote, note = hit
        out[name] = {"value": round(value, 6), "quote": quote}
        if note:
            out[name]["note"] = note
    return out


def with_sim_numbers(entry: dict) -> dict:
    """``electrical``'ı simülasyon sayılarıyla tamamlanmış KOPYA (yalnız ic-db)."""
    if not isinstance(entry, dict) or entry.get("knowledge_source") != "ic-db":
        return entry
    found = sim_numbers(entry)
    elec = entry.get("electrical") if isinstance(entry.get("electrical"), dict) else {}
    found = {k: v for k, v in found.items() if elec.get(k) is None}
    if not found:
        return entry
    out = copy.deepcopy(entry)
    if not isinstance(out.get("electrical"), dict):
        out["electrical"] = {}
    elec = out["electrical"]
    sources = elec.setdefault("sources", {})
    for name, fact in found.items():
        elec[name] = fact["value"]
        sources[name] = fact["quote"] + (f" — {fact['note']}" if fact.get("note") else "")
    return out


def with_sim_numbers_all(ic_knowledge: dict) -> dict:
    """Kart JSON'unun ``ic_knowledge`` sözlüğü için :func:`with_sim_numbers`."""
    return {k: with_sim_numbers(v) for k, v in (ic_knowledge or {}).items()}
