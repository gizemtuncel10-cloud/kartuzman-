"""Tasarım doğrulama — şematiği veri sayfalarına göre denetler.

Arıza analizi "bir şey bozulursa ne olur?" sorusunu yanıtlar. Bu modül ise
"tasarım doğru mu?" sorusunu yanıtlar: her entegre pininin bağlantısını o
parçanın KENDİ veri sayfası (IC veritabanı kaydı: pin ``baglanti`` /
``gorev`` / ``elektriksel`` metinleri) ile karşılaştırır ve kartın genel
tasarım kurallarını uygular.

Pin denetimi (``pin_denetimi``) şu gereksinimleri metinden okur:

* **İki uç arasında eleman**: "RPWRGD ≥ 10 kΩ, PWRGD–VCC",
  "CCOMP ve RCCOMP: COMP–GND", "CP1–CP2 arasına 22 nF". Uçlar aynı
  entegrenin pinleri, toprak ya da besleme olabilir; eleman türü (R/C) ve
  değer sınırı (≥, ≤, aralık, önerilen) metinden alınır.
* **Toprağa kondansatör**: "pin dibine 100 nF seramik kondansatör",
  "en az 10 µF çıkış kondansatörü gerekir".
* **Pull-up / pull-down**: "10 kΩ – 1 MΩ pull-up direnci bağlanmalıdır",
  "harici pull-up direnci ile bağlanır (5 kΩ önerir)".
* **Bölücü orta noktası**: "gerilim bölücü dirençlerin orta noktasına".
* **Bağlanmamalı**: "do not connect", "bağlanmamalı".
* **Toprak ve besleme pinleri**: GND pini toprakta, besleme pini bir rail’de mı.
* **Boş giriş**: bağlantısız giriş pini, veri sayfası boş bırakmaya izin
  vermiyorsa.

Kart geneli denetimler:

* **Açık-drenaj çıkış** pull-up'sız mı (metinde kural yoksa da).
* **Seviye uyumu**: farklı gerilimle beslenen iki entegreyi bağlayan
  sinyal; alıcının mutlak maksimumu/"5 V toleranslı" bilgisi denetlenir.
* **Kondansatör gerilim değeri**: değer/açıklamadaki "16V" ile kondansatörün
  gördüğü en yüksek gerilim.

* **Dekuplaj, PIN başına**: rail’deki her dekuplaj kondansatörü TEK bir
  entegreye atanır (bloklama üyeliği → refdes numara grubu → rail’de tek
  entegre); bir kondansatör birden çok entegrenin gereksinimini karşılamaz
  (``dekuplaj``).
* **Netlistte olmayan pinler**: IC veritabanı pin listesinde olup netlistte
  geçmeyen pinler (``signal_review.netlistte_olmayan_pinler``) entegre başına
  tek bulguya çevrilir (TD.EKSIK_PIN).
* **Zamanlama**: veri sayfası formülü/boşta durumu olan zamanlama pinleri
  (TPS3808 CT gibi) için nominal süre hesaplanır (``zamanlama``).
* **MOSFET sürme**: sürme gerilimi ↔ VGS(th) / RDS(on) koşulu, ID(maks)
  (``transistor_surme``); parça kaydı aile eşleşmesiyle de bulunabilir.

Ayrıca ERC-lite, elektriksel analiz ve arıza analizinin datasheet tasarım
bulguları aynı listede toplanır (``bulgular``): tasarım hatalarının tek yeri.
Aynı KÖK NEDENİ anlatan bulgular (aynı sinyal netinde aynı parça; aynı
rail’de "dekuplaj yok" + pinin istediği C) tek bulguda birleşir; öbür
denetimler ``ilgili`` altında kural kimliğiyle bir kez durur.

İlke: metinde açıkça yazmayan gereksinim üretilmez. Uç çözülemezse (ör.
"süzülmüş PH çıkışı") gereksinim "doğrulanamadı" olarak kalır, uydurulmaz.
Yakınlık (pin dibine) ve iz uzunluğu şematikten denetlenemez.
"""
from __future__ import annotations

import re

from .circuits import annotate_net_classes
from .classify import ic_db_key, is_ic
from .model import Board, Component, Pin
from .topology import parse_c, parse_r

HATA, UYARI, BILGI = "hata", "uyarı", "bilgi"
UYGUN, UYUMSUZ, BELIRSIZ = "uygun", "uyumsuz", "doğrulanamadı"

KURALLAR = {
    "TD.ELEMAN": "Veri sayfasının istediği eleman (iki uç arasında)",
    "TD.TOPRAK_C": "Veri sayfasının istediği toprağa kondansatör",
    "TD.PULLUP": "Veri sayfasının istediği pull-up / pull-down",
    "TD.BOLUCU": "Veri sayfasına göre pin bölücü orta noktasına bağlı olmalı",
    "TD.BAGLANMAMALI": "Veri sayfasına göre bağlanmaması gereken pin",
    "TD.TOPRAK_PINI": "Toprak pini toprağa bağlı olmalı",
    "TD.BESLEME_PINI": "Besleme pini bir rail’e bağlı olmalı",
    "TD.BOS_GIRIS": "Bağlantısız giriş pini",
    "TD.ACIK_DRENAJ": "Açık-drenaj çıkışta pull-up",
    "TD.SEVIYE": "Farklı beslemeli entegreler arasında sinyal seviyesi",
    "TD.C_GERILIM": "Kondansatör gerilim değeri",
    "TD.EKSIK_PIN": "Veritabanı pin listesinde olup netlistte olmayan pin",
    "TD.ZAMANLAMA": "Veri sayfası formülüyle hesaplanan zamanlama",
    "TD.MOSFET_SURME": "MOSFET sürme gerilimi ↔ VGS(th)/RDS(on) koşulu, akım sınırı",
}

ASSUMPTIONS = [
    "gereksinimler yalnız IC veritabanı kaydındaki pin metinlerinden okunur "
    "(veri sayfası); kaydı olmayan entegre denetlenmez, listede belirtilir",
    "eleman yakınlığı (pin dibine), iz uzunluğu ve kılıf şematikten denetlenemez",
    "rail’deki dekuplaj kondansatörü tek bir entegreye atanır: bloklama "
    "üyeliği, sonra refdes numara grubu (C3002 → U3001), rail’de tek entegre "
    "varsa o; atanamayan kondansatör hiçbir pine sayılmaz (fiziksel yakınlık "
    "şematikten bilinmez)",
    "seviye denetiminde entegrenin besleme gerilimi besleme pinlerindeki "
    "rail’lerden alınır; birden çok farklı gerilimli besleme varsa entegre atlanır",
]

# ---------------------------------------------------------------- metin
_C_DEGER = re.compile(r"(\d+(?:[.,]\d+)?)\s*(pF|nF|µF|μF|uF)\b")
_R_DEGER = re.compile(r"(\d+(?:[.,]\d+)?)\s*(k|K|M|m)?\s*(Ω|ohm|Ohm)")
_C_CARP = {"pf": 1e-12, "nf": 1e-9, "µf": 1e-6, "μf": 1e-6, "uf": 1e-6}
_R_CARP = {None: 1.0, "": 1.0, "k": 1e3, "K": 1e3, "M": 1e6, "m": 1e-3}
_MIN = re.compile(r"≥|>=|en\s+az|minimum|\bmin\.?\b|at\s+least", re.I)
_MAX = re.compile(r"≤|<=|en\s+fazla|maksimum|\bmaks\.?\b|\bmax\.?\b", re.I)
_ARALIK_AYRAC = re.compile(r"^\s*(?:–|-|ile|to|…|\.\.\.)\s*$")
_GEREKLI = re.compile(r"gerek|zorunlu|şart|must\b|required|bağlanmal[ıi]|"
                      r"yerleştirilmel[ıi]|en\s+az|minimum|\bmin\b", re.I)
_PULL = re.compile(r"pull[\s-]?(up|down)", re.I)
_DAHILI = re.compile(r"dahili|internal|iç\s+pull", re.I)
_BOS_IZIN = re.compile(r"boş(?:ta)?\s*\)?\s*b[ıi]rak[ıi]labilir|açık(?:ta)?\s*b[ıi]rak[ıi]labilir|"
                       r"floating|left\s+open|bağlantısız\s*\(?boşta\)?\s*b[ıi]rak|"
                       r"boşta\)?\s*b[ıi]rak[ıi]l|dahili\s+[\w\s()kΩ.]{0,30}pull|internal\s+pull|"
                       r"kullan[ıi]lm[ıi]yorsa\s+boş", re.I)
_BAGLAMA = re.compile(r"bağlanmamal[ıi]|bağlamay[ıi]n|do\s+not\s+connect|\bDNC\b|"
                      r"must\s+be\s+left\s+(?:open|floating)", re.I)
_BOLUCU = re.compile(r"bölücü\w*.{0,60}orta\s*nokta|divider.{0,40}(?:mid|center|tap)", re.I)
_TOPRAK_KELIME = re.compile(r"^(GND|AGND|DGND|PGND|SGND|VSS|VSSA|GROUND|TOPRAK\w*|EP|PAD|"
                            r"POWERPAD|THERMAL\w*|EPAD)$", re.I)
_RAY_KELIME = re.compile(r"^(VCC\w*|VDD\w*|V\+|VIO|VREG|VIN|BESLEME\w*|SUPPLY|VS|VBAT|3V3|5V)$",
                         re.I)
_TOPRAK_PIN = re.compile(r"^(GND|AGND|DGND|PGND|SGND|VSS|VSSA|VSSD|GND\d*|PAD|EP|EPAD|"
                         r"POWERPAD|THERMAL_?PAD)$", re.I)
_BESLEME_PIN = re.compile(r"^(VCC\w*|VDD\w*|V\+|VIN\d?|AVDD|DVDD|PVDD\d?|VS|VBAT|VIO|"
                          r"VDDIO|VDDA|VCCIO\w*|IN)$", re.I)
_CIFT = re.compile(r"([A-Za-z_/~+][\w/+]*)\s*[–—-]\s*([A-Za-z_/~+][\w/+]*)")
_TOLERANS = re.compile(r"5\s*V[\s-]*tolerant|5\s*V[\s-]*tolerans|\bFT\b|5\s*V\s*toleranslı",
                       re.I)
_V_DEGERI = re.compile(r"(?<![\d.])(\d+(?:[.,]\d+)?)\s*V(?:DC)?\b")
_ABS_MAKS = re.compile(r"(?:mutlak\s+maks\w*|absolute\s+max\w*|abs\.?\s*max)[^.;]{0,25}?"
                       r"(?:VDD|VCC|V\+|V\w{0,4})?\s*\+?\s*(\d+(?:[.,]\d+)?)\s*V", re.I)


def _cumleler(metin: str | None) -> list[str]:
    from .dsnot import _parcala
    return _parcala(metin or "")


def _degerler(cumle: str, tur: str) -> list[float]:
    out = []
    if tur == "C":
        for m in _C_DEGER.finditer(cumle):
            out.append(float(m.group(1).replace(",", ".")) * _C_CARP[m.group(2).lower()])
    else:
        for m in _R_DEGER.finditer(cumle):
            out.append(float(m.group(1).replace(",", ".")) * _R_CARP[m.group(2)])
    return out


def _sinir(cumle: str, tur: str) -> dict:
    """Değer sınırı: {"min", "max", "onerilen"} (yalnız yazanlar)."""
    rx = _C_DEGER if tur == "C" else _R_DEGER
    ms = list(rx.finditer(cumle))
    if not ms:
        return {}
    vals = _degerler(cumle, tur)
    if len(ms) >= 2 and _ARALIK_AYRAC.match(cumle[ms[0].end():ms[1].start()]):
        return {"min": vals[0], "max": vals[1]}
    once = cumle[max(0, ms[0].start() - 14):ms[0].start()]
    if _MIN.search(once):
        return {"min": vals[0]}
    if _MAX.search(once):
        return {"max": vals[0]}
    return {"onerilen": vals[0]}


def _fmt(v: float, tur: str) -> str:
    if tur == "C":
        for s, b in ((1e-6, "µF"), (1e-9, "nF"), (1e-12, "pF")):
            if v >= s * 0.999:
                return f"{v / s:g} {b}"
        return f"{v:g} F"
    for s, b in ((1e6, "MΩ"), (1e3, "kΩ"), (1.0, "Ω")):
        if v >= s * 0.999:
            return f"{v / s:g} {b}"
    return f"{v * 1e3:g} mΩ"


def _norm(ad: str | None) -> str:
    return re.sub(r"\s+", "", str(ad or "")).upper().lstrip("/~!").replace("#", "")


# ---------------------------------------------------------------- bağlam
class _Kart:
    def __init__(self, board: Board):
        self.board = board
        annotate_net_classes(board)
        self.ground = {n for n, net in board.nets.items() if net.net_class == "ground"}
        pt = board.analysis.get("power_tree") or {}
        self.rails = {r["net"]: r for r in pt.get("rails", [])}
        self.power = {n for n, net in board.nets.items() if net.net_class == "power"} | \
            set(self.rails)
        self.volt: dict[str, float] = {}
        for n, r in self.rails.items():
            if r.get("voltage") is not None:
                self.volt[n] = float(r["voltage"])
        for n, e in ((board.analysis.get("net_values") or {}).get("by_net") or {}).items():
            if isinstance(e, dict) and e.get("voltage") is not None and n not in self.volt:
                self.volt[n] = float(e["voltage"])
        for n in self.ground:
            self.volt[n] = 0.0
        self.iki_uclu: dict[str, list] = {}
        for c in board.components.values():
            if not c.populated:
                continue
            ns = c.connected_nets()
            if len(ns) == 2:
                for n in ns:
                    self.iki_uclu.setdefault(n, []).append(c)
        self._bilgi: dict[str, dict] = {}
        self._icdb = None
        from .ic_denetim import dekuplaj_atamasi
        self.dekuplaj, self.dek_serbest = dekuplaj_atamasi(self)

    def dugum(self, net: str | None) -> int:
        n = self.board.net(net) if net else None
        return n.node_count if n else 0

    def bilgi(self, comp: Component) -> dict:
        if comp.refdes in self._bilgi:
            return self._bilgi[comp.refdes]
        key = ic_db_key(comp, self.board.have_bom) or ""
        know = self.board.ic_knowledge.get(key) or {}
        if not know and key:
            if self._icdb is None:
                try:
                    from .knowledge.icdb import ICDatabase
                    self._icdb = ICDatabase()
                except Exception:  # noqa: BLE001
                    self._icdb = False
            rec = self._icdb.get(key) if self._icdb else None
            if rec and rec.get("matched_by") in ("birebir", "alias") and \
                    rec.get("source") != "llm":
                from .knowledge.icdb import ICDatabase
                know = ICDatabase.to_info(rec)
        self._bilgi[comp.refdes] = know
        return know

    def pin_kaydi(self, comp: Component, pin: Pin) -> dict:
        """Pinin veri sayfası metinleri alan alan (kart pini + IC kaydı)."""
        from .knowledge.pinspec import ad_anahtarlari
        out = {"baglanti": pin.connection, "gorev": pin.function,
               "elektriksel": pin.electrical, "tip": pin.pintype}
        ad = set(ad_anahtarlari(pin.name))
        for e in self.bilgi(comp).get("pinler") or []:
            if not isinstance(e, dict):
                continue
            if (ad and ad & set(ad_anahtarlari(e.get("ad")))) or \
                    (not ad and str(e.get("pin")) == str(pin.pin)):
                for k in ("baglanti", "gorev", "elektriksel", "tip"):
                    out[k] = out.get(k) or e.get(k)
                out["notlar"] = e.get("notlar")
                break
        return out

    def kayitli(self, comp: Component) -> bool:
        return bool(self.bilgi(comp).get("pinler")) or \
            any(p.connection for p in comp.pins)

    def elemanlar(self, a: str, b: str | set, turler: set[str], adim: int = 2) -> list[list]:
        """a netinden b'ye (net ya da net kümesi) en çok ``adim`` iki uçlu,
        ``turler`` tipinde elemanla giden yollar (eleman listeleri)."""
        hedef = b if isinstance(b, set) else {b}
        yollar, sinir = [], [(a, [])]
        for _ in range(adim):
            yeni = []
            for net, yol in sinir:
                for c in self.iki_uclu.get(net, []):
                    if c.type not in turler or c in yol:
                        continue
                    ns = c.connected_nets()
                    diger = ns[0] if ns[1] == net else ns[1]
                    if diger in hedef:
                        yollar.append(yol + [c])
                    elif diger not in self.ground and diger not in self.power:
                        yeni.append((diger, yol + [c]))
            sinir = yeni
        return yollar


_TIP_ADI = {"Resistor": "R", "Capacitor": "C"}


def _eleman_metni(c: Component) -> str:
    return f"{c.refdes} ({c.value})" if c.value else c.refdes


def _deger(c: Component) -> float | None:
    return parse_r(c.value) if c.type == "Resistor" else parse_c(c.value)


# ---------------------------------------------------------------- pin kuralları
def _uc_coz(k: _Kart, comp: Component, ad: str, pin_ad: str):
    """Metindeki uç adını çöz → ("pin", net) / ("toprak", set) / ("rail", set) / None."""
    a = _norm(ad)
    if a == _norm(pin_ad):
        return "bu", None
    if _TOPRAK_KELIME.match(a):
        return "toprak", set(k.ground)
    for p in comp.pins:
        if _norm(p.name) == a and p.net:
            return "pin", p.net
    if _RAY_KELIME.match(a):
        return "ray", set(k.power) - set(k.ground)
    return None


def _denetle_pin(k: _Kart, comp: Component, pin: Pin, kayit: dict) -> list[dict]:
    out: list[dict] = []
    ad = pin.name or pin.pin
    net = pin.net
    bag = kayit.get("baglanti") or ""
    tum = " ".join(str(x) for x in (bag, kayit.get("gorev"), kayit.get("elektriksel"),
                                    kayit.get("notlar")) if x)
    tip = (kayit.get("tip") or pin.pintype or "").lower()
    bagli = bool(net) and k.dugum(net) >= 2

    def ekle(kural, sonuc, beklenen, bulunan, kanit, seviye=None):
        out.append({"refdes": comp.refdes, "pin": str(pin.pin), "ad": pin.name, "net": net,
                    "kural": kural, "sonuc": sonuc, "beklenen": beklenen,
                    "bulunan": bulunan, "kanit": kanit,
                    "seviye": seviye or (BILGI if sonuc != UYUMSUZ else UYARI)})

    # --- toprak / besleme pinleri (ada göre)
    if _TOPRAK_PIN.match(_norm(pin.name)):
        if net in k.ground:
            ekle("TD.TOPRAK_PINI", UYGUN, "toprağa bağlı", net, "pin adı")
        else:
            ekle("TD.TOPRAK_PINI", UYUMSUZ, "toprağa bağlı",
                 net or "bağlantısız", "pin adı", HATA)
        return out
    if tip == "power_in" or (_BESLEME_PIN.match(_norm(pin.name)) and tip != "power_out"):
        if not bagli:
            ekle("TD.BESLEME_PINI", UYUMSUZ, "bir besleme rail’ine bağlı",
                 net or "bağlantısız", "pin tipi/adı", HATA)
        elif net in k.power:
            ekle("TD.BESLEME_PINI", UYGUN, "bir besleme rail’ine bağlı",
                 net + (f" ({k.volt[net]:g} V)" if net in k.volt else ""), "pin tipi/adı")

    goruldu: set[tuple] = set()
    for cumle in _cumleler(bag):
        # --- iki uç arasında eleman: "RPWRGD ≥ 10 kΩ, PWRGD–VCC"
        for m in _CIFT.finditer(cumle):
            u1, u2 = m.group(1), m.group(2)
            c1, c2 = _uc_coz(k, comp, u1, ad), _uc_coz(k, comp, u2, ad)
            if not c1 or not c2:
                continue
            if c1[0] != "bu" and c2[0] != "bu":
                # ikisi de başka pin: "CP1–CP2" CP1'in metninde değilse bu
                # pinin değil, yine de çiftin bir ucu bu pin olabilir
                continue
            diger = c2 if c1[0] == "bu" else c1
            if diger[0] == "bu" or not net:
                continue
            turler = _turler(cumle, (_norm(u1), _norm(u2)))
            if not turler:
                continue
            anahtar = ("eleman", frozenset(turler), str(diger[1]))
            if anahtar in goruldu:
                continue
            goruldu.add(anahtar)
            hedef = diger[1]
            ad2 = u2 if c1[0] == "bu" else u1
            yollar = k.elemanlar(net, hedef, turler, adim=2 if len(turler) > 1 else 1)
            tur_txt = "/".join(sorted(_TIP_ADI[t] for t in turler))
            beklenen = f"{ad}–{ad2} arasında {tur_txt}"
            t1 = ("C" if "Capacitor" in turler else "R") if len(turler) == 1 else None
            sn = _sinir(cumle, t1) if t1 else {}
            if sn:
                beklenen += " " + _sinir_metni(sn, t1)
            if not yollar:
                ekle("TD.ELEMAN", UYUMSUZ, beklenen, "bağlı eleman yok", cumle,
                     HATA if _GEREKLI.search(cumle) else UYARI)
                continue
            bulunan = ", ".join(" + ".join(_eleman_metni(c) for c in y) for y in yollar)
            sonuc, seviye = UYGUN, None
            if t1 and sn:
                vals = [_deger(y[0]) for y in yollar if len(y) == 1 and _deger(y[0])]
                if vals:
                    v = sum(vals) if t1 == "C" else min(vals)
                    sonuc, seviye = _sinir_sonucu(v, sn, t1)
            ekle("TD.ELEMAN", sonuc, beklenen, bulunan, cumle, seviye)

        # --- pull-up / pull-down gerekiyor
        mp = _PULL.search(cumle)
        if mp and not _DAHILI.search(cumle[max(0, mp.start() - 25):mp.start()]) and \
                re.search(r"gerek|bağlan|required|must|harici|external|ile\s", cumle, re.I):
            yon = mp.group(1).lower()
            if ("pull", yon) not in goruldu and ("eleman", frozenset({"Resistor"}),
                                                 str(set(k.power) - set(k.ground))) not in goruldu:
                goruldu.add(("pull", yon))
                hedef = set(k.ground) if yon == "down" else set(k.power) - set(k.ground)
                beklenen = f"pull-{yon} direnci"
                if not bagli:
                    ekle("TD.PULLUP", BELIRSIZ, beklenen, "pin bağlantısız", cumle)
                else:
                    yollar = k.elemanlar(net, hedef, {"Resistor"}, adim=1)
                    if not yollar:
                        ekle("TD.PULLUP", UYUMSUZ, beklenen, f"{net} netinde yok", cumle,
                             HATA if _GEREKLI.search(cumle) else UYARI)
                    else:
                        sn = _sinir(cumle, "R")
                        r = yollar[0][0]
                        hedef_net = [n for n in r.connected_nets() if n != net][0]
                        bulunan = f"{_eleman_metni(r)} → {hedef_net}"
                        sonuc, seviye = UYGUN, None
                        v = _deger(r)
                        if sn and v:
                            beklenen += " " + _sinir_metni(sn, "R")
                            sonuc, seviye = _sinir_sonucu(v, sn, "R")
                        ekle("TD.PULLUP", sonuc, beklenen, bulunan, cumle, seviye)

        # --- toprağa kondansatör (çift kalıbı yoksa)
        if not _CIFT.search(cumle) and _C_DEGER.search(cumle) and \
                re.search(r"kondansat|capacitor|baypas|bypass|dekuplaj|decoupl", cumle, re.I) and \
                ("toprakC",) not in goruldu and net:
            goruldu.add(("toprakC",))
            sn = _sinir(cumle, "C")
            beklenen = "toprağa kondansatör " + _sinir_metni(sn, "C")
            ray = net in k.power
            if ray:
                # rail’in tamamı değil, BU entegreye atanmış dekuplaj
                caps = [c for c, _n in k.dekuplaj.get((comp.refdes, net), [])]
            else:
                caps = [y[0] for y in k.elemanlar(net, set(k.ground), {"Capacitor"}, 1)]
            if not caps:
                if ray:
                    from .ic_denetim import baska_atanan
                    baska = baska_atanan(k, net, comp.refdes)
                    ekle("TD.TOPRAK_C", UYUMSUZ, beklenen,
                         f"{comp.refdes}’e atanmış dekuplaj C yok"
                         + (f" ({net} rail’indeki {baska})" if baska else
                            f" ({net} rail’inde toprağa C yok)"), cumle, UYARI)
                else:
                    ekle("TD.TOPRAK_C", UYUMSUZ, beklenen, f"{net} netinde toprağa C yok", cumle,
                         HATA if _GEREKLI.search(cumle) else UYARI)
            else:
                toplam = sum(_deger(c) or 0 for c in caps)
                bulunan = ", ".join(_eleman_metni(c) for c in caps)
                if ray:
                    bulunan += f" — {comp.refdes}’e atanmış" + (
                        f", toplam {_fmt(toplam, 'C')}" if len(caps) > 1 else "")
                sonuc, seviye = UYGUN, None
                if sn and toplam:
                    sonuc, seviye = _sinir_sonucu(toplam, sn, "C", yalniz_alt=True)
                ekle("TD.TOPRAK_C", sonuc, beklenen, bulunan, cumle, seviye)

        # --- bölücü orta noktası
        if _BOLUCU.search(cumle) and ("bolucu",) not in goruldu and net:
            goruldu.add(("bolucu",))
            alt = k.elemanlar(net, set(k.ground), {"Resistor"}, 1)
            ust = [c for c in k.iki_uclu.get(net, []) if c.type == "Resistor" and
                   not any(n in k.ground for n in c.connected_nets())]
            ust_ray = [c for c in ust if any(n in k.power for n in c.connected_nets() if n != net)]
            if alt and ust_ray:
                ekle("TD.BOLUCU", UYGUN, "rail ile toprak arasındaki bölücünün orta noktası",
                     f"üst {', '.join(_eleman_metni(c) for c in ust_ray)}, "
                     f"alt {', '.join(_eleman_metni(y[0]) for y in alt)}", cumle)
            else:
                eksik = []
                if not ust_ray:
                    eksik.append("rail’e giden üst direnç yok")
                if not alt:
                    tek = [f"{_eleman_metni(c)} → "
                           f"{[n for n in c.connected_nets() if n != net][0]}"
                           for c in ust if c not in ust_ray]
                    eksik.append("toprağa giden alt direnç yok"
                                 + (f" ({', '.join(tek)} toprağa dönmüyor)" if tek else ""))
                ekle("TD.BOLUCU", UYUMSUZ, "rail ile toprak arasındaki bölücünün orta noktası",
                     "; ".join(eksik), cumle, HATA)

        # --- bağlanmamalı
        if _BAGLAMA.search(cumle) and bagli and ("baglama",) not in goruldu:
            goruldu.add(("baglama",))
            ekle("TD.BAGLANMAMALI", UYUMSUZ, "bağlantısız bırakılmalı", net, cumle, UYARI)

    # --- bağlantısız giriş
    if tip in ("input",) and not bagli:
        izin = next((s for s in _cumleler(tum) if _BOS_IZIN.search(s)), None)
        if izin:
            ekle("TD.BOS_GIRIS", UYGUN, "boş bırakılabilir (veri sayfası)",
                 net or "bağlantısız", izin)
        else:
            ekle("TD.BOS_GIRIS", UYUMSUZ, "giriş bir seviyeye bağlı olmalı",
                 net or "bağlantısız",
                 "veri sayfası metninde boş bırakılabileceği yazmıyor", UYARI)
    return out


def _turler(cumle: str, adlar: tuple) -> set[str]:
    """Cümledeki eleman türleri. Önce adlandırılmış eleman: "RnFAULT",
    "CCOMP", "RCCOMP" (R/C + uç adı); yoksa birim ve sözcükler."""
    t = set()
    for m in re.finditer(r"\b([RC])([A-Za-z_][\w]*)", cumle):
        kalan = _norm(m.group(2))
        if any(a and len(a) >= 2 and a in kalan for a in adlar):
            t.add("Resistor" if m.group(1) == "R" else "Capacitor")
    if t:
        return t
    if re.search(r"kondansat|capacit|\d\s*(?:µF|μF|uF|nF|pF)\b", cumle, re.I):
        t.add("Capacitor")
    if re.search(r"direnç|resist|\d\s*[kKM]?\s*(?:Ω|ohm)|pull[\s-]?(?:up|down)", cumle, re.I):
        t.add("Resistor")
    return t


def _sinir_metni(sn: dict, t: str) -> str:
    if "min" in sn and "max" in sn:
        return f"({_fmt(sn['min'], t)} – {_fmt(sn['max'], t)})"
    if "min" in sn:
        return f"(≥ {_fmt(sn['min'], t)})"
    if "max" in sn:
        return f"(≤ {_fmt(sn['max'], t)})"
    if "onerilen" in sn:
        return f"(önerilen {_fmt(sn['onerilen'], t)})"
    return ""


def _sinir_sonucu(v: float, sn: dict, t: str, yalniz_alt: bool = False
                  ) -> tuple[str, str | None]:
    """Değer sınırı denetimi. ``yalniz_alt``: dekuplaj/baypas kondansatöründe
    önerilenden BÜYÜK değer sorun değildir."""
    tol = 0.8 if t == "C" else 0.95       # kondansatör toleransı geniş (seramik)
    if "min" in sn and v < sn["min"] * tol:
        return UYUMSUZ, HATA
    if "max" in sn and v > sn["max"] / tol:
        return UYUMSUZ, UYARI
    if "onerilen" in sn:
        alt, ust = sn["onerilen"] / 3, (float("inf") if yalniz_alt else sn["onerilen"] * 3)
        if not alt <= v <= ust:
            return UYUMSUZ, BILGI
    return UYGUN, None


# ---------------------------------------------------------------- kart geneli
def _acik_drenaj(k: _Kart, denetlenen: set[tuple]) -> list[dict]:
    out = []
    for comp in sorted(k.board.components.values(), key=lambda c: c.refdes):
        if not is_ic(comp):
            continue
        for p in comp.pins:
            if (p.pintype or "") not in ("open_collector", "open_drain") or not p.net:
                continue
            if (comp.refdes, str(p.pin)) in denetlenen or k.dugum(p.net) < 2:
                continue
            yollar = k.elemanlar(p.net, set(k.power) - set(k.ground), {"Resistor"}, 1)
            if yollar:
                continue
            out.append({"kural": "TD.ACIK_DRENAJ", "seviye": UYARI,
                        "mesaj": f"{comp.refdes}.{p.name or p.pin} açık-drenaj çıkış; "
                                 f"{p.net} netinde pull-up direnci yok — hat yükseğe çıkamaz",
                        "parcalar": [comp.refdes], "netler": [p.net],
                        "kanit": "pin tipi açık-drenaj"})
    return out


def _ic_beslemesi(k: _Kart, comp: Component) -> float | None:
    """Entegrenin TEK besleme gerilimi; gerilimi bilinmeyen ya da farklı
    gerilimli birden çok besleme varsa None (G/Ç seviyesi belirsiz)."""
    vs = set()
    # dahili regülatörlü entegre (DVDD/VREG çıkışı): G/Ç seviyesi besleme
    # pininden değil iç beslemeden gelir — bilinmiyor sayılır
    if any((p.pintype or "").lower() == "power_out" for p in comp.pins) and \
            comp.type != "Regulator":
        return None
    for p in comp.pins:
        if not p.net or p.net in k.ground:
            continue
        tip = (p.pintype or "").lower()
        if tip == "power_out":
            continue
        if tip == "power_in" or _BESLEME_PIN.match(_norm(p.name)):
            if p.net not in k.volt:
                return None
            vs.add(round(k.volt[p.net], 2))
    return vs.pop() if len(vs) == 1 else None


def _seviye(k: _Kart) -> list[dict]:
    out = []
    v_ic = {r: _ic_beslemesi(k, c) for r, c in k.board.components.items() if is_ic(c)}
    for name in sorted(k.board.nets):
        if name in k.power or name in k.ground:
            continue
        net = k.board.nets[name]
        uclar = []
        for r, pn in net.connections:
            c = k.board.components.get(r)
            if c is None or not is_ic(c) or v_ic.get(r) is None:
                continue
            p = next((x for x in c.pins if str(x.pin) == str(pn)), None)
            if p is not None:
                uclar.append((c, p, v_ic[r]))
        if len({u[2] for u in uclar}) < 2:
            continue
        yuksek = max(u[2] for u in uclar)
        pull = k.elemanlar(name, set(k.power) - set(k.ground), {"Resistor"}, 1)
        pull_v = [k.volt.get([n for n in y[0].connected_nets() if n != name][0]) for y in pull]
        for c, p, v in uclar:
            if yuksek - v < 0.9:
                continue
            # açık-drenaj hat alçak beslemeye pull-up'lıysa sorun yok
            if pull_v and all(x is not None and x <= v + 0.3 for x in pull_v) and \
                    all((q.pintype or "") in ("open_collector", "open_drain", "input")
                        for cc, q, vv in uclar if vv > v):
                continue
            kayit = k.pin_kaydi(c, p)
            metin = " ".join(str(x) for x in kayit.values() if x)
            abs_m = _ABS_MAKS.search(metin)
            abs_v = float(abs_m.group(1).replace(",", ".")) if abs_m else None
            if "VDD" in (abs_m.group(0) if abs_m else "") and abs_v is not None and abs_v < 1:
                abs_v = v + abs_v                     # "VDD + 0.3 V"
            if _TOLERANS.search(metin) or (abs_v is not None and abs_v >= yuksek):
                seviye, ek = BILGI, ("pin 5 V toleranslı" if _TOLERANS.search(metin) else
                                     f"pin mutlak maks. {abs_v:g} V ≥ {yuksek:g} V")
            else:
                seviye = UYARI
                ek = (f"pin mutlak maks. {abs_v:g} V < {yuksek:g} V" if abs_v is not None
                      else "pin toleransı veri sayfası metninde yok")
            surenler = [f"{cc.refdes}.{q.name or q.pin} ({vv:g} V)"
                        for cc, q, vv in uclar if vv > v + 0.89]
            out.append({"kural": "TD.SEVIYE", "seviye": seviye,
                        "mesaj": f"{name}: {c.refdes}.{p.name or p.pin} {v:g} V ile besleniyor, "
                                 f"hatta {', '.join(surenler)} var — {ek}",
                        "parcalar": sorted({c.refdes} | {cc.refdes for cc, _q, vv in uclar
                                                         if vv > v + 0.89}),
                        "netler": [name], "kanit": ek})
    return out


# Önde harf/rakam/nokta olmamalı ama ALT ÇİZGİ olabilir: kütüphane adı biçimli
# değerler ('C_1u_16V_0402', '10uF_25V') gerilimi '_' ile ayırır; '\w' alt
# çizgiyi de kapsadığından bu değerlerde gerilim hiç okunmuyordu.
_C_V = re.compile(r"(?<![A-Za-z0-9.])(\d+(?:[.,]\d+)?)\s*V(?:DC)?(?![a-zA-Z])", re.I)


# USB Power Delivery denetleyicileri: kartta biri varsa VBUS 5 V'ta kalmaz,
# sözleşmeyle 9/15/20 V'a çıkar (SPR en çok 20 V)
# (STUSB1600 YOK: yalnız 5 V Type-C denetleyicisidir; önekli adlar 'TI_TPS65987' de tanınır)
_USB_PD = re.compile(
    r"(?:^|[^A-Z0-9])(TPS6598\d|TPS6599\d|TPS2575\d|TPS2576\d|FUSB30[27]|STUSB4500|STUSB47\d\d|"
    r"CYPD\d|CCG\d|RT171[56]|HUSB23\d|IP2721|CH22[14]|AP33772|LDR6\d{3}|PTN5110|MP503\d|"
    r"AW3561\d|MAX7731\d|UPD350|SC27\d\d|TCPP0[123])", re.I)
_PD_VBUS_V = 20.0
_VBUS_PIN = re.compile(r"(^|_)P?VBUS\w*$", re.I)      # VBUS, VBUS1, PP_VBUS, VBUS_IN
_ACIK_GERILIM = re.compile(r"\d+V\d*|\d+(?:\.\d+)?V(?![A-Z])", re.I)


def _usb_pd_netleri(k: _Kart) -> dict[str, str]:
    """PD ile 20 V'a çıkabilecek VBUS netleri → PD denetleyicisinin refdes'i.

    Kart geneli değil PORT bazlı: PD denetleyicisinin VBUS pinlerinin netleri
    ve CC1/CC2 pinli USB-C konnektörlerinin VBUS netleri (aynı kartta 5 V'luk
    USB-A portları 20 V sayılmaz). Adında açık gerilim olan net (VBUS_5V)
    hariç."""
    pd = [c for c in sorted(k.board.components.values(), key=lambda c: c.refdes)
          if c.populated and any(_USB_PD.search(x.strip()) for x in
                                 (c.manufacturer_pn, c.part_number, c.value) if x)]
    if not pd:
        return {}
    out: dict[str, str] = {}
    for c in pd:
        for p in c.pins:
            if p.net and _VBUS_PIN.search((p.name or "").strip()):
                out.setdefault(p.net, c.refdes)
    for c in k.board.components.values():
        adlar = {(p.name or "").strip().upper() for p in c.pins}
        if c.populated and c.type == "Connector" and {"CC1", "CC2"} <= adlar:
            for p in c.pins:
                if p.net and _VBUS_PIN.search((p.name or "").strip()):
                    out.setdefault(p.net, pd[0].refdes)
    return {n: r for n, r in out.items()
            if not _ACIK_GERILIM.search(n.rstrip("/").rsplit("/", 1)[-1])}


def _c_gerilim(k: _Kart) -> tuple[list[dict], int]:
    out, denetlenen = [], 0
    pd_netleri = _usb_pd_netleri(k)
    for c in sorted(k.board.components.values(), key=lambda c: c.refdes):
        if c.type != "Capacitor" or not c.populated:
            continue
        metin = " ".join(x for x in (c.value, c.extra.get("ham_deger"), c.description,
                                     c.part_number, c.manufacturer_pn) if x)
        m = _C_V.search(metin.replace("µ", "u"))
        if not m:
            continue
        derece = float(m.group(1).replace(",", "."))
        if derece < 2:
            continue      # '0.1V ripple' gibi açıklama sayısı; kondansatör değeri değil
        # İŞARETLİ gerilimler: uçlar arası fark max−min. Eskiden abs() alınıyordu;
        # +12 V ile −12 V arasındaki kondansatör 24 V yerine 0 V görüyordu.
        vs = [k.volt[n] for n in c.connected_nets() if n in k.volt]
        if len(vs) < 2:
            continue
        gerilim = max(vs) - min(vs)
        # PD'li kartta adında açık gerilim olmayan VBUS (5 V varsayılan) 20 V'a çıkabilir
        pd_net = next((n for n in c.connected_nets() if n in pd_netleri), None)
        pd = pd_netleri.get(pd_net)
        if pd_net and gerilim < _PD_VBUS_V:
            gerilim = _PD_VBUS_V
        denetlenen += 1
        if gerilim <= 0:
            continue
        # PD VBUS'ta sektör seçimi 25 V'tur (20 V + %25): 1.5× payı burada sahte uyarı üretir
        pay = 1.25 if pd_net else 1.5
        if derece < gerilim:
            seviye, ek = HATA, "değer gördüğü gerilimden düşük"
        elif derece < gerilim * pay:
            seviye, ek = UYARI, ("pay " + {1.25: "%25'in", 1.5: "%50'nin"}[pay] + " altında (seramikte DC bias ile "
                                 "kapasite düşer, "
                                 "elektrolitikte ömür kısalır)")
        else:
            continue
        if pd_net:
            ek += (f" — '{pd_net}' USB PD ile ({pd} denetleyicisi) {_PD_VBUS_V:g} V'a "
                   "çıkabilir; 5 V varsayımı yetmez")
        out.append({"kural": "TD.C_GERILIM", "seviye": seviye,
                    "mesaj": f"{c.refdes} ({c.value}): {derece:g} V değerli, "
                             f"{gerilim:g} V görüyor — {ek}",
                    "parcalar": [c.refdes], "netler": c.connected_nets(),
                    "kanit": f"değer metni: {metin}"})
    return out, denetlenen


# ---------------------------------------------------------------- toplu
_SEV_ERC = {"error": HATA, "warn": UYARI, "info": BILGI}
_SEV_TB = {"yüksek": HATA, "kritik": HATA, "orta": UYARI, "düşük": BILGI}


def _erc_kapsam(refs: dict, board: Board) -> tuple[list[str], list[str]]:
    """ERC/bağlantı denetimi bulgusunun parça ve net listesi.

    Üreticiler farklı anahtarlar kullanır: erc.py ``ics``/``refdes``/``net``/
    ``pins`` ('U1.3' ya da refdes ile birlikte pin no), baglanti_denetim.py
    ``refs``/``nets``. Yalnız tekil anahtarlar okunursa rail-short,
    channel-cross, dp-aux-bias… bulguları parçasız/netsiz kalıyor, kök neden
    birleştirmesi ve parça bazlı eşleşme kırılıyordu."""
    parcalar = set(refs.get("ics") or []) | set(refs.get("refs") or [])
    if refs.get("refdes"):
        parcalar.add(refs["refdes"])
    for p in refs.get("pins") or []:
        ref = str(p).rsplit(".", 1)[0] if "." in str(p) else None
        if ref and ref in board.components:
            parcalar.add(ref)
    netler = list(dict.fromkeys(([refs["net"]] if refs.get("net") else [])
                                + list(refs.get("nets") or [])))
    return sorted(parcalar), netler


def _diger_bulgular(board: Board) -> list[dict]:
    out = []
    # sistem analizi: termal aşım, lojik seviye geçişi, E-serisi dışı değer
    sa = board.analysis.get("sistem_analizi") or {}
    for x in sa.get("termal") or [] if isinstance(sa.get("termal"), list) else []:
        if x.get("uyari"):
            out.append({"kural": "TD.TERMAL", "seviye": HATA, "kaynak": "sistem",
                        "mesaj": f"{x['eleman']}: {x['uyari']} ({x.get('hesap', '')})",
                        "parcalar": [x["eleman"]], "netler": []})
    for x in ((sa.get("bom_kontrol") or {}).get("e_serisi_disi") or []
              if isinstance(sa.get("bom_kontrol"), dict) else []):
        out.append({"kural": "TD.BOM_DEGER", "seviye": BILGI, "kaynak": "sistem",
                    "mesaj": f"{x['refdes']} {x['deger']}: {x['seri']} — yazım hatası ya da özel değer olabilir",
                    "parcalar": [x["refdes"]], "netler": []})
    # tolerans / en kötü durum bulguları
    for b in (board.analysis.get("tolerans") or {}).get("bulgular") or []:
        out.append({"kural": "TD.TOLERANS", "seviye": HATA if b["seviye"] == "hata" else UYARI,
                    "kaynak": "tolerans", "mesaj": b["mesaj"], "parcalar": b.get("parcalar") or [],
                    "netler": b.get("netler") or []})
    # eleman analizi: değer/güç/gerilim/akım payları (hesabıyla)
    for ref, e in ((board.analysis.get("eleman_analizi") or {}).get("elemanlar") or {}).items():
        for h in e.get("hesap") or []:
            if "AŞILIYOR" in h or "TVS iletir" in h:
                seviye = HATA
            elif "pay az" in h or "%50 üstü" in h or "%80 üstü" in h or "eşiğe yakın" in h:
                seviye = UYARI
            else:
                continue
            out.append({"kural": "TD.ELEMAN_PAYI", "seviye": seviye, "kaynak": "eleman-analizi",
                        "mesaj": f"{ref} ({e.get('tur')} {e.get('deger') or ''}): {h}",
                        "parcalar": [ref], "netler": e.get("netler") or []})
    for c in (board.analysis.get("design_checks") or {}).get("checks", []):
        parcalar, netler = _erc_kapsam(c.get("refs") or {}, board)
        out.append({"kural": f"ERC.{c.get('id')}", "seviye": _SEV_ERC.get(c.get("severity"), BILGI),
                    "mesaj": c.get("message"), "kaynak": "erc",
                    "parcalar": parcalar, "netler": netler})
    for c in (board.analysis.get("electrical") or {}).get("checks", []):
        if c.get("severity") not in ("error", "warn"):
            continue
        refs = c.get("refs") or {}
        out.append({"kural": f"EL.{c.get('id')}", "seviye": _SEV_ERC[c["severity"]],
                    "mesaj": c.get("message"), "kaynak": "elektriksel",
                    "parcalar": [refs["refdes"]] if refs.get("refdes") else [],
                    "netler": [refs["net"]] if refs.get("net") else []})
    # veri sayfası hesaplı tasarım bulguları (eşik, bölücü, min C, pin aralığı…)
    tb = (board.analysis.get("fault_analysis") or {}).get("tasarim_bulgulari")
    if tb is None:
        from . import fault as fault_mod
        try:
            tb = fault_mod.tasarim_bulgulari(fault_mod.baglam(board))
        except Exception:  # noqa: BLE001 — tasarım doğrulamasını düşürmez
            tb = []
    for t in tb:
        out.append({"kural": t.get("kural"), "seviye": _SEV_TB.get(t.get("onem"), UYARI),
                    "mesaj": t.get("metin"), "kaynak": "datasheet-hesap",
                    "parcalar": t.get("parcalar") or [], "netler": t.get("netler") or []})
    return out


_SIRA = {HATA: 0, UYARI: 1, BILGI: 2}


def analyze_tasarim(board: Board) -> dict:
    """Tasarım doğrulaması → ``board.analysis['tasarim_dogrulama']``."""
    k = _Kart(board)
    pinler: list[dict] = []
    kayitsiz, kayitli_n = [], 0
    for comp in sorted(board.components.values(), key=lambda c: c.refdes):
        if not is_ic(comp) or not comp.populated:
            continue
        if not k.kayitli(comp):
            kayitsiz.append(comp.refdes)
            continue
        kayitli_n += 1
        for p in sorted(comp.pins, key=lambda p: (len(str(p.pin)), str(p.pin))):
            pinler += _denetle_pin(k, comp, p, k.pin_kaydi(comp, p))

    denetlenen = {(e["refdes"], e["pin"]) for e in pinler if e["kural"] in ("TD.PULLUP", "TD.ELEMAN")}
    bulgular = []
    for e in pinler:
        if e["sonuc"] != UYUMSUZ:
            continue
        bulgular.append({
            "kural": e["kural"], "seviye": e["seviye"], "kaynak": "datasheet-pin",
            "mesaj": f"{e['refdes']}.{e['ad'] or e['pin']} (pin {e['pin']}, net "
                     f"{e['net'] or '—'}): beklenen {e['beklenen']}, bulunan {e['bulunan']}",
            "parcalar": [e["refdes"]], "netler": [e["net"]] if e["net"] else [],
            "kanit": e["kanit"]})
    for f in _acik_drenaj(k, denetlenen) + _seviye(k):
        bulgular.append({**f, "kaynak": "kart-kuralı"})
    c_bul, c_den = _c_gerilim(k)
    bulgular += [{**f, "kaynak": "kart-kuralı"} for f in c_bul]
    from . import ic_denetim as icd
    bulgular += icd.eksik_pin_bulgulari(board)
    mosfet, m_bul = icd.mosfet_surme(k)
    bulgular += m_bul
    bulgular += _diger_bulgular(board)
    ham_sayi = len(bulgular)
    bulgular = icd.birlestir(bulgular, k)       # aynı kök neden → tek bulgu
    bulgular.sort(key=lambda f: (_SIRA.get(f["seviye"], 3), f["kural"], f["mesaj"]))
    zaman = icd.zamanlama_raporu(k)
    dekuplaj = icd.dekuplaj_raporu(k)

    entegreler: dict[str, dict] = {}
    for e in pinler:
        d = entegreler.setdefault(e["refdes"], {UYGUN: 0, UYUMSUZ: 0, BELIRSIZ: 0})
        d[e["sonuc"]] += 1
    sayi = {s: sum(1 for e in pinler if e["sonuc"] == s) for s in (UYGUN, UYUMSUZ, BELIRSIZ)}
    seviye = {s: sum(1 for f in bulgular if f["seviye"] == s) for s in (HATA, UYARI, BILGI)}
    sonuc = {
        "ozet": {**sayi, **seviye, "denetlenen_gereksinim": len(pinler),
                 "kayitli_entegre": kayitli_n, "kayitsiz_entegre": kayitsiz,
                 "c_gerilim_denetlenen": c_den,
                 "birlesen_bulgu": ham_sayi - len(bulgular)},
        "pin_denetimi": pinler,
        "entegreler": entegreler,
        "bulgular": bulgular,
        "dekuplaj": dekuplaj,
        "zamanlama": zaman,
        "transistor_surme": mosfet,
        "kurallar": KURALLAR,
        "varsayimlar": ASSUMPTIONS,
    }
    board.analysis["tasarim_dogrulama"] = sonuc
    return sonuc


def ozet_metni(sonuc: dict | None, azami: int | None = None) -> str:
    if not sonuc:
        return "Tasarım doğrulaması yok."
    o = sonuc["ozet"]
    satir = [f"Tasarım doğrulama: {o['hata']} hata, {o['uyarı']} uyarı, {o['bilgi']} bilgi · "
             f"veri sayfası gereksinimi {o['denetlenen_gereksinim']} "
             f"(uygun {o['uygun']}, uyumsuz {o['uyumsuz']}, doğrulanamadı {o['doğrulanamadı']}) · "
             f"kaydı olan entegre {o['kayitli_entegre']}"]
    if o["kayitsiz_entegre"]:
        satir.append("Kaydı olmayan (denetlenemeyen) entegreler: " + ", ".join(o["kayitsiz_entegre"]))
    bul = sonuc["bulgular"] if azami is None else sonuc["bulgular"][:azami]
    for f in bul:
        ek = [x for x in f.get("kurallar") or [] if x != f["kural"]]
        satir.append(f"[{f['seviye'].upper()}] {f['kural']}"
                     + (f" (+{', '.join(ek)})" if ek else "") + f": {f['mesaj']}")
    return "\n".join(satir)
