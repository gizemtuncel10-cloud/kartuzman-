"""Altium şematik kaynağı (``.SchDoc``) — hem ikili hem ASCII biçim.

Altium SchDoc bir OLE bileşik dosyasıdır ama içindeki ``FileHeader`` akışı
**düz ASCII kayıtlardan** oluşur: her kayıt ``|ANAHTAR=DEĞER|ANAHTAR=DEĞER``
biçiminde, NUL ile sonlanır. Bu yüzden OLE çözücüye (harici bağımlılık)
gerek yoktur: ham baytları NUL'dan bölüp ``|`` ile başlayan blokları okumak
yeterlidir. Aynı okuyucu, Altium'un ASCII olarak kaydettiği SchDoc'larda da
çalışır.

İlgilendiğimiz kayıt tipleri::

    RECORD=1   Komponent   LIBREFERENCE · COMPONENTDESCRIPTION · LOCATION.X/Y
    RECORD=2   Pin         DESIGNATOR · NAME · LOCATION.X/Y · PINLENGTH
    RECORD=17  Güç portu   TEXT (GND, VCC_3V3 …)
    RECORD=18  Port        NAME
    RECORD=25  Net etiketi TEXT
    RECORD=27  Tel         LOCATIONCOUNT + X1/Y1 … Xn/Yn
    RECORD=34  Designator  TEXT (R1, U7 …)
    RECORD=41  Parametre   NAME + TEXT (Value, Comment, Üretici Parça No …)
    RECORD=45  Kılıf       MODELNAME

**Sahiplik**: alt kayıtlar ``OWNERINDEX`` ile komponente bağlanır. Altium
kayıtları belge sırasında yazdığı için (komponent → pinleri → parametreleri)
indeks çözülemezse EN SON görülen komponente bağlanır; bu yedek yol indeks
hizası kayan dosyalarda da doğru sonuç verir.

**Bağlantı çıkarımı yaklaşıktır**: teller ve pin uçları koordinattan
eşleştirilir. Pin ucunun gövde tarafında mı yoksa serbest ucunda mı
saklandığı Altium sürümüne göre değişebildiğinden HER İKİ aday nokta da
denenir; hangisi bir tele değiyorsa o kabul edilir.
"""
from __future__ import annotations

import os
import re

from ..model import Board, Component, Pin

# NUL ile ayrılmış blokların içindeki "|ANAHTAR=DEĞER" alanları
_FIELD = re.compile(rb"\|([A-Z0-9_.%]+)=([^|\x00]*)", re.I)
_HAS_RECORD = re.compile(rb"\|RECORD=", re.I)

# Koordinat ızgarası — Altium'un KENDİ birimi (10 mil). DEĞİŞTİRMEYİN.
# Standart pin aralığı 100 mil = 10 birimdir. Bu değer 20 iken komşu iki pin
# aynı ızgara hücresine düşüyor ve BİRLEŞİYORDU: gerçek bir FT231X'te VCC ile
# VCCIO, USBDP ile USBDM, RXD ile TXD tek nete çöktü (besleme toprağa kısa).
_SNAP = 1
# Bir noktanın "tele değiyor" sayılması için azami uzaklık (10 mil birimi).
# Ölçüm (11 gerçek Altium projesi, 222 etiket/port): 203'ü tam tel ÜSTÜNDE,
# 17'si doğrudan bir pin ucunun üstünde, biri 1 birim kaymış, biri her şeyden
# 140+ birim uzakta boşta. Tolerans yarım pin aralığının (5) ALTINDA kalmalı;
# yoksa etiket komşu pinin teline bağlanır.
_TOUCH = 3.0

# parametre adı → model alanı (küçük harfe indirgenmiş, Türkçe/İngilizce)
_PARAM_MAP = {
    "value": "value",
    "deger": "value",
    "comment": "_comment",
    "manufacturer part number": "manufacturer_pn",
    "manufacturerpartnumber": "manufacturer_pn",
    "mpn": "manufacturer_pn",
    "mfr part": "manufacturer_pn",
    "uretici parca no": "manufacturer_pn",
    "uretici parca numarasi": "manufacturer_pn",
    "manufacturer": "manufacturer",
    "uretici": "manufacturer",
    "uretici firma": "manufacturer",
    "description": "description",
    "tanim": "description",
    "aciklama": "description",
    "part number": "part_number",
    "partnumber": "part_number",
    "parca no": "part_number",
    "company part number": "part_number",
    "malzeme no": "part_number",
    "footprint": "footprint",
    "pcb footprint": "footprint",
}
# dizgi durumu bildiren parametre adları (değer bom.parse_populated ile çözülür)
_DNP_PARAMS = {"dnp", "dni", "populate", "populated", "fitted", "fit",
               "durum", "dizgi", "dizili", "montaj", "assembly", "nofit",
               "do not populate", "bom_populate"}


# Altium'un aynı kayıt biçimini kullanan AMA şematik SAYFASI OLMAYAN dosyaları.
# Bunlar bir projenin klasöründe her zaman bulunur; sayfa sanılırlarsa karta
# hayalet parça girer (kütüphane sembolleri) ya da boşuna ayrıştırılırlar.
_SAYFA_OLMAYAN_UZANTI = (".schlib", ".pcblib", ".intlib", ".pcbdoc", ".prjpcb",
                         ".prjpcbstructure", ".outjob", ".harness", ".libpkg",
                         ".pcb3dlib", ".dblib", ".svndblib")
# Belge türü başlıkları: sayfa "Schematic Capture", kütüphane "Schematic Library"
_SAYFA_BASLIGI = re.compile(rb"HEADER=Protel for Windows - Schematic Capture",
                            re.I)
_KUTUPHANE_BASLIGI = re.compile(
    rb"HEADER=Protel for Windows - Schematic Library", re.I)


def is_library(data: bytes) -> bool:
    """Bu dosya bir SEMBOL KÜTÜPHANESİ mi? (sayfa değil)

    Kütüphane sembolleri gerçek parça değildir: designator'ları ``U?``/``R?``
    gibi yer tutuculardır ve hiç tel taşımazlar. Sayfa sanılırlarsa karta
    hayalet parça olarak girerler.
    """
    return bool(_KUTUPHANE_BASLIGI.search(data[:200000]))


def looks_like(filename: str) -> bool:
    low = filename.lower()
    if low.endswith(_SAYFA_OLMAYAN_UZANTI):
        return False
    return low.endswith(".schdoc")


def is_altium_sch(data: bytes) -> bool:
    """İçerik Altium şematik SAYFASI mı? (uzantıdan bağımsız içerik imzası)"""
    head = data[:200000]
    if _KUTUPHANE_BASLIGI.search(head):
        return False                     # kütüphane — sayfa değil
    if _SAYFA_BASLIGI.search(head):
        return True
    if b"Protel for Windows - Schematic" in head:
        return True
    return len(_HAS_RECORD.findall(head)) >= 3


def _akis(data: bytes) -> bytes:
    """Gerçek OLE2/CFB dosyasıysa ``FileHeader`` akışını BÜTÜN olarak döner.

    Ham dosyada sektörler ardışık olmayabilir; kayıtlar sektör sınırında
    bölünür ve parça parça okunur. CFB değilse (ASCII dışa aktarım, test
    verisi) baytlar olduğu gibi döner."""
    from .cfb import CFB, CFBHatasi, cfb_mi
    if not cfb_mi(data):
        return data
    try:
        return CFB(data).oku("FileHeader")
    except (CFBHatasi, KeyError, ValueError, IndexError):
        return data


def _metin_kayit(govde: bytes) -> dict:
    """``|ANAHTAR=DEĞER|...`` kaydı. Altium ASCII dışı değeri iki kez yazar:
    ``%UTF8%ANAHTAR`` (UTF-8) ve ``ANAHTAR`` (Windows-1252); UTF-8 olan yeğlenir."""
    fields: dict[str, str] = {}
    utf8: dict[str, str] = {}
    for key, val in _FIELD.findall(govde):
        k = key.decode("latin-1").upper()
        if k.startswith("%UTF8%"):
            utf8[k[6:]] = val.decode("utf-8", errors="replace").strip()
        else:
            fields[k] = val.decode("cp1252", errors="replace").strip()
    fields.update(utf8)
    return fields


_ELEKTRIK_TIP = {0: "input", 1: "bidirectional", 2: "output", 3: "open_collector",
                 4: "passive", 5: "tri_state", 6: "open_emitter", 7: "power_in"}


def _ikili_pin(govde: bytes) -> dict | None:
    """İkili PIN kaydı (başlık bayrağı 0x01). Düzen KiCad sch_io_altium.cpp
    ve AltiumSharp SchLibReader.cs ile aynı: int32 RECORD(=2), u8, int16
    OWNERPARTID, u8 görüntü modu, 4×u8 kenar sembolleri, pascal TEXT, u8,
    u8 ELECTRICAL, u8 PINCONGLOMERATE, int16 PINLENGTH, int16 X, int16 Y,
    int32 COLOR, pascal NAME, pascal DESIGNATOR."""
    import struct
    try:
        rec, = struct.unpack_from("<i", govde, 0)
        if rec != 2:
            return None
        i = 5
        parca, = struct.unpack_from("<h", govde, i)
        i += 2 + 1 + 4

        def pascal(j):
            n = govde[j]
            return govde[j + 1:j + 1 + n].decode("cp1252", errors="replace"), j + 1 + n
        _metin, i = pascal(i)
        i += 1
        elektrik, kume = govde[i], govde[i + 1]
        i += 2
        uzunluk, x, y = struct.unpack_from("<hhh", govde, i)
        i += 6 + 4
        ad, i = pascal(i)
        numara, i = pascal(i)
    except (struct.error, IndexError):
        return None
    return {"RECORD": "2", "OWNERPARTID": str(parca), "ELECTRICAL": str(elektrik),
            "PINCONGLOMERATE": str(kume), "PINLENGTH": str(uzunluk), "LOCATION.X": str(x),
            "LOCATION.Y": str(y), "NAME": ad, "DESIGNATOR": numara, "_IKILI": "1"}


def _kayitlar(data: bytes) -> list[dict] | None:
    """Uzunluk önekli kayıt akışı (4 bayt LE: alt 24 bit uzunluk, üst bayt
    bayrak; 0x00 metin, 0x01 ikili). Akış bu yapıya uymuyorsa None."""
    import struct
    out, i, son_bilesen = [], 0, None
    while i + 4 <= len(data):
        h, = struct.unpack_from("<I", data, i)
        n, bayrak = h & 0xFFFFFF, h >> 24
        if bayrak > 1 or i + 4 + n > len(data):
            return None
        govde = data[i + 4:i + 4 + n]
        i += 4 + n
        if bayrak == 0:
            f = _metin_kayit(govde)
        else:
            f = _ikili_pin(govde) or {}
            if f and son_bilesen is not None:
                f.setdefault("OWNERINDEX", str(son_bilesen))
        if f.get("RECORD") == "1":
            son_bilesen = len(out)
        out.append(f)
    return out if i == len(data) and out else None


def _blocks(data: bytes) -> list[dict]:
    """Ham baytları kayıt listesine çevirir (sıra korunur, indeks = konum).

    Gerçek OLE dosyasında FileHeader akışı uzunluk önekli kayıtlardır ve
    öyle okunur; ASCII dışa aktarım / eski veri için NUL'dan bölme yedektir."""
    data = _akis(data)
    kayit = _kayitlar(data)
    if kayit is not None:
        return kayit        # boş (tanınmayan ikili) kayıtlar da kalır: OWNERINDEX konum sayar
    out: list[dict] = []
    for chunk in data.split(b"\x00"):
        start = chunk.find(b"|")
        if start < 0:
            continue
        fields = _metin_kayit(chunk[start:])
        if fields:
            out.append(fields)
    return out


def _norm_param(name: str) -> str:
    """Parametre adını eşleme anahtarına indirger (Türkçe harfler katlanır)."""
    from .bom import _norm          # aynı katlama kuralı tek yerde dursun
    return _norm(name)


def _int(fields: dict, key: str, default: int | None = None):
    try:
        return int(float(fields.get(key, "")))
    except (TypeError, ValueError):
        return default


def _snap(x, y) -> tuple:
    return (round(x / _SNAP), round(y / _SNAP))


_DIRS = {0: (1, 0), 1: (0, 1), 2: (-1, 0), 3: (0, -1)}


class _Sheet:
    """Tek bir .SchDoc sayfasından çıkarılanlar."""

    def __init__(self, name: str):
        self.name = name
        self.components: list[dict] = []      # {refdes, fields…, pins:[…]}
        self.wires: list[list[tuple]] = []    # her tel: nokta listesi
        self.labels: list[tuple] = []         # (nokta, ad)
        self.stats = {"sayfa": name, "kayıt": 0, "parça": 0, "tel": 0,
                      "etiket": 0}


def parse_sheet(data: bytes, sheet_name: str) -> _Sheet:
    """Tek SchDoc dosyasını okur (bağlantı çözümü yapmaz)."""
    sheet = _Sheet(sheet_name)
    blocks = _blocks(data)
    sheet.stats["kayıt"] = len(blocks)
    by_index: dict[int, dict] = {}
    current: dict | None = None

    for idx, f in enumerate(blocks):
        rec = _int(f, "RECORD")
        if rec == 1:                                     # komponent
            current = {"refdes": None, "fields": {}, "params": {}, "pins": [],
                       "raw": f, "sheet": sheet_name}
            by_index[idx] = current
            sheet.components.append(current)
            continue

        owner = _int(f, "OWNERINDEX")
        target = by_index.get(owner) if owner is not None else None
        if target is None:
            target = current            # indeks çözülmedi → belge sırası

        if rec == 34 and target is not None:             # designator
            text = f.get("TEXT", "").strip()
            if text and not target["refdes"]:
                target["refdes"] = text
        elif rec == 41 and target is not None:           # parametre
            name = f.get("NAME", "").strip()
            text = f.get("TEXT", "").strip()
            if name:
                target["params"][name] = text
        elif rec == 45 and target is not None:           # kılıf modeli
            model = f.get("MODELNAME", "").strip()
            if model and not target["fields"].get("footprint"):
                target["fields"]["footprint"] = model
        elif rec == 2 and target is not None:            # pin
            target["pins"].append(f)
        elif rec == 27:                                  # tel
            pts = _wire_points(f)
            if len(pts) >= 2:
                sheet.wires.append(pts)
        elif rec in (17, 25, 18):                        # güç portu / net etiketi / port
            text = (f.get("TEXT") or f.get("NAME") or "").strip()
            x, y = _int(f, "LOCATION.X"), _int(f, "LOCATION.Y")
            if text and x is not None and y is not None:
                sheet.labels.append((_snap(x, y), text))

    sheet.stats["parça"] = len(sheet.components)
    sheet.stats["tel"] = len(sheet.wires)
    sheet.stats["etiket"] = len(sheet.labels)
    return sheet


def _wire_points(f: dict) -> list[tuple]:
    n = _int(f, "LOCATIONCOUNT", 0) or 0
    pts = []
    for i in range(1, n + 1):
        x, y = _int(f, f"X{i}"), _int(f, f"Y{i}")
        if x is not None and y is not None:
            pts.append(_snap(x, y))
    return pts


def _pin_points(pin: dict, comp_raw: dict) -> list[tuple]:
    """Pinin olası bağlantı noktaları — gövde ucu VE serbest ucu.

    Altium sürümüne göre ``LOCATION`` gövde tarafını da serbest ucu da
    gösterebiliyor; ikisini de aday olarak veriyoruz, tele değen kazanır.
    """
    x, y = _int(pin, "LOCATION.X"), _int(pin, "LOCATION.Y")
    if x is None or y is None:
        return []
    pts = [_snap(x, y)]
    length = _int(pin, "PINLENGTH", 0) or 0
    congl = _int(pin, "PINCONGLOMERATE", 0) or 0
    dx, dy = _DIRS.get(congl & 0x03, (1, 0))
    if length:
        pts.append(_snap(x + dx * length, y + dy * length))
    return pts


# ------------------------------------------------------------------ birleştirme
class _Union:
    def __init__(self):
        self.parent: dict = {}

    def find(self, a):
        self.parent.setdefault(a, a)
        while self.parent[a] != a:
            self.parent[a] = self.parent[self.parent[a]]
            a = self.parent[a]
        return a

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def _seg_distance(p, a, b) -> float:
    """Noktanın [a,b] doğru parçasına uzaklığı."""
    (px, py), (ax, ay), (bx, by) = p, a, b
    dx, dy = bx - ax, by - ay
    if dx == 0 and dy == 0:
        return ((px - ax) ** 2 + (py - ay) ** 2) ** 0.5
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    cx, cy = ax + t * dx, ay + t * dy
    return ((px - cx) ** 2 + (py - cy) ** 2) ** 0.5


class _Wires:
    """Tel parçaları + "bu nokta hangi tele değiyor?" sorgusu.

    Altium'da etiketin ve pin ucunun bağlantı noktası tele OTURUR; küçük
    yuvarlama kaymalarını tolere etmek için tam eşitlik yerine parçaya
    uzaklık kullanılır (tolerans: ``_TOUCH``).
    """

    def __init__(self, tolerance: float):
        self.segments: list[tuple] = []
        self.tolerance = tolerance

    def add(self, points: list[tuple]) -> None:
        for a, b in zip(points, points[1:]):
            self.segments.append((a, b))

    def _nearest(self, point):
        best, best_d = None, self.tolerance
        for a, b in self.segments:
            d = _seg_distance(point, a, b)
            if d <= best_d:
                best, best_d = a, d
                if d == 0:
                    break
        return best

    def touches(self, point) -> bool:
        """Nokta bir tele değiyor mu? (uç noktasına tam oturmak da değmektir)"""
        return self._nearest(point) is not None

    def distance(self, point) -> float:
        """Noktanın en yakın tele uzaklığı; hiçbirine değmiyorsa sonsuz.

        İki aday pin ucu da bir tele değdiğinde hangisinin GERÇEK uç olduğunu
        ayırmak için gerekir: doğru uç tele oturur (uzaklık ~0), öteki uç
        tesadüfen yakınından geçen başka bir teli sıyırır.
        """
        best = float("inf")
        for a, b in self.segments:
            d = _seg_distance(point, a, b)
            if d < best:
                best = d
                if d == 0:
                    break
        return best if best <= self.tolerance else float("inf")

    def node_for(self, point):
        """Noktanın oturduğu telin düğümü; hiçbirine değmiyorsa noktanın kendisi."""
        node = self._nearest(point)
        return node if node is not None else point


def build_board(sheets: list[_Sheet], board_name: str = "schematic") -> Board:
    """Sayfalardan tek Board kurar: parçalar + (yaklaşık) bağlantılar."""
    from .bom import attr_populated

    board = Board(name=board_name)
    uf = _Union()
    # 1) teller: aynı telin tüm noktaları aynı düğüm
    wires = _Wires(tolerance=_TOUCH)
    for sheet in sheets:
        for pts in sheet.wires:
            wires.add(pts)
            for p in pts[1:]:
                uf.union(pts[0], p)
    # kesişen/uç uca değen teller de aynı düğüm olmalı
    endpoints = {p for sheet in sheets for pts in sheet.wires for p in pts}
    for p in endpoints:
        node = wires.node_for(p)
        if node != p:
            uf.union(node, p)

    etiket_noktalari = {pt for sheet in sheets for pt, _ in sheet.labels}

    # 2) parçalar ve pinleri
    pin_nodes: list[tuple[str, str, tuple]] = []
    yer_tutucu: list[str] = []
    for sheet in sheets:
        for c in sheet.components:
            refdes = c["refdes"]
            if not refdes:
                continue
            # "U?" / "R?" numaralandırılmamış semboldür: kütüphaneden gelmiş
            # ya da sayfa henüz annotate edilmemiştir. Parça olarak eklenirse
            # aynı "?" birden çok sembolü tek parçaya çöker ve kart bozulur.
            if refdes.endswith("?"):
                yer_tutucu.append(f"{sheet.name}:{refdes}")
                continue
            comp = board.get_or_create_component(refdes)
            comp.sheet = comp.sheet or sheet.name
            _apply_fields(comp, c, attr_populated)
            for pin in c["pins"]:
                num = (pin.get("DESIGNATOR") or "").strip()
                if not num:
                    continue
                name = (pin.get("NAME") or "").strip() or None
                if not any(p.pin == num for p in comp.pins):
                    # ELECTRICAL yoksa Altium varsayılanı 0 = Input'tur
                    tip = _ELEKTRIK_TIP.get(_int(pin, "ELECTRICAL") or 0)
                    comp.pins.append(Pin(refdes=refdes, pin=num, name=name, pintype=tip))
                # LOCATION gövde ucunu da serbest ucu da gösterebilir; tele
                # DEĞEN aday kazanır, hiçbiri değmiyorsa ilki kullanılır.
                # BİR PİNİN TEK BAĞLANTI NOKTASI VARDIR: iki aday da bir tele
                # değiyorsa (gövde ucunun yanından başka bir tel geçiyorsa)
                # EN YAKINI seçilir. Hepsini eklemek pini iki nete birden
                # sokuyor, kart tutarsız çıkıyordu (K2.NET_CONN_NOT_IN_PIN).
                cands = _pin_points(pin, c["raw"])
                en_iyi = min(cands, key=wires.distance) if cands else None
                if en_iyi is None:
                    continue
                if wires.distance(en_iyi) == float("inf"):
                    # Tele değmiyor: güç portu / etiket doğrudan pin ucuna
                    # oturmuş olabilir (Altium'da telsiz bağlantı). Ucu
                    # LOCATION + yön × PINLENGTH'tir (KiCad altium_parser_sch).
                    oturan = [p for p in cands if p in etiket_noktalari]
                    en_iyi = oturan[0] if oturan else cands[0]
                pin_nodes.append((refdes, num, wires.node_for(en_iyi)))

    # 3) etiketler düğüme ad verir (etiketin bağlantı noktası tele oturur)
    node_name: dict = {}
    for sheet in sheets:
        for point, text in sheet.labels:
            node_name.setdefault(uf.find(wires.node_for(point)), text)

    # 4) aynı ada sahip etiketler sayfalar arasında birleşir (global net)
    by_name: dict[str, list] = {}
    for node, text in node_name.items():
        by_name.setdefault(text, []).append(node)
    for nodes in by_name.values():
        for n in nodes[1:]:
            uf.union(nodes[0], n)

    # 5) pin → net
    auto = 0
    names: dict = {}
    for refdes, num, point in pin_nodes:
        root = uf.find(point)
        name = names.get(root)
        if name is None:
            name = node_name.get(root)
            if name is None:
                for node, text in node_name.items():
                    if uf.find(node) == root:
                        name = text
                        break
            if name is None:
                auto += 1
                name = f"N${auto}"
            names[root] = name
        net = board.get_or_create_net(name)
        net.add(refdes, num)
        comp = board.components.get(refdes)
        if comp:
            for p in comp.pins:
                if p.pin == num and not p.net:
                    p.net = name

    if yer_tutucu:
        ornek = ", ".join(sorted(set(yer_tutucu))[:6])
        board.warnings.append(
            f"{len(yer_tutucu)} sembol numaralandırılmamış designator taşıyor "
            f"(U?, R? …) ve parça olarak alınmadı: {ornek}"
            + ("…" if len(yer_tutucu) > 6 else ""))
    return board


def _apply_fields(comp: Component, c: dict, attr_populated) -> None:
    """Kayıt alanlarını + parametreleri modele yazar (dolu alan EZİLMEZ)."""
    raw = c["raw"]
    desc = raw.get("COMPONENTDESCRIPTION", "").strip()
    if desc and not comp.description:
        comp.description = desc
    libref = raw.get("LIBREFERENCE", "").strip()

    comment = None
    for name, text in c["params"].items():
        key = _norm_param(name)
        field = _PARAM_MAP.get(key)
        if field == "_comment":
            comment = text
            continue
        if field and text and not getattr(comp, field, None):
            setattr(comp, field, text)
        if key in _DNP_PARAMS:
            state = attr_populated(name, text)
            if state is False and comp.populated:
                comp.populated = False
                comp.dnp_note = comp.dnp_note or f"şematik parametresi {name}={text}"
    for field, val in c["fields"].items():
        if val and not getattr(comp, field, None):
            setattr(comp, field, val)
    # Comment çoğu kartta değeri taşır ("100nF"); "=Value" gibi başvurular atlanır
    if comment and not comment.startswith("=") and not comp.value:
        comp.value = comment
    if libref and not comp.part_number:
        comp.part_number = libref
    comp.part_number = gercek_parca_no(comp.part_number, comp.value)


# Altium Content Vault / şirket kütüphanesi bileşen kimliği ("CMP-0041071-1"):
# parça numarası değildir. TI referans tasarımlarında gerçek numara Comment'tedir.
_KASA_KIMLIGI = re.compile(r"^CMP-\d{4,}-\d+$", re.I)


def gercek_parca_no(parca_no: str | None, deger: str | None) -> str | None:
    """Kütüphane kimliği parça numarası sanılmasın: değer bir parça numarasına
    benziyorsa (harf + rakam, boşluksuz) onu kullan."""
    if parca_no and _KASA_KIMLIGI.match(parca_no.strip()):
        if deger and re.fullmatch(r"[A-Za-z0-9][\w\-./#+]{3,}", deger.strip()) and \
                re.search(r"\d", deger) and re.search(r"[A-Za-z]", deger):
            return deger.strip()
    return parca_no


def parse_files(files: list[tuple[str, bytes]],
                board_name: str = "schematic") -> tuple[Board, list[dict]]:
    """(dosya adı, içerik) çiftlerinden Board + sayfa istatistikleri üretir."""
    sheets = []
    for name, data in files:
        sheets.append(parse_sheet(data, os.path.splitext(os.path.basename(name))[0]))
    board = build_board(sheets, board_name)
    return board, [s.stats for s in sheets]
