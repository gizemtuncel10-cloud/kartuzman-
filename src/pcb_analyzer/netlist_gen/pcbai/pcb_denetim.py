"""Girdi kapısı: şematikten çözülen bağlantıyı aynı projenin PCB'siyle karşılaştırır.

Şematik okuyucunun hatası, sonraki her analizi sessizce bozar. Benchmark'ta
LLM'e giden yanlış alarmların çoğu böyle çıktı: birleşmeyen etiketler ya da
okunmayan bus takma adları netleri böldü, LLM de "yüzen toprak" ya da "kopuk
bus" gördü. PCB, KiCad'in kendi çözdüğü bağlantıyı taşır; aynı kökten gelen
bir ``.kicad_pcb`` varsa bu, okuyucu için bağımsız bir sağlamadır.

Karşılaştırma ADLARA değil BÖLÜMLEMEYE bakar: her iki tarafta da ortak olan
``(refdes, pin)`` çiftleri hangi pinlerle aynı nette? Net adları iki tarafta
farklı olabilir (KiCad PCB'de ``/Sayfa/`` önekini farklı yazar); bu fark
sayılmaz.

* **bölünen**: PCB'de tek net olan pinler şematik tarafında birden çok nete
  dağılmış. Tipik neden: okuyucunun birleştirmediği etiket/bus.
* **birleşen**: şematikte tek net olan pinler PCB'de ayrı netlerde.

PCB şematikten eski olabilir (tasarımcı PCB'yi güncellememiş). Bu yüzden
sonuç bir HATA değil UYARIDIR: "bağlantıyı doğrula" der, kararı vermez.
"""
from __future__ import annotations

import os
import re
from collections import defaultdict

from .model import Board

ORNEK_SAYISI = 5


def _pin_haritasi(board, bagsiz_atla: bool = False) -> dict:
    """``{(ref, pin): net}``. Aynı pin numarası birden çok nette görünürse
    (KiCad'de numarası tekrarlanan pad'ler) o pin belirsizdir ve dışarıda
    bırakılır.

    ``bagsiz_atla``: PCB tarafında ``unconnected-…`` netleri atlanır. KiCad,
    şematikte yalnız boşta pinlerden oluşan bir neti PCB'ye aktarırken her
    pad'e ayrı net verir (ratsnest çizilmesin diye). Üst üste duran geçişli
    TVS pinleri (TPD4E05U06'da 4–7) şematikte tek nettir ama PCB'de ikiye
    ayrılır; bu bir okuyucu hatası değildir."""
    harita: dict = {}
    belirsiz = set()
    for ad, net in board.nets.items():
        if bagsiz_atla and str(ad).startswith("unconnected-"):
            continue
        for ref, pin in net.connections:
            anahtar = (str(ref), str(pin))
            if anahtar in harita and harita[anahtar] != ad:
                belirsiz.add(anahtar)
            harita[anahtar] = ad
    for anahtar in belirsiz:
        harita.pop(anahtar, None)
    return harita


def _gruplar(harita: dict, ortak: set) -> dict:
    g = defaultdict(set)
    for anahtar in ortak:
        g[harita[anahtar]].add(anahtar)
    return g


def karsilastir(sema, pcb) -> dict:
    """İki Board'un bağlantı bölümlemesini karşılaştırır.

    Döner: ``{"ortak_pin", "bolunen": [...], "birlesen": [...]}``. Her öğe
    ``{"net": ad, "karsi": [ad, ...], "pinler": [(ref, pin), ...]}``.
    """
    hs, hp = _pin_haritasi(sema), _pin_haritasi(pcb, bagsiz_atla=True)
    ortak = set(hs) & set(hp)
    gs, gp = _gruplar(hs, ortak), _gruplar(hp, ortak)

    def _tasma(kaynak: dict, karsi_harita: dict) -> list[dict]:
        out = []
        for ad, pinler in kaynak.items():
            karsilar = defaultdict(list)
            for anahtar in pinler:
                karsilar[karsi_harita[anahtar]].append(anahtar)
            if len(karsilar) > 1:
                out.append({"net": ad, "karsi": sorted(karsilar),
                            "pinler": {k: sorted(v) for k, v in sorted(karsilar.items())}})
        return sorted(out, key=lambda x: x["net"])

    return {"ortak_pin": len(ortak),
            "bolunen": _tasma(gp, hs),     # PCB'de tek net → şematikte çok net
            "birlesen": _tasma(gs, hp)}    # şematikte tek net → PCB'de çok net


_FP = re.compile(r"\n\s*\((?:footprint|module) ")
_REF = re.compile(r'\(property "Reference" "([^"]*)"|\(fp_text reference "?([^"\s)]*)"?')
_PAD = re.compile(r'\(pad "?([^"\s)]*)"?')
_NET = re.compile(r'\(net (?:\d+ )?"((?:[^"\\]|\\.)*)"\)')


def pcb_pinleri(metin: str) -> Board:
    """``.kicad_pcb`` metninden yalnız parça/pad/net üçlüsünü çıkaran hızlı
    tarayıcı. Tam parser (``parsers.kicad_pcb``) büyük kartta onlarca saniye
    sürer (56 MB Agilex: ~15 s); kapı ise yalnız bağlantıyı ister.

    Her footprint pad başlangıçlarında dilimlenir; her dilimdeki ilk ``(net …)``
    o pad'in netidir. Neti olmayan pad (NPTH delik) atlanır."""
    b = Board(name="pcb_denetim")
    for fp in _FP.split(metin)[1:]:
        m = _REF.search(fp)
        if not m:
            continue
        ref = m.group(1) if m.group(1) is not None else m.group(2)
        padler = list(_PAD.finditer(fp))
        for i, pm in enumerate(padler):
            son = padler[i + 1].start() if i + 1 < len(padler) else len(fp)
            nm = _NET.search(fp, pm.end(), son)
            if nm and nm.group(1):
                ad = nm.group(1).replace('\\"', '"')
                b.get_or_create_net(ad).add(ref, pm.group(1))
    return b


def kardes_pcb(kok_sema: str) -> str | None:
    """Kök şematikle aynı adlı ``.kicad_pcb`` (aynı klasörde)."""
    yol = os.path.splitext(os.path.abspath(kok_sema))[0] + ".kicad_pcb"
    return yol if os.path.isfile(yol) else None


def _pin_metni(pinler: list) -> str:
    return ", ".join(f"{r}.{p}" for r, p in pinler[:3]) + (" …" if len(pinler) > 3 else "")


def uyarilar(sonuc: dict, pcb_adi: str) -> list[str]:
    """Karşılaştırma sonucunu kullanıcıya gösterilecek uyarılara çevirir.
    Uyuşmazlık yoksa tek satırlık bilgi döner."""
    b, m = sonuc["bolunen"], sonuc["birlesen"]
    if not sonuc["ortak_pin"]:
        return [f"PCB denetimi: {pcb_adi} ile ortak pin yok — karşılaştırılamadı"]
    if not b and not m:
        return [f"PCB denetimi: {pcb_adi} ile bağlantı birebir ({sonuc['ortak_pin']} ortak pin)"]
    out = [f"PCB denetimi: şematikten çözülen bağlantı {pcb_adi} ile uyuşmuyor — "
           f"{len(b)} PCB neti şematikte bölünmüş, {len(m)} şematik net PCB'de ayrı "
           f"({sonuc['ortak_pin']} ortak pin). Okuyucu hatası ya da güncellenmemiş PCB "
           f"olabilir; bu netlerdeki bulguları doğrulayın"]
    for x in b[:ORNEK_SAYISI]:
        parca = "; ".join(f"{n}: {_pin_metni(p)}" for n, p in x["pinler"].items())
        out.append(f"  bölünen PCB neti {x['net']} → {parca}")
    for x in m[:ORNEK_SAYISI]:
        parca = "; ".join(f"{n}: {_pin_metni(p)}" for n, p in x["pinler"].items())
        out.append(f"  PCB'de ayrı: şematik net {x['net']} → {parca}")
    return out


def denetle(sema_board, kok_sema: str, uyari: list | None = None) -> dict | None:
    """Kardeş PCB varsa karşılaştırır, uyarıları ``uyari`` listesine (verilmezse
    ``sema_board.warnings``) ekler ve sonucu döndürür; PCB yoksa ``None``."""
    uyari = sema_board.warnings if uyari is None else uyari
    yol = kardes_pcb(kok_sema)
    if not yol:
        return None
    try:
        with open(yol, encoding="utf-8") as fh:
            pcb = pcb_pinleri(fh.read())
    except Exception as e:  # noqa: BLE001 — denetim analizi durdurmaz
        uyari.append(f"PCB denetimi: {os.path.basename(yol)} okunamadı: {e}")
        return None
    sonuc = karsilastir(sema_board, pcb)
    uyari.extend(uyarilar(sonuc, os.path.basename(yol)))
    return sonuc
