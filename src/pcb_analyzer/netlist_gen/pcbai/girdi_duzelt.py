"""Ayrıştırma sonrası girdi normalleştirmesi (analizden önce, tek yerde).

Açık kaynak kartlardaki benchmark'tan çıkan dersler (benchmark/sonuclar):

* **KiCad bağlantısız pinleri**: KiCad 6+ netlisti / PCB'si bağlantısız her
  pini ``unconnected-(U1-VBAT-Pad16)`` adlı tek pinli bir nete koyar. Bunlar
  gerçek net değildir; ray ya da sinyal sanılırsa "dekuplajsız ray" gibi yanlış
  alarmlar doğar ve asıl hata (bağlanmamış besleme/giriş pini) görünmez. Pin
  bağlantısız yapılır, kayıt ``board.analysis['baglantisiz_pinler']``e yazılır
  (sembolde NC işaretli olup olmadığıyla birlikte).
* **Değer alanında DNP**: "DNP", "DNI", "NF", "NP" gibi değerler parçanın
  dizilmediğini söyler; dizili sayılırsa strap/bölücü analizi yanılır.
* **Kütüphane adı biçimli değerler** (Antmicro): ``R_200R_0402``,
  ``C_100n_0402``, ``R_2k7_0402`` → ``200R``, ``100n``, ``2k7``. Ham değer
  ``extra['ham_deger']``de saklanır.
"""
from __future__ import annotations

import re

from .model import Board

_UNCONNECTED = re.compile(r"^unconnected-\(", re.I)
_DNP_DEGER = re.compile(r"^\s*(DNP|DNI|DNF|DNM|NF|NP|NOPOP|NO[ _-]?POP|NOT[ _-]?FITTED|N/?F)\b", re.I)
# Değerden sonra: kılıf kodu ('_0402'), harfle başlayan ek ('_X5R') ya da
# gerilim/akım/tolerans eki ('_16V_0402', '_3A_1210', '_1%_0402'). Son seçenek
# yokken 'C_1u_16V_0402' hiç çözülmüyor, kapasite de okunamıyordu.
_LIB_DEGER = re.compile(
    r"^(R|C|L|FB|D)_([0-9][0-9A-Za-zµΩ.]*?)"
    r"(?:_[0-9]{4,5}(?:_.*)?|_[A-Za-z].*|_[0-9][0-9.,]*(?:[VvA]|%).*)?$")


def _deger(comp) -> None:
    v = (comp.value or "").strip()
    if not v:
        return
    if _DNP_DEGER.match(v):
        comp.populated = False
        comp.dnp_note = comp.dnp_note or f"değer alanı '{v}' (dizilmiyor)"
        return
    m = _LIB_DEGER.match(v)
    if m and m.group(2) and any(ch.isdigit() for ch in m.group(2)):
        comp.extra.setdefault("ham_deger", v)
        comp.value = m.group(2)


def _baglantisiz(board: Board) -> list[dict]:
    kayit = []
    for ad in [n for n in board.nets if _UNCONNECTED.match(n)]:
        net = board.nets[ad]
        if net.node_count > 1:
            continue                 # gerçekten bağlanmış (adı yanlış) — dokunma
        for ref, pin in net.connections:
            comp = board.components.get(ref)
            if comp is None:
                continue
            nc = set(comp.extra.get("nc_isaretli_pinler") or [])
            for p in comp.pins:
                if str(p.pin) == str(pin) and p.net == ad:
                    p.net = None
                    kayit.append({"refdes": ref, "pin": str(p.pin), "ad": p.name, "tip": p.pintype,
                                  "nc_isaretli": str(p.pin) in nc})
        del board.nets[ad]
    return kayit


def _parca_no(comp) -> None:
    """Kütüphane/kasa kimliği ("CMP-0041071-1") parça numarası sanılmasın:
    gerçek numara değer (Comment) alanındaysa o kullanılır. Kaynak kimlik
    ``extra["kutuphane_kimligi"]``nde saklanır."""
    from .parsers.altium_sch import gercek_parca_no
    yeni = gercek_parca_no(comp.part_number, comp.value)
    if yeni != comp.part_number:
        comp.extra["kutuphane_kimligi"] = comp.part_number
        comp.part_number = yeni


def duzelt(board: Board) -> None:
    for comp in board.components.values():
        _parca_no(comp)
        _deger(comp)
    kayit = _baglantisiz(board)
    if kayit:
        board.analysis["baglantisiz_pinler"] = kayit
