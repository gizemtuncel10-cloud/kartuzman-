"""KiCad PCB dosyası (.kicad_pcb) parser'ı.

Açık kaynak projeler genelde netlist (.net) yerine yalnız ``.kicad_pcb``
yayınlar — bu dosya da S-expression'dır ve **tam bağlantıyı taşır**:

- üst düzeyde tüm net tanımları: ``(net 42 "DDR_DQ0")`` (kaçırma yok; pad'e
  bağlı olmayan netler bile burada listelidir),
- her footprint içinde pad→net eşlemesi:
  ``(pad "A12" smd rect ... (net 42 "DDR_DQ0"))``.

Desteklenen sürümler: KiCad 5 (``module``/atom referans) → KiCad 7
(``footprint``/``fp_text``) → KiCad 8+ (``property "Reference"``) →
KiCad 10 (numarasız ``(net "GND")``; üst düzey net tablosu YOK).

KiCad 6+ pad'leri şematik sembolünden gelen **pin adını ve elektriksel tipini**
de taşır: ``(pinfunction "VDD") (pintype "power_in")``. Netlist dosyası
olmadan simülasyonun (LTspice üreteci) entegre pinlerini tanıyabilmesinin
tek yolu budur — okunmazsa her pin adsız/tipsiz kalır.
"""
from __future__ import annotations


from ..model import Board, Pin
from . import sexpr

# KiCad ad kaçışları (``{slash}`` …) netlist ayrıştırıcısıyla ORTAK çözülür:
# iki kaynak birleştirilince aynı net aynı adı taşımalı
_unescape = sexpr.kicad_unescape


def _pad_pintype(pad) -> str | None:
    """``input+no_connect`` → ``input``: ek, sembolde NC işaretini bildirir."""
    raw = sexpr.value_of(pad, "pintype")
    if not raw:
        return None
    return str(raw).split("+", 1)[0].strip() or None


def _pad_names(fp) -> dict[str, str]:
    """``{pad: pin adı}`` — pad'lerin ``pinfunction`` alanından.

    KiCad bazı sembollerde (eski kütüphaneden dönüştürülenler) adı
    ``<ad>_<pad>`` diye yazar: ``VI_1``, ``VO_3``, ``C_1``, ``GND_7``. Ek adın
    parçası değildir; bırakılırsa ``VI``/``VO`` regülatör uçları ve
    ``C``/``B``/``E`` transistör bacakları tanınmaz — 7805'in ürettiği ray
    gerilimsiz kalır, simülasyonda devre hiç beslenmez.

    Ek YALNIZ footprint'teki adlı pad'lerin (en az iki) HEPSİ bu kalıptaysa
    soyulur; tek başına duran ``IN_1`` gibi gerçek bir ad korunur. Soyulunca
    ad pad numarasının kendisine iniyorsa (``1_1``) sembolde pin adı yoktur.
    """
    raw: dict[str, str] = {}
    for pad in sexpr.find_all(fp, "pad"):
        if len(pad) < 2 or not str(pad[1]):
            continue
        func = sexpr.value_of(pad, "pinfunction")
        if func:
            raw.setdefault(str(pad[1]), _unescape(str(func)))
    suffixed = len(raw) >= 2 and all(
        name.endswith(f"_{pad}") and len(name) > len(pad) + 1
        for pad, name in raw.items())
    if not suffixed:
        return raw
    out: dict[str, str] = {}
    for pad, name in raw.items():
        base = name[:-(len(pad) + 1)]
        if base != pad:
            out[pad] = base
    return out


def looks_like(text: str) -> bool:
    return text.lstrip()[:24].startswith("(kicad_pcb")


def _fp_ref_value(fp) -> tuple[str | None, str | None, str | None]:
    """Footprint düğümünden (refdes, value, sheetname) çıkar — sürüm toleranslı."""
    ref = val = sheet = None
    for child in fp:
        if not isinstance(child, list) or not child:
            continue
        key = child[0]
        if key == "fp_text" and len(child) >= 3:        # KiCad 5-7
            if child[1] == "reference":
                ref = ref or str(child[2])
            elif child[1] == "value":
                val = val or str(child[2])
        elif key == "property" and len(child) >= 3:     # KiCad 8+
            if child[1] == "Reference":
                ref = ref or str(child[2])
            elif child[1] == "Value":
                val = val or str(child[2])
            elif child[1] == "Sheetname":
                sheet = sheet or str(child[2])
        elif key == "sheetname" and len(child) >= 2:    # bazı v7 çıkışları
            sheet = sheet or str(child[1])
    return ref, val, sheet


def parse(text: str, board_name: str = "board") -> Board:
    root = sexpr.parse(text)
    board = Board(name=board_name)

    # --- 1) üst düzey net tablosu: id → isim (TÜM netler, eksiksiz) ---
    net_by_id: dict[str, str] = {}
    for node in sexpr.find_all(root, "net"):
        if len(node) >= 3:
            nid, nname = str(node[1]), _unescape(str(node[2]))
            if nname:  # id 0 / isimsiz net atlanır
                net_by_id[nid] = nname
                board.get_or_create_net(nname)

    # --- 2) footprint'ler (v5: module) ---
    footprints = sexpr.find_all(root, "footprint") + sexpr.find_all(root, "module")
    seen_pins: dict[str, set[str]] = {}
    for fp in footprints:
        ref, val, sheet = _fp_ref_value(fp)
        if not ref or ref.startswith("REF*"):
            continue
        comp = board.get_or_create_component(ref)
        if len(fp) >= 2 and isinstance(fp[1], str):
            comp.footprint = comp.footprint or fp[1]
        comp.value = comp.value or val
        comp.sheet = comp.sheet or sheet
        # KiCad 7+: (attr smd dnp) / (attr through_hole exclude_from_bom dnp)
        attr = sexpr.find(fp, "attr")
        if attr and any(str(x) == "dnp" for x in attr[1:]):
            comp.populated = False
            comp.dnp_note = comp.dnp_note or "PCB: dnp özniteliği"
        # değer alanı çoğu projede parça numarasıdır (özellikle IC'lerde)
        if val and not comp.part_number and any(c.isdigit() for c in val) and len(val) > 4:
            comp.part_number = val

        seen = seen_pins.setdefault(ref, {p.pin for p in comp.pins})
        names = _pad_names(fp)
        for pad in sexpr.find_all(fp, "pad"):
            if len(pad) < 2:
                continue
            pad_name = str(pad[1])
            if not pad_name:          # np_thru_hole / mekanik delik
                continue
            net_node = sexpr.find(pad, "net")
            if not net_node or len(net_node) < 2:
                continue
            if len(net_node) >= 3:                 # KiCad 5-9: (net 3 "GND")
                nname = str(net_node[2])
            else:
                # KiCad 10: (net "GND") — numara yok, tek değer adın kendisi.
                # Eski dosyalardaki (net 3) biçimi tablodan çözülür.
                tok = str(net_node[1])
                nname = net_by_id.get(tok, tok)
            nname = _unescape(nname)
            if not nname:
                continue
            net = board.get_or_create_net(nname)
            net.add(ref, pad_name)
            if pad_name not in seen:   # aynı isimli çoklu pad (thermal) bir kez
                seen.add(pad_name)
                if "no_connect" in str(sexpr.value_of(pad, "pintype") or ""):
                    comp.extra.setdefault("nc_isaretli_pinler", []).append(pad_name)
                comp.pins.append(Pin(refdes=ref, pin=pad_name, net=nname,
                                     name=names.get(pad_name),
                                     pintype=_pad_pintype(pad)))

    if not board.components:
        board.warnings.append("kicad_pcb: footprint bulunamadı")
    return board
