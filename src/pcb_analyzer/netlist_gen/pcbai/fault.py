"""Arıza etki analizi (FMEA) — "bu parça dizilmezse / kısa devre olursa /
değeri değişirse / yanarsa ne olur?"

Kartın NORMAL çalışma noktasını çıkaran analizlerin (DC çözüm, güç ağacı,
topoloji) üzerine kurulur: her kritik parçanın her arıza modu modele tek tek
UYGULANIR, etkilenen devre yeniden hesaplanır ve sonuç normal hal ile
karşılaştırılır. Etki bulmanın beş yolu vardır; her bulgu hangisinden
geldiğini ``kaynak`` alanında söyler:

``hesap``      Yerel DC yeniden çözüm: parçanın bulunduğu direnç/diyot adası
               arızalı haliyle çözülür → hangi netin gerilimi kaç V'tan kaç
               V'a gitti, hangi net yüzer kaldı, parçadan kaç mA geçer.
``regülatör``  Geri besleme oranı yöntemi: regülatör FB düğümünü VREF'te
               tutar, FB = k·VOUT. Bölücü değişince k' hesaplanır, yeni
               VOUT = VOUT·k/k'. VREF'i bilmek gerekmez; k'→0 (FB toprakta)
               ya da FB yüzer ise regülasyon kaybolur.
``güç-ağacı``  Rail yolunda (ferrit/sigorta/0 Ω/MOSFET) açık devre ya da rail-
               toprak kısa devresi → rail kaybolur; o rail’den beslenen
               regülatörlerin rail’leri ve bütün tüketici entegreler zincirle.
``kural``      Pin rolü (charge pump, bootstrap, FB, SS, RT, EN, adres …) ve
               devre desenleri (yarım köprü, gate ağı, şönt, LED, kristal)
               için veri sayfalarının ortak davranışı — güven düzeyiyle.
``datasheet``  Parçanın KENDİ veri sayfası (IC veritabanı kaydı): pin notları
               ("CT pini açıkta bırakılırsa 20 ms", "en az 10 µF çıkış
               kondansatörü gerekir") olduğu gibi aktarılır; eşik/referans
               gerilimi ("0.405 V eşikli", "ADJ = 1.21 V") okunup bölücüyle
               ayarlanan eşik (UVLO/SENSE/EN) ve regülatör çıkışı MUTLAK
               olarak hesaplanır.

Ayrıca kartın bugünkü halindeki **tasarım bulguları** çıkarılır
(``tasarim_bulgulari``): tek ucu boşta kalan pasif, iki ucu aynı nette olan
parça, toprağa dönmeyen eşik bölücüsü, veri sayfası VREF'iyle hesaplanan
çıkışın rail adıyla çelişmesi, pin mutlak maksimumunun aşılması, veri
sayfasının istediği en az kapasitenin altında kalan regülatör kondansatörü.
"Bu parça dizilmezse ne olur?" sorusunun cevabı "hiçbir şey — çünkü parça
zaten işlevsiz" ise bu bulgular nedenini söyler.

Ayrıca her mod için **test edilebilirlik** (DC/ICT ölçümü, test noktası,
XJTAG boundary-scan, yalnız fonksiyonel test) ve **önem** (kritik / yüksek /
orta / düşük) verilir.

İlke: hesap yapılamıyorsa sayı uydurulmaz; kural tabanlı sonuçlar "kural"
diye etiketlenir ve güveni yazılır. DC analiz dinamik davranışı (anahtarlama
hızı, osilasyon) göremez — bu tür etkiler açıkça "dinamik" diye işaretlenir.

Çıktı: ``board.analysis["fault_analysis"]`` → board JSON ``fault_analysis``.
Tek parça/tek mod için: ``ne_olur(board, refdes, mod, deger)``.
"""
from __future__ import annotations

import re

from . import dsnot, simulate
from .circuits import annotate_net_classes
from .classify import is_ic, refdes_prefix
from .model import Board, Component
from .pinrole import ROL_ETIKET, pin_rolu, rol_etkisi
from .topology import parse_r

SURUM = 2
_MIN_R = 1e-3            # kısa devre temsili (Ω)
_DV_ABS = 0.05           # bu kadar V'tan küçük değişim "değişmedi"
_DV_REL = 0.05
_SHUNT_MAX = 1.0         # bu değerin altındaki direnç akım ölçme şöntü adayı
_AZAMI_PARCA = None      # JSON'a yazılacak parça sınırı yok (None = hepsi)
# SMD direnç kılıfı → tipik anma gücü (W) — kalın film genel değerleri
_KILIF_GUC = {"0201": 0.05, "0402": 0.063, "0603": 0.1, "0805": 0.125,
              "1206": 0.25, "1210": 0.5, "2010": 0.75, "2512": 1.0}
_KILIF_RE = re.compile(r"(?<!\d)(0201|0402|0603|0805|1206|1210|2010|2512)(?!\d)")

ONEM_SIRA = {"kritik": 0, "yüksek": 1, "orta": 2, "düşük": 3, "yok": 4}

MOD_ETIKET = {
    "acik": "dizilmezse / açık devre olursa",
    "kisa": "iki ucu kısa devre olursa",
    "deger": "değeri değişirse",
    "ds_kisa": "Drain-Source (C-E) kısa devre olursa (yanık)",
    "ds_acik": "Drain-Source (C-E) açık devre olursa",
    "gs_kisa": "Gate-Source (B-E) kısa devre olursa",
    "gd_kisa": "Gate-Drain (B-C) kısa devre olursa",
    "g_acik": "Gate (baz) bacağı açık / lehimsiz olursa",
    "pin_kisa": "pini toprağa kısa devre olursa",
    "pin_acik": "pini açık / lehimsiz olursa",
}

ASSUMPTIONS = [
    "DC (statik) analiz: anahtarlama hızı, osilasyon, geçici olaylar "
    "hesaplanmaz — böyle etkiler 'dinamik' diye işaretlenir",
    "Kısa devre 1 mΩ, açık devre eleman çıkarılarak temsil edildi",
    "Regülatör çıkışı geri besleme oranıyla hesaplandı (VOUT·k/k'); FB "
    "toprakta/yüzer ise regülasyon kaybı kural olarak bildirilir",
    "Kural tabanlı sonuçlar veri sayfalarının ortak davranışıdır; parçaya "
    "özel koruma (FB-açık koruması, UVLO eşikleri) sonucu değiştirebilir",
    "Entegre pinleri yüksek empedans kabul edildi (DC çözümle aynı)",
]


# ------------------------------------------------------------- yardımcılar
def _fmt_v(v: float | None) -> str:
    if v is None:
        return "yüzer (tanımsız)"
    if abs(v) < 1e-3:
        return "0 V"
    return f"{v:.3g} V"


def _nets(comp: Component) -> list[str]:
    out: list[str] = []
    for p in comp.pins:
        if p.net and p.net not in out:
            out.append(p.net)
    return out


def _parca_turu(comp: Component) -> str | None:
    t = comp.type or ""
    if t in ("Resistor",):
        return "R"
    if t in ("Capacitor",):
        return "C"
    if t in ("Diode", "LED"):
        return "D"
    if t in ("Inductor", "FerriteBead", "Fuse"):
        return "L"
    if t == "Transistor":
        return "Q"
    if t == "Crystal":
        return "Y"
    if t == "Connector":
        return "J"
    if t == "Relay":
        return "K"
    return None


def _etiket(comp: Component) -> str:
    ek = comp.value or comp.manufacturer_pn or comp.part_number or ""
    return f"{comp.refdes} ({ek})" if ek else comp.refdes


def _degisti(a: float | None, b: float | None) -> bool:
    if a is None and b is None:
        return False
    if a is None or b is None:
        return True
    return abs(a - b) > max(_DV_ABS, _DV_REL * max(abs(a), abs(b)))


_RDEGER = re.compile(r"^(\d+(?:\.\d+)?)([mkKMGRr]?)(\d*)(?:ohms?|Ω)?$", re.I)
_CARPAN = {"m": 1e-3, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9, "g": 1e9,
           "R": 1.0, "r": 1.0, "": 1.0}


def r_deger(metin) -> float | None:
    """Direnç değeri → ohm; büyük/küçük harfe DUYARLI: 2m / 2mohm / 2mΩ =
    2 mΩ (mili), 1M / 1Mohm = 1 MΩ (mega), 4k7, 0R002, 20kohm, 1.5."""
    if metin is None:
        return None
    s = str(metin).strip()
    bolumler = [b for b in re.split(r"[/\s;]+", s) if b]
    # Bütün metin boşluksuz birleştirilip yalnız ek bölümler BİRİM ise denenir
    # ('4.7 k', '10 ohm'). Aksi hâlde '0402 10k' → '040210k' = 40 MΩ ve
    # '33R 0603' → 33.0603 Ω okunuyordu.
    birim = re.compile(r"[mkKMGRr]?(?:ohms?|Ω)?", re.I)
    adaylar = [s] if all(birim.fullmatch(b) for b in bolumler[1:]) else []
    # Çok bölümlü metinde bölüm ancak birim harfi taşıyorsa direnç sayılır
    # (topology.parse_r ile aynı kural): '0402' kılıf kodu 402 Ω değildir.
    for b in bolumler if len(bolumler) > 1 else []:
        if re.search(r"[RKM]|OHM|Ω", b, re.I):
            adaylar.append(b)
    for parca in adaylar:
        t = parca.strip().replace(",", ".").replace(" ", "")
        m = _RDEGER.match(t)
        if not m:
            continue
        harf = m.group(2)
        if harf in ("m", "M") and re.search(r"mohm|mΩ", t) and harf == "m":
            carpan = 1e-3
        else:
            carpan = _CARPAN.get(harf, 1.0)
        sayi = f"{m.group(1)}.{m.group(3)}" if m.group(3) and "." not in m.group(1) \
            else m.group(1)
        try:
            return float(sayi) * carpan
        except ValueError:
            continue
    return parse_r(str(metin))


def _anma_gucu(comp: Component) -> tuple[float | None, str | None]:
    for metin in (comp.footprint, comp.description, comp.value, comp.part_number,
                  comp.manufacturer_pn):
        m = _KILIF_RE.search(str(metin or ""))
        if m:
            return _KILIF_GUC[m.group(1)], m.group(1)
    return None, None


class _Etki:
    __slots__ = ("tur", "metin", "kaynak", "onem", "guven", "netler",
                 "parcalar", "dinamik", "test")

    def __init__(self, tur, metin, kaynak, onem, guven="orta", netler=(),
                 parcalar=(), dinamik=False, test=None):
        self.tur, self.metin, self.kaynak = tur, metin, kaynak
        self.onem, self.guven = onem, guven
        self.netler, self.parcalar = list(netler), list(parcalar)
        self.dinamik = dinamik
        self.test = test

    def to_dict(self) -> dict:
        d = {"tur": self.tur, "metin": self.metin, "kaynak": self.kaynak,
             "onem": self.onem, "guven": self.guven}
        if self.netler:
            d["netler"] = self.netler
        if self.parcalar:
            d["parcalar"] = self.parcalar
        if self.dinamik:
            d["dinamik"] = True
        return d


# ------------------------------------------------------------- bağlam
class Baglam:
    """Kartın normal hali + arıza denemelerinde gereken indeksler."""

    def __init__(self, board: Board):
        annotate_net_classes(board)
        self.board = board
        self.ground = {n for n, net in board.nets.items() if net.net_class == "ground"}
        self.power = {n for n, net in board.nets.items() if net.net_class == "power"}
        dc = simulate.solve_dc(board)
        self.fixed: dict[str, float] = dict(dc["fixed"])
        self.base_v: dict[str, float] = {**dc["solved"], **self.fixed}
        self.r_edges = simulate._resistor_edges(board)

        def volt0(n):
            return self.base_v.get(n)
        self.diodes = simulate._diode_elements(board, volt0)
        pt = board.analysis.get("power_tree") or {}
        self.rails = {r["net"]: r for r in pt.get("rails") or [] if isinstance(r, dict)}
        self.pt_edges = [e for e in pt.get("edges") or [] if isinstance(e, dict)]
        self.regulators = [r for r in pt.get("regulators") or [] if isinstance(r, dict)]
        xj = board.analysis.get("xjtag") or {}
        self.xj_testable = {s["net"]: s for s in xj.get("signal_nets") or []
                            if isinstance(s, dict) and s.get("testable")}
        self.test_points: dict[str, list[str]] = {}
        for comp in board.components.values():
            if comp.type == "TestPoint" or refdes_prefix(comp.refdes) in ("TP",):
                for n in _nets(comp):
                    self.test_points.setdefault(n, []).append(comp.refdes)
        # net → [(Component, Pin)]; entegre olanlar ayrıca (büyük raylarda
        # her denemede yeniden taranmasın)
        self.on_net: dict[str, list] = {}
        self._ic_on_net: dict[str, list] = {}
        self.ic_mi: dict[str, bool] = {r: is_ic(c) for r, c in board.components.items()}
        for comp in board.components.values():
            for p in comp.pins:
                if p.net:
                    self.on_net.setdefault(p.net, []).append((comp, p))
                    if self.ic_mi[comp.refdes]:
                        self._ic_on_net.setdefault(p.net, []).append((comp, p))
        self._serbest_raylar()
        self._rol_cache: dict[tuple[str, str], str | None] = {}
        self._metin_cache: dict[tuple[str, str], list[str]] = {}
        self._esik_cache: dict[tuple[str, str], float | None] = {}
        self._tasarim: list[dict] | None = None
        self._r_adj: dict[str, list] = {}
        for a, b, _r, _ref in self.r_edges:
            self._r_adj.setdefault(a, []).append(b)
            self._r_adj.setdefault(b, []).append(a)
        self.reg_refs = {r.get("refdes") for r in self.regulators}
        # Entegre ÇIKIŞININ sürdüğü netler: DC çözüm entegre pinlerini yüksek
        # empedans sayar, bu netlerin gerilimi çözümden gelmez (op-amp çıkışı,
        # lojik çıkış). Bu netlerin ve yalnız dirençle onlara bağlı düğümlerin
        # "yüzer kaldı / 0 V oldu" diye raporlanması yanıltıcıdır.
        self.surulen: set[str] = set()
        for dev in (board.analysis.get("opamps") or {}).get("devices") or []:
            for ch in dev.get("channels") or []:
                o = (ch.get("nets") or {}).get("out")
                if o:
                    self.surulen.add(o)
        for comp in board.components.values():
            if not self.ic_mi.get(comp.refdes):
                continue
            for p in comp.pins:
                if p.net and p.net not in self.fixed and (
                        (p.pintype or "") in ("output", "power_out", "tri_state") or
                        _CIKIS_ADI.match((p.name or "").strip().upper())):
                    self.surulen.add(p.net)
        self.yarim_kopruler = _yarim_kopruler(self)
        # regülatör geri besleme düğümleri (DC listesinde değil, regülatör
        # adımında oran yöntemiyle anlatılır)
        self.fb_netleri = set()
        for reg in self.regulators:
            c = board.components.get(reg.get("refdes"))
            for p in (c.pins if c else []):
                if p.net and self.rol(c, p) == "feedback" and p.net not in self.fixed:
                    self.fb_netleri.add(p.net)

    def _serbest_raylar(self) -> None:
        """Bölücüyle üretilen "rail’ler" (1.5VREF gibi) sabit değil ÇÖZÜLEN düğüm.

        DC çözüm adından gerilimi okunan her rail’i sabitler. Ama referansı bir
        direnç bölücü üretiyorsa (regülatör ya da konnektör beslemiyor), arıza
        denemesinde o düğüm serbest olmalı: bölücü direnci değişince referans
        da değişir. Kaynak taşıyan, regülatörün ürettiği rail’ler sabit kalır.
        """
        reg_cikis = {o for r in self.regulators for o in r.get("outputs") or []}
        dirençli = {n for e in self.r_edges for n in e[:2]}
        serbest = []
        for n in list(self.fixed):
            if n in self.ground or n in reg_cikis or n not in dirençli:
                continue
            ray = self.rails.get(n) or {}
            ureten = [x for x in ray.get("produced_by") or []
                      if (self.board.components.get(x) and
                          self.board.components[x].type not in ("Resistor",))]
            if ray.get("sources") or ureten:
                continue
            # yalnız DİRENÇ bölücüyle üretilen düğüm serbest bırakılır: rayda
            # diyot/bobin/ferrit/transistör/konnektör varsa (ters polarite
            # diyotunun arkasındaki 12V gibi) ray bir kaynaktan gelir
            if any(c.type not in ("Resistor", "Capacitor", "TestPoint") and
                   not is_ic(c) for c, _p in self.on_net.get(n, [])):
                continue
            serbest.append(n)
        if not serbest:
            return
        sabit = {n: v for n, v in self.fixed.items() if n not in serbest}
        cozum = self.coz(self.r_edges, self.diodes, sabit, serbest)
        cozulen = [n for n in serbest if cozum.get(n) is not None]
        for n in cozulen:
            self.fixed.pop(n, None)
            self.base_v[n] = cozum[n]
        self.serbest = cozulen

    def bilgi(self, comp: Component) -> dict:
        """Parçanın bilgi kaydı: önce kartın ic_knowledge'ı, yoksa IC
        veritabanı (yalnız birebir/alias eşleşme — kılıfa özgü bilgi)."""
        onb = self.__dict__.setdefault("_bilgi_cache", {})
        if comp.refdes not in onb:
            onb[comp.refdes] = self._bilgi(comp)
        return onb[comp.refdes]

    def _bilgi(self, comp: Component) -> dict:
        from .classify import ic_db_key
        key = ic_db_key(comp, self.board.have_bom) or ""
        know = self.board.ic_knowledge.get(key) or {}
        if know or not key:
            return know
        if not hasattr(self, "_icdb"):
            try:
                from .knowledge.icdb import ICDatabase
                self._icdb = ICDatabase()
            except Exception:  # noqa: BLE001
                self._icdb = None
        rec = self._icdb.get(key) if self._icdb is not None else None
        if not rec or rec.get("matched_by") not in ("birebir", "alias") or \
                rec.get("source") == "llm":
            return {}
        from .knowledge.icdb import ICDatabase
        return ICDatabase.to_info(rec)

    # ---- pin rolü (ad + görev metni + veritabanı notu)
    def rol(self, comp: Component, pin) -> str | None:
        k = (comp.refdes, str(pin.pin))
        if k not in self._rol_cache:
            ic = self.ic_mi.get(comp.refdes, is_ic(comp))
            metin = pin.function
            if ic and not metin and getattr(self, "_metin_cache", None) is not None:
                metin = " ".join(self.pin_metinleri(comp, pin)[:1]) or None
            rol = pin_rolu(pin.name, metin) if ic else None
            # AVDD/DVDD/VDDA iki anlamlıdır: MCU'da dışarıdan beslenen GİRİŞ,
            # sürücü/ADC'de DAHİLİ LDO çıkışı (yalnız kondansatöre gider).
            # Pin dışarıdan beslenen bir raydaysa besleme girişidir.
            if rol == "internal_ldo" and pin.net in self.fixed:
                rol = "supply"
            self._rol_cache[k] = rol
        return self._rol_cache[k]

    def beslenenler(self, ray: str) -> list[str]:
        """Bu rail’den BESLENEN entegreler: rail’e besleme rolündeki bir pinle
        bağlı olanlar (VREF/EN gibi giriş pinleriyle bağlı olan beslenmez)."""
        out = []
        for c, p in self.ic_pinleri(ray):
            rol = self.rol(c, p)
            if rol in ("supply", "internal_ldo", "charge_pump_out") or (
                    rol is None and re.search(r"V(CC|DD|IN)|PVDD|V\+|VBAT",
                                              p.name or "", re.I)):
                if c.refdes not in out:
                    out.append(c.refdes)
        return out

    def ic_pinleri(self, net: str, haric: str | None = None) -> list:
        liste = self._ic_on_net.get(net, [])
        return [x for x in liste if x[0].refdes != haric] if haric else liste

    def pin_metinleri(self, comp: Component, pin) -> list[str]:
        """Pinin veri sayfası metinleri: görev, elektriksel, bağlantı, not.

        Önce pinin kendisine pipeline'da yazılanlar, sonra IC kaydındaki
        aynı pin (adına, ad yoksa numarasına göre) — board JSON'dan
        yüklenen kartlarda alanlar boş olabilir."""
        k = (comp.refdes, str(pin.pin))
        if k in self._metin_cache:
            return self._metin_cache[k]
        out = [x for x in (pin.function, pin.electrical, pin.connection) if x]
        if self.ic_mi.get(comp.refdes):
            from .knowledge.pinspec import ad_anahtarlari
            ad = set(ad_anahtarlari(pin.name))
            for e in self.bilgi(comp).get("pinler") or []:
                if not isinstance(e, dict):
                    continue
                if (ad and ad & set(ad_anahtarlari(e.get("ad")))) or \
                        (not ad and str(e.get("pin")) == str(pin.pin)):
                    for alan in ("gorev", "elektriksel", "baglanti", "notlar"):
                        v = e.get(alan)
                        if v and v not in out:
                            out.append(str(v))
                    break
        self._metin_cache[k] = out
        return out

    def ozellikler(self, comp: Component) -> dict:
        ts = self.bilgi(comp).get("teknik_ozellikler")
        return ts if isinstance(ts, dict) else {}

    def formul(self, comp: Component, pin, eleman: str) -> list[str]:
        k = (comp.refdes, str(pin.pin), eleman)
        onb = self.__dict__.setdefault("_formul_onb", {})
        if k not in onb:
            # teknik özelliklerden yalnız pin ADININ geçtiği cümleler: CT
            # formülü VDD pinine bağlı kondansatöre taşınmasın
            onb[k] = dsnot.formul_cumleleri(self.pin_metinleri(comp, pin) + dsnot.pin_ozellik_cumleleri(
                self.ozellikler(comp), pin.name), eleman)
        return onb[k]

    def zaman(self, comp: Component, pin, c_farad: float | None) -> dict:
        """Zamanlama pininin veri sayfası değerleri (formül + boşta süresi),
        ``c_farad`` kondansatörüyle hesaplanmış nominal (bkz. dsnot.zamanlama)."""
        k = (comp.refdes, str(pin.pin), round(c_farad or 0, 15))
        onb = self.__dict__.setdefault("_zaman_onb", {})
        if k not in onb:
            onb[k] = dsnot.zamanlama(self.pin_metinleri(comp, pin), self.ozellikler(comp),
                                     pin.name, c_farad)
        return onb[k]

    def dekuplaj_sahibi(self, cap_refdes: str) -> str | None:
        """Dekuplaj kondansatörünün atandığı TEK entegre (tasarım doğrulamanın
        ataması: bloklama → refdes numarası → rail’de tek entegre)."""
        if "_dek_sahip" not in self.__dict__:
            sahip: dict[str, str] = {}
            try:
                from .tasarim_dogrulama import _Kart
                for (ref, _ray), caps in _Kart(self.board).dekuplaj.items():
                    for c, _n in caps:
                        sahip[c.refdes] = ref
            except Exception:  # noqa: BLE001 — atama yoksa havuz davranışı
                sahip = {}
            self._dek_sahip = sahip
        return self._dek_sahip.get(cap_refdes)

    def toprak_c(self, net: str) -> list:
        """Netten toprağa giden (dizili) kondansatörler."""
        from .topology import parse_c
        return [c for c, _p in self.on_net.get(net, []) if c.type == "Capacitor"
                and c.populated and set(_nets(c)) & self.ground and parse_c(c.value)]

    def reset_cikisi(self, comp: Component) -> str | None:
        """Entegrenin reset/durum ÇIKIŞ pini adı (zamanlamanın gözlendiği yer)."""
        for p in comp.pins:
            if p.net and self.rol(comp, p) in ("reset", "fault_out") and (
                    (p.pintype or "") in ("open_collector", "open_drain", "output")):
                return p.name or str(p.pin)
        return None

    def akim_siniri(self, ray: str) -> dict:
        """Rail kısa devresinde akımı NE sınırlar? Güç ağacında yukarı doğru
        yürünür: yolda sigorta/PTC varsa o atar; regülatöre varılırsa onun
        akım sınırı (veri sayfası değeriyle, yazıyorsa); kart dışı kaynağa
        kadar sınırlayıcı yoksa "yok". ``{"tur", "parca", "metin"}``."""
        onb = self.__dict__.setdefault("_akim_siniri_onb", {})
        if ray in onb:
            return onb[ray]
        gorulen, sira, seri, kaynak = {ray}, [ray], [], []
        sonuc, kenar = None, False
        while sira and sonuc is None:
            r = sira.pop(0)
            kaynak += [x for x in (self.rails.get(r) or {}).get("sources") or [] if x not in kaynak]
            for e in self.pt_edges:
                if e.get("to") != r:
                    continue
                via = self.board.components.get(e.get("via") or "")
                if via is None:
                    continue
                kenar = True
                metin = " ".join(x for x in (via.value, via.description, via.part_number) if x)
                rv = parse_r(via.value) if via.type == "Resistor" else None
                if rv and rv > 10:
                    v = self.fixed.get(e.get("from") or "")
                    sonuc = {"tur": "direnc", "parca": via.refdes,
                             "metin": f"akım {via.refdes} ({via.value}) ile sınırlı"
                                      + (f": I ≈ {v:g} V / {via.value} = {v / rv * 1e3:.3g} mA "
                                         "— kaynak etkilenmez" if v else "")}
                    break
                if via.type == "Fuse" or re.search(r"\bPTC\b|polyfuse|polyswitch|resettable",
                                                   metin, re.I):
                    sonuc = {"tur": "sigorta", "parca": via.refdes,
                             "metin": f"{via.refdes} ({via.value or 'sigorta'}) atar"}
                    break
                if e.get("kind") == "regulator" or self.ic_mi.get(via.refdes):
                    sonuc = self._reg_siniri(via)
                    break
                if via.refdes not in seri:
                    seri.append(via.refdes)
                if e.get("from") and e["from"] not in gorulen:
                    gorulen.add(e["from"])
                    sira.append(e["from"])
        if sonuc is None and not kenar and not kaynak:
            sonuc = {"tur": "bilinmiyor", "parca": None,
                     "metin": "rail’in kaynağı güç ağacında yok — akımı neyin sınırladığı bilinmiyor"}
        if sonuc is None:
            sonuc = {"tur": "yok", "parca": None,
                     "metin": "akımı sınırlayan parça yok (sigorta/PTC/regülatör yok) — kaynak"
                              + (f" ({', '.join(kaynak)})" if kaynak else "")
                              + " akım sınırına kadar akar"
                              + (f"; yoldaki {', '.join(seri)} bu akımı taşır, zorlanır/yanabilir"
                                 if seri else "")}
        onb[ray] = sonuc
        return sonuc

    def _reg_siniri(self, reg: Component) -> dict:
        from .debug_ek import _akim_degeri
        bilgi = self.bilgi(reg)
        metin = " ".join(str(v) for v in self.ozellikler(reg).values()) + " " + \
            str(bilgi.get("ne_ise_yarar") or "")
        sinir = _akim_degeri(metin, r"akım sınır\w*|current limit")
        koruma = re.search(r"akım sınır|current limit|aşırı akım|overcurrent|kısa devre koru|"
                           r"short[\s-]circuit protect", metin, re.I)
        if sinir:
            t = f"{reg.refdes} akım sınırına girer (veri sayfası ≈ {sinir:g} A), ısınır → termal kapanma olası"
        elif koruma:
            t = f"{reg.refdes} aşırı akım/termal korumasına girer (sınır değeri kayıtta yok)"
        else:
            t = f"{reg.refdes} aşırı akım çeker (akım sınırı kayıtta yok — veri sayfasına bakın)"
        return {"tur": "regulator", "parca": reg.refdes, "metin": t}

    def cumleler(self, comp: Component, pin, mod: str) -> list[str]:
        k = (comp.refdes, str(pin.pin), mod)
        onb = self.__dict__.setdefault("_cumle_onb", {})
        if k not in onb:
            onb[k] = dsnot.cumleler(self.pin_metinleri(comp, pin), mod, pin.name,
                                    self.ozellikler(comp), azami=2)
        return onb[k]

    def esik(self, comp: Component, pin) -> float | None:
        """Pinin veri sayfası eşik/referans gerilimi (V) ya da None."""
        k = (comp.refdes, str(pin.pin))
        if k not in self._esik_cache:
            self._esik_cache[k] = dsnot.esik_gerilimi(*self.pin_metinleri(comp, pin))
        return self._esik_cache[k]

    def besleyen_ray(self, net: str) -> str | None:
        """Bölücü düğümünü besleyen sabit rail: dirençlerle (en çok 3 adım,
        sabit olmayan düğümler üzerinden) ulaşılan, |V|'si en büyük rail."""
        adj: dict[str, list] = self._r_adj
        gorulen, sinir, raylar = {net}, [net], []
        for _ in range(3):
            sonraki = []
            for n in sinir:
                for m in adj.get(n, ()):
                    if m in gorulen:
                        continue
                    gorulen.add(m)
                    if m in self.fixed:
                        if m not in self.ground and abs(self.fixed[m]) > 0.1:
                            raylar.append(m)
                    else:
                        sonraki.append(m)
            sinir = sonraki
        return max(raylar, key=lambda r: abs(self.fixed[r])) if raylar else None

    def tanim(self, refdes: str) -> str:
        """Entegrenin kısa işlev tanımı: "U2901 (TMP100 — Dijital Sıcaklık
        Sensörü)". IC kaydı yoksa tip adı; o da yoksa yalnız refdes."""
        onb = self.__dict__.setdefault("_tanim_cache", {})
        if refdes in onb:
            return onb[refdes]
        comp = self.board.components.get(refdes)
        if comp is None:
            return refdes
        tip = (self.bilgi(comp).get("temel_bilgiler") or {}).get("komponent_tipi") or ""
        tip = re.split(r"[(;]|\s[—–-]\s", str(tip))[0].strip()
        if not tip or len(tip) > 48:
            tip = _TIP_AD.get(comp.type or "", "")
        pn = comp.manufacturer_pn or comp.part_number or comp.value or ""
        ic = " — ".join(x for x in (pn, tip) if x)
        onb[refdes] = f"{refdes} ({ic})" if ic else refdes
        return onb[refdes]

    def arayuz(self, net: str) -> str | None:
        """Netin ait olduğu haberleşme/saat arayüzü ("I2C", "SPI" …)."""
        if not hasattr(self, "_arayuz"):
            self._arayuz = {}
            bu = self.board.analysis.get("buses") or {}
            for it in (bu.get("interfaces") or []) + (bu.get("buses") or []):
                # yalnız HABERLEŞME arayüzleri (saat/reset hattı değil)
                if isinstance(it, dict) and it.get("comm", True):
                    for m in it.get("members") or []:
                        self._arayuz.setdefault(m, it.get("type") or it.get("class"))
        return self._arayuz.get(net)

    def opamp_elemani(self, refdes: str) -> bool:
        if not hasattr(self, "_opamp_el"):
            self._opamp_el = {str(r).split(" ")[0]
                              for d in (self.board.analysis.get("opamps") or {}).get("devices") or []
                              for ch in d.get("channels") or []
                              for refs in (ch.get("elements") or {}).values() for r in refs}
        return refdes in self._opamp_el

    def tasarim(self) -> list[dict]:
        if self._tasarim is None:
            self._tasarim = tasarim_bulgulari(self)
        return self._tasarim

    def tasarim_parca(self, refdes: str) -> list[dict]:
        return [b for b in self.tasarim() if refdes in b.get("parcalar", [])]

    # ---- yerel DC çözüm
    def komsuluk(self, r_edges, diodes=()):
        """Direnç (+diyot) komşuluğu; aynı liste nesneleri için önbellekten.

        Bir denemede aynı değiştirilmiş model birkaç kez çözülür (DC,
        regülatör, eşik); komşuluğu her seferinde yeniden kurmak büyük
        kartlarda süreyi katlıyordu."""
        onb = self.__dict__.setdefault("_komsu_onb", {})
        k = (id(r_edges), id(diodes))
        hit = onb.get(k)
        if hit is not None and hit[0] is r_edges and hit[1] is diodes:
            return hit[2]
        adj: dict[str, set] = {}
        for a, b, _r, _ref in r_edges:
            adj.setdefault(a, set()).add(b)
            adj.setdefault(b, set()).add(a)
        for d in diodes:
            adj.setdefault(d["anode"], set()).add(d["cathode"])
            adj.setdefault(d["cathode"], set()).add(d["anode"])
        if len(onb) > 8:
            # temel model kalır, eski deneme modelleri atılır
            for kk in [kk for kk in onb if onb[kk][0] is not self.r_edges][:len(onb) - 4]:
                onb.pop(kk, None)
        onb[k] = (r_edges, diodes, adj)
        return adj

    def kenar_ix(self) -> "_KenarIx":
        ix = self.__dict__.get("_kenar_ix")
        if ix is None:
            ix = self._kenar_ix = _KenarIx(self.r_edges, self.diodes)
        return ix

    def ada_direncleri(self, r_edges, ada) -> list:
        """r_edges içinden ucu `ada`da olan kenarlar — temel liste ya da onun
        farkı (_Fark) için indeksten, sırası korunarak."""
        taban, ref, ek = _fark_parcalari(r_edges)
        if taban is not self.r_edges:
            return [e for e in r_edges if e[0] in ada or e[1] in ada]
        ix = self.kenar_ix()
        ids = sorted({i for n in ada for i in ix.r_net.get(n, ())})
        out = [taban[i] for i in ids if taban[i][3] != ref]
        out += [e for e in ek if e[0] in ada or e[1] in ada]
        return out

    def ada_diyotlari(self, diodes, ada) -> list:
        taban, ref, ek = _fark_parcalari(diodes)
        if taban is not self.diodes:
            return [d for d in diodes if d["anode"] in ada or d["cathode"] in ada]
        ix = self.kenar_ix()
        ids = sorted({i for n in ada for i in ix.d_net.get(n, ())})
        out = [taban[i] for i in ids if taban[i]["refdes"] != ref]
        out += [d for d in ek if d["anode"] in ada or d["cathode"] in ada]
        return out

    def transistorler(self, net: str) -> list:
        """Nete bağlı transistör pinleri (büyük raylarda on_net'i taramamak için)."""
        ix = self.__dict__.get("_tr_net")
        if ix is None:
            ix = self._tr_net = {}
            for n, lst in self.on_net.items():
                t = [(c, p) for c, p in lst if c.type == "Transistor"]
                if t:
                    ix[n] = t
        return ix.get(net, ())

    def komsu_deger_rollu(self, net: str) -> bool:
        """Netin direnç komşularından biri değer-duyarlı rollü mü (bölücü düğümü)."""
        onb = self.__dict__.setdefault("_komsu_deger_rollu", {})
        v = onb.get(net)
        if v is None:
            v = onb[net] = any(self.deger_rollu(m) for m in self._r_adj.get(net, ()))
        return v

    def deger_rollu(self, net: str) -> bool:
        """Nette değer-duyarlı rolde (FB, eşik, zamanlama…) entegre pini var mı."""
        onb = self.__dict__.setdefault("_deger_rollu", {})
        v = onb.get(net)
        if v is None:
            v = onb[net] = any(self.rol(c, p) in _DEGER_ROLLERI
                               for c, p in self.ic_pinleri(net))
        return v

    def katman(self, cikan, eklenen, diyotlu=True):
        """Temel komşuluk + deneme farkı (çıkan/eklenen bağlantılar): her
        denemede bütün kartın komşuluğunu yeniden kurmamak için."""
        temel = self.komsuluk(self.r_edges, self.diodes if diyotlu else ())
        return _Katman(temel, cikan, eklenen)

    def coz(self, r_edges, diodes, fixed, hedef: list[str], adj=None) -> dict[str, float | None]:
        """Hedef netlerin bulunduğu direnç/diyot adasını çözer."""
        if r_edges is self.r_edges and diodes is self.diodes and fixed is self.fixed:
            # sağlam kart çözümü: aynı parçanın her arıza modunda tekrar istenir
            onb = self.__dict__.setdefault("_coz_onb", {})
            k = frozenset(hedef)
            hit = onb.get(k)
            if hit is None:
                hit = onb[k] = self._coz(r_edges, diodes, fixed, hedef, adj)
            return dict(hit)
        return self._coz(r_edges, diodes, fixed, hedef, adj)

    def _coz(self, r_edges, diodes, fixed, hedef, adj=None) -> dict[str, float | None]:
        adj = adj if adj is not None else self.komsuluk(r_edges, diodes)
        ada: set[str] = set()
        yigin = [n for n in hedef if n not in fixed]
        while yigin:
            n = yigin.pop()
            if n in ada:
                continue
            ada.add(n)
            if len(ada) > 400:
                break
            for m in adj.get(n, ()):
                if m not in fixed and m not in ada:
                    yigin.append(m)
        if not ada:
            return {}
        e2 = self.ada_direncleri(r_edges, ada)
        d2 = self.ada_diyotlari(diodes, ada)
        states = [True] * len(d2)
        solved: dict[str, float] = {}
        for _ in range(25):
            solved = simulate._nodal_solve(fixed, e2, d2, states)

            def v(n):
                return fixed.get(n, solved.get(n))
            yeni = []
            for d, on in zip(d2, states):
                va, vk = v(d["anode"]), v(d["cathode"])
                if va is None or vk is None:
                    yeni.append(False)
                elif on:
                    yeni.append((va - vk - d["vf"]) / simulate._RD_ON > 1e-9)
                else:
                    yeni.append((va - vk) > d["vf"] + 1e-3)
            if yeni == states:
                break
            states = yeni
        return {n: solved.get(n) for n in ada}


_CIKIS_ROLLERI = {"fault_out", "current_sense_out", "gate_high", "gate_low", "gate",
                  "charge_pump_out", "reset"}


def _cikis_mi(ctx, c, p) -> bool:
    """Pin bir ÇIKIŞ mı (hattı süren)? Reset iki yönlüdür: MCU NRST giriş,
    denetleyici /RESET çıkış — yalnız pin tipi çıkışsa ya da parça gerilim
    denetleyicisiyse çıkış sayılır."""
    tip = (p.pintype or "")
    if tip in ("output", "tri_state", "power_out", "open_collector"):
        return True
    rol = ctx.rol(c, p)
    if rol == "reset":
        return (c.type or "") == "Supervisor"
    return rol in _CIKIS_ROLLERI or bool(_CIKIS_ADI.match((p.name or "").strip().upper()))


def _pin_bul(comp: Component, ad):
    """Pin numarası ya da adıyla pin (ad karşılaştırması açıklama/alternatif
    toleranslı)."""
    if ad is None:
        return None
    t = str(ad).strip()
    for p in comp.pins:
        if str(p.pin).upper() == t.upper():
            return p
    from .knowledge.pinspec import ad_uyumlu
    for p in comp.pins:
        if p.name and t and ad_uyumlu(t, p.name) and \
                re.sub(r"\W", "", t).upper() in re.sub(r"\W", "", p.name).upper():
            return p
    return None


_TIP_AD = {"MCU": "mikrodenetleyici", "CPU": "işlemci", "DSP": "DSP", "FPGA": "FPGA",
           "CPLD": "CPLD", "Regulator": "regülatör", "OpAmp": "op-amp",
           "Comparator": "karşılaştırıcı", "Memory": "bellek", "Transceiver": "alıcı-verici",
           "Driver": "sürücü", "ADC": "ADC", "DAC": "DAC", "Logic": "lojik",
           "IO-Expander": "I/O genişletici", "RTC": "gerçek zaman saati",
           "Ethernet": "Ethernet PHY", "RF": "RF", "Supervisor": "gerilim denetleyici"}
_YARIM_VREF = re.compile(r"V_?REF\s*/\s*2|0[.,]5\s*[×x*]\s*V_?REF|REF\s+geriliminin\s+yar[ıi]s",
                         re.I)
_CIKIS_ADI = re.compile(r"^(V?OUT[A-D\d]?|OUT_?[A-D\d]|[A-D]?OUT|DOUT|SDO|MISO|TXD?\d?)$")


class _Katman:
    """Komşuluk görünümü: temel sözlük + çıkarılan/eklenen kenarlar."""

    def __init__(self, temel, cikan, eklenen):
        self.temel = temel
        self.cikan: dict[str, set] = {}
        self.eklenen: dict[str, set] = {}
        for a, b in cikan:
            self.cikan.setdefault(a, set()).add(b)
            self.cikan.setdefault(b, set()).add(a)
        for a, b in eklenen:
            self.eklenen.setdefault(a, set()).add(b)
            self.eklenen.setdefault(b, set()).add(a)

    def get(self, n, varsayilan=()):
        s = self.temel.get(n, set())
        if n in self.cikan or n in self.eklenen:
            s = (set(s) - self.cikan.get(n, set())) | self.eklenen.get(n, set())
        return s or varsayilan


class _KenarIx:
    """Temel direnç/diyot listelerinin refdes ve net indeksleri."""
    __slots__ = ("r_ref", "r_net", "d_ref", "d_net")

    def __init__(self, r_edges, diodes):
        self.r_ref: dict[str, list[int]] = {}
        self.r_net: dict[str, list[int]] = {}
        self.d_ref: dict[str, list[int]] = {}
        self.d_net: dict[str, list[int]] = {}
        for i, (a, b, _r, ref) in enumerate(r_edges):
            self.r_ref.setdefault(ref, []).append(i)
            self.r_net.setdefault(a, []).append(i)
            if b != a:
                self.r_net.setdefault(b, []).append(i)
        for i, d in enumerate(diodes):
            self.d_ref.setdefault(d["refdes"], []).append(i)
            self.d_net.setdefault(d["anode"], []).append(i)
            if d["cathode"] != d["anode"]:
                self.d_net.setdefault(d["cathode"], []).append(i)


class _Fark:
    """Temel listeden bir parçanın elemanları çıkarılmış, `ek` eklenmiş görünüm.

    Her arıza denemesinde bütün kartın kenar listesini kopyalamamak için:
    yineleme sırası `[e for e in taban if ref(e) != ref] + ek` ile aynıdır."""
    __slots__ = ("taban", "ref", "ek", "_r")

    def __init__(self, taban, ref, ek=(), direnc=True):
        self.taban, self.ref, self.ek, self._r = taban, ref, list(ek), direnc

    def __iter__(self):
        ref = self.ref
        if self._r:
            for e in self.taban:
                if e[3] != ref:
                    yield e
        else:
            for d in self.taban:
                if d["refdes"] != ref:
                    yield d
        yield from self.ek

    def __len__(self):
        return sum(1 for _ in self)


def _fark_parcalari(liste):
    if isinstance(liste, _Fark):
        return liste.taban, liste.ref, liste.ek
    return liste, None, ()


def _surulen_erisim(ctx, r_edges, adj=None) -> set[str]:
    """Sürülen netlerden dirençlerle (sabit rail’lerden geçmeden) ulaşılan netler."""
    if r_edges is ctx.r_edges and hasattr(ctx, "_surulen_temel"):
        return ctx._surulen_temel
    adj = adj if adj is not None else ctx.komsuluk(r_edges)
    gorulen = set(ctx.surulen)
    yigin = list(ctx.surulen)
    while yigin:
        n = yigin.pop()
        for m in adj.get(n, ()):
            if m not in gorulen and m not in ctx.fixed:
                gorulen.add(m)
                yigin.append(m)
    if r_edges is ctx.r_edges:
        ctx._surulen_temel = gorulen
    return gorulen


# ------------------------------------------------------------- desenler
def _fet_uclari(comp: Component) -> dict[str, str] | None:
    """MOSFET/BJT uç rolleri pin ADINDAN: {'ctrl','load','com'} → net."""
    from .transistor import terminal_role
    uclar: dict[str, str] = {}
    for p in comp.pins:
        r = terminal_role(p.name)
        if r and p.net:
            uclar.setdefault(r[0], p.net)
    return uclar if len(uclar) == 3 else None


def _yarim_kopruler(ctx: Baglam) -> list[dict]:
    """Üst+alt anahtar çiftleri: üstün kaynağı = altın akacı (faz düğümü)."""
    fetler = []
    for comp in ctx.board.components.values():
        if comp.type != "Transistor":
            continue
        u = _fet_uclari(comp)
        if u:
            fetler.append((comp, u))
    out = []
    for ust, uu in fetler:
        for alt, ua in fetler:
            if ust is alt or uu["com"] != ua["load"]:
                continue
            faz = uu["com"]
            besleme = uu["load"]
            if besleme in ctx.ground:
                continue
            out.append({"ust": ust.refdes, "alt": alt.refdes, "faz": faz,
                        "besleme": besleme, "alt_kaynak": ua["com"],
                        "ust_gate": uu["ctrl"], "alt_gate": ua["ctrl"]})
    return out


def _gate_suren_pin(ctx: Baglam, gate_net: str, derinlik: int = 2):
    """Gate netini süren entegre pini (doğrudan ya da seri direnç üzerinden)."""
    gorulen, sinir = {gate_net}, [gate_net]
    for _ in range(derinlik + 1):
        sonraki = []
        for n in sinir:
            for c, p in ctx.ic_pinleri(n):
                if ctx.rol(c, p) in ("gate_high", "gate_low", "gate"):
                    return c, p, n
            for c, p in ctx.on_net.get(n, []):
                if c.type == "Resistor" and len(_nets(c)) == 2:
                    m = next(x for x in _nets(c) if x != n)
                    if m not in gorulen and m not in ctx.ground and m not in ctx.power:
                        gorulen.add(m)
                        sonraki.append(m)
        sinir = sonraki
    return None


# rol → arızayı yakalamanın pratik yolu
_ROL_TEST = {
    "charge_pump": "sürücü etkinken VCP (pompa çıkışı) gerilimi ölçülerek — pompa "
                   "çalışmıyorsa VCP ≈ besleme seviyesinde kalır",
    "charge_pump_out": "sürücü etkinken VCP gerilimi ve dalgalanması ölçülerek",
    "bootstrap": "anahtarlama sırasında BST–SW (faz) gerilimi ölçülerek",
    "soft_start": "açılışta SS ucu ve çıkışın yükselme eğimi osiloskopla izlenerek",
    "compensation": "yük basamağı testinde çıkış dalgalanması/osilasyon izlenerek",
    "timing": "anahtarlama frekansı (SW/OSC) ölçülerek",
    "crystal": "osilatör çıkışında salınım (frekans/genlik) ölçülerek",
    "supply": "ICT kapasitans ölçümü ya da besleme dalgalanması osiloskopla",
    "internal_ldo": "dahili regülatör ucu (DVDD/INTVCC) gerilimi ölçülerek",
    "reference": "referans ucu gerilimi ve gürültüsü ölçülerek",
    "gate_high": "gate–source dalga şekli osiloskopla",
    "gate_low": "gate–source dalga şekli osiloskopla",
    "gate": "gate–source dalga şekli osiloskopla",
    "i2c": "I2C haberleşmesi (cihaz ACK veriyor mu) denenerek",
    "fault_out": "arıza hattı seviyesi ölçülerek / yazılımdan okunarak",
}


# ------------------------------------------------------------- arıza motoru
class _Deneme:
    """Tek parça + tek mod için etki toplayıcı."""

    def __init__(self, ctx: Baglam, comp: Component, mod: str, deger=None):
        self.ctx, self.comp, self.mod, self.deger = ctx, comp, mod, deger
        self.etkiler: list[_Etki] = []
        self.dc_degisen: dict[str, tuple] = {}
        # ölçüm imzası: net → sağlam/arızalı gerilim ve durum (teşhis için)
        self.imza: dict[str, dict] = {}
        self.kayip_raylar: list[str] = []
        self.not_: list[str] = []
        self._once: dict = {}
        self._sonra: dict = {}
        self._esik_islenen: set = set()

    def ekle(self, *a, **k):
        self.etkiler.append(_Etki(*a, **k))

    # ---- 1) DC yeniden çözüm
    def _dc_modeli(self):
        if getattr(self, "_model", None) is None:
            self._model = self._dc_modeli_kur()
            r_edges, diodes, _k = self._model
            ref = self.comp.refdes
            ctx = self.ctx
            ix = ctx.kenar_ix()
            cikan_r = [(ctx.r_edges[i][0], ctx.r_edges[i][1]) for i in ix.r_ref.get(ref, ())]
            ekl_r = [(e[0], e[1]) for e in r_edges.ek if e[3] == ref]
            cikan_d = [] if diodes is ctx.diodes else \
                [(ctx.diodes[i]["anode"], ctx.diodes[i]["cathode"]) for i in ix.d_ref.get(ref, ())]
            # direnç kenarı hem çıkıp hem eklenmişse (değeri okunamadı) fark yok
            ortak = set(cikan_r) & set(ekl_r)
            cikan_r = [x for x in cikan_r if x not in ortak]
            ekl_r = [x for x in ekl_r if x not in ortak]
            self._adj_d = self.ctx.katman(cikan_r + cikan_d, ekl_r, diyotlu=True)
            self._adj_r = self.ctx.katman(cikan_r, ekl_r, diyotlu=False)
        return self._model

    def _dc_modeli_kur(self):
        ctx, comp, mod = self.ctx, self.comp, self.mod
        nets = _nets(comp)
        ix = ctx.kenar_ix()
        r_edges = _Fark(ctx.r_edges, comp.refdes)          # eklenenler: r_edges.ek
        diodes = _Fark(ctx.diodes, comp.refdes, direnc=False)
        _ri = ix.r_ref.get(comp.refdes)
        eski_r = ctx.r_edges[_ri[0]] if _ri else None
        kisa_cift = None
        if mod == "kisa" and len(nets) >= 2:
            kisa_cift = (nets[0], nets[1])
        elif mod == "pin_kisa":
            p = _pin_bul(comp, self.deger)
            gnd = sorted(ctx.ground)[0] if ctx.ground else None
            if p is not None and p.net and gnd and p.net not in ctx.ground:
                kisa_cift = (p.net, gnd)
        elif mod in ("ds_kisa", "gs_kisa", "gd_kisa"):
            u = _fet_uclari(comp)
            if u:
                kisa_cift = {"ds_kisa": (u["load"], u["com"]),
                             "gs_kisa": (u["ctrl"], u["com"]),
                             "gd_kisa": (u["ctrl"], u["load"])}[mod]
        elif mod == "deger" and len(nets) == 2 and comp.type != "Resistor":
            # kondansatör/bobin değeri DC çalışma noktasını değiştirmez
            if eski_r:
                r_edges.ek.append(eski_r)
        elif mod == "deger" and len(nets) == 2:
            r_yeni = r_deger(self.deger)
            if r_yeni is not None:
                r_edges.ek.append((nets[0], nets[1], max(r_yeni, _MIN_R), comp.refdes))
            elif eski_r:
                r_edges.ek.append(eski_r)            # okunamayan değer: değişiklik yok
                self.not_.append(f"'{self.deger}' değeri okunamadı — hesap yapılmadı")
        elif mod == "acik":
            pass                                   # eleman çıkarıldı
        elif mod not in ("kisa",):
            # ds_acik vb.: DC modelde transistör zaten yok — değişiklik yok
            if eski_r:
                r_edges.ek.append(eski_r)
            diodes = ctx.diodes
        if kisa_cift and kisa_cift[0] != kisa_cift[1]:
            r_edges.ek.append((kisa_cift[0], kisa_cift[1], _MIN_R, comp.refdes))
        return r_edges, diodes, kisa_cift

    def dc(self):
        ctx = self.ctx
        r_edges, diodes, kisa_cift = self._dc_modeli()
        # ray–ray / ray–toprak kısa devresi: iki SABİT düğüm birbirine bağlanır
        if kisa_cift:
            a, b = kisa_cift
            va, vb = ctx.fixed.get(a), ctx.fixed.get(b)
            yol = any(e.get("via") == self.comp.refdes and {e.get("from"), e.get("to")} == {a, b}
                      for e in ctx.pt_edges)
            if yol and va is not None and vb is not None:
                # kısa devre olan parça iki rayı bağlayan SERİ yol elemanıdır (seri
                # diyot / ferrit / köprü): raylar çökmez, alt ray üst rayın
                # gerilimine çıkar (aradaki düşüm kalkar)
                ust, alt = (a, b) if va >= vb else (b, a)
                if abs(va - vb) <= 0.1:
                    return           # aradaki düşüm ihmal edilebilir: DC'de fark yok
                self.ekle("seri_kisa", f"{self.comp.refdes} kısa → {alt} rail’i {_fmt_v(ctx.fixed.get(alt))} "
                          f"yerine {ust} gerilimine ({_fmt_v(ctx.fixed.get(ust))}) çıkar; aradaki "
                          f"{abs(va - vb):.2g} V düşüm kalkar", "hesap", "düşük", "yüksek", netler=[ust, alt])
                return
            if va is not None and vb is not None and abs(va - vb) > 0.1:
                self._ray_kisa(a, b, va, vb)
                return
        if self.mod in ("gd_kisa", "g_acik"):
            return       # yük/transistör DC modelde yok: sonuç kurallarla anlatılır
        hedef = list({n for n in _nets(self.comp)})
        once = ctx.coz(ctx.r_edges, ctx.diodes, ctx.fixed, hedef)
        sonra = ctx.coz(r_edges, diodes, ctx.fixed, hedef, adj=self._adj_d)
        self._once, self._sonra = once, sonra
        self._akim_guc(once, sonra, r_edges, diodes)
        surulen = (_surulen_erisim(ctx, ctx.r_edges) |
                   _surulen_erisim(ctx, r_edges, adj=self._adj_r)) \
            if ctx.surulen else set()
        for n in sorted(set(once) | set(sonra)):
            a, b = once.get(n), sonra.get(n)
            if n in ctx.fixed or n in ctx.fb_netleri or n in surulen:
                continue
            # yalnız bu parçaya bağlı (başka ucu olmayan) net: yüzmesi önemsiz
            if not any(c.refdes != self.comp.refdes for c, _p in ctx.on_net.get(n, [])):
                continue
            if _degisti(a, b):
                self.dc_degisen[n] = (a, b)
                self.imza.setdefault(n, {"saglam": a, "arizali": b,
                                         "durum": "yüzer" if b is None else "değişir"})
        if self.dc_degisen:
            satir = [(f"{n}: {_fmt_v(a)} → {_fmt_v(b)}" if a is not None else
                      f"{n}: (DC'de serbest/entegre sürer) → kalıcı olarak {_fmt_v(b)}")
                     for n, (a, b) in list(self.dc_degisen.items())]
            ek = ""
            onem = "yüksek" if any(b is None for _a, b in self.dc_degisen.values()) else "orta"
            self.ekle("dc", "DC çalışma noktası değişir: " + "; ".join(satir) + ek,
                      "hesap", onem, "yüksek", netler=list(self.dc_degisen))
        # kısa devre edilen elemandan geçen akım (iki ucu da biliniyorsa)
        if kisa_cift:
            a, b = kisa_cift
            va = ctx.fixed.get(a, sonra.get(a))
            vb = ctx.fixed.get(b, sonra.get(b))
            va0 = ctx.base_v.get(a)
            vb0 = ctx.base_v.get(b)
            if va0 is not None and vb0 is not None and abs(va0 - vb0) > 0.5 and \
                    (a in ctx.fixed or b in ctx.fixed):
                self.not_.append(f"normalde uçlar arası {abs(va0 - vb0):.3g} V")

    def _akim_guc(self, once, sonra, r_edges, diodes):
        """Adadaki dirençlerin gücü (kılıf anma gücüyle) ve diyot/LED akımları."""
        ctx = self.ctx

        def v(cozum, n):
            return ctx.fixed.get(n, cozum.get(n))
        eski = ctx.__dict__.get("_eski_r")
        if eski is None:
            eski = ctx._eski_r = {e[3]: e for e in ctx.r_edges}
        for a, b, r, ref in ctx.ada_direncleri(r_edges, sonra):
            if a not in sonra and b not in sonra:
                continue
            va, vb = v(sonra, a), v(sonra, b)
            if va is None or vb is None:
                continue
            p1 = (va - vb) ** 2 / r
            p0 = None
            if ref in eski:
                e0 = eski[ref]
                a0, b0 = v(once, e0[0]), v(once, e0[1])
                if a0 is not None and b0 is not None:
                    p0 = (a0 - b0) ** 2 / e0[2]
            if ref == self.comp.refdes and self.mod == "kisa":
                continue            # kısa devre edilen elemanın kendisi değil
            comp = ctx.board.components.get(ref)
            anma, kilif = _anma_gucu(comp) if comp else (None, None)
            artis = p0 is not None and p1 > max(3 * p0, p0 + 0.01)
            if anma and p1 > anma:
                self.ekle("guc", f"{ref} ({comp.value}, {kilif}) üzerindeki güç "
                          f"{p1 * 1000:.3g} mW — kılıf anma gücü ≈ {anma * 1000:.0f} mW "
                          f"aşılır{f' (normalde {p0 * 1000:.3g} mW)' if p0 is not None else ''}: "
                          "direnç aşırı ısınır/yanar (açık devreye gidebilir)",
                          "hesap", "kritik", "yüksek", parcalar=[ref])
            elif artis and p1 > 0.05:
                self.ekle("guc", f"{ref} gücü {p0 * 1000:.3g} mW → {p1 * 1000:.3g} mW "
                          "(kılıf anma gücü bilinmiyor — kontrol edin)", "hesap",
                          "orta", "yüksek", parcalar=[ref])
        # diyot / LED akımı
        for d in ctx.ada_diyotlari(ctx.diodes, sonra):
            if d["anode"] not in sonra and d["cathode"] not in sonra:
                continue
            if d["refdes"] == self.comp.refdes:
                continue

            def akim(cozum):
                va, vk = v(cozum, d["anode"]), v(cozum, d["cathode"])
                if va is None or vk is None:
                    return None
                i = (va - vk - d["vf"]) / simulate._RD_ON
                return max(i, 0.0)
            i0, i1 = akim(once), akim(sonra)
            if i0 is None or i1 is None:
                continue
            if abs(i1 - i0) > max(5e-4, 0.3 * max(i0, i1)):
                tur = "LED" if d["kind"] == "LED" else "diyot"
                ek = ""
                if i1 > 0.05:
                    ek = " — aşırı akım: eleman zorlanır/yanar"
                elif i1 < 1e-4 <= i0:
                    ek = " — iletimden çıkar (LED söner)"
                self.ekle("diyot_akim", f"{d['refdes']} {tur} akımı {i0 * 1000:.3g} mA → "
                          f"{i1 * 1000:.3g} mA{ek}", "hesap",
                          "kritik" if i1 > 0.05 else "orta", "orta",
                          parcalar=[d["refdes"]])

    def _ray_kisa(self, a, b, va, vb):
        ray = a if a not in self.ctx.ground else b
        diger = b if ray == a else a
        hedef = "toprağa" if diger in self.ctx.ground else f"{diger} rail’ine"
        kaynak = (self.ctx.rails.get(ray) or {}).get("produced_by") or \
            (self.ctx.rails.get(ray) or {}).get("sources") or []
        sinir = self.ctx.akim_siniri(ray)
        self.ekle("ray_kisa",
                  f"{ray} ({_fmt_v(self.ctx.fixed.get(ray))}) doğrudan {hedef} kısa "
                  f"devre olur → rail çöker; " + sinir["metin"],
                  "hesap", "kritik", "yüksek", netler=[ray, diger],
                  parcalar=list(dict.fromkeys(list(kaynak) + ([sinir["parca"]]
                                                               if sinir["parca"] else []))))
        self._ray_kaybi([ray], neden="kısa devre")

    # ---- 2) güç ağacı
    def guc_agaci(self):
        if self.mod not in ("acik", "ds_acik") or self.ctx.ic_mi.get(self.comp.refdes):
            return                   # entegrenin kendisi entegre() adımında anlatılır
        # bölücü/pull-up direnci "ray köprüsü" değildir: o durumu DC çözüm
        # (hesap) anlatır. Köprü sayılanlar: bobin/ferrit/sigorta, 0–10 Ω.
        if self.comp.type == "Resistor" and (r_deger(self.comp.value) or 0) > 10:
            return
        if self.comp.type == "Diode":
            return                   # seri diyotu _seri_diyot anlatır (rail kaybı dahil)
        kopan = []
        for e in self.ctx.pt_edges:
            if e.get("via") != self.comp.refdes:
                continue
            # Kenarın yönü her zaman güvenilir değil (köprü pasiflerde iki
            # taraf da "ray"dır): kaynağı OLMAYAN taraf aşağı akıştır.
            for hedef in (e.get("to"), e.get("from")):
                if hedef in kopan or hedef is None:
                    continue
                ray = self.ctx.rails.get(hedef) or {}
                if ray.get("sources"):
                    continue
                baska = [x for x in self.ctx.pt_edges if x.get("via") != self.comp.refdes
                         and hedef in (x.get("to"),) and x.get("kind") == "regulator"]
                baska += [x for x in ray.get("produced_by") or []
                          if x != self.comp.refdes and self.ctx.board.components.get(x)
                          and self.ctx.board.components[x].type not in ("Resistor",)]
                if not baska:
                    kopan.append(hedef)
                    break
        if kopan:
            self.ekle("ray_kopuk",
                      f"{', '.join(kopan)} rail’i beslendiği yoldan kopar ({self.comp.refdes} "
                      "rail yolunda seri eleman) → rail gerilimi kaybolur",
                      "güç-ağacı", "kritik", "yüksek", netler=kopan)
            self._ray_kaybi(kopan, neden="besleme yolu açık")

    def _asagi_akis(self, ray: str, kayip: set) -> list[str]:
        """Bu rail’den beslenen (regülatör/filtre) ve başka beslemesi olmayan rail’ler."""
        out = []
        for e in self.ctx.pt_edges:
            for kaynak, hedef in ((e.get("from"), e.get("to")),
                                  (e.get("to"), e.get("from"))):
                if kaynak != ray or hedef in kayip or hedef is None:
                    continue
                if e.get("kind") == "regulator" and kaynak != e.get("from"):
                    continue                    # regülatör yalnız ileri yönde
                via = self.ctx.board.components.get(e.get("via") or "")
                if via is not None and via.type == "Resistor" and \
                        (r_deger(via.value) or 0) > 10:
                    continue                    # bölücü/pull-up direnci ray köprüsü değil
                h = self.ctx.rails.get(hedef) or {}
                if h.get("sources"):
                    continue                    # konnektörden beslenen ray bağımsız
                baska = [x for x in self.ctx.pt_edges if x is not e and
                         x.get("to") == hedef and x.get("from") not in kayip and
                         x.get("kind") == "regulator"]
                if not baska and hedef not in out:
                    out.append(hedef)
        return out

    def _ray_kaybi(self, raylar: list[str], neden: str):
        """Kaybolan rail’lerden beslenen regülatör rail’lerini ve tüketicileri zincirle."""
        kayip, sira = set(self.kayip_raylar), list(raylar)
        while sira:
            r = sira.pop()
            if r in kayip:
                continue
            kayip.add(r)
            sira.extend(self._asagi_akis(r, kayip))
        yeni = sorted(kayip - set(self.kayip_raylar))
        self.kayip_raylar = sorted(kayip)
        for r in yeni:
            v0 = self.ctx.fixed.get(r, (self.ctx.rails.get(r) or {}).get("voltage"))
            self.imza.setdefault(r, {"saglam": v0, "arizali": 0.0, "durum": "kayıp"})
        zincir = sorted(set(yeni) - set(raylar))
        tuketici = sorted({c for r in yeni for c in self.ctx.beslenenler(r)})
        if zincir:
            self.ekle("ray_zincir",
                      f"zincirleme: {', '.join(zincir)} rail’i da kaybolur "
                      "(regülatörü/filtresi kaybolan rail’den besleniyor)",
                      "güç-ağacı", "kritik", "yüksek", netler=zincir)
        if tuketici:
            mcu = [r for r in tuketici if (self.ctx.board.components[r].type or "")
                   in ("MCU", "CPU", "DSP", "FPGA", "CPLD")]
            ek = (" — işlemci/FPGA beslemesiz: kartın kontrolü tamamen durur"
                  if mcu else "")
            self.ekle("beslemesiz",
                      f"beslemesiz kalan entegreler ({len(tuketici)}): "
                      + ", ".join(self.ctx.tanim(r) for r in tuketici)
                      + "" + ek,
                      "güç-ağacı", "kritik", "yüksek", parcalar=tuketici)

    # ---- 3) regülatör geri beslemesi
    def regulator(self):
        ctx = self.ctx
        r_edges, diodes, _k = self._dc_modeli()
        for reg in ctx.regulators:
            comp_r = ctx.board.components.get(reg.get("refdes"))
            if comp_r is None:
                continue
            for p in comp_r.pins:
                if not p.net or ctx.rol(comp_r, p) != "feedback":
                    continue
                fb = p.net
                if fb in ctx.fixed:
                    continue
                for out in reg.get("outputs") or []:
                    vout = ctx.fixed.get(out)
                    if not vout:
                        continue
                    once = ctx.coz(ctx.r_edges, ctx.diodes, ctx.fixed, [fb])
                    vfb0 = once.get(fb)
                    if vfb0 is None or abs(vfb0) < 1e-6:
                        continue
                    # bu parça FB adasında mı?
                    if self.comp.refdes not in {e[3] for e in ctx.ada_direncleri(ctx.r_edges, once)} | \
                            {e[3] for e in ctx.ada_direncleri(r_edges, once)}:
                        continue
                    sonra = ctx.coz(r_edges, diodes, ctx.fixed, [fb], adj=self._adj_d)
                    vfb1 = sonra.get(fb)
                    self._fb_sonucu(comp_r, p, out, vout, vfb0, vfb1)

    def _fb_sonucu(self, reg, pin, out, vout, vfb0, vfb1):
        k0 = vfb0 / vout
        etiket = f"{reg.refdes} ({reg.manufacturer_pn or reg.part_number or reg.value or 'regülatör'}) FB (pin {pin.pin})"
        if vfb1 is None:
            self.ekle("regulasyon",
                      f"{etiket} ucu yüzer kalır → regülasyon tanımsız: {out} "
                      f"({_fmt_v(vout)}) kontrolsüz kalır (çoğu regülatörde çıkış "
                      "maksimuma kaçar ya da hiç çıkmaz)", "regülatör", "kritik",
                      "orta", netler=[out], parcalar=[reg.refdes])
            self._yeni_ray_gerilimi(out, None)
            return
        k1 = vfb1 / vout
        vin = self._giris_gerilimi(reg)
        dusurucu = vin is not None and vin * vout > 0 and abs(vin) > abs(vout)
        if abs(k1) < 0.02 * abs(k0):
            tahmin = (f" — düşürücü (LDO/buck) olduğundan çıkış girişe ({_fmt_v(vin)}) "
                      "yaklaşır" if dusurucu else "")
            self.ekle("regulasyon",
                      f"{etiket} toprağa çekilir (FB ≈ 0 V, normalde {_fmt_v(vfb0)}) "
                      f"→ hata yükselteci çıkışı sonuna dayanır: {out} regüle "
                      f"edilmez, hedef değerinden ({_fmt_v(vout)}) uzaklaşıp "
                      f"maksimuma kaçar{tahmin} — çıkıştaki entegreler için aşırı "
                      "gerilim riski", "regülatör", "kritik", "orta",
                      netler=[out], parcalar=[reg.refdes])
            self._yeni_ray_gerilimi(out, vin if dusurucu else None)
            return
        vyeni = vout * k0 / k1
        vref = self.ctx.esik(reg, pin)
        ds_ek = ""
        if vref and abs(vyeni) > 0:
            ds_ek = (f"; veri sayfası: FB referansı {vref:g} V → VOUT = VREF/k' ≈ "
                     f"{_fmt_v(vref / k1 * (1 if vout > 0 else -1))}")
        if dusurucu and abs(vyeni) > abs(vin):
            self.not_.append(f"hesaplanan {_fmt_v(vyeni)} giriş geriliminden büyük — "
                             f"çıkış ≈ {_fmt_v(vin)} ile sınırlı kalır (dropout)")
            vyeni = vin
        if not _degisti(vout, vyeni):
            return
        self.ekle("regulasyon",
                  f"{etiket} bölücü oranı değişir (k: {k0:.4g} → {k1:.4g}) → {out} "
                  f"{_fmt_v(vout)} yerine ≈ {_fmt_v(vyeni)} olur (VOUT·k/k'){ds_ek}",
                  "regülatör", "kritik" if abs(vyeni) > abs(vout) * 1.1 else "yüksek",
                  "yüksek", netler=[out], parcalar=[reg.refdes])
        self._yeni_ray_gerilimi(out, vyeni)

    def _giris_gerilimi(self, reg: Component) -> float | None:
        for e in self.ctx.pt_edges:
            if e.get("via") == reg.refdes and e.get("kind") == "regulator":
                v = self.ctx.fixed.get(e.get("from"))
                if v is not None:
                    return v
        return None

    def _yeni_ray_gerilimi(self, ray, v):
        """Rail gerilimi değişince tüketicilerin besleme sınırı (veri sayfası)
        ve bu rail’den beslenen regülatörlerin hâlâ regüle edip edemediği."""
        from .kontrol import gerilim_araligi
        v0 = self.ctx.fixed.get(ray)
        self.imza[ray] = {"saglam": v0, "arizali": v,
                          "durum": "kontrolsüz" if v is None else
                          ("maksimum" if v0 is not None and abs(v) > abs(v0) * 1.1 else "değişir")}
        if v is None:
            return
        for e in self.ctx.pt_edges:
            if e.get("from") != ray or e.get("kind") != "regulator":
                continue
            hedef = e.get("to")
            v_hedef = self.ctx.fixed.get(hedef)
            if v_hedef is None or hedef in self.kayip_raylar:
                continue
            if v * v_hedef > 0 and abs(v) < abs(v_hedef) + 0.2:
                self.ekle("regulasyon",
                          f"{e.get('via')} girişi {_fmt_v(v)} olur — {hedef} "
                          f"({_fmt_v(v_hedef)}) üretmek için yetersiz (giriş ≤ çıkış "
                          f"+ düşüm): {hedef} regüle edilemez, ≈ giriş − düşüm "
                          "seviyesine iner", "güç-ağacı", "kritik", "yüksek",
                          netler=[ray, hedef], parcalar=[e.get("via")])
                self._ray_kaybi([hedef], neden="giriş yetersiz")
        for c, p in self.ctx.ic_pinleri(ray):
            if self.ctx.rol(c, p) not in ("supply", "internal_ldo"):
                continue
            vmin, vmax, vabs = gerilim_araligi(p.electrical)
            if vabs is not None and abs(v) > vabs:
                self.ekle("asiri_gerilim",
                          f"{c.refdes} pin {p.pin} ({p.name}) mutlak maksimumu "
                          f"{vabs:g} V — {_fmt_v(v)} ile kalıcı hasar riski",
                          "hesap", "kritik", "yüksek", netler=[ray], parcalar=[c.refdes])
            elif vmax is not None and abs(v) > vmax * 1.03:
                self.ekle("asiri_gerilim",
                          f"{c.refdes} pin {p.pin} ({p.name}) çalışma aralığı "
                          f"{vmin:g}–{vmax:g} V dışında ({_fmt_v(v)})",
                          "hesap", "yüksek", "yüksek", netler=[ray], parcalar=[c.refdes])
            elif vmin is not None and abs(v) < vmin * 0.97:
                self.ekle("dusuk_gerilim",
                          f"{c.refdes} pin {p.pin} ({p.name}) en az {vmin:g} V ister "
                          f"— {_fmt_v(v)} ile çalışmaz/UVLO'da kalır",
                          "hesap", "yüksek", "yüksek", netler=[ray], parcalar=[c.refdes])

    # ---- 4) pin rolleri
    def pin_rolleri(self):
        tur = _parca_turu(self.comp)
        mod = {"acik": "acik", "kisa": "kisa"}.get(self.mod)
        if tur not in ("C", "R", "D") or mod is None:
            return
        if mod == "kisa" and self.kayip_raylar:
            return                   # ray kısa devresi zaten anlatıldı
        nets = _nets(self.comp)
        topraga = any(m in self.ctx.ground for m in nets)
        gruplar: dict[str, list] = {}
        for n in nets:
            for c, p in self.ctx.ic_pinleri(n):
                rol = self.ctx.rol(c, p)
                if not rol:
                    continue
                # veri sayfası bu pinin boşta/formül davranışını SAYIYLA
                # veriyorsa genel kural yerine o kullanılır (TPS3808 CT:
                # boşta 20 ms — genel "gecikme sıfıra yaklaşır" kuralı yanlış)
                if rol == "timing" and tur == "C" and topraga and \
                        self._zamanlama_pini(c, p, n, mod):
                    continue
                if rol in ("supply", "internal_ldo", "reference", "crystal") and \
                        tur == "C" and not topraga:
                    continue      # toprağa gitmeyen C dekuplaj değildir
                if rol == "supply" and tur == "C":
                    sahip = self.ctx.dekuplaj_sahibi(self.comp.refdes)
                    if sahip and sahip != c.refdes:
                        continue  # bu dekuplaj başka entegreye atanmış
                if rol in ("gate_high", "gate_low", "gate") and tur == "R" and \
                        not self._seri_mi(n):
                    continue
                # pull-up/pull-down kuralları yalnız öbür ucu SABİT raya giden
                # dirençte: hattaki seri direnç pull-up değildir
                if rol in ("i2c", "fault_out", "enable", "reset", "address") and \
                        tur == "R" and not any(m in self.ctx.fixed for m in nets if m != n):
                    continue
                if not rol_etkisi(rol, tur, mod):
                    continue
                if all(x[0].refdes != c.refdes for x in gruplar.get(rol, [])):
                    gruplar.setdefault(rol, []).append((c, p, n))
        for rol, liste in gruplar.items():
            metin, onem, guven = rol_etkisi(rol, tur, mod)
            if len(liste) == 1:
                c, p, n = liste[0]
                hedef = (f"{c.refdes} ({c.manufacturer_pn or c.part_number or c.value or ''}) "
                         f"pin {p.pin} {p.name or ''} — {ROL_ETIKET.get(rol, rol)}")
            else:
                hedef = (f"{ROL_ETIKET.get(rol, rol)} — {len(liste)} entegre: "
                         + ", ".join(f"{c.refdes}.{p.name or p.pin}" for c, p, _n in liste)
                         + "")
            dinamik = rol in ("compensation",) or (tur == "C" and mod == "acik"
                                                   and rol in ("supply", "reference"))
            self.ekle("pin_rolu", f"{hedef}: {metin}", "kural", onem, guven,
                      netler=sorted({n for _c, _p, n in liste}),
                      parcalar=[c.refdes for c, _p, _n in liste], dinamik=dinamik,
                      test=self._rol_testi(rol, liste[0][0]))
            if rol in ("charge_pump", "charge_pump_out", "bootstrap", "internal_ldo"):
                for c, _p, _n in liste:
                    self._fault_zinciri(c)

    def _zamanlama_pini(self, c: Component, p, n: str, mod: str) -> bool:
        """Zamanlama pinine bağlı kondansatör eksik: veri sayfasının boşta
        süresi (ve formülle hesaplanan nominal) ile anlatılır. Anlatıldıysa
        True — genel rol kuralı ve ham veri sayfası cümleleri atlanır."""
        from .topology import parse_c
        if mod != "acik":
            return False
        ctx = self.ctx
        caps = ctx.toprak_c(n)
        c0 = sum(parse_c(x.value) or 0 for x in caps)
        c1 = sum(parse_c(x.value) or 0 for x in caps if x.refdes != self.comp.refdes)
        if c1 > 0:
            return False                 # paralel kondansatör kalıyor: süre değişir, boşa düşmez
        z = ctx.zaman(c, p, c0 or None)
        if not z.get("acik_s"):
            return False
        nic = z.get("nicelik") or "süre"
        acik = dsnot.fmt_sure(z["acik_s"]) + (
            f" ({dsnot.fmt_sure(z['acik_aralik_s'][0])}–{dsnot.fmt_sure(z['acik_aralik_s'][1])})"
            if z.get("acik_aralik_s") else "")
        bas = (f"{c.refdes} ({c.manufacturer_pn or c.part_number or ''}) pin {p.pin} "
               f"{p.name or ''} — zamanlama: kondansatör yok → pin boşta")
        if z.get("nominal_s"):
            oran = z["acik_s"] / z["nominal_s"]
            yon = "UZAR" if oran > 1.05 else ("KISALIR" if oran < 0.95 else "pek değişmez")
            metin = (f"{bas}: veri sayfasına göre {nic} {dsnot.fmt_sure(z['nominal_s'])} → {acik} "
                     f"— gecikme {yon} (×{oran:.3g}); nominal hesap: {z['formul']}, "
                     f"C = {c0 * 1e9:.3g} nF")
        else:
            metin = f"{bas}: veri sayfasına göre {nic} = {acik} ({z.get('acik_cumle')})"
        cikis = ctx.reset_cikisi(c)
        beklenen = dsnot.fmt_sure(z["nominal_s"]) if z.get("nominal_s") else None
        self.ekle("zamanlama", metin, "datasheet", "orta", "yüksek", netler=[n],
                  parcalar=[c.refdes], dinamik=True,
                  test=(f"{c.refdes} {cikis or 'çıkış'} gecikmesi osiloskopla ölçülerek "
                        f"(besleme yükselişinden; beklenen {beklenen}, C yoksa {acik})"
                        if beklenen else f"{c.refdes} {cikis or 'çıkış'} gecikmesi osiloskopla"))
        self._esik_islenen.add(("zaman", c.refdes, str(p.pin)))
        return True

    def _rol_testi(self, rol: str, ic: Component) -> str | None:
        """Rolün test yolu; charge pump'ta entegrenin GERÇEK pompa çıkış pini
        adıyla (VCP yoksa gate sürücü çıkışları)."""
        if rol == "charge_pump":
            cikis = [p.name for p in ic.pins if p.net and self.ctx.rol(ic, p) == "charge_pump_out"]
            if cikis:
                return (f"sürücü etkinken {cikis[0]} (pompa çıkışı) gerilimi ölçülerek — "
                        "pompa çalışmıyorsa besleme seviyesinde kalır")
            gate = sorted({p.name for p in ic.pins if p.net and
                           self.ctx.rol(ic, p) == "gate_high"})
            return ("sürücü etkinken üst gate çıkışlarında"
                    + (f" ({', '.join(gate)})" if gate else "")
                    + " gate–kaynak gerilimi ölçülerek (pompa yoksa üst MOSFET'ler açılmaz)")
        if rol == "timing":
            # gecikme (reset) zamanlayıcısı mı, osilatör mü? Veri sayfasında
            # zaman formülü/boşta süresi olan pin gecikme zamanlayıcısıdır
            for p in ic.pins:
                if p.net and self.ctx.rol(ic, p) == "timing":
                    z = self.ctx.zaman(ic, p, None)
                    if z.get("nicelik") or z.get("acik_s"):
                        cikis = self.ctx.reset_cikisi(ic)
                        return (f"{ic.refdes} {cikis or 'çıkış'} gecikmesi ({z.get('nicelik') or 't'}) "
                                "osiloskopla ölçülerek (besleme yükselişinden)")
        return _ROL_TEST.get(rol)

    def _seri_mi(self, net: str) -> bool:
        """Direnç gate hattında SERİ mi (öbür ucu bir MOSFET gate'i)?"""
        for m in _nets(self.comp):
            if m == net:
                continue
            for c, p in self.ctx.on_net.get(m, []):
                if c.type == "Transistor":
                    return True
        return False

    def _fault_zinciri(self, ic: Component):
        """Entegrenin durum/arıza çıkışlarını okuyanlar: arıza nereye görünür?"""
        for p in ic.pins:
            if not p.net or self.ctx.rol(ic, p) != "fault_out":
                continue
            okuyan = [f"{c.refdes} pin {q.pin}" + (f" ({q.name})" if q.name else "")
                      for c, q in self.ctx.ic_pinleri(p.net, haric=ic.refdes)]
            self.ekle("fault_zinciri",
                      f"{ic.refdes} {p.name} çıkışı (pin {p.pin}, net {p.net}) etkin "
                      "olabilir" + (" → okuyan: " + ", ".join(okuyan) if okuyan else ""),
                      "kural", "orta", "düşük", netler=[p.net], parcalar=[ic.refdes])

    # ---- 5) desenler
    def desenler(self):
        comp, mod, ctx = self.comp, self.mod, self.ctx
        tur = _parca_turu(comp)
        # yarım köprü anahtarı
        for yk in ctx.yarim_kopruler:
            if comp.refdes == yk["ust"]:
                self._kopru(yk, "ust")
            elif comp.refdes == yk["alt"]:
                self._kopru(yk, "alt")
        if tur in ("R", "L", "C"):
            self._seri_sinyal()
            self._jtag_elemani()
        if tur == "Q":
            self._anahtar()
            if mod == "gd_kisa":
                self._gate_drain()
            elif mod == "g_acik":
                self._gate_acik()
        if tur == "R":
            self._gate_agi()
            self._sont()
            self._led_direnci()
        if tur == "D":
            self._gate_diyotu()
            self._led()
        if tur == "Y" and mod == "acik":
            tuketici = sorted({c.refdes for n in _nets(comp) for c, _p in ctx.ic_pinleri(n)})
            self.ekle("saat", f"kristal yok → {', '.join(tuketici) or 'entegre'} osilatörü "
                      "salınmaz: saat yok, entegre çalışmaz (dahili osilatöre geçebiliyorsa "
                      "o frekansla, doğruluk kaybıyla çalışır)", "kural", "kritik", "yüksek",
                      parcalar=tuketici, test=_ROL_TEST["crystal"])
        if tur == "L":
            self._buck_bobini()
        if tur == "D":
            self._serbest_donus()
            self._koruma_diyotu()
            self._seri_diyot()
        if tur == "L" and mod == "kisa":
            self._bobin_kisa()
        if tur == "R" and mod == "deger":
            self._ray_koprusu_deger()
            self._cekme_deger()
        if tur == "J" and mod == "acik":
            self._konnektor_acik()
        if tur == "K":
            self._role()
        if tur == "C":
            self._regulator_kondansatoru()
        if tur == "L" and mod == "acik" and not self.kayip_raylar:
            self.ekle("seri_acik", f"{comp.refdes} seri yoldaki bobin/ferrit/sigorta: "
                      f"{' ↔ '.join(_nets(comp))} arasındaki bağlantı kopar", "hesap",
                      "yüksek", "yüksek", netler=_nets(comp))

    def _seri_sinyal(self):
        """İki entegre (ya da entegre–konnektör) arasındaki SERİ eleman:
        sönümleme/koruma direnci, 0 Ω köprü, sinyal ferriti, kuplaj
        kondansatörü. DC çözüm bu netleri sürülmüş saymaz, bu yüzden kopukluk
        burada anlatılır."""
        comp, ctx, mod = self.comp, self.ctx, self.mod
        ns = _nets(comp)
        if len(ns) != 2 or mod not in ("acik", "kisa", "deger") or \
                any(n in ctx.fixed or n in ctx.ground for n in ns) or \
                ctx.opamp_elemani(comp.refdes):
            return
        ja = ctx.board.analysis.get("jtag_analiz") or {}
        if any(comp.refdes in (d.get("seri") or []) for d in (ja.get("dagitim") or {}).values()):
            return                      # JTAG zincir elemanı: _jtag_elemani anlatır
        tur = _parca_turu(comp)
        if tur == "C" and mod == "deger":
            return
        uclar = []
        for n in ns:
            ic = [(c, p) for c, p in ctx.ic_pinleri(n) if c.refdes != comp.refdes]
            kon = [(c, p) for c, p in ctx.on_net.get(n, [])
                   if refdes_prefix(c.refdes) in ("J", "P", "X", "CN", "CON", "TP")
                   and c.refdes != comp.refdes]
            uclar.append(ic or kon)
        if not all(uclar):
            return
        a_ic = {c.refdes for c, _p in uclar[0]}
        b_ic = {c.refdes for c, _p in uclar[1]}
        if a_ic == b_ic:
            return                    # aynı entegrenin iki pini (CP1–CP2, BST–SH)

        def tarif(liste):
            return ", ".join(f"{c.refdes} {p.name or p.pin}" for c, p in liste)
        arayuz = ctx.arayuz(ns[0]) or ctx.arayuz(ns[1])
        bas = (f"{comp.refdes}, {ns[0]} ({tarif(uclar[0])}) ile {ns[1]} ({tarif(uclar[1])}) "
               f"arasında seri bağlı{' (' + arayuz + ' hattı)' if arayuz else ''}: ")
        test = f"{ns[0]}–{ns[1]} süreklilik/ICT ölçümü"
        if all(n in ctx.xj_testable for n in ns):
            test += " ya da XJTAG ile iki uç arası bağlantı testi"
        if mod == "acik":
            sonuc = ("haberleşme kesilir, karşı cihaz yanıt vermez" if arayuz
                     else "sinyal karşı tarafa ulaşmaz; alan taraftaki giriş yüzer kalır")
            self.ekle("seri_sinyal", bas + "bağlantı kopar → " + sonuc, "kural",
                      "yüksek", "yüksek", netler=ns,
                      parcalar=sorted((a_ic | b_ic) - {comp.refdes}), test=test)
        elif mod == "kisa" and tur in ("R", "L"):
            r0 = r_deger(comp.value) if tur == "R" else None
            if tur == "R" and (r0 is None or r0 <= 0.5):
                return                # 0 Ω köprü zaten kısa
            self.ekle("seri_sinyal", bas + ("kısa → sönümleme/akım sınırlama kalkar: "
                      "kenarlar sertleşir, çınlama ve EMI artar; konnektöre giden hatta "
                      "ESD/kısa devre akım sınırlaması kaybolur"), "kural", "orta", "orta",
                      netler=ns, dinamik=True)
        elif mod == "deger" and tur == "R":
            r0, r1 = r_deger(comp.value), r_deger(self.deger)
            if r0 and r1 and (r1 / r0 > 5 or r0 / r1 > 5):
                self.ekle("seri_sinyal", bas + (f"{comp.value} → {self.deger}: "
                          + ("seri direnç büyür → giriş kapasitesiyle RC kenar süresi "
                             f"×{r1 / r0:.3g} uzar; yüksek hızda bit hataları, analog "
                             "girişte örnekleme hatası olabilir" if r1 > r0 else
                             "seri direnç küçülür → sönümleme azalır, çınlama/EMI artar")),
                          "kural", "orta", "orta", netler=ns, dinamik=True)

    def _jtag_elemani(self):
        """JTAG zincir hattındaki seri eleman ya da pull-up/pull-down direnci."""
        ja = self.ctx.board.analysis.get("jtag_analiz") or {}
        dag = ja.get("dagitim") or {}
        if not dag:
            return
        ref, mod = self.comp.refdes, self.mod
        zincir = (ja.get("zincir") or {}).get("cihazlar") or []
        test = "XJTAG zincir/IDCODE testiyle (zincir okunamaz)"
        for rol in ("tck", "tms", "trst"):
            d = dag.get(rol) or {}
            ad = rol.upper()
            if ref in d.get("seri", []) and mod == "acik":
                self.ekle("jtag", f"{ref} JTAG {ad} hattında seri eleman: açık → {ad} "
                          f"cihazlara ({', '.join(d.get('cihazlar') or zincir)}) ulaşmaz → "
                          "zincirdeki hiçbir cihaz erişilemez: boundary-scan testi ve "
                          "JTAG ile programlama/hata ayıklama yapılamaz (kartın normal "
                          "çalışması etkilenmez)", "kural", "yüksek", "yüksek",
                          netler=d.get("netler", []), parcalar=d.get("cihazlar", []), test=test)
            for c in d.get("cekme", []):
                if c["direnc"] != ref:
                    continue
                if mod == "acik":
                    metin = {
                        ("tms", "pull-up"): "TMS yüzer: adaptör bağlı değilken TAP kararsız "
                                            "durumlara geçebilir (test mantığı istemeden "
                                            "etkinleşebilir); test sırasında fark edilmez",
                        ("tck", "pull-down"): "TCK yüzer: gürültü sahte TCK kenarı üretebilir",
                        ("trst", "pull-down"): "TRST yüzer: TAP normal çalışmada reset "
                                               "durumunda tutulmaz",
                    }.get((rol, c["tur"]), f"{ad} hattının pull-up/pull-down direnci yok: hat yüzer")
                    self.ekle("jtag", f"{ref} ({c['deger']}) {ad} {c['tur']} direnci: açık → "
                              + metin, "kural", "orta", "orta", netler=d.get("netler", []),
                              test="ICT ile direnç varlığı (boundary-scan doğrulayamaz)")
                elif mod == "kisa":
                    self.ekle("jtag", f"{ref} {ad} {c['tur']} direnci kısa → {ad} doğrudan "
                              f"{c['ray']} rail’ine bağlanır: adaptör {ad}'yi süremez → zincir "
                              "çalışmaz" + ("; TAP sürekli resette" if rol == "trst"
                                            and c["tur"] == "pull-down" else "")
                              + "; adaptör çıkışı rail’i sürmeye çalışırken zorlanır",
                              "kural", "yüksek", "yüksek", netler=d.get("netler", []),
                              test=test)
        for seg in (self.ctx.board.analysis.get("jtag") or {}).get("segments") or []:
            if any(b.get("refdes") == ref for b in seg.get("bridges") or []) and mod == "acik":
                sonra = zincir[zincir.index(seg["to"]):] if seg.get("to") in zincir else []
                self.ekle("jtag", f"{ref} JTAG veri yolunda ({seg.get('from')} TDO → "
                          f"{seg.get('to')} TDI) seri eleman: açık → zincir burada kopar: "
                          f"TDO'ya veri dönmez, zincirin tamamı okunamaz"
                          + (f" ({', '.join(sonra)} hiç görünmez)" if sonra else ""),
                          "kural", "yüksek", "yüksek", netler=seg.get("nets") or [],
                          parcalar=zincir, test=test)

    def _anahtar(self):
        """Yük anahtarı transistör (alçak/yüksek taraf): yük sürekli açık mı,
        hiç açılmaz mı?"""
        ctx, mod = self.ctx, self.mod
        st = next((s for s in (ctx.board.analysis.get("transistors") or {}).get("stages") or []
                   if s.get("refdes") == self.comp.refdes and
                   s.get("config") in ("low_side_switch", "high_side_switch")), None)
        if st is None:
            return
        yuk = st.get("load") or {}
        yuk_ad = (f"{yuk.get('refdes')} ({yuk.get('type') or ''} {yuk.get('value') or ''})".strip()
                  if yuk.get("refdes") else "yük")
        surucu = st.get("drive_net")
        okuyan = [f"{c.refdes} {p.name or p.pin}" for c, p in ctx.ic_pinleri(surucu)] \
            if surucu else []
        kontrol = f" ({', '.join(okuyan)} kontrolünden bağımsız)" if okuyan else ""
        if mod == "ds_kisa":
            metin = (f"{yuk_ad} SÜREKLİ enerjili kalır, kapatılamaz{kontrol}"
                     + ("; endüktif yük sürekli akım çeker, ısınır" if yuk.get("inductive") else ""))
            onem = "yüksek"
        elif mod in ("ds_acik", "gs_kisa"):
            metin = f"{yuk_ad} HİÇ enerjilenmez — sürme sinyali gelse de çalışmaz"
            onem = "yüksek"
        else:
            return
        self.ekle("anahtar", f"{self.comp.refdes} {st.get('label') or 'anahtar'}: {metin}",
                  "kural", onem, "yüksek", netler=[(st.get("terminals") or {}).get("load", {})
                                                    .get("net")] if st.get("terminals") else [],
                  parcalar=[yuk.get("refdes")] if yuk.get("refdes") else [],
                  test=f"sürme sinyali açık/kapalıyken {yuk_ad} uçlarında gerilim ölçülerek")

    def _reg_pinleri(self, rol_adi: re.Pattern):
        """Güç ağacındaki regülatörlerin adı kalıba uyan pinleri: (ic, pin)."""
        out = []
        for reg in self.ctx.regulators:
            c = self.ctx.board.components.get(reg.get("refdes"))
            for p in (c.pins if c else []):
                if p.net and rol_adi.match(p.name or ""):
                    out.append((c, p))
        return out

    def _buck_bobini(self):
        """Anahtarlamalı regülatörün SW düğümü ile çıkış rail’i arasındaki bobin."""
        if self.mod != "acik":
            return
        ns = set(_nets(self.comp))
        for c, p in self._reg_pinleri(re.compile(r"^(SW\d*|LX\d*|PH\d*)$", re.I)):
            if p.net not in ns:
                continue
            cikis = next(iter(ns - {p.net}), None)
            if cikis is None:
                continue
            self.ekle("buck_bobin", f"{self.comp.refdes}, {c.refdes} anahtarlamalı "
                      f"regülatörünün güç bobini (SW → {cikis}): açık kalırsa enerji "
                      f"çıkışa aktarılamaz → {cikis} ≈ 0 V; SW düğümünde yüksek gerilim "
                      "sıçramaları, regülatör akım sınırına girer", "kural", "kritik",
                      "yüksek", netler=[cikis], parcalar=[c.refdes])
            if cikis in self.ctx.fixed:
                self._ray_kaybi([cikis], neden="güç bobini açık")
            return

    def _serbest_donus(self):
        """Asenkron buck serbest dönüş diyotu / endüktif yük flyback diyotu."""
        mod, ns = self.mod, set(_nets(self.comp))
        for c, p in self._reg_pinleri(re.compile(r"^(SW\d*|LX\d*|PH\d*)$", re.I)):
            if p.net in ns and ns & self.ctx.ground:
                if mod == "acik":
                    self.ekle("serbest_donus", f"{self.comp.refdes} {c.refdes} buck "
                              "regülatörünün freewheeling (catch) diyotu: yokken anahtar "
                              "kapandığında bobin akımı yol bulamaz → SW düğümü büyük "
                              "negatif gerilime iner: regülatör hasar görebilir, çıkış "
                              "regüle edilemez", "kural", "kritik", "yüksek",
                              parcalar=[c.refdes], dinamik=True)
                elif mod == "kisa":
                    self.ekle("serbest_donus", f"{self.comp.refdes} kısa → {c.refdes} SW "
                              "düğümü toprağa kısa: anahtar her açılışta girişi toprağa "
                              "kısa eder → akım sınırı/hıçkırık modu, çıkış yok",
                              "kural", "kritik", "yüksek", parcalar=[c.refdes])
                return
        # endüktif yük (röle bobini / bobin) üzerine ters diyot
        for c, _p in self.ctx.on_net.get(next(iter(ns)), []) if ns else []:
            if c.type not in ("Relay", "Inductor") or set(_nets(c)) != ns:
                continue
            surucu = [t.refdes for n in ns for t, _q in self.ctx.on_net.get(n, [])
                      if t.type == "Transistor"]
            if mod == "acik":
                self.ekle("geri_donus", f"{self.comp.refdes}, {c.refdes} ({c.type}) "
                          "üzerindeki flyback diyotu: yokken bobin akımı "
                          "kesildiğinde ters EMK sıçraması "
                          + (f"sürücü transistörü {', '.join(surucu)} " if surucu else "sürücüyü ")
                          + "kırılma gerilimine zorlar → transistör hasar görür",
                          "kural", "kritik", "yüksek", parcalar=surucu + [c.refdes],
                          dinamik=True)
            elif mod == "kisa":
                self.ekle("geri_donus", f"{self.comp.refdes} kısa → {c.refdes} bobini "
                          "kısa devre: röle/bobin çekmez, sürücü transistör aşırı akım görür",
                          "kural", "yüksek", "yüksek", parcalar=surucu)
            return

    def _seri_diyot(self):
        """Rail yolundaki seri diyot (ters polarite koruması / ORing)."""
        ctx, mod = self.ctx, self.mod
        d = next((x for x in ctx.diodes if x["refdes"] == self.comp.refdes), None)
        if d is None or mod not in ("acik", "kisa"):
            return
        a, k = d["anode"], d["cathode"]
        if not (a in ctx.power and k in ctx.power) or a in ctx.ground or k in ctx.ground:
            return
        baska = [e for e in ctx.pt_edges if e.get("to") == k and e.get("via") != self.comp.refdes]
        if mod == "acik":
            if (ctx.rails.get(k) or {}).get("sources") or baska:
                self.ekle("seri_diyot", f"{self.comp.refdes} {a} → {k} yolundaki seri diyot: "
                          f"açık → bu yoldan besleme kesilir; {k} öbür kaynağından beslenmeye "
                          "devam eder (ORing yedekliliği kaybolur)", "güç-ağacı", "orta", "orta",
                          netler=[a, k])
                return
            self.ekle("seri_diyot", f"{self.comp.refdes} {a} → {k} yolundaki seri (ters polarite "
                      f"koruma) diyotu: açık → {k} rail’i beslenemez", "güç-ağacı", "kritik", "yüksek",
                      netler=[a, k])
            self._ray_kaybi([k], neden="seri diyot açık")
        else:
            self.ekle("seri_diyot", f"{self.comp.refdes} {a} → {k} yolundaki seri diyot: kısa → "
                      f"ters polarite koruması kalkar: besleme ters bağlanırsa ters gerilim "
                      f"doğrudan {k} rail’ine ve üzerindeki entegrelere ulaşır (kalıcı hasar); "
                      "ORing devresinde iki kaynak birbirini besler", "kural", "yüksek", "yüksek",
                      netler=[a, k], test="ICT diyot testi (ileri/ters yön) ile")

    def _bobin_kisa(self):
        """Bobin/ferrit kısa: süzgeç devre dışı; buck bobininde kritik."""
        ns = set(_nets(self.comp))
        for c, p in self._reg_pinleri(re.compile(r"^(SW\d*|LX\d*|PH\d*)$", re.I)):
            if p.net in ns:
                self.ekle("bobin_kisa", f"{self.comp.refdes} kısa → {c.refdes} SW düğümü doğrudan "
                          "çıkışa bağlanır: anahtarlama gerilimi süzülmeden yüke gider, "
                          "regülatör akım sınırına/hıçkırık moduna girer, çıkış regüle edilemez",
                          "kural", "kritik", "orta", netler=sorted(ns), parcalar=[c.refdes])
                return
        self.ekle("bobin_kisa", f"{self.comp.refdes} ({self.comp.type}) kısa → {' ↔ '.join(sorted(ns))} "
                  "arasındaki süzgeç devre dışı kalır: yüksek frekanslı gürültü/anahtarlama "
                  "dalgalanması süzülmeden geçer (EMI, analog ölçüm gürültüsü); DC'de fark "
                  "edilmez", "kural", "orta", "orta", netler=sorted(ns), dinamik=True,
                  test="rail üzerinde dalgalanma/gürültü osiloskopla")

    def _koruma_diyotu(self):
        """TVS / zener / ESD koruma diyotu (hattan toprağa)."""
        from .classify import is_zener
        comp, ns = self.comp, _nets(self.comp)
        metin = " ".join(x for x in (comp.manufacturer_pn, comp.part_number,
                                     comp.description, comp.value) if x)
        if not (is_zener(comp) or refdes_prefix(comp.refdes) in ("TVS", "ZD") or
                re.search(r"TVS|ESD|SMAJ|SMBJ|PESD|SP\d|RCLAMP", metin, re.I)):
            return
        hat = [n for n in ns if n not in self.ctx.ground]
        if not hat or len(hat) == len(ns):
            return
        korunan = sorted({f"{c.refdes}.{p.name or p.pin}" for n in hat
                          for c, p in self.ctx.ic_pinleri(n)})
        if self.mod == "acik":
            self.ekle("koruma", f"{comp.refdes} {', '.join(hat)} hattının aşırı gerilim/ESD "
                      "koruma (TVS/zener) diyotu: yokken normal çalışmada fark edilmez, ama "
                      "darbe/ESD/aşırı gerilim olayında "
                      + (f"korunan pinler ({', '.join(korunan)}) " if korunan else "hat ")
                      + "kırılma gerilimine maruz kalır → kalıcı hasar riski",
                      "kural", "yüksek", "yüksek", netler=hat,
                      parcalar=[x.split(".")[0] for x in korunan],
                      test="ICT diyot testi (ileri yön gerilimi) ile parça varlığı doğrulanır")

    def _regulator_kondansatoru(self):
        """Regülatör çıkış/giriş kondansatörü."""
        if self.mod != "acik":
            return
        ns = set(_nets(self.comp))
        if not ns & self.ctx.ground:
            return
        for c, p in self._reg_pinleri(re.compile(r"^(V?OUT\d*|VO|OUTPUT)$", re.I)):
            if p.net in ns:
                self.ekle("reg_cikis_c", f"{self.comp.refdes}, {c.refdes} regülatörünün "
                          f"çıkış ({p.net}) kondansatörü: yokken birçok LDO/anahtarlamalı "
                          "regülatörün kararlılığı bozulur (osilasyon), yük basamaklarında "
                          "çıkış aşırı dalgalanır; DC ölçümde normal görünebilir",
                          "kural", "yüksek", "orta", netler=[p.net], parcalar=[c.refdes],
                          dinamik=True, test="çıkışta osiloskopla dalgalanma/osilasyon "
                          "ölçümü (yük basamağı testi)")
                return

    def _kopru(self, yk, taraf):
        mod = self.mod
        diger = yk["alt"] if taraf == "ust" else yk["ust"]
        faz, besleme = yk["faz"], yk["besleme"]
        if mod == "ds_kisa":
            if taraf == "ust":
                self.ekle("kopru", f"{faz} faz düğümü sürekli {besleme} rail’ine bağlanır: "
                          f"tüm MOSFET'ler kapalıyken bile {faz}'da {besleme} gerilimi "
                          f"görülür. Alt MOSFET {diger} iletime geçirilirse {besleme} → "
                          f"{diger} → {yk['alt_kaynak']} yolu kısa devre olur (shoot-"
                          f"through): çok yüksek akım, {diger} ve yol üzerindeki şönt/"
                          "sigorta yüksek ihtimalle hasar görür; sürücünün VDS aşırı akım "
                          "koruması FAULT verebilir", "kural", "kritik", "yüksek",
                          netler=[faz, besleme], parcalar=[diger],
                          test=f"ICT'de {faz}–{besleme} arası direnç ölçülerek (kısa ≈ 0 Ω)")
            else:
                self.ekle("kopru", f"{faz} faz düğümü sürekli {yk['alt_kaynak']} (alt "
                          f"kaynak) seviyesine çekilir; üst MOSFET {diger} iletime "
                          f"geçirilirse {besleme} → {diger} → {self.comp.refdes} yolu "
                          f"kısa devre (shoot-through): {diger} hasar görür",
                          "kural", "kritik", "yüksek", netler=[faz, besleme], parcalar=[diger],
                          test=f"ICT'de {faz}–{yk['alt_kaynak']} arası direnç ölçülerek (kısa ≈ 0 Ω)")
        elif mod in ("ds_acik", "gs_kisa", "acik"):
            yon = "yükselemez" if taraf == "ust" else "düşük seviyeye çekilemez"
            konum = "üst MOSFET" if taraf == "ust" else "alt MOSFET"
            self.ekle("kopru", f"{konum} {self.comp.refdes} iletime geçemez → {faz} faz düğümü "
                      f"{yon}: üst ({yk['ust']}) / alt ({yk['alt']}) çiftinin bu yarısı "
                      f"çalışmaz, {faz} çıkışı sürülmek istendiğinde yüzer (float) kalır; "
                      "motor fazı/yük o yönde akım alamaz", "kural", "yüksek", "yüksek",
                      netler=[faz],
                      test=(f"ICT'de {self.comp.refdes} gate–kaynak arası direnç (kısa ≈ 0 Ω)"
                            if mod == "gs_kisa" else
                            f"fonksiyonel testte {faz} faz gerilimi sürme sırasında ölçülerek "
                            "(gövde diyotu ICT diyot testinde görünür, açık D-S görünmeyebilir)"))
            if mod == "gs_kisa":
                self.ekle("gate_kisa", "gate sürücü çıkışı kaynağa kısa: sürücü çıkışı "
                          "aşırı akımla zorlanır", "kural", "orta", "orta")

    # ---- transistör uç kısa/açık arızaları (gate–drain, gate açık)
    def _gate_cevresi(self):
        """(uçlar, teknoloji, sürücü (ic, pin, net), Rg, Rgs, besleme net/V, konum)."""
        ctx, comp = self.ctx, self.comp
        u = _fet_uclari(comp)
        if not u:
            return None
        st = next((s for s in (ctx.board.analysis.get("transistors") or {}).get("stages") or []
                   if s.get("refdes") == comp.refdes), {})
        fet = (st.get("technology") or "fet") == "fet"
        surucu = _gate_suren_pin(ctx, u["ctrl"])
        rg = rgs = None
        for c, _p in ctx.on_net.get(u["ctrl"], []):
            if c.type != "Resistor" or len(_nets(c)) != 2:
                continue
            diger = next(n for n in _nets(c) if n != u["ctrl"])
            if diger == u["com"]:
                rgs = c
            elif surucu and diger == surucu[2] or diger == st.get("drive_net"):
                rg = c
        yk = next((y for y in ctx.yarim_kopruler if comp.refdes in (y["ust"], y["alt"])), None)
        if yk:
            konum = "ust" if yk["ust"] == comp.refdes else "alt"
            bes_net = yk["besleme"]
        else:
            konum = st.get("config") or "anahtar"
            bes_net = (st.get("load") or {}).get("to") or u["load"]
        v = ctx.fixed.get(bes_net)
        if v is None:
            v = (ctx.rails.get(bes_net) or {}).get("voltage")
        if v is None:
            from .power import parse_voltage
            v = parse_voltage(bes_net)
        return u, fet, surucu, rg, rgs, bes_net, v, konum, yk, st

    def _vgs_maks(self) -> float | None:
        """Kayıttaki VGS mutlak sınırı: anahtarı "VGS" / "Kapı-Kaynak Gerilimi"
        olan (VGS(th) değil) satır; "-20 V – 20 V", "±20 V" → 20."""
        for k, v in self.ctx.ozellikler(self.comp).items():
            if re.search(r"V_?GS(?!\s*\(?th)|kap[ıi][\s-]*kaynak\s+gerilim|gate[\s-]*source\s+voltage",
                         k, re.I) and not re.search(r"\(th\)|e[şs]ik|threshold|iken|=", k, re.I):
                sayilar = [abs(float(x.replace(",", "."))) for x in
                           re.findall(r"[-+±]?\s*(\d+(?:[.,]\d+)?)\s*V\b", str(v))]
                if sayilar:
                    return max(sayilar)
        return None

    def _vgs_esik(self) -> str | None:
        """Kayıttaki VGS(th) satırı ("2.1 V – 3.3 V (tip. 2.8 V)")."""
        for k, v in self.ctx.ozellikler(self.comp).items():
            if re.search(r"V_?GS\s*\(th\)|e[şs]ik\s+gerilim|threshold", k, re.I):
                return re.split(r",\s*V", str(v))[0].strip()
        return None

    def _gate_drain(self):
        cev = self._gate_cevresi()
        if cev is None:
            return
        u, fet, surucu, rg, rgs, bes_net, v, konum, yk, st = cev
        ref = self.comp.refdes
        G, D, S = ("gate", "drain", "kaynak") if fet else ("baz", "kollektör", "emiter")
        vs = f"{v:g} V" if v is not None else f"{bes_net} gerilimi"
        etkilenen = []
        # 1) VGS aşımı
        vmax = self._vgs_maks() if fet else None
        if fet:
            if vmax is not None and v is not None and abs(v) > vmax:
                self.ekle("gd", f"{ref} {G}–{D} kısa: {G} {D} gerilimine bağlanır → {S} düşükken "
                          f"VGS ≈ {vs}; veri sayfası VGS sınırı ±{vmax:g} V AŞILIR → gate oksidi "
                          "delinir, MOSFET kalıcı hasar görür (çoğunlukla üç ucu birden kısa "
                          "devreye döner)", "datasheet", "kritik", "yüksek",
                          netler=[u["ctrl"], u["load"]])
            else:
                self.ekle("gd", f"{ref} {G}–{D} kısa: {G} {D} gerilimine bağlanır → {S} düşükken "
                          f"VGS ≈ {vs}" + (f" (veri sayfası VGS sınırı ±{vmax:g} V)" if vmax else
                                           " — VGS mutlak sınırı (kayıtta yok) aşılırsa gate "
                                           "oksidi delinir"), "kural", "yüksek", "orta",
                          netler=[u["ctrl"], u["load"]])
        # 2) iletim davranışı
        if yk and konum == "ust":
            self.ekle("gd", f"{ref} (üst MOSFET) kendi {D} gerilimiyle açılır ve kapatılamaz → "
                      f"{yk['faz']} faz düğümü sürekli {yk['besleme']} rail’ine çekilir; alt MOSFET "
                      f"{yk['alt']} açıldığı her anda shoot-through: {yk['besleme']} → {ref} → "
                      f"{yk['alt']} → {yk['alt_kaynak']} kısa devresi, {yk['alt']} ve şönt/"
                      "sigorta hasar görür", "kural", "kritik", "yüksek",
                      netler=[yk["faz"], yk["besleme"]], parcalar=[yk["alt"]])
            etkilenen += [yk["alt"], yk["faz"]]
        elif yk:
            self.ekle("gd", f"{ref} (alt MOSFET) {yk['faz']} faz düğümü yükseldiği anda "
                      f"kendiliğinden açılır → üst MOSFET {yk['ust']} her açıldığında shoot-"
                      f"through: {yk['besleme']} → {yk['ust']} → {ref} kısa devresi; faz düğümü "
                      "yükselemez, iki MOSFET de hasar görebilir", "kural", "kritik", "yüksek",
                      netler=[yk["faz"], yk["besleme"]], parcalar=[yk["ust"]])
            etkilenen += [yk["ust"], yk["faz"]]
        else:
            yuk = (st.get("load") or {}).get("refdes")
            yuk_ad = f"yük {yuk}" if yuk else "yük"
            if fet:
                esik = self._vgs_esik()
                metin = (f"MOSFET diyot bağlı çalışır: kapalı olması gerekirken {D} ≈ VGS(th)"
                         + (f" ({esik})" if esik else "") +
                         f" seviyesinde dengelenir → {yuk_ad} kısmen SÜREKLİ enerjili (röle "
                         "çekebilir, LED yanık kalır), MOSFET üzerinde ≈ VGS(th) × yük akımı "
                         "harcanır ve ısınır; sürme sinyali yükü kapatamaz")
            else:
                metin = (f"{G}–{D} kısa: transistör diyot gibi davranır, {yuk_ad} akımı "
                         f"{G}–{S} jonksiyonundan akar → {yuk_ad} sürekli (kısmen) enerjili, "
                         "sürme sinyali yükü kapatamaz")
            self.ekle("gd", f"{ref}: {metin}", "kural", "yüksek", "yüksek",
                      netler=[u["load"]], parcalar=[yuk] if yuk else [])
            if yuk:
                etkilenen.append(yuk)
        # 3) sürücü yolu: Rg üzerinden besleme gerilimi
        if surucu:
            ic, pin, dnet = surucu
            drv = f"{ic.refdes} {pin.name or pin.pin}"
            etkilenen.append(drv)
            if rg is not None and v is not None and (r := r_deger(rg.value)):
                i, p = abs(v) / r, v * v / r
                anma, kilif = _anma_gucu(rg)
                yanar = (f"; {rg.refdes} kılıf anma gücü ≈ {anma * 1000:.0f} mW ({kilif}) — direnç "
                         "yanar, açık devreye gider" if anma and p > anma else
                         "; direnç bu güçte yanar" if p > 1 else "")
                self.ekle("gd", f"sürücü pini {drv}, {G} direnci {rg.refdes} ({rg.value}) üzerinden "
                          f"{D} ucuna ({vs}) bağlanır: sürücü {G}'i kapatmak için çektiğinde ≈ {i:.3g} A "
                          f"akar, {rg.refdes} üzerinde ≈ {p:.3g} W{yanar}; sürücü çıkışı aşırı akım/"
                          "gerilimle zorlanır (kalıcı hasar riski)", "hesap", "kritik", "yüksek",
                          netler=[dnet, u["ctrl"]], parcalar=[ic.refdes, rg.refdes])
                etkilenen.append(rg.refdes)
            else:
                self.ekle("gd", f"sürücü pini {drv} {D} gerilimine ({vs}) maruz kalır → aşırı "
                          "akım/gerilim, sürücü çıkışı kalıcı hasar görebilir", "kural", "kritik",
                          "orta", netler=[dnet], parcalar=[ic.refdes])
            from .kontrol import gerilim_araligi
            _a, _b, vabs = gerilim_araligi(pin.electrical)
            if vabs is not None and v is not None and abs(v) > vabs:
                self.ekle("gd", f"{drv} mutlak maksimumu {vabs:g} V — {vs} ile kalıcı hasar",
                          "datasheet", "kritik", "yüksek", parcalar=[ic.refdes])
            self._fault_zinciri(ic)
        # 4) gate–source direnci
        if rgs is not None and v is not None and (r := r_deger(rgs.value)):
            p = v * v / r
            anma, kilif = _anma_gucu(rgs)
            if (anma and p > anma) or p > 0.25:
                self.ekle("gd", f"{G}–{S} direnci {rgs.refdes} ({rgs.value}) üzerinde ≈ {p * 1000:.3g} mW"
                          + (f" — kılıf anma gücü ≈ {anma * 1000:.0f} mW aşılır, yanar" if anma and p > anma
                             else ""), "hesap", "orta", "yüksek", parcalar=[rgs.refdes])
        if etkilenen:
            self.not_.append("etkilenen yerler: " + ", ".join(dict.fromkeys(etkilenen)))
        self.etkiler[-1].test = self.etkiler[-1].test or (
            f"ICT'de {ref} {G}–{D} arası direnç ölçülerek (kısa ≈ 0 Ω); devrede: transistör "
            f"kapalıyken {u['ctrl']} gerilimi {u['load']} gerilimine eşitse")

    def _gate_acik(self):
        cev = self._gate_cevresi()
        if cev is None:
            return
        u, fet, surucu, rg, rgs, bes_net, v, konum, yk, st = cev
        ref = self.comp.refdes
        G = "gate" if fet else "baz"
        yer = (f"yarım köprünün bu yarısı ({yk['faz']}) sürülemez" if yk else
               f"yük {(st.get('load') or {}).get('refdes') or ''} enerjilenmez".replace("  ", " "))
        if rgs is not None:
            self.ekle("g_acik", f"{ref} {G} bacağı kopuk: {G} yalnız {rgs.refdes} üzerinden "
                      f"kaynağa bağlı kalır → transistör HİÇ açılmaz, {yer}; sürücü çıkışı "
                      "yüksüz kalır (hasar yok)", "kural", "yüksek", "yüksek",
                      netler=[u["ctrl"]],
                      test=f"sürme sırasında {u['ctrl']} gerilimi ölçülerek (sürücü tarafı "
                           "değişir, gate değişmez)")
        else:
            self.ekle("g_acik", f"{ref} {G} bacağı kopuk ve {G}–kaynak direnci yok: {G} YÜZER → "
                      "kaçak ve Miller kapasitesiyle kendiliğinden kısmen açılabilir: kontrolsüz "
                      "iletim, ısınma" + ("; yarım köprüde çapraz iletim (shoot-through) riski"
                                         if yk else ""), "kural", "kritik" if yk else "yüksek",
                      "orta", netler=[u["ctrl"]])

    def _gate_agi(self):
        """Gate direnci / gate-source pull-down."""
        comp, mod = self.comp, self.mod
        ns = _nets(comp)
        if len(ns) != 2:
            return
        for n in ns:
            for c, p in self.ctx.transistorler(n):
                u = _fet_uclari(c)
                if not u or u["ctrl"] != n:
                    continue
                diger = ns[1] if ns[0] == n else ns[0]
                if diger == u["com"]:          # gate–source direnci (pull-down)
                    if mod == "acik":
                        self.ekle("gate_pulldown", f"{c.refdes} gate–source direnci yok → "
                                  "sürücü kapalı/yüksek empedanstayken (açılışta, resette) "
                                  "gate yüzer: kaçak ya da Miller kapasitesiyle istenmeyen "
                                  "iletim riski", "kural", "orta", "orta", parcalar=[c.refdes])
                    elif mod == "kisa":
                        self.ekle("gate_pulldown", f"{c.refdes} gate'i kaynağa kısa → MOSFET "
                                  "hiç açılmaz; sürücü çıkışı (seri direnç üzerinden) "
                                  "yüklenir", "kural", "yüksek", "yüksek", parcalar=[c.refdes])
                elif mod in ("acik", "kisa"):
                    self._seri_gate(c, n, diger)
                elif mod == "deger":
                    r0, r1 = r_deger(comp.value), r_deger(self.deger)
                    if r0 and r1:
                        yon = "yavaşlar" if r1 > r0 else "hızlanır"
                        self.ekle("gate_hiz", f"{c.refdes} gate direnci {comp.value} → "
                                  f"{self.deger}: anahtarlama {yon} (gate şarj süresi ≈ R·Qg "
                                  f"orantılı, ×{r1 / r0:.3g}); yavaşlarsa anahtarlama kaybı ve "
                                  "ısınma, hızlanırsa dV/dt/EMI artar", "kural", "orta",
                                  "orta", parcalar=[c.refdes], dinamik=True)

    def _ray_yuku_ma(self, ray: str) -> tuple[float | None, str]:
        """Rail'in bilinen statik yükü (mA): entegre tüketimi (veri sayfası,
        electrical.rail_budget) + pasif yollar (net_values)."""
        b = self.ctx.board
        ic = next((r for r in (b.analysis.get("electrical") or {}).get("rail_budget") or []
                   if r.get("net") == ray), None)
        pas = next((r for r in (b.analysis.get("net_values") or {}).get("rails") or []
                    if r.get("net") == ray), None)
        i_ic = (ic or {}).get("i_max_total_ma") or (ic or {}).get("i_typ_total_ma")
        i_pas = (pas or {}).get("i_static_ma")
        if i_ic is None and i_pas is None:
            return None, ""
        kaynak = []
        if i_ic is not None:
            kaynak.append(f"entegre tüketimi {i_ic:g} mA (veri sayfası)")
        if i_pas:
            kaynak.append(f"pasif yollar {i_pas:g} mA")
        return (i_ic or 0) + (i_pas or 0), ", ".join(kaynak)

    def _ray_koprusu_deger(self):
        """Rail yolundaki seri direncin (0 Ω köprü, akım sınırlama/filtre
        direnci) değeri değişirse: yük akımında gerilim düşümü ve aşağı akış
        rail'inin tüketicilerin alt sınırıyla karşılaştırılması."""
        from .kontrol import gerilim_araligi
        comp, ctx = self.comp, self.ctx
        kenar = next((e for e in ctx.pt_edges if e.get("via") == comp.refdes), None)
        if kenar is None:
            return
        r1 = r_deger(self.deger)
        if r1 is None:
            return
        kaynak, hedef = kenar.get("from"), kenar.get("to")
        v0 = ctx.fixed.get(kaynak) or (ctx.rails.get(kaynak) or {}).get("voltage")
        if v0 is None:
            return
        i_ma, i_kaynak = self._ray_yuku_ma(hedef)
        alt, alt_k = None, None
        for c, p in ctx.ic_pinleri(hedef):
            if ctx.rol(c, p) == "supply":
                vmin, _vmax, _a = gerilim_araligi(p.electrical)
                if vmin is not None and (alt is None or vmin > alt):
                    alt, alt_k = vmin, f"{c.refdes}.{p.name or p.pin}"
        if i_ma:
            dv = i_ma * 1e-3 * r1
            v1 = v0 - dv
            if dv >= v0:
                metin = (f"{comp.refdes} {comp.value} → {self.deger}: {hedef} rail’i {kaynak}'dan "
                         f"bu direnç üzerinden beslenir; yük {i_ma:g} mA ({i_kaynak}) için "
                         f"gereken düşüm I·R = {dv:.3g} V kaynak geriliminden ({v0:g} V) büyük → "
                         f"{hedef} fiilen çöker (akım ≈ {v0 / r1 * 1e3:.3g} mA ile sınırlanır), "
                         "beslenen entegreler çalışmaz")
                self.ekle("ray_dusum", metin, "hesap", "kritik", "yüksek", netler=[kaynak, hedef])
                return
            metin = (f"{comp.refdes} {comp.value} → {self.deger}: {hedef} rail’i {kaynak}'dan "
                     f"bu direnç üzerinden beslenir; yük {i_ma:g} mA ({i_kaynak}) ile düşüm "
                     f"ΔV = I·R = {dv:.3g} V → {hedef} ≈ {v1:.3g} V (normalde {v0:g} V)")
            if v1 < 0.7 * v0:
                metin += " — besleme %30'dan fazla düşer: entegreler çalışmaz/resete girer"
                onem = "kritik"
            elif alt is not None and v1 < alt:
                metin += (f" — {alt_k} veri sayfası alt sınırı {alt:g} V'un altında: entegre "
                          "çalışmaz/resete girer")
                onem = "kritik"
            elif dv > 0.05 * v0:
                metin += " — besleme %5'ten fazla düşer"
                onem = "yüksek"
            else:
                onem = "düşük"
            self.ekle("ray_dusum", metin, "hesap", onem, "orta" if "pasif" in i_kaynak and
                      "entegre" not in i_kaynak else "yüksek", netler=[kaynak, hedef])
        else:
            dv1 = 1e-3 * r1
            metin = (f"{comp.refdes} {comp.value} → {self.deger}: {hedef} rail’i {kaynak}'dan bu "
                     f"direnç üzerinden beslenir; her 1 mA yük akımı {dv1:.3g} V düşüm yapar "
                     f"(ΔV = I·R). {hedef} yük akımı veri sayfasından bilinmediği için kesin "
                     "gerilim hesaplanamadı")
            if alt is not None:
                imax = (v0 - alt) / r1 * 1e3 if r1 > 0 else None
                if imax is not None:
                    metin += (f"; {alt_k} alt sınırı {alt:g} V için izin verilen yük akımı "
                              f"en çok {imax:.3g} mA")
            self.ekle("ray_dusum", metin, "hesap", "yüksek" if r1 >= 10 else "orta", "orta",
                      netler=[kaynak, hedef])

    def _cekme_deger(self):
        """Pull-up/pull-down direncinin değeri değişirse: sink akımı (VOL/IOL),
        yükselme süresi, veri sayfası önerisi, kaçak akımla seviye."""
        import re as _re
        comp, ctx = self.comp, self.ctx
        ns = _nets(comp)
        if len(ns) != 2:
            return
        sabit = [n for n in ns if n in ctx.fixed]
        sinyal = [n for n in ns if n not in ctx.fixed and n not in ctx.ground]
        if len(sabit) != 1 or len(sinyal) != 1:
            return
        hat, ray = sinyal[0], sabit[0]
        r0, r1 = r_deger(comp.value), r_deger(self.deger)
        if not r0 or not r1:
            return
        vr = ctx.fixed.get(ray) or 0.0
        pull_up = ray not in ctx.ground and vr > 0
        pinler = list(ctx.ic_pinleri(hat))
        if not pinler:
            return
        acik_drenaj = [(c, p) for c, p in pinler if (p.pintype or "") in
                       ("open_collector", "open_drain", "bidirectional")]
        metinler = {(c.refdes, p.pin): " ".join(x for x in ctx.pin_metinleri(c, p) if x)
                    for c, p in pinler}
        parca = []
        if pull_up and acik_drenaj:
            i1 = vr / r1 * 1e3
            iol = None
            for (ref, pn), t in metinler.items():
                m = _re.search(r"I_?OL\s*=?\s*(\d+(?:[.,]\d+)?)\s*mA|sink\w*\s+akım\w*[^.;]{0,30}?"
                               r"(\d+(?:[.,]\d+)?)\s*mA", t, _re.I)
                if m:
                    v = float((m.group(1) or m.group(2)).replace(",", "."))
                    if iol is None or v < iol:
                        iol = (v, ref)
            parca.append(f"çıkış LOW iken sink akımı {vr:g} V / {self.deger} = {i1:.3g} mA "
                         f"(önce {vr / r0 * 1e3:.3g} mA)")
            if iol and i1 > iol[0]:
                parca.append(f"{iol[1]} veri sayfası IOL {iol[0]:g} mA'i aşar → LOW seviyesi "
                             "(VOL) garanti edilmez, lojik 0 okunamayabilir")
        oran = r1 / r0
        if pull_up and acik_drenaj:
            i2c = (ctx.board.net(hat).net_class if ctx.board.net(hat) else "") == "i2c"
            parca.append(f"yükselme süresi (t_r ≈ 0.85·R·C_hat) ×{oran:.3g} "
                         + (("uzar → I2C yükselme süresi sınırı (standart mod 1000 ns, hızlı "
                             "mod 300 ns) aşılabilir" if i2c else "uzar → kenar yavaşlar, "
                             "gürültüye duyarlılık artar") if oran > 1 else "kısalır"))
        oneri = None
        for (_ref, _pn), t in metinler.items():
            m = _re.search(r"(\d+(?:[.,]\d+)?)\s*(k|M)?\s*Ω[^.;]{0,12}(?:önerir|öner|recommend)", t)
            if m:
                oneri = float(m.group(1).replace(",", ".")) * {"k": 1e3, "M": 1e6, None: 1}[m.group(2)]
        if oneri and not (oneri / 3 <= r1 <= oneri * 3):
            parca.append(f"veri sayfası önerisi ≈ {oneri / 1e3:g} kΩ'dan uzak")
        kacak = None
        for (_ref, _pn), t in metinler.items():
            m = _re.search(r"kaçak\w*\s+akım\w*[^.;]{0,20}?(\d+(?:[.,]\d+)?)\s*(nA|µA|uA)", t, _re.I)
            if m:
                k = float(m.group(1).replace(",", ".")) * (1e-9 if m.group(2) == "nA" else 1e-6)
                kacak = max(kacak or 0, k)
        if kacak and pull_up:
            dv = kacak * r1
            parca.append(f"pin kaçak akımı {kacak * 1e9:g} nA ile seviye düşümü {dv * 1e3:.3g} mV")
        if not parca:
            return
        onem = "yüksek" if any("aşar" in x or "uzak" in x for x in parca) else "orta"
        self.ekle("cekme_deger", f"{comp.refdes} {'pull-up' if pull_up else 'pull-down'} "
                  f"{comp.value} → {self.deger} ({hat}): " + "; ".join(parca), "hesap", onem,
                  "orta", netler=[hat], parcalar=[c.refdes for c, _p in pinler],
                  dinamik=any("yükselme" in x for x in parca) and onem == "orta")

    def _konnektor_acik(self):
        """Konnektör takılı değil / pin teması yok: getirdiği rail'ler kaybolur,
        kart dışından gelen sinyaller kopar."""
        comp, ctx = self.comp, self.ctx
        raylar = []
        for n in _nets(comp):
            r = ctx.rails.get(n) or {}
            if comp.refdes in (r.get("sources") or []) or comp.refdes in (r.get("produced_by") or []):
                raylar.append(n)
        if raylar:
            self.ekle("ray_kopuk", f"{comp.refdes} takılı değil / teması yok → "
                      f"{', '.join(raylar)} karta gelmez", "güç-ağacı", "kritik", "yüksek",
                      netler=raylar)
            self._ray_kaybi(raylar, neden="konnektör yok")
        for n in _nets(comp):
            if n in ctx.ground or n in ctx.power or n in raylar:
                continue
            okuyan = self._okuyanlar(n, haric=comp.refdes)
            cekme = [c for c, _p in ctx.on_net.get(n, []) if c.type == "Resistor" and
                     any(m in ctx.fixed for m in _nets(c) if m != n)]
            durum = (f"hat {cekme[0].refdes} ile sabit seviyede kalır"
                     if cekme else "hat yüzer (tanımsız seviye)")
            self.ekle("sinyal_kopuk", f"{comp.refdes} üzerinden kart dışından gelen {n} "
                      f"sinyali kopar → {durum}"
                      + (f"; okuyan: {', '.join(okuyan)}" if okuyan else ""),
                      "kural", "yüksek" if okuyan else "orta", "yüksek", netler=[n],
                      parcalar=[x.split(" ")[0] for x in okuyan])

    def _role(self):
        """Röle bobini açık/kısa: anahtarlama işlevi ve sürücü transistörü."""
        comp, ctx, mod = self.comp, self.ctx, self.mod
        ns = _nets(comp)
        surucu = None
        for st in (ctx.board.analysis.get("transistors") or {}).get("stages", []):
            if (st.get("load") or {}).get("refdes") == comp.refdes:
                surucu = st
                break
        bobin = ns[:2] if len(ns) <= 2 else [n for n in ns if n in (
            {(surucu or {}).get("terminals", {}).get("load", {}).get("net")} |
            {n for n in ns if n in ctx.power})][:2] or ns[:2]
        kontak = [n for n in ns if n not in bobin]
        q = surucu["refdes"] if surucu else None
        if mod == "acik":
            self.ekle("role", f"{comp.refdes} bobini açık → röle çekmez, kontaklar konum "
                      "değiştirmez: anahtarladığı devre hiç açılıp kapanmaz"
                      + (f" (kontak netleri: {', '.join(kontak)})" if kontak else "")
                      + (f"; {q} iletime geçse de yük akımı akmaz" if q else ""),
                      "kural", "yüksek", "yüksek", netler=bobin + kontak,
                      parcalar=[q] if q else [])
        elif mod == "kisa":
            rail = next((n for n in bobin if n in ctx.power), None)
            sinir = ctx.akim_siniri(rail) if rail else None
            metin = (f"{comp.refdes} bobini kısa → röle çekmez"
                     + (f"; {q} iletime geçince {rail} doğrudan {q} üzerinden toprağa "
                        f"kısalır: aşırı akım → {q} ısınır/yanar; {sinir['metin']}"
                        if q and rail else ""))
            self.ekle("role", metin, "kural", "kritik" if q else "yüksek", "orta",
                      netler=bobin, parcalar=[q] if q else [])

    def _seri_gate(self, q, gate_net, surucu_net):
        """Seri gate/base direnci açık ya da kısa: transistör katının sonucu
        (yük enerjilenmez / sürücü aşırı yüklenir). Yarım köprü gate
        dirençleri sürücü pin kuralında anlatılır."""
        comp, mod, ctx = self.comp, self.mod, self.ctx
        st = next((s for s in (ctx.board.analysis.get("transistors") or {}).get("stages", [])
                   if s["refdes"] == q.refdes), None)
        if st is None or str(st.get("config", "")).startswith("half_bridge"):
            return
        fet = st.get("technology") == "fet"
        uc = "gate" if fet else "base"
        yuk = st.get("load") or {}
        yuk_txt = (f"yük {yuk['refdes']} ({yuk.get('to', '')}) enerjilenmez"
                   if yuk.get("refdes") else "kat çıkışı değişmez")
        el = st.get("elements") or {}
        pull = el.get("r_pull") or el.get("r_gs")
        surucu = [f"{c.refdes}.{p.name or p.pin}" for c, p in ctx.on_net.get(surucu_net, [])
                  if ctx.ic_mi.get(c.refdes)]
        if mod == "acik":
            if pull:
                metin = (f"{q.refdes} {uc}'i sürücüden kopar; {pull.split(' ')[0]} {uc}'i kapalı "
                         f"tutar → {q.refdes} hiç iletime geçmez ({st.get('label', '').lower()}): "
                         f"{yuk_txt}")
                onem = "yüksek"
            else:
                metin = (f"{q.refdes} {uc}'i sürücüden kopar ve yüzer → {q.refdes} durumu "
                         f"tanımsız (kaçak/gürültüyle kısmi iletim): {yuk_txt} ya da kontrolsüz "
                         "çalışır")
                onem = "yüksek"
            self.ekle("kat_surme", metin + (f"; sürücü {', '.join(surucu)} çıkışı boşta kalır"
                                            if surucu else ""), "kural", onem, "yüksek",
                      netler=[gate_net, surucu_net],
                      parcalar=[q.refdes] + ([yuk["refdes"]] if yuk.get("refdes") else []))
        else:
            if fet:
                metin = (f"{comp.refdes} kısa → {q.refdes} gate'i sürücüye doğrudan bağlanır: "
                         "statik çalışma değişmez; anahtarlama hızlanır, gate şarj akımı "
                         "sürücü pininden sınırsız çekilir (çınlama/EMI, pin akım sınırı)")
                onem, dinamik = "orta", True
            else:
                metin = (f"{comp.refdes} kısa → {q.refdes} base akımı sınırlanmaz: sürücü "
                         f"pini base–emiter diyoduna doğrudan yüklenir → pin akım sınırı aşılır, "
                         f"sürücü ({', '.join(surucu) or 'çıkış'}) ve transistör hasar görebilir")
                onem, dinamik = "yüksek", False
            self.ekle("kat_surme", metin, "kural", onem, "orta", netler=[gate_net, surucu_net],
                      parcalar=[q.refdes] + [s.split(".")[0] for s in surucu], dinamik=dinamik)

    def _gate_diyotu(self):
        """Gate direncine paralel diyot (hızlı kapatma)."""
        comp = self.comp
        ns = _nets(comp)
        if len(ns) != 2 or self.mod not in ("acik", "kisa"):
            return
        paralel_r = [c for c, _p in self.ctx.on_net.get(ns[0], [])
                     if c.type == "Resistor" and set(_nets(c)) == set(ns)]
        if not paralel_r:
            return
        fet = None
        for n in ns:
            for c, _p in self.ctx.on_net.get(n, []):
                u = _fet_uclari(c) if c.type == "Transistor" else None
                if u and u["ctrl"] == n:
                    fet = c
        if fet is None:
            return
        r = paralel_r[0]
        if self.mod == "acik":
            self.ekle("gate_diyot", f"{comp.refdes}, gate direnci {r.refdes}'e paralel "
                      f"hızlı kapatma diyotu: yokken {fet.refdes}'in gate'i yalnız "
                      f"{r.refdes} ({r.value}) üzerinden boşalır → MOSFET daha geç ve "
                      "yavaş kapanır: anahtarlama kaybı/ısınma artar, ölü zaman marjı "
                      "azalır (yarım köprüde çapraz iletim riski). Statik testte "
                      "görülmez, ancak anahtarlama dalga şekliyle yakalanır",
                      "kural", "orta", "orta", parcalar=[fet.refdes, r.refdes], dinamik=True)
        else:
            self.ekle("gate_diyot", f"{comp.refdes} kısa → gate direnci {r.refdes} devre "
                      f"dışı: {fet.refdes} hem açılışta hem kapanışta direnç olmadan "
                      "sürülür; dV/dt, çınlama ve EMI artar", "kural", "orta", "orta",
                      parcalar=[fet.refdes], dinamik=True)

    def _sont(self):
        comp, mod = self.comp, self.mod
        r0 = r_deger(comp.value)
        ns = _nets(comp)
        # 0 Ω köprüler şönt değildir
        if r0 is None or r0 <= 5e-4 or r0 >= _SHUNT_MAX or len(ns) != 2:
            return
        kalip = re.compile(r"^[+\-]IN$|^IN[+\-]$|SENSE|SNS|^S[NP]\d+$|^IS[+\-PN]|^CS[+\-PN]",
                           re.I)
        uclar = [{c.refdes for c, p in self.ctx.ic_pinleri(n)
                  if self.ctx.rol(c, p) == "current_sense" or kalip.search(p.name or "")}
                 for n in ns]
        algilayan = sorted(uclar[0] & uclar[1]) or []
        if not algilayan:
            return
        ad = f"{comp.refdes} ({comp.value}) akım ölçme şöntü (okuyan: {', '.join(algilayan)})"
        cikis = sorted({p.net for c in self.ctx.board.components.values()
                        if c.refdes in algilayan for p in c.pins
                        if p.net and self.ctx.rol(c, p) == "current_sense_out"})
        okuyan = sorted({f"{c.refdes} {p.name or p.pin}" for n in cikis
                         for c, p in self.ctx.ic_pinleri(n) if c.refdes not in algilayan})
        test = ("bilinen yük akımında akım ölçüm çıkışı ölçülerek: " + ", ".join(cikis)
                + (f" ({', '.join(okuyan)} okur)" if okuyan else "")) if cikis else \
            "bilinen yük akımında şönt gerilimi ölçülerek"
        if mod == "deger":
            r1 = r_deger(self.deger)
            if r1:
                self.ekle("sont", f"{ad}: {comp.value} → {self.deger} olunca aynı akımda "
                          f"şönt gerilimi ×{r1 / r0:.3g} olur → akım ölçüm çıkışı ×{r1 / r0:.3g} "
                          "ölçeklenir (yazılım eski kazancı kullanırsa akımı "
                          f"{'fazla' if r1 > r0 else 'az'} okur); aşırı akım eşiği "
                          f"{'erken' if r1 > r0 else 'geç'} tetiklenir; şönt kaybı ×{r1 / r0:.3g}",
                          "hesap", "yüksek", "yüksek", parcalar=algilayan, test=test)
        elif mod == "acik":
            self.ekle("sont", f"{ad} açık → ölçülen akımın yolu kesilir: bu koldan akım "
                      "akamaz (yük/motor fazı çalışmaz); ölçüm yükselteci girişleri "
                      "aralık dışına çıkabilir", "kural", "kritik", "yüksek",
                      parcalar=algilayan)
        elif mod == "kisa":
            self.ekle("sont", f"{ad} kısa → şönt gerilimi 0: akım ölçümü sıfır okur, "
                      "akıma dayalı aşırı akım koruması kör kalır", "kural", "yüksek",
                      "yüksek", parcalar=algilayan)

    def _led_direnci(self):
        if self.mod != "kisa":
            return
        # LED direncin RAY OLMAYAN ucunda olmalı (aynı raydaki başka LED değil)
        for n in [x for x in _nets(self.comp) if x not in self.ctx.fixed]:
            for c, _p in self.ctx.on_net.get(n, []):
                if c.type == "LED" or (c.type == "Diode" and "LED" in (c.value or "").upper()):
                    self.ekle("led", f"{c.refdes} LED'inin akım sınırlama direnci kısa → LED "
                              "aşırı akımla yanar (akımı yalnız sürücünün iç direnci "
                              "sınırlar)", "kural", "yüksek", "yüksek", parcalar=[c.refdes])
                    return

    def _led(self):
        c = self.comp
        if not (c.type == "LED" or "LED" in (c.value or "").upper()):
            return
        if self.mod == "acik":
            self.ekle("led", f"{c.refdes} gösterge LED'i yanmaz (görsel gösterge kaybı; "
                      "devre işlevi etkilenmez)", "kural", "düşük", "yüksek")

    # ---- 5b) veri sayfası notları (parçanın KENDİ veri sayfası)
    def veri_sayfasi(self):
        """Pine bağlı parça eksik/kısa olunca veri sayfasının o pin için
        söylediği: "açıkta bırakılırsa 20 ms", "en az 10 µF gerekir"."""
        tur = _parca_turu(self.comp)
        if tur not in ("C", "R", "D") or self.mod not in ("acik", "kisa"):
            return
        if self.mod == "kisa" and self.kayip_raylar:
            return
        ctx = self.ctx
        nets0 = _nets(self.comp)
        if tur == "R" and len(nets0) == 2 and not any(n in ctx.fixed for n in nets0) and \
                all(ctx.ic_pinleri(n) for n in nets0):
            return          # iki entegre arası seri direnç: pinlerin genel notları ilgisiz
        eklenen = 0
        gorulen_cumle: set = set()
        for n in _nets(self.comp):
            if n in ctx.ground:
                continue
            for c, p in ctx.ic_pinleri(n):
                rol = ctx.rol(c, p)
                reg_cikis = (c.refdes in ctx.reg_refs and tur == "C" and n in ctx.fixed
                             and n in {o for r in ctx.regulators if r.get("refdes") == c.refdes
                                       for o in r.get("outputs") or []})
                # sabit raylardaki (besleme/toprak) onlarca entegrenin genel
                # dekuplaj notu sele dönüşür: yalnız regülatör çıkışı alınır
                if (n in ctx.fixed or n in ctx.power) and not reg_cikis:
                    continue
                if rol in ("ground",):
                    continue
                if ("zaman", c.refdes, str(p.pin)) in self._esik_islenen:
                    continue           # zamanlama pini sayıyla anlatıldı
                cumle = ctx.cumleler(c, p, self.mod)
                cumle = [x for x in cumle if (c.refdes, x) not in gorulen_cumle]
                if not cumle:
                    continue           # CP1 ve CP2 aynı cümleyi taşır: bir kez
                gorulen_cumle.update((c.refdes, x) for x in cumle)
                kural = rol_etkisi(rol, tur, self.mod) if rol else None
                onem = kural[1] if kural else ("yüksek" if reg_cikis else "orta")
                gorev = re.split(r"[;.\n]", p.function or "", maxsplit=1)[0].strip()
                gorev = f" ({gorev})" if gorev and len(gorev) <= 70 else ""
                self.ekle("datasheet", f"{c.refdes} ({c.manufacturer_pn or c.part_number or ''}) "
                          f"pin {p.pin} {p.name or ''}{gorev} — veri sayfası: " + " / ".join(cumle),
                          "datasheet", onem, "yüksek", netler=[n], parcalar=[c.refdes])
                eklenen += 1
                if eklenen >= 4:
                    return

    # ---- 5c) bölücüyle ayarlanan eşikler (UVLO / SENSE / EN)
    def esikler(self):
        """Veri sayfası eşiği bilinen giriş pinleri: izlenen rail’in açma/
        kapama (ya da reset) gerilimi = Veşik · Vray / Vpin. Arızadan önce ve
        sonra hesaplanır."""
        ctx = self.ctx
        if not self._sonra and not self._once:
            return
        for n in sorted(set(self._once) | set(self._sonra)):
            if n in ctx.fixed:
                continue
            for c, p in ctx.ic_pinleri(n):
                rol = ctx.rol(c, p)
                if not (rol in ("uvlo", "enable") or
                        (rol == "feedback" and c.refdes not in ctx.reg_refs)):
                    continue
                vth = ctx.esik(c, p)
                ray = ctx.besleyen_ray(n)
                if not vth or not ray:
                    continue
                vr = ctx.fixed[ray]
                v0 = ctx.base_v.get(n)
                v1 = self._sonra.get(n, v0) if n in self._sonra else v0
                if v0 is None or abs(v0) < 1e-6 or v1 is None:
                    continue
                t0 = vth * vr / v0
                t1 = float("inf") if abs(v1) < 1e-6 else vth * vr / v1
                if t1 != float("inf") and not _degisti(t0, t1):
                    continue
                self._esik_islenen.add((c.refdes, str(p.pin)))
                ad = (f"{c.refdes} ({c.manufacturer_pn or c.part_number or ''}) {p.name or p.pin} "
                      f"eşik girişi (veri sayfası eşiği {vth:g} V)")
                bas = f"{ad}: {ray} için devreye girme/izleme gerilimi {t0:.3g} V iken "
                kapali = False
                if t1 == float("inf"):
                    metin = (bas + f"pin {_fmt_v(v1)}'a çekilir — eşik hiç aşılamaz → "
                             "entegre sürekli KAPALI / resette / UVLO'da kalır")
                    onem, kapali = "kritik", True
                elif abs(t1) > abs(vr):
                    metin = (bas + f"{t1:.3g} V olur — {ray} nominal değerinde ({_fmt_v(vr)}) "
                             "bile eşiğin altında kalır → entegre sürekli KAPALI / "
                             "resette / UVLO'da kalır")
                    onem, kapali = "kritik", True
                elif abs(t1) < abs(t0) * 0.7:
                    metin = (bas + f"{t1:.3g} V olur — düşük gerilim izlemesi çok geç "
                             f"devreye girer ({ray} {t1:.3g} V'a inene kadar algılanmaz): "
                             "izleme/koruma fiilen işlevsiz kalır, normal çalışmada fark "
                             "edilmez")
                    onem = "yüksek"
                else:
                    metin = bas + f"{t1:.3g} V olur — açma/kapama (reset) eşiği kayar"
                    onem = "yüksek" if abs(t1 - t0) > 0.1 * abs(vr) else "orta"
                self.ekle("esik", metin, "hesap", onem, "yüksek",
                          netler=[n, ray], parcalar=[c.refdes],
                          test=f"{n} düğüm gerilimi ölçülerek (beklenen {_fmt_v(v0)}); "
                               f"eşik testi için {ray} kademeli düşürülerek")
                if kapali:
                    self._kapali_zinciri(c, n)

    def _kapali_zinciri(self, ic: Component, giris_net: str):
        """Kapalı/resette kalan entegrenin sonuçları: regülatörse çıkış rail’i
        kaybolur; denetleyiciyse reset/durum çıkışını okuyanlar etkilenir."""
        ctx = self.ctx
        if ic.refdes in ctx.reg_refs:
            cikis = [o for r in ctx.regulators if r.get("refdes") == ic.refdes
                     for o in r.get("outputs") or [] if o in ctx.fixed]
            if cikis:
                self._ray_kaybi(cikis, neden="regülatör kapalı")
            return
        for p in ic.pins:
            if not p.net or p.net == giris_net or ctx.rol(ic, p) not in ("reset", "fault_out"):
                continue
            okuyan = [(c, q) for c, q in ctx.ic_pinleri(p.net, haric=ic.refdes)]
            if not okuyan:
                continue
            resette = [f"{c.refdes} {q.name or q.pin}" for c, q in okuyan
                       if ctx.rol(c, q) == "reset"]
            diger = [f"{c.refdes} {q.name or q.pin}" for c, q in okuyan
                     if ctx.rol(c, q) != "reset"]
            if resette:
                self.ekle("reset", f"{ic.refdes} {p.name} çıkışı (net {p.net}) sürekli etkin "
                          f"→ {', '.join(resette)} reset girişi tutulur: entegre sürekli "
                          "RESETTE kalır, kart açılmaz", "kural", "kritik", "yüksek",
                          netler=[p.net], parcalar=[c.refdes for c, q in okuyan
                                                    if ctx.rol(c, q) == "reset"])
            if diger:
                self.ekle("fault_zinciri", f"{ic.refdes} {p.name} çıkışı (net {p.net}) sürekli "
                          f"etkin → okuyan: {', '.join(diger)} (yazılım arıza/reset durumu "
                          "görür)", "kural", "yüksek", "yüksek", netler=[p.net],
                          parcalar=[ic.refdes])

    # ---- 5c2) entegrenin kendisi ve pinleri
    def entegre(self):
        ctx, ic, mod = self.ctx, self.comp, self.mod
        if not ctx.ic_mi.get(ic.refdes):
            return
        if mod == "acik":
            self._entegre_yok("dizilmez / çalışmazsa")
        elif mod == "pin_kisa":
            self._pin_kisa()
        elif mod == "pin_acik":
            self._pin_acik()

    def _cikis_pinleri(self, ic):
        """Entegrenin başka parçaları süren/haber veren pinleri: (pin, rol)."""
        ctx = self.ctx
        opamp_out = {(ch.get("nets") or {}).get("out")
                     for d in (ctx.board.analysis.get("opamps") or {}).get("devices") or []
                     if d.get("refdes") == ic.refdes for ch in d.get("channels") or []}
        out = []
        for p in ic.pins:
            if not p.net or p.net in ctx.fixed or p.net in ctx.ground:
                continue
            rol = ctx.rol(ic, p)
            if _cikis_mi(ctx, ic, p) or p.net in opamp_out:
                out.append((p, rol))
        return out

    def _entegre_yok(self, neden: str):
        ctx, ic = self.ctx, self.comp
        tanim = ctx.tanim(ic.refdes)
        mcu = (ic.type or "") in ("MCU", "CPU", "DSP", "FPGA", "CPLD")
        if ic.refdes in ctx.reg_refs:
            cikis = [o for r in ctx.regulators if r.get("refdes") == ic.refdes
                     for o in r.get("outputs") or [] if o in ctx.fixed]
            if cikis:
                self.ekle("entegre", f"{tanim} {neden} → ürettiği rail ({', '.join(cikis)}) oluşmaz",
                          "güç-ağacı", "kritik", "yüksek", netler=cikis, parcalar=[ic.refdes])
                self._ray_kaybi(cikis, neden="regülatör yok")
        satirlar, pullup_satir = [], []
        for p, rol in self._cikis_pinleri(ic):
            okuyan = self._okuyanlar(p.net, ic.refdes)
            fet = [c.refdes for c, q in ctx.on_net.get(p.net, []) if c.type == "Transistor"
                   and (_fet_uclari(c) or {}).get("ctrl") == p.net]
            if rol in ("gate_high", "gate_low", "gate"):
                continue                      # köprü ayrıca anlatılır
            pull = [c.refdes for c, _q in ctx.on_net.get(p.net, []) if c.type == "Resistor"
                    and any(m in ctx.fixed and m not in ctx.ground for m in _nets(c))]
            hedef = okuyan + [f"{t} (gate)" for t in fet]
            if not hedef:
                continue
            if pull and rol in ("fault_out", "reset"):
                pullup_satir.append(f"{p.name or p.pin} ({p.net}) pull-up ({pull[0]}) ile pasif "
                                    f"seviyede kalır → {', '.join(hedef)} arıza/reset görmez")
            else:
                satirlar.append(f"{p.name or p.pin} ({p.net}) → {', '.join(hedef)}")
        if satirlar:
            self.ekle("entegre", f"{tanim} {neden} → sürdüğü sinyaller kaybolur ({len(satirlar)}): "
                      + "; ".join(satirlar) + ""
                      + " — okuyan girişler yüzer ya da yanlış değer okur",
                      "kural", "kritik" if mcu else "yüksek", "yüksek",
                      parcalar=sorted({x.split(" ")[0] for s in satirlar for x in
                                       s.split("→ ")[1].split(", ")}))
        if pullup_satir:
            self.ekle("entegre", f"{tanim} {neden}: " + "; ".join(pullup_satir)
                      + " (izleme/koruma işlevi kaybolur, kart normal çalışıyor görünebilir)",
                      "kural", "yüksek", "yüksek")
        # köprü MOSFET'leri
        surulen = [yk for yk in ctx.yarim_kopruler for g in (yk["ust_gate"], yk["alt_gate"])
                   if (s := _gate_suren_pin(ctx, g)) and s[0].refdes == ic.refdes]
        if surulen:
            fazlar = sorted({yk["faz"] for yk in surulen})
            self.ekle("entegre", f"{tanim} {neden} → yarım köprü MOSFET'leri sürülmez: "
                      f"{', '.join(fazlar)} fazları çalışmaz (gate'ler gate–kaynak dirençleriyle "
                      "kapalı kalır), motor/yük sürülemez", "kural", "kritik", "yüksek",
                      netler=fazlar)
        # haberleşme hatları
        hatlar = sorted({ctx.arayuz(p.net) for p in ic.pins if p.net and ctx.arayuz(p.net)})
        if hatlar and not mcu:
            self.ekle("entegre", f"{tanim} {neden} → {', '.join(hatlar)} hattında bu cihaz yanıt "
                      "vermez; işlemci veri okuyamaz/yazamaz", "kural", "yüksek", "yüksek")
        if mcu:
            self.ekle("entegre", f"{tanim} {neden} → kartın kontrolü tamamen durur: yazılım "
                      "çalışmaz, tüm çıkışlar sürülmez, haberleşme yok", "kural", "kritik",
                      "yüksek", parcalar=[ic.refdes])
        if not self.etkiler:
            self.ekle("entegre", f"{tanim} {neden} → işlevi kaybolur (bağlı çıkış/okuyan "
                      "bulunamadı)", "kural", "orta", "düşük", parcalar=[ic.refdes])
        xj = (ctx.board.analysis.get("xjtag") or {}).get("scanners") or []
        self.etkiler[-1].test = ("XJTAG zincirinde cihaz kimliği (IDCODE) okunamaz"
                                 if ic.refdes in xj else
                                 "fonksiyonel testte işlevi denenerek; ICT'de besleme akımı/"
                                 "pin diyot testleriyle varlığı")

    def _okuyanlar(self, net: str, haric: str) -> list[str]:
        """Netteki entegre girişleri + tek seri direnç/bobin ötesindekiler
        (op-amp çıkışı → 1 kΩ → ADC girişi)."""
        ctx = self.ctx
        out = [f"{c.refdes} {q.name or q.pin}" for c, q in ctx.ic_pinleri(net, haric=haric)]
        for c, _q in ctx.on_net.get(net, []):
            if c.type not in ("Resistor", "Inductor", "FerriteBead") or len(_nets(c)) != 2:
                continue
            m = next(x for x in _nets(c) if x != net)
            if m in ctx.fixed or m in ctx.ground:
                continue
            for d, q in ctx.ic_pinleri(m, haric=haric):
                out.append(f"{d.refdes} {q.name or q.pin} ({c.refdes} üzerinden)")
        return list(dict.fromkeys(out))

    def _pin_kisa(self):
        ctx, ic = self.ctx, self.comp
        p = _pin_bul(ic, self.deger)
        if p is None:
            self.not_.append(f"{ic.refdes} üzerinde '{self.deger}' pini bulunamadı")
            return
        ad = f"{ic.refdes} pin {p.pin}" + (f" ({p.name})" if p.name else "")
        n = p.net
        if not n:
            self.ekle("pin", f"{ad} bağlantısız — kısa devre etkisi yok", "hesap", "düşük", "yüksek")
            return
        if n in ctx.ground:
            self.ekle("pin", f"{ad} zaten toprakta ({n}) — etkisi yok", "hesap", "düşük", "yüksek")
            return
        if n in ctx.fixed:
            return                          # dc() ray kısa devresini anlattı
        rol = ctx.rol(ic, p)
        surucu = [f"{c.refdes} {q.name or q.pin}" for c, q in ctx.ic_pinleri(n)
                  if (q.pintype or "") in ("output", "tri_state", "power_out") or
                  _CIKIS_ADI.match((q.name or "").strip().upper()) or
                  ctx.rol(c, q) in ("current_sense_out", "gate_high", "gate_low", "gate")]
        okuyan = [f"{c.refdes} {q.name or q.pin}" for c, q in ctx.ic_pinleri(n)
                  if f"{c.refdes} {q.name or q.pin}" not in surucu]
        hat = ctx.arayuz(n)
        metin = f"{ad} toprağa kısa → {n} hattı sürekli 0 V (lojik düşük)"
        if hat:
            metin += f"; {hat} hattı kilitlenir, haberleşme durur"
        if surucu:
            metin += (f"; hattı süren çıkış ({', '.join(surucu)}) yüksek sürdüğünde doğrudan "
                      "toprağa akım verir → aşırı akım, çıkış kalıcı hasar görebilir")
        if okuyan:
            metin += f"; okuyan girişler ({', '.join(okuyan)}) sürekli düşük görür"
        self.ekle("pin", metin, "kural", "yüksek", "yüksek", netler=[n],
                  test=f"ICT'de {n}–toprak direnci ölçülerek (kısa ≈ 0 Ω)")
        if rol in ("enable", "uvlo") and (ic.refdes, str(p.pin)) not in self._esik_islenen:
            self.ekle("pin", f"{ad} etkinleştirme girişi düşük → {ctx.tanim(ic.refdes)} KAPALI kalır",
                      "kural", "kritik", "yüksek")
            self._kapali_zinciri(ic, n)
        elif rol == "reset":
            self.ekle("pin", f"{ad} reset hattı sürekli düşük → reset hattındaki entegreler "
                      "sürekli RESETTE kalır", "kural", "kritik", "yüksek")

    def _pin_acik(self):
        ctx, ic = self.ctx, self.comp
        p = _pin_bul(ic, self.deger)
        if p is None:
            self.not_.append(f"{ic.refdes} üzerinde '{self.deger}' pini bulunamadı")
            return
        ad = f"{ic.refdes} pin {p.pin}" + (f" ({p.name})" if p.name else "")
        rol = ctx.rol(ic, p)
        if rol in ("supply", "ground") or (p.net in ctx.ground and rol is None):
            ayni = [q for q in ic.pins if q is not p and q.net == p.net]
            if ayni:
                self.ekle("pin", f"{ad} lehimsiz: aynı nette {len(ayni)} pin daha var "
                          f"({', '.join(q.pin for q in ayni)}) → entegre çalışmaya devam eder; "
                          "akım kalan pinlerde yoğunlaşır, yerel dekuplaj/toprak dönüşü bozulur "
                          "(gürültü, ısınma)", "kural", "orta", "orta", netler=[p.net])
                return
            self._entegre_yok(f"{'besleme' if rol == 'supply' else 'toprak'} pini ({p.pin}) "
                              "lehimsiz olursa beslenmez ve")
            return
        cikis = any(q is p for q, _r in self._cikis_pinleri(ic))
        okuyan = self._okuyanlar(p.net, ic.refdes) if p.net else []
        rol_ozel = rol in ("enable", "uvlo", "reset", "feedback", "address", "timing",
                           "soft_start", "compensation", "crystal")
        if cikis:
            metin = (f"{ad} lehimsiz → {p.net} hattı bu çıkıştan sürülmez"
                     + (f"; okuyan ({', '.join(okuyan)}) yüzer hat/yanlış değer görür"
                        if okuyan else ""))
        elif rol_ozel:
            metin = None                     # role özgü metin aşağıda
        else:
            ic_pull = re.search(r"dahili\s+(?:\d+\s*k\S*\s+)?pull|internal\s+pull",
                                " ".join(ctx.pin_metinleri(ic, p)), re.I)
            metin = (f"{ad} lehimsiz → giriş {p.net} hattından kopar, "
                     + ("veri sayfasına göre dahili çekme ile sabit seviyede kalır"
                        if ic_pull else "giriş yüzer: entegre rastgele seviye okur"))
        hat = ctx.arayuz(p.net) if p.net else None
        if hat and metin:
            metin += f"; {hat} haberleşmesi bu cihazla çalışmaz"
        if metin:
            self.ekle("pin", metin, "kural", "yüksek", "yüksek", netler=[p.net] if p.net else [],
                      test="ICT/XJTAG ile pin bağlantı testi (açık lehim)")
        cumle = dsnot.cumleler(ctx.pin_metinleri(ic, p), "acik", p.name, ctx.ozellikler(ic), 2)
        if cumle:
            self.ekle("datasheet", f"{ad} — veri sayfası: " + " / ".join(cumle), "datasheet",
                      "orta", "yüksek", parcalar=[ic.refdes])
        rol_metni = {
            "enable": ("etkinleştirme girişi kopuk → dahili çekme yoksa entegre kararsız "
                       "açılıp kapanır ya da hiç etkinleşmez", "yüksek"),
            "uvlo": ("eşik girişi kopuk → düşük gerilim izlemesi tanımsız (entegre kapalı "
                     "kalabilir ya da korumasız açılabilir)", "yüksek"),
            "reset": ("reset hattından kopuk → reset uygulanamaz/okunamaz", "yüksek"),
            "feedback": ("geri besleme girişi kopuk → regülatör çıkışı ölçemez: çıkış "
                         "kontrolsüz kalır (genellikle maksimuma kaçar) — aşırı gerilim riski",
                         "kritik"),
            "address": ("adres pini yüzer → I2C adresi tanımsız/değişken: cihaz beklenen "
                        "adreste yanıt vermeyebilir", "yüksek"),
            "timing": ("zamanlama/frekans ucu kopuk → osilatör/gecikme tanımsız", "yüksek"),
            "soft_start": ("yumuşak başlatma ucu kopuk → çıkış en hızlı eğimle açılır "
                           "(ani akım)", "orta"),
            "compensation": ("kompanzasyon ucu kopuk → kontrol döngüsü kararsız "
                             "(osilasyon)", "yüksek"),
            "crystal": ("kristal ucu kopuk → osilatör çalışmaz, entegre saatsiz kalır",
                        "kritik"),
        }.get(rol)
        if rol_metni:
            self.ekle("pin", f"{ad} lehimsiz — {ROL_ETIKET.get(rol, rol)}: {rol_metni[0]}",
                      "kural", rol_metni[1], "orta", netler=[p.net] if p.net else [],
                      test="ICT/XJTAG ile pin bağlantı testi (açık lehim)")

    # ---- 5d) op-amp katları: kazanç / kesim frekansı / kat yapısı
    def opamp(self):
        comp, mod, ctx = self.comp, self.mod, self.ctx
        if _parca_turu(comp) not in ("R", "C") or mod not in ("acik", "kisa", "deger"):
            return
        for dev in (ctx.board.analysis.get("opamps") or {}).get("devices") or []:
            for ch in dev.get("channels") or []:
                rol = next((k for k, refs in (ch.get("elements") or {}).items()
                            if any(str(r).split(" ")[0] == comp.refdes for r in refs)), None)
                if rol:
                    self._opamp_kati(dev, ch, rol)

    def _opamp_kati(self, dev, ch, rol):
        from . import opamp as om
        comp, mod = self.comp, self.mod
        once = _opamp_yeniden(self.ctx, dev["refdes"], ch.get("channel"), comp, None, None)
        if once is None:
            return
        ad = f"{once['name']} ({om.CONFIG_LABELS.get(once['config'], once['config'])})"
        rol_ad = {"rf": "geri besleme direnci", "rg": "kazanç direnci (IN−→GND)",
                  "rin": "giriş direnci", "cf": "geri besleme kondansatörü",
                  "r_hyst": "histerezis direnci", "r_bias": "eşik bölücü direnci",
                  "r_inp": "IN+ bölücü direnci", "pullup": "çıkış pull-up direnci"
                  }.get(rol, rol)
        out_net = (once.get("nets") or {}).get("out")
        okuyan = [f"{c.refdes} {p.name or p.pin}" for c, p in self.ctx.ic_pinleri(
            out_net, haric=dev["refdes"])] if out_net else []
        sonu = (f" — çıkış {out_net}" + (f" ({', '.join(okuyan)} okur)" if okuyan else "")
                if out_net else "")
        g0 = (once.get("gain") or {}).get("v_per_v")
        bas = f"{ad}, {comp.refdes} {rol_ad}: "
        test = (f"{out_net} çıkışında bilinen giriş sinyaliyle kazanç/frekans ölçümü"
                if out_net else None)
        if mod == "kisa":
            metin = {
                "rf": "geri besleme kısa → çıkış doğrudan IN−'e bağlanır: kat birim kazançlı "
                      "izleyiciye döner" + (f" (kazanç ×{g0:g} → ×1)" if g0 else "")
                      + "; evirici katta çıkış IN+ referansında sabit kalır, sinyal geçmez",
                "cf": "geri besleme kondansatörü kısa → Rf de kısa devre olur: çıkış IN−'e "
                      "bağlanır, kat ×1 izleyiciye döner (evirici katta sinyal geçmez)",
                "rg": "IN− doğrudan toprağa → kazanç 1+Rf/0 sonsuza gider: çıkış besleme "
                      "rail’ine doyar (açık çevrim gibi davranır)",
                "rin": "kaynak doğrudan sanal toprağa (IN−) bağlanır → kazanç −Rf/0: çıkış "
                       "doyar, kaynak aşırı yüklenir",
                "pullup": "çıkış doğrudan besleme rail’ine bağlanır → çıkış hep yüksek görünür; "
                          "karşılaştırıcı çıkışı düşük sürdüğünde rail’i kısa eder",
            }.get(rol)
            if metin:
                self.ekle("opamp", bas + metin + sonu, "kural", "yüksek", "yüksek",
                          netler=[out_net] if out_net else [], parcalar=[dev["refdes"]],
                          test=test)
            return
        if mod == "acik" and rol in ("rf", "rg", "rin"):
            metin = {
                "rf": "geri besleme yolu kopar → kat AÇIK ÇEVRİM çalışır: çıkış besleme "
                      "raylarından birine doyar (karşılaştırıcı gibi), doğrusal ölçüm biter",
                "rg": "IN−'in toprak yolu kopar → Rf'den akım akmaz, kat ×1 izleyiciye döner"
                      + (f" (kazanç ×{g0:g} → ×1)" if g0 else ""),
                "rin": "giriş sinyali IN−'den kopar → çıkış sinyali izlemez, IN+ referans "
                       "seviyesinde sabit kalır",
            }[rol]
            self.ekle("opamp", bas + metin + sonu, "kural", "yüksek", "yüksek",
                      netler=[out_net] if out_net else [], parcalar=[dev["refdes"]],
                      test=test)
            return
        sonra = _opamp_yeniden(self.ctx, dev["refdes"], ch.get("channel"), comp, mod,
                               self.deger)
        if sonra is None:
            return
        parcalar = []
        if once.get("config") != sonra.get("config"):
            parcalar.append(f"kat yapısı {om.CONFIG_LABELS.get(once['config'])} → "
                            f"{om.CONFIG_LABELS.get(sonra['config'])}")
        g1 = (sonra.get("gain") or {}).get("v_per_v")
        if g0 is not None and g1 is not None and _degisti(g0, g1):
            parcalar.append(f"kazanç ×{g0:g} → ×{g1:g}"
                            + (f" ({(sonra.get('gain') or {}).get('formula')})"
                               if (sonra.get("gain") or {}).get("formula") else ""))
        f0, f1 = once.get("cutoff_hz"), sonra.get("cutoff_hz")
        if f0 and f1 and _degisti(f0, f1):
            parcalar.append(f"kesim frekansı {om._fmt_freq(f0)} → {om._fmt_freq(f1)}")
        elif f0 and not f1:
            parcalar.append(f"süzgeç kalkar ({om._fmt_freq(f0)} kesimi yok olur): yüksek "
                            "frekanslı gürültü bastırılmaz")
        r0, r1 = once.get("reference_v"), sonra.get("reference_v")
        if r0 is not None and r1 is not None and _degisti(r0, r1):
            parcalar.append(f"eşik {r0:g} V → {r1:g} V")
        t0, t1 = once.get("thresholds") or {}, sonra.get("thresholds") or {}
        for k, ad_k in (("v_high", "üst eşik"), ("v_low", "alt eşik"),
                        ("hysteresis_v", "histerezis")):
            if t0.get(k) is not None and t1.get(k) is not None and _degisti(t0[k], t1[k]):
                parcalar.append(f"{ad_k} {t0[k]:g} V → {t1[k]:g} V")
        if parcalar:
            self.ekle("opamp", bas + "; ".join(parcalar) + sonu, "hesap",
                      "yüksek" if any("kazanç" in x or "yapısı" in x for x in parcalar)
                      else "orta", "yüksek",
                      netler=[out_net] if out_net else [], parcalar=[dev["refdes"]],
                      test=test)

    # ---- 5e) kondansatör değeri değişirse
    def kondansator_degeri(self):
        from .topology import parse_c
        comp, ctx = self.comp, self.ctx
        if self.mod != "deger" or _parca_turu(comp) != "C":
            return
        c0, c1 = parse_c(comp.value), parse_c(self.deger)
        if not c0 or not c1:
            self.not_.append(f"'{self.deger}' ya da '{comp.value}' kapasite olarak "
                             "okunamadı — hesap yapılmadı")
            return
        k = c1 / c0
        ns = _nets(comp)
        if len(ns) != 2:
            return
        topraga = [n for n in ns if n in ctx.ground]
        dugum = [n for n in ns if n not in ctx.ground]
        # RC süzgeç: düğümde tek seri direnç, öbür ucu toprak değil
        if topraga and dugum and dugum[0] not in ctx.fixed:
            n = dugum[0]
            seri = [e for e in ctx.ada_direncleri(ctx.r_edges, {n}) if n in e[:2]
                    and (e[1] if e[0] == n else e[0]) not in ctx.ground]
            if len(seri) == 1:
                import math
                r = seri[0][2]
                f0, f1 = 1 / (2 * math.pi * r * c0), 1 / (2 * math.pi * r * c1)
                rc = ctx.board.components.get(seri[0][3])
                self.ekle("rc", f"{seri[0][3]} ({rc.value if rc else ''}) + {comp.refdes} RC "
                          f"süzgeci ({n}): kesim frekansı {_fmt_f(f0)} → {_fmt_f(f1)}, "
                          f"zaman sabiti τ {_fmt_t(r * c0)} → {_fmt_t(r * c1)}"
                          + (" — sinyal daha yavaş oturur, hızlı değişimler bastırılır"
                             if k > 1 else " — gürültü bastırma zayıflar"),
                          "hesap", "orta", "yüksek", netler=[n], parcalar=[seri[0][3]],
                          dinamik=True, test=f"{n} düğümünde basamak yanıtı osiloskopla")
        ileri = "artar" if k > 1 else "azalır"
        islenen: set = set()
        for n in ns:
            if n in ctx.ground:
                continue
            for c, p in ctx.ic_pinleri(n):
                rol = ctx.rol(c, p)
                if (c.refdes, rol) in islenen:
                    continue                 # CP1+CP2 aynı kondansatör: bir kez
                islenen.add((c.refdes, rol))
                metinler = ctx.pin_metinleri(c, p)
                formul = ctx.formul(c, p, "C")
                ad = f"{c.refdes} ({c.manufacturer_pn or c.part_number or ''}) {p.name or p.pin}"
                ek = (f"; veri sayfası formülü: {' / '.join(formul)}" if formul else "")
                metin = None
                if rol == "soft_start":
                    metin = (f"yumuşak başlatma süresi C ile orantılı → ≈ ×{k:.3g} ({ileri}); "
                             + ("açılış yavaşlar" if k > 1 else "açılış hızlanır, ani akım (inrush) artar"))
                elif rol == "timing":
                    cn0 = sum(parse_c(x.value) or 0 for x in ctx.toprak_c(n)) or c0
                    z0 = ctx.zaman(c, p, cn0) if topraga else {}
                    z1 = ctx.zaman(c, p, cn0 - c0 + c1) if topraga else {}
                    if z0.get("nominal_s") and z1.get("nominal_s"):
                        metin = (f"C ×{k:.3g} → {z0.get('nicelik') or 'süre'} "
                                 f"{dsnot.fmt_sure(z0['nominal_s'])} → "
                                 f"{dsnot.fmt_sure(z1['nominal_s'])} (veri sayfası formülü)")
                        formul = [z0["formul"]]
                        ek = f"; formül: {z0['formul']}"
                    else:
                        metin = f"zamanlama/gecikme C ile orantılı → ≈ ×{k:.3g} ({ileri})"
                elif rol in ("bootstrap", "charge_pump", "charge_pump_out"):
                    oneri = dsnot.onerilen_kapasiteler(p.connection, *metinler[1:])
                    metin = ((f"kondansatör küçülür → depolanan yük azalır: gate sürme "
                              "gerilimi yükte daha çok düşer/dalgalanır, uzun iletimde "
                              "UVLO riski" if k < 1 else
                              "kondansatör büyür → ilk şarj/toparlanma süresi uzar, "
                              "pompa/bootstrap yükü artar")
                             + (f"; veri sayfası önerisi: {', '.join(oneri)}" if oneri else ""))
                elif rol == "crystal":
                    metin = (f"kristal yük kapasitesi {ileri} → salınım frekansı "
                             f"{'düşer' if k > 1 else 'yükselir'} (ppm kayması); çok "
                             "uzaklaşırsa başlama marjı düşer")
                elif rol == "compensation":
                    metin = (f"kompanzasyon değişir → kontrol döngüsü bant genişliği "
                             f"{'düşer (yavaş tepki)' if k > 1 else 'artar (faz marjı azalır, osilasyon riski)'}")
                elif rol in ("supply", "internal_ldo", "reference") and topraga:
                    cmin = dsnot.min_kapasite(*metinler)
                    if cmin and c1 < cmin:
                        metin = (f"dekuplaj {self.deger} olur — veri sayfası en az "
                                 f"{cmin * 1e6:.3g} µF ister: kararlılık/gürültü riski")
                    elif k < 0.5:
                        metin = "dekuplaj zayıflar → besleme gürültüsü/dalgalanma artar"
                if metin:
                    self.ekle("c_deger", f"{ad} — {ROL_ETIKET.get(rol, rol)}: {metin}{ek}",
                              "kural" if not formul else "datasheet", "orta", "orta",
                              netler=[n], parcalar=[c.refdes], dinamik=True)
                elif formul:
                    self.ekle("c_deger", f"{ad}: bu kondansatör veri sayfası formülünde "
                              f"geçiyor (×{k:.3g}): {' / '.join(formul)}", "datasheet",
                              "orta", "yüksek", netler=[n], parcalar=[c.refdes])
        # regülatör çıkış kondansatörü: veri sayfası en az kapasite
        for reg in ctx.regulators:
            r = ctx.board.components.get(reg.get("refdes"))
            for o in reg.get("outputs") or []:
                if o not in ns or not topraga:
                    continue
                pins = [p for p in (r.pins if r else []) if p.net == o]
                cmin = dsnot.min_kapasite(*ctx.pin_metinleri(r, pins[0])) if pins else None
                if cmin and c1 < cmin <= c0 * 1.0001:
                    self.ekle("reg_cikis_c", f"{r.refdes} çıkış kondansatörü {self.deger} olur — "
                              f"veri sayfası en az {cmin * 1e6:.3g} µF ister: regülatör "
                              "osilasyona girebilir", "datasheet", "yüksek", "yüksek",
                              netler=[o], parcalar=[r.refdes], dinamik=True)

    # ---- 5f) direnç değeri: zamanlama/frekans formülü
    def direnc_formulu(self):
        if self.mod != "deger" or _parca_turu(self.comp) != "R":
            return
        for n in _nets(self.comp):
            if n in self.ctx.fixed:
                continue
            for c, p in self.ctx.ic_pinleri(n):
                rol = self.ctx.rol(c, p)
                if rol not in ("timing", "soft_start", "compensation", None):
                    continue
                formul = self.ctx.formul(c, p, "R")
                if formul:
                    self.ekle("r_formul", f"{c.refdes} ({c.manufacturer_pn or c.part_number or ''}) "
                              f"{p.name or p.pin}: bu direnç veri sayfası formülünde geçiyor "
                              f"({self.comp.value} → {self.deger}): {' / '.join(formul)}",
                              "datasheet", "orta", "yüksek", netler=[n], parcalar=[c.refdes])

    # ---- 6) adres strap'leri
    def adres(self):
        ctx = self.ctx
        if not self.dc_degisen and self.mod not in ("acik",):
            return
        # sabit raylardaki (GND/besleme) adres pinlerinin seviyesi değişmez
        nets = {n for n in set(_nets(self.comp)) | set(self.dc_degisen)
                if n not in ctx.fixed}
        for n in nets:
            for c, p in ctx.ic_pinleri(n):
                if ctx.rol(c, p) != "address":
                    continue
                once = _seviye(ctx.base_v.get(n), ctx, n)
                sonra = _seviye(self.dc_degisen[n][1], ctx, n) if n in self.dc_degisen \
                    else once
                if self.mod == "acik" and n not in self.dc_degisen:
                    # strap direnci tek yol ise pin yüzer
                    yollar = [x for x, _q in ctx.on_net.get(n, [])
                              if x.refdes != self.comp.refdes and not ctx.ic_mi[x.refdes]]
                    if not yollar and n not in ctx.fixed:
                        sonra = "Z"
                if once == sonra:
                    continue
                adr0, adr1 = _adres_hesapla(ctx, c, p.name, once, sonra)
                metin = (f"{c.refdes} ({c.manufacturer_pn or c.part_number or ''}) {p.name} "
                         f"adres pini {_seviye_ad(once)} → {_seviye_ad(sonra)}")
                if adr0 and adr1:
                    metin += (f" → I2C adresi {adr0} yerine {adr1} olur; yazılım eski "
                              "adrese erişirse cihaz yanıt vermez (veri okunamaz), aynı "
                              "hatta yeni adreste başka cihaz varsa adres çakışır")
                else:
                    metin += (" → cihaz adresi değişir (kesin adres için veri sayfası "
                              "adres tablosu veritabanında yok); yazılım eski adrese "
                              "erişirse cihaz yanıt vermez")
                self.ekle("adres", metin, "hesap" if adr1 else "kural", "yüksek",
                          "yüksek" if adr1 else "orta", netler=[n], parcalar=[c.refdes])

    # ---- 6b) DC değişen netlerdeki entegre girişlerinin yorumu
    def rol_yorumlari(self):
        from .kontrol import gerilim_araligi
        for n, (a, b) in self.dc_degisen.items():
            if b is None:
                continue                         # yüzenler ayrıca anlatılır
            for c, p in self.ctx.ic_pinleri(n):
                if (c.refdes, str(p.pin)) in self._esik_islenen:
                    continue
                rol = self.ctx.rol(c, p)
                ad = f"{c.refdes} ({c.manufacturer_pn or c.part_number or ''}) {p.name or p.pin}"
                if rol == "reference":
                    oran = f" (×{b / a:.3g})" if a else ""
                    self.ekle("referans", f"{ad} referans girişi {_fmt_v(a)} → {_fmt_v(b)}"
                              f"{oran}: bu referansı kullanan ölçümün ölçeği/sıfır noktası "
                              "aynı oranda kayar (akım ölçüm çıkışlarının sıfır-akım "
                              "seviyesi, ADC/karşılaştırıcı eşikleri) — ölçülen değerler "
                              "yanlış okunur", "hesap", "yüksek", "yüksek",
                              netler=[n], parcalar=[c.refdes])
                    self._referans_ayrinti(c, p, n, a, b)
                elif rol in ("enable", "uvlo"):
                    if abs(b) < 0.4 <= abs(a or 0):
                        self.ekle("enable", f"{ad} {_fmt_v(a)} → {_fmt_v(b)}: giriş "
                                  "düşük seviyeye iner → entegre KAPALI kalır/devre dışı "
                                  "olur", "hesap", "kritik", "yüksek", netler=[n],
                                  parcalar=[c.refdes])
                    elif abs(a or 0) < 0.4 <= abs(b):
                        self.ekle("enable", f"{ad} {_fmt_v(a)} → {_fmt_v(b)}: giriş "
                                  "yükselir → normalde kapalı tutulan entegre etkinleşir",
                                  "hesap", "yüksek", "yüksek", netler=[n], parcalar=[c.refdes])
                    else:
                        self.ekle("enable", f"{ad} eşik girişi {_fmt_v(a)} → {_fmt_v(b)}: "
                                  "açma/kapama (UVLO) eşiği kayar — entegre farklı giriş "
                                  "geriliminde açılır/kapanır", "hesap", "yüksek", "orta",
                                  netler=[n], parcalar=[c.refdes])
                elif rol == "reset" and abs(b) < 0.4 <= abs(a or 0):
                    self.ekle("reset", f"{ad} reset hattı düşük kalır → entegre sürekli "
                              "resette", "hesap", "kritik", "yüksek", netler=[n],
                              parcalar=[c.refdes])
                elif rol in (None, "current_sense", "timing", "soft_start"):
                    vmin, vmax, vabs = gerilim_araligi(p.electrical)
                    if vabs is not None and abs(b) > vabs:
                        self.ekle("pin_sinir", f"{ad} pini {_fmt_v(b)} görür — mutlak "
                                  f"maksimum {vabs:g} V: kalıcı hasar riski", "hesap",
                                  "kritik", "yüksek", netler=[n], parcalar=[c.refdes])

    def _referans_ayrinti(self, ic, pin, net, a, b):
        """Referans değişiminin veri sayfasına göre sayısal sonucu: önerilen
        aralık ve VREF/2 ofsetli akım ölçüm çıkışları (DRV8301 tipi)."""
        from .kontrol import gerilim_araligi
        vmin, vmax, _vabs = gerilim_araligi(pin.electrical or " ".join(
            self.ctx.pin_metinleri(ic, pin)[1:2]))
        if vmin is not None and vmax is not None and b is not None:
            once = "içinde" if a is not None and vmin <= a <= vmax else "DIŞINDA"
            sonra = "içinde" if vmin <= b <= vmax else "DIŞINDA"
            self.ekle("referans", f"{ic.refdes} {pin.name} veri sayfası önerilen aralığı "
                      f"{vmin:g}–{vmax:g} V: önce {_fmt_v(a)} ({once}), sonra {_fmt_v(b)} "
                      f"({sonra})", "datasheet", "yüksek" if sonra == "DIŞINDA" else "orta",
                      "yüksek", netler=[net], parcalar=[ic.refdes])
        # akım ölçüm çıkışı sıfır-akım seviyesi = VREF/2 (veri sayfası formülü)
        metin = " ".join(" ".join(self.ctx.pin_metinleri(ic, q)) for q in ic.pins
                         if self.ctx.rol(ic, q) in ("current_sense_out", "reference"))
        if a is None or b is None or not _YARIM_VREF.search(metin):
            return
        cikis = sorted({f"{q.name} ({q.net})" for q in ic.pins if q.net and
                        self.ctx.rol(ic, q) == "current_sense_out"})
        if not cikis:
            return
        ek = ""
        m = re.search(r"(?:doğrusal\s+çıkış\s+aralığı|output\s+swing\s+linear\s+range)"
                      r"\D{0,10}(\d+(?:[.,]\d+)?)\s*V\s*[–\-]\s*(\d+(?:[.,]\d+)?)\s*V",
                      metin, re.I)
        if m:
            lo, hi = float(m.group(1).replace(",", ".")), float(m.group(2).replace(",", "."))
            if not lo <= b / 2 <= hi:
                ek = (f"; yeni ofset doğrusal çıkış aralığının ({lo:g}–{hi:g} V) dışında — "
                      "çıkış kırpılır")
            else:
                ek = (f"; doğrusal çıkış aralığı {lo:g}–{hi:g} V: çıkışın aşağı yöndeki payı "
                      f"{_fmt_v(a / 2 - lo)} → {_fmt_v(b / 2 - lo)}, yukarı yöndeki payı "
                      f"{_fmt_v(hi - a / 2)} → {_fmt_v(hi - b / 2)} (iki yöndeki ölçülebilir "
                      "akım aralığı buna göre değişir)")
        self.ekle("akim_olcum", f"{ic.refdes} akım ölçüm çıkışlarının ({', '.join(cikis)}) "
                  f"sıfır-akım seviyesi VREF/2: {_fmt_v(a / 2)} → {_fmt_v(b / 2)} (veri "
                  f"sayfası: VO = VREF/2 − G × (SNx − SPx)){ek}; yazılım eski ofseti "
                  "çıkarırsa her akım ölçümü sabit bir hatayla okunur", "hesap", "yüksek",
                  "yüksek", netler=sorted({q.net for q in ic.pins if q.net and
                                           self.ctx.rol(ic, q) == "current_sense_out"}),
                  parcalar=[ic.refdes],
                  test="sıfır akımda (motor durgun) akım ölçüm çıkışı ölçülerek: beklenen "
                       f"{_fmt_v(a / 2)}")

    # ---- 7) yüzen IC girişleri
    def yuzenler(self):
        for n, (a, b) in self.dc_degisen.items():
            if b is not None or n in self.ctx.power or n in self.kayip_raylar:
                continue              # kaybolan ray ayrıca anlatılır
            pins = [(c, p) for c, p in self.ctx.ic_pinleri(n)
                    if self.ctx.rol(c, p) not in ("address",)]
            if not pins:
                continue
            ad = ", ".join(f"{c.refdes}.{p.pin}" + (f" ({p.name})" if p.name else "")
                           for c, p in pins)
            ic_pull = [f"{c.refdes}.{p.name}" for c, p in pins
                       if re.search(r"dahili\s+pull|internal\s+pull|pull-?up'?l[ıi]",
                                    (p.function or "") + " " + (p.electrical or ""), re.I)]
            ek = (f" — veri sayfasına göre dahili çekme var ({', '.join(ic_pull)}): o "
                  "seviyede kalır" if ic_pull else
                  " — dahili çekme bilgisi yok: giriş belirsiz, gürültüyle durum değiştirebilir")
            self.ekle("yuzen", f"{n} neti yüzer kalır ({_fmt_v(a)} idi); bağlı girişler: "
                      f"{ad}{ek}", "hesap", "yüksek", "yüksek", netler=[n])

    # ---- çalıştır
    def calistir(self) -> dict:
        if not self.comp.populated and self.mod == "acik":
            self.not_.append("parça zaten DİZİLMİYOR (DNP) — aşağıdaki etkiler "
                             "kartın bugünkü halini anlatır")
        self.dc()
        self.guc_agaci()
        self.regulator()
        self.pin_rolleri()
        self.desenler()
        self.veri_sayfasi()
        self.esikler()
        self.opamp()
        self.kondansator_degeri()
        self.direnc_formulu()
        self.entegre()
        self.adres()
        self.rol_yorumlari()
        self.yuzenler()
        return self.sonuc()

    def sonuc(self) -> dict:
        # önce önem, eşitlikte KÖK neden (regülatör/hesap) sonuçlardan önce
        kaynak_sira = {"regülatör": 0, "hesap": 1, "güç-ağacı": 2, "kural": 3,
                       "datasheet": 3}
        etkiler = sorted(self.etkiler, key=lambda e: (ONEM_SIRA.get(e.onem, 9),
                                                      kaynak_sira.get(e.kaynak, 9)))
        onem = etkiler[0].onem if etkiler else "yok"
        tb = self.ctx.tasarim_parca(self.comp.refdes)
        ek = {"tasarim": [x["metin"] for x in tb]} if tb else {}
        return {
            "mod": self.mod,
            "etiket": (f"{self.deger} {MOD_ETIKET[self.mod]}" if self.mod in ("pin_kisa", "pin_acik")
                       else "dizilmezse / çalışmazsa (yanarsa)"
                       if self.mod == "acik" and self.ctx.ic_mi.get(self.comp.refdes)
                       and _parca_turu(self.comp) is None
                       else MOD_ETIKET.get(self.mod, self.mod)
                       + (f" ({self.deger})" if self.deger is not None else "")),
            **({"deger": str(self.deger)} if self.deger is not None else {}),
            "onem": onem,
            "etkiler": [e.to_dict() for e in etkiler],
            "test": _test_edilebilirlik(self.ctx, self, etkiler),
            "notlar": self.not_,
            "ozet": _ozet(self.comp, self, etkiler),
            **({"imza": {n: {k: (round(v, 4) if isinstance(v, float) else v)
                             for k, v in x.items()} for n, x in sorted(self.imza.items())}}
               if self.imza else {}),
            **ek,
        }


def _fmt_f(hz: float) -> str:
    if hz >= 1e6:
        return f"{hz / 1e6:.3g} MHz"
    if hz >= 1e3:
        return f"{hz / 1e3:.3g} kHz"
    return f"{hz:.3g} Hz"


def _fmt_t(s: float) -> str:
    if s >= 1:
        return f"{s:.3g} s"
    if s >= 1e-3:
        return f"{s * 1e3:.3g} ms"
    if s >= 1e-6:
        return f"{s * 1e6:.3g} µs"
    return f"{s * 1e9:.3g} ns"


def _opamp_yeniden(ctx, ic_ref, kanal, comp, mod, deger):
    """Op-amp kanalını (isteğe bağlı) değiştirilmiş parçayla yeniden çözer.

    Parçanın değeri/dizilme durumu geçici olarak değiştirilir ve hemen geri
    alınır; kart nesnesi kalıcı olarak değişmez."""
    from . import opamp as om
    ic = ctx.board.components.get(ic_ref)
    if ic is None:
        return None
    chans, _n = om._channels_of(ic)
    ch = next((c for c in chans if c.get("channel") == kanal), None)
    if ch is None:
        return None
    eski = (comp.value, comp.populated)
    try:
        if mod == "deger":
            comp.value = str(deger)
        elif mod == "acik":
            comp.populated = False
        volts = {n: v for n, v in ctx.base_v.items() if v is not None}
        return om._analyze_channel(ctx.board, ic, ch, om._Passives(ctx.board),
                                   ctx.ground, ctx.power, volts)
    finally:
        comp.value, comp.populated = eski


# ------------------------------------------------------------- adres
def _seviye(v, ctx, net) -> str:
    if v is None:
        return "Z"
    if net in ctx.ground or abs(v) < 0.4:
        return "0"
    return "1"


def _seviye_ad(s: str) -> str:
    return {"0": "GND (0)", "1": "besleme (1)", "Z": "yüzer (float)"}.get(s, s)


_ADRES_SATIR = re.compile(r"([01]{7}|0x[0-9A-Fa-f]{2})")


def _adres_hesapla(ctx, ic, pin_adi, once, sonra):
    """IC kaydındaki adres tablosundan (satır başına pin seviyeleri + 7-bit
    adres) eski ve yeni adresi bulur. Tablo yoksa (None, None)."""
    know = ctx.bilgi(ic)
    metin = "\n".join(str(v) for v in (know.get("teknik_ozellikler") or {}).values())
    if not metin:
        return None, None
    # diğer adres pinlerinin bugünkü seviyeleri
    seviyeler: dict[str, str] = {}
    for p in ic.pins:
        if p.net and ctx.rol(ic, p) == "address":
            seviyeler[(p.name or "").upper()] = _seviye(ctx.base_v.get(p.net), ctx, p.net)

    def bul(sev: dict) -> str | None:
        for satir in re.split(r"[\n;]", metin):
            m = _ADRES_SATIR.search(satir)
            if not m:
                continue
            uyar = True
            for ad, s in sev.items():
                k = re.search(rf"{re.escape(ad)}\s*[=:]\s*(GND|V\+|VCC|VDD|0|1|FLOAT|"
                              r"BOŞTA|BOSTA|Z|AÇIK)", satir, re.I)
                if not k:
                    uyar = False
                    break
                deger = k.group(1).upper()
                eş = {"GND": "0", "0": "0", "V+": "1", "VCC": "1", "VDD": "1", "1": "1"}
                if eş.get(deger, "Z") != s:
                    uyar = False
                    break
            if uyar:
                return m.group(1)
        return None

    s0 = dict(seviyeler)
    s0[(pin_adi or "").upper()] = once
    s1 = dict(seviyeler)
    s1[(pin_adi or "").upper()] = sonra
    return bul(s0), bul(s1)


# ------------------------------------------------------------- tasarım bulguları
def _tb(kural, onem, metin, parcalar=(), netler=()) -> dict:
    return {"kural": kural, "onem": onem, "metin": metin,
            "parcalar": list(parcalar), "netler": list(netler)}


def tasarim_bulgulari(ctx: Baglam) -> list[dict]:
    """Kartın BUGÜNKÜ halinde arızadan bağımsız işlev sorunları.

    "X dizilmezse ne olur?" sorusunun cevabı bazen "hiçbir şey" olur, çünkü
    parça zaten işlevsizdir: tek ucu boştadır, ya da bölücünün alt bacağı
    toprağa dönmez. Bu fonksiyon nedenini bulur. Hepsi netlist ve veri
    sayfasından hesaplanır; tahmin yoktur.
    """
    from .kontrol import gerilim_araligi
    from .topology import parse_c
    b, out = ctx.board, []
    # --- tek ucu boşta / iki ucu aynı nette pasifler
    for ref in sorted(b.components):
        comp = b.components[ref]
        if _parca_turu(comp) not in ("R", "C", "D", "L") or not comp.populated:
            continue
        nets = _nets(comp)
        bagli = [p for p in comp.pins if p.net]
        if len(comp.pins) >= 2 and len(bagli) >= 2 and len(nets) == 1:
            out.append(_tb("TB.AYNI_NET", "orta",
                           f"{_etiket(comp)} iki ucu da {nets[0]} netinde — parça kısa "
                           "devre edilmiş, devrede işlevi yok (köprü/bypass amaçlı "
                           "değilse tasarım hatası)", [ref], nets))
            continue
        bos = [n for n in nets if n not in ctx.fixed and len(ctx.on_net.get(n, [])) == 1]
        if bagli and (bos or len(bagli) < len(comp.pins) and len(comp.pins) == 2):
            ucu = ", ".join(bos) if bos else "bir"
            diger = [n for n in nets if n not in bos]
            ek = ""
            for n in diger:
                esikli = [f"{c.refdes}.{p.name or p.pin}" for c, p in ctx.ic_pinleri(n)
                          if ctx.rol(c, p) in ("uvlo", "enable", "feedback")]
                if esikli:
                    ek = (f" — {', '.join(esikli)} bölücüsünün bu bacağı toprağa/rail’e "
                          "dönmüyor, bölücü bölmüyor")
            out.append(_tb("TB.TEK_UC", "yüksek",
                           f"{_etiket(comp)} {ucu} ucu başka hiçbir yere bağlı değil — "
                           f"parçadan akım geçemez, devrede işlevsiz{ek}", [ref], nets))
    # --- veri sayfası eşiği bilinen bölücü girişleri
    for n in sorted(ctx._ic_on_net):
        if n in ctx.fixed:
            continue
        for c, p in ctx.ic_pinleri(n):
            rol = ctx.rol(c, p)
            if not (rol in ("uvlo", "enable") or
                    (rol == "feedback" and c.refdes not in ctx.reg_refs)):
                continue
            vth, ray = ctx.esik(c, p), ctx.besleyen_ray(n)
            v0 = ctx.base_v.get(n)
            if not vth or not ray or v0 is None:
                continue
            vr = ctx.fixed[ray]
            ad = f"{c.refdes} ({c.manufacturer_pn or c.part_number or ''}) {p.name or p.pin}"
            dirençler = sorted({e[3] for e in ctx.r_edges if n in e[:2]})
            if abs(v0) < 1e-6 or abs(vth * vr / v0) > abs(vr):
                out.append(_tb("TB.ESIK_ULASILAMAZ", "kritik",
                               f"{ad} pini {_fmt_v(v0)} — veri sayfası eşiği {vth:g} V: "
                               f"{ray} nominaldeyken ({_fmt_v(vr)}) bile eşik aşılmıyor → "
                               "entegre hiç açılmaz/sürekli resette", [c.refdes] + dirençler,
                               [n, ray]))
            elif abs(v0) >= 0.97 * abs(vr):
                out.append(_tb("TB.BOLUCU_BOLMUYOR", "yüksek",
                               f"{ad} pini doğrudan {ray} geriliminde ({_fmt_v(v0)}) — bölücü "
                               f"bölmüyor (alt bacak toprağa dönmüyor): eşik {vth:g} V'a "
                               f"iner, {ray} {vth:g} V'a düşene kadar düşük gerilim "
                               "algılanmaz → izleme/koruma işlevsiz", [c.refdes] + dirençler,
                               [n, ray]))
    # --- regülatör FB bölücüsü: veri sayfası VREF ile hesaplanan çıkış
    for reg in ctx.regulators:
        c = b.components.get(reg.get("refdes"))
        for p in (c.pins if c else []):
            if not p.net or p.net in ctx.fixed or ctx.rol(c, p) != "feedback":
                continue
            vref = ctx.esik(c, p)
            vfb = ctx.base_v.get(p.net)
            for o in reg.get("outputs") or []:
                vout = ctx.fixed.get(o)
                if not vref or not vout or not vfb or abs(vfb) < 1e-6:
                    continue
                hesap = vref * vout / vfb
                if abs(hesap - vout) > 0.04 * abs(vout):
                    out.append(_tb("TB.FB_VOUT", "yüksek",
                                   f"{c.refdes} FB bölücüsü + veri sayfası referansı "
                                   f"({vref:g} V) ile hesaplanan çıkış ≈ {_fmt_v(hesap)}; "
                                   f"{o} rail’i adına göre {_fmt_v(vout)} — bölücü değerleri "
                                   "ya da rail adı yanlış", [c.refdes], [o, p.net]))
    # --- regülatör çıkışında veri sayfasının istediği en az kapasite
    for reg in ctx.regulators:
        c = b.components.get(reg.get("refdes"))
        for o in reg.get("outputs") or []:
            pins = [p for p in (c.pins if c else []) if p.net == o]
            if not pins:
                continue
            cmin = dsnot.min_kapasite(*ctx.pin_metinleri(c, pins[0]))
            if not cmin:
                continue
            caplar = [x for x, _q in ctx.on_net.get(o, []) if x.type == "Capacitor"
                      and x.populated and set(_nets(x)) & ctx.ground]
            toplam = sum(parse_c(x.value) or 0 for x in {x.refdes: x for x in caplar}.values())
            if toplam < cmin * 0.95:
                out.append(_tb("TB.MIN_C", "yüksek" if not toplam else "orta",
                               f"{c.refdes} çıkışı ({o}): veri sayfası en az "
                               f"{cmin * 1e6:.3g} µF ister, kartta toplam "
                               f"{toplam * 1e6:.3g} µF — kararlılık (osilasyon) riski",
                               [c.refdes] + sorted({x.refdes for x in caplar}), [o]))
    # --- referans/eşik girişleri: veri sayfası ÖNERİLEN aralığı
    for n, v in sorted(ctx.base_v.items()):
        if n in ctx.fixed or v is None:
            continue
        for c, p in ctx.ic_pinleri(n):
            if ctx.rol(c, p) not in ("reference",):
                continue
            vmin, vmax, _v = gerilim_araligi(p.electrical or " ".join(ctx.pin_metinleri(c, p)[1:2]))
            if vmin is not None and vmax is not None and not vmin <= v <= vmax:
                out.append(_tb("TB.PIN_ARALIK", "yüksek",
                               f"{c.refdes} pin {p.pin} ({p.name}) DC çözümde {_fmt_v(v)} — "
                               f"veri sayfası önerilen aralığı {vmin:g}–{vmax:g} V dışında: "
                               "parametreler garanti edilmez (ölçüm doğruluğu/ofset)",
                               [c.refdes], [n]))
    # --- çözülen düğümlerde pin mutlak maksimumu
    for n, v in sorted(ctx.base_v.items()):
        if n in ctx.fixed or v is None:
            continue
        for c, p in ctx.ic_pinleri(n):
            _a, _b, vabs = gerilim_araligi(p.electrical or " ".join(ctx.pin_metinleri(c, p)[1:2]))
            if vabs is not None and abs(v) > vabs:
                out.append(_tb("TB.PIN_MAKS", "kritik",
                               f"{c.refdes} pin {p.pin} ({p.name}) DC çözümde {_fmt_v(v)} "
                               f"görür — veri sayfası mutlak maksimumu {vabs:g} V: kalıcı "
                               "hasar riski", [c.refdes], [n]))
    return out


def tb_birlestir(out: list[dict], ctx: "Baglam") -> list[dict]:
    """Aynı SİNYAL netini (rail/toprak değil) anan bulgular aynı kök nedendir
    (ör. bölücünün boşta bacağı + SENSE pininin rail gerilimi görmesi + mutlak
    maksimum aşımı): tek bulguda toplanır, öbürleri ``ilgili`` altında kalır."""
    sabit = set(ctx.power) | set(ctx.ground)
    ata = list(range(len(out)))

    def bul(i):
        while ata[i] != i:
            ata[i] = ata[ata[i]]
            i = ata[i]
        return i
    for i in range(len(out)):
        for j in range(i + 1, len(out)):
            if (set(out[i].get("netler") or []) & set(out[j].get("netler") or [])) - sabit:
                ata[bul(i)] = bul(j)
    gruplar: dict[int, list[dict]] = {}
    for i, f in enumerate(out):
        gruplar.setdefault(bul(i), []).append(f)
    sonuc = []
    for g in gruplar.values():
        if len(g) == 1:
            sonuc.append(g[0])
            continue
        g = sorted(g, key=lambda f: ONEM_SIRA.get(f.get("onem"), 9))
        bas = dict(g[0])
        bas["kurallar"] = list(dict.fromkeys(f["kural"] for f in g))
        bas["ilgili"] = [{"kural": f["kural"], "metin": f["metin"]} for f in g[1:]]
        bas["parcalar"] = list(dict.fromkeys(r for f in g for r in f.get("parcalar") or []))
        bas["netler"] = list(dict.fromkeys(x for f in g for x in f.get("netler") or []))
        sonuc.append(bas)
    return sonuc


# ------------------------------------------------------------- test/özet
def _bs_kapsami(ctx: Baglam, refdes: str) -> str | None:
    p = (((ctx.board.analysis.get("jtag_analiz") or {}).get("kapsam") or {})
         .get("parcalar") or {}).get(refdes)
    if p and p.get("durum") in ("test_edilebilir", "kismen", "tarayici"):
        return f"boundary-scan ({p['durum'].replace('_', ' ')}): {p['neden']}"
    return None


def _test_edilebilirlik(ctx: Baglam, d: _Deneme, etkiler: list[_Etki]) -> dict:
    netler = set(d.dc_degisen) | set(d.kayip_raylar)
    for e in etkiler:
        if e.kaynak in ("hesap", "güç-ağacı", "regülatör"):
            netler |= set(e.netler)
    izlenen = sorted({n for e in etkiler if e.tur == "fault_zinciri" for n in e.netler})
    tp = sorted({t for n in netler for t in ctx.test_points.get(n, [])})
    xj = sorted(n for n in netler if n in ctx.xj_testable)
    yollar = []
    if netler:
        yollar.append("DC gerilim ölçümü / ICT: " + ", ".join(
            sorted(netler)))
    if tp:
        yollar.append("test noktası: " + ", ".join(tp))
    if xj:
        yollar.append("XJTAG boundary-scan ile: " + ", ".join(xj))
    for e in etkiler:
        if e.test and e.test not in yollar:
            yollar.append(e.test)
    bs = _bs_kapsami(ctx, d.comp.refdes) if d.comp is not None and etkiler else None
    if bs and bs not in yollar:
        yollar.append(bs)
    for n in izlenen:
        okuyan = [f"{c.refdes} {p.name or p.pin}" for c, p in ctx.on_net.get(n, [])
                  if is_ic(c) and ctx.rol(c, p) != "fault_out"]
        yollar.append(f"arıza çıkışı izlenerek: {n}" + (f" ({', '.join(okuyan)} okur)"
                                                         if okuyan else "")
                      + (" — XJTAG ile okunabilir" if n in ctx.xj_testable else ""))
    dinamik = any(e.dinamik for e in etkiler)
    if not yollar:
        if etkiler:
            yollar.append("DC ölçümde görünmez — fonksiyonel test (ör. sürme/"
                          "haberleşme) ya da dinamik ölçüm (osiloskop) gerekir")
        else:
            yollar.append("gözlenebilir etki bulunamadı")
    elif dinamik:
        yollar.append("bazı etkiler dinamik — osiloskopla doğrulanmalı")
    zor = not (netler or tp or xj or izlenen or any(e.test for e in etkiler))
    return {"yollar": yollar, "zor": zor}


def _ozet(comp: Component, d: _Deneme, etkiler: list[_Etki]) -> str:
    bas = f"{_etiket(comp)} {MOD_ETIKET.get(d.mod, d.mod)}"
    if d.mod in ("pin_kisa", "pin_acik"):
        bas = f"{comp.refdes} {d.deger} {MOD_ETIKET[d.mod]}"
    elif d.mod == "acik" and d.ctx.ic_mi.get(comp.refdes) and _parca_turu(comp) is None:
        bas = f"{_etiket(comp)} dizilmezse / çalışmazsa"
    elif d.deger is not None:
        bas = f"{_etiket(comp)} yerine {d.deger} dizilirse"
    if not etkiler:
        tb = d.ctx.tasarim_parca(comp.refdes)
        if tb:
            return (f"{bas}: gözlenebilir etki bulunamadı — çünkü parça kartın bugünkü "
                    f"halinde zaten işlevsiz görünüyor: {tb[0]['metin']}")
        return (f"{bas}: DC çözümde hiçbir netin gerilimi değişmiyor ve parça "
                "tanınan bir pin rolüne/devre desenine bağlı değil — gözlenebilir "
                "etki bulunamadı. (Parça devrede işlevsiz görünüyorsa tasarım "
                "incelemesi önerilir.)")
    kok = [e for e in etkiler if e.kaynak in ("regülatör", "hesap") and e.tur != "dc"][:1]
    digerleri = [e for e in etkiler if e not in kok and e.kaynak != "datasheet"]
    ana = [e.metin for e in kok + digerleri][:3] or [e.metin for e in etkiler][:2]
    return f"{bas}: " + " · ".join(ana)


# ------------------------------------------------------------- dış arayüz
_SORU_KALIBI = {
    "acik": "{r} dizilmezse ne olur?", "kisa": "{r} kısa devre olursa ne olur?",
    "ds_kisa": "{r} drain-source kısa devre olursa ne olur?",
    "ds_acik": "{r} drain-source açık devre olursa ne olur?",
    "gs_kisa": "{r} gate-source kısa devre olursa ne olur?",
    "gd_kisa": "{r} gate-drain kısa devre olursa ne olur?",
    "g_acik": "{r} gate bacağı açık kalırsa ne olur?",
    "deger": "{r} yerine {d} dizilirse ne olur?",
    "pin_kisa": "{r} {d} pini toprağa kısa devre olursa ne olur?",
    "pin_acik": "{r} {d} pini lehimsiz kalırsa ne olur?",
}


def soru_metni(comp: Component, mod: str, deger=None) -> str:
    """Modun sohbette sorulabilecek kanonik sorusu (board JSON'da ``soru``)."""
    kal = _SORU_KALIBI.get(mod, "{r} " + MOD_ETIKET.get(mod, mod) + " ne olur?")
    if mod == "acik" and is_ic(comp):
        kal = "{r} dizilmezse / çalışmazsa ne olur?"
    return kal.format(r=comp.refdes, d=deger)


def modlar(comp: Component) -> list[str]:
    if is_ic(comp) and _parca_turu(comp) is None:
        return ["acik"]
    tur = _parca_turu(comp)
    m = {"R": ["acik", "kisa"], "C": ["acik", "kisa"], "D": ["acik", "kisa"],
         "L": ["acik", "kisa"], "Q": ["ds_kisa", "ds_acik", "gs_kisa", "gd_kisa", "g_acik"],
         "Y": ["acik"], "J": ["acik"], "K": ["acik", "kisa"]}.get(tur, [])
    # 3+ bağlantılı pasifte (süzme kondansatörü, dizi) "iki ucu kısa" belirsiz
    if tur in ("R", "C", "D", "L") and len(_nets(comp)) != 2:
        m = [x for x in m if x != "kisa"]
    return m


def ne_olur(board: Board, refdes: str, mod: str, deger=None,
            ctx: Baglam | None = None) -> dict:
    """Tek parça + tek arıza modu: etkiler, test edilebilirlik, özet."""
    comp = board.components.get(refdes)
    if comp is None:
        return {"hata": f"{refdes} kartta yok"}
    ctx = ctx or Baglam(board)
    if mod == "kisa" and ctx.ic_mi.get(refdes) and _parca_turu(comp) is None:
        mod = "acik"           # entegrede "kısa" için pin gerekir; pin yoksa işlev kaybı
    if mod == "acik" and comp.type == "Transistor":
        mod = "ds_acik"
    if mod == "kisa" and comp.type == "Transistor":
        mod = "ds_kisa"
    return {"refdes": refdes, **_Deneme(ctx, comp, mod, deger).calistir()}


def _kritik_mi(ctx: Baglam, comp: Component) -> bool:
    if _parca_turu(comp) is None:
        return bool(ctx.ic_mi.get(comp.refdes))     # entegrenin kendisi
    if comp.type == "Transistor" or comp.type == "Crystal":
        return True
    if any(e.get("via") == comp.refdes for e in ctx.pt_edges):
        return True
    for n in _nets(comp):
        for c, p in ctx.ic_pinleri(n):
            if ctx.rol(c, p) not in (None, "ground"):
                return True
    ns = _nets(comp)
    # iki entegre/konnektör arasındaki seri eleman, ray yolundaki diyot, LED
    if len(ns) == 2 and not any(n in ctx.fixed or n in ctx.ground for n in ns) and \
            all(ctx.ic_pinleri(n) for n in ns):
        return True
    if comp.type in ("Diode", "LED") and any(n in ctx.power for n in ns):
        return True
    return False


# değer senaryosu hesaplanacak bağlamlar (sayısal sonuç veren)
_DEGER_ROLLERI = {"feedback", "uvlo", "enable", "reference", "current_sense", "timing",
                  "soft_start", "compensation", "crystal", "bootstrap", "charge_pump"}
_SAYISAL_TURLER = {"regulasyon", "esik", "opamp", "rc", "sont", "referans", "akim_olcum",
                   "c_deger", "gate_hiz", "reg_cikis_c", "dc", "ray_dusum", "cekme_deger"}


def _deger_senaryolari(ctx: Baglam, comp: Component) -> list[str]:
    """×2 / ×½ değer senaryoları: yalnız sayısal sonucu olan bağlamdaki R/C."""
    from .partvalue import _fmt_c, _fmt_r
    from .topology import parse_c
    tur = _parca_turu(comp)
    if tur not in ("R", "C") or len(_nets(comp)) != 2 or not comp.populated:
        return []
    ilgili = ctx.opamp_elemani(comp.refdes)
    for n in _nets(comp):
        if ctx.deger_rollu(n):
            ilgili = True
        if n in ctx.fb_netleri or (tur == "C" and n not in ctx.fixed and
                                   n in ctx.kenar_ix().r_net):
            ilgili = True
    if tur == "R" and comp.refdes in ctx.kenar_ix().r_ref and not ilgili:
        # FB/eşik/referans bölücüsünün direnci: düğümünde rolü olan pin var mı (2 adım)
        if any(ctx.komsu_deger_rollu(n) for n in _nets(comp)):
            ilgili = True
    if tur == "R" and not ilgili:
        # rail yolundaki seri direnç ve açık-drenaj hattın pull-up'ı da sayısal
        # sonuç verir (gerilim düşümü, sink akımı, yükselme süresi)
        if any(e.get("via") == comp.refdes for e in ctx.pt_edges):
            v = r_deger(comp.value)
            if v is not None and v <= 0.5:
                return ["1R", "10R"]            # 0 Ω köprü: yanlış değer takılırsa
            ilgili = True
        ns = _nets(comp)
        if sum(1 for n in ns if n in ctx.fixed) == 1 and any(
                (p.pintype or "") in ("open_collector", "open_drain", "bidirectional")
                for n in ns if n not in ctx.fixed for _c, p in ctx.ic_pinleri(n)):
            ilgili = True
    if not ilgili:
        return []
    if tur == "R":
        v = r_deger(comp.value)
        if not v or v <= 0.5:
            return []
        return [_fmt_r(v * 2), _fmt_r(v / 2)]
    v = parse_c(comp.value)
    if not v:
        return []
    return [_fmt_c(v * 2e12), _fmt_c(v * 0.5e12)]


def baglam(board: Board) -> "Baglam":
    """Kart başına önbelleklenmiş Baglam. Aynı analiz turunda tasarım
    doğrulama, tolerans, sistem analizi ve debug ek bölümleri aynı bağlamı
    kullanır (büyük kartta Baglam kurmak saniyeler sürer). Analiz bölümleri
    yeniden üretilince (yeni nesneler) bağlam da yeniden kurulur."""
    a = board.analysis
    anahtar = (id(a.get("power_tree")), id(a.get("simulation")), id(a.get("transistors")),
               id(a.get("net_values")), id(a.get("opamps")), len(board.components),
               len(board.nets))
    onb = getattr(board, "_baglam_onb", None)
    if onb is not None and onb[0] == anahtar:
        return onb[1]
    ctx = Baglam(board)
    try:
        board._baglam_onb = (anahtar, ctx)
    except AttributeError:
        pass
    return ctx


def _hata_kaydi(refdes: str, nerede: str, e: Exception) -> dict:
    """Hata veren parça/senaryo: tür, mesaj ve pcbai içindeki son konum."""
    import os
    import traceback
    yer = [f"{os.path.basename(f.filename)}:{f.lineno} {f.name}"
           for f in traceback.extract_tb(e.__traceback__) if "pcbai" in f.filename][-3:]
    return {"refdes": refdes, "nerede": nerede, "hata": f"{type(e).__name__}: {e}"[:300], "konum": yer}


def analyze_faults(board: Board) -> dict:
    """Kritik parçaların bütün arıza modları → ``board.analysis['fault_analysis']``."""
    ctx = baglam(board)
    parcalar, sayac, atlanan = [], {}, 0
    etkisiz, hatalar = [], []

    def dene(comp, mod, deger=None):
        """Tek senaryo; hata verirse kaydedilir, analiz sürer (bir parçanın
        beklenmedik verisi bütün debug JSON'u düşürmesin)."""
        try:
            return _Deneme(ctx, comp, mod, deger).calistir() if deger is not None else \
                _Deneme(ctx, comp, mod).calistir()
        except Exception as e:  # noqa: BLE001
            hatalar.append(_hata_kaydi(comp.refdes, mod if deger is None else f"deger={deger}", e))
            return None

    for refdes in sorted(board.components):
        comp = board.components[refdes]
        # her malzeme denenir (kritik olmayanlar dahil); arızası hiçbir etki
        # üretmeyen parça ayrıca listelenir — "kaçırılan" parça kalmasın
        try:
            if _parca_turu(comp) is None and not ctx.ic_mi.get(refdes):
                continue
            mlist = modlar(comp)
            dlist = _deger_senaryolari(ctx, comp)
        except Exception as e:  # noqa: BLE001
            hatalar.append(_hata_kaydi(refdes, "mod listesi", e))
            continue
        sonuc = []
        for mod in mlist:
            r = dene(comp, mod)
            if r and r["etkiler"]:
                sonuc.append(r)
                sayac[r["onem"]] = sayac.get(r["onem"], 0) + 1
        for deger in dlist:
            r = dene(comp, "deger", deger)
            if r and any(e["tur"] in _SAYISAL_TURLER for e in r["etkiler"]):
                sonuc.append(r)
                sayac[r["onem"]] = sayac.get(r["onem"], 0) + 1
        if not sonuc:
            if mlist:
                try:
                    tb = [t["kural"] for t in ctx.tasarim_parca(refdes)]
                except Exception:  # noqa: BLE001
                    tb = []
                etkisiz.append({"refdes": refdes, "type": comp.type, "value": comp.value,
                                "neden": ("arızası devrenin DC çalışmasını ve kurallarla "
                                          "bilinen işlevini değiştirmiyor"
                                          + (f" — parça zaten işlevsiz (tasarım bulgusu: "
                                             f"{', '.join(tb)})" if tb else
                                             " (yalnız AC/EMI ya da yerleşime bağlı etkisi "
                                             "olabilir)"))})
            continue
        try:
            cikarim = _parca_cikarimi(ctx, comp, sonuc)
        except Exception as e:  # noqa: BLE001
            hatalar.append(_hata_kaydi(refdes, "parça çıkarımı", e))
            cikarim = {}
        parcalar.append({"refdes": refdes, "type": comp.type, "value": comp.value,
                        "part_number": comp.manufacturer_pn or comp.part_number,
                        "populated": comp.populated,
                        **cikarim,
                        "modlar": sonuc})
    if _AZAMI_PARCA is not None and len(parcalar) > _AZAMI_PARCA:
        # boyut sınırı: en ÖNEMLİ sonuçlar kalır (refdes sırası değil)
        def anahtar(x):
            return (min(ONEM_SIRA.get(m["onem"], 9) for m in x["modlar"]), x["refdes"])
        secilen = sorted(parcalar, key=anahtar)[:_AZAMI_PARCA]
        atlanan = len(parcalar) - len(secilen)
        sec = {x["refdes"] for x in secilen}
        parcalar = [x for x in parcalar if x["refdes"] in sec]
    def guvenli(fn, ad, bos):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            hatalar.append(_hata_kaydi("*", ad, e))
            return bos
    tasarim = guvenli(ctx.tasarim, "tasarım bulguları", [])
    result = {
        "surum": SURUM,
        "method": "arıza enjeksiyonu: yerel DC yeniden çözüm + geri besleme oranı + "
                  "güç ağacı yayılımı + pin rolü/desen kuralları",
        "assumptions": ASSUMPTIONS,
        "yarim_kopruler": ctx.yarim_kopruler,
        "tasarim_bulgulari": tasarim,
        "components": parcalar,
        "etkisiz_parcalar": etkisiz,
        "net_cikarimlari": guvenli(lambda: _net_cikarimlari(ctx), "net çıkarımları", {}),
        # analiz sırasında hata veren parça/senaryolar (atlandı, geri kalanı üretildi)
        "hatalar": hatalar,
        "summary": {"parca": len(parcalar), "onem": sayac, "kirpilan": atlanan,
                    "hata": len(hatalar),
                    "tasarim_bulgusu": len(tasarim),
                    "senaryo": sum(len(x["modlar"]) for x in parcalar),
                    "tur": _tur_sayaci(board, parcalar)},
        "aciklama": ("components[]: parça başına çıkarım — gorev (devredeki işlevi), "
                     "baglantilar (netler, bağlı entegre pinleri ve rolleri, rail’ler), "
                     "kritiklik, etki_alani (arızasında etkilenebilecek rail’ler/sinyaller/"
                     "entegreler/işlevler), entegrelerde besleme ve kritik_harici_elemanlar; "
                     "modlar[]: arıza modu başına sonuç (onem, ozet, etkiler[kaynak, guven, "
                     "netler, parcalar], test). net_cikarimlari: rail’ler (üreten, tüketiciler, "
                     "tolerans zarfı, kayıp/kısa devre etkisi) ve entegre sinyal hatları "
                     "(süren, okuyan, arayüz, çekme, toprağa kısa etkisi)."),
    }
    board.analysis["fault_analysis"] = result
    return result


# ------------------------------------------------------------- çıkarım kayıtları
def _pin_etiketi(ctx: Baglam, c: Component, p) -> str:
    rol = ctx.rol(c, p)
    return (f"{c.refdes}.{p.name or p.pin}"
            + (f" ({ROL_ETIKET.get(rol, rol)})" if rol and rol not in ("ground",) else ""))


def _gorev(ctx: Baglam, comp: Component) -> list[str]:
    """Parçanın devredeki işlevi: topoloji/op-amp/transistör analizinin rolü,
    entegrede kayıt tanımı ve güç/sürme ilişkileri, pasifte bağlı pin rolleri."""
    from .topology import is_generic_role
    out: list[str] = []
    if comp.role and not is_generic_role(comp.role):
        out.append(comp.role)
    if ctx.ic_mi.get(comp.refdes) and _parca_turu(comp) is None:
        out.append(ctx.tanim(comp.refdes))
        for r in ctx.regulators:
            if r.get("refdes") == comp.refdes and (r.get("inputs") or r.get("outputs")):
                out.append(f"güç dönüştürme: {', '.join(r.get('inputs') or ['?'])} → "
                           f"{', '.join(r.get('outputs') or ['?'])}")
        fetler = sorted({c.refdes for p in comp.pins if p.net and
                         ctx.rol(comp, p) in ("gate_high", "gate_low", "gate")
                         for n in [p.net] + [m for r, _q in ctx.on_net.get(p.net, [])
                                             if r.type == "Resistor" for m in _nets(r)]
                         for c, _q in ctx.on_net.get(n, []) if c.type == "Transistor"
                         and (_fet_uclari(c) or {}).get("ctrl") == n})
        if fetler:
            out.append(f"MOSFET sürücü: {', '.join(fetler)}")
        hatlar = sorted({ctx.arayuz(p.net) for p in comp.pins if p.net and ctx.arayuz(p.net)})
        if hatlar:
            out.append(f"haberleşme: {', '.join(hatlar)}")
        return out
    yk = next((y for y in ctx.yarim_kopruler if comp.refdes in (y["ust"], y["alt"])), None)
    if yk:
        out.append(f"yarım köprü {'üst' if yk['ust'] == comp.refdes else 'alt'} anahtarı "
                   f"(faz {yk['faz']}, besleme {yk['besleme']})")
    roller = sorted({_pin_etiketi(ctx, c, p) for n in _nets(comp) if n not in ctx.ground
                     and not (n in ctx.fixed and comp.type == "Capacitor")
                     for c, p in ctx.ic_pinleri(n) if ctx.rol(c, p) not in (None, "ground",
                                                                           "supply")})
    if roller:
        out.append("bağlı entegre pinleri: " + ", ".join(roller))
    if comp.type == "Capacitor" and any(n in ctx.ground for n in _nets(comp)):
        ray = [n for n in _nets(comp) if n in ctx.fixed and n not in ctx.ground]
        if ray:
            out.append(f"{ray[0]} dekuplaj/depolama kondansatörü")
    if any(e.get("via") == comp.refdes for e in ctx.pt_edges):
        out.append("güç yolunda seri eleman")
    return out


def _parca_cikarimi(ctx: Baglam, comp: Component, sonuc: list[dict]) -> dict:
    nets = _nets(comp)
    raylar = [n for n in nets if (n in ctx.fixed or n in ctx.power) and n not in ctx.ground]
    # raylardaki onlarca besleme pini bağlantı bilgisi değildir: yalnız sinyal netleri
    pinler = sorted({_pin_etiketi(ctx, c, p) for n in nets if n not in ctx.ground
                     and n not in ctx.fixed and n not in ctx.power
                     for c, p in ctx.ic_pinleri(n) if c.refdes != comp.refdes})
    alan_ray, alan_sinyal, alan_ic, alan_diger = set(), set(), set(), set()
    for m in sonuc:
        for e in m["etkiler"]:
            for n in e.get("netler") or []:
                if not n:
                    continue
                (alan_ray if (n in ctx.fixed or n in ctx.power) and n not in ctx.ground
                 else alan_sinyal).add(n)
            for r in e.get("parcalar") or []:
                if r and r != comp.refdes:
                    (alan_ic if ctx.ic_mi.get(r) else alan_diger).add(r)
    out = {
        "gorev": _gorev(ctx, comp),
        "baglantilar": {"netler": nets, "entegre_pinleri": pinler, "raylar": raylar},
        "kritiklik": min((m["onem"] for m in sonuc), key=lambda x: ONEM_SIRA.get(x, 9)),
        "etki_alani": {"raylar": sorted(alan_ray), "sinyaller": sorted(alan_sinyal),
                       "entegreler": sorted(alan_ic),
                       "islevler": [ctx.tanim(r) for r in sorted(alan_ic)],
                       "diger_parcalar": sorted(alan_diger)},
    }
    if ctx.ic_mi.get(comp.refdes) and _parca_turu(comp) is None:
        from .kontrol import gerilim_araligi
        bes = []
        for p in comp.pins:
            if p.net and ctx.rol(comp, p) in ("supply",) and not p.net in ctx.ground:
                vmin, vmax, vabs = gerilim_araligi(p.electrical)
                bes.append({"pin": f"{p.pin} {p.name or ''}".strip(), "net": p.net,
                            "gerilim": ctx.fixed.get(p.net),
                            **({"aralik": [vmin, vmax]} if vmin is not None else {}),
                            **({"mutlak_maks": vabs} if vabs is not None else {})})
        harici = []
        for p in comp.pins:
            rol = ctx.rol(comp, p)
            if not p.net or p.net in ctx.ground or rol in (None, "ground", "supply"):
                continue
            el = sorted({c.refdes for c, _q in ctx.on_net.get(p.net, [])
                         if _parca_turu(c) in ("R", "C", "D", "L", "Y") and c.refdes != comp.refdes})
            if el and (p.net not in ctx.fixed or rol in ("internal_ldo", "reference")):
                harici.append({"pin": f"{p.pin} {p.name or ''}".strip(),
                               "rol": ROL_ETIKET.get(rol, rol), "net": p.net,
                               "elemanlar": el})
        out["besleme"] = bes
        out["kritik_harici_elemanlar"] = harici
    return out


def _net_cikarimlari(ctx: Baglam) -> dict:
    """Rail’ler ve entegre sinyal hatları için çıkarımlar."""
    from .kontrol import gerilim_araligi
    from .topology import parse_c
    raylar, sinyaller = {}, {}
    for n in sorted((set(ctx.fixed) | ctx.power) - ctx.ground):
        tuketici = ctx.beslenenler(n)
        if not tuketici and not ctx.rails.get(n):
            continue
        ray = ctx.rails.get(n) or {}
        caps = [c for c, _p in ctx.on_net.get(n, []) if c.type == "Capacitor" and
                c.populated and set(_nets(c)) & ctx.ground]
        lo, hi, kaynak_lo, kaynak_hi = None, None, None, None
        for c, p in ctx.ic_pinleri(n):
            if ctx.rol(c, p) not in ("supply",):
                continue
            vmin, vmax, _v = gerilim_araligi(p.electrical)
            if vmin is not None and (lo is None or vmin > lo):
                lo, kaynak_lo = vmin, f"{c.refdes}.{p.name or p.pin}"
            if vmax is not None and (hi is None or vmax < hi):
                hi, kaynak_hi = vmax, f"{c.refdes}.{p.name or p.pin}"
        d = _Deneme(ctx, None, "acik")
        d._ray_kaybi([n], neden="rail kaybı")
        zincir = sorted(set(d.kayip_raylar) - {n})
        kayip = sorted({r for e in d.etkiler if e.tur == "beslemesiz" for r in e.parcalar})
        uretici = list(ray.get("produced_by") or []) + list(ray.get("sources") or [])
        raylar[n] = {
            "gerilim": ctx.fixed.get(n) if n in ctx.fixed else ray.get("voltage"),
            "ureten": uretici,
            "tuketiciler": [ctx.tanim(r) for r in tuketici],
            "dekuplaj": {"adet": len(caps),
                         "toplam_uF": round(sum(parse_c(c.value) or 0 for c in caps) * 1e6, 4)},
            **({"tolerans": {"en_az": lo, "en_az_kaynak": kaynak_lo,
                             "en_cok": hi, "en_cok_kaynak": kaynak_hi,
                             **({"celiski": True} if lo is not None and hi is not None
                                and lo > hi else {})}} if lo is not None or hi is not None else {}),
            "kayip_etkisi": {"zincirleme_raylar": zincir, "beslemesiz_entegreler": kayip},
            "topraga_kisa_etkisi": (f"{n} çöker; " + ctx.akim_siniri(n)["metin"]
                                    + "; kayıp etkisindeki rail’ler ve entegreler etkilenir"),
        }
    for n, liste in sorted(ctx._ic_on_net.items()):
        if n in ctx.fixed or n in ctx.ground or n in ctx.power:
            continue
        ic_ler = {c.refdes for c, _p in liste}
        roller = [ctx.rol(c, p) for c, p in liste]
        if len(ic_ler) < 2 and not any(r not in (None,) for r in roller):
            continue
        surucu = [f"{c.refdes}.{p.name or p.pin}" for c, p in liste if _cikis_mi(ctx, c, p)]
        okuyan = [f"{c.refdes}.{p.name or p.pin}" for c, p in liste
                  if f"{c.refdes}.{p.name or p.pin}" not in surucu]
        cekme = sorted({f"{c.refdes} → {m}" for c, _p in ctx.on_net.get(n, [])
                        if c.type == "Resistor" for m in _nets(c) if m != n and m in ctx.fixed})
        arayuz = ctx.arayuz(n)
        kisa = ("hat 0 V'a kilitlenir"
                + (f"; {arayuz} haberleşmesi durur" if arayuz else "")
                + (f"; süren çıkış ({', '.join(surucu)}) yüksekken aşırı akım" if surucu else "")
                + ("; " + ", ".join(sorted({f"{c.refdes} {ROL_ETIKET.get(ctx.rol(c, p))}"
                                           for c, p in liste if ctx.rol(c, p) in
                                           ("enable", "uvlo", "reset")})) + " etkin değil/resette"
                   if any(ctx.rol(c, p) in ("enable", "uvlo", "reset") for c, p in liste) else ""))
        sinyaller[n] = {
            "surucu": surucu, "okuyanlar": okuyan,
            **({"arayuz": arayuz} if arayuz else {}),
            **({"cekme": cekme} if cekme else {}),
            **({"dc_gerilim": round(ctx.base_v[n], 4)} if ctx.base_v.get(n) is not None else {}),
            "pin_rolleri": sorted({ROL_ETIKET.get(r, r) for r in roller if r}),
            "topraga_kisa_etkisi": kisa,
        }
    return {"raylar": raylar, "sinyaller": sinyaller}


def _tur_sayaci(board: Board, parcalar: list) -> dict:
    out: dict[str, int] = {}
    for x in parcalar:
        t = x.get("type") or "?"
        out[t] = out.get(t, 0) + 1
    return dict(sorted(out.items()))


# ------------------------------------------------------------- cevap metni
_ONEM_ETIKET = {"kritik": "KRİTİK", "yüksek": "YÜKSEK", "orta": "ORTA",
                "düşük": "DÜŞÜK", "yok": "ETKİ YOK"}
_KAYNAK_ETIKET = {"hesap": "hesap", "regülatör": "regülatör hesabı",
                  "güç-ağacı": "güç ağacı", "kural": "devre kuralı",
                  "datasheet": "veri sayfası"}


def cevap_metni(board: Board, sonuc: dict) -> str:
    """ne_olur() sonucunu okunur, kanıtlı Türkçe cevaba çevirir."""
    if sonuc.get("hata"):
        return sonuc["hata"]
    comp = board.components.get(sonuc["refdes"])
    bas = _etiket(comp) if comp else sonuc["refdes"]
    satir = [f"{bas} — {sonuc['etiket']}  [önem: {_ONEM_ETIKET.get(sonuc['onem'], sonuc['onem'])}]"]
    if not sonuc["etkiler"]:
        satir.append(sonuc["ozet"])
    for e in sonuc["etkiler"]:
        ek = " (dinamik etki)" if e.get("dinamik") else ""
        satir.append(f"• {e['metin']}  ⟨{_KAYNAK_ETIKET.get(e['kaynak'], e['kaynak'])}, "
                     f"güven {e['guven']}{ek}⟩")
    for t in sonuc.get("tasarim") or []:
        if t not in sonuc["ozet"]:
            satir.append(f"Tasarım bulgusu: {t}")
    satir.append("Test ile yakalama: " + " · ".join(sonuc["test"]["yollar"]))
    for n in sonuc.get("notlar") or []:
        satir.append(f"Not: {n}")
    return "\n".join(satir)


# ------------------------------------------------------------- soru çözümleme
_SORU_KISA = re.compile(r"k[ıi]sa\s*devre|short|\bk[ıi]sa\b(?=\s+(?:olursa|kal\w*|olur|"
                        r"yaparsa|gelirse|ise))", re.I)
_SORU_ACIK = re.compile(r"diz[iı]lmez|tak[iı]lmaz|s[öo]k[üu]l|yoksa|olmazsa|eksik|"
                        r"a[çc][ıi]k\s*devre|kopuk|kopar|a[çc][ıi]k\s*kal|open", re.I)
# birimli değer: 20kohm, 2mohm, 4k7, 10R, 1.5 kΩ (refdes rakamları alınmaz)
_SORU_DEGER = re.compile(r"(?<![A-Za-z\d])(\d+(?:[.,]\d+)?\s*(?:[mkKMG]?\s*(?:ohms?|Ω)|"
                         r"[kKMG](?:\d+)?|R\d*|m))(?![A-Za-z\d])")


_SORU_C = re.compile(r"(?<![A-Za-z\d])(\d+(?:[.,]\d+)?\s*[pnuµμ]F?|\d+[pnuµμ]\d+)"
                     r"(?![A-Za-z\d])")


def _soru_pini(q: str, comp: Component, ref: str) -> str | None:
    """Sorudaki entegre pini: "U0101.5", "pin 5", "5. pini", "PB7 pini",
    "14 numaralı bacağı". Kartta o pin yoksa None."""
    kuyruk = q[q.upper().find(ref) + len(ref):] if ref in q.upper() else q
    adaylar = []
    m = re.match(r"\s*[.:]\s*([A-Za-z0-9_/+\-#]+)", kuyruk)
    if m:
        adaylar.append(m.group(1))
    adaylar += re.findall(r"\bpin\s*(?:no\s*)?[#:]?\s*([A-Za-z0-9_/+\-#]+)", kuyruk, re.I)
    adaylar += re.findall(r"([A-Za-z0-9_/+\-#]+?)\s*(?:'?\s*(?:n[cç][ıiuü]|nolu|no'?lu|"
                          r"numaral[ıi]|\.)\s*)?\s*(?:pin|bacak|bacağ|ucu)", kuyruk, re.I)
    for a in adaylar:
        a = a.strip(".'")
        if not a or a.lower() in ("in", "nin", "nın", "un", "ün", "pin"):
            continue
        p = _pin_bul(comp, a)
        if p is not None:
            return p.name if p.name and not a.isdigit() else str(p.pin)
    return None


def soru_coz(soru: str, board: Board) -> tuple[str, str, str | None] | None:
    """'C0901 dizilmezse ne olur' → (refdes, mod, değer) ya da None."""
    q = soru.strip()
    if not re.search(r"ne\s+olur|etki|ne\s+de[ğg]i[şs]ir|sonu[çc]|what\s+happens", q, re.I):
        return None
    # arıza ifadesi şart: "R5 gerilimi ne olur?" bir ölçüm sorusudur
    if not re.search(r"diz[iı]l|tak[iı]l|s[öo]k[üu]l|yoksa|olmazsa|eksik|a[çc][ıi]k|"
                     r"k[ıi]sa|yan(?:ar|ık|ik)|kopar|kopuk|yerine|de[ğg]er|bozul|lehim|"
                     r"[çc]al[ıi][şs]maz|patlar|topra[ğg]a|"
                     r"ar[ıi]za|short|open|fail|missing", q, re.I):
        return None
    refs = [t.upper() for t in re.findall(r"\b([A-Za-z]{1,4}\d{1,5}[A-Za-z]?)\b", q)
            if t.upper() in board.components]
    if not refs:
        return None
    ref = refs[0]
    comp = board.components[ref]
    ql = q.lower()
    if is_ic(comp) and _parca_turu(comp) is None:
        pin = _soru_pini(q, comp, ref)
        if pin is not None:
            if _SORU_KISA.search(q) or re.search(r"topra[ğg]a|\bgnd", ql):
                return ref, "pin_kisa", pin
            return ref, "pin_acik", pin
        return ref, "acik", None
    if comp.type == "Transistor":
        G = r"(?:gate\w*|g|baz\w*|base|b)"
        D = r"(?:drain\w*|dren\w*|d|kollekt[öo]r\w*|collector\w*|c)"
        S = r"(?:source\w*|sors\w*|kaynak\w*|s|emit[eö]r\w*|emitter\w*|e)"
        ara = r"\s*(?:[-–/]|\s|ile|ve|and|arası|bacakları)\s*"

        def cift(a, b):
            return re.search(rf"\b{a}\b{ara}(?:ile\s+)?{b}\b|\b{b}\b{ara}(?:ile\s+)?{a}\b", ql)
        kisa = _SORU_KISA.search(q)
        if kisa and cift(G, D):
            return ref, "gd_kisa", None
        if kisa and cift(G, S):
            return ref, "gs_kisa", None
        if kisa:
            return ref, "ds_kisa", None
        if re.search(r"\b(?:gate|baz|base)\b[^.?]{0,30}(?:a[çc][ıi]k|kopuk|kopar|lehim|"
                     r"ba[ğg]lanmaz|temas)", ql) and not cift(D, S):
            return ref, "g_acik", None
        return ref, "ds_acik", None
    if comp.type == "Capacitor" and re.search(r"diz[iı]lirse|yerine|de[ğg]er|olursa", ql):
        from .topology import parse_c
        c0 = parse_c(comp.value)
        adaylar = [t.replace(" ", "") for t in _SORU_C.findall(q)]
        yeni = [t for t in adaylar if parse_c(t) and not (
            c0 and abs(parse_c(t) - c0) <= 1e-6 * c0)]
        if yeni:
            return ref, "deger", yeni[-1]
    if comp.type == "Resistor" and re.search(r"diz[iı]lirse|yerine|de[ğg]er", ql):
        r0 = r_deger(comp.value)
        adaylar = [t.replace(" ", "") for t in _SORU_DEGER.findall(q)]
        yeni = [t for t in adaylar
                if r_deger(t) is not None and not (r0 and abs(r_deger(t) - r0) <= 1e-9
                                                   + 1e-6 * r0)]
        if yeni:
            return ref, "deger", yeni[-1]
    if _SORU_KISA.search(q):
        return ref, "kisa", None
    return ref, "acik", None
