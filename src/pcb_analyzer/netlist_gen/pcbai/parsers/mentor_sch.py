"""Mentor DxDesigner / Xpedition sayfa dosyaları (ViewDraw ASCII).

Bir proje şematiği sayfa başına bir dosyadan oluşur: ``sheet1``, ``sheet2`` …
ya da ``.1``, ``.2`` uzantılı dosyalar (çoğunlukla ``sch/`` klasörü altında).
Dosyalar düz metindir ve her satır bir **harf koduyla** başlar::

    V 50                                   sürüm
    I 3 lib\\res 1 1200 800 0 0 …          komponent örneği (instance)
    A 1220 810 … REFDES=R17                örneğe ait öznitelik
    A 1220 780 … VALUE=10K
    N 1200 800 1600 800                    tel parçası
    S 1400 820 … VCC_3V3                   tel üzerindeki net adı
    P 1200 800 …                           pin (sürüme göre bulunur)

**Öznitelikler ANAHTAR=DEĞER** biçimindedir ve bir önceki ``I`` (örnek) ya da
``N``/``L`` (net) bağlamına aittir. Okuyucu bilinçli olarak toleranslıdır:
tanımadığı harf kodlarını atlar, bilinen alanları toplar.

**Sınır**: ViewDraw sayfa dosyası pin koordinatlarını çoğu sürümde SEMBOL
KİTAPLIĞINDA tutar; kitaplık verilmediğinde pin↔tel eşleşmesi kurulamaz. Bu
durumda parça listesi, değerler ve net adları çıkarılır, bağlantı çıkarılmaz
ve bu durum uyarı olarak bildirilir — sessizce yanlış bağlantı üretilmez.
"""
from __future__ import annotations

import os
import re

from ..model import Board, Pin

# "A" satırının sonundaki ANAHTAR=DEĞER (tırnaklı da olabilir)
_ATTR = re.compile(r'([A-Za-z_][\w .#-]*)\s*=\s*"?([^"]*)"?\s*$')
_NUM = re.compile(r"-?\d+")
_PIN_NO = re.compile(r"(?:^|\s)#=(\S+)\s*$")       # "A x y … #=12" fiziksel pin no

# sayfa dosyası imzası: harf koduyla başlayan satır yoğunluğu
_CODE_LINE = re.compile(r"^\s*[A-Za-z]\|?\s+\S", re.M)

# pin/etiket noktasının tele değme toleransı (ViewDraw birimi)
_TOUCH = 40.0

# öznitelik adı → model alanı
_ATTR_MAP = {
    "refdes": "_refdes",
    "ref des": "_refdes",
    "value": "value",
    "deger": "value",
    "partname": "part_number",
    "part name": "part_number",
    "part number": "part_number",
    "parca no": "part_number",
    "device": "part_number",
    "mfg part": "manufacturer_pn",
    "mfg part number": "manufacturer_pn",
    "manufacturer part number": "manufacturer_pn",
    "mpn": "manufacturer_pn",
    "uretici parca no": "manufacturer_pn",
    "manufacturer": "manufacturer",
    "mfg": "manufacturer",
    "uretici": "manufacturer",
    "uretici firma": "manufacturer",
    "description": "description",
    "tanim": "description",
    "pkg type": "footprint",
    "pkg_type": "footprint",
    "footprint": "footprint",
    "geometry": "footprint",
}
_DNP_ATTRS = {"dnp", "dni", "populate", "populated", "fitted", "nofit",
              "durum", "dizgi", "dizili", "montaj", "assembly", "no_load",
              "noload", "no load", "do not populate"}
_NET_ATTRS = {"net", "netname", "net name", "signal", "signame"}

_SHEET_NAME = re.compile(r"^(?:sheet|sh|page|pg)?[._-]?(\d{1,3})$", re.I)

# Mentor Design Architect (Falcon) düzeni: bir şematik KLASÖRDÜR ve sayfa
# verisi sürümlenmiş dosyalarda durur —
#     sheet1.ssht_69   sheet1.ssht_70    ← sayfa verisi (bağlantı)
#     sheet1.sgfx_69   sheet1.sgfx_70    ← yalnız ÇİZİM (okunmaz)
# Sondaki sayı SÜRÜM numarasıdır; en büyüğü günceldir. İkisi birden okunursa
# aynı sayfa iki kez sayılır, parça/net sayısı ikiye katlanır.
_DA_SHEET = re.compile(r"^(?P<ad>.+)\.ssht_(?P<surum>\d+)$", re.I)
_DA_GRAFIK = re.compile(r"\.(?:sgfx|pgfx)_\d+$", re.I)


def da_sheet_version(filename: str) -> tuple[str, int] | None:
    """Design Architect sayfa dosyası mı? ``(sayfa adı, sürüm)`` ya da None."""
    m = _DA_SHEET.match(os.path.basename(filename))
    return (m.group("ad"), int(m.group("surum"))) if m else None


def is_graphics(filename: str) -> bool:
    """Yalnız çizim taşıyan dosya mı? (``.sgfx_70``) — bağlantı içermez."""
    return bool(_DA_GRAFIK.search(os.path.basename(filename)))


def looks_like(filename: str) -> bool:
    """Dosya adı Mentor şematik sayfası mı?

    Üç düzen tanınır: ViewDraw sayfa numarası (``kart.1``), sayfa adı
    (``sheet3``) ve Design Architect sürümlü sayfası (``sheet2.ssht_171``).
    """
    base = os.path.basename(filename)
    stem, ext = os.path.splitext(base)
    if is_graphics(base):                 # çizim dosyası — sayfa değil
        return False
    if da_sheet_version(base):            # sheet2.ssht_171
        return True
    if ext[1:].isdigit():                 # kart.1 · kart.12
        return True
    return bool(_SHEET_NAME.match(base))


def is_viewdraw(data: bytes) -> bool:
    """İçerik ViewDraw sayfa dosyası mı?"""
    head = data[:8000].decode("latin-1", "replace")
    if not head.lstrip().upper().startswith(("V ", "V\t")):
        # sürüm satırı olmayabilir; harf kodu yoğunluğuna bakılır
        return len(_CODE_LINE.findall(head)) >= 10 and " I " not in head[:2]
    return True


def _coords(line: str, count: int = 2) -> list[int]:
    return [int(n) for n in _NUM.findall(line)[:count]]


def _iki_tamsayi(body: str) -> bool:
    """Gövde TAM OLARAK iki tam sayı mı? ("S 1 2" = net parçası)

    Aynı ``S`` harfi hem net parçasını hem de net adı etiketini taşır; ayrımı
    biçim yapar: parça iki indeks, etiket koordinat + metindir.
    """
    parts = body.split()
    return len(parts) == 2 and all(p.lstrip("-").isdigit() for p in parts)


class _Sheet:
    def __init__(self, name: str):
        self.name = name
        self.instances: list[dict] = []
        self.wires: list[list[tuple]] = []
        self.labels: list[tuple] = []
        self.pin_points: list[tuple] = []      # (refdes, pin, nokta)
        # --- AÇIK bağlantı (ViewDraw'ın kendi mekanizması) ---
        # ``C <net_id> <düğüm> <pin> …`` satırı pini nete DOĞRUDAN bağlar;
        # koordinat eşleştirmesine gerek kalmaz. Geometri yalnız yedek yoldur.
        self.conns: list[tuple] = []           # (instance, pin, net_id)
        self.net_names: dict[str, str] = {}    # net_id → ad (A/L/S kaydından)
        self.stats = {"sayfa": name, "satır": 0, "parça": 0, "tel": 0,
                      "etiket": 0}


_PINTYPE = {"IN": "input", "OUT": "output", "BI": "bidirectional", "TRI": "tri_state",
            "OCL": "open_collector", "OEM": "open_emitter", "POWER": "power_in",
            "GROUND": "power_in", "ANALOG": "passive"}


def sembol_mu(data: bytes) -> bool:
    """ViewDraw SEMBOL dosyası (``sym/ad.1``) mı? Pin (P) kaydı vardır ama
    örnek (I) ve net (N) kaydı yoktur."""
    kodlar = {ln[:2] for ln in data.decode("latin-1", "replace").splitlines()}
    return "P " in kodlar and "I " not in kodlar and "N " not in kodlar


def parse_symbol(data: bytes) -> dict[str, dict]:
    """Sembol pinleri: ``P <nesne no> …`` → {num, name, type}.

    Viewdraw ASCII Database Structure: P kaydının ilk alanı İÇ pin (nesne)
    numarasıdır; fiziksel numara ardından gelen ``A … #=<no>``, pin adı
    ``L … <ad>``, elektriksel tip ``A … PINTYPE=<tip>`` kaydındadır."""
    pinler: dict[str, dict] = {}
    son: dict | None = None
    for raw in data.decode("latin-1", "replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("|"):
            continue
        kod, govde = line[0], line[1:].strip()
        if kod == "P":
            parca = govde.split()
            son = pinler.setdefault(parca[0], {}) if parca else None
        elif son is None:
            continue
        elif kod == "L":
            parca = govde.split(None, 8)
            if len(parca) == 9:
                son.setdefault("name", parca[8].strip())
        elif kod == "A":
            m = _ATTR.search(govde)
            pn = _PIN_NO.search(govde)
            if pn:
                son["num"] = pn.group(1)
            elif m:
                k, v = m.group(1).strip().split()[-1], m.group(2).strip()
                if k.upper() == "PINTYPE":
                    son["type"] = _PINTYPE.get(v.upper())
        elif kod in ("I", "N", "U", "T", "E"):
            son = None
    return pinler


def parse_sheet(data: bytes, sheet_name: str) -> _Sheet:
    """Tek ViewDraw sayfasını okur."""
    sheet = _Sheet(sheet_name)
    text = data.decode("latin-1", "replace")
    current: dict | None = None          # açık instance
    net_ctx: tuple | None = None         # son tel parçasının bir ucu
    last_pin: dict | None = None
    net_id: str | None = None            # açık net (ViewDraw "N <id>" ağzı)
    junctions: list = []                 # o netin J düğümleri (1 tabanlı)
    son_bag: list | None = None          # son C kaydı (ardından "A #=n" gelebilir)

    for raw in text.splitlines():
        sheet.stats["satır"] += 1
        line = raw.strip()
        if not line:
            continue
        code = line[0].upper()
        body = line[1:].lstrip("| \t")

        if code == "I":                                   # komponent örneği
            nums = _NUM.findall(body)
            xy = (int(nums[-5]), int(nums[-4])) if len(nums) >= 5 else (0, 0)
            # I <id> [Kütüphane:]sembol <sürüm> x y yön ölçek → dosya sembol.sürüm
            t = body.split()
            sem = f"{t[1].split(':')[-1]}.{t[2]}".lower() if len(t) >= 3 else None
            current = {"attrs": {}, "xy": xy, "pins": {}, "sheet": sheet_name, "sym": sem}
            sheet.instances.append(current)
            net_ctx = None
            last_pin = None
            son_bag = None
        elif code == "N":                                 # net
            nums = _coords(body, 4)
            if len(nums) >= 4:
                # eski/sade ağız: "N x1 y1 x2 y2" tek tel parçası
                sheet.wires.append([(nums[0], nums[1]), (nums[2], nums[3])])
                net_ctx = (nums[0], nums[1])
                net_id = None
            else:
                # ViewDraw'ın kendi ağzı: "N <net_id>", geometrisi ardından
                # gelen J (düğüm) ve S (parça) satırlarındadır
                net_id = body.split()[0] if body.split() else None
                junctions = []
                net_ctx = None
            current = None
            last_pin = None
            son_bag = None
        elif code == "J" and net_id is not None:          # net düğüm noktası
            nums = _coords(body, 2)
            if len(nums) >= 2:
                junctions.append((nums[0], nums[1]))
                net_ctx = (nums[0], nums[1])
        elif code == "C" and current is not None:         # pin → net (AÇIK)
            parts = body.split()
            if len(parts) >= 3:
                # C <net> <düğüm> <PinObject#>: üçüncü alan sembolün P nesne
                # numarasıdır, FİZİKSEL pin numarası değil. Fiziksel numara
                # ardından gelen "A #=n" kaydında ya da sembol dosyasındadır.
                son_bag = [current, parts[2], parts[0], None]
                sheet.conns.append(son_bag)
        elif code == "X":                                 # bağlantısız pin
            son_bag = None
        elif code == "P":                                 # pin (varsa)
            nums = _coords(body, 2)
            last_pin = {"xy": tuple(nums) if len(nums) >= 2 else None,
                        "num": None}
            if current is not None and last_pin["xy"]:
                current["pins"][id(last_pin)] = last_pin
        elif code == "S" and net_id is not None and _iki_tamsayi(body):
            # "S <düğüm_a> <düğüm_b>" — J listesindeki 1 tabanlı indeksler
            a, b = (int(n) for n in body.split()[:2])
            if 1 <= a <= len(junctions) and 1 <= b <= len(junctions):
                sheet.wires.append([junctions[a - 1], junctions[b - 1]])
        elif code in ("S", "L"):                          # net adı / etiket
            nums = _coords(body, 2)
            label = body.split()[-1].strip('"') if body.split() else ""
            if label and not label.lstrip("-").isdigit() and len(nums) >= 2:
                sheet.labels.append(((nums[0], nums[1]), label))
                net_ctx = (nums[0], nums[1])
                if net_id is not None:
                    sheet.net_names.setdefault(net_id, label)
        elif code in ("A", "U"):                          # öznitelik
            pn = _PIN_NO.search(body)
            if pn and son_bag is not None:
                son_bag[3] = pn.group(1)
                continue
            m = _ATTR.search(body)
            if not m:
                # NET ADI: açık bir netin içindeki "A … VCC_3V3" satırı
                # ANAHTAR=DEĞER değil, DÜZ ADdır. Bunu atlamak netleri
                # N$5 gibi otomatik adlarla bırakıyordu.
                parts = body.split()
                if net_id is not None and parts:
                    ad = parts[-1].strip('"')
                    if ad and not ad.lstrip("-").isdigit():
                        sheet.net_names.setdefault(net_id, ad)
                        nums = _coords(body, 2)
                        if len(nums) >= 2:
                            sheet.labels.append(((nums[0], nums[1]), ad))
                continue
            name, value = m.group(1).strip(), m.group(2).strip()
            key = _norm_attr(name)
            nums = _coords(body, 2)
            if last_pin is not None and key in ("pin", "pinnumber", "pin number",
                                                "pin_number"):
                last_pin["num"] = value
            elif current is not None:
                current["attrs"][name] = value
            elif key in _NET_ATTRS and value:
                point = (nums[0], nums[1]) if len(nums) >= 2 else net_ctx
                if point:
                    sheet.labels.append((point, value))
                if net_id is not None:
                    sheet.net_names.setdefault(net_id, value)

    # pin koordinatı + numarası olan örneklerde pin→nokta bağı kurulur
    for inst in sheet.instances:
        refdes = _refdes_of(inst)
        if not refdes:
            continue
        for pin in inst["pins"].values():
            if pin.get("num") and pin.get("xy"):
                sheet.pin_points.append((refdes, str(pin["num"]), pin["xy"]))

    sheet.stats["parça"] = len(sheet.instances)
    sheet.stats["tel"] = len(sheet.wires)
    sheet.stats["etiket"] = len(sheet.labels)
    return sheet


def _norm_attr(name: str) -> str:
    from .bom import _norm
    return _norm(name)


def _refdes_of(inst: dict) -> str | None:
    for name, value in inst["attrs"].items():
        if _norm_attr(name) in ("refdes", "ref des") and value.strip():
            return value.strip()
    return None


def build_board(sheets: list[_Sheet], board_name: str = "schematic",
                semboller: dict[str, dict] | None = None
                ) -> tuple[Board, list[str]]:
    """Sayfalardan Board kurar. Dönüş: (board, uyarılar)."""
    from .altium_sch import _Union, _Wires
    from .bom import attr_populated

    board = Board(name=board_name)
    warnings: list[str] = []

    for sheet in sheets:
        for inst in sheet.instances:
            refdes = _refdes_of(inst)
            if not refdes:
                continue
            comp = board.get_or_create_component(refdes)
            comp.sheet = comp.sheet or sheet.name
            for name, value in inst["attrs"].items():
                key = _norm_attr(name)
                field = _ATTR_MAP.get(key)
                if field and field != "_refdes" and value \
                        and not getattr(comp, field, None):
                    setattr(comp, field, value)
                if key in _DNP_ATTRS:
                    state = attr_populated(name, value)
                    if state is False and comp.populated:
                        comp.populated = False
                        comp.dnp_note = comp.dnp_note or \
                            f"şematik özniteliği {name}={value}"

    # --- 1. YOL: AÇIK bağlantı (ViewDraw'ın "C" kaydı) ---
    # ViewDraw sayfası pini nete koordinatla değil, net kimliğiyle bağlar:
    # ``C <net_id> <düğüm> <pin>``. Bu varken geometrik eşleştirmeye hiç gerek
    # yoktur ve sonuç YAKLAŞIK değil KESİNDİR.
    acik = 0
    semboller = semboller or {}
    cozulmeyen: set[str] = set()
    for sheet in sheets:
        for inst, nesne, net_id, fiziksel in sheet.conns:
            refdes = _refdes_of(inst)
            if not refdes or not nesne:
                continue
            sp = semboller.get(inst.get("sym") or "", {}).get(str(nesne), {})
            pin_no = fiziksel or sp.get("num")
            if not pin_no:
                pin_no = nesne
                cozulmeyen.add(inst.get("sym") or "?")
            ad = sheet.net_names.get(net_id) or f"N${net_id}"
            comp = board.get_or_create_component(refdes)
            if not any(p.pin == str(pin_no) for p in comp.pins):
                comp.pins.append(Pin(refdes=refdes, pin=str(pin_no), net=ad,
                                     name=sp.get("name"), pintype=sp.get("type")))
            else:
                for p in comp.pins:
                    if p.pin == str(pin_no) and not p.net:
                        p.net = ad
            board.get_or_create_net(ad).add(refdes, str(pin_no))
            acik += 1
    if cozulmeyen:
        warnings.append(
            "Sembol dosyası bulunamayan örneklerde pin numarası yerine ViewDraw "
            f"pin nesne numarası kullanıldı: {', '.join(sorted(cozulmeyen)[:6])} — "
            "sym/ klasörünü de verin")
    if acik:
        return board, warnings

    # --- 2. YOL: geometrik çıkarım (yalnız pin koordinatı olan sayfalarda) ---
    pin_points = [(r, p, xy) for s in sheets for r, p, xy in s.pin_points]
    if not pin_points:
        if any(s.wires for s in sheets):
            warnings.append(
                "Mentor sayfalarında pin koordinatı yok (semboller kitaplıkta) "
                "— parça/değer/net adı okundu, BAĞLANTI çıkarılmadı")
        return board, warnings

    uf = _Union()
    wires = _Wires(tolerance=_TOUCH)
    for sheet in sheets:
        for pts in sheet.wires:
            wires.add(pts)
            for p in pts[1:]:
                uf.union(pts[0], p)
    for sheet in sheets:                       # kesişen teller aynı düğüm
        for pts in sheet.wires:
            for p in pts:
                node = wires.node_for(p)
                if node != p:
                    uf.union(node, p)
    # etiket telin YANINA konur → en yakın tele bağlanır
    node_name: dict = {}
    for sheet in sheets:
        for point, text in sheet.labels:
            node_name.setdefault(uf.find(wires.node_for(point)), text)
    by_name: dict[str, list] = {}
    for node, text in node_name.items():
        by_name.setdefault(text, []).append(node)
    for nodes in by_name.values():
        for n in nodes[1:]:
            uf.union(nodes[0], n)

    auto, names = 0, {}
    for refdes, num, point in pin_points:
        root = uf.find(wires.node_for(point))
        name = names.get(root)
        if name is None:
            name = node_name.get(root)
            if name is None:
                auto += 1
                name = f"N${auto}"
            names[root] = name
        comp = board.components.get(refdes)
        if comp is None:
            continue
        if not any(p.pin == num for p in comp.pins):
            comp.pins.append(Pin(refdes=refdes, pin=num, net=name))
        else:
            for p in comp.pins:
                if p.pin == num and not p.net:
                    p.net = name
        board.get_or_create_net(name).add(refdes, num)
    return board, warnings


def has_explicit_conns(files: list[tuple[str, bytes]]) -> bool:
    """Sayfalarda AÇIK pin↔net kaydı (``C``) var mı? (kesin bağlantı demektir)"""
    for name, data in files:
        if parse_sheet(data, os.path.basename(name)).conns:
            return True
    return False


def parse_files(files: list[tuple[str, bytes]],
                board_name: str = "schematic"
                ) -> tuple[Board, list[dict], list[str]]:
    """(dosya adı, içerik) çiftlerinden Board + sayfa istatistikleri + uyarılar."""
    semboller = {os.path.basename(n.split(":")[-1]).lower(): parse_symbol(d)
                 for n, d in files if sembol_mu(d)}
    sheets = [parse_sheet(data, os.path.basename(name)) for name, data in files
              if not sembol_mu(data)]
    board, warnings = build_board(sheets, board_name, semboller)
    if not board.components:
        warnings.append(
            "Mentor sayfalarından hiç parça çıkmadı — dosya biçimi beklenenden "
            "farklı olabilir; bir örnek sayfayla okuyucu ayarlanmalı")
    return board, [s.stats for s in sheets], warnings
