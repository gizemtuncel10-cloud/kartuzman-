"""KiCad S-expr netlist (.net) parser.

KiCad netlist'i hem bağlantıyı (nets) hem de **sheetpath** bilgisini taşır;
sheetpath = tasarımcının fonksiyonel sayfa/blok ayrıştırması → bedava blok bilgisi
(yol haritası Bölüm 5 madde 1, "PDF OCR'a gerek kalmadan").
"""
from __future__ import annotations

from ..model import Board, Component, Net, Pin
from . import kicad_sch, sexpr


def looks_like(text: str) -> bool:
    head = text.lstrip()[:200]
    return head.startswith("(export") or ("(components" in text and "(comp " in text)


def _sheet_name(comp_node) -> str | None:
    """sheetpath/names → "/Power/" gibi; baş/son slash temizlenir."""
    sp = sexpr.find(comp_node, "sheetpath")
    if sp:
        names = sexpr.value_of(sp, "names")
        if names:
            cleaned = names.strip("/").strip()
            if cleaned:
                # son seviyeyi al (hiyerarşik ise)
                return cleaned.split("/")[-1]
            return "Root"
    return None


#: KiCad 5 libparts pin tipi adları → KiCad 6+ / pcbai adları
_K5_TIP = {"BiDi": "bidirectional", "3state": "tri_state", "openCol": "open_collector",
           "openEm": "open_emitter", "UnSpc": "unspecified", "NotConnected": "no_connect",
           "power_in": "power_in", "power_out": "power_out", "input": "input", "output": "output",
           "passive": "passive"}


def parse(text: str, board_name: str = "board") -> Board:
    root = sexpr.parse(text)
    board = Board(name=board_name)

    # --- kütüphane parçaları: pin no → (ad, tip) ---
    # KiCad 5 netlistinde düğümlerde pinfunction/pintype YOKTUR; pin adı ve
    # tipi (libparts (libpart (lib L) (part P) (pins (pin (num 1) (name VIN)
    # (type power_in))))) tablosundadır. Bileşen libsource (lib, part) ile eşlenir.
    lib_pinleri: dict[tuple, dict[str, tuple]] = {}
    lp_node = sexpr.find(root, "libparts")
    if lp_node:
        for lp in sexpr.find_all(lp_node, "libpart"):
            anahtar = (sexpr.value_of(lp, "lib"), sexpr.value_of(lp, "part"))
            pins_node = sexpr.find(lp, "pins")
            tablo = {}
            for pn in sexpr.find_all(pins_node, "pin") if pins_node else []:
                num = sexpr.value_of(pn, "num")
                if num is None:
                    continue
                ad = sexpr.value_of(pn, "name")
                tip = sexpr.value_of(pn, "type")
                tablo[str(num)] = (None if ad in (None, "~") else sexpr.kicad_unescape(str(ad)),
                                   _K5_TIP.get(str(tip), tip) if tip else None)
            lib_pinleri[anahtar] = tablo
            for al in (sexpr.find_all(sexpr.find(lp, "aliases"), "alias")
                       if sexpr.find(lp, "aliases") else []):
                if len(al) > 1:
                    lib_pinleri[(anahtar[0], str(al[1]))] = tablo
    lib_kaynak: dict[str, tuple] = {}

    # --- komponentler ---
    comps_node = sexpr.find(root, "components")
    if comps_node:
        for comp_node in sexpr.find_all(comps_node, "comp"):
            ref = sexpr.value_of(comp_node, "ref")
            if not ref:
                continue
            comp = board.get_or_create_component(ref)
            comp.value = sexpr.value_of(comp_node, "value") or comp.value
            comp.footprint = sexpr.value_of(comp_node, "footprint") or comp.footprint
            comp.sheet = _sheet_name(comp_node) or comp.sheet
            # libsource/part → parça numarası ipucu
            libsrc = sexpr.find(comp_node, "libsource")
            if libsrc:
                part = sexpr.value_of(libsrc, "part")
                if part:
                    comp.extra.setdefault("lib_part", part)
                    lib_kaynak[ref] = (sexpr.value_of(libsrc, "lib"), part)
            # property alanlarından MPN/Manufacturer çek. KiCad 5/6 netlisti
            # kullanıcı alanlarını (fields (field (name "MPN") "x")) içinde yazar.
            alanlar = list(sexpr.find_all(comp_node, "property"))
            for fl in sexpr.find_all(comp_node, "fields"):
                for f in sexpr.find_all(fl, "field"):
                    deger = next((x for x in f[1:] if not isinstance(x, list)), "")
                    alanlar.append(["property", ["name", sexpr.value_of(f, "name") or ""],
                                    ["value", deger]])
            for prop in alanlar:
                pname = (sexpr.value_of(prop, "name") or "").lower()
                pval = sexpr.value_of(prop, "value")
                # kicad-cli (KiCad 7+) dizilmeyen sembolü DEĞERSİZ bir
                # (property (name "dnp")) ile yazar — değer kontrolünden ÖNCE
                # okunmalı (benchmark h3_jo_q20: R271 dizili sayılıyordu)
                if pname == "dnp":
                    # DEĞERSİZ düğüm (kicad-cli) ya da açık 'evet' değeri DNP'dir.
                    # BOŞ değerli alan ("") şablonlardaki doldurulmamış sütundur:
                    # DNP sayılırsa bütün kart dizilmemiş görünür.
                    v = None if pval is None else str(pval).strip().lower()
                    if v is None or v in ("true", "yes", "1", "dnp", "dni", "nf", "evet", "x"):
                        comp.populated = False
                        comp.dnp_note = comp.dnp_note or "KiCad netlist: dnp özelliği"
                    continue
                if not pval:
                    continue
                alan = kicad_sch.alan_yorumla(pname, pval)
                if alan == "mpn":
                    comp.part_number = comp.part_number or pval
                    comp.manufacturer_pn = comp.manufacturer_pn or pval
                elif alan == "manufacturer":
                    comp.manufacturer = comp.manufacturer or pval
                elif alan == "dnp" and pname != "dnp":
                    comp.populated = False
                    comp.dnp_note = comp.dnp_note or f"KiCad netlist: {pname}={pval}"

    # --- netler + pinler ---
    nets_node = sexpr.find(root, "nets")
    if nets_node:
        seen_pins: dict[str, set[str]] = {}  # refdes -> pin no'ları (O(1) tekrar kontrolü)
        for net_node in sexpr.find_all(nets_node, "net"):
            net_name = sexpr.value_of(net_node, "name")
            if not net_name:
                continue
            # '{slash}' gibi kaçışlar çözülür — kicad_pcb ile aynı ad (iki kaynak
            # birleşince net bölünmez) ve sınıflama kaçışlı ham adı görmez
            net_name = sexpr.kicad_unescape(str(net_name))
            net = board.get_or_create_net(net_name)
            for node in sexpr.find_all(net_node, "node"):
                ref = sexpr.value_of(node, "ref")
                pin_no = sexpr.value_of(node, "pin")
                if not ref or pin_no is None:
                    continue
                net.add(ref, pin_no)
                comp = board.get_or_create_component(ref)
                seen = seen_pins.setdefault(ref, {p.pin for p in comp.pins})
                if str(pin_no) not in seen:
                    seen.add(str(pin_no))
                    lib_ad, lib_tip = (lib_pinleri.get(lib_kaynak.get(ref), {})
                                       .get(str(pin_no), (None, None)))
                    if "no_connect" in str(sexpr.value_of(node, "pintype") or ""):
                        comp.extra.setdefault("nc_isaretli_pinler", []).append(str(pin_no))
                    comp.pins.append(Pin(
                        refdes=ref,
                        pin=str(pin_no),
                        name=(sexpr.kicad_unescape(str(sexpr.value_of(node, "pinfunction")))
                              if sexpr.value_of(node, "pinfunction") else lib_ad),
                        net=net_name,
                        pintype=(str(sexpr.value_of(node, "pintype") or lib_tip or "")
                                 .split("+", 1)[0] or None),
                    ))

    return board
