"""EDIF 2 0 0 netlist okuyucu (Altium, Mentor DxDesigner, OrCAD çıktısı).

EDIF bir S-ifadesidir; anahtar sözcükler büyük/küçük harf duyarsızdır.
Okunan yapı::

    (edif X (library L (cell C (view V (interface (port (rename &1 "1")
            (direction INPUT)))))) ...
      (cell TOP (view V (contents
        (instance (rename I1 "R1") (viewRef V (cellRef RES (libraryRef L)))
          (property Value (string "10k")))
        (net (rename N1 "VCC_3V3") (joined (portRef &1 (instanceRef I1)))))))
      (design D (cellRef TOP (libraryRef L))))

Hiyerarşik tasarımlar (içinde ``contents`` olan hücre örnekleri) yol önekiyle
düzleştirilir; alt hücrenin portları üst netle birleşir.
"""
from __future__ import annotations

from ..model import Board, Pin
from . import sexpr

_YON = {"INPUT": "input", "OUTPUT": "output", "INOUT": "bidirectional"}


def looks_like(head: str) -> bool:
    return head.lstrip()[:6].lower() in ("(edif ", "(edif\t", "(edif\n", "(edif\r")


def _k(node) -> str:
    return str(node[0]).lower() if isinstance(node, list) and node else ""


def _bul(node, ad):
    return next((c for c in node[1:] if _k(c) == ad), None) if isinstance(node, list) else None


def _hepsi(node, ad):
    return [c for c in node[1:] if _k(c) == ad] if isinstance(node, list) else []


def _ad(x) -> tuple[str, str]:
    """İsim öğesi → (kimlik, görünen ad). ``(rename id "ad")``, ``(name id ...)``,
    ``(array ...)`` ya da düz atom."""
    if isinstance(x, list):
        k = _k(x)
        if k == "rename" and len(x) >= 3:
            kimlik = _ad(x[1])[0]
            gor = x[2]
            if isinstance(gor, list):          # (rename id (stringDisplay "ad" ...))
                gor = next((y for y in gor[1:] if not isinstance(y, list)), kimlik)
            return kimlik, str(gor)
        if k in ("name", "array") and len(x) >= 2:
            return _ad(x[1])
        return (str(x[1]), str(x[1])) if len(x) > 1 else ("", "")
    return str(x), str(x)


def _deger(prop) -> str | None:
    for c in prop[2:]:
        if _k(c) in ("string", "integer", "number", "boolean") and len(c) > 1:
            v = c[1]
            if isinstance(v, list):            # (number (e 1 -9))
                return " ".join(str(y) for y in v[1:])
            return str(v)
    return None


def parse(text: str, board_name: str = "board") -> Board:
    kok = sexpr.parse(text)
    hucreler: dict[tuple, list] = {}           # (kütüphane, hücre) → view düğümü
    for lib in _hepsi(kok, "library") + _hepsi(kok, "external"):
        lad = _ad(lib[1])[0]
        for cell in _hepsi(lib, "cell"):
            view = _bul(cell, "view")
            if view is not None:
                hucreler[(lad, _ad(cell[1])[0])] = view

    def portlar(view) -> dict[str, tuple]:
        out = {}
        arayuz = _bul(view, "interface")
        for p in _hepsi(arayuz, "port") if arayuz else []:
            kimlik, gor = _ad(p[1])
            yon = _bul(p, "direction")
            out[kimlik] = (gor, _YON.get(str(yon[1]).upper()) if yon and len(yon) > 1 else None)
        return out

    def hucre_ref(inst):
        vr = _bul(inst, "viewref")
        cr = _bul(vr, "cellref") if vr else None
        if not cr:
            return None
        lr = _bul(cr, "libraryref")
        anahtar = (_ad(lr[1])[0] if lr else None, _ad(cr[1])[0])
        if anahtar in hucreler:
            return anahtar
        return next((k for k in hucreler if k[1] == anahtar[1]), None)

    # tepe hücre: (design ... (cellRef C (libraryRef L))) ya da en çok netli hücre
    tepe = None
    tasarim = _bul(kok, "design")
    if tasarim is not None:
        cr = _bul(tasarim, "cellref")
        if cr:
            lr = _bul(cr, "libraryref")
            tepe = (_ad(lr[1])[0] if lr else None, _ad(cr[1])[0])
            if tepe not in hucreler:
                tepe = next((k for k in hucreler if k[1] == tepe[1]), None)
    if tepe is None:
        tepe = max(hucreler, key=lambda k: len(_hepsi(_bul(hucreler[k], "contents") or [], "net")),
                   default=None)
    board = Board(name=board_name)
    if tepe is None:
        board.warnings.append("EDIF: tasarım hücresi bulunamadı")
        return board

    pinler: dict[tuple, tuple] = {}            # (ref, pin) → (ad, tip)
    ebeveyn: dict = {}

    def kok_bul(a):
        ebeveyn.setdefault(a, a)
        while ebeveyn[a] != a:
            ebeveyn[a] = ebeveyn[ebeveyn[a]]
            a = ebeveyn[a]
        return a

    def bagla(a, b):
        ra, rb = kok_bul(a), kok_bul(b)
        if ra != rb:
            ebeveyn[ra] = rb
    net_adi: dict = {}

    def gez(anahtar, onek: str, derinlik=0):
        view = hucreler[anahtar]
        icerik = _bul(view, "contents")
        if icerik is None or derinlik > 16:
            return
        ornekler = {}
        for inst in _hepsi(icerik, "instance"):
            kimlik, gor = _ad(inst[1])
            hr = hucre_ref(inst)
            ozellik = {}
            for pr in _hepsi(inst, "property"):
                pad = _ad(pr[1])[1]
                v = _deger(pr)
                if v is not None:
                    ozellik[pad.lower()] = (pad, v)
            ref = next((ozellik[k][1] for k in ("refdes", "designator", "ref", "reference")
                        if k in ozellik), None) or gor
            alt_icerik = hr is not None and _bul(hucreler[hr], "contents") is not None
            ornekler[kimlik] = (onek + ref, hr, alt_icerik)
            if alt_icerik:
                gez(hr, onek + ref + "/", derinlik + 1)
                continue
            c = board.get_or_create_component(onek + ref)
            if hr:
                c.extra.setdefault("lib_part", hr[1])
                for pid, (pad, tip) in portlar(hucreler[hr]).items():
                    pinler.setdefault((c.refdes, pad), (None, tip))
            from .kicad_sch import alan_yorumla
            for _k2, (pad, v) in ozellik.items():
                a = pad.lower()
                if a in ("value", "comment", "val"):
                    c.value = c.value or v
                elif a in ("footprint", "pcb_footprint", "pcb footprint", "package", "cell"):
                    c.footprint = c.footprint or v
                elif a in ("part number", "partnumber", "part_number", "part name"):
                    c.part_number = c.part_number or v
                else:
                    alan = alan_yorumla(pad, v)
                    if alan == "mpn":
                        c.manufacturer_pn = c.manufacturer_pn or v
                    elif alan == "manufacturer":
                        c.manufacturer = c.manufacturer or v
                    elif alan == "description":
                        c.description = c.description or v
                    elif alan == "dnp":
                        c.populated, c.dnp_note = False, c.dnp_note or f"EDIF: {pad}={v}"
        port_tablo = portlar(view)
        for net in _hepsi(icerik, "net"):
            _kimlik, gor = _ad(net[1])
            dugum = ("N", onek, _kimlik)
            kok_bul(dugum)
            net_adi.setdefault(dugum, (len(onek), onek + gor if onek else gor))
            jo = _bul(net, "joined")
            for pref in _hepsi(jo, "portref") if jo else []:
                pid = _ad(pref[1])[0]
                ir = _bul(pref, "instanceref")
                if ir is None:
                    # bu hücrenin kendi portu: üst seviyeyle birleşme düğümü
                    bagla(dugum, ("P", onek, port_tablo.get(pid, (pid,))[0]))
                    continue
                iid = _ad(ir[1])[0]
                if iid not in ornekler:
                    continue
                ref, hr, alt = ornekler[iid]
                pad = portlar(hucreler[hr]).get(pid, (pid, None))[0] if hr else pid
                if alt:
                    bagla(dugum, ("P", ref + "/", pad))
                else:
                    bagla(dugum, ("U", ref, pad))

    gez(tepe, "")

    gruplar: dict = {}
    for d in list(ebeveyn):
        if d[0] == "U":
            gruplar.setdefault(kok_bul(d), []).append((d[1], d[2]))
    adlar: dict = {}
    for d, (derin, ad) in net_adi.items():
        adlar.setdefault(kok_bul(d), []).append((derin, ad))
    kullanilan = set()
    for g, uyeler in gruplar.items():
        aday = sorted(adlar.get(g, []))
        ad = aday[0][1] if aday else f"Net-({uyeler[0][0]}-Pad{uyeler[0][1]})"
        taban, k = ad, 1
        while ad in kullanilan:
            k += 1
            ad = f"{taban}_{k}"
        kullanilan.add(ad)
        net = board.get_or_create_net(ad)
        for ref, pin in sorted(set(uyeler)):
            net.add(ref, pin)
            c = board.get_or_create_component(ref)
            if not any(p.pin == pin for p in c.pins):
                _ad2, tip = pinler.get((ref, pin), (None, None))
                c.pins.append(Pin(refdes=ref, pin=pin, name=None, net=ad, pintype=tip))
    return board
