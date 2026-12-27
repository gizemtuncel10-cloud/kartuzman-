"""Genel netlist parser — çoklu format, FPGA/DSP kartları dahil.

Otomatik tanınan formatlar:

1) **Telesis / Allegro** (``$NETS`` bölümü) — Cadence Allegro'nun standart
   çıkışı; büyük FPGA/DSP kartları çoğunlukla bu formatta gelir::

       $PACKAGES
       BGA1156 ! XC7K325T ! U1
       $NETS
       DDR3_DQ0 ; U1.AB12 U2.E3 ,
        R45.1
       'VCC_1.0V' ; U1.A1 U1.A2 C10.1
       $END

2) **PADS-PCB / PADS-2000** (``*NET*`` / ``*SIGNAL*`` blokları)::

       *PART*
       U1 XC7K325T@BGA1156
       *NET*
       *SIGNAL* VCC_3V3
       U1.11 C3.1 R5.2

3) **Protel / Altium ASCII** (``[`` komponent, ``(`` net blokları)::

       (
       DDR3_CLK_P
       U1-AB12
       U2-E3
       )

4) **Eagle netlist export** (kolonlu: Net / Part / Pad)::

       Net      Part   Pad
       GND      C1     2
                C2     2

5) **Satır-başı net adı + pin listesi** (flat)::

       VCC_3V3   U1.11  C3.1  R5.2

Pin gösterimi ``REFDES.PIN`` veya ``REFDES-PIN``; BGA pinleri (``AB12``) ve
alt çizgili hiyerarşik refdes'ler (``FPGA_U1``) desteklenir.
"""
from __future__ import annotations

import re

from ..model import Board, Net, Pin

# strict: alt çizgisiz refdes (satır-başı modunda net adlarıyla karışmasın diye —
# 'VCC_3.3V' bir pin değil net adıdır). lenient: pin bağlamında (Telesis/PADS
# sinyal satırları) alt çizgili refdes de kabul ('FPGA_U1.AB12').
_PINREF_STRICT = re.compile(r"^([A-Za-z]+[A-Za-z0-9]*?)[.\-]([A-Za-z0-9]+)$")
_PINREF_LENIENT = re.compile(r"^([A-Za-z][A-Za-z0-9_]*?)[.\-]([A-Za-z0-9]+)$")

_EAGLE_HEADER = re.compile(r"^\s*Net\s+Part\s+Pad", re.I | re.M)
_PROTEL_NETBLOCK = re.compile(r"^\(\s*$[\r\n]+\s*\S+", re.M)
# Mentor BoardStation / keyin tarzı: "NET 'DDR_DQ0'" ya da "SIGNAL VCC" satırı,
# ardından pin satırları (U1-A12 R5-1;). En az 2 blok varsa bu format sayılır.
_MENTOR_NETLINE = re.compile(r"^\s*(?:NET|SIGNAL)\s+['\"]?[\w/+.$-]+['\"]?\s*;?\s*$",
                             re.I | re.M)


# refdes.pin: harf öneki + sayı, ayraç, sonra pin (sayı ya da A5/5A biçimi).
# Yalnız biçim TANIMA (looks_like) içindir; yakalama grubu yoktur. Adı
# _PINREF_STRICT'ten ayrı tutulmalı: aynı adla tanımlanınca ayrıştırıcının
# grup okuyan kalıbını eziyor, düz (flat) netlistte IndexError çıkıyordu.
_PINREF_DETECT = re.compile(
    r"\b[A-Za-z]{1,4}\d{1,4}[.\-][A-Za-z]?\d{1,3}[A-Za-z]?\b")
# JSON / Markdown / log gibi YAPILANDIRILMIŞ METİN imzaları — netlist değildir
_JSON_START = re.compile(r"^\s*[\[{]")
_MD_TABLE = re.compile(r"^\s*\|.*\|", re.M)
_MD_HEADING = re.compile(r"^\s*#{1,6}\s+\S", re.M)


def _looks_like_structured_text(text: str) -> bool:
    """Metin JSON/Markdown/rapor mu? (netlist olarak ayrıştırılmamalı)"""
    head = text[:2000]
    if _JSON_START.match(head):
        return True
    # JSON gövdesi: çok sayıda "anahtar": deseni
    if len(re.findall(r'"[A-Za-z_][A-Za-z0-9_]*"\s*:', head)) >= 5:
        return True
    if len(_MD_TABLE.findall(head)) >= 2 or len(_MD_HEADING.findall(head)) >= 2:
        return True
    return False


def looks_like(text: str) -> bool:
    if "(export" in text[:300]:
        return False  # KiCad
    if _KEYIN.search(text) and "\\" in text:
        return True     # Mentor Expedition/Xpedition keyin (.kyn)
    if len(_HKP.findall(text)) >= 2:
        return True     # Xpedition HKP netlist
    if _KYN_NETSATIR.search(text):
        return True     # NET 'AD' U1-1, C1-1;
    upper = text.upper()
    if "*SIGNAL*" in upper or "*NET*" in upper:
        return True
    if "$NETS" in upper:
        return True
    if _EAGLE_HEADER.search(text):
        return True
    if _PROTEL_NETBLOCK.search(text):
        return True
    if len(_MENTOR_NETLINE.findall(text)) >= 2:
        return True
    # Son kademe: "refdes.pin" görünümlü belirteç yoğunluğu. Kalıp SIKI olmalı —
    # gevşek olursa ('pull-up', 'RS-422', 'AD8034ARTZ-REEL7' gibi tireli her
    # kelime sayılırsa) kendi ürettiğimiz JSON/rapor/log dosyaları bile
    # "netlist" sanılır ve içerikleri net adı olarak okunur.
    if _looks_like_structured_text(text):
        return False
    tokens = _PINREF_DETECT.findall(text)
    return len(tokens) >= 4


def _pinref(token: str, lenient: bool = False):
    token = token.strip().rstrip(",;")
    m = (_PINREF_LENIENT if lenient else _PINREF_STRICT).match(token)
    if m:
        return m.group(1), m.group(2)
    return None


def _pasif_deger(v: str) -> bool:
    """'10k', '100nF', '4.7uH', '0R', '1%' gibi pasif değer mi?"""
    return bool(re.match(r"^\d+(?:[.,]\d+)?\s*[pnuµmkKMRrΩ]?(?:\d+)?\s*(?:F|H|R|Ω|ohm)?\b", v.strip()))


def _oznitelik(comp, ad: str, deger: str) -> None:
    """Netlist özniteliği (Value/MPN/DNP/...) → parça alanı."""
    from .kicad_sch import alan_yorumla
    if not deger:
        return
    a = ad.strip().lower()
    if a in ("value", "val", "değer", "deger"):
        comp.value = comp.value or deger
        return
    if a in ("footprint", "cell", "decal", "pcb decal"):
        comp.footprint = comp.footprint or deger
        return
    alan = alan_yorumla(ad, deger)
    if alan == "mpn":
        comp.manufacturer_pn = comp.manufacturer_pn or deger
    elif alan == "manufacturer":
        comp.manufacturer = comp.manufacturer or deger
    elif alan == "description":
        comp.description = comp.description or deger
    elif alan == "dnp":
        comp.populated = False
        comp.dnp_note = comp.dnp_note or f"netlist: {ad}={deger}"


_KEYIN = re.compile(r"^%(NET|PART|PAGE|PRIORITY)\b", re.I | re.M)
_HKP = re.compile(r"^\s*\.+(NETNAME|NET|PIN|COMP|REFDES)\s+\"", re.I | re.M)
_KYN_NETSATIR = re.compile(r"^[ \t]*NET[ \t]+['\"][^'\"\n]+['\"][ \t]+[A-Za-z]\w*[-.]\w+", re.I | re.M)


def parse(text: str, board_name: str = "board") -> Board:
    upper = text.upper()
    if _KEYIN.search(text) and "\\" in text:
        return _parse_keyin(text, board_name)
    if len(_HKP.findall(text)) >= 2:
        return _parse_hkp(text, board_name)
    if len(_KYN_NETSATIR.findall(text)) >= 1:
        return _parse_net_deyimi(text, board_name)
    if "$NETS" in upper:
        return _parse_telesis(text, board_name)
    if "*SIGNAL*" in upper or "*NET*" in upper:
        return _parse_pads(text, board_name)
    if _EAGLE_HEADER.search(text):
        return _parse_eagle(text, board_name)
    if _PROTEL_NETBLOCK.search(text):
        return _parse_protel(text, board_name)
    if len(_MENTOR_NETLINE.findall(text)) >= 2:
        return _parse_mentor_blocks(text, board_name)
    return _parse_flat(text, board_name)


# --------------------------------------------------------------- Mentor keyin / HKP
def _parse_keyin(text: str, board_name: str) -> Board:
    """Mentor Expedition/Xpedition keyin netlisti (.kyn)::

        %PART
        \\RES-10K\\ R1 R2
        %NET
        \\VCC_3V3\\ U1-2 R1-1
        *  C1-1
    """
    board = Board(name=board_name)
    b = _Builder(board)
    bolum, net, parca_no = None, None, None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "!", "//")):
            continue
        m = re.match(r"^%(\w+)", line)
        if m:
            bolum, net, parca_no = m.group(1).upper(), None, None
            continue
        govde = line
        if line.startswith("\\"):
            ad, _, govde = line[1:].partition("\\")
            if bolum == "NET":
                net = board.get_or_create_net(ad.strip())
            elif bolum == "PART":
                parca_no = ad.strip()
        elif line.startswith("*"):
            govde = line[1:]
        else:
            continue
        for t in re.split(r"[\s,;]+", govde):
            if not t:
                continue
            if bolum == "NET" and net is not None:
                pr = _pinref(t, lenient=True)
                if pr:
                    b.attach(net, pr[0], pr[1])
            elif bolum == "PART" and parca_no and re.match(r"^[A-Za-z][\w]*\d", t):
                c = board.get_or_create_component(t)
                c.part_number = c.part_number or parca_no
    return board


def _parse_hkp(text: str, board_name: str) -> Board:
    """Xpedition HKP netlist/parça dökümü (nokta sayısı = derinlik)::

        .COMP "U1"
          ..PART_NUMBER "AMS1117-3.3"
          ..PROPERTY "MPN" "AMS1117-3.3"
        .NETNAME "VCC_3V3"
          ..PIN "U1" "2"
    """
    board = Board(name=board_name)
    b = _Builder(board)
    net, comp = None, None
    for raw in text.splitlines():
        m = re.match(r'^\s*\.+([A-Z_]+)\s*(.*)$', raw, re.I)
        if not m:
            continue
        anahtar, kalan = m.group(1).upper(), m.group(2)
        degerler = re.findall(r'"((?:[^"\\]|\\.)*)"|(\S+)', kalan)
        degerler = [a or c for a, c in degerler]
        if anahtar in ("NETNAME", "NET") and degerler:
            net, comp = board.get_or_create_net(degerler[0]), None
        elif anahtar == "PIN" and net is not None and degerler:
            if len(degerler) >= 2:
                b.attach(net, degerler[0], degerler[1])
            else:
                pr = _pinref(degerler[0], lenient=True)
                if pr:
                    b.attach(net, pr[0], pr[1])
        elif anahtar in ("COMP", "REFDES") and degerler:
            comp, net = board.get_or_create_component(degerler[0]), None
        elif comp is not None and degerler:
            if anahtar in ("PART_NUMBER", "PARTNUMBER", "PART_NAME"):
                comp.part_number = comp.part_number or degerler[0]
            elif anahtar in ("CELL", "CELL_NAME", "FOOTPRINT"):
                comp.footprint = comp.footprint or degerler[0]
            elif anahtar in ("PROPERTY", "PROP", "ATTRIBUTE") and len(degerler) >= 2:
                _oznitelik(comp, degerler[0], degerler[1])
            elif anahtar == "VALUE":
                comp.value = comp.value or degerler[0]
    return board


def _parse_net_deyimi(text: str, board_name: str) -> Board:
    """Tek satırlık NET deyimleri ve PART satırları::

        PART AMS1117-3.3 U1;
        NET 'VCC_3V3' U1-2, R1-1;
    """
    board = Board(name=board_name)
    b = _Builder(board)
    birlesik = re.sub(r",\s*\n", ", ", text)
    for raw in birlesik.splitlines():
        line = raw.strip().rstrip(";")
        m = re.match(r"^NET\s+['\"]([^'\"]+)['\"]\s*(.*)$", line, re.I)
        if m:
            net = board.get_or_create_net(m.group(1))
            for t in re.split(r"[\s,]+", m.group(2)):
                pr = _pinref(t, lenient=True) if t else None
                if pr:
                    b.attach(net, pr[0], pr[1])
            continue
        m = re.match(r"^PART\s+(\S+)\s+(.+)$", line, re.I)
        if m:
            for ref in re.split(r"[\s,]+", m.group(2)):
                if ref:
                    c = board.get_or_create_component(ref)
                    c.part_number = c.part_number or _unquote(m.group(1))
    return board


# --------------------------------------------------------------- Mentor blokları
def _parse_mentor_blocks(text: str, board_name: str) -> Board:
    """Mentor BoardStation / keyin / wirelist tarzı::

        NET 'DDR_DQ0'
         U1-A12 R5-1;
        SIGNAL VCC_3V3
         U1-B1
         C10-1;

    'NET <isim>' veya 'SIGNAL <isim>' satırı yeni net başlatır; takip eden
    satırlardaki tüm REF-PIN / REF.PIN belirteçleri o nete bağlanır.
    ';' yalnızca sonlandırıcıdır, atlanır.
    """
    board = Board(name=board_name)
    b = _Builder(board)
    current_net: Net | None = None
    for raw in text.splitlines():
        line = raw.strip().rstrip(";").strip()
        if not line or line.startswith(("#", "//", "*", "$")):
            continue
        m = re.match(r"^(?:NET|SIGNAL)\s+(['\"]?)([\w/+.$-]+)\1\s*$", line, re.I)
        if m:
            current_net = board.get_or_create_net(m.group(2))
            continue
        if current_net is None:
            continue
        for t in line.split():
            pr = _pinref(t, lenient=True)
            if pr:
                b.attach(current_net, pr[0], pr[1])
    return board


# --------------------------------------------------------------- ortak
class _Builder:
    """Pin/net eklemeyi tekilleştirir; büyük kartlarda O(1) tekrarlama kontrolü."""

    def __init__(self, board: Board):
        self.board = board
        self._comp_pins: dict[str, set[str]] = {}

    def attach(self, net: Net, refdes: str, pin: str) -> None:
        net.add(refdes, pin)
        comp = self.board.get_or_create_component(refdes)
        seen = self._comp_pins.setdefault(refdes, {p.pin for p in comp.pins})
        if pin not in seen:
            seen.add(pin)
            comp.pins.append(Pin(refdes=refdes, pin=pin, net=net.name))


def _unquote(name: str) -> str:
    name = name.strip()
    if len(name) >= 2 and name[0] == name[-1] and name[0] in "'\"":
        name = name[1:-1].strip()
    return name


# --------------------------------------------------------------- Telesis
def _parse_telesis(text: str, board_name: str) -> Board:
    board = Board(name=board_name)
    b = _Builder(board)
    section = None
    current_net: Net | None = None
    expecting_pins = False  # önceki satır ',' ile bitti → devam satırı

    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "//", ";")):
            continue
        u = line.upper()
        if u.startswith("$"):
            word = u[1:].split()[0] if len(u) > 1 else ""
            section = word
            current_net = None
            expecting_pins = False
            continue

        if section == "PACKAGES":
            # <paket> ! <parça> ! <refdes> [refdes...]
            parts = [p.strip() for p in line.split("!")]
            if len(parts) >= 3:
                pkg, part = parts[0], parts[1]
                for ref in parts[2].split():
                    comp = board.get_or_create_component(ref)
                    comp.part_number = comp.part_number or _unquote(part) or None
                    comp.footprint = comp.footprint or _unquote(pkg) or None
            continue

        if section != "NETS":
            continue

        cont = line.rstrip().endswith(",")
        body = line.rstrip().rstrip(",").strip()

        if not expecting_pins or ";" in body:
            # yeni net tanımı: NETADI ; pin pin pin
            if ";" in body:
                name_part, pin_part = body.split(";", 1)
            else:
                # ';' yoksa: ilk token net adı, kalanı pinler
                bits = body.split(None, 1)
                name_part = bits[0]
                pin_part = bits[1] if len(bits) > 1 else ""
            net_name = _unquote(name_part)
            if not net_name:
                continue
            current_net = board.get_or_create_net(net_name)
            tokens = pin_part.split()
        else:
            tokens = body.split()

        if current_net is not None:
            for t in tokens:
                pr = _pinref(t, lenient=True)
                if pr:
                    b.attach(current_net, pr[0], pr[1])
        expecting_pins = cont

    return board


# --------------------------------------------------------------- PADS
def _parse_pads(text: str, board_name: str) -> Board:
    board = Board(name=board_name)
    b = _Builder(board)
    section = None          # PART / NET / ...
    current_net: Net | None = None
    son_parca = None
    oz_blok, oz_hedef = False, None

    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "//", ";")):
            continue
        u = line.upper()
        if u.startswith("*SIGNAL*"):
            rest = line.split(None, 1)
            current_net = None
            if len(rest) > 1 and rest[1].strip():
                # '*SIGNAL* VCC_3V3 10 0': adın ardından iz genişliği/renk gelebilir
                govde = rest[1].strip()
                ad = govde[1:].split(govde[0], 1)[0] if govde[0] in "'\"" else govde.split()[0]
                current_net = board.get_or_create_net(ad)
            continue
        if u.startswith("*") and u.rstrip().endswith("*"):
            section = u.strip("* \t")
            current_net = None
            continue

        if section == "PART":
            # REFDES PARTNAME@FOOTPRINT [X Y ROT ...]; altındaki '"Ad" değer'
            # satırları SON parçanın öznitelikleridir (sahte parça değil)
            if line.startswith('"') and son_parca is not None:
                m = re.match(r'"([^"]+)"\s*(.*)$', line)
                if m:
                    _oznitelik(son_parca, m.group(1), _unquote(m.group(2).strip()))
                continue
            bits = line.split()
            if len(bits) >= 2 and re.match(r"^[A-Za-z][A-Za-z0-9_]*\d[A-Za-z0-9_]*$", bits[0]):
                comp = board.get_or_create_component(bits[0])
                son_parca = comp
                pn = bits[1].split("@", 1)
                comp.part_number = comp.part_number or pn[0]
                if len(pn) > 1:
                    comp.footprint = comp.footprint or pn[1]
            continue

        if section == "MISC":
            # PADS ASCII spesifikasyonu (Ppcb_ASCII, *MISC* → ATTRIBUTE VALUES):
            # nesne başlığı (PART <ref>, NET <ad>, PARTTYPE …) ve { } içinde
            # 'ad değer' satırları. Ad boşluk içeriyorsa tırnaklıdır; değer
            # boşluk içerse de tırnaksızdır.
            if u == "ATTRIBUTE VALUES":
                oz_blok = True
                continue
            if not oz_blok or line in ("{", "}"):
                continue
            m = re.match(r'^(PCB DEFAULT|PARTTYPE|DECAL|PART|NETCLASS|NET|PIN)\b\s*(\S*)$', line, re.I)
            if m and (m.group(1).upper() != "PART" or m.group(2)):
                oz_hedef = (board.components.get(m.group(2))
                            if m.group(1).upper() == "PART" else None)
                continue
            if oz_hedef is not None:
                m = re.match(r'^"([^"]+)"\s*(.*)$', line) or re.match(r"^(\S+)\s*(.*)$", line)
                if m:
                    _oznitelik(oz_hedef, m.group(1), m.group(2).strip())
            continue

        if current_net is not None:
            for t in line.split():
                pr = _pinref(t, lenient=True)
                if pr:
                    b.attach(current_net, pr[0], pr[1])

    return board


# --------------------------------------------------------------- Protel/Altium
def _parse_protel(text: str, board_name: str) -> Board:
    board = Board(name=board_name)
    b = _Builder(board)
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if line == "[":
            # komponent bloğu: designator / footprint / comment
            block = []
            i += 1
            while i < len(lines) and lines[i].strip() != "]":
                block.append(lines[i].strip())
                i += 1
            # Protel 2.0 KONUMSALDIR: designator / footprint / comment / boş...
            # Boş satırlar silinirse boş footprint'te comment footprint'e kayar.
            while block and not block[0]:
                block.pop(0)
            if block:
                comp = board.get_or_create_component(block[0])
                if len(block) > 1 and block[1]:
                    comp.footprint = comp.footprint or block[1]
                if len(block) > 2 and block[2]:
                    # Comment Altium'da çoğunlukla DEĞERDİR (10k, 100nF); entegrede parça adı
                    comp.value = comp.value or block[2]
                    if not _pasif_deger(block[2]):
                        comp.part_number = comp.part_number or block[2]
        elif line == "(":
            block = []
            i += 1
            while i < len(lines) and lines[i].strip() != ")":
                block.append(lines[i].strip())
                i += 1
            block = [x for x in block if x]
            if block:
                net = board.get_or_create_net(_unquote(block[0]))
                for tok in block[1:]:
                    for t in tok.split():
                        pr = _pinref(t, lenient=True)
                        if pr:
                            b.attach(net, pr[0], pr[1])
        i += 1
    return board


# --------------------------------------------------------------- Eagle
def _parse_eagle(text: str, board_name: str) -> Board:
    board = Board(name=board_name)
    b = _Builder(board)
    in_table = False
    current_net: Net | None = None

    for raw in text.splitlines():
        if _EAGLE_HEADER.match(raw):
            in_table = True
            continue
        if not in_table:
            continue
        if not raw.strip():
            current_net = None
            continue
        leading_ws = raw[: len(raw) - len(raw.lstrip())]
        tokens = raw.split()
        if not leading_ws:
            # yeni net satırı: NET PART PAD ...
            if len(tokens) >= 3:
                current_net = board.get_or_create_net(tokens[0])
                b.attach(current_net, tokens[1], tokens[2])
            elif len(tokens) == 1:
                current_net = board.get_or_create_net(tokens[0])
        else:
            # devam satırı: PART PAD ...
            if current_net is not None and len(tokens) >= 2:
                b.attach(current_net, tokens[0], tokens[1])

    return board


# --------------------------------------------------------------- flat
def _parse_flat(text: str, board_name: str) -> Board:
    board = Board(name=board_name)
    b = _Builder(board)
    auto_idx = 0

    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "//", ";")):
            continue
        tokens = line.split()
        # ilk token strict (net adı 'VCC_3.3V' pin sanılmasın), kalanı lenient
        first = _pinref(tokens[0], lenient=False)
        rest = [_pinref(t, lenient=True) for t in tokens[1:]]
        rest_valid = [pr for pr in rest if pr]

        if first is None:
            if not rest_valid:
                continue
            net_name = _unquote(tokens[0])
            pins = rest_valid
        else:
            pins = [first] + rest_valid
            if not pins:
                continue
            auto_idx += 1
            net_name = f"N${auto_idx}"
        net = board.get_or_create_net(net_name)
        for refdes, pin in pins:
            b.attach(net, refdes, pin)

    return board
