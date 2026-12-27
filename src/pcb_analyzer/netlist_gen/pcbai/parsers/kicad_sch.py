"""KiCad 6+ şematik (.kicad_sch) okuyucu — ``kicad-cli`` GEREKMEZ.

KiCad şematiği bağlantıyı açıkça yazmaz; netlist'i eeschema geometriden
kurar. Burada aynı kurallar uygulanır:

* Tel uçları, pin bağlantı noktaları, etiketler, bağlantı noktaları
  (junction) ve sayfa pinleri bir tele DEĞİYORSA (uçta ya da gövdede) o tele
  bağlıdır; iki telin gövdeleri kesişmesi bağlantı DEĞİLDİR.
* Yerel etiket aynı sayfa ÖRNEĞİNDE adla birleşir; küresel etiket ve güç
  sembolü bütün tasarımda; hiyerarşik etiket üst sayfadaki aynı adlı sayfa
  pinine bağlanır. Bus sayfa pinleri (``D[0..7]``, ``PFX{ALIAS}``) üye
  adlarına açılıp üye üye bağlanır.
* Görünmez power_in pinleri (KiCad ≤ 8) pin adında küresel nete bağlanır.
* Çok birimli semboller tek parçadır; aynı numaralı pin tek düğümdür.
* Aynı alt sayfa birden çok kez kullanılırsa her örnek ayrı devredir;
  referanslar ``symbol_instances`` (KiCad 6) ya da sembol içi ``instances``
  (KiCad 7+) tablosundan örnek yoluna göre okunur.

Net adları eeschema'ya benzer: küresel/güç adı olduğu gibi, yerel etiket
``/Sayfa/AD``, adsız net KiCad 6'da ``Net-(R1-Pad1)``, KiCad 7+'da
``Net-(U5-SDA)`` (bkz. ``_adsiz_net_adi``), tek pinli adsız ``unconnected-(...)``.
"""
from __future__ import annotations

import json
import math
import os
import re

from ..model import Board, Pin
from . import sexpr

_OLCEK = 1000          # koordinatlar mm; 1 µm ızgarasına yuvarlanır


def looks_like(head: str) -> bool:
    return head.lstrip().startswith("(kicad_sch")


# ------------------------------------------------------------------ yardımcılar
def _nokta(x, y) -> tuple[int, int]:
    return (round(float(x) * _OLCEK), round(float(y) * _OLCEK))


def _at(node):
    a = sexpr.find(node, "at")
    if not a or len(a) < 3:
        return None
    return float(a[1]), float(a[2]), (float(a[3]) if len(a) > 3 else 0.0)


def _prop(node, ad: str):
    ad = ad.lower()
    for p in sexpr.find_all(node, "property"):
        if len(p) > 2 and str(p[1]).lower() == ad:
            return str(p[2])
    return None


def _gizli(node) -> bool:
    """Pin ``hide`` atomu (KiCad 6/7) ya da ``(hide yes)`` (KiCad 8+)."""
    if "hide" in node[1:]:
        return True
    h = sexpr.find(node, "hide")
    return bool(h) and (len(h) < 2 or str(h[1]).lower() == "yes")


def _evet(node, ad: str) -> bool:
    v = sexpr.find(node, ad)
    return bool(v) and (len(v) < 2 or str(v[1]).lower() == "yes")


def _uuid(node) -> str | None:
    u = sexpr.value_of(node, "uuid")
    return str(u) if u else None


# ------------------------------------------------------------------ alanlar
_MPN_ALAN = {"mpn", "part", "part number", "manufacturer_part_number", "mfr part number",
             "manufacturer part number", "mfr_pn", "mfr. part number", "pn", "manufacturer pn"}
_URETICI_ALAN = {"manufacturer", "mfr", "mfn", "manufacturer name", "mfr name"}
_DNP_EVET = {"dnp", "dnf", "dni", "nf", "yes", "true", "1", "x", "no fit", "not fitted", "evet"}
_DIZILI_HAYIR = {"no", "false", "0", "dnp", "dnf", "not fitted", "hayır"}


def alan_yorumla(ad: str, deger: str) -> str | None:
    """Sembol/netlist alanı → 'mpn' / 'manufacturer' / 'description' / 'dnp' / None.

    DNP alanları KUTUPLUDUR: 'DNP=yes' dizilmez demektir, 'Fitted/Populate=no'
    da öyle; 'Populate=yes' dizilidir (ters okunursa bütün kart DNP olur)."""
    ad, v = (ad or "").strip().lower(), (deger or "").strip().lower()
    if ad in _MPN_ALAN:
        return "mpn"
    if ad in _URETICI_ALAN:
        return "manufacturer"
    if ad in ("description", "ki_description"):
        return "description"
    if ad in ("dnp", "dni", "dnf", "config", "variant") and v in _DNP_EVET:
        return "dnp"
    if ad in ("fitted", "populate", "populated", "mount", "assembly") and v in _DIZILI_HAYIR:
        return "dnp"
    return None


# ------------------------------------------------------------------ bus açılımı
_VEKTOR = re.compile(r"^(.*?)\[(\d+)\.\.(\d+)\](.*)$")
_GRUP = re.compile(r"^([^{}]*?)(?<![_^~])\{([^{}]*)\}$")
#: KiCad metin biçimlemesi: alt simge _{x}, üst simge ^{x}, üst çizgi ~{x} — bus DEĞİL
_BICIM = re.compile(r"[_^~]\{[^{}]*\}")


def bus_uyeleri(ad: str, takma: dict[str, list[str]], derinlik: int = 0) -> list[str]:
    """``D[0..3]`` → D0..D3; ``PFX{A B[0..1]}`` → PFX.A, PFX.B0, PFX.B1;
    ``{ALIAS}`` → takma adın üyeleri. Bus değilse boş liste."""
    if derinlik > 4 or not bus_gibi(ad):
        return []
    # biçimleme (I^{2}C, ~{RST}) grup parantezini bozmasın: geçici yer tutucuyla sakla
    sakli: list[str] = []

    def sakla(m):
        sakli.append(m.group(0))
        return f"\x00{len(sakli) - 1}\x00"

    def geri(x: str) -> str:
        return re.sub(r"\x00(\d+)\x00", lambda m: sakli[int(m.group(1))], x)
    ad = _BICIM.sub(sakla, ad)
    m = _GRUP.match(ad.strip())
    if m:
        on, govde = geri(m.group(1).strip()), m.group(2)
        uyeler = []
        # üye ayırıcı boşluk ya da virgül (eeschema ParseBusGroup). OpenFC Lite:
        # 'SPI0{SCK,MOSI,MISO}' tek üye sanılınca IMU/SD/I2C MCU'dan kopuk göründü
        for parca in (geri(x) for x in re.split(r"[\s,]+", govde) if x):
            alt = (takma.get(parca) and [u for t in takma[parca]
                                         for u in (bus_uyeleri(t, takma, derinlik + 1) or [t])]) \
                or bus_uyeleri(parca, takma, derinlik + 1) or [parca]
            uyeler += alt
        return [f"{on}.{u}" if on else u for u in uyeler]
    ad = geri(ad)
    m = _VEKTOR.match(ad.strip())
    if m:
        a, b = int(m.group(2)), int(m.group(3))
        adim = 1 if b >= a else -1
        if abs(b - a) > 1024:
            return []
        return [f"{m.group(1)}{i}{m.group(4)}" for i in range(a, b + adim, adim)]
    return []


def bus_gibi(ad: str) -> bool:
    duz = _BICIM.sub("", ad)
    return "{" in duz or bool(re.search(r"\[\d+\.\.\d+\]", duz))


def bus_anahtarlari(ad: str, takma: dict[str, list[str]]) -> list[tuple[str, str]]:
    """Bus adının üyeleri (eşleşme anahtarı, tam net adı). Grup bus'ları
    üyeleri ÖNEKSİZ adla eşleşir (``SYZYGY0{STD}``.D4 ↔ ``{STD}``.D4)."""
    m = _GRUP.match(_BICIM.sub("x", ad.strip()))
    on = ad.strip()[:len(m.group(1))].strip() if m else ""
    out = []
    for tam in bus_uyeleri(ad, takma):
        anahtar = tam[len(on) + 1:] if on and tam.startswith(on + ".") else tam
        out.append((anahtar, tam))
    return out


# ------------------------------------------------------------------ kütüphane
class _LibSembol:
    __slots__ = ("ad", "guc", "pinler")

    def __init__(self, ad):
        self.ad = ad
        self.guc = False
        # (birim, gövde stili, numara, ad, tip, x, y, gizli)
        self.pinler: list[tuple] = []

    @property
    def guc_pin_adi(self) -> str | None:
        """Güç sembolünün (tek) besleme pininin adı — KiCad ≤7 net adını bundan alır."""
        adlar = {p[3] for p in self.pinler if p[3] and p[3] != "~" and p[4] == "power_in"}
        return adlar.pop() if len(adlar) == 1 else None


def _kutuphane(root) -> dict[str, _LibSembol]:
    out: dict[str, _LibSembol] = {}
    ls = sexpr.find(root, "lib_symbols")
    if not ls:
        return out
    ham = {}
    for s in sexpr.find_all(ls, "symbol"):
        if len(s) < 2:
            continue
        ad = str(s[1])
        ham[ad] = s
        lib = _LibSembol(ad)
        lib.guc = bool(sexpr.find(s, "power"))
        kisa = ad.split(":", 1)[-1]
        for alt in sexpr.find_all(s, "symbol"):
            m = re.match(r"^(.*)_(\d+)_(\d+)$", str(alt[1]))
            birim, stil = (int(m.group(2)), int(m.group(3))) if m else (0, 0)
            for p in sexpr.find_all(alt, "pin"):
                lib.pinler.append(_lib_pin(p, birim, stil))
        for p in sexpr.find_all(s, "pin"):          # alt sembolsüz düz pin (nadir)
            lib.pinler.append(_lib_pin(p, 0, 0))
        out[ad] = lib
        out.setdefault(kisa, lib)
    # türetilmiş semboller (extends): pinler ebeveynden
    for ad, s in ham.items():
        ebeveyn = sexpr.value_of(s, "extends")
        if ebeveyn and not out[ad].pinler:
            ana = out.get(str(ebeveyn)) or out.get(ad.split(":", 1)[0] + ":" + str(ebeveyn))
            if ana:
                out[ad].pinler = list(ana.pinler)
                out[ad].guc = out[ad].guc or ana.guc
    return out


def _lib_pin(p, birim, stil):
    tip = str(p[1]) if len(p) > 1 and not isinstance(p[1], list) else "unspecified"
    at = _at(p) or (0.0, 0.0, 0.0)
    ad = sexpr.find(p, "name")
    no = sexpr.find(p, "number")
    ad = str(ad[1]) if ad and len(ad) > 1 else ""
    no = str(no[1]) if no and len(no) > 1 else ""
    return (birim, stil, no, ad, tip, at[0], at[1], _gizli(p))


def _donustur(x, y, ox, oy, aci, ayna):
    """Kütüphane (y yukarı) → şematik (y aşağı); önce döndürme sonra ayna
    (eeschema dosya yazımında yönelim = döndürme ∘ ayna)."""
    px, py = x, -y
    t = math.radians(aci)
    c, s = round(math.cos(t)), round(math.sin(t))
    rx, ry = px * c + py * s, -px * s + py * c
    if ayna == "x":
        ry = -ry
    elif ayna == "y":
        rx = -rx
    return ox + rx, oy + ry


def _dizin(teller):
    """Nokta → değdiği tel indeksleri (uç ya da gövde) üreteci."""
    yatay: dict[int, list] = {}
    dikey: dict[int, list] = {}
    egik = []
    for i, (a, b) in enumerate(teller):
        if a[1] == b[1]:
            yatay.setdefault(a[1], []).append((min(a[0], b[0]), max(a[0], b[0]), i))
        elif a[0] == b[0]:
            dikey.setdefault(a[0], []).append((min(a[1], b[1]), max(a[1], b[1]), i))
        else:
            egik.append((a, b, i))

    def degen(p):
        x, y = p
        for x1, x2, i in yatay.get(y, ()):
            if x1 <= x <= x2:
                yield i
        for y1, y2, i in dikey.get(x, ()):
            if y1 <= y <= y2:
                yield i
        for a, b, i in egik:
            if min(a[0], b[0]) <= x <= max(a[0], b[0]) and min(a[1], b[1]) <= y <= max(a[1], b[1]):
                capraz = (b[0] - a[0]) * (y - a[1]) - (b[1] - a[1]) * (x - a[0])
                if abs(capraz) <= max(abs(b[0] - a[0]), abs(b[1] - a[1])) * 2:
                    yield i
    return degen


# ------------------------------------------------------------------ sayfa
class _Sayfa:
    """Tek .kicad_sch dosyasının geometrik çözümü (örnekten bağımsız)."""

    def __init__(self, yol: str):
        self.yol = yol
        with open(yol, encoding="utf-8", errors="replace") as fh:
            self.root = sexpr.parse(fh.read())
        self.uuid = _uuid(self.root)
        try:
            self.surum = int(sexpr.value_of(self.root, "version") or 0)
        except (TypeError, ValueError):
            self.surum = 0
        self.lib = _kutuphane(self.root)
        self.takma = {str(b[1]): [str(m) for m in (sexpr.find(b, "members") or [])[1:]]
                      for b in sexpr.find_all(self.root, "bus_alias") if len(b) > 1}
        self.semboller = []     # (düğüm, lib, [(numara, ad, tip, gizli, nokta)])
        self.alt_sayfalar = []  # (uuid, ad, dosya, düğüm)
        self.gruplar: list[dict] = []
        self.bus_gruplari: list[list[tuple]] = []   # [(tür, veri)] tür: l/g/h/sp
        self._coz()

    # --- tel geometrisi
    def _coz(self):
        r = self.root
        teller = []
        for w in sexpr.find_all(r, "wire"):
            pts = sexpr.find(w, "pts")
            xy = sexpr.find_all(pts, "xy") if pts else []
            for a, b in zip(xy, xy[1:]):
                teller.append((_nokta(a[1], a[2]), _nokta(b[1], b[2])))
        ogeler: list[tuple] = []        # (tür, nokta, veri)
        for j in sexpr.find_all(r, "junction"):
            at = _at(j)
            if at:
                ogeler.append(("j", _nokta(at[0], at[1]), None))
        for nc in sexpr.find_all(r, "no_connect"):
            at = _at(nc)
            if at:
                ogeler.append(("nc", _nokta(at[0], at[1]), None))
        for tur, anahtar in (("label", "l"), ("global_label", "g"), ("hierarchical_label", "h")):
            for lb in sexpr.find_all(r, tur):
                at = _at(lb)
                if at and len(lb) > 1:
                    ogeler.append((anahtar, _nokta(at[0], at[1]), sexpr.kicad_unescape(str(lb[1]))))
        for sh in sexpr.find_all(r, "sheet"):
            ad = _prop(sh, "Sheet name") or _prop(sh, "Sheetname") or ""
            dosya = _prop(sh, "Sheet file") or _prop(sh, "Sheetfile") or ""
            idx = len(self.alt_sayfalar)
            self.alt_sayfalar.append((_uuid(sh), ad, dosya, sh))
            for p in sexpr.find_all(sh, "pin"):
                at = _at(p)
                if at and len(p) > 1:
                    ogeler.append(("sp", _nokta(at[0], at[1]),
                                   (idx, sexpr.kicad_unescape(str(p[1])))))
        for s in sexpr.find_all(r, "symbol"):
            lib_id = sexpr.value_of(s, "lib_name") or sexpr.value_of(s, "lib_id")
            lib = self.lib.get(str(lib_id)) if lib_id else None
            at = _at(s)
            if lib is None or at is None:
                continue
            ayna = sexpr.value_of(s, "mirror")
            birim = int(sexpr.value_of(s, "unit", 1) or 1)
            stil = int(sexpr.value_of(s, "convert", 0) or sexpr.value_of(s, "body_style", 1) or 1)
            pinler = []
            for (pb, ps, no, ad, tip, x, y, gizli) in lib.pinler:
                if pb not in (0, birim) or ps not in (0, stil):
                    continue
                nx, ny = _donustur(x, y, at[0], at[1], at[2], str(ayna) if ayna else None)
                n = _nokta(nx, ny)
                pinler.append((no, ad, tip, gizli, n))
                ogeler.append(("p", n, (len(self.semboller), no)))
            self.semboller.append((s, lib, pinler))

        # --- birleşim: öğe ↔ öğe (aynı nokta), öğe ↔ tel (uç ya da gövde)
        n_tel = len(teller)
        ebeveyn = list(range(n_tel + len(ogeler)))

        def bul(i):
            while ebeveyn[i] != i:
                ebeveyn[i] = ebeveyn[ebeveyn[i]]
                i = ebeveyn[i]
            return i

        def bagla(a, b):
            ra, rb = bul(a), bul(b)
            if ra != rb:
                ebeveyn[ra] = rb

        degen_teller = _dizin(teller)

        # tel uçları da "öğe" gibi diğer tellerin gövdesine değer (T bağlantı)
        for i, (a, b) in enumerate(teller):
            for p in (a, b):
                for j in degen_teller(p):
                    if j != i:
                        bagla(i, j)
        noktada: dict[tuple, int] = {}
        for k, (_tur, p, _v) in enumerate(ogeler):
            idx = n_tel + k
            if p in noktada:
                bagla(idx, noktada[p])
            else:
                noktada[p] = idx
            for j in degen_teller(p):
                bagla(idx, j)

        gruplar: dict[int, dict] = {}
        for k, (tur, p, v) in enumerate(ogeler):
            if tur == "j":
                continue
            g = gruplar.setdefault(bul(n_tel + k), {"p": [], "l": [], "g": [], "h": [], "sp": [], "nc": False})
            if tur == "nc":
                g["nc"] = True
            else:
                g[tur].append(v)
        self.gruplar = [g for g in gruplar.values() if g["p"] or g["l"] or g["g"] or g["h"] or g["sp"]]

        # --- bus geometrisi: bus telleri + üzerlerindeki etiket/sayfa pinleri
        buslar = []
        for w in sexpr.find_all(r, "bus"):
            pts = sexpr.find(w, "pts")
            xy = sexpr.find_all(pts, "xy") if pts else []
            for a, b in zip(xy, xy[1:]):
                buslar.append((_nokta(a[1], a[2]), _nokta(b[1], b[2])))
        degen_bus = _dizin(buslar)
        bogeler = [(t, p, v) for t, p, v in ogeler if t in ("l", "g", "h", "sp")
                   and (bus_gibi(v[1] if t == "sp" else v) or any(True for _ in degen_bus(p)))]
        nb = len(buslar)
        be = list(range(nb + len(bogeler)))

        def bbul(i):
            while be[i] != i:
                be[i] = be[be[i]]
                i = be[i]
            return i

        def bbagla(a, b):
            ra, rb = bbul(a), bbul(b)
            if ra != rb:
                be[ra] = rb
        for i, (a, b) in enumerate(buslar):
            for p in (a, b):
                for j in degen_bus(p):
                    if j != i:
                        bbagla(i, j)
        bnokta: dict = {}
        for k, (_t, p, _v) in enumerate(bogeler):
            if p in bnokta:
                bbagla(nb + k, bnokta[p])
            else:
                bnokta[p] = nb + k
            for j in degen_bus(p):
                bbagla(nb + k, j)
        bg: dict[int, list] = {}
        for k, (t, _p, v) in enumerate(bogeler):
            bg.setdefault(bbul(nb + k), []).append((t, v))
        self.bus_gruplari = list(bg.values())


# ------------------------------------------------------------------ tasarım
class _BirlesimKumesi:
    def __init__(self):
        self.e: dict = {}

    def bul(self, a):
        e = self.e
        e.setdefault(a, a)
        while e[a] != a:
            e[a] = e[e[a]]
            a = e[a]
        return a

    def bagla(self, a, b):
        ra, rb = self.bul(a), self.bul(b)
        if ra != rb:
            self.e[ra] = rb


def _proje_takma_adlari(kok_yol: str) -> dict[str, list[str]]:
    """Kök şematikle aynı adlı (yoksa klasördeki tek) .kicad_pro'nun bus takma adları."""
    d = os.path.dirname(os.path.abspath(kok_yol))
    aday = os.path.splitext(os.path.abspath(kok_yol))[0] + ".kicad_pro"
    if not os.path.exists(aday):
        pro = [f for f in os.listdir(d) if f.endswith(".kicad_pro")]
        if len(pro) != 1:
            return {}
        aday = os.path.join(d, pro[0])
    try:
        with open(aday, encoding="utf-8") as fh:
            veri = json.load(fh)
    except (OSError, ValueError):
        return {}
    ham = (veri.get("schematic") or {}).get("bus_aliases") or {}
    if not isinstance(ham, dict):
        return {}
    return {str(k): [str(m) for m in v] for k, v in ham.items() if isinstance(v, list)}


def kok_sayfalar(yollar: list[str]) -> list[str]:
    """Verilen .kicad_sch dosyalarından KÖK olanlar: .kicad_pro ile aynı adlı
    olan, yoksa başka hiçbir sayfanın alt sayfa olarak göstermediği dosyalar."""
    yollar = [os.path.abspath(y) for y in yollar]
    pro = {os.path.splitext(os.path.abspath(f))[0]
           for d in {os.path.dirname(y) for y in yollar}
           for f in (os.path.join(d, x) for x in os.listdir(d)) if f.endswith(".kicad_pro")}
    kok = [y for y in yollar if os.path.splitext(y)[0] in pro]
    if kok:
        return kok
    alt = set()
    for y in yollar:
        try:
            with open(y, encoding="utf-8", errors="replace") as fh:
                metin = fh.read()
        except OSError:
            continue
        for m in re.finditer(r'\(property "Sheet ?file" "([^"]+)"', metin):
            alt.add(os.path.normcase(os.path.abspath(os.path.join(os.path.dirname(y), m.group(1)))))
    return [y for y in yollar if os.path.normcase(y) not in alt] or yollar[:1]


def parse(yol: str, board_name: str = "board") -> Board:
    """Kök .kicad_sch dosyasını (alt sayfalarıyla) Board'a çevirir."""
    onbellek: dict[str, _Sayfa] = {}
    uyarilar: list[str] = []

    def sayfa_yukle(p):
        p = os.path.normcase(os.path.abspath(p))
        if p not in onbellek:
            onbellek[p] = _Sayfa(p)
        return onbellek[p]

    kok = sayfa_yukle(yol)
    takma: dict[str, list[str]] = {}

    # --- örnekler: (yol uuid'leri, sayfa adları yolu, _Sayfa)
    ornekler = []

    def gez(s: _Sayfa, uuidler: tuple, adlar: tuple, derinlik=0):
        ornekler.append((uuidler, adlar, s))
        takma.update({k: v for k, v in s.takma.items() if k not in takma})
        if derinlik > 32:
            return
        for (u, ad, dosya, _n) in s.alt_sayfalar:
            hedef = os.path.join(os.path.dirname(s.yol), dosya)
            if not dosya or not os.path.exists(hedef):
                uyarilar.append(f"KiCad şematik: alt sayfa bulunamadı: {dosya or ad}")
                continue
            try:
                alt = sayfa_yukle(hedef)
            except Exception as e:  # noqa: BLE001
                uyarilar.append(f"KiCad şematik: {dosya} okunamadı: {e}")
                continue
            gez(alt, uuidler + (u,), adlar + (ad,), derinlik + 1)

    gez(kok, (), ())
    # KiCad 9 bus takma adlarını şematikte değil proje dosyasında tutar
    # (schematic.bus_aliases). Antmicro MEC1723: 'EC_ESPI{eSPI}' açılmayınca
    # sayfalar arası tüm eSPI/QSPI/JTAG üyeleri kopuk okunuyordu.
    for ad, uyeler in _proje_takma_adlari(yol).items():
        takma.setdefault(ad, uyeler)

    # --- referans tabloları: KiCad 6 kökte symbol_instances (yol = sayfa uuid'leri + sembol uuid)
    kok_tablo: dict[str, tuple] = {}
    si = sexpr.find(kok.root, "symbol_instances")
    for p in sexpr.find_all(si, "path") if si else []:
        kok_tablo[str(p[1]).strip("/")] = (sexpr.value_of(p, "reference"), sexpr.value_of(p, "unit"),
                                           sexpr.value_of(p, "value"), sexpr.value_of(p, "footprint"))

    def referans(sym, uuidler):
        su = _uuid(sym)
        yol_str = "/".join(list(uuidler) + [su or ""])
        if yol_str in kok_tablo:
            return kok_tablo[yol_str]
        if kok.uuid and f"{kok.uuid}/{yol_str}" in kok_tablo:
            return kok_tablo[f"{kok.uuid}/{yol_str}"]
        ins = sexpr.find(sym, "instances")
        adaylar = []
        for proj in sexpr.find_all(ins, "project") if ins else []:
            adaylar += sexpr.find_all(proj, "path")
        if ins:
            adaylar += sexpr.find_all(ins, "path")
        hedef = "/".join(uuidler)
        for p in adaylar:
            ys = str(p[1]).strip("/")
            parcalar = ys.split("/") if ys else []
            if "/".join(parcalar) == hedef or "/".join(parcalar[1:]) == hedef:
                return (sexpr.value_of(p, "reference"), sexpr.value_of(p, "unit"),
                        sexpr.value_of(p, "value"), sexpr.value_of(p, "footprint"))
        if len(adaylar) == 1:
            p = adaylar[0]
            return (sexpr.value_of(p, "reference"), sexpr.value_of(p, "unit"),
                    sexpr.value_of(p, "value"), sexpr.value_of(p, "footprint"))
        return (_prop(sym, "Reference"), None, None, None)

    board = Board(name=board_name)
    bk = _BirlesimKumesi()
    adaylar: dict = {}          # düğüm → [(sıra, derinlik, ad)]
    pin_bilgi: dict[tuple, tuple] = {}   # (ref, no) → (ad, tip)
    nc_pinler: set[tuple] = set()
    # adsız net adı için: (ref, no) → (birim harfi, ham pin adı, birimde aynı adlı
    # başka pin var mı, (örnek yolu, konum), gizli)
    pin_kad: dict[tuple, tuple] = {}

    def ad_ekle(dugum, sira, derinlik, ad):
        adaylar.setdefault(dugum, []).append((sira, derinlik, ad))

    # Numarasız semboller (R?, U?): KiCad her sembol ÖRNEĞİNİ ayrı parça sayar;
    # aynı "R?" adı tek düğüm sayılırsa iki ayrı direncin 1. pinleri birleşir ve
    # alakasız netler GND'ye kısa devre görünür (benchmark h2_rd_pcie: 94 sahte
    # kısa devre). Her örneğe '?' korunarak ayrı ad verilir: R?, R?_2, R?_3 …
    numarasiz: dict[str, int] = {}
    # çok birimli numarasız sembol (U?A/U?B aynı paket): aynı sayfa örneğinde
    # aynı kütüphane sembolünün FARKLI birimleri tek parçada toplanır; aynı
    # birim ikinci kez görülürse yeni parça açılır (Antigravity incelemesi)
    birim_gruplari: dict[tuple, list[tuple[str, set]]] = {}
    guc_takma: list[dict] = []      # Value'su pin adından farklı güç sembolleri

    def tekil(ref: str, uuidler: tuple, lib_ad: str, birim, deger: str = "") -> str:
        if ref and not ref.endswith("?"):
            return ref
        taban = ref or "?"
        try:
            b = int(birim or 1)
        except (TypeError, ValueError):
            b = 1
        anahtar = (taban, uuidler, lib_ad, deger)   # LM358 + TL072 aynı pakette birleşmez
        for ad, birimler in birim_gruplari.get(anahtar, []):
            if b not in birimler:
                birimler.add(b)
                return ad
        numarasiz[taban] = numarasiz.get(taban, 0) + 1
        ad = taban if numarasiz[taban] == 1 else f"{taban}_{numarasiz[taban]}"
        birim_gruplari.setdefault(anahtar, []).append((ad, {b}))
        return ad

    # Çift referans (iki ayrı sembol aynı numaralı ref'i taşıyor; çok birimli
    # paketin birimleri değil): pin düğümü ("P", ref, no) olduğundan iki parçanın
    # aynı numaralı pinleri birleşir ve alakasız netler kısa devre görünür.
    # KiCad bağlantıyı sembol örneğinden kurar; PCB'ye tek ayak izi gider.
    # holdout6 polykybd: LTR-559 bloğunun U1'i TLV62569 U1'i ile birleşti,
    # I2C_SDA 5 V rayı oldu (13 sahte LLM bulgusu). İkinci örnek ayrı parça olur.
    # Çift sayılmak için AYNI BİRİM ikinci kez görülmeli: çok birimli paketin
    # birimleri farklı sayfalarda ve farklı gömülü kütüphane adlarıyla
    # (TPS65988DHRSHR, TPS65988DHRSHR_1, lib:TPS65988DHRSHR) gelebilir. Boştaki
    # birim, aynı sayfa örneğindeki ya da aynı (normalize) kütüphane adındaki
    # kayda bağlanır; ikisi de tutmuyorsa yeni parçadır.
    ref_kayit: dict[str, list[dict]] = {}

    def _lib_norm(lib_ad: str) -> str:
        return re.sub(r"_\d+$", "", lib_ad.split(":", 1)[-1])

    def cift_ayir(ref: str, uuidler: tuple, lib_ad: str, birim) -> str:
        try:
            b = int(birim or 1)
        except (TypeError, ValueError):
            b = 1
        ln = _lib_norm(lib_ad)
        kayitlar = ref_kayit.setdefault(ref, [])
        adaylar_k = [(uuidler in k["yol"], ln in k["lib"], i) for i, k in enumerate(kayitlar)
                     if b not in k["birim"]]
        adaylar_k = [a for a in adaylar_k if a[0] or a[1]]
        if adaylar_k:
            k = kayitlar[max(adaylar_k, key=lambda a: (a[0], a[1], -a[2]))[2]]
        else:
            ad = ref if not kayitlar else f"{ref}_{len(kayitlar) + 1}"
            if kayitlar:
                uyarilar.append(f"KiCad şematik: çift referans {ref} ({ln}); ikinci sembol "
                                f"ayrı parça {ad} olarak alındı")
            k = {"ad": ad, "birim": set(), "yol": set(), "lib": set()}
            kayitlar.append(k)
        k["birim"].add(b)
        k["yol"].add(uuidler)
        k["lib"].add(ln)
        return k["ad"]

    def birim_esle(sym, lib, pinler, birim_ref):
        """KiCad 6: örnek tablosundaki birim (symbol_instances) sembol gövdesindeki
        (unit N)'den farklıysa KiCad örnek birimini kullanır. Pin numaralarını
        KONUMA göre örnek biriminin pinlerine eşle (benchmark h4_castor: gövde
        'unit 3', tablo 'unit 2' — TL074'ün 8-9-10 pinleri iki kez bağlanıyordu)."""
        try:
            ib, gb = int(birim_ref), int(sexpr.value_of(sym, "unit", 1) or 1)
        except (TypeError, ValueError):
            return {}
        if ib == gb or ib <= 0:
            return {}
        at = _at(sym)
        ayna = sexpr.value_of(sym, "mirror")
        stil = int(sexpr.value_of(sym, "convert", 0) or sexpr.value_of(sym, "body_style", 1) or 1)
        konum = {}
        for (pb, ps, no, ad, tip, x, y, gizli) in lib.pinler:
            if pb == ib and ps in (0, stil):
                nx, ny = _donustur(x, y, at[0], at[1], at[2], str(ayna) if ayna else None)
                konum[_nokta(nx, ny)] = (no, ad, tip, gizli)
        return {no: konum[n] for (no, _a, _t, _g, n) in pinler if n in konum}

    for uuidler, adlar, s in ornekler:
        onek = "/" + "".join(a + "/" for a in adlar)
        refler = []
        eslemeler = []
        for (sym, lib, pinler) in s.semboller:
            ref, birim_ref, deger, ayak = referans(sym, uuidler)
            ref = str(ref or "")
            deger = str(deger or _prop(sym, "Value") or "")
            if lib.guc or ref.startswith("#"):
                refler.append(ref)
                eslemeler.append({})
                continue
            esle = birim_esle(sym, lib, pinler, birim_ref)
            eslemeler.append(esle)
            if not ref or ref.endswith("?"):
                uyarilar.append(f"KiCad şematik: numaralandırılmamış sembol {ref or '?'} ({lib.ad})")
                # etkin birim: örnek tablosu (KiCad 6) > sembol gövdesi (birim_esle ile aynı)
                ref = tekil(ref, uuidler, lib.ad, birim_ref or sexpr.value_of(sym, "unit"), deger)
            else:
                ref = cift_ayir(ref, uuidler, lib.ad, birim_ref or sexpr.value_of(sym, "unit"))
            refler.append(ref)
            c = board.get_or_create_component(ref)
            c.value = c.value or deger or None
            c.footprint = c.footprint or str(ayak or _prop(sym, "Footprint") or "") or None
            c.sheet = c.sheet or (adlar[-1] if adlar else "Root")
            c.extra.setdefault("lib_part", lib.ad.split(":", 1)[-1])
            for p in sexpr.find_all(sym, "property"):
                pad, pval = str(p[1]).lower(), (str(p[2]) if len(p) > 2 else "")
                if not pval.strip() or pval.strip() == "~":
                    continue
                alan = alan_yorumla(pad, pval)
                if alan == "mpn":
                    c.manufacturer_pn = c.manufacturer_pn or pval
                    c.part_number = c.part_number or pval
                elif alan == "manufacturer":
                    c.manufacturer = c.manufacturer or pval
                elif alan == "description" and not c.description:
                    c.description = pval
                elif alan == "dnp":
                    c.populated, c.dnp_note = False, c.dnp_note or f"KiCad şematik: {p[1]}={pval}"
            if _evet(sym, "dnp"):
                c.populated, c.dnp_note = False, c.dnp_note or "KiCad şematik: dnp"
            try:
                etkin = int(birim_ref or sexpr.value_of(sym, "unit", 1) or 1)
            except (TypeError, ValueError):
                etkin = 1
            birim_sayisi = max((pp[0] for pp in lib.pinler), default=0)
            harf = chr(64 + etkin) if birim_sayisi > 1 and 1 <= etkin <= 26 else ""
            birim_adlari = [pp[3] for pp in lib.pinler if pp[0] in (0, etkin)]
            for (no, ad, tip, gizli, _n) in pinler:
                if no in esle:
                    no, ad, tip, gizli = esle[no]
                pin_bilgi.setdefault((ref, no), (None if ad in ("", "~") else sexpr.kicad_unescape(ad), tip))
                pin_kad.setdefault((ref, no), (harf, ad, birim_adlari.count(ad) > 1, (uuidler, _n), gizli))
                if gizli and tip == "power_in" and ad not in ("", "~"):
                    # görünmez besleme pini: pin adında küresel net
                    bk.bagla(("P", ref, no), ("G", ad))
                    ad_ekle(("G", ad), 1, 0, ad)

        for gi, g in enumerate(s.gruplar):
            dugum = ("S", uuidler, gi)
            bk.bul(dugum)
            for (si_, no) in g["p"]:
                sym, lib, _pinler = s.semboller[si_]
                ref = refler[si_]
                no = eslemeler[si_].get(no, (no,))[0]
                if lib.guc and not ref.upper().startswith("#FLG") and "PWR_FLAG" not in lib.ad.upper():
                    ad = referans(sym, uuidler)[2] or _prop(sym, "Value") or ""
                    pin_adi = lib.guc_pin_adi
                    if pin_adi and ad and pin_adi != ad:
                        # KiCad ≤7 (dosya sürümü < 20231120) güç netini GİZLİ PİN
                        # adından kurar, Value yalnız yazıdır. KiCad 8 Value'yu
                        # kullanır. h2_jn_l7: 'SHIELD_OTG' yazan GND sembolü
                        # kicad-cli'da GND'ye bağlandı (blendaj toprağa kısa).
                        if s.surum < 20231120:
                            guc_takma.append({"sembol": ref, "yazi": str(ad), "pin": pin_adi,
                                              "net": pin_adi, "sayfa": "/" + "/".join(adlar)})
                            ad = pin_adi
                    if ad:
                        bk.bagla(dugum, ("G", str(ad)))
                        ad_ekle(("G", str(ad)), 1, 0, str(ad))
                    continue
                if lib.guc or ref.startswith("#"):
                    continue
                bk.bagla(dugum, ("P", ref, no))
                if g["nc"]:
                    nc_pinler.add((ref, no))
            for ad in g["g"]:
                # ad önceliği eeschema ile aynı (connection_graph PRIORITY):
                # küresel etiket (0) > güç sembolü / görünmez besleme pini (1) >
                # yerel etiket (2) > hiyerarşik etiket (3). Benchmark h2_lp_1v1gnd:
                # GND güç sembolleri ile '1V1_SYS' küresel etiketi aynı nette —
                # kicad-cli neti '1V1_SYS' adlandırdı (etiket hatası böyle görünür)
                bk.bagla(dugum, ("G", ad))
                ad_ekle(("G", ad), 0, 0, ad)
            for ad in g["l"]:
                if bus_uyeleri(ad, takma):
                    continue                      # bus etiketi: üyeler adla birleşir
                bk.bagla(dugum, ("L", uuidler, ad))
                ad_ekle(("L", uuidler, ad), 2, len(adlar), onek + ad)
            for ad in g["h"]:
                if bus_uyeleri(ad, takma):
                    continue
                bk.bagla(dugum, ("H", uuidler, ad))
                ad_ekle(("H", uuidler, ad), 3, len(adlar), onek + ad)
            for (idx, ad) in g["sp"]:
                u, _sad, _d, _n = s.alt_sayfalar[idx]
                cocuk = uuidler + (u,)
                if bus_uyeleri(ad, takma):
                    continue
                bk.bagla(dugum, ("H", cocuk, ad))
                ad_ekle(("H", cocuk, ad), 3, len(adlar), onek + ad)
        # aynı sayfada aynı adlı yerel + küresel etiket: eeschema ikisini tek nete
        # bağlar (HackRF '!VAA_ENABLE', Reform klavye 'D+' — PCB ile doğrulandı)
        kureseller = {a for g in s.gruplar for a in g["g"]}
        for a in {a for g in s.gruplar for a in g["l"]} & kureseller:
            bk.bagla(("L", uuidler, a), ("G", a))
        # aynı sayfada aynı adlı yerel + hiyerarşik etiket de tek nettir (eeschema
        # m_local_label_cache ikisini aynı anahtarla tutar). BREAD Slice_LEPD
        # pd_amp: 'GND' hiyerarşik pini tek tele, 12 parça yerel 'GND' etiketine
        # bağlıydı; birleşmeyince yüzer toprak sanıldı.
        hiyerarsik = {a for g in s.gruplar for a in g["h"]}
        for a in {a for g in s.gruplar for a in g["l"]} & hiyerarsik:
            bk.bagla(("L", uuidler, a), ("H", uuidler, a))
        # bus grupları: aynı bus'a değen etiket/sayfa pinlerinin üyeleri anahtarla
        # birleşir. Üye düğümü, o örnekteki aynı adlı yerel etiketle aynıdır
        # (bus'tan çekilen tel üye adıyla etiketlenir).
        for bgrup in s.bus_gruplari:
            anahtarlar: dict[str, list] = {}

            def surucu(tv):
                # bus adını veren sürücü: etiket > sayfa pini; önekli > öneksiz
                t, v = tv
                ad = v[1] if t == "sp" else v
                m = _GRUP.match(ad.strip())
                return ({"g": 0, "l": 1, "h": 2, "sp": 3}[t], 0 if (m and m.group(1).strip()) else 1)
            en_iyi = min((surucu(tv) for tv in bgrup), default=None)
            for (t, v) in bgrup:
                adlandir = surucu((t, v)) == en_iyi
                if t == "sp":
                    idx, ad = v
                    # düğüm alt sayfadadır ama AD bu (üst) sayfanın bus'ından gelir
                    yol, derin, on_ek = uuidler + (s.alt_sayfalar[idx][0],), len(adlar), onek
                else:
                    ad, yol, derin, on_ek = v, uuidler, len(adlar), onek
                for anahtar, tam in bus_anahtarlari(ad, takma):
                    dugum = ("G", tam) if t == "g" else ("L", yol, tam)
                    anahtarlar.setdefault(anahtar, []).append(dugum)
                    if adlandir:
                        # sayfa pini eeschema'da en zayıf sürücüdür (SHEET_PIN <
                        # HIER_LABEL < LOCAL_LABEL): üst sayfadaki bus'ın üye adı
                        # alt sayfanın yerel etiketini ezmez. MEC1723 port80:
                        # '7SEG_L.F' üyeleri '/7SEG_H.F_2' adını alıyordu, LLM
                        # bunu çapraz bağlantı sandı (PCB: /MEC1723/7SEG_L.F).
                        # KiCad 6 öncesi dosyalarda (ButterStick 20200618) PCB
                        # adları eski kuralla üretilmiş: kök bus adı kazanır.
                        zayif = t == "sp" and s.surum >= 20211123
                        oncelik = 0 if t == "g" else (4 if zayif else 2)
                        ad_ekle(dugum, oncelik, derin, tam if t == "g" else on_ek + tam)
            for dugumler in anahtarlar.values():
                for d in dugumler[1:]:
                    bk.bagla(dugumler[0], d)
    # --- netleri topla
    netler: dict = {}
    for dugum in list(bk.e):
        if dugum[0] == "P":
            netler.setdefault(bk.bul(dugum), []).append((dugum[1], dugum[2]))
    adlar_kok: dict = {}
    for dugum, liste in adaylar.items():
        adlar_kok.setdefault(bk.bul(dugum), []).extend(liste)

    kicad7 = max((s.surum for _u, _a, s in ornekler), default=0) >= 20230121
    kullanilan = set()
    for kok_d, pinler in netler.items():
        pinler = sorted(set(pinler), key=lambda rp: (rp[0], _dogal(rp[1])))
        aday = sorted(adlar_kok.get(kok_d, []))
        ad = aday[0][2] if aday else _adsiz_net_adi(pinler, pin_kad, kicad7)
        taban, k = ad, 1
        while ad in kullanilan:
            k += 1
            ad = f"{taban}_{k}"
        kullanilan.add(ad)
        net = board.get_or_create_net(ad)
        for ref, no in pinler:
            net.add(ref, no)
            c = board.get_or_create_component(ref)
            if any(p.pin == str(no) for p in c.pins):
                continue
            pad, tip = pin_bilgi.get((ref, no), (None, None))
            c.pins.append(Pin(refdes=ref, pin=str(no), name=pad, net=ad, pintype=tip))
            if (ref, no) in nc_pinler or tip == "no_connect":
                c.extra.setdefault("nc_isaretli_pinler", []).append(str(no))
    # hiçbir yere değmeyen pinler (grup dışı) — sembol pin listesinden
    for (ref, no), (pad, tip) in pin_bilgi.items():
        c = board.components.get(ref)
        if c is None or any(p.pin == str(no) for p in c.pins):
            continue
        ad = _adsiz_net_adi([(ref, no)], pin_kad, kicad7)
        board.get_or_create_net(ad).add(ref, no)
        c.pins.append(Pin(refdes=ref, pin=str(no), name=pad, net=ad, pintype=tip))
        if tip == "no_connect" or (ref, no) in nc_pinler:
            c.extra.setdefault("nc_isaretli_pinler", []).append(str(no))
    for c in board.components.values():
        c.pins.sort(key=lambda p: _dogal(p.pin))
    board.warnings.extend(dict.fromkeys(uyarilar))
    if guc_takma:
        tekil = {(g["sembol"], g["sayfa"]): g for g in guc_takma}
        board.analysis["guc_sembolu_takma"] = list(tekil.values())
    return board


def _adsiz_net_adi(pinler: list[tuple], pin_kad: dict, kicad7: bool) -> str:
    """Etiketsiz netin eeschema adı (benchmark'ta holdout6 dışı kicad_pcb ped
    netleriyle ölçüldü: KiCad 7+ 959/964, KiCad 6 1127/1150 eşleşme).

    Sürücü pin, aday adların dize sıralamasıyla seçilir; KiCad 7+ '-Pad'
    içeren (pin adı boş, '~', numarayla aynı ya da birimde tekrarlı) adları
    sona atar. KiCad 7+ ad biçimi ``Net-(U5A-SDA)``: çok birimli sembolde
    birim harfi, pin adında '/' → '{slash}'. Tek pinli net — aynı sembolün
    üst üste binmiş pinleri de tek pin sayılır — ``unconnected-(...)`` olur.
    """
    bilgi = {rp: pin_kad.get(rp, ("", "", False, None, False)) for rp in pinler}
    konumlar = {(rp[0], bilgi[rp][3]) for rp in pinler}
    tek = len(pinler) == 1 or (len(konumlar) == 1 and None not in {k[1] for k in konumlar})
    on = "unconnected-(" if tek else "Net-("

    def ad(rp):
        ref, no = rp
        harf, pad, coklu, _k, _g = bilgi[rp]
        if not kicad7:
            return f"{on}{ref}-Pad{no})"
        if not pad or pad == "~" or pad == no:
            return f"{on}{ref}{harf}-Pad{no})"
        pad = pad.replace("/", "{slash}").replace("\n", "")
        return f"{on}{ref}{harf}-{pad}" + (f"-Pad{no})" if (coklu or tek) else ")")

    adaylar = [rp for rp in pinler if not bilgi[rp][4]] or pinler
    if kicad7:
        return min((("-Pad" in ad(rp), ad(rp)) for rp in adaylar))[1]
    return min(ad(rp) for rp in adaylar)


def _dogal(s):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", str(s))]
