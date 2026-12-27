"""Şematik gözden geçirme — kontrol listesinin board JSON'dan değerlendirilmesi.

Soru bankası ``pcbai/gozden_gecirme_sorular.py`` dosyasındadır (kurum
listesi + dijital/analog/karma ek sorular). Her soru için bir değerlendirici
board JSON'daki analiz bölümlerinden **kanıt** toplar ve şu sonuçlardan birini
verir:

  Uygun         otomatik kontrol sorunun tamamını kapsıyor ve sorun yok
  Uygun Değil   kanıtla gösterilen sorun var (bulgular + atıflar)
  İncelenmeli   kontrolün bir kısmı otomatik (geçti ya da veri yok), kalanı
                mühendis kararı ister; otomatik kısmın sonucu ve tablo verilir
  Uygulanamaz   kartta ilgili yapı yok (ör. FPGA yokken bank VCCO sorusu)

İlke: uydurma yok. Değerlendirici veri bulamazsa "veri yok" der ve hangi
verinin eksik olduğunu yazar; tahminle "uygun" demez. Kurum kuralları
(TP seri direnci parça no'su, derating katsayıları) soru bankasında ya da
politika dosyasında durur, kodda değil.

Kullanım::

    from pcbai.gozden_gecirme import gozden_gecir, excel_yaz
    sonuc = gozden_gecir(board_json)            # kart türü otomatik
    excel_yaz(sonuc, "gozden_gecirme_kart.xlsx")
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from .classify import is_ic, refdes_prefix
from .topology import parse_c, parse_r

SONUCLAR = ("Uygun", "Uygun Değil", "İncelenmeli", "Uygulanamaz")

# derating: kurum politikası verilmezse kullanılan VARSAYILAN katsayılar
# (azami kullanım oranı). Raporda "varsayılan" olarak işaretlenir.
DERATING_VARSAYILAN = {
    "kondansator_seramik_gerilim": 0.8, "kondansator_tantal_gerilim": 0.5,
    "kondansator_elektrolitik_gerilim": 0.8, "direnc_guc": 0.5,
    "bobin_akim": 0.8, "regulator_akim": 0.8, "diyot_ters_gerilim": 0.8,
}

_PROG_TIP = {"MCU", "FPGA", "CPLD", "CPU", "DSP", "SoC", "Microcontroller"}
_DIJ_TIP = _PROG_TIP | {"Memory", "Logic", "Transceiver", "Ethernet", "RF", "IO-Expander", "RTC"}
_ANA_TIP = {"OpAmp", "ADC", "DAC", "Comparator", "Reference", "Sensor", "Amplifier",
            "Instrumentation"}
_JTAG = re.compile(r"^(TCK|TMS|TDI|TDO|TRST|SWDIO|SWCLK|SWO|ICSP\w*|PGEC\d*|PGED\d*|PROG_?\w*|"
                   r"JTAG_?\w+|PA1[34]_?(SWDIO|SWCLK)?)$", re.I)
_OTOMATIK_NET = re.compile(r"^(/?N\$\d+|NET\d+|Net-\(?|N\d{3,}$|/?NetR\d|unnamed|\$\d+)", re.I)
_SAAT = re.compile(r"CLK|CLOCK|XTAL|OSC|XIN|XOUT|MCLK|SCK", re.I)
_RESET = re.compile(r"RST|RESET|NRST|POR", re.I)
_PG = re.compile(r"(^|_)(PG|PGOOD|PWR_?GOOD|POWER_?GOOD)(\d|_|$)", re.I)
_HAB = re.compile(r"SDA|SCL|TX|RX|MOSI|MISO|SCLK|CS\b|CAN|485|422|USB|ETH|MDIO", re.I)
_ANALOG_BES = re.compile(r"^(AVDD|VDDA|AVCC|VCCA|AVSS\b|VREF\w*|REF\w*)$", re.I)


# ===================================================================== bağlam
class _Bag:
    def __init__(self, bj: dict, board, politika: dict | None):
        self.bj = bj
        self.b = board
        self.pol = {**DERATING_VARSAYILAN, **(politika or {})}
        self.pol_kaynak = "kurum politikası" if politika else "varsayılan katsayılar (kurum kuralıyla değiştirin)"
        self.ground = {n for n, x in board.nets.items() if x.net_class == "ground"}
        self.power = {n for n, x in board.nets.items() if x.net_class == "power"}
        self.rails = {r["net"]: r for r in bj.get("dogrulanmis_raylar") or [] if isinstance(r, dict)}
        self.pd = bj.get("parca_dosyalari") or {}
        td = bj.get("tasarim_dogrulama") or {}
        self.td_bulgu = [x for x in td.get("bulgular") or [] if isinstance(x, dict)]
        self.td_pin = [x for x in td.get("pin_denetimi") or [] if isinstance(x, dict)]
        self.sis = bj.get("sistem_analizi") or {}
        self.crit = bj.get("critical") or {}
        self.tol = [k for k in (bj.get("tolerans") or {}).get("kayitlar") or [] if isinstance(k, dict)]
        self.ops = [d for d in (bj.get("opamps") or {}).get("devices") or [] if isinstance(d, dict)]
        self.trs = [s for s in (bj.get("transistors") or {}).get("stages") or [] if isinstance(s, dict)]
        self.topo = {}
        for it in (bj.get("topology") or {}).get("items") or []:
            if isinstance(it, dict):
                self.topo.setdefault(it.get("refdes"), []).append(it.get("kind"))
        self.el = (bj.get("eleman_analizi") or {}).get("elemanlar") or {}
        self.konn = [k for k in self.sis.get("konnektorler") or [] if isinstance(k, dict)]

    # ---- yardımcılar
    def c(self, ref):
        return self.b.components.get(ref)

    def ic_mi(self, c):
        return c is not None and is_ic(c)

    def baglantilar(self, net):
        n = self.b.nets.get(net)
        out = []
        for ref, pin in (n.connections if n else []):
            c = self.b.components.get(ref)
            if c is None:
                continue
            p = next((x for x in c.pins if str(x.pin) == str(pin)), None)
            out.append((c, p))
        return out

    def iki_uclu(self, net, tipler=None, dizili=True):
        out = []
        for c, _p in self.baglantilar(net):
            if dizili and not c.populated:
                continue
            if len(c.connected_nets()) == 2 and (tipler is None or (c.type or "") in tipler):
                if c not in out:
                    out.append(c)
        return out

    @staticmethod
    def diger(c, net):
        return next((x for x in c.connected_nets() if x != net), None)

    def ray_mi(self, net):
        return net in self.power or net in self.rails

    def cekme(self, net, yukari=True):
        """net'ten ray (yukarı) ya da toprağa (aşağı) giden dirençler."""
        out = []
        for r in self.iki_uclu(net, {"Resistor"}):
            d = self.diger(r, net)
            if (yukari and d and self.ray_mi(d) and d not in self.ground) or \
                    (not yukari and d in self.ground):
                out.append((r.refdes, d, r.value))
        return out

    def tp_mi(self, c):
        return (c.type or "") == "TestPoint" or refdes_prefix(c.refdes) == "TP"

    def tp_dogrudan(self, net):
        return [c.refdes for c, _p in self.baglantilar(net) if self.tp_mi(c)]

    def tp_seri(self, net):
        """net'e tek seri direnç üzerinden bağlı test noktaları: [(tp, direnç)]."""
        out = []
        for r in self.iki_uclu(net, {"Resistor"}):
            d = self.diger(r, net)
            if d and d not in self.ground and not self.ray_mi(d):
                for c, _p in self.baglantilar(d):
                    if self.tp_mi(c):
                        out.append((c.refdes, r))
        return out

    def tp_var(self, net):
        return bool(self.tp_dogrudan(net) or self.tp_seri(net))

    def icler(self):
        return sorted((c for c in self.b.components.values() if self.ic_mi(c)), key=lambda c: c.refdes)

    def ic_pinleri(self, kalip):
        out = []
        for c in self.icler():
            for p in c.pins:
                if p.name and re.search(kalip, p.name, re.I):
                    out.append((c, p))
        return out

    def td(self, *kurallar):
        return [x for x in self.td_bulgu if any(str(x.get("kural", "")).startswith(k) for k in kurallar)]

    def td_pin_k(self, *kurallar, sonuc=("uyumsuz",)):
        return [x for x in self.td_pin if x.get("kural") in kurallar and x.get("sonuc") in sonuc]

    def sinirlar(self, ref):
        return (self.pd.get(ref) or {}).get("calisma_sinirlari") or []

    def ledler(self):
        out = []
        for c in self.b.components.values():
            if (c.type or "") == "LED" or refdes_prefix(c.refdes) in ("LED", "DS") or \
                    "led" in (self.topo.get(c.refdes) or []) or \
                    str((self.el.get(c.refdes) or {}).get("alt_tur") or "").upper() == "LED":
                out.append(c)
        return sorted(out, key=lambda c: c.refdes)

    def besleme_v(self, c) -> float:
        """Entegrenin en yüksek besleme rayı (toprak hariç güç/ray netlerine bağlı pinler)."""
        vs = [(self.rails.get(p.net) or {}).get("nominal_v") for p in c.pins
              if p.net and p.net not in self.ground and (self.ray_mi(p.net) or (p.pintype or "") == "power_in")]
        vs = [v for v in vs if isinstance(v, (int, float))]
        return max(vs) if vs else 0.0

    def gs_direnci(self, ref):
        """MOSFET gate–source arasındaki direnç (pin adı G/S'den)."""
        c = self.c(ref)
        if c is None:
            return None
        g = next((p.net for p in c.pins if (p.name or "").upper() in ("G", "GATE")), None)
        s = next((p.net for p in c.pins if (p.name or "").upper() in ("S", "SOURCE")), None)
        if not g or not s:
            return None
        return next((r.refdes for r in self.iki_uclu(g, {"Resistor"}) if self.diger(r, g) == s), None)

    def kart_turu(self) -> str:
        dij = any((c.type or "") in _DIJ_TIP for c in self.icler()) or \
            any(i.get("comm") for i in (self.bj.get("buses") or {}).get("interfaces") or [])
        ana = bool(self.ops) or any((c.type or "") in _ANA_TIP for c in self.icler()) or \
            any(k in ("şönt",) for ks in self.topo.values() for k in ks)
        if dij and ana:
            return "mixed"
        return "analog" if ana else "dijital"


def _b(metin, refs=(), seviye="uyarı"):
    return {"metin": metin, "refs": [r for r in dict.fromkeys(refs) if r], "seviye": seviye}


def T(ozet, kanit=()):          # temiz
    return {"durum": "temiz", "ozet": ozet, "kanit": list(kanit), "bulgular": []}


def S(ozet, bulgular, kanit=()):  # sorun
    return {"durum": "sorun", "ozet": ozet, "kanit": list(kanit), "bulgular": bulgular}


def B(ozet, kanit=(), bulgular=()):  # bilgi/tablo — mühendis değerlendirir
    return {"durum": "bilgi", "ozet": ozet, "kanit": list(kanit), "bulgular": list(bulgular)}


def V(ozet):                     # veri yok
    return {"durum": "veri_yok", "ozet": ozet, "kanit": [], "bulgular": []}


def U(ozet):                     # uygulanamaz
    return {"durum": "uygulanamaz", "ozet": ozet, "kanit": [], "bulgular": []}


def _liste(xs, n=12):
    xs = list(xs)
    return ", ".join(map(str, xs[:n])) + (f" … (+{len(xs) - n})" if len(xs) > n else "")


DEG: dict = {}


def deg(ad):
    def kayit(fn):
        DEG[ad] = fn
        return fn
    return kayit


# ============================================================ isimlendirme
@deg("net_isimleri")
def _net_isimleri(g: _Bag, s):
    oto = sorted(n for n in g.b.nets if _OTOMATIK_NET.search(n.lstrip("/")))
    # ı/İ büyük-küçük harf duyarsız modda I/i ile eşleştiği için karakter
    # sınıfı duyarlı, sözcükler ayrı aranır
    tr_kar = re.compile(r"[ÇĞİÖŞÜçğıöşü]")
    tr_soz = re.compile(r"BESLEME|TOPRAK|GIRIS|CIKIS|OLCUM|SICAKLIK|SURUCU|ANAHTAR")
    dil = sorted(n for n in g.b.nets if tr_kar.search(n) or tr_soz.search(n.upper()))
    bul = []
    if oto:
        bul.append(_b(f"{len(oto)} otomatik isimli net (araçtan kalma): {_liste(oto)}", oto[:30]))
    if dil and len(dil) < len(g.b.nets):
        bul.append(_b(f"Türkçe sözcük/karakter içeren net isimleri (İngilizce isimlerle karışık): {_liste(dil)}",
                      dil[:30], "bilgi"))
    if oto:
        return S(f"{len(g.b.nets)} netten {len(oto)} tanesi otomatik isimli", bul, ["nets[].name"])
    if bul:
        return B(f"Otomatik isimli net yok; {len(dil)} net Türkçe sözcük/karakter içeriyor (dil karışımı)",
                 ["nets[].name"], bul)
    return T(f"{len(g.b.nets)} netin hiçbiri otomatik isimli değil; dil karışımı bulunmadı "
             "(aynı sinyalin farklı isimle geçmesi mühendis kontrolü ister)", ["nets[].name"])


@deg("arayuz_isimleri")
def _arayuz_isimleri(g: _Bag, s):
    itf = [i for i in (g.bj.get("buses") or {}).get("interfaces") or [] if i.get("comm")]
    if not itf:
        return U("Kartta haberleşme arayüzü (I2C/SPI/UART/RS-422…) tespit edilmedi")
    bul, satir = [], []
    for i in itf:
        m = i.get("members") or []
        satir.append(f"{i.get('type')}: {_liste(m)}")
        onekler = {re.sub(r"(SDA|SCL|TXD?|RXD?|MOSI|MISO|SCLK|SCK|CS|SS)\w*$", "", n, flags=re.I) for n in m}
        onekler = {o.rstrip("_") for o in onekler}
        if len(onekler) > 1:
            bul.append(_b(f"{i.get('type')} hattının netleri farklı öneklerle adlandırılmış ({_liste(sorted(onekler))}): "
                          f"{_liste(m)}", m, "uyarı"))
    if bul:
        return S("Arayüz isimlendirmesinde tutarsızlık", bul, ["buses.interfaces"] + satir)
    return T("Arayüz netleri tek kalıpla adlandırılmış: " + "; ".join(satir), ["buses.interfaces"])


@deg("guc_isimleri")
def _guc_isimleri(g: _Bag, s):
    from .power import parse_voltage
    rl = [r for r in g.rails.values() if r.get("tur") != "toprak"]
    if not rl:
        return V("Doğrulanmış ray listesi yok (board JSON eski sürüm olabilir)")
    bul = []
    adsiz = [r["net"] for r in rl if parse_voltage(r["net"]) is None and r.get("nominal_v") is not None]
    if adsiz:
        bul.append(_b(f"Gerilimi isimden anlaşılmayan raylar: {_liste(adsiz)}", adsiz, "bilgi"))
    for r in rl:
        for u in r.get("uyarilar") or []:
            if u.startswith("ad "):
                bul.append(_b(f"{r['net']}: {u}", [r["net"]], "hata"))
    # aynı rayın iki isimle durması: 0 Ω köprüyle bağlı ray çiftleri
    for kopru in (g.bj.get("shorts") or {}).get("bridges") or []:
        nets = kopru.get("nets") or []
        if len(nets) == 2 and all(g.ray_mi(n) for n in nets):
            bul.append(_b(f"{nets[0]} ve {nets[1]} {kopru.get('refdes')} ile aynı potansiyelde — aynı ray iki isimle",
                          nets + [kopru.get("refdes")], "bilgi"))
    ayni_v: dict = {}
    for r in rl:
        if r.get("nominal_v") is not None:
            ayni_v.setdefault(round(r["nominal_v"], 2), []).append(r["net"])
    coklu = {v: n for v, n in ayni_v.items() if len(n) > 1}
    kanit = ["dogrulanmis_raylar"] + [f"{v:g} V: {_liste(n)}" for v, n in sorted(coklu.items())]
    if any(x["seviye"] == "hata" for x in bul):
        return S("Güç rayı isimlendirmesinde çelişki", bul, kanit)
    return B(f"{len(rl)} ray; aynı gerilimde birden çok ray isimleri: "
             + ("; ".join(f"{v:g} V → {_liste(n)}" for v, n in sorted(coklu.items())) or "yok")
             + " (analog/dijital/filtreli ayrımı mühendis kontrolü ister)", kanit, bul)


@deg("diferansiyel")
def _diferansiyel(g: _Bag, s):
    dp = (g.bj.get("buses") or {}).get("diff_pairs") or []
    artieksi = sorted(n for n in g.b.nets if re.search(r"[+\-]$", n) and not g.ray_mi(n))
    if not dp and not artieksi:
        return U("Diferansiyel çift tespit edilmedi")
    bul = []
    if artieksi:
        bul.append(_b(f"+/− ekiyle adlandırılmış netler (_P/_N ya da _H/_L kullanılmalı): {_liste(artieksi)}",
                      artieksi))
    kanit = ["buses.diff_pairs"] + [str(x)[:120] for x in dp[:10]]
    if bul:
        return S("Diferansiyel çift isimlendirmesi kurala uymuyor", bul, kanit)
    return B(f"{len(dp)} diferansiyel çift _P/_N/_H/_L ekli; P/N ters bağlantı pin adlarıyla mühendis kontrolü ister",
             kanit)


_ON_EK = {"Resistor": {"R", "RN", "RA", "RV", "RT"}, "ResistorNetwork": {"RN", "RA", "R"},
          "Capacitor": {"C", "CP"}, "Inductor": {"L"}, "FerriteBead": {"FB", "L", "FL"},
          "Connector": {"J", "P", "X", "CN", "CON", "XS", "XP"}, "TestPoint": {"TP"},
          "Diode": {"D", "CR", "TVS", "Z", "ZD", "DZ", "VD"}, "LED": {"D", "LED", "DS"},
          "Transistor": {"Q", "T", "TR", "VT"}, "Crystal": {"Y", "X", "XTAL", "G"},
          "Relay": {"K", "RL", "RLY"}, "Fuse": {"F", "FU"}, "Switch": {"S", "SW"},
          "Transformer": {"T", "TR"}, "MountingHole": {"MH", "H", "M"}}


@deg("on_ek")
def _on_ek(g: _Bag, s):
    bul = []
    for c in sorted(g.b.components.values(), key=lambda c: c.refdes):
        on = refdes_prefix(c.refdes)
        if g.ic_mi(c):
            if on not in ("U", "IC", "N", "A", "DA", "DD"):
                bul.append(_b(f"{c.refdes} entegre ({c.type}) ama ön eki '{on}'", [c.refdes]))
            continue
        bek = _ON_EK.get(c.type or "")
        if bek and on not in bek:
            bul.append(_b(f"{c.refdes} türü {c.type}, ön eki '{on}' (beklenen: {_liste(sorted(bek))})", [c.refdes]))
    if bul:
        return S(f"{len(bul)} parçanın ön eki türüyle uyuşmuyor", bul, ["components[].refdes/type"])
    return T(f"{len(g.b.components)} parçanın ön eki türüyle uyumlu", ["components[].refdes/type"])


@deg("blok_numarasi")
def _blok_numarasi(g: _Bag, s):
    bl = (g.bj.get("bloklama") or {}).get("bloklar") or []
    if not bl:
        return V("İşlevsel bloklama yok")
    bul, kontrol = [], 0
    for b in bl:
        gr = {}
        for ref in b.get("uyeler") or {}:
            m = re.match(r"^[A-Z]+(\d{3,})", ref)
            if m:
                gr.setdefault(m.group(1)[:-2], []).append(ref)
        if len(gr) < 2:
            continue
        kontrol += 1
        ana = max(gr, key=lambda k: len(gr[k]))
        disari = sorted(r for k, v in gr.items() if k != ana for r in v)
        if disari and len(gr[ana]) >= 2:
            bul.append(_b(f"'{b.get('ad')}' bloğunun çoğunluğu {ana}xx grubunda; farklı grup numaralı: "
                          f"{_liste(disari)}", disari, "bilgi"))
    if bul:
        return B(f"{len(bul)} blokta farklı grup numaralı referans var (işlevsel blok ile şematik bloğu farklı "
                 "olabilir — mühendis kontrolü)", ["bloklama.bloklar[].uyeler"], bul)
    return B("İşlevsel bloklarda referans grup numaraları tutarlı (şematik sayfa/blok numaralandırması mühendis "
             "kontrolü ister)", ["bloklama.bloklar"])


# ============================================================ ERC ve kütüphane
def _erc_refleri(x: dict) -> list:
    """design_checks bulgusunun parça + net referansları. Üreticiler farklı
    anahtar kullanır: erc ``ics``/``refdes``/``net``/``pins``, bağlantı
    denetimleri ``refs``/``nets`` (yalnız ``ics``+``net`` okunursa yeni
    kuralların hepsi referanssız çıkıyordu)."""
    r = x.get("refs") or {}
    out = list(r.get("ics") or []) + list(r.get("refs") or [])
    if r.get("refdes"):
        out.append(r["refdes"])
    out += [str(p).rsplit(".", 1)[0] for p in r.get("pins") or [] if "." in str(p)]
    if r.get("net"):
        out.append(r["net"])
    return out + list(r.get("nets") or [])


@deg("erc")
def _erc(g: _Bag, s):
    dc = g.bj.get("design_checks") or {}
    ch = [x for x in dc.get("checks") or [] if isinstance(x, dict)]
    bul = [_b(x.get("message"), _erc_refleri(x), "hata" if x.get("severity") == "error" else "uyarı")
           for x in ch]
    tek = [n for n, x in g.b.nets.items() if len(x.connections) == 1]
    if tek:
        bul.append(_b(f"Tek bağlantılı net: {_liste(tek)}", tek, "uyarı"))
    un = (g.bj.get("signal_review") or {}).get("unconnected_pins") or []
    if un:
        bul.append(_b(f"Bağlantısız entegre pini: {len(un)}", [u.get("refdes") for u in un if isinstance(u, dict)],
                      "uyarı"))
    kanit = [f"design_checks: {dc.get('counts')}", "nets[].connections", "signal_review.unconnected_pins"]
    if bul:
        return S(f"ERC/netlist: {len(ch)} bulgu, {len(tek)} tek bağlantılı net, {len(un)} bağlantısız pin "
                 "(her birine gerekçe yazılmalı)", bul, kanit)
    return T("ERC bulgusu yok; tek bağlantılı net ve bağlantısız pin yok (refdes tekilliği netlist okunurken "
             "zorunlu)", kanit)


@deg("nc_pinleri")
def _nc(g: _Bag, s):
    un = [u for u in (g.bj.get("signal_review") or {}).get("unconnected_pins") or [] if isinstance(u, dict)]
    bos_giris = g.td("TD.BOS_GIRIS")
    bagl = g.td_pin_k("TD.BAGLANMAMALI")
    bul = [_b(x.get("mesaj"), x.get("parcalar") or [], x.get("seviye") or "uyarı") for x in bos_giris]
    bul += [_b(f"{x.get('refdes')}.{x.get('pin')} ({x.get('ad')}): datasheet'e göre bağlanmamalı, "
               f"bulunan {x.get('bulunan')}", [x.get("refdes")], "hata") for x in bagl]
    isimsiz = [f"{u.get('refdes')}.{u.get('pin')}" for u in un
               if not re.match(r"^(NC|DNC|N/?C|RSVD|RESERVED)", str(u.get("name") or ""), re.I)]
    if isimsiz:
        bul.append(_b(f"NC/DNC adı taşımayan bağlantısız pinler: {_liste(isimsiz)}",
                      [x.split(".")[0] for x in isimsiz], "uyarı"))
    if bul:
        return S("Bağlantısız/yanlış bağlı pinler", bul, ["signal_review.unconnected_pins", "tasarim_dogrulama"])
    return T((f"{len(un)} bağlantısız pin, hepsi NC/DNC adlı" if un else "Bağlantısız entegre pini yok")
             + "; datasheet'e göre bağlanmaması gereken pin bağlı değil",
             ["signal_review.unconnected_pins", "tasarim_dogrulama.pin_denetimi"])


@deg("kutuphane")
def _kutuphane(g: _Bag, s):
    bul = []
    for ref, d in sorted(g.pd.items()):
        for p in d.get("pinler") or []:
            if p.get("uyusmazlik"):
                bul.append(_b(f"{ref}.{p['pin']}: {p['uyusmazlik']}", [ref], "hata"))
    kut = []
    for c in g.b.components.values():
        if (c.type or "") in ("Diode", "LED"):
            adlar = {str(p.name or "").upper() for p in c.pins}
            if not adlar & {"A", "K", "ANODE", "CATHODE", "C", "+", "-"}:
                kut.append(c.refdes)
    if kut:
        bul.append(_b(f"Pin adlarından anot/katot okunamayan diyot/LED: {_liste(sorted(kut))} — polarite "
                      "kütüphaneden doğrulanmalı", kut, "bilgi"))
    kanit = ["parca_dosyalari[].pinler[].uyusmazlik (IC veritabanı pin tablosu ↔ netlist)"]
    if any(x["seviye"] == "hata" for x in bul):
        return S("Sembol pin adı datasheet ile uyuşmuyor", bul, kanit)
    return B("IC veritabanı kaydı olan entegrelerde pin adı uyuşmazlığı yok; kaydı olmayan entegreler ve "
             "kutuplu kondansatör yönü mühendis kontrolü ister", kanit, bul)


# ============================================================ konnektör ve arayüz
@deg("programlama")
def _programlama(g: _Bag, s):
    prog = [c for c in g.icler() if (c.type or "") in _PROG_TIP]
    if not prog:
        return U("Programlanabilir eleman (MCU/FPGA/CPLD) yok")
    bul, ok, pinsiz = [], [], []
    for c in prog:
        pinler = [p for p in c.pins if p.name and _JTAG.match(p.name) and p.net]
        if not pinler:
            pinsiz.append(c.refdes)
            continue
        erisim = []
        for p in pinler:
            hedef = [x.refdes for x, _q in g.baglantilar(p.net) if (x.type or "") == "Connector" or g.tp_mi(x)]
            for r in g.iki_uclu(p.net, {"Resistor"}):
                d = g.diger(r, p.net)
                if d and not g.ray_mi(d) and d not in g.ground:
                    hedef += [x.refdes for x, _q in g.baglantilar(d) if (x.type or "") == "Connector" or g.tp_mi(x)]
            if hedef:
                erisim.append(f"{p.name}→{'/'.join(sorted(set(hedef)))}")
        if len(erisim) >= max(2, len(pinler) // 2):
            ok.append(f"{c.refdes}: {_liste(erisim, 6)}")
        else:
            bul.append(_b(f"{c.refdes} ({c.type}): programlama pinlerinin çoğu konnektöre/TP'ye çıkmıyor "
                          f"(erişilen: {_liste(erisim, 6) or 'yok'})", [c.refdes], "uyarı"))
    if bul:
        return S("Programlama erişimi eksik", bul, ok)
    if pinsiz and not ok:
        return V(f"{_liste(pinsiz)}: netlistte programlama/debug pini (TCK/TMS/SWDIO/BOOT…) adıyla bulunamadı — "
                 "sembol pin listesi eksik olabilir, şematikten kontrol edin")
    return B("Programlama pinleri konnektöre/TP'ye çıkıyor: " + "; ".join(ok)
             + (f"; pin adıyla bulunamayan: {_liste(pinsiz)}" if pinsiz else ""), ["pin adları + bağlantı izleme"]) \
        if pinsiz else T("Programlama pinleri konnektöre/TP'ye çıkıyor: " + "; ".join(ok), ["pin adları + bağlantı izleme"])


@deg("esd")
def _esd(g: _Bag, s):
    if not g.konn:
        return V("Konnektör pinout analizi yok")
    kor, korsuz = 0, []
    for k in g.konn:
        for p in k.get("pinler") or []:
            if p.get("yon") == "toprak" or p.get("sinif") == "ground":
                continue
            if p.get("koruma"):
                kor += 1
            else:
                korsuz.append(f"{k.get('konnektor')}.{p.get('pin')} ({p.get('net')})")
    if korsuz:
        return S(f"{len(korsuz)} dış pinde ESD/aşırı gerilim koruması bulunamadı ({kor} pin korumalı)",
                 [_b(f"Korumasız dış pin: {_liste(korsuz, 20)}", [x.split(".")[0] for x in korsuz])],
                 ["sistem_analizi.konnektorler[].pinler[].koruma"])
    return B(f"Dış pinlerin hepsinde koruma elemanı var ({kor} pin); standoff gerilimi ve kapasitans uygunluğu "
             "datasheet ile kontrol edilmeli", ["sistem_analizi.konnektorler"])


@deg("konnektor_akim")
def _konnektor_akim(g: _Bag, s):
    if not g.konn:
        return V("Konnektör pinout analizi yok")
    yuk = {x.get("net"): x for x in (g.bj.get("electrical") or {}).get("rail_budget") or []}
    satir, bul = [], []
    for k in g.konn:
        pins = k.get("pinler") or []
        guc: dict = {}
        for p in pins:
            if p.get("yon") == "güç":
                guc.setdefault(p["net"], []).append(p["pin"])
        gnd = [p["pin"] for p in pins if p.get("yon") == "toprak"]
        for n, pl in guc.items():
            i = (yuk.get(n) or {}).get("i_max_total_ma")
            satir.append(f"{k.get('konnektor')}: {n} {len(pl)} pin, dönüş {len(gnd)} pin"
                         + (f", yük ≤ {i:g} mA" if i else ""))
            if gnd and len(pl) > len(gnd):
                bul.append(_b(f"{k.get('konnektor')}: {n} için {len(pl)} güç pini, dönüş için {len(gnd)} pin",
                              [k.get("konnektor"), n], "uyarı"))
    if not satir:
        return U("Konnektörlerde güç pini yok")
    return B("Pin başına akım değeri konnektör datasheet'inden alınmalı: " + "; ".join(satir),
             ["sistem_analizi.konnektorler", "electrical.rail_budget"], bul)


@deg("sasi")
def _sasi(g: _Bag, s):
    kalip = re.compile(r"SHIELD|SHELL|CHASSIS|CHS|SASI|ŞASİ|PE\b|FGND|EARTH", re.I)
    netler = sorted(n for n in g.b.nets if kalip.search(n))
    shell = [(c.refdes, p.pin, p.name, p.net) for c in g.b.components.values() if (c.type or "") == "Connector"
             for p in c.pins if p.name and kalip.search(p.name)]
    if not netler and not shell:
        return V("Şasi/shell neti ya da konnektör shell pini adıyla bulunamadı — topraklama şematikte belli değil")
    bul = [_b(f"{r}.{pin} ({ad}) doğrudan sinyal toprağı {n}'e bağlı — topraklama kuralına göre kontrol edin",
              [r, n], "bilgi") for r, pin, ad, n in shell if n in g.ground]
    return B(f"Şasi netleri: {_liste(netler) or 'yok'}; shell pinleri: "
             + (_liste([f'{r}.{p}→{n}' for r, p, _a, n in shell]) or "yok"), ["nets", "konnektör pin adları"], bul)


@deg("konnektor_hizli")
def _konnektor_hizli(g: _Bag, s):
    hizli = re.compile(r"LVDS|USB|ETH|MDI|HDMI|SDI|PCIE|SATA|CLK|_P$|_N$", re.I)
    sat = []
    for k in g.konn:
        h = [p["net"] for p in k.get("pinler") or [] if p.get("net") and hizli.search(p["net"])]
        if h:
            sat.append(f"{k.get('konnektor')}: {_liste(h)}")
    if not sat:
        return U("Konnektörlere çıkan yüksek hızlı hat (adından) bulunamadı")
    return B("Konnektöre çıkan yüksek hızlı hatlar: " + "; ".join(sat), ["sistem_analizi.konnektorler"])


@deg("yalitim")
def _yalitim(g: _Bag, s):
    izo = [c.refdes for c in g.b.components.values()
           if (c.type or "") == "Transformer" or re.search(r"ISO|ADUM|SI86|SI84|IL7|HCPL|ACPL|TLP|PC817|"
                                                           r"DCDC|R\d?05|MEJ|NME", (c.manufacturer_pn or c.value or ""), re.I)]
    if not izo:
        return U("Yalıtım bariyeri (izolatör, optokuplör, yalıtımlı DC-DC, trafo) bulunamadı")
    gnd = sorted(g.ground)
    if len(gnd) < 2:
        return S("Yalıtım elemanı var ama tek toprak neti", [_b(f"Yalıtım elemanları {_liste(izo)}; toprak netleri: "
                                                                f"{_liste(gnd)} — iki taraf ayrılmamış", izo + gnd, "hata")],
                 ["nets.class=ground"])
    return B(f"Yalıtım elemanları: {_liste(izo)}; toprak netleri: {_liste(gnd)} (birleşmedikleri netlistte ayrı "
             "net olmalarıyla görülüyor; yalıtılmış tarafın beslemesi mühendis kontrolü)", ["nets.class=ground"])


# ============================================================ güç girişi
@deg("guc_girisi")
def _guc_girisi(g: _Bag, s):
    girisler = [r for r in g.rails.values() if r.get("dis_kaynak")]
    if not girisler:
        return V("Konnektörden giren güç rayı bulunamadı")
    bl = (g.bj.get("kart_ozeti") or {}).get("blok_islevleri") or []
    kor_txt = " ".join(" ".join(b.get("ayrinti") or []) for b in bl if b.get("tur") in ("power_input", "giris"))
    roller = " ".join(c.role or "" for c in g.b.components.values())
    var = {"ters polarite": bool(re.search(r"ters polarite", kor_txt + roller, re.I)),
           "sigorta/PTC": any((c.type or "") == "Fuse" or refdes_prefix(c.refdes) in ("F", "PTC")
                              for c in g.b.components.values()),
           "TVS/aşırı gerilim": bool(re.search(r"TVS|aşırı gerilim|surge", kor_txt + roller, re.I))}
    eksik = [k for k, v in var.items() if not v]
    kanit = ["dogrulanmis_raylar (konnektör girişi)", "kart_ozeti.blok_islevleri (güç girişi koruma)",
             "Giriş rayları: " + _liste(r["net"] for r in girisler)]
    if eksik:
        return S("Güç girişinde eksik koruma: " + ", ".join(eksik),
                 [_b(f"Bulunamadı: {k}", [r["net"] for r in girisler]) for k in eksik], kanit)
    return B("Ters polarite, sigorta/PTC ve TVS bulundu; değerlerin giriş koşullarıyla karşılaştırması parça "
             "dosyalarındaki çalışma sınırlarında", kanit)


@deg("disari_guc")
def _disari_guc(g: _Bag, s):
    uretilen = {n for n, r in g.rails.items() if r.get("uretici") and not r.get("dis_kaynak")}
    bul, ok = [], []
    for k in g.konn:
        for p in k.get("pinler") or []:
            if p.get("yon") == "güç" and p.get("net") in uretilen:
                ad = f"{k.get('konnektor')}.{p.get('pin')} ({p['net']})"
                if p.get("koruma"):
                    ok.append(ad)
                else:
                    bul.append(_b(f"Kartta üretilen {p['net']} rayı {ad} ile dışarı çıkıyor; sigorta/akım sınırlı "
                                  "anahtar görünmüyor", [k.get("konnektor"), p["net"]]))
    if not bul and not ok:
        return U("Kart dışına güç veren konnektör pini yok")
    if bul:
        return S(f"{len(bul)} dış güç çıkışında kısa devre koruması yok", bul, ["sistem_analizi.konnektorler"])
    return T("Dışarı çıkan güç hatları korumalı: " + _liste(ok), ["sistem_analizi.konnektorler"])


# ============================================================ güç bütçesi
@deg("guc_butcesi")
def _guc_butcesi(g: _Bag, s):
    rb = [x for x in (g.bj.get("electrical") or {}).get("rail_budget") or [] if isinstance(x, dict)]
    if not rb:
        return V("Ray akım bütçesi yok (entegrelerin IC veritabanında akım verisi yok)")
    sinir = g.pol["regulator_akim"]
    bul, sat = [], []
    for x in rb:
        cap, imax = x.get("regulator_capacity_ma"), x.get("i_max_total_ma")
        eksik = (x.get("consumers") or 0) - (x.get("consumers_with_data") or 0)
        sat.append(f"{x.get('net')}: yük ≤ {imax} mA / kapasite "
                   + (f"{cap:g} mA ({x.get('regulator')})" if cap else "bilinmiyor (regülatör kaydında akım verisi yok)")
                   + (f", {eksik} tüketicinin verisi yok" if eksik else ""))
        if cap and imax and imax > cap * sinir:
            bul.append(_b(f"{x.get('net')}: azami yük {imax:g} mA > kapasite {cap:g} mA × {sinir:g} "
                          f"({g.pol_kaynak})", [x.get("net"), x.get("regulator")], "hata" if imax > cap else "uyarı"))
    if bul:
        return S("Regülatör kapasitesi derating payını karşılamıyor", bul, ["electrical.rail_budget"] + sat)
    return B("Güç bütçesi: " + "; ".join(sat) + f" — sınır %{sinir * 100:.0f} ({g.pol_kaynak}); verisi olmayan "
             "tüketiciler eklenmeli", ["electrical.rail_budget"])


@deg("guc_sirasi")
def _guc_sirasi(g: _Bag, s):
    gs = g.sis.get("guc_siralamasi") or {}
    prog = [c.refdes for c in g.icler() if (c.type or "") in ("FPGA", "CPU", "SoC", "DSP")]
    et = gs.get("etkinlestirme") or []
    kad = gs.get("kademeler") or {}
    kanit = ["sistem_analizi.guc_siralamasi"] + [f"kademe {k}: {_liste(v)}" for k, v in sorted(kad.items())] + \
        [f"{e.get('regulator')}.{e.get('pin')} ← {e.get('kaynak')}" for e in et]
    if not prog:
        return B("FPGA/işlemci (çok raylı) yok; açılış kademeleri bilgi için listelendi", kanit)
    dogrudan = [e for e in et if "doğrudan" in str(e.get("kaynak"))]
    if dogrudan and len(dogrudan) == len(et) and len(et) > 1:
        return S("Bütün regülatörlerin EN'i doğrudan giriş rayına bağlı — sıralama yok",
                 [_b(f"{e.get('regulator')} EN doğrudan {e.get('net')}", [e.get("regulator")]) for e in dogrudan], kanit)
    return B(f"{_liste(prog)} için datasheet sıralama gereksinimi EN/PG zinciriyle karşılaştırılmalı", kanit)


@deg("dekuplaj")
def _dekuplaj(g: _Bag, s):
    bul, sat = [], []
    for c in g.icler():
        # besleme GİRİŞİ pinleri: power_in ya da güç netinde olup entegrenin kendi
        # çıkışı (power_out) olmayan pinler — her besleme neti ayrı denetlenir
        cikis = {p.net for p in c.pins if (p.pintype or "") == "power_out"}
        guc_pin = [p for p in c.pins if p.net and p.net not in g.ground and p.net not in cikis and
                   ((p.pintype or "") == "power_in" or (p.net in g.power and (p.pintype or "") not in
                                                         ("input", "output", "open_drain")))]
        if not guc_pin:
            continue
        netler = sorted({p.net for p in guc_pin})
        say = []
        for n in netler:
            caplar = sorted({x.refdes for x in g.iki_uclu(n, {"Capacitor"}) if g.diger(x, n) in g.ground})
            pin_n = sum(1 for p in guc_pin if p.net == n)
            say.append(f"{n}: {pin_n} pin / {len(caplar)} C")
            if not caplar:
                bul.append(_b(f"{c.refdes} besleme pini ({n}) — rayda toprağa kondansatör yok", [c.refdes, n], "hata"))
        sat.append(f"{c.refdes}: " + ", ".join(say))
    for x in g.td("TB.MIN_C"):
        bul.append(_b(x.get("mesaj"), x.get("parcalar") or [], "hata"))
    for x in g.td_pin_k("TD.TOPRAK_C", "TD.ELEMAN"):
        if "C" in str(x.get("beklenen")):
            bul.append(_b(f"{x.get('refdes')}.{x.get('pin')} ({x.get('ad')}): beklenen {x.get('beklenen')}, "
                          f"bulunan {x.get('bulunan')}", [x.get("refdes")], "uyarı"))
    if bul:
        return S("Dekuplaj eksik/yetersiz", bul, ["tasarim_dogrulama", "rail kondansatörleri"] + sat[:30])
    return B("Her entegrenin rayında kondansatör var; pin başına adet ve değer datasheet önerisiyle "
             "karşılaştırılmalı: " + "; ".join(sat[:15]), ["netlist", "tasarim_dogrulama.pin_denetimi"])


@deg("fb_cikis")
def _fb_cikis(g: _Bag, s):
    kay = [k for k in g.tol if k.get("tur") == "regülatör çıkışı"]
    if not kay:
        return U("Ayarlanabilir (FB bölücülü) regülatör yok ya da tolerans hesabı yapılamadı")
    elek = {d.get("refdes"): d for d in (g.bj.get("electrical") or {}).get("devices") or []}
    bul, sat = [], []
    for k in kay:
        ray = k.get("rail")
        sat.append(f"{k.get('entegre')} → {ray}: {k.get('min')}–{k.get('max')} V ({k.get('hesap')})")
        for ref, d in elek.items():
            for sp in d.get("supplies") or []:
                if ray in (sp.get("nets") or []):
                    vmin, vmax = sp.get("v_min"), sp.get("v_max")
                    if (vmin is not None and k.get("min") is not None and k["min"] < vmin) or \
                            (vmax is not None and k.get("max") is not None and k["max"] > vmax):
                        bul.append(_b(f"{ray} en kötü durum {k.get('min')}–{k.get('max')} V, {ref} {sp.get('name')} "
                                      f"aralığı {vmin}–{vmax} V dışına taşıyor", [ray, ref, k.get("entegre")], "hata"))
    if bul:
        return S("FB çıkışının en kötü durum aralığı yükün aralığını aşıyor", bul, ["tolerans.kayitlar"] + sat)
    return T("FB çıkışlarının en kötü durum aralığı, verisi olan yüklerin besleme aralığında: " + "; ".join(sat),
             ["tolerans.kayitlar", "electrical.devices"])


@deg("termal")
def _termal(g: _Bag, s):
    t = [x for x in g.sis.get("termal") or [] if isinstance(x, dict)]
    if not t:
        return V("Termal hesap yok (lineer regülatör / yük akımı / θJA verisi yok)")
    bul = [_b(f"{x.get('eleman')}: {x.get('uyari')} ({x.get('hesap')})", [x.get("eleman")], "hata")
           for x in t if x.get("uyari")]
    sat = [f"{x.get('eleman')}: {x.get('hesap')}" for x in t]
    if bul:
        return S("Regülatör güç kaybı paket sınırını zorluyor", bul, sat)
    return T("Hesaplanan regülatörlerde Tj sınırın altında: " + "; ".join(sat), ["sistem_analizi.termal"])


def _sinir_bul(g, kalip, sadece_ic=None):
    yanlis, dogru, bilinmez = [], [], []
    for ref, d in sorted(g.pd.items()):
        if sadece_ic is not None and (d.get("kategori") == "entegre") != sadece_ic:
            continue
        for k in d.get("calisma_sinirlari") or []:
            if not re.search(kalip, k.get("parametre", "")):
                continue
            satir = (ref, k)
            {True: dogru, False: yanlis, None: bilinmez}[k.get("sinir_icinde")].append(satir)
    return yanlis, dogru, bilinmez


def _sinir_metni(ref, k):
    mn, mx = k.get("min"), k.get("maks")
    ar = f"{mn}…{mx}" if mn is not None and mx is not None else (f"≤ {mx}" if mx is not None else f"≥ {mn}")
    return f"{ref} {k['parametre']}: kart {k.get('kart_degeri')} {k.get('birim', '')}, sınır {ar} {k.get('birim', '')}"


@deg("besleme_araligi")
def _besleme_araligi(g: _Bag, s):
    y, d, bz = _sinir_bul(g, r"besleme gerilimi|VDD|VCC|VIN|PVDD|IN\)", sadece_ic=True)
    bul = [_b(_sinir_metni(r, k), [r], "hata") for r, k in y]
    kanit = ["parca_dosyalari[].calisma_sinirlari", f"denetlenen {len(d) + len(y)}, verisi eksik {len(bz)}"]
    if bul:
        return S(f"{len(y)} besleme sınır dışı", bul, kanit)
    if not d:
        return V("Hiçbir entegrenin besleme aralığı verisi yok (IC veritabanı)")
    return B(f"{len(d)} besleme pini datasheet aralığında (nominal ray gerilimiyle); ripple/transient payı ve "
             f"verisi olmayan {len(bz)} kayıt mühendis kontrolü", kanit)


@deg("regulator_giris")
def _regulator_giris(g: _Bag, s):
    regs = [r.get("refdes") for r in (g.bj.get("power_tree") or {}).get("regulators") or []]
    if not regs:
        return U("Regülatör yok")
    bul, sat = [], []
    for ref in regs:
        for k in g.sinirlar(ref):
            if re.search(r"\b(IN|VIN|PVIN|VCC)\b", k.get("parametre", "")):
                sat.append(_sinir_metni(ref, k))
                if k.get("sinir_icinde") is False:
                    bul.append(_b(_sinir_metni(ref, k), [ref], "hata"))
    if bul:
        return S("Regülatör girişi sınır dışı", bul, sat)
    if not sat:
        return V("Regülatörlerin giriş pini aralığı verisi yok")
    return B("Nominal girişte aralıkta: " + "; ".join(sat) + " — transient ve en düşük giriş/dropout mühendis "
             "kontrolü", ["parca_dosyalari[].calisma_sinirlari"])


def _smps(g):
    """Anahtarlamalı regülatörler: çıkış yolunda bobin olan ya da SW/LX/PH pini olan entegreler."""
    out = []
    for c in g.icler():
        sw = [p for p in c.pins if p.name and re.match(r"^(SW|LX|PH|PHASE|BST|BOOT)\d*$", p.name, re.I) and p.net]
        if any(x.type in ("Inductor",) for p in sw for x in g.iki_uclu(p.net)):
            out.append(c)
    return out


@deg("smps_giris")
def _smps_giris(g: _Bag, s):
    sm = _smps(g)
    if not sm:
        return U("Anahtarlamalı güç çevirici bulunamadı (SW/LX pini + bobin)")
    sat, bul = [], []
    for c in sm:
        vin = [p.net for p in c.pins if p.name and re.match(r"^(VIN|PVIN|IN|VCC)\d*$", p.name, re.I) and p.net]
        for n in vin:
            caps = [x.refdes for x in g.iki_uclu(n, {"Capacitor"}) if g.diger(x, n) in g.ground]
            fb = [x.refdes for x in g.iki_uclu(n, {"FerriteBead", "Inductor"})]
            sat.append(f"{c.refdes} {n}: giriş C {_liste(caps) or 'yok'}, filtre {_liste(fb) or 'yok'}")
            if not caps:
                bul.append(_b(f"{c.refdes} giriş rayı {n}'de kondansatör yok", [c.refdes, n], "hata"))
    if bul:
        return S("SMPS girişinde kondansatör eksik", bul, sat)
    return B("; ".join(sat) + " — değerler ve filtre rezonansı datasheet ile kontrol edilmeli", ["netlist"])


# ============================================================ lojik ve sinyal
@deg("lojik_seviye")
def _lojik(g: _Bag, s):
    sv = g.td("TD.SEVIYE")
    gecis = (g.sis.get("seviye_haritasi") or {}).get("gecisler") or []
    bul = [_b(x.get("mesaj"), x.get("parcalar") or [], x.get("seviye") or "uyarı") for x in sv]
    alan = (g.sis.get("seviye_haritasi") or {}).get("alanlar") or {}
    kanit = ["sistem_analizi.seviye_haritasi", "tasarim_dogrulama TD.SEVIYE",
             "Gerilim alanları: " + "; ".join(f"{k}: {len(v)} net" for k, v in alan.items())]
    if bul:
        return S("Gerilim alanları arasında seviye uyumsuzluğu", bul, kanit)
    if len(alan) <= 1 and not gecis:
        return T("Tek lojik gerilim alanı; alanlar arası geçiş yok", kanit)
    return B(f"{len(gecis)} alan geçişi; datasheet VOH/VIH verisiyle uyumsuzluk bulunmadı (verisi olmayan pinler "
             "mühendis kontrolü)", kanit + [str(x)[:120] for x in gecis[:10]])


@deg("cikis_akimi")
def _cikis_akimi(g: _Bag, s):
    sat = []
    for c in g.ledler():
        e = g.el.get(c.refdes) or {}
        if e.get("i_a"):
            sat.append(f"{c.refdes}: {e['i_a'] * 1e3:.3g} mA")
    if not sat:
        return V("Entegre pininden sürülen yük akımı hesaplanamadı (LED/yük akımı yok)")
    return B("Hesaplanan yük akımları: " + "; ".join(sat) + " — sürücü pininin IOH/IOL ve bank toplam limiti "
             "datasheet'ten karşılaştırılmalı", ["eleman_analizi"])


def _hat_turu(g):
    """CAN / RS-485 / RS-422 / LVDS alıcı-vericileri ve bus netleri."""
    kalip = re.compile(r"TCAN|SN65HVD|MCP25\d\d|TJA\d|ISO1050|MAX3?48\d|ADM\d{3,4}|THVD|LTC28\d\d|"
                       r"DS90|SN65LVDS|MAX9\d\d|AM26|DS26|SP3\d\d", re.I)
    out = []
    for c in g.icler():
        if kalip.search(c.manufacturer_pn or c.value or ""):
            bus = [p.net for p in c.pins if p.name and re.match(r"^(CANH|CANL|CAN_H|CAN_L|A|B|Y|Z|"
                                                                r"OUT[+-]?|IN[+-]?|D[+-]|R[+-]|RIN\w*|DOUT\w*)$",
                                                                p.name, re.I) and p.net]
            out.append((c, bus))
    return out


@deg("terminasyon")
def _terminasyon(g: _Bag, s):
    hat = _hat_turu(g)
    term = (g.crit.get("terminations") or [])
    if not hat and not term:
        return U("Sonlandırma gerektiren hat (CAN/RS-485/RS-422/LVDS alıcı-vericisi) bulunamadı")
    bul, sat = [], [f"{t.get('refdes')} {t.get('standard') or t.get('kind')} ({_liste(t.get('nets') or [])})"
                    for t in term]
    for c, bus in hat:
        ciftler = []
        for i, a in enumerate(bus):
            for b in bus[i + 1:]:
                rr = [r for r in g.iki_uclu(a, {"Resistor"}) if g.diger(r, a) == b]
                if rr:
                    ciftler.append(f"{a}–{b}: {_liste(f'{r.refdes} {r.value}' for r in rr)}")
        if ciftler:
            sat.append(f"{c.refdes}: " + "; ".join(ciftler))
        else:
            bul.append(_b(f"{c.refdes} ({c.manufacturer_pn or c.value}) bus netleri {_liste(bus)} arasında sonlandırma "
                          "direnci yok (kart hat ucundaysa gerekli)", [c.refdes] + bus, "uyarı"))
    if bul:
        return S("Sonlandırma eksik olabilir", bul, ["critical.terminations"] + sat)
    return B("Sonlandırmalar: " + ("; ".join(sat) or "—") + " — değer ve uç konumu standartla kontrol edilmeli",
             ["critical.terminations"])


@deg("saat_fanout")
def _saat_fanout(g: _Bag, s):
    saat = [x for x in g.sis.get("saat_agaci") or [] if isinstance(x, dict)]
    sat, bul = [], []
    for x in saat:
        t = x.get("tuketen_pinler") or []
        sat.append(f"{x.get('kaynak')} ({x.get('rol')}) → {_liste(t)}")
        if len(t) > 2 and x.get("tur") != "kristal":
            bul.append(_b(f"{x.get('kaynak')} saati {len(t)} alıcıya dağılıyor — buffer/seri direnç değerlendirmesi",
                          [x.get("kaynak")], "bilgi"))
    seri = [t for t in g.crit.get("terminations") or [] if "seri" in str(t.get("kind"))]
    sat += [f"seri sonlandırma {t.get('refdes')} ({_liste(t.get('nets') or [])})" for t in seri]
    if not sat:
        return U("Saat kaynağı/hızlı hat bulunamadı")
    return B("; ".join(sat), ["sistem_analizi.saat_agaci", "critical.terminations"], bul)


@deg("acik_drenaj")
def _acik_drenaj(g: _Bag, s):
    ad = g.td("TD.ACIK_DRENAJ")
    i2c = [x for x in (g.bj.get("design_checks") or {}).get("checks") or [] if "pull" in str(x.get("id"))]
    bul = [_b(x.get("mesaj"), x.get("parcalar") or [], "hata") for x in ad]
    bul += [_b(x.get("message"), [(x.get("refs") or {}).get("net")], "hata") for x in i2c]
    od = sorted({p.net for c in g.icler() for p in c.pins if p.net and
                 (p.pintype or "") in ("open_drain", "open_collector")})
    sat = [f"{n}: pull-up {_liste(f'{r} {v}' for r, _d, v in g.cekme(n)) or 'YOK'}" for n in od]
    if bul:
        return S("Açık-drenaj hatta pull-up eksik", bul, ["tasarim_dogrulama TD.ACIK_DRENAJ"] + sat)
    eksik = [n for n in od if not g.cekme(n) and n not in g.power]
    if eksik:
        return S("Açık-drenaj hatta pull-up bulunamadı",
                 [_b(f"{n}: açık-drenaj çıkış, pull-up yok", [n]) for n in eksik], sat)
    if not od:
        return B("Pin tipi açık-drenaj olarak bilinen çıkış yok (pin tipi verisi eksik olabilir); I2C/reset "
                 "hatları ayrıca listelenir", ["pintype"])
    return B("Açık-drenaj hatların hepsinde pull-up var: " + "; ".join(sat) + " — değer hız/hat kapasitesi ile "
             "kontrol edilmeli", ["pintype", "netlist"])


@deg("bos_giris")
def _bos_giris(g: _Bag, s):
    bg = g.td("TD.BOS_GIRIS") + g.td_pin_k("TD.BOS_GIRIS")
    bul = [_b(x.get("mesaj") or f"{x.get('refdes')}.{x.get('pin')} boş giriş", x.get("parcalar") or [x.get("refdes")],
              "hata") for x in bg]
    yuzen = []
    for c in g.icler():
        for p in c.pins:
            if (p.pintype or "") == "input" and p.net:
                n = g.b.nets.get(p.net)
                if n and len(n.connections) == 1:
                    yuzen.append(f"{c.refdes}.{p.pin} ({p.name})")
    if yuzen:
        bul.append(_b(f"Netinde başka bağlantı olmayan giriş pinleri: {_liste(yuzen)}",
                      [x.split(".")[0] for x in yuzen], "hata"))
    if bul:
        return S("Yüzen CMOS girişi", bul, ["tasarim_dogrulama", "pintype=input"])
    return T("Yüzen giriş pini bulunamadı (pin tipi bilinen pinlerde)", ["tasarim_dogrulama", "pintype"])


@deg("strap")
def _strap(g: _Bag, s):
    yp = g.sis.get("yapilandirma_pinleri") or []
    st = g.crit.get("straps") or []
    if not yp and not st:
        return U("Yapılandırma/strap pini bulunamadı")
    bul, sat = [], []
    for x in st:
        sat.append(f"{x.get('refdes')}.{x.get('pin_name')} = {x.get('level')}")
        if "doğrudan" in str(x.get("level")) or "güç rail" in str(x.get("level")) or "toprak" in str(x.get("level")):
            if "pull" not in str(x.get("level")):
                bul.append(_b(f"{x.get('refdes')}.{x.get('pin_name')} dirençsiz sabitlenmiş ({x.get('level')}) — "
                              "alternatif durum seçilemez", [x.get("refdes")], "bilgi"))
    return B("Strap pinleri: " + "; ".join(sat), ["critical.straps", "sistem_analizi.yapilandirma_pinleri"], bul)


@deg("i2c_adres")
def _i2c_adres(g: _Bag, s):
    yp = [x for x in g.sis.get("yapilandirma_pinleri") or [] if x.get("veri_sayfasi_adresleri") or
          any("ADD" in str(p.get("pin")).upper() or str(p.get("pin")).upper().startswith("A") for p in x.get("pinler") or [])]
    if not yp:
        return U("Adres pinli I2C cihazı bulunamadı")
    imza: dict = {}
    sat = []
    for x in yp:
        k = (x.get("parca"), tuple(sorted((p.get("pin"), str(p.get("seviye"))) for p in x.get("pinler") or [])))
        imza.setdefault(k, []).append(x.get("entegre"))
        sat.append(f"{x.get('entegre')} ({x.get('parca')}): " + ", ".join(f"{p.get('pin')}={p.get('seviye')}"
                                                                          for p in x.get("pinler") or []))
    bul = [_b(f"Aynı parça ve aynı adres pini ayarı: {_liste(v)} ({k[0]}) — aynı hattaysa adres çakışır", v, "hata")
           for k, v in imza.items() if len(v) > 1]
    if bul:
        return S("I2C adres çakışması olasılığı", bul, sat)
    return B("Adres pini ayarları: " + "; ".join(sat) + " — BRS adres listesiyle karşılaştırılmalı",
             ["sistem_analizi.yapilandirma_pinleri"])


@deg("bank_vcco")
def _bank_vcco(g: _Bag, s):
    fp = [c for c in g.icler() if (c.type or "") in ("FPGA", "CPLD")]
    if not fp:
        return U("FPGA/CPLD yok")
    sat, bul = [], []
    for c in fp:
        bank: dict = {}
        for p in c.pins:
            m = re.match(r"^VCCO_?(\w+)$", p.name or "", re.I)
            if m and p.net:
                bank[m.group(1)] = (p.net, (g.rails.get(p.net) or {}).get("nominal_v"))
        sat += [f"{c.refdes} bank {b}: {n} ({v} V)" for b, (n, v) in sorted(bank.items())]
        if not bank:
            bul.append(_b(f"{c.refdes}: VCCO pinleri adıyla bulunamadı", [c.refdes], "bilgi"))
    return B("Bank gerilimleri: " + ("; ".join(sat) or "—") + " — bankta kullanılan I/O standartları pin atama "
             "dosyasıyla karşılaştırılmalı", ["pin adları VCCO_n"], bul)


@deg("reset_guvenli")
def _reset_guvenli(g: _Bag, s):
    prog = {c.refdes for c in g.icler() if (c.type or "") in _PROG_TIP}
    if not prog:
        return U("Programlanabilir eleman yok")
    bul, sat = [], []
    for st in g.trs:
        n = st.get("drive_net")
        if not n:
            continue
        surenler = {c.refdes for c, _p in g.baglantilar(n) if c.refdes in prog}
        for r in g.iki_uclu(n, {"Resistor"}):
            d = g.diger(r, n)
            if d:
                surenler |= {c.refdes for c, _p in g.baglantilar(d) if c.refdes in prog}
        if not surenler:
            continue
        el = st.get("elements") or {}
        gs = el.get("r_pull") or g.gs_direnci(st.get("refdes"))
        if gs:
            sat.append(f"{st.get('refdes')} ({st.get('label')}) gate'i {_liste(surenler)} sürüyor; {gs} ile tanımlı")
        else:
            bul.append(_b(f"{st.get('refdes')} ({st.get('label')}) {_liste(surenler)} tarafından sürülüyor; reset "
                          "sırasında pin Hi-Z iken gate'i kapalı tutan direnç yok", [st.get("refdes")] + list(surenler)))
    for e in (g.sis.get("guc_siralamasi") or {}).get("etkinlestirme") or []:
        kaynak = str(e.get("kaynak"))
        if any(r in kaynak for r in prog):
            sat.append(f"{e.get('regulator')}.{e.get('pin')} ← {kaynak}")
    if bul:
        return S("Reset sırasında tanımsız kalabilecek kontrol hatları", bul, ["transistors.stages"] + sat)
    if not sat:
        return B("İşlemciden sürülen güç anahtarı/regülatör EN'i bulunamadı; diğer pinlerin reset durumu "
                 "datasheet ile kontrol edilmeli", ["transistors.stages"])
    return B("İşlemciden sürülen yükler tanımlı seviyede: " + "; ".join(sat), ["transistors.stages"])


@deg("fpga_var")
def _fpga_var(g: _Bag, s):
    fp = [c.refdes for c in g.icler() if (c.type or "") in ("FPGA", "CPLD")]
    return B(f"FPGA/CPLD: {_liste(fp)} — pin atama dosyası (XDC/QSF/UCF) ile karşılaştırılmalı",
             ["components"]) if fp else U("FPGA/CPLD yok")


@deg("opamp")
def _opamp(g: _Bag, s):
    if not g.ops:
        return U("Op-amp/karşılaştırıcı yok")
    sat, bul = [], []
    for d in g.ops:
        for kn in d.get("channels") or []:
            gg = kn.get("gain") or {}
            sat.append(f"{d.get('refdes')} {kn.get('label') or kn.get('config')}"
                       + (f", kazanç {gg.get('v_per_v')}" if gg.get("v_per_v") else "")
                       + (f", fc {kn.get('cutoff_hz')} Hz" if kn.get("cutoff_hz") else ""))
            for w in kn.get("warnings") or []:
                bul.append(_b(f"{d.get('refdes')}: {w}", [d.get("refdes")]))
    for x in g.td("TB.") :
        if any(r in (x.get("parcalar") or []) for r in (d.get("refdes") for d in g.ops)) and \
                re.search(r"ortak mod|common|salınım|swing", str(x.get("mesaj")), re.I):
            bul.append(_b(x.get("mesaj"), x.get("parcalar") or [], "hata"))
    if any(b["seviye"] == "hata" for b in bul):
        return S("Op-amp tasarım kriteri ihlali", bul, sat)
    return B("Op-amp katları: " + "; ".join(sat) + " — CM aralığı, slew, ofset ve gürültü datasheet ile "
             "hesaplanmalı", ["opamps.devices"], bul)


@deg("kullanilmayan_kanal")
def _kullanilmayan_kanal(g: _Bag, s):
    bul = []
    for d in g.ops:
        c = g.c(d.get("refdes"))
        if not c:
            continue
        kullanilan = len(d.get("channels") or [])
        girisler = [p for p in c.pins if p.name and re.match(r"^(IN|\+?IN|-IN|IN[A-D]?[+-]|[+-]IN[A-D]?)", p.name, re.I)]
        acik = [f"{c.refdes}.{p.pin} ({p.name})" for p in girisler if not p.net or
                len(g.b.nets[p.net].connections) == 1]
        if acik:
            bul.append(_b(f"{c.refdes}: kullanılmayan kanal girişleri açık: {_liste(acik)}", [c.refdes], "hata"))
        elif (d.get("channel_count") or 0) > kullanilan:
            bul.append(_b(f"{c.refdes}: {d.get('channel_count')} kanallı, {kullanilan} kanal analiz edildi — "
                          "kullanılmayan kanalın terminasyonu kontrol edilmeli", [c.refdes], "bilgi"))
    un = [u for u in (g.bj.get("signal_review") or {}).get("unconnected_pins") or [] if isinstance(u, dict)
          and re.search(r"IN|A\d|B\d", str(u.get("name") or ""))]
    if un:
        bul.append(_b("Bağlantısız giriş benzeri pinler: " + _liste(f"{u.get('refdes')}.{u.get('pin')}" for u in un),
                      [u.get("refdes") for u in un], "uyarı"))
    if any(b["seviye"] == "hata" for b in bul):
        return S("Kullanılmayan kanal girişleri açık", bul, ["opamps", "signal_review"])
    if not g.ops and not un:
        return U("Çok kanallı analog entegre bulunamadı")
    return B("Kullanılmayan kanal girişi açık bulunmadı" if not bul else "Kanal sayısı kontrolü",
             ["opamps", "signal_review"], bul)


# ============================================================ derating
@deg("derating")
def _derating(g: _Bag, s):
    bul, sat = [], []
    for ref, e in sorted(g.el.items()):
        tur = e.get("tur")
        if tur == "kondansatör" and e.get("gerilim_orani") is not None:
            die = str(e.get("dielektrik") or "")
            key = ("kondansator_tantal_gerilim" if "tantal" in die.lower() else
                   "kondansator_elektrolitik_gerilim" if "elektrolitik" in die.lower() else
                   "kondansator_seramik_gerilim")
            if e["gerilim_orani"] > g.pol[key]:
                bul.append(_b(f"{ref}: gerilim oranı %{e['gerilim_orani'] * 100:.0f} > %{g.pol[key] * 100:.0f} "
                              f"({key})", [ref], "hata" if e["gerilim_orani"] > 1 else "uyarı"))
            sat.append(ref)
        if tur == "direnç" and e.get("guc_orani") is not None:
            if e["guc_orani"] > g.pol["direnc_guc"]:
                bul.append(_b(f"{ref}: güç oranı %{e['guc_orani'] * 100:.0f} > %{g.pol['direnc_guc'] * 100:.0f}",
                              [ref], "hata" if e["guc_orani"] > 1 else "uyarı"))
            sat.append(ref)
        if tur in ("bobin", "ferrit", "sigorta") and e.get("i_dc_a") and (e.get("anma_akimi_a") or e.get("doyma_akimi_a")):
            mx = e.get("anma_akimi_a") or e.get("doyma_akimi_a")
            if e["i_dc_a"] / mx > g.pol["bobin_akim"]:
                bul.append(_b(f"{ref}: akım oranı %{e['i_dc_a'] / mx * 100:.0f}", [ref]))
            sat.append(ref)
    verisiz = [x for x in (g.sis.get("bom_kontrol") or {}).get("gerilim_degeri_yok_kondansator") or []]
    kanit = ["eleman_analizi", f"politika: {g.pol_kaynak}", f"denetlenen {len(sat)} eleman",
             f"gerilim değeri BOM'da olmayan kondansatör: {len(verisiz)}"]
    if bul:
        return S(f"{len(bul)} eleman derating sınırını aşıyor", bul, kanit)
    if not sat:
        return V("Derating hesabı için anma değeri (gerilim/güç/akım) bulunan eleman yok — BOM açıklamaları eksik")
    return B(f"Denetlenen {len(sat)} eleman sınır içinde; anma değeri olmayan "
             f"{len(verisiz)} kondansatör ve DC bias etkisi mühendis kontrolü", kanit)


# ============================================================ test ve debug
@deg("ray_tp")
def _ray_tp(g: _Bag, s):
    rl = [r for r in g.rails.values() if r.get("tur") != "toprak"]
    if not rl:
        return V("Ray listesi yok")
    yok = [r["net"] for r in rl if not g.tp_var(r["net"])]
    gnd_tp = any(g.tp_var(n) for n in g.ground)
    bul = [_b(f"Test noktası olmayan raylar: {_liste(yok)}", yok, "uyarı")] if yok else []
    if not gnd_tp:
        bul.append(_b("Toprak test noktası yok", sorted(g.ground)[:1], "uyarı"))
    if bul:
        return S(f"{len(yok)}/{len(rl)} rayda test noktası yok" + ("; GND TP yok" if not gnd_tp else ""), bul,
                 ["dogrulanmis_raylar", "TestPoint parçaları"])
    return B("Her rayda ve toprakta test noktası var; fiziksel erişim ve GND TP yakınlığı yerleşimle kontrol",
             ["dogrulanmis_raylar", "TestPoint parçaları"])


@deg("kritik_tp")
def _kritik_tp(g: _Bag, s):
    netler = sorted(n for n in g.b.nets if not g.ray_mi(n) and n not in g.ground and
                    (_SAAT.search(n) or _RESET.search(n) or _PG.search(n) or _HAB.search(n)))
    for i in (g.bj.get("buses") or {}).get("interfaces") or []:
        netler += [m for m in i.get("members") or [] if m not in netler]
    if not netler:
        return U("Saat/reset/PG/haberleşme hattı bulunamadı")
    yok = [n for n in netler if not g.tp_var(n)]
    if yok:
        return S(f"{len(yok)}/{len(netler)} kritik sinyalde test noktası yok",
                 [_b(f"TP'siz kritik sinyaller: {_liste(yok, 25)}", yok)], ["net adları", "buses.interfaces"])
    return T(f"{len(netler)} kritik sinyalin hepsinde test noktası var", ["net adları", "buses.interfaces"])


@deg("tp_etiket")
def _tp_etiket(g: _Bag, s):
    tps = [c for c in g.b.components.values() if g.tp_mi(c)]
    if not tps:
        return U("Test noktası yok")
    bul = []
    for c in tps:
        if refdes_prefix(c.refdes) != "TP":
            bul.append(_b(f"{c.refdes}: test noktası TP ön ekiyle başlamıyor", [c.refdes]))
        n = (c.connected_nets() or [None])[0]
        if n and _OTOMATIK_NET.search(n.lstrip("/")):
            bul.append(_b(f"{c.refdes}: bağlı net otomatik isimli ({n}) — etiket anlamsız", [c.refdes, n]))
    if bul:
        return S("Test noktası etiket/isim sorunu", bul, ["TestPoint parçaları"])
    return B(f"{len(tps)} test noktası TP ön ekli ve anlamlı netlere bağlı; silkscreen etiketi yerleşimle kontrol",
             ["TestPoint parçaları"])


@deg("jtag")
def _jtag(g: _Bag, s):
    ja = g.bj.get("jtag_analiz") or {}
    if not ja.get("present"):
        return U("JTAG zinciri yok")
    den = [x for x in ja.get("denetim") or [] if isinstance(x, dict)]
    bul = [_b(x.get("mesaj") or x.get("metin") or str(x), x.get("parcalar") or [],
              "hata" if x.get("seviye") in ("hata", "error") else "uyarı") for x in den
           if x.get("seviye") not in ("bilgi", "info")]
    if bul:
        return S("JTAG zinciri denetim bulguları", bul, ["jtag_analiz.denetim"])
    return T("JTAG zinciri denetimi temiz (sıra, TDI/TDO yönü, pull'lar, seviye)", ["jtag_analiz.denetim"])


@deg("ray_ayrilabilir")
def _ray_ayrilabilir(g: _Bag, s):
    kenar = (g.bj.get("power_tree") or {}).get("edges") or []
    ayir = {}
    for e in kenar:
        c = g.c(e.get("via"))
        if c is not None and (c.type or "") in ("Resistor", "Jumper") and (parse_r(c.value) or 0) <= 0.1:
            ayir.setdefault(e.get("to"), []).append(f"{c.refdes} ({c.value})")
    regs = {o: r.get("refdes") for r in (g.bj.get("power_tree") or {}).get("regulators") or []
            for o in r.get("outputs") or []}
    ana = sorted(n for n in g.rails if n in regs or (g.rails[n].get("ic_sayisi") or 0) >= 2)
    yok = [n for n in ana if n not in ayir]
    sat = [f"{n}: {_liste(v)}" for n, v in sorted(ayir.items())]
    if yok:
        return S(f"{len(yok)} ana rayda 0 Ω link/şönt/jumper yok",
                 [_b(f"Ayrılamayan ana raylar: {_liste(yok)}", yok)], ["power_tree.edges"] + sat)
    if not ana:
        return V("Ana ray belirlenemedi")
    return T("Ana rayların hepsi ayrılabilir: " + "; ".join(sat), ["power_tree.edges"])


@deg("tp_seri_direnc")
def _tp_seri_direnc(g: _Bag, s):
    prm = s.get("parametre") or {}
    pn, ohm = prm.get("parca_no"), prm.get("deger_ohm")
    tps = [c for c in g.b.components.values() if g.tp_mi(c)]
    if not tps:
        return U("Test noktası yok")
    bul, ok, guc = [], [], []
    for tp in tps:
        n = (tp.connected_nets() or [None])[0]
        if not n:
            continue
        if g.ray_mi(n) or n in g.ground:
            guc.append(tp.refdes)
            continue
        diger = [c for c, _p in g.baglantilar(n) if c.refdes != tp.refdes]
        rr = [c for c in diger if (c.type or "") == "Resistor" and len(c.connected_nets()) == 2]
        seri = len(diger) == 1 and rr
        if seri:
            r = rr[0]
            uy = ((pn and pn in str(r.manufacturer_pn or r.part_number or "")) or
                  (ohm and parse_r(r.value) and abs(parse_r(r.value) - ohm) <= 0.01 * ohm))
            (ok if uy else bul).append(
                f"{tp.refdes} — {r.refdes} {r.value}" if uy else
                _b(f"{tp.refdes}: seri direnç {r.refdes} {r.value} ({r.manufacturer_pn or r.part_number or 'PN yok'}) "
                   f"kurala uymuyor (beklenen {pn or ''} {ohm or ''} Ω)", [tp.refdes, r.refdes]))
        else:
            bul.append(_b(f"{tp.refdes}: sinyal hattı {n}'e doğrudan bağlı, seri direnç yok", [tp.refdes, n]))
    kanit = [f"kural: {pn} / {ohm} Ω (soru bankası parametresi)",
             f"güç rayı/toprak TP'leri (kural kapsamı netleştirilmeli): {_liste(guc) or 'yok'}"]
    if bul:
        return S(f"{len(bul)} sinyal TP'sinde kurala uygun seri direnç yok", bul, kanit + ok)
    return T(f"Sinyal TP'lerinin hepsinde kurala uygun seri direnç var: {_liste(ok)}", kanit)


# ============================================================ datasheet uygunluğu
@deg("datasheet_uygulama")
def _datasheet_uygulama(g: _Bag, s):
    td = g.bj.get("tasarim_dogrulama") or {}
    o = td.get("ozet") or {}
    uyum = [x for x in g.td_pin if x.get("sonuc") == "uyumsuz"]
    bul = [_b(f"{x.get('refdes')}.{x.get('pin')} ({x.get('ad')}): beklenen {x.get('beklenen')}, bulunan "
              f"{x.get('bulunan')} — {x.get('kanit')}", [x.get("refdes")], x.get("seviye") or "uyarı") for x in uyum]
    kanit = [f"tasarim_dogrulama.ozet: denetlenen {o.get('denetlenen_gereksinim')}, uygun {o.get('uygun')}, "
             f"uyumsuz {o.get('uyumsuz')}", f"kaydı olmayan entegre: {_liste(o.get('kayitsiz_entegre') or []) or 'yok'}"]
    if bul:
        return S(f"Datasheet uygulama gereksinimiyle {len(bul)} sapma", bul, kanit)
    return B("Datasheet pin gereksinimleriyle sapma yok; kaydı olmayan entegreler ve tipik uygulama devresinin "
             "tamamı mühendis kontrolü", kanit)


@deg("islev_ozeti")
def _islev_ozeti(g: _Bag, s):
    bl = (g.bj.get("kart_ozeti") or {}).get("blok_islevleri") or []
    if not bl:
        return V("Blok işlevleri yok")
    return B("Entegrelerin devredeki işlevi (BRS ile karşılaştırılacak): " +
             "; ".join(f"{b['ad']}: {b['islev']}" for b in bl[:12]),
             ["kart_ozeti.blok_islevleri", "BRS karşılaştırması: brs-sematik-dogrulama skill'i"])


@deg("mutlak_maks")
def _mutlak_maks(g: _Bag, s):
    y, d, bz = _sinir_bul(g, r".")
    bul = [_b(_sinir_metni(r, k), [r], "hata") for r, k in y]
    bul += [_b(x.get("mesaj"), x.get("parcalar") or [], "hata") for x in g.td("TB.PIN_MAKS")
            if x.get("mesaj") not in {b["metin"] for b in bul}]
    kanit = ["parca_dosyalari[].calisma_sinirlari", f"denetlenen {len(d) + len(y)}, verisi eksik {len(bz)}"]
    if bul:
        return S(f"{len(y)} sınır aşımı", bul, kanit)
    return B(f"{len(d)} sınır karşılaştırmasının hepsi içinde (statik DC, nominal); transient/sıcaklık en kötü "
             f"durumu ve verisi olmayan {len(bz)} kayıt mühendis kontrolü", kanit)


@deg("islev_parametre")
def _islev_parametre(g: _Bag, s):
    tb = (g.bj.get("tolerans") or {}).get("bulgular") or []
    bul = [_b(x.get("mesaj") or str(x), x.get("parcalar") or [], "uyarı") for x in tb if isinstance(x, dict)]
    dc = [ref for ref, e in g.el.items() if e.get("tur") == "kondansatör" and "DC bias" in str(e.get("not"))]
    kanit = ["tolerans.bulgular", "eleman_analizi"]
    if dc:
        kanit.append(f"DC bias etkisi olan sınıf-II seramikler: {_liste(sorted(dc))}")
    if bul:
        return S("En kötü durumda işlev parametresi yetersiz", bul, kanit)
    return B("Tolerans analizinde işlev ihlali yok; DC bias altında etkin kapasite datasheet eğrisinden "
             "kontrol edilmeli", kanit)


@deg("esikler")
def _esikler(g: _Bag, s):
    es = [k for k in g.tol if k.get("tur") in ("eşik", "referans bölücüsü")]
    if not es:
        return U("UVLO/OVP/izleme eşiği hesabı yok")
    bul, sat = [], []
    for k in es:
        sat.append(f"{k.get('entegre')}.{k.get('pin')}: {k.get('min')}–{k.get('max')} V")
        for kt in k.get("kontrol") or []:
            if re.search(r"DIŞINDA|AŞ|yetersiz|çakış|altında kal", kt, re.I):
                bul.append(_b(f"{k.get('entegre')}.{k.get('pin')}: {kt}", [k.get("entegre")], "hata"))
    bul += [_b(x.get("mesaj"), x.get("parcalar") or [], "hata") for x in g.td("TB.BOLUCU")]
    if bul:
        return S("Eşik/bölücü hesabı istenen aralıkta değil", bul, ["tolerans.kayitlar"] + sat)
    return T("Eşik hesapları tolerans dahil istenen aralıkta: " + "; ".join(sat), ["tolerans.kayitlar"])


@deg("guc_toprak_pinleri")
def _guc_toprak_pinleri(g: _Bag, s):
    k = g.td("TD.BESLEME_PINI", "TD.TOPRAK_PINI") + g.td_pin_k("TD.BESLEME_PINI", "TD.TOPRAK_PINI")
    elek = [x for x in (g.bj.get("electrical") or {}).get("checks") or [] if "unconnected" in str(x.get("id") or x.get("rule"))]
    bul = [_b(x.get("mesaj") or f"{x.get('refdes')}.{x.get('pin')}: {x.get('bulunan')}",
              x.get("parcalar") or [x.get("refdes")], "hata") for x in k]
    bul += [_b(x.get("message"), [x.get("refdes")], "hata") for x in elek]
    ep = []
    for c in g.icler():
        for p in c.pins:
            if re.match(r"^(EP|PAD|EPAD|THERMAL|PGND|GND|VSS|AGND|DGND|PowerPAD)", p.name or "", re.I) and \
                    p.net and p.net not in g.ground:
                ep.append(f"{c.refdes}.{p.pin} ({p.name}) → {p.net}")
            if (p.pintype or "") == "power_in" and not p.net:
                ep.append(f"{c.refdes}.{p.pin} ({p.name}) bağlı değil")
    if ep:
        bul.append(_b("Toprak/pad pini toprak dışında ya da güç pini açık: " + _liste(ep), [x.split(".")[0] for x in ep],
                      "hata"))
    if bul:
        return S("Güç/toprak pini bağlantı hatası", bul, ["tasarim_dogrulama", "pin adları/tipleri"])
    return T("Bütün güç pinleri bir raya, toprak/pad pinleri toprağa bağlı", ["tasarim_dogrulama", "pin adları/tipleri"])


@deg("islevsel_pinler")
def _islevsel_pinler(g: _Bag, s):
    kural = ("TD.PULLUP", "TD.BAGLANMAMALI", "TD.BOLUCU", "TD.ELEMAN")
    uy = [x for x in g.td_pin if x.get("kural") in kural and x.get("sonuc") == "uyumsuz"]
    bul = [_b(f"{x.get('refdes')}.{x.get('pin')} ({x.get('ad')}): beklenen {x.get('beklenen')}, bulunan "
              f"{x.get('bulunan')}", [x.get("refdes")], x.get("seviye") or "uyarı") for x in uy]
    yuzen = []
    for c in g.icler():
        for p in c.pins:
            if p.name and re.match(r"^(/?EN\w*|SHDN\w*|/?RESET\w*|/?RST\w*|MODE\w*|ADDR?\d*|A\d|SEL\w*|/?CS\w*|"
                                   r"/?WP|/?HOLD|PG\w*)$", p.name, re.I) and (not p.net or len(g.b.nets[p.net].connections) == 1):
                yuzen.append(f"{c.refdes}.{p.pin} ({p.name})")
    if yuzen:
        bul.append(_b("İşlevsel pin boşta: " + _liste(yuzen), [x.split(".")[0] for x in yuzen], "hata"))
    if any(b["seviye"] in ("hata",) for b in bul) or uy:
        return S("İşlevsel pin bağlantı sorunu", bul, ["tasarim_dogrulama.pin_denetimi"])
    return B("İşlevsel pinlerde datasheet gereksinimiyle uyumsuzluk ve boşta pin yok; aktif seviye mühendis kontrolü",
             ["tasarim_dogrulama.pin_denetimi"])


@deg("smps_pasif")
def _smps_pasif(g: _Bag, s):
    sm = _smps(g)
    if not sm:
        return U("Anahtarlamalı güç çevirici yok")
    sat, bul = [], []
    for c in sm:
        for p in c.pins:
            if p.name and re.match(r"^(SW|LX|PH)\d*$", p.name, re.I) and p.net:
                for L in g.iki_uclu(p.net, {"Inductor"}):
                    e = g.el.get(L.refdes) or {}
                    sat.append(f"{c.refdes} → {L.refdes} {L.value}: Isat {e.get('doyma_akimi_a')}, I {e.get('i_dc_a')}")
                    if e.get("doyma_akimi_a") is None:
                        bul.append(_b(f"{L.refdes}: doyma akımı BOM'da yok — tepe akımla karşılaştırılamıyor",
                                      [L.refdes], "bilgi"))
    return B("; ".join(sat) or "SMPS bobini bulunamadı", ["eleman_analizi"], bul)


@deg("regulator_cikis_c")
def _regulator_cikis_c(g: _Bag, s):
    mc = g.td("TB.MIN_C")
    bul = [_b(x.get("mesaj"), x.get("parcalar") or [], "hata") for x in mc]
    regs = (g.bj.get("power_tree") or {}).get("regulators") or []
    if not regs:
        return U("Regülatör yok")
    sat = []
    for r in regs:
        for o in r.get("outputs") or []:
            caps = [f"{x.refdes} {x.value}" for x in g.iki_uclu(o, {"Capacitor"}) if g.diger(x, o) in g.ground]
            sat.append(f"{r.get('refdes')} → {o}: {_liste(caps) or 'kondansatör yok'}")
    if bul:
        return S("Regülatör çıkış kapasitesi datasheet minimumunun altında", bul, sat)
    return B("Çıkış kondansatörleri: " + "; ".join(sat) + " — DC bias, ESR, ripple ve kararlılık datasheet ile",
             ["tasarim_dogrulama TB.MIN_C"])


@deg("bom_sade")
def _bom_sade(g: _Bag, s):
    vals = {}
    for c in g.b.components.values():
        if (c.type or "") == "Resistor" and c.populated:
            v = parse_r(c.value)
            if v:
                vals.setdefault(v, []).append(c.refdes)
    sirali = sorted(vals)
    gruplar = []
    i = 0
    while i < len(sirali):
        j = i
        while j + 1 < len(sirali) and sirali[j + 1] <= sirali[i] * 1.05:
            j += 1
        if j > i:
            gruplar.append(sirali[i:j + 1])
        i = j + 1
    bk = g.sis.get("bom_kontrol") or {}
    bul = [_b("Birbirine %5 yakın farklı direnç değerleri: " + " / ".join(
        f"{v:g} Ω ({_liste(vals[v], 4)})" for v in gr), [r for v in gr for r in vals[v]], "bilgi") for gr in gruplar]
    if bk.get("ayni_deger_farkli_kilif"):
        bul.append(_b(f"Aynı değer farklı kılıf: {bk['ayni_deger_farkli_kilif']}", [], "bilgi"))
    if bk.get("dnp"):
        bul.append(_b(f"DNP parçalar: {_liste(bk['dnp'])}", bk["dnp"], "bilgi"))
    tur = len({(c.type, c.value) for c in g.b.components.values()})
    return B(f"{tur} farklı tür/değer; birleştirme adayı grup: {len(gruplar)}",
             ["sistem_analizi.bom_kontrol", "direnç değer kümeleri"], bul)


@deg("pin_gerilimleri")
def _pin_gerilimleri(g: _Bag, s):
    y, d, bz = _sinir_bul(g, r"^pin ", sadece_ic=True)
    bul = [_b(_sinir_metni(r, k), [r], "hata") for r, k in y]
    kanit = ["parca_dosyalari[].calisma_sinirlari (pin çalışma aralığı / mutlak maksimum)",
             f"uygun {len(d)}, sınır dışı {len(y)}, gerilimi bilinmeyen {len(bz)}"]
    if bul:
        return S(f"{len(y)} pin gerilimi datasheet aralığı dışında", bul, kanit)
    if not d:
        return V("Pin gerilim aralığı verisi olan entegre pini yok")
    return B(f"{len(d)} pin aralıkta; gerilimi statik çözümde bilinmeyen {len(bz)} pin mühendis kontrolü", kanit)


# ============================================================ saat ve reset
@deg("kristal_yuk")
def _kristal_yuk(g: _Bag, s):
    kr = {r: e for r, e in g.el.items() if e.get("tur") == "kristal"}
    if not kr:
        return U("Kristal yok")
    bul, sat = [], []
    for r, e in sorted(kr.items()):
        cl, spec = e.get("etkin_yuk_f"), e.get("kristal_cl_f")
        if cl and spec:
            fark = (cl - spec) / spec
            sat.append(f"{r}: hesap CL {cl * 1e12:.3g} pF, kristal {spec * 1e12:.3g} pF (%{fark * 100:+.0f})")
            if abs(fark) > 0.1:
                bul.append(_b(sat[-1], [r] + (e.get("yuk_kondansatorleri") or []), "uyarı"))
        else:
            sat.append(f"{r}: " + ("kristal CL değeri BOM'da yok" if cl else "yük kondansatörü bulunamadı"))
    if bul:
        return S("Kristal yük kapasitesi uyuşmuyor", bul, sat)
    if any("yok" in x or "bulunamadı" in x for x in sat):
        return B("; ".join(sat), ["eleman_analizi (kristal)"])
    return T("; ".join(sat), ["eleman_analizi (kristal)"])


@deg("reset_esik")
def _reset_esik(g: _Bag, s):
    es = [k for k in g.tol if k.get("tur") == "eşik"]
    if not es:
        return U("Reset/izleme eşiği hesabı yok")
    bul, sat = [], []
    for k in es:
        for kt in k.get("kontrol") or []:
            sat.append(f"{k.get('entegre')}: {kt}")
            if re.search(r"DIŞINDA|<\s*en yüksek|çakış|yetersiz", kt) or ("pay" in kt and "-" in kt.split("pay")[-1][:3]):
                bul.append(_b(f"{k.get('entegre')}: {kt}", [k.get("entegre")], "hata"))
    bul += [_b(x.get("mesaj"), x.get("parcalar") or [], "hata") for x in g.td("TB.BOLUCU_BOLMUYOR")]
    if bul:
        return S("Denetleyici eşiği ray toleransıyla/entegre minimumuyla çakışıyor", bul, sat)
    return T("; ".join(sat) or "Eşik hesapları uygun", ["tolerans.kayitlar (eşik)"])


@deg("reset_hat")
def _reset_hat(g: _Bag, s):
    rn = g.crit.get("reset_network") or []
    if not rn:
        return U("Reset ağı bulunamadı")
    bul, sat = [], []
    for r in rn:
        ad = _liste(r.get("nets") or [])
        sat.append(f"{ad}: kaynak {_liste(x.get('refdes') for x in r.get('sources') or [])}, pull-up "
                   f"{_liste(x.get('refdes') for x in r.get('pullups') or []) or 'YOK'}, C "
                   f"{_liste(x.get('refdes') if isinstance(x, dict) else x for x in r.get('delay_caps') or []) or 'yok'}")
        if not r.get("pullups"):
            bul.append(_b(f"{ad}: reset hattında pull-up yok", r.get("nets") or []))
        if len(r.get("sources") or []) > 1:
            bul.append(_b(f"{ad}: birden çok reset kaynağı — çıkışlarının açık-drenaj olduğu doğrulanmalı",
                          [x.get("refdes") for x in r.get("sources") or []], "bilgi"))
    if any(b["seviye"] != "bilgi" for b in bul):
        return S("Reset hattı eksik", bul, sat)
    return T("; ".join(sat), ["critical.reset_network"]) if not bul else B("; ".join(sat), ["critical.reset_network"], bul)


@deg("reset_sure")
def _reset_sure(g: _Bag, s):
    ct = g.ic_pinleri(r"^(CT|CDELAY|TD|DELAY|SRT)$")
    if not ct:
        return V("Reset gecikme pini (CT/CDELAY) bulunamadı — gecikme sabit olabilir, datasheet'ten okunmalı")
    sat = []
    for c, p in ct:
        caps = [f"{x.refdes} {x.value}" for x in g.iki_uclu(p.net, {"Capacitor"})] if p.net else []
        sat.append(f"{c.refdes}.{p.name}: {_liste(caps) or 'kondansatör yok (en kısa gecikme)'}")
    return B("; ".join(sat) + " — gecikme = datasheet formülü × C; işlemci minimum reset süresiyle karşılaştırın",
             ["pin adları CT/CDELAY"])


@deg("pg_hat")
def _pg_hat(g: _Bag, s):
    pg = [(c, p) for c, p in g.ic_pinleri(r"^(PG|PGOOD|POK|PWRGD|PGD)\d*$")]
    if not pg:
        return U("PG çıkışı olan entegre yok")
    bul, sat = [], []
    for c, p in pg:
        if not p.net or len(g.b.nets[p.net].connections) == 1:
            bul.append(_b(f"{c.refdes}.{p.name} boşta", [c.refdes]))
            continue
        pu = g.cekme(p.net)
        hedef = [f"{x.refdes}.{q.name or q.pin}" for x, q in g.baglantilar(p.net) if x.refdes != c.refdes and g.ic_mi(x)]
        sat.append(f"{c.refdes}.{p.name} → {_liste(hedef) or 'entegre yok'}; pull-up {_liste(r for r, _d, _v in pu) or 'YOK'}")
        if not pu:
            bul.append(_b(f"{c.refdes}.{p.name} ({p.net}): pull-up yok", [c.refdes, p.net]))
    if bul:
        return S("PG hattı eksik", bul, sat)
    return T("; ".join(sat), ["pin adları PG/PGOOD"])


# ============================================================ haberleşme
@deg("uart_capraz")
def _uart_capraz(g: _Bag, s):
    tx = re.compile(r"^(U?S?ART\d*_?)?TXD?\d*$|^TX\w*$", re.I)
    rx = re.compile(r"^(U?S?ART\d*_?)?RXD?\d*$|^RX\w*$", re.I)
    bul, sat = [], []
    for n in g.b.nets:
        pins = [(c, p) for c, p in g.baglantilar(n) if g.ic_mi(c) and p and p.name]
        t = [f"{c.refdes}.{p.name}" for c, p in pins if tx.match(p.name)]
        r = [f"{c.refdes}.{p.name}" for c, p in pins if rx.match(p.name)]
        if len(t) >= 2:
            bul.append(_b(f"{n}: iki TX pini aynı nette ({_liste(t)})", [x.split(".")[0] for x in t], "hata"))
        elif len(r) >= 2 and not t:
            bul.append(_b(f"{n}: iki RX pini aynı nette, sürücü yok ({_liste(r)})", [x.split(".")[0] for x in r], "hata"))
        elif t and r:
            sat.append(f"{n}: {_liste(t)} → {_liste(r)}")
    if bul:
        return S("UART TX/RX yanlış bağlı", bul, sat)
    if not sat:
        return U("Entegreler arası UART hattı (TX/RX pin adlarıyla) bulunamadı")
    return T("TX→RX çapraz bağlantılar: " + "; ".join(sat), ["pin adları"])


@deg("cikis_cakismasi")
def _cikis_cakismasi(g: _Bag, s):
    bul = []
    for n in g.b.nets:
        if g.ray_mi(n) or n in g.ground:
            continue
        cik = [f"{c.refdes}.{p.pin} ({p.name})" for c, p in g.baglantilar(n)
               if g.ic_mi(c) and p and (p.pintype or "") in ("output", "power_out")]
        if len(cik) >= 2:
            bul.append(_b(f"{n}: birden çok push-pull çıkış: {_liste(cik)}", [x.split(".")[0] for x in cik], "hata"))
    if bul:
        return S("Çıkış çakışması", bul, ["pintype=output"])
    return T("Hiçbir sinyal netinde birden çok push-pull çıkış yok (pin tipi bilinen pinlerde)", ["pintype"])


@deg("spi_cs")
def _spi_cs(g: _Bag, s):
    cs = [(c, p) for c, p in g.ic_pinleri(r"^(/?CS|/?SS|NSS|nCS|CS_N|SPI\d*_?CS\w*)\d*$") if p.net]
    if not cs:
        return U("SPI chip-select pini bulunamadı")
    bul, sat = [], []
    for c, p in cs:
        pu = g.cekme(p.net)
        sat.append(f"{c.refdes}.{p.name} ({p.net}): pull-up {_liste(r for r, _d, _v in pu) or 'YOK'}")
        if not pu and not g.ray_mi(p.net):
            bul.append(_b(f"{c.refdes}.{p.name} ({p.net}): CS hattında pull-up yok — açılışta yüzebilir", [c.refdes, p.net]))
    if bul:
        return S("SPI CS hatlarında pull-up eksik", bul, sat)
    return B("; ".join(sat), ["pin adları CS/SS"])


@deg("i2c_pullup")
def _i2c_pullup(g: _Bag, s):
    i2c = [i for i in (g.bj.get("buses") or {}).get("interfaces") or [] if i.get("class") == "i2c"]
    if not i2c:
        return U("I2C hattı yok")
    sat, bul = [], []
    for i in i2c:
        for n in i.get("members") or []:
            for r, d, v in g.cekme(n):
                rv = parse_r(v)
                vdd = (g.rails.get(d) or {}).get("nominal_v")
                if rv and vdd:
                    rmin = (vdd - 0.4) / 0.003
                    cb100, cb400 = 1000e-9 / (0.8473 * rv), 300e-9 / (0.8473 * rv)
                    sat.append(f"{n}: {r} {v} → {d} ({vdd:g} V); izin verilen Cb: 100 kHz ≤ {cb100 * 1e12:.0f} pF, "
                               f"400 kHz ≤ {cb400 * 1e12:.0f} pF; R_min {rmin:.0f} Ω")
                    if rv < rmin:
                        bul.append(_b(f"{n}: {r} {v} < R_min {rmin:.0f} Ω (3 mA sink sınırı)", [r, n], "hata"))
    if bul:
        return S("I2C pull-up değeri sink akımı sınırını aşıyor", bul, sat)
    if not sat:
        return V("I2C pull-up'ı ya da ray gerilimi bulunamadı")
    return B("; ".join(sat) + " — hat kapasitesi (pin + iz + kablo) ile karşılaştırın", ["buses", "netlist"])


@deg("diferansiyel_hat")
def _diferansiyel_hat(g: _Bag, s):
    return _terminasyon(g, s)


@deg("usb")
def _usb(g: _Bag, s):
    usb = sorted(n for n in g.b.nets if re.search(r"USB|VBUS|D_?[PM]$|DP$|DM$", n, re.I))
    if not usb:
        return U("USB hattı yok")
    sat = []
    for n in usb:
        kor = [c.refdes for c, _p in g.baglantilar(n) if refdes_prefix(c.refdes) in ("TVS", "D", "U") and not g.ic_mi(c)
               or re.search(r"ESD|TPD|USBLC|PRTR", c.manufacturer_pn or c.value or "", re.I)]
        seri = [r.refdes for r in g.iki_uclu(n, {"Resistor", "FerriteBead"}) if g.diger(r, n) not in g.ground]
        sat.append(f"{n}: koruma {_liste(kor) or 'yok'}, seri {_liste(seri) or 'yok'}")
    yok = [x for x in sat if "koruma yok" in x]
    if yok:
        return S("USB hatlarında ESD koruması görünmüyor", [_b(x, []) for x in yok], sat)
    return B("; ".join(sat), ["net adları USB/VBUS"])


@deg("aktif_dusuk")
def _aktif_dusuk(g: _Bag, s):
    bul = []
    for c in g.icler():
        for p in c.pins:
            if p.name and p.net and re.match(r"^(/|~|n[A-Z]|.*_N$|.*#$|.*_B$)", p.name) and not g.ray_mi(p.net) \
                    and p.net not in g.ground and not re.search(r"(_N|_L|#|_B|N\d*$)|^/?N[A-Z]|^/", p.net):
                bul.append(f"{c.refdes}.{p.name} → {p.net}")
    if bul:
        return B(f"Aktif düşük pine bağlı, adında aktif düşük eki olmayan netler: {_liste(bul, 20)}",
                 ["pin adları"], [_b(_liste(bul, 40), [x.split(".")[0] for x in bul], "bilgi")])
    return T("Aktif düşük pinlerin netleri aktif düşük ekiyle adlandırılmış", ["pin adları"])


# ============================================================ analog
@deg("adc_ref")
def _adc_ref(g: _Bag, s):
    ref = g.ic_pinleri(r"^(VREF\w*|REF\w*|REFIN|REFOUT|VREF[+-])$")
    if not ref:
        return U("ADC/referans pini yok")
    sat = []
    for c, p in ref:
        if not p.net:
            continue
        caps = [f"{x.refdes} {x.value}" for x in g.iki_uclu(p.net, {"Capacitor"}) if g.diger(x, p.net) in g.ground]
        kaynak = "ray " + p.net if g.ray_mi(p.net) else "ayrı net " + p.net
        sat.append(f"{c.refdes}.{p.name}: {kaynak}; dekuplaj {_liste(caps) or 'YOK'}")
    yok = [x for x in sat if "YOK" in x]
    if yok:
        return S("Referans pininde dekuplaj yok", [_b(x, [x.split(".")[0]]) for x in yok], sat)
    return B("; ".join(sat) + " — referans doğruluğu/TC hata bütçesine konmalı", ["pin adları VREF/REF"])


@deg("adc_giris")
def _adc_giris(g: _Bag, s):
    k = [x for x in g.bj.get("devre_iddialari") or [] if x.get("tur") == "korumalı giriş"]
    if not k:
        return V("Seri R + C ile süzülen entegre girişi bulunamadı")
    return B("; ".join(f"{x['metin']}" for x in k) + " — C'nin ADC örnekle-tut kapasitesine oranı ve örnekleme "
             "süresi datasheet ile", ["devre_iddialari (korumalı giriş)"])


@deg("filtre_listesi")
def _filtre_listesi(g: _Bag, s):
    sat = []
    for d in g.ops:
        for kn in d.get("channels") or []:
            if kn.get("cutoff_hz"):
                sat.append(f"{d.get('refdes')} {kn.get('label')}: fc {kn['cutoff_hz']:g} Hz")
    for r, e in sorted(g.el.items()):
        if (e.get("rc") or {}).get("fc_hz"):
            sat.append(f"{r} RC ({e['rc'].get('direnc')}): fc {e['rc']['fc_hz']:.4g} Hz")
    if not sat:
        return U("Filtre bulunamadı")
    return B("Kesim frekansları: " + "; ".join(sat) + " — ADC örnekleme frekansı/2 ve sinyal bandıyla "
             "karşılaştırın", ["opamps", "eleman_analizi.rc"])


@deg("adc_aralik")
def _adc_aralik(g: _Bag, s):
    if not g.ops:
        return U("Analog sinyal zinciri (op-amp) yok")
    bul, sat = [], []
    for d in g.ops:
        c = g.c(d.get("refdes"))
        vb = g.besleme_v(c) if c else 0.0
        for kn in d.get("channels") or []:
            out = (kn.get("nets") or {}).get("out")
            hedef = []
            if out:
                for x, q in g.baglantilar(out):
                    if g.ic_mi(x) and x.refdes != d.get("refdes"):
                        hedef.append((x, q))
                for r in g.iki_uclu(out, {"Resistor"}):
                    dd = g.diger(r, out)
                    if dd and dd not in g.ground and not g.ray_mi(dd):
                        hedef += [(x, q) for x, q in g.baglantilar(dd) if g.ic_mi(x) and x.refdes != d.get("refdes")]
            for x, q in hedef:
                vx = g.besleme_v(x)
                sat.append(f"{d.get('refdes')} (besleme {vb:g} V) → {x.refdes}.{q.name or q.pin} (besleme {vx:g} V)")
                if vb and vx and vb > vx * 1.05:
                    bul.append(_b(f"{d.get('refdes')} {vb:g} V'tan besleniyor, çıkışı {vx:g} V beslemeli "
                                  f"{x.refdes}.{q.name or q.pin} girişine gidiyor — aşırı gerilim koruması gerekli",
                                  [d.get("refdes"), x.refdes], "hata"))
    if bul:
        return S("Op-amp çıkışı ölçen girişin beslemesini aşabilir", bul, sat)
    return B("; ".join(sat) or "Op-amp çıkışının gittiği entegre bulunamadı", ["opamps", "netlist"])


@deg("olcum_bolucu")
def _olcum_bolucu(g: _Bag, s):
    k = [x for x in g.bj.get("devre_iddialari") or [] if "düğüm" in x.get("tur", "")]
    if not k:
        return U("Entegre girişini besleyen bölücü yok")
    sat = []
    for x in k:
        h = x.get("hesap") or ""
        m = re.search(r"= ([\d.e+-]+) S", h)
        rth = (1 / float(m.group(1))) if m else None
        sat.append(x["metin"].split(";")[0] + (f"; R_th ≈ {rth:,.0f} Ω" if rth else ""))
    return B("; ".join(sat) + " — giriş kaçak akımı × R_th ve direnç toleransı hata bütçesine",
             ["devre_iddialari (bölücü/toplama düğümü)", "tolerans"])


@deg("sont")
def _sont(g: _Bag, s):
    sn = [r for r, ks in g.topo.items() if "şönt" in (ks or [])]
    if not sn:
        return U("Akım ölçme şöntü yok")
    sat = []
    for r in sn:
        c = g.c(r)
        e = g.el.get(r) or {}
        olcen = (c.role or "") if c else ""
        sat.append(f"{r} {c.value if c else ''}: {olcen}" + (f"; güç sınırı {e.get('guc_siniri_w')} W" if e.get("guc_siniri_w") else
                                                             "; güç değeri BOM'da yok"))
    return B("; ".join(sat) + " — Kelvin bağlantı yerleşimde; I²R kaybı azami yük akımıyla hesaplanmalı",
             ["topology (şönt)", "eleman_analizi"])


@deg("opamp_kararlilik")
def _opamp_kararlilik(g: _Bag, s):
    if not g.ops:
        return U("Op-amp yok")
    sat, bul = [], []
    for d in g.ops:
        for kn in d.get("channels") or []:
            out = (kn.get("nets") or {}).get("out")
            if not out:
                continue
            caps = [x for x in g.iki_uclu(out, {"Capacitor"}) if g.diger(x, out) in g.ground]
            for x in caps:
                cv = parse_c(x.value) or 0
                sat.append(f"{d.get('refdes')} çıkışı {out}: doğrudan {x.refdes} {x.value} toprağa")
                if cv >= 1e-9:
                    bul.append(_b(f"{d.get('refdes')} çıkışına doğrudan {x.refdes} {x.value} — izolasyon direnci yok, "
                                  "kararlılık datasheet kapasitif yük sınırıyla kontrol edilmeli", [d.get("refdes"), x.refdes]))
    if bul:
        return S("Op-amp çıkışında doğrudan kapasitif yük", bul, sat)
    return B("Op-amp çıkışlarında doğrudan büyük kapasitif yük yok; faz payı datasheet ile",
             ["opamps", "netlist"])


@deg("dielektrik")
def _dielektrik(g: _Bag, s):
    bul, sat = [], []
    for r, ks in sorted(g.topo.items()):
        if set(ks or []) & {"rc-filtre", "zamanlama", "kristal-yük"}:
            e = g.el.get(r) or {}
            die = str(e.get("dielektrik") or "")
            c = g.c(r)
            if not c or (c.type or "") != "Capacitor":
                continue
            sat.append(f"{r} ({'/'.join(ks)}): {die or 'dielektrik BOM’da yok'}")
            if die.upper() in ("X5R", "X7R", "X6S", "X7S", "Y5V", "Z5U"):
                bul.append(_b(f"{r} ({'/'.join(ks)}) {die} — sınıf-II seramik; değer gerilim/sıcaklıkla değişir, "
                              "C0G/NP0 önerilir", [r], "uyarı"))
    if bul:
        return S("Filtre/zamanlama kondansatöründe kararsız dielektrik", bul, sat)
    if not sat:
        return U("Filtre/zamanlama kondansatörü yok")
    return B("; ".join(sat), ["topology", "eleman_analizi.dielektrik"])


@deg("komparator")
def _komparator(g: _Bag, s):
    kp = [(d, kn) for d in g.ops for kn in d.get("channels") or []
          if "compar" in str(kn.get("config")) or d.get("kind") == "comparator"]
    if not kp:
        return U("Karşılaştırıcı katı yok")
    bul, sat = [], []
    for d, kn in kp:
        n = kn.get("nets") or {}
        his = [r.refdes for r in g.iki_uclu(n.get("out"), {"Resistor"}) if g.diger(r, n.get("out")) == n.get("in_p")] \
            if n.get("out") and n.get("in_p") else []
        sat.append(f"{d.get('refdes')}: histerezis {_liste(his) or 'yok'}")
        if not his and "compar" in str(kn.get("config")):
            bul.append(_b(f"{d.get('refdes')} karşılaştırıcısında çıkıştan IN+'ya histerezis direnci yok",
                          [d.get("refdes")]))
    if bul:
        return S("Karşılaştırıcıda histerezis yok", bul, sat)
    return B("; ".join(sat), ["opamps"])


@deg("analog_besleme")
def _analog_besleme(g: _Bag, s):
    ab = [(c, p) for c, p in g.ic_pinleri(r"^(AVDD\w*|VDDA\w*|AVCC\w*|VCCA\w*)$") if p.net]
    if not ab:
        return U("Analog besleme pini olan entegre yok")
    bul, sat = [], []
    for c, p in ab:
        dig = [x.refdes for x, q in g.baglantilar(p.net) if g.ic_mi(x) and x.refdes != c.refdes and
               q and (q.pintype or "") == "power_in" and not re.match(r"^A|VDDA|VCCA", q.name or "", re.I)]
        sat.append(f"{c.refdes}.{p.name} → {p.net}" + (f" (dijital entegreler de bu nette: {_liste(dig)})" if dig else ""))
        if dig:
            bul.append(_b(f"{c.refdes}.{p.name} dijital entegrelerle ({_liste(dig)}) aynı {p.net} netinde — "
                          "ferrit/LC ile ayrılmamış", [c.refdes, p.net] + dig))
    if bul:
        return S("Analog besleme dijital raydan ayrılmamış", bul, sat)
    return T("; ".join(sat), ["pin adları AVDD/VDDA"])


@deg("hata_butcesi")
def _hata_butcesi(g: _Bag, s):
    kay = [k for k in g.tol if k.get("tur") in ("op-amp kazancı", "referans bölücüsü", "bölücü", "eşik")]
    if not kay:
        return V("Sinyal zinciri tolerans hesabı yok")
    return B("Tolerans kayıtları: " + "; ".join(f"{k.get('tur')} {k.get('entegre') or ''}: {k.get('min')}–{k.get('max')}"
                                                for k in kay) +
             " — op-amp ofseti, referans ve ADC hatası eklenerek gereksinimle karşılaştırılmalı", ["tolerans.kayitlar"])


# ============================================================ karma sinyal
@deg("toprak_birlesim")
def _toprak_birlesim(g: _Bag, s):
    gnd = sorted(g.ground)
    if len(gnd) < 2:
        return B(f"Tek toprak neti ({_liste(gnd)}): AGND/DGND ayrımı yok — karma sinyal kartında bilinçli tercih mi, "
                 "kontrol edin", ["nets.class=ground"])
    baglar = []
    for n in gnd:
        for x in g.iki_uclu(n):
            d = g.diger(x, n)
            if d in g.ground and d > n:
                baglar.append(f"{n}–{d}: {x.refdes} ({x.type} {x.value})")
    if not baglar:
        return S("Toprak netleri arasında bağlantı elemanı yok", [_b(f"Topraklar: {_liste(gnd)} — birleşim noktası "
                                                                    "şematikte görünmüyor (yalıtım yoksa hata)", gnd)],
                 ["nets.class=ground"])
    if len(baglar) > len(gnd) - 1:
        return S("Topraklar birden çok noktada birleşiyor (toprak döngüsü riski)",
                 [_b("; ".join(baglar), gnd)], ["nets.class=ground"])
    return T("Topraklar tek noktada birleşiyor: " + "; ".join(baglar), ["nets.class=ground"])


@deg("karma_pinler")
def _karma_pinler(g: _Bag, s):
    kar = []
    for c in g.icler():
        adlar = {str(p.name or "").upper(): p for p in c.pins}
        if any(a.startswith(("AGND", "AVDD", "VDDA")) for a in adlar) and any(a.startswith(("DGND", "DVDD", "VDDD", "VDDIO"))
                                                                               for a in adlar):
            kar.append(c)
    if not kar:
        return U("Hem analog hem dijital besleme/toprak pini olan entegre yok")
    sat = []
    for c in kar:
        sat.append(f"{c.refdes}: " + ", ".join(f"{p.name}→{p.net}" for p in c.pins
                                                if re.match(r"^(AGND|DGND|AVDD|DVDD|VDDA|VDDD|VDDIO)", p.name or "", re.I)))
    return B("; ".join(sat) + " — datasheet'in topraklama/besleme önerisiyle karşılaştırın", ["pin adları"])


@deg("konnektor_komsu_analog")
def _konnektor_komsu_analog(g: _Bag, s):
    analog = set()
    for x in g.bj.get("devre_iddialari") or []:
        if x.get("tur") in ("korumalı giriş", "op-amp katı"):
            analog |= {r for r in x.get("refs") or [] if r in g.b.nets}
    bul = []
    for k in g.konn:
        pins = sorted((p for p in k.get("pinler") or [] if str(p.get("pin")).isdigit()), key=lambda p: int(p["pin"]))
        for a, b in zip(pins, pins[1:]):
            if int(b["pin"]) - int(a["pin"]) != 1:
                continue
            for x, y in ((a, b), (b, a)):
                if x.get("net") in analog and y.get("net") and (_SAAT.search(y["net"]) or _HAB.search(y["net"])):
                    bul.append(_b(f"{k.get('konnektor')}: analog {x['net']} (pin {x['pin']}) ile hızlı {y['net']} "
                                  f"(pin {y['pin']}) komşu", [k.get("konnektor")]))
    if bul:
        return S("Analog hat hızlı sinyale komşu", bul, ["sistem_analizi.konnektorler"])
    return B("Konnektörlerde analog hat–hızlı sinyal komşuluğu bulunmadı (numaralı pinlerde; çok sıralı "
             "konnektörde fiziksel komşuluk datasheet çiziminden)", ["sistem_analizi.konnektorler"])


# ============================================================ ayrık güç katları
@deg("flyback")
def _flyback(g: _Bag, s):
    end = [st for st in g.trs if (st.get("load") or {}).get("inductive")]
    if not end:
        return U("Endüktif yük süren anahtar yok")
    bul, sat = [], []
    for st in end:
        fb = (st.get("elements") or {}).get("flyback")
        y = st.get("load") or {}
        sat.append(f"{st.get('refdes')} → {y.get('refdes')} ({y.get('type')}): flyback {fb or 'YOK'}")
        if not fb:
            bul.append(_b(f"{st.get('refdes')} endüktif {y.get('refdes')} yükünü sürüyor, flyback diyotu yok",
                          [st.get("refdes"), y.get("refdes")], "hata"))
    if bul:
        return S("Endüktif yükte flyback koruması yok", bul, sat)
    return T("; ".join(sat), ["transistors.stages"])


@deg("gate_agi")
def _gate_agi(g: _Bag, s):
    mos = [st for st in g.trs if "mos" in str(st.get("polarity") or "") or "fet" in str(st.get("technology") or "")]
    if not mos:
        return U("MOSFET katı yok")
    bul, sat = [], []
    for st in mos:
        el = st.get("elements") or {}
        gs = el.get("r_pull") or g.gs_direnci(st.get("refdes"))
        sat.append(f"{st.get('refdes')}: seri {el.get('r_ctrl') or 'yok'}, G-S {gs or 'yok'}")
        if not gs:
            bul.append(_b(f"{st.get('refdes')}: gate-source pull-down yok — sürücü yüksek empedansta iken gate yüzer",
                          [st.get("refdes")]))
    if bul:
        return S("Gate ağı eksik", bul, sat)
    return T("; ".join(sat), ["transistors.stages.elements"])


@deg("mosfet_vgs")
def _mosfet_vgs(g: _Bag, s):
    mos = [st for st in g.trs if "mos" in str(st.get("polarity") or "")]
    if not mos:
        return U("MOSFET katı yok")
    sat = []
    for st in mos:
        op = st.get("operating_point") or {}
        e = g.el.get(st.get("refdes")) or {}
        sat.append(f"{st.get('refdes')} ({st.get('part')}): sürücü {op.get('v_drive')} V" +
                   ("; " + "; ".join(st.get("notes") or []) if st.get("notes") else "") +
                   (f"; {e.get('hesap')[0]}" if e.get("hesap") else ""))
    return B("; ".join(sat) + " — VGS(th) maks ve sürücü gerilimindeki RDS(on) datasheet'ten", ["transistors", "eleman_analizi"])


@deg("yarim_kopru")
def _yarim_kopru(g: _Bag, s):
    hb = [st for st in g.trs if str(st.get("config", "")).startswith("half_bridge")]
    if not hb:
        return U("Yarım köprü yok")
    bs = [r for r, ks in g.topo.items() if "bootstrap" in (ks or [])]
    sat = [f"yarım köprü: {_liste(st.get('refdes') for st in hb)}", f"bootstrap C: {_liste(bs) or 'YOK'}"]
    hs = [st for st in hb if st.get("config") == "half_bridge_high"]
    if hs and not bs:
        return S("Yüksek taraf N-MOSFET var, bootstrap kondansatörü bulunamadı",
                 [_b("Bootstrap kondansatörü yok", [st.get("refdes") for st in hs], "hata")], sat)
    return B("; ".join(sat) + " — bootstrap değeri (≥ 10·Qg/ΔV), GVDD dekuplajı ve ölü zaman datasheet ile",
             ["transistors", "topology"])


@deg("led_akim")
def _led_akim(g: _Bag, s):
    led = g.ledler()
    if not led:
        return U("LED yok")
    bul, sat = [], []
    for c in led:
        e = g.el.get(c.refdes) or {}
        rr = [r.refdes for n in c.connected_nets() for r in g.iki_uclu(n, {"Resistor"})]
        sat.append(f"{c.refdes}: akım {e['i_a'] * 1e3:.3g} mA" if e.get("i_a") else f"{c.refdes}: akım hesaplanamadı")
        if not rr:
            bul.append(_b(f"{c.refdes}: seri akım sınırlama direnci yok", [c.refdes], "hata"))
    if bul:
        return S("LED akım sınırlama direnci yok", bul, sat)
    return B("; ".join(sat) + " — LED ve sürücü pininin akım sınırıyla karşılaştırın", ["eleman_analizi"])


# ============================================================ güç (ek)
@deg("geri_besleme")
def _geri_besleme(g: _Bag, s):
    kad = (g.sis.get("guc_siralamasi") or {}).get("kademeler") or {}
    seviye = {n: int(k) for k, v in kad.items() for n in v}
    ic_ray = {}
    for c in g.icler():
        r = [p.net for p in c.pins if (p.pintype or "") == "power_in" and p.net in seviye]
        if r:
            ic_ray[c.refdes] = max(seviye[x] for x in r)
    bul = []
    for n in g.b.nets:
        if g.ray_mi(n) or n in g.ground:
            continue
        icler = {c.refdes for c, _p in g.baglantilar(n) if c.refdes in ic_ray}
        if len({ic_ray[r] for r in icler}) > 1:
            erken = [r for r in icler if ic_ray[r] == min(ic_ray[x] for x in icler)]
            gec = [r for r in icler if r not in erken]
            bul.append(_b(f"{n}: erken açılan {_liste(erken)} ile geç açılan {_liste(gec)} arasında — geç açılan "
                          "entegre girişinden beslenebilir", list(icler), "bilgi"))
    if bul:
        return B(f"{len(bul)} sinyal hattı farklı açılış kademesindeki entegreleri bağlıyor", ["guc_siralamasi"], bul)
    return T("Farklı açılış kademesindeki entegreler arasında doğrudan sinyal hattı yok", ["guc_siralamasi"])


@deg("ldo_dropout")
def _ldo_dropout(g: _Bag, s):
    regs = (g.bj.get("power_tree") or {}).get("regulators") or []
    if not regs:
        return U("Regülatör yok")
    sat = []
    for r in regs:
        for i in r.get("inputs") or []:
            for o in r.get("outputs") or []:
                vi, vo = (g.rails.get(i) or {}).get("nominal_v"), (g.rails.get(o) or {}).get("nominal_v")
                if vi and vo:
                    sat.append(f"{r.get('refdes')}: {i} {vi:g} V → {o} {vo:g} V, fark {vi - vo:.3g} V")
    return B("; ".join(sat) + " — en düşük giriş, seri diyot düşümü ve datasheet dropout değeriyle karşılaştırın",
             ["power_tree", "dogrulanmis_raylar"])


@deg("inrush")
def _inrush(g: _Bag, s):
    giris = [n for n, r in g.rails.items() if r.get("dis_kaynak")]
    if not giris:
        return U("Konnektörden giren ray yok")
    sat = []
    for n in giris:
        top = sum(parse_c(x.value) or 0 for x in g.iki_uclu(n, {"Capacitor"}) if g.diger(x, n) in g.ground)
        sat.append(f"{n}: doğrudan bağlı kapasite {top * 1e6:.3g} µF")
    return B("; ".join(sat) + " — inrush = C·dV/dt; soft-start/hot-swap varlığı ve sigorta karakteristiği",
             ["dogrulanmis_raylar", "netlist"])


@deg("sigorta")
def _sigorta(g: _Bag, s):
    fu = [c for c in g.b.components.values() if (c.type or "") == "Fuse" or refdes_prefix(c.refdes) in ("F", "PTC")]
    if not fu:
        return U("Sigorta/PTC yok")
    sat = []
    for c in fu:
        e = g.el.get(c.refdes) or {}
        sat.append(f"{c.refdes} {c.value}: anma {e.get('anma_akimi_a')} A, DC akım {e.get('i_dc_a')} A")
    return B("; ".join(sat), ["eleman_analizi"])


@deg("regulator_en")
def _regulator_en(g: _Bag, s):
    regs = [g.c(r.get("refdes")) for r in (g.bj.get("power_tree") or {}).get("regulators") or []]
    regs = [c for c in regs if c]
    if not regs:
        return U("Regülatör yok")
    bul, sat = [], []
    for c in regs:
        for p in c.pins:
            if p.name and re.match(r"^(/?EN\w*|/?SHDN\w*|ON|/?ON_OFF|CE|RUN|INH)$", p.name, re.I):
                if not p.net or len(g.b.nets[p.net].connections) == 1:
                    bul.append(_b(f"{c.refdes}.{p.name} boşta", [c.refdes], "hata"))
                else:
                    kaynak = ("giriş/ray " + p.net) if g.ray_mi(p.net) else \
                        f"{p.net} (pull: {_liste(r for r, _d, _v in g.cekme(p.net) + g.cekme(p.net, False)) or 'yok'})"
                    sat.append(f"{c.refdes}.{p.name} ← {kaynak}")
    if bul:
        return S("Regülatör EN pini boşta", bul, sat)
    if not sat:
        return B("Regülatörlerde EN/SHDN pini adıyla bulunamadı", ["pin adları"])
    return T("; ".join(sat), ["pin adları EN/SHDN"])


# ============================================================ konnektör / test (ek)
@deg("konnektor_komsu")
def _konnektor_komsu(g: _Bag, s):
    bul = []
    for k in g.konn:
        pins = sorted((p for p in k.get("pinler") or [] if str(p.get("pin")).isdigit()), key=lambda p: int(p["pin"]))
        for a, b in zip(pins, pins[1:]):
            if int(b["pin"]) - int(a["pin"]) != 1:
                continue
            for x, y in ((a, b), (b, a)):
                if x.get("yon") == "güç" and y.get("yon") not in ("güç", "toprak") and \
                        (x.get("gerilim") or 0) > max(5.5, (g.rails.get(y.get("net")) or {}).get("nominal_v") or 3.3):
                    bul.append(_b(f"{k.get('konnektor')}: {x['net']} ({x.get('gerilim')} V, pin {x['pin']}) sinyal "
                                  f"{y.get('net')} (pin {y['pin']}) ile komşu", [k.get("konnektor")]))
    if bul:
        return S("Yüksek gerilimli güç pini sinyal pinine komşu", bul, ["sistem_analizi.konnektorler"])
    if not g.konn:
        return V("Konnektör pinout analizi yok")
    return B("Numaralı pinlerde yüksek gerilimli güç–sinyal komşuluğu yok; konnektörün keyed olduğu ve çok sıralı "
             "fiziksel komşuluk datasheet çiziminden", ["sistem_analizi.konnektorler"])


@deg("konnektor_listesi")
def _konnektor_listesi(g: _Bag, s):
    if not g.konn:
        return V("Konnektör pinout analizi yok")
    return B("Pinout: " + "; ".join(f"{k.get('konnektor')}: " + ", ".join(f"{p.get('pin')}={p.get('net')}"
                                                                       for p in (k.get("pinler") or [])[:20])
                                     for k in g.konn) + " — ICD/BRS ile karşılaştırma: brs-sematik-dogrulama skill'i",
             ["sistem_analizi.konnektorler"])


@deg("phantom")
def _phantom(g: _Bag, s):
    sat = []
    for k in g.konn:
        for p in k.get("pinler") or []:
            if p.get("yon") in ("güç", "toprak") or not p.get("net"):
                continue
            dog = [f"{c.refdes}.{q.name or q.pin}" for c, q in g.baglantilar(p["net"]) if g.ic_mi(c)]
            if dog:
                sat.append(f"{k.get('konnektor')}.{p['pin']} {p['net']} → doğrudan {_liste(dog)}")
    if not sat:
        return T("Konnektörden doğrudan entegre pinine giden sinyal yok (aralarında seri eleman var)",
                 ["sistem_analizi.konnektorler"])
    return B("Seri elemansız dış sinyaller: " + "; ".join(sat) + " — power-off korumalı giriş mi, datasheet ile",
             ["sistem_analizi.konnektorler"], [_b(x, [x.split(".")[0]], "bilgi") for x in sat])


@deg("bscan_kapsam")
def _bscan_kapsam(g: _Bag, s):
    xj = g.bj.get("xjtag") or {}
    sm = xj.get("summary") or {}
    if not sm.get("scanner_count"):
        return U("Boundary-scan cihazı yok")
    un = xj.get("unreachable") or []
    return B(f"Erişilen entegre {sm.get('reachable_ic')}, erişilemeyen {sm.get('unreachable_ic')}: "
             + _liste(str(u.get('refdes') if isinstance(u, dict) else u) for u in un),
             ["xjtag.summary", "xjtag.unreachable"])


@deg("led_gosterge")
def _led_gosterge(g: _Bag, s):
    led = g.ledler()
    if not led:
        return S("Kartta gösterge LED'i yok", [_b("Güç/hata durumunu gösteren LED bulunamadı", [], "bilgi")], ["components"])
    return B("LED'ler: " + _liste(f"{c.refdes} ({_liste(c.connected_nets())})" for c in led), ["components"])


# ============================================================ güvenilirlik
@deg("tantal")
def _tantal(g: _Bag, s):
    kalip = re.compile(r"TANT|TAJ|TPS[A-Z]|T49|T52|293D|ELEKTROLİT|ELKO|ALU|POLYMER|ECAP", re.I)
    cs = [c for c in g.b.components.values() if (c.type or "") == "Capacitor" and
          kalip.search(" ".join(str(x or "") for x in (c.description, c.manufacturer_pn, c.value)))]
    if not cs:
        return U("Tantal/elektrolitik kondansatör yok")
    bul, sat = [], []
    for c in cs:
        e = g.el.get(c.refdes) or {}
        tant = bool(re.search(r"TANT|TAJ|TPS|T49|T52|293D", " ".join(str(x or "") for x in (c.description, c.manufacturer_pn)), re.I))
        sinir = g.pol["kondansator_tantal_gerilim" if tant else "kondansator_elektrolitik_gerilim"]
        o = e.get("gerilim_orani")
        sat.append(f"{c.refdes} ({'tantal' if tant else 'elektrolitik'}): oran {o if o is not None else 'bilinmiyor'}")
        if o is not None and o > sinir:
            bul.append(_b(f"{c.refdes}: gerilim oranı %{o * 100:.0f} > %{sinir * 100:.0f}", [c.refdes], "hata"))
    if bul:
        return S("Tantal/elektrolitik derating aşımı", bul, sat)
    return B("; ".join(sat), ["eleman_analizi"])


@deg("buyuk_mlcc")
def _buyuk_mlcc(g: _Bag, s):
    k = re.compile(r"1210|1812|2220|2225|1825|3225|4532|5750")
    cs = [c.refdes for c in g.b.components.values() if (c.type or "") == "Capacitor" and
          k.search(" ".join(str(x or "") for x in (c.footprint, c.description, c.manufacturer_pn)))]
    if not cs:
        return T("1210 ve üstü kılıflı seramik kondansatör yok", ["components (kılıf)"])
    return B(f"Büyük kılıflı kondansatörler: {_liste(sorted(cs))} — kart kenarı/vida/konnektör yakınlığı ve "
             "esnek uçlu tip yerleşimle kontrol", ["components (kılıf)"])


@deg("bom_tutarlilik")
def _bom_tutarlilik(g: _Bag, s):
    vk = g.bj.get("veri_kalitesi") or {}
    kod = {u["kod"]: u for u in vk.get("uyarilar") or []}
    bul = [_b(f"[{k}] {kod[k]['metin']}: {_liste(kod[k]['ornekler'])}", kod[k]["ornekler"],
              "hata" if k in ("BOM_YOK", "DEGER_YOK") else "uyarı")
           for k in ("BOM_YOK", "MPN_YOK_ENTEGRE", "DEGER_YOK") if k in kod]
    if bul:
        return S("BOM ile şematik arasında eksik/tutarsız kayıt", bul, ["veri_kalitesi"])
    if not g.b.have_bom:
        return V("BOM verilmedi — tutarlılık denetlenemedi")
    return T("Her parça BOM'da, entegrelerin MPN'i ve pasiflerin değeri dolu", ["veri_kalitesi"])


@deg("dnp_etkisi")
def _dnp_etkisi(g: _Bag, s):
    dnp = [c for c in g.b.components.values() if not c.populated]
    if not dnp:
        return U("DNP parça yok")
    bul = []
    for c in dnp:
        for n in c.connected_nets():
            kalan = [(x, p) for x, p in g.baglantilar(n) if x.populated and x.refdes != c.refdes]
            if kalan and all(g.ic_mi(x) and p and (p.pintype or "") in ("input", "") for x, p in kalan) and \
                    not g.ray_mi(n):
                bul.append(_b(f"{c.refdes} DNP: {n} netinde yalnız entegre girişi kalıyor "
                              f"({_liste(f'{x.refdes}.{p.name or p.pin}' for x, p in kalan)}) — giriş yüzer",
                              [c.refdes, n], "hata"))
    if bul:
        return S("DNP parçalar yüzen giriş bırakıyor", bul, ["components[].populated"])
    return T(f"{len(dnp)} DNP parçanın hiçbiri yüzen giriş bırakmıyor", ["components[].populated"])


@deg("montaj_delik")
def _montaj_delik(g: _Bag, s):
    mh = [c for c in g.b.components.values() if (c.type or "") == "MountingHole" or refdes_prefix(c.refdes) in ("MH", "H")]
    if not mh:
        return V("Montaj deliği şematikte yok")
    return B("Montaj delikleri: " + _liste(f"{c.refdes}→{_liste(c.connected_nets()) or 'bağlantısız'}" for c in mh),
             ["components"])


# ===================================================================== motor
def _secim(kart: str, s: dict) -> bool:
    k = s.get("kart") or "hepsi"
    return k == "hepsi" or kart == "mixed" or k == kart


def _sonuc_yap(s: dict, r: dict) -> tuple[str, str]:
    d, oto = r["durum"], s.get("otomasyon")
    if d == "sorun":
        return "Uygun Değil", r["ozet"]
    if d == "uygulanamaz":
        return "Uygulanamaz", r["ozet"]
    if d == "temiz" and oto == "otomatik":
        return "Uygun", r["ozet"]
    if d == "temiz":
        return "İncelenmeli", "Otomatik kısım uygun: " + r["ozet"]
    if d == "veri_yok":
        return "İncelenmeli", "Veri yok — " + r["ozet"]
    return "İncelenmeli", r["ozet"]


def gozden_gecir(board_json: dict, kart_turu: str | None = None, sorular: list | None = None,
                 politika: dict | None = None, kararlar: dict | None = None) -> dict:
    """Board JSON'u kontrol listesiyle değerlendirir.

    ``kart_turu``: dijital | analog | mixed (verilmezse karttan bulunur).
    ``sorular``: özel soru listesi (verilmezse yerleşik banka).
    ``politika``: derating katsayıları (DERATING_VARSAYILAN anahtarları).
    ``kararlar``: {soru_id: {"sonuc": ..., "not": ...}} — mühendisin önceki kararları.
    """
    from . import muhur
    from .gozden_gecirme_sorular import SORULAR
    from .jsonbuild import board_from_json
    icerik, mhr = muhur.ayir(board_json)
    board = board_from_json(icerik)
    g = _Bag(icerik, board, politika)
    tespit = g.kart_turu()
    kart = kart_turu or tespit
    satirlar = []
    for s in (sorular if sorular is not None else SORULAR):
        if not _secim(kart, s):
            continue
        fn = DEG.get(s.get("degerlendirici"))
        if fn is None:
            r = B("Otomatik değerlendirme yok — şematik çizimi/datasheet üzerinden manuel kontrol")
        else:
            try:
                r = fn(g, s)
            except Exception as e:  # noqa: BLE001 — bir soru çökse de rapor üretilir
                r = V(f"değerlendirici hata verdi: {type(e).__name__}: {e}")
        sonuc, ozet = _sonuc_yap(s, r)
        satir = {**{k: s.get(k) for k in ("id", "kaynak_no", "kategori", "soru", "kritiklik", "nasil", "iyi", "kotu",
                                          "kart", "otomasyon")},
                 "sonuc": sonuc, "ozet": ozet, "kanit": r["kanit"], "bulgular": r["bulgular"]}
        k = (kararlar or {}).get(s["id"])
        if k:
            satir["muhendis_karari"] = k
        satirlar.append(satir)
    say = {x: sum(1 for r in satirlar if r["sonuc"] == x) for x in SONUCLAR}
    say["muhendis_karari_verilen"] = sum(1 for r in satirlar if r.get("muhendis_karari"))
    kritik_sorun = [r["id"] for r in satirlar if r["sonuc"] == "Uygun Değil" and r["kritiklik"] == "Kritik"]
    meta = icerik.get("board") or {}
    return {
        "gozden_gecirme": {
            "kart": meta.get("name"), "kart_turu": kart, "kart_turu_tespit": tespit,
            "uretim": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "board_muhur": (mhr or {}).get("ozet") or muhur.hesapla(icerik)["ozet"],
            "soru_bankasi": "yerleşik" if sorular is None else "özel",
            "derating": g.pol_kaynak,
        },
        "ozet": {"soru": len(satirlar), **say, "kritik_uygun_degil": kritik_sorun},
        "sorular": satirlar,
    }


# ===================================================================== çıktılar
_BASLIK = ["No", "Kategori", "Kontrol Sorusu", "Sonuç", "Kritiklik", "Nasıl Doğrulanır", "İyi Örnek",
           "Kötü Örnek", "Kanıt / Referans", "Otomatik Değerlendirme", "Bulgular", "Kart Türü", "Otomasyon", "Kimlik",
           "Mühendis Kararı", "Mühendis Notu"]
_RENK = {"Uygun": "C6EFCE", "Uygun Değil": "FFC7CE", "İncelenmeli": "FFEB9C", "Uygulanamaz": "D9D9D9"}


def _satirlar(sonuc: dict) -> list[list[str]]:
    out = [_BASLIK]
    for r in sonuc["sorular"]:
        bul = "\n".join(f"[{b['seviye']}] {b['metin']}" for b in r["bulgular"])
        out.append([r.get("kaynak_no") or r["id"], r["kategori"], r["soru"], r["sonuc"], r["kritiklik"], r["nasil"],
                    r["iyi"], r["kotu"], "\n".join(r["kanit"]), r["ozet"], bul,
                    {"hepsi": "hepsi", "dijital": "dijital", "analog": "analog", "mixed": "karma"}.get(r["kart"], r["kart"]),
                    r["otomasyon"], r["id"], (r.get("muhendis_karari") or {}).get("karar", ""),
                    (r.get("muhendis_karari") or {}).get("not", "")])
    return out


def excel_yaz(sonuc: dict, yol: str) -> str:
    """Kurum kontrol listesi düzeninde Excel (openpyxl yoksa düz xlsx).
    Son iki sütun (Mühendis Kararı / Notu) mühendis doldurur; dosya
    ``--kararlar`` ile geri verildiğinde kararlar sonraki çalıştırmaya taşınır."""
    from .xlsx_yaz import Sayfa, yaz
    g = sonuc["gozden_gecirme"]
    oz = [["Alan", "Değer"], ["Kart", g["kart"]], ["Kart türü", g["kart_turu"]], ["Üretim", g["uretim"]],
          ["Board mührü", g["board_muhur"]], ["Derating", g["derating"]]] + \
        [[k, v] for k, v in sonuc["ozet"].items() if k != "kritik_uygun_degil"] + \
        [["Kritik ve uygun değil", ", ".join(sonuc["ozet"]["kritik_uygun_degil"])]]
    return yaz(yol, [Sayfa("Kontrol Listesi", _satirlar(sonuc),
                           [8, 22, 50, 14, 11, 60, 35, 35, 40, 60, 70, 10, 14, 10, 18, 40], 3, _RENK, "D2"),
                     Sayfa("Özet", oz, [24, 80], sabitle=None)])


def metin(sonuc: dict, sadece: tuple = ("Uygun Değil", "İncelenmeli"), azami: int | None = None) -> list[str]:
    g, o = sonuc["gozden_gecirme"], sonuc["ozet"]
    s = [f"ŞEMATİK GÖZDEN GEÇİRME — {g['kart']} (kart türü: {g['kart_turu']}) · {o['soru']} soru: "
         f"Uygun {o['Uygun']}, Uygun Değil {o['Uygun Değil']}, İncelenmeli {o['İncelenmeli']}, "
         f"Uygulanamaz {o['Uygulanamaz']}"]
    if o["kritik_uygun_degil"]:
        s.append("Kritik ve uygun değil: " + ", ".join(o["kritik_uygun_degil"]))
    n = 0
    for r in sonuc["sorular"]:
        if r["sonuc"] not in sadece:
            continue
        n += 1
        if azami and n > azami:
            s.append(f"… (+{sum(1 for x in sonuc['sorular'] if x['sonuc'] in sadece) - azami} soru daha)")
            break
        s.append("")
        s.append(f"[{r['sonuc']}] {r.get('kaynak_no') or r['id']} · {r['kategori']} · {r['kritiklik']}: {r['soru']}")
        s.append(f"   → {r['ozet']}")
        if r.get("muhendis_karari"):
            mk = r["muhendis_karari"]
            s.append(f"   ✎ Mühendis kararı: {mk.get('karar')}" + (f" — {mk.get('not')}" if mk.get("not") else ""))
        for b in r["bulgular"][:6]:
            s.append(f"   • [{b['seviye']}] {b['metin']}")
    return s


def ek_sorular_oku(yol: str) -> list[dict]:
    """Soru bankası biçiminde ek sorular (JSON listesi). Eksik alan varsayılanla
    doldurulur; değerlendiricisi olmayan soru manuel sorulur."""
    from .gozden_gecirme_sorular import _S
    with open(yol, encoding="utf-8") as fh:
        veri = json.load(fh)
    veri = veri.get("sorular", veri) if isinstance(veri, dict) else veri
    out = []
    for i, s in enumerate(veri, 1):
        if not isinstance(s, dict) or not s.get("soru"):
            continue
        d = _S(s.get("id") or f"EK-{i:02d}", s.get("kaynak_no"), s.get("kategori") or "Ek Sorular",
               s["soru"], s.get("kritiklik") or "Orta", s.get("nasil") or "", s.get("iyi") or "",
               s.get("kotu") or "", s.get("kart") or "hepsi", s.get("otomasyon") or "manuel",
               s.get("degerlendirici") if s.get("degerlendirici") in DEG else None)
        out.append(d)
    return out


def soru_listesi_oku(yol: str) -> list[dict]:
    """Kurumun kendi kontrol listesi Excel/CSV'si: yerleşik bankadaki soruyla
    (No ya da metin benzerliği) eşleşen satır o sorunun değerlendiricisini alır,
    eşleşmeyen satır manuel soru olur."""
    import difflib
    from .ariza_olcum import _csv_satirlar, _xlsx_satirlar
    from .gozden_gecirme_sorular import SORULAR
    rows = _xlsx_satirlar(yol) if yol.lower().endswith((".xlsx", ".xlsm")) else _csv_satirlar(yol)
    if not rows:
        return []
    bas = [str(x).strip().lower() for x in rows[0]]

    def sutun(*adlar):
        return next((i for i, b in enumerate(bas) if any(a in b for a in adlar)), None)
    i_no, i_kat, i_soru = sutun("no"), sutun("kategori"), sutun("soru", "kontrol")
    i_kr, i_nasil, i_iyi, i_kotu = sutun("kritik"), sutun("nasıl", "nasil"), sutun("iyi"), sutun("kötü", "kotu")
    banka_no = {str(s["kaynak_no"]): s for s in SORULAR if s["kaynak_no"]}
    out = []
    for r in rows[1:]:
        def al(i):
            return str(r[i]).strip() if i is not None and i < len(r) and r[i] is not None else ""
        q = al(i_soru)
        if not q:
            continue
        no = al(i_no)
        eslesen = banka_no.get(no)
        if eslesen is None or difflib.SequenceMatcher(None, eslesen["soru"].lower(), q.lower()).ratio() < 0.6:
            eslesen = max(SORULAR, key=lambda s: difflib.SequenceMatcher(None, s["soru"].lower(), q.lower()).ratio())
            if difflib.SequenceMatcher(None, eslesen["soru"].lower(), q.lower()).ratio() < 0.75:
                eslesen = None
        out.append({"id": (eslesen or {}).get("id") or f"OZEL-{no or len(out) + 1}", "kaynak_no": no or None,
                    "kategori": al(i_kat) or (eslesen or {}).get("kategori") or "", "soru": q,
                    "kritiklik": al(i_kr) or (eslesen or {}).get("kritiklik") or "Orta",
                    "nasil": al(i_nasil) or (eslesen or {}).get("nasil") or "",
                    "iyi": al(i_iyi) or (eslesen or {}).get("iyi") or "",
                    "kotu": al(i_kotu) or (eslesen or {}).get("kotu") or "",
                    "kart": (eslesen or {}).get("kart") or "hepsi",
                    "otomasyon": (eslesen or {}).get("otomasyon") or "manuel",
                    "degerlendirici": (eslesen or {}).get("degerlendirici"),
                    "parametre": (eslesen or {}).get("parametre")})
    return out


# ============================================================ bağlantı kuralı köprüsü
#: Kontrol listesi değerlendiricisi → onu doğrudan çürüten bağlantı/ERC kuralları.
#: Değerlendirici kendi hesabını yapamasa bile (tolerans kaydı, IC verisi yok)
#: kartta bu kurallardan biri tetiklendiyse madde "Uygun Değil" olmalı.
_KURAL_KOPRUSU = {
    "fb_cikis": ("fb-missing-leg", "fb-ratio-implausible", "fb-direct-output"),
    "guc_toprak_pinleri": ("ground-island", "pin-net-class", "unpowered-rail", "rail-short",
                           "unconnected-power-pin", "nc-power-pin"),
    "smps_pasif": ("bootstrap-miswired",),
    "yarim_kopru": ("bootstrap-miswired",),
    "guc_girisi": ("power-path-backfeed",),
    "geri_besleme": ("power-path-backfeed",),
    "saat_fanout": ("ac-coupled-no-bias",),
}
#: tasarim_dogrulama bulguları (kural kimliği) → değerlendirici
_TD_KOPRUSU = {"derating": ("TD.C_GERILIM",)}


def _kopru(ad, fn, erc_ids=(), td_ids=()):
    def sar(g, s):
        bul = [_b(x.get("message"), _erc_refleri(x), "hata" if x.get("severity") == "error" else "uyarı")
               for x in (g.bj.get("design_checks") or {}).get("checks") or []
               if isinstance(x, dict) and x.get("id") in erc_ids and x.get("severity") in ("warn", "error")]
        bul += [_b(f.get("mesaj"), list(f.get("parcalar") or []) + list(f.get("netler") or []),
                   "hata" if f.get("seviye") == "hata" else "uyarı")
                for f in (g.bj.get("tasarim_dogrulama") or {}).get("bulgular") or []
                if isinstance(f, dict) and f.get("kural") in td_ids and f.get("seviye") in ("hata", "uyarı")]
        sonuc = fn(g, s)
        if not bul:
            return sonuc
        onceki = [x for x in (sonuc or {}).get("bulgular") or []
                  if x.get("metin") not in {b["metin"] for b in bul}]
        kanit = [f"design_checks: {', '.join(erc_ids + td_ids)}"] + list((sonuc or {}).get("kanit") or [])
        return S(f"{len(bul)} bağlantı/tasarım kuralı bulgusu bu maddeyi karşılamıyor"
                 + (f" — ayrıca: {sonuc['ozet']}" if sonuc and sonuc.get("durum") == "sorun" else ""),
                 bul + onceki, kanit)
    sar.__name__ = fn.__name__
    return sar


for _ad, _ids in _KURAL_KOPRUSU.items():
    if _ad in DEG:
        DEG[_ad] = _kopru(_ad, DEG[_ad], erc_ids=_ids)
for _ad, _ids in _TD_KOPRUSU.items():
    if _ad in DEG:
        DEG[_ad] = _kopru(_ad, DEG[_ad], td_ids=_ids)
