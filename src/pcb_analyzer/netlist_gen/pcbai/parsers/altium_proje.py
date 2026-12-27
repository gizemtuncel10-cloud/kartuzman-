"""Altium proje dosyası (.PrjPcb): montaj varyantlarındaki dizilmeyen parçalar.

``.PrjPcb`` düz INI metnidir. Varyantlar ``[ProjectVariantN]`` bölümlerinde::

    [ProjectVariant1]
    Description=NoWiFi
    VariationCount=1
    Variation1=Designator=R4|UniqueId=\\ABCD|Kind=1|AlternatePart=

``Kind=1`` = Not Fitted. Bazı dışa aktarmalar ``VariantStyle=NotFitted``
yazar; ikisi de okunur. Tek varyant varsa DNP işaretleri uygulanır; birden
çok varyantta hangisinin üretileceği belirsizdir — yalnız uyarı yazılır.
"""
from __future__ import annotations

import re

from ..model import Board


def looks_like(name: str, head: str) -> bool:
    return name.lower().endswith(".prjpcb") or ("[Design]" in head and "[ProjectVariant" in head)


def varyantlar(text: str) -> dict[str, set[str]]:
    """Varyant açıklaması → dizilmeyen refdes kümesi."""
    out: dict[str, set[str]] = {}
    bolum, ad, kume, bekleyen = None, None, None, None
    for raw in text.splitlines():
        line = raw.strip()
        m = re.match(r"^\[(.+)\]$", line)
        if m:
            bolum = m.group(1)
            if re.match(r"ProjectVariant\d+$", bolum, re.I):
                ad, kume = bolum, set()
                out[ad] = kume
            elif not re.match(r"ProjectVariant\d+", bolum, re.I):
                ad, kume = None, None
            continue
        if kume is None or "=" not in line:
            continue
        anahtar, _, deger = line.partition("=")
        if anahtar.lower() == "description" and deger.strip():
            out[deger.strip()] = out.pop(ad)
            ad = deger.strip()
            continue
        if re.match(r"Variation\d+$", anahtar, re.I):
            alan = dict(p.split("=", 1) for p in deger.split("|") if "=" in p)
            if alan.get("Designator") and (alan.get("Kind") == "1"
                                           or alan.get("VariantStyle", "").lower() == "notfitted"):
                kume.add(alan["Designator"].strip())
        elif anahtar.lower() == "designator":
            bekleyen = deger.strip()          # alt bölüm biçimi: Designator= sonra VariantStyle=
        elif anahtar.lower() == "variantstyle" and deger.strip().lower() == "notfitted" and bekleyen:
            kume.add(bekleyen)
            bekleyen = None
    return out


def uygula(board: Board, text: str, dosya: str) -> None:
    v = {k: s for k, s in varyantlar(text).items() if s}
    if not v:
        return
    if len(v) == 1:
        ad, kume = next(iter(v.items()))
        bulunan = 0
        for ref in sorted(kume):
            c = board.components.get(ref)
            if c is not None:
                c.populated = False
                c.dnp_note = c.dnp_note or f"Altium varyantı '{ad}' ({dosya}): Not Fitted"
                bulunan += 1
        board.warnings.append(f"Altium montaj varyantı '{ad}' uygulandı: {bulunan} parça dizilmiyor")
        eksik = sorted(r for r in kume if r not in board.components)
        if eksik:
            # Çok kanallı (tekrarlı sayfa) tasarımda varyant FİZİKSEL adları
            # (R69A, R69B…) kullanır; kaynak mantıksal adı (R69) taşıyorsa
            # eşleşmez. Sessizce "0 parça" demek DNP'yi gizler.
            board.warnings.append(
                f"Varyant '{ad}': {len(eksik)} Not Fitted designator kartta yok "
                f"({', '.join(eksik[:6])}{'…' if len(eksik) > 6 else ''}) — çok kanallı "
                "adlandırma ya da güncel olmayan kaynak; bu parçaların DNP durumu "
                "elle doğrulanmalı")
        return
    ozet = ", ".join(f"'{k}' ({len(s)} DNP)" for k, s in v.items())
    board.warnings.append(f"{dosya}: birden çok montaj varyantı var ({ozet}) — hangisinin üretildiği "
                          "belirsiz olduğu için DNP işaretleri UYGULANMADI; tek varyantlı proje ya da "
                          "o varyantın BOM'unu verin")
