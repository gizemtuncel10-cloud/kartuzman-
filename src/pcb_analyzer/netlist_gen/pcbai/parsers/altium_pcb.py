"""Altium ``.PcbDoc`` (OLE2/CFB) okuyucu: parçalar, netler, pad → net.

Yerleşik kartın bağlantısı şematik geometrisinden çıkarımdan daha kesindir;
PcbDoc verildiğinde netlist kaynağı olarak kullanılır.

Akış düzeni (KiCad ``pcbnew/pcb_io/altium/altium_parser_pcb.cpp``,
AltiumSharp ``PcbDocReader.cs`` / ``PcbLibReader.cs``):

* ``Components6/Data`` ve ``Nets6/Data``: ardışık kayıtlar; 4 bayt LE uzunluk
  + ``|ANAHTAR=DEĞER|...`` + NUL. Akıştaki sıra 0-tabanlı indekstir.
* ``Pads6/Data``: her pad 1 bayt tür (0x02) + 6 alt kayıt (her biri 4 bayt
  LE uzunluk önekli). Alt kayıt 1: pascal pad adı. Alt kayıt 5: ofset 3..4
  ``uint16`` net indeksi, ofset 7..8 ``uint16`` parça indeksi; 0xFFFF = yok.
"""
from __future__ import annotations

import re
import struct

from ..model import Board, Pin
from .cfb import CFB, cfb_mi

_YOK = 0xFFFF
_ALAN = re.compile(rb"\|([^=|\x00]+)=([^|\x00]*)")


def looks_like(filename: str) -> bool:
    return filename.lower().endswith(".pcbdoc")


def _metin_kayitlar(akis: bytes) -> list[dict]:
    out, i = [], 0
    while i + 4 <= len(akis):
        n = struct.unpack_from("<I", akis, i)[0] & 0xFFFFFF
        govde = akis[i + 4:i + 4 + n]
        i += 4 + n
        alan: dict[str, str] = {}
        utf8: dict[str, str] = {}
        for k, v in _ALAN.findall(govde):
            ad = k.decode("latin-1").upper()
            if ad.startswith("%UTF8%"):
                utf8[ad[6:]] = v.decode("utf-8", errors="replace").strip()
            else:
                alan[ad] = v.decode("cp1252", errors="replace").strip()
        alan.update(utf8)
        out.append(alan)
    return out


def _padler(akis: bytes) -> list[tuple[str, int, int]]:
    """(pad adı, net indeksi, parça indeksi) listesi."""
    out, i = [], 0
    while i < len(akis):
        tur = akis[i]
        i += 1
        if tur != 0x02:
            raise ValueError(f"Pads6: beklenmeyen kayıt türü {tur:#x}")
        alt = []
        for _ in range(6):
            n, = struct.unpack_from("<I", akis, i)
            alt.append(akis[i + 4:i + 4 + n])
            i += 4 + n
        ad = alt[0][1:1 + alt[0][0]].decode("cp1252", errors="replace") if alt[0] else ""
        if len(alt[4]) < 9:
            continue
        net, = struct.unpack_from("<H", alt[4], 3)
        parca, = struct.unpack_from("<H", alt[4], 7)
        out.append((ad, net, parca))
    return out


def parse(data: bytes, board_name: str) -> Board:
    if not cfb_mi(data):
        raise ValueError("PcbDoc OLE2/CFB dosyası değil (ASCII PcbDoc desteklenmiyor)")
    c = CFB(data)
    parcalar = _metin_kayitlar(c.oku("Components6/Data"))
    netler = _metin_kayitlar(c.oku("Nets6/Data"))
    board = Board(name=board_name)
    for p in parcalar:
        ref = p.get("SOURCEDESIGNATOR")
        if not ref:
            continue
        comp = board.get_or_create_component(ref)
        comp.footprint = comp.footprint or p.get("PATTERN") or None
        yorum = p.get("COMMENT")
        if yorum and not yorum.startswith("="):
            comp.value = comp.value or yorum
        comp.part_number = comp.part_number or p.get("SOURCELIBREFERENCE") or None
        from .altium_sch import gercek_parca_no
        comp.part_number = gercek_parca_no(comp.part_number, comp.value)
    bos = 0
    for ad, ni, pi in _padler(c.oku("Pads6/Data")):
        if pi == _YOK or pi >= len(parcalar) or not ad:
            continue                      # serbest pad (montaj deliği vb.)
        ref = parcalar[pi].get("SOURCEDESIGNATOR")
        if not ref:
            continue
        comp = board.components[ref]
        pin = next((x for x in comp.pins if x.pin == ad), None)
        if pin is None:
            pin = Pin(refdes=ref, pin=ad)
            comp.pins.append(pin)
        if ni == _YOK or ni >= len(netler):
            bos += 1
            continue
        net = netler[ni].get("NAME")
        if not net:
            continue
        pin.net = pin.net or net
        board.get_or_create_net(net).add(ref, ad)
    if bos:
        board.warnings.append(f"PcbDoc: {bos} pad hiçbir nete bağlı değil")
    return board
