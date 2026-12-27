"""Eski (KiCad 4/5) proje zenginleştirici: .kicad_pcb + .sch + sembol kütüphanesi.

KiCad 5 PCB dosyası pad → net bağlantısını tam taşır, ama pin ADINI ve
elektriksel TİPİNİ taşımaz (bunlar KiCad 6'da ``pinfunction``/``pintype``
olarak eklendi). Netlist (.net) dışa aktarılmamış eski projelerde bu bilgi
iki dosyadan geri kurulur:

- ``*.sch``: her parçanın kütüphane sembolü (``$Comp`` → ``L kütüphane:ad REF``;
  hiyerarşik çoklu örneklerde ``AR ... Ref="R12"``),
- ``*-cache.lib`` (ve klasördeki diğer ``*.lib``): sembol pinleri
  (``X ad numara ... tip``).

Pad numarası sembol pin numarasıyla eşlenir. Yalnız PCB'de adı/tipi BOŞ olan
pinler doldurulur; bağlantı (net) hiç değiştirilmez. Eşleşmeyen pinler boş
kalır — tahmin yapılmaz.
"""
from __future__ import annotations

import os
import re

from ..model import Board

#: legacy kütüphane elektriksel tip harfi → KiCad netlist pin tipi
_TIP = {"I": "input", "O": "output", "B": "bidirectional", "T": "tri_state",
        "P": "passive", "U": "unspecified", "W": "power_in", "w": "power_out",
        "C": "open_collector", "E": "open_emitter", "N": "no_connect"}

_COMP_RE = re.compile(r"\$Comp\s*\n(.*?)\$EndComp", re.S)
_L_RE = re.compile(r"^L\s+(\S+)\s+(\S+)", re.M)
_AR_RE = re.compile(r'^AR\s+Path="[^"]*"\s+Ref="([^"]+)"', re.M)
_F0_RE = re.compile(r'^F\s+0\s+"([^"]*)"', re.M)


def sch_sembolleri(klasor: str) -> dict[str, str]:
    """``{refdes: sembol adı}`` — klasördeki tüm legacy .sch dosyalarından."""
    out: dict[str, str] = {}
    for ad in sorted(os.listdir(klasor)):
        if not ad.lower().endswith(".sch"):
            continue
        try:
            with open(os.path.join(klasor, ad), encoding="utf-8", errors="replace") as fh:
                metin = fh.read()
        except OSError:
            continue
        if not metin.startswith("EESchema Schematic"):
            continue
        for blok in _COMP_RE.findall(metin):
            m = _L_RE.search(blok)
            if not m:
                continue
            sembol, ref = m.group(1), m.group(2)
            refler = {r for r in _AR_RE.findall(blok)}
            f0 = _F0_RE.search(blok)
            if f0:
                refler.add(f0.group(1))
            refler.add(ref)
            for r in refler:
                if r and "?" not in r and not r.startswith("#"):
                    out.setdefault(r, sembol)
    return out


def _lib_dosyalari(klasor: str) -> list[str]:
    """Önce *-cache.lib (projede kullanılan sembollerin tam kopyası), sonra
    diğer .lib dosyaları (alt klasörler dahil, sığ)."""
    onbellek, diger = [], []
    for kok, _dirs, dosyalar in os.walk(klasor):
        if kok.count(os.sep) - klasor.count(os.sep) > 2:
            continue
        for ad in dosyalar:
            if ad.lower().endswith(".lib"):
                (onbellek if ad.lower().endswith("-cache.lib") else diger).append(os.path.join(kok, ad))
    return sorted(onbellek) + sorted(diger)


def lib_pinleri(yollar: list[str]) -> dict[str, dict[str, tuple[str | None, str | None]]]:
    """``{sembol adı: {pin no: (ad, tip)}}`` — adlar hem ``lib_ad`` hem ``ad``
    biçiminde anahtarlanır (cache.lib ``:``'yi ``_`` yapar)."""
    out: dict[str, dict] = {}
    for yol in yollar:
        try:
            with open(yol, encoding="utf-8", errors="replace") as fh:
                satirlar = fh.read().splitlines()
        except OSError:
            continue
        adlar: list[str] = []
        pinler: dict[str, tuple] = {}
        for s in satirlar:
            if s.startswith("DEF "):
                p = s.split()
                adlar = [p[1].lstrip("~")]
                pinler = {}
            elif s.startswith("ALIAS "):
                adlar += s.split()[1:]
            elif s.startswith("X ") and adlar:
                p = s.split()
                if len(p) >= 12:
                    ad = None if p[1] == "~" else p[1]
                    pinler.setdefault(p[2], (ad, _TIP.get(p[11])))
            elif s.startswith("ENDDEF") and adlar:
                for a in adlar:
                    out.setdefault(a, dict(pinler))
                adlar = []
    return out


def _sembol_bul(sembol: str, kutup: dict) -> dict | None:
    for anahtar in (sembol, sembol.replace(":", "_"), sembol.split(":")[-1]):
        if anahtar in kutup:
            return kutup[anahtar]
    return None


def zenginlestir(board: Board, klasor: str) -> dict:
    """PCB'den kurulmuş ``board``un adsız/tipsiz pinlerini doldurur.
    Dönüş: istatistik (eşleşen parça, doldurulan pin, sembolü bulunamayan)."""
    semboller = sch_sembolleri(klasor)
    if not semboller:
        return {"durum": "şematik yok"}
    kutup = lib_pinleri(_lib_dosyalari(klasor))
    ist = {"parca": 0, "pin_ad": 0, "pin_tip": 0, "sembol_yok": []}
    for ref, comp in board.components.items():
        sembol = semboller.get(ref)
        tablo = _sembol_bul(sembol, kutup) if sembol else None
        if tablo is None:
            if sembol:
                ist["sembol_yok"].append(ref)
            continue
        ist["parca"] += 1
        for p in comp.pins:
            ad, tip = tablo.get(str(p.pin), (None, None))
            if ad and not p.name:
                p.name = ad
                ist["pin_ad"] += 1
            if tip and not p.pintype:
                p.pintype = tip
                ist["pin_tip"] += 1
    if ist["sembol_yok"]:
        board.warnings.append(
            f"KiCad 5 projesi: {len(ist['sembol_yok'])} parçanın sembolü kütüphanede yok — "
            "pin adları boş kaldı (ör. " + ", ".join(ist["sembol_yok"][:6]) + ")")
    board.warnings.append(
        f"KiCad 5 projesi: pin adları/tipleri şematik sembollerinden eklendi "
        f"({ist['parca']} parça, {ist['pin_ad']} pin adı, {ist['pin_tip']} pin tipi)")
    return ist
