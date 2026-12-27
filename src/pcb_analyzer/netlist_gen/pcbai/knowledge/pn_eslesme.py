"""Parça numarası AİLE eşleşmesi — paket/sevkiyat eki ve tek varyant harfi.

BOM'da çoğu zaman parçanın TABAN numarası yazılır ("2N7002"), veritabanında
ise sipariş kodu durur ("2N7002K-T1-E3"). Birebir/alias/aile-öneki kuralları
bu farkı yakalamaz (önek kuralı en az 7 karakter ister). Bu modül iki sınırlı
farkı TOLERE eder, başka hiçbir farkı değil:

1. **Paket/sevkiyat eki**: ``-T1-E3``, ``-T1-GE3``, ``-7-F``, ``-13``,
   ``-REEL7``, ``-RL7``, ``/3K``, ``/250``, ``/NOPB``, ``#PBF``, ``#TRPBF``,
   ``+``, ``+T``, sonda ``TRPBF``/``PBF``. Bunlar makara/kurşunsuzluk
   bilgisidir; elektriksel değeri değiştirmez.
2. **Tek varyant harfi**: taban numara rakamla biterken öbür tarafta YALNIZ
   bir harf fazlası (``2N7002`` ↔ ``2N7002K``, ``BSS123`` ↔ ``BSS123W``).
   Bu harf ESD korumalı sürüm, kılıf ya da sınıf farkı olabilir — değerler
   varyanta göre DEĞİŞEBİLİR. Bu yüzden eşleşme ``aile-eşleşmesi`` olarak
   işaretlenir ve düşük güvenle sunulur.

Farklı taban numaralar ASLA eşleşmez: ``2N7002`` ↔ ``2N70021`` (fazlası
rakam), ``TMP100`` ↔ ``TMP100NA`` (iki harf), ``LM293`` ↔ ``LM2931``.
Birden çok kayıt aynı derecede eşleşirse sonuç YOK sayılır (belirsiz).
"""
from __future__ import annotations

import re

_NORM = re.compile(r"[^A-Z0-9]")
# tire ile ayrılan paket/sevkiyat ekleri (sondan soyulur, tekrar tekrar)
_EK_TIRE = {"T1", "T2", "T3", "T4", "E3", "GE3", "HE3", "E4", "GE4", "7", "13", "F",
            "7F", "13F", "REEL", "REEL7", "RL", "RL7", "TR", "TRPBF", "PBF", "NOPB",
            "TR&R", "T&R"}
# eğik çizgiden sonraki makara/kurşunsuzluk kodları: /3K, /250, /2K5, /NOPB
_EK_EGIK = re.compile(r"^(?:NOPB|\d+K?\d*|R\d*)$")
_SON_EK = re.compile(r"(?:TRPBF|PBF)$")
_MIN_TABAN = 5


def normalize(pn: str | None) -> str:
    return _NORM.sub("", str(pn or "").upper())


def taban(pn: str | None) -> str:
    """Paket/sevkiyat eklerinden arındırılmış, normalize taban numara."""
    s = str(pn or "").upper().strip()
    s = s.split("#", 1)[0]                    # LT/ADI: #PBF, #TRPBF, #TRMPBF
    s = re.sub(r"\+.*$", "", s)               # Maxim: +, +T, +T&R
    s = re.split(r"[\s,(]", s, maxsplit=1)[0] if s else s
    while True:
        m = re.match(r"^(.+)/([A-Z0-9&]+)$", s)
        if m and _EK_EGIK.match(m.group(2)):
            s = m.group(1)
            continue
        break
    while True:
        m = re.match(r"^(.+)-([A-Z0-9&]+)$", s)
        if m and m.group(2) in _EK_TIRE and len(normalize(m.group(1))) >= 3:
            s = m.group(1)
            continue
        break
    n = normalize(s)
    kisa = _SON_EK.sub("", n)
    return kisa if len(kisa) >= _MIN_TABAN else n


def uyum(sorgu_taban: str, kayit_taban: str) -> str | None:
    """İki taban numaranın aile uyumu: ``"paket-eki"`` (taban aynı),
    ``"varyant-harfi"`` (tek harf fazlası) ya da None."""
    if not sorgu_taban or not kayit_taban:
        return None
    if sorgu_taban == kayit_taban:
        return "paket-eki" if len(sorgu_taban) >= _MIN_TABAN else None
    kisa, uzun = sorted((sorgu_taban, kayit_taban), key=len)
    if len(kisa) >= _MIN_TABAN and len(uzun) == len(kisa) + 1 and uzun.startswith(kisa) \
            and uzun[-1].isalpha() and kisa[-1].isdigit():
        return "varyant-harfi"
    return None


def indeks(kayitlar: dict[str, dict]) -> dict[str, set[str]]:
    """taban numara → kayıt anahtarları (part_number + aliases üzerinden)."""
    ix: dict[str, set[str]] = {}
    for key, rec in kayitlar.items():
        for ad in [rec.get("part_number")] + list(rec.get("aliases") or []):
            t = taban(ad)
            if len(t) >= _MIN_TABAN:
                ix.setdefault(t, set()).add(key)
    return ix


def ara(sorgu: str, ix: dict[str, set[str]]) -> tuple[str, str] | None:
    """Sorgu için tek kayıt → (kayıt anahtarı, eşleşme türü) ya da None.

    Önce aynı taban (yalnız paket eki farkı), sonra tek varyant harfi.
    Aynı derecede birden çok kayıt eşleşirse None (belirsiz — uydurma yok)."""
    qt = taban(sorgu)
    if len(qt) < _MIN_TABAN:
        return None
    ayni = ix.get(qt) or set()
    if len(ayni) == 1:
        return next(iter(ayni)), "paket-eki"
    if len(ayni) > 1:
        return None
    adaylar: set[str] = set()
    if qt[-1].isalpha() and qt[-2].isdigit() and len(qt) - 1 >= _MIN_TABAN:
        adaylar |= ix.get(qt[:-1]) or set()
    if qt[-1].isdigit():
        for t, keys in ix.items():
            if len(t) == len(qt) + 1 and t.startswith(qt) and t[-1].isalpha():
                adaylar |= keys
    if len(adaylar) == 1:
        k = next(iter(adaylar))
        return k, "varyant-harfi"
    return None
