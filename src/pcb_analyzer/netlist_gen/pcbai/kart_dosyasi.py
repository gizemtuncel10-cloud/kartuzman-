"""Kart dosyası — devre bilgisinin parça başına ve kart düzeyinde toplandığı katman.

Analiz bölümleri (güç ağacı, eleman analizi, op-amp/transistör katları,
elektriksel denetim, tolerans, tasarım doğrulama, bloklama…) her biri kendi
açısından hesap yapar; bir parçayı anlamak için hepsine bakmak gerekir. Bu
modül hiçbir yeni varsayım yapmadan bunları beş bölümde birleştirir:

``parca_dosyalari``
    Parça başına tek kayıt: blok ve atanma gerekçesi, görev, pinlerde
    *karttaki bağlantı* (aynı netteki diğer pinler), temel özellikler,
    çalışma noktası, hesap satırları, **çalışma sınırları** (datasheet/BOM
    sınırı ↔ karttaki değer, ``sinir_icinde`` KODLA hesaplanır; veri yoksa
    ``null`` ve nedeni), DC testte beklenen ölçümler ve parçayı anan bulgular.
``dogrulanmis_raylar``
    Her besleme/referans/toprak rayı: nominal gerilim ve nasıl bulunduğu,
    üretici, tolerans aralığı, entegre besleme pinleri, yük, **tespit
    kanıtları** (net sınıfı, regülatör çıkışı, datasheet besleme pini, pin
    tipi, ad) ve uyarılar (ad ↔ hesap çelişkisi, dekuplaj yok…).
``devre_iddialari``
    Devre hakkında cümleler — her biri dayanağı (netlist / datasheet /
    hesap), atıfları (refdes, net, ``U1.3`` pin) ve güveniyle. Toplama
    düğümleri süperpozisyonla (V = Σ kᵢ·Vᵢ), korumalı girişler, regülatör
    çıkışları, op-amp/transistör katları. Atıflar kodla denetlenir.
``veri_kalitesi``
    Kaynak verinin eksikleri: BOM/değer/IC kaydı/pin tipi kapsamı, dönüştürücü
    uyarıları, boşta pinler, tek bağlantılı netler.
``kart_ozeti``
    Yönetici özeti, teknik özet, güç mimarisi, sinyal zinciri, arayüzler,
    test önerileri, riskler — yalnız yukarıdaki hesaplardan, her biri atıflı.

İlke: uydurma yok. Her sayı bir analiz bölümünden gelir; gelmiyorsa yazılmaz.
"""
from __future__ import annotations

import re

from .classify import is_ic
from .model import Board, Component
from .power import parse_voltage
from .topology import parse_c, parse_r

_AZAMI_BAGLANTI = 6        # pin başına "karttaki bağlantı"da gösterilen diğer pin
_AZAMI_RAY_PINI = 60
_PASIF = {"Resistor", "ResistorNetwork", "Capacitor", "Inductor", "FerriteBead",
          "Fuse", "Transformer"}
_YARI_ILETKEN = {"Diode", "LED", "Transistor", "Zener", "TVS"}
_ELEKTROMEKANIK = {"Relay", "Switch", "Battery"}
_ZAMANLAMA = {"Crystal", "Oscillator"}
_MEKANIK = {"TestPoint", "MountingHole", "Fiducial", "Antenna"}


def _f(x, birim="", n=4):
    if x is None:
        return "?"
    if isinstance(x, float):
        a = abs(x)
        if a and (a < 1e-3 or a >= 1e6):
            from .eleman import _f as ef
            return ef(x, birim)
        s = f"{x:.{n}g}"
    else:
        s = str(x)
    return f"{s} {birim}".strip()


def _ohm(r: float) -> str:
    if r >= 1e6:
        return f"{r / 1e6:.4g} MΩ"
    if r >= 1e3:
        return f"{r / 1e3:.4g} kΩ"
    return f"{r:.4g} Ω"


def _kategori(c: Component) -> str:
    if is_ic(c):
        return "entegre"
    t = c.type or ""
    if t in _PASIF:
        return "pasif"
    if t in _YARI_ILETKEN:
        return "ayrık yarı iletken"
    if t == "Connector":
        return "konnektör"
    if t in _ELEKTROMEKANIK:
        return "elektromekanik"
    if t in _ZAMANLAMA:
        return "zamanlama"
    if t in _MEKANIK:
        return "test/mekanik"
    return "diğer"


class _Kurucu:
    def __init__(self, board: Board):
        self.b = board
        a = board.analysis
        self.a = a
        self.ground = {n for n, x in board.nets.items() if x.net_class == "ground"}
        self.power = {n for n, x in board.nets.items() if x.net_class == "power"}
        pt = a.get("power_tree") or {}
        self.rails = {r["net"]: r for r in pt.get("rails") or [] if isinstance(r, dict)}
        self.regs = [r for r in pt.get("regulators") or [] if isinstance(r, dict)]
        self.pt_edges = [e for e in pt.get("edges") or [] if isinstance(e, dict)]
        # net gerilimi ve kaynağı (board JSON'daki pin/net alanlarıyla aynı sıra)
        nv = (a.get("net_values") or {}).get("by_net") or {}
        self.v = {n: e["voltage"] for n, e in nv.items()
                  if isinstance(e, dict) and e.get("voltage") is not None}
        self.v_src = {n: e.get("source") for n, e in nv.items() if isinstance(e, dict)}
        for n, r in self.rails.items():
            if isinstance(r.get("voltage"), (int, float)):
                self.v.setdefault(n, r["voltage"])
                self.v_src.setdefault(n, r.get("voltage_source") or "güç-ağacı")
        for n in self.ground:
            self.v.setdefault(n, 0.0)
            self.v_src.setdefault(n, "toprak")
        self.eleman = (a.get("eleman_analizi") or {}).get("elemanlar") or {}
        self.tol = [k for k in (a.get("tolerans") or {}).get("kayitlar") or []
                    if isinstance(k, dict)]
        self.elek = {d["refdes"]: d for d in (a.get("electrical") or {}).get("devices") or []
                     if isinstance(d, dict) and d.get("refdes")}
        self.op_ops: dict[str, dict] = {}
        for d in (a.get("opamps") or {}).get("devices") or []:
            if isinstance(d, dict) and d.get("refdes"):
                self.op_ops[d["refdes"]] = d
        self.tr = {s["refdes"]: s for s in (a.get("transistors") or {}).get("stages") or []
                   if isinstance(s, dict) and s.get("refdes")}
        from .netvalues import component_op_map
        self.ops = component_op_map(board)
        # blok üyeliği: bloklama (gerekçeli) yoksa devre üyeliği
        self.blok: dict[str, tuple[str, str | None, str | None]] = {}
        for bl in (a.get("bloklama") or {}).get("bloklar") or []:
            for ref, neden in (bl.get("uyeler") or {}).items():
                self.blok.setdefault(ref, (bl.get("ad"), bl.get("alt_sistem"), neden))
        for c in board.circuits:
            for ref in c.members:
                self.blok.setdefault(ref, (c.name, None, None))
        # parçayı anan bulgular (tasarım doğrulama birleşik listesi)
        self.bulgu: dict[str, list[dict]] = {}
        td = a.get("tasarim_dogrulama") or {}
        for bg in td.get("bulgular") or []:
            if not isinstance(bg, dict):
                continue
            for ref in bg.get("parcalar") or ([bg["refdes"]] if bg.get("refdes") else []):
                self.bulgu.setdefault(ref, []).append(bg)
        self.ic_kaydi = self._ic_kayitlari()

    # ------------------------------------------------------------ yardımcı
    def _ic_kayitlari(self) -> dict[str, dict]:
        """Entegre bilgi kaydı — tasarım doğrulamayla aynı arama: kartın
        ic_knowledge'ı, yoksa IC veritabanı (birebir/alias, doğrulanmış)."""
        from . import fault
        ctx = fault.baglam(self.b)
        out = {}
        for ref, c in self.b.components.items():
            if is_ic(c):
                out[ref] = ctx.bilgi(c) or {}
        return out

    def pin_bilgisi(self, ref: str, pin) -> tuple[str | None, str | None]:
        """(pin adı, pin tipi) — parça başına indeksten (büyük entegrelerde
        her sorguda bütün pinleri taramamak için)."""
        ix = self.__dict__.setdefault("_pin_ix", {})
        d = ix.get(ref)
        if d is None:
            c = self.b.components.get(ref)
            d = ix[ref] = {str(p.pin): (p.name, p.pintype) for p in (c.pins if c else [])}
        return d.get(str(pin), (None, None))

    def pin_etiketi(self, ref: str, pin: str) -> str:
        c = self.b.components.get(ref)
        if c is None:
            return f"{ref}.{pin}"
        if is_ic(c) or c.type in ("Connector", "Transistor"):
            ad = self.pin_bilgisi(ref, pin)[0]
            return f"{ref}.{pin}" + (f" ({ad})" if ad and ad != str(pin) else "")
        ek = c.value or c.type or ""
        return f"{ref}.{pin}" + (f" ({ek})" if ek else "")

    def karttaki_baglanti(self, net: str, ref: str, pin: str) -> str | None:
        n = self.b.net(net)
        if n is None:
            return None
        if len(n.connections) > _AZAMI_BAGLANTI + 1 and (net in self.ground or net in self.power):
            # büyük ray/toprak: özet net başına bir kez hesaplanır
            onb = self.__dict__.setdefault("_buyuk_net", {})
            if net not in onb:
                ic = sum(1 for r, _p in n.connections if self.b.components.get(r) and
                         is_ic(self.b.components[r]))
                onb[net] = (len(n.connections), ic)
            top, ic = onb[net]
            return (f"{net}: {top - 1} bağlantı (~{ic} entegre pini) — "
                    f"{'toprak' if net in self.ground else 'besleme rayı'}")
        diger = [(r, p) for r, p in n.connections if not (r == ref and str(p) == str(pin))]
        if not diger:
            return f"{net}: (başka bağlantı yok)"
        if net in self.ground or (net in self.power and len(diger) > _AZAMI_BAGLANTI):
            ic = sum(1 for r, _p in diger if self.b.components.get(r) and
                     is_ic(self.b.components[r]))
            return f"{net}: {len(diger)} bağlantı ({ic} entegre pini) — {'toprak' if net in self.ground else 'besleme rayı'}"
        gos = ", ".join(self.pin_etiketi(r, p) for r, p in diger[:_AZAMI_BAGLANTI])
        if len(diger) > _AZAMI_BAGLANTI:
            gos += f" (+{len(diger) - _AZAMI_BAGLANTI})"
        return f"{net}: {gos}"

    # ------------------------------------------------------- parça dosyası
    def parcalar(self) -> dict[str, dict]:
        out = {}
        for ref in sorted(self.b.components):
            out[ref] = self._parca(self.b.components[ref])
        return out

    def _parca(self, c: Component) -> dict:
        ref = c.refdes
        d: dict = {"kategori": _kategori(c), "tur": c.type}
        bl = self.blok.get(ref)
        if bl:
            d["blok"] = bl[0]
            if bl[1]:
                d["alt_sistem"] = bl[1]
            if bl[2] and bl[2] != "çekirdek":
                d["blok_gerekcesi"] = bl[2]
            elif bl[2] == "çekirdek":
                d["blok_gerekcesi"] = "bloğun çekirdeği"
        for k, v in (("deger", c.value), ("parca_no", c.manufacturer_pn or c.part_number),
                     ("uretici", c.manufacturer), ("aciklama", c.description),
                     ("kilif", c.footprint)):
            if v:
                d[k] = v
        vs = c.extra.get("value_source") if isinstance(c.extra, dict) else None
        if c.value:
            d["deger_kaynagi"] = vs or "netlist/BOM"
        d["dizili"] = c.populated
        if c.dnp_note:
            d["dnp_notu"] = c.dnp_note
        if is_ic(c):
            rec = self.ic_kaydi.get(ref) or {}
            ds = {"durum": "kayıt var" if rec else "kayıt yok"}
            if rec:
                for k_r, k_d in (("knowledge_source", "kaynak"), ("confidence", "guven"),
                                 ("source", "datasheet_dosyasi")):
                    if rec.get(k_r):
                        ds[k_d] = rec[k_r]
                amac = rec.get("intended_use") or rec.get("summary") or c.function
                if amac:
                    ds["amac"] = amac
                if rec.get("ne_ise_yarar"):
                    ds["ne_ise_yarar"] = rec["ne_ise_yarar"]
                tek = rec.get("teknik_ozellikler") or rec.get("key_specs")
                if isinstance(tek, dict) and tek:
                    ds["teknik_ozellikler"] = dict(list(tek.items())[:25])
            else:
                ds["not"] = ("IC veritabanında doğrulanmış kayıt yok — datasheet sınırları "
                             "denetlenemedi (IC bilgi girişiyle kayıt ekleyin)")
            d["datasheet"] = ds
        if c.role:
            d["gorev"] = c.role
        d["pinler"] = self._pinler(c)
        e = self.eleman.get(ref) or {}
        oz = self._ozellikler(c, e)
        if oz:
            d["temel_ozellikler"] = oz
        op = self.ops.get(ref)
        hesap = list(e.get("hesap") or [])
        belirsiz = not is_ic(c) and any(n in self._belirsiz_netler() for n in c.connected_nets())
        if belirsiz:
            # statik DC çözüm entegre çıkışını yüksek empedans sayar: bu
            # parçanın "0 A / 0 W" çalışma noktası gerçek değil, yazılmaz
            op = None
            e = {k: v for k, v in e.items() if k not in ("p_w", "i_a", "v", "v_dc", "i_dc_a")}
            hesap = [h for h in hesap if not re.match(
                r"\s*(I =|P =|Q =|E =|güç oranı|gerilim payı|VGS|ters gerilim)", h)]
            d["dc_notu"] = "IC çıkışına bağlı — DC çalışma noktası bilinmiyor, çalışırken ölçülmeli"
        if op:
            d["calisma_noktasi"] = op
        if hesap:
            d["hesaplar"] = hesap
        sinir = self._sinirlar(c, e, op)
        if sinir:
            d["calisma_sinirlari"] = sinir
        beklenen = self._beklenen(c, e, op)
        if beklenen:
            d["beklenen_calisma"] = beklenen
        bulg = self.bulgu.get(ref)
        if bulg:
            d["bulgular"] = [{"kural": x.get("kural"), "seviye": x.get("seviye"),
                              "metin": x.get("mesaj") or x.get("metin")} for x in bulg[:12]]
        d["guven"] = self._guven(c, d)
        return d

    def _pinler(self, c: Component) -> list[dict]:
        from .knowledge.pinspec import ad_anahtarlari
        rec = (self.ic_kaydi.get(c.refdes) or {}) if is_ic(c) else {}
        ds_pin = {str(e.get("pin")): e for e in rec.get("pinler") or []
                  if isinstance(e, dict) and e.get("pin") is not None}
        surulen = self._surulen_netler()
        out = []
        for p in c.pins:
            e: dict = {"pin": p.pin}
            if p.name and p.name != str(p.pin):
                e["ad"] = p.name
            e["net"] = p.net
            if p.pintype:
                e["tip"] = p.pintype
            if p.net and self._guvenilir_v(p.net, surulen) is not None:
                e["gerilim"] = self.v[p.net]
                e["gerilim_kaynagi"] = self.v_src.get(p.net)
            elif p.net and p.net in surulen:
                e["gerilim_notu"] = "IC çıkışı sürer — DC bilinmiyor"
            elif p.net and p.net in self._belirsiz_netler():
                e["gerilim_notu"] = "dirençle IC çıkışına bağlı — DC bilinmiyor"
            if p.net:
                kb = self.karttaki_baglanti(p.net, c.refdes, p.pin)
                if kb:
                    e["karttaki_baglanti"] = kb
            else:
                e["karttaki_baglanti"] = "bağlı değil"
            kayit = ds_pin.get(str(p.pin))
            if kayit:
                ds_ad = kayit.get("ad")
                if ds_ad:
                    e["datasheet_adi"] = ds_ad
                    if p.name and not (set(ad_anahtarlari(ds_ad)) & set(ad_anahtarlari(p.name))):
                        e["uyusmazlik"] = (f"netlist pin adı '{p.name}', datasheet "
                                           f"'{ds_ad}' — kılıf/varyant kontrol edilmeli")
                # components[].pins[] aynı datasheet bilgisini taşıyorsa tekrar yazılmaz
                if kayit.get("gorev") and kayit["gorev"] != p.function:
                    e["datasheet_islevi"] = kayit["gorev"]
                if kayit.get("elektriksel") and kayit["elektriksel"] != p.electrical:
                    e["datasheet_elektriksel"] = kayit["elektriksel"]
            elif p.function:
                e["islev"] = p.function
            out.append(e)
        return out

    def _ozellikler(self, c: Component, e: dict) -> dict:
        oz: dict = {}
        t = c.type or ""
        if t in ("Resistor", "ResistorNetwork"):
            r = parse_r(c.value)
            if r is not None:
                oz["direnc_ohm"] = r
                if r == 0:
                    oz["not"] = "0 Ω köprü (jumper): devrede bağlantı sayılır"
        elif t == "Capacitor":
            cv = parse_c(c.value)
            if cv is not None:
                oz["kapasite_f"] = cv
        for k_e, k_o in (("tolerans_yuzde", "tolerans_yuzde"), ("guc_siniri_w", "guc_siniri_w"),
                         ("gerilim_degeri_v", "gerilim_degeri_v"), ("dielektrik", "dielektrik"),
                         ("vz_v", "zener_v"), ("vf_model_v", "vf_model_v"),
                         ("vrrm_v", "vrrm_v"), ("vrwm_v", "vrwm_v"), ("dcr_ohm", "dcr_ohm"),
                         ("deger_h", "enduktans_h"), ("anma_akimi_a", "anma_akimi_a"),
                         ("doyma_akimi_a", "doyma_akimi_a"), ("frekans_hz", "frekans_hz"),
                         ("etkin_yuk_f", "etkin_yuk_f"), ("kristal_cl_f", "kristal_cl_f")):
            if e.get(k_e) is not None:
                oz[k_o] = e[k_e]
        if is_ic(c):
            dev = self.elek.get(c.refdes) or {}
            bes = [{"ad": s.get("name"), "min_v": s.get("v_min"), "tip_v": s.get("v_typ"),
                    "maks_v": s.get("v_max"), "akim_tip_ma": s.get("i_typ_ma"),
                    "akim_maks_ma": s.get("i_max_ma")} for s in dev.get("supplies") or []]
            if bes:
                oz["besleme"] = [{k: v for k, v in x.items() if v is not None} for x in bes]
        return oz

    # ------------------------------------------------- çalışma sınırları
    def _sinirlar(self, c: Component, e: dict, op: dict | None) -> list[dict]:
        out: list[dict] = []

        def ekle(parametre, kart, birim, mn=None, mx=None, kaynak=None, pinler=None,
                 kosul=None, not_=None):
            ic = None
            if kart is not None and (mn is not None or mx is not None):
                ic = (mn is None or kart >= mn - 1e-9) and (mx is None or kart <= mx + 1e-9)
            k = {"parametre": parametre, "min": mn, "maks": mx, "birim": birim,
                 "kart_degeri": kart, "sinir_icinde": ic, "kaynak": kaynak}
            if pinler:
                k["pinler"] = pinler
            if kosul:
                k["kosul"] = kosul
            if ic is None:
                k["neden"] = not_ or ("karttaki değer hesaplanamadı" if kart is None
                                      else "sınır verisi yok")
            elif not_:
                k["not"] = not_
            out.append({x: y for x, y in k.items() if y is not None or x == "sinir_icinde"})

        if is_ic(c):
            dev = self.elek.get(c.refdes) or {}
            for s in dev.get("supplies") or []:
                pins = [f"{c.refdes}.{p}" for p in s.get("pins") or []]
                ekle(f"besleme gerilimi ({s.get('name')})", s.get("rail_voltage"), "V",
                     s.get("v_min"), s.get("v_max"), "IC veritabanı (datasheet)", pins,
                     not_=None if s.get("rail_voltage") is not None else
                     {"pin-tanımsız": "kayıtta besleme pini numarası yok ve pin adıyla bulunamadı",
                      "gerilim-bilinmiyor": "besleme rayının gerilimi bilinmiyor",
                      "kılıf-uyuşmazlığı": "kayıttaki pin numaraları bu kılıfta sinyal pini",
                      "pin-veride-yok": "kaynak veride bu pinler yok",
                      "bağlanmamış": "besleme pini hiçbir nete bağlı değil"}.get(
                         s.get("status"), "veri yok"))
            for pf in dev.get("pin_findings") or []:
                if not isinstance(pf, dict):
                    continue
                vmax = pf.get("v_max")
                if vmax is None:
                    continue
                kart = pf.get("rail_v", pf.get("voltage"))
                ekle(f"pin gerilimi ({pf.get('pin')})", kart, "V", None, vmax,
                     "IC veritabanı (datasheet)", [f"{c.refdes}.{pf.get('pin')}"])
            # pin başına datasheet metnindeki aralık / mutlak maksimum ↔ karttaki DC
            from .kontrol import gerilim_araligi
            rec = self.ic_kaydi.get(c.refdes) or {}
            ds_pin = {str(e.get("pin")): e for e in rec.get("pinler") or []
                      if isinstance(e, dict) and e.get("pin") is not None}
            besleme_pin = {str(p) for sp in dev.get("supplies") or [] for p in sp.get("pins") or []}
            for p in c.pins:
                if not p.net or p.net in self.ground or str(p.pin) in besleme_pin:
                    continue
                metin = p.electrical or (ds_pin.get(str(p.pin)) or {}).get("elektriksel")
                if not metin:
                    continue
                vmin, vmax, vabs = gerilim_araligi(metin)
                kart = self._guvenilir_v(p.net)
                ad = f"{p.pin}" + (f" {p.name}" if p.name else "")
                kos = metin if len(metin) <= 160 else metin[:157] + "…"
                if vmin is not None or vmax is not None:
                    ekle(f"pin çalışma aralığı ({ad})", kart, "V", vmin, vmax,
                         "datasheet pin metni", [f"{c.refdes}.{p.pin}"], kosul=kos,
                         not_=None if kart is not None else self._bilinmiyor_nedeni(p.net))
                if vabs is not None:
                    ekle(f"pin mutlak maksimumu ({ad})", abs(kart) if kart is not None else None,
                         "V", None, vabs, "datasheet pin metni", [f"{c.refdes}.{p.pin}"],
                         kosul=kos,
                         not_=None if kart is not None else self._bilinmiyor_nedeni(p.net))
            return out
        t = c.type or ""
        if t in ("Resistor", "ResistorNetwork") and e.get("p_w") is not None:
            ekle("güç", e["p_w"], "W", None, e.get("guc_siniri_w"),
                 "kılıf / BOM güç değeri" if e.get("guc_siniri_w") else None,
                 not_=None if e.get("guc_siniri_w") else "kılıf ve BOM'da güç değeri yok")
        if t == "Capacitor" and e.get("v_dc") is not None:
            ekle("DC gerilim", e["v_dc"], "V", None, e.get("gerilim_degeri_v"),
                 "BOM gerilim değeri" if e.get("gerilim_degeri_v") else None,
                 not_=None if e.get("gerilim_degeri_v") else "BOM'da gerilim değeri yok")
        if t in ("Diode", "LED", "Zener", "TVS"):
            if e.get("i_a"):
                ekle("ileri akım", e["i_a"], "A", None, None, None,
                     not_="IF(max) verisi BOM/IC veritabanında yok")
            if e.get("ters_gerilim_v") is not None:
                ekle("ters gerilim", e["ters_gerilim_v"], "V", None, e.get("vrrm_v"),
                     "BOM/parça açıklaması" if e.get("vrrm_v") else None,
                     not_=None if e.get("vrrm_v") else "VRRM verisi yok")
            hat = next((n for n in c.connected_nets() if n not in self.ground), None)
            if e.get("vrwm_v") and hat in self.v:
                ekle("hat gerilimi (TVS VRWM altında kalmalı)", self.v[hat], "V", None,
                     e["vrwm_v"], "BOM/parça açıklaması")
        if t in ("Inductor", "FerriteBead", "Fuse") and e.get("i_dc_a") is not None:
            mx = e.get("anma_akimi_a") or e.get("doyma_akimi_a")
            ekle("DC akım", e["i_dc_a"], "A", None, mx,
                 "BOM akım değeri" if mx else None,
                 not_=None if mx else "BOM'da anma/doyma akımı yok")
        if t == "Transistor":
            st = self.tr.get(c.refdes) or {}
            opn = st.get("operating_point") or {}
            for k_v, ad in (("v_gs", "VGS"), ("v_ds", "VDS"), ("v_be", "VBE"), ("v_ce", "VCE")):
                if opn.get(k_v) is not None:
                    ekle(ad, opn[k_v], "V", None, None, None,
                         not_="mutlak maksimum datasheet verisi kartta yok (IC veritabanı "
                              "ayrık transistör kaydı içermiyor)")
        return out

    # ------------------------------------------------- beklenen çalışma
    def _beklenen(self, c: Component, e: dict, op: dict | None) -> list[str]:
        s: list[str] = []
        t = c.type or ""
        nets = c.connected_nets()
        if not c.populated:
            s.append("dizilmiyor (DNP): DC testte pedler arası açık devre beklenir")
            return s
        if t in ("Resistor", "ResistorNetwork") and len(nets) == 2:
            r = parse_r(c.value)
            va, vb = self._guvenilir_v(nets[0]), self._guvenilir_v(nets[1])
            if r == 0:
                s.append(f"0 Ω köprü: {nets[0]} ile {nets[1]} aynı potansiyelde; enerjisiz "
                         "ölçümde ≈0 Ω, enerjili uçlar arası ≈0 V")
            elif op and op.get("i_ma") is not None and va is not None and vb is not None:
                s.append(f"{nets[0]}–{nets[1]} arası {_f(op.get('v_drop'), 'V')} düşüm, "
                         f"{_f(op['i_ma'], 'mA')} akım, {_f(op.get('p_mw'), 'mW')} güç")
            if va is not None and vb is not None and r != 0:
                s.append(f"DC testte {nets[0]} ≈ {_f(va, 'V')}, {nets[1]} ≈ {_f(vb, 'V')} ölçülmeli")
            elif r != 0:
                bil = [n for n in nets if self._guvenilir_v(n) is None]
                s.append(f"{', '.join(bil)} entegre çıkışı/sinyal tarafından sürülür — "
                         "statik DC beklentisi yok, çalışma sırasında ölçülmeli")
        elif t == "Capacitor" and len(nets) == 2:
            if e.get("v_dc") is not None:
                s.append(f"DC'de akım akmaz; uçlar arası {_f(e['v_dc'], 'V')}"
                         + (f" (gerilim değeri {_f(e['gerilim_degeri_v'], 'V')})"
                            if e.get("gerilim_degeri_v") else ""))
            if e.get("rc"):
                s.append(f"{e['rc']['direnc']} ile RC: fc ≈ {_f(e['rc']['fc_hz'], 'Hz')}")
        elif t in ("Diode", "LED", "Zener", "TVS"):
            if e.get("i_a"):
                s.append(f"iletimde: {_f(e['i_a'] * 1e3, 'mA')} akım"
                         + (f", VF ≈ {_f(e['vf_model_v'], 'V')}" if e.get("vf_model_v") else ""))
            elif e.get("durum"):
                s.append(str(e["durum"]))
            if e.get("ters_gerilim_v"):
                s.append(f"tıkamada: {_f(e['ters_gerilim_v'], 'V')} ters gerilim")
        elif t == "Transistor":
            st = self.tr.get(c.refdes) or {}
            if st.get("label"):
                s.append(f"{st['label']}" + (f": {st['evidence']}" if st.get("evidence") else ""))
            opn = st.get("operating_point") or {}
            if opn:
                s.append("statik DC: " + ", ".join(f"{k.upper().replace('_', '')}={_f(v, 'V')}"
                                                     for k, v in opn.items() if v is not None))
        elif is_ic(c):
            dev = self.elek.get(c.refdes) or {}
            for sp in dev.get("supplies") or []:
                if sp.get("rail_voltage") is not None and sp.get("nets"):
                    aralik = (f"{_f(sp.get('v_min'), 'V')}–{_f(sp.get('v_max'), 'V')}"
                              if sp.get("v_min") is not None or sp.get("v_max") is not None
                              else "aralık bilinmiyor")
                    s.append(f"{sp.get('name')} ({', '.join(sp['nets'])}) = "
                             f"{_f(sp['rail_voltage'], 'V')}; datasheet {aralik} → {sp.get('status')}")
            for kn in self.op_ops.get(c.refdes, {}).get("channels") or []:
                g = (kn.get("gain") or {})
                s.append(f"{kn.get('label') or kn.get('config')}"
                         + (f", kazanç {g.get('formula')} = {g.get('v_per_v')} V/V" if g.get("v_per_v") else "")
                         + (f", fc ≈ {_f(kn.get('cutoff_hz'), 'Hz')}" if kn.get("cutoff_hz") else ""))
            for reg in self.regs:
                if reg.get("refdes") == c.refdes:
                    for out in reg.get("outputs") or []:
                        tk = next((k for k in self.tol if k.get("rail") == out and
                                   k.get("entegre") == c.refdes), None)
                        s.append(f"{', '.join(reg.get('inputs') or ['?'])} → {out} "
                                 f"({_f(self.v.get(out), 'V')})"
                                 + (f"; tolerans {_f(tk['min'], 'V')}–{_f(tk['max'], 'V')}"
                                    if tk else ""))
        return s

    def _guven(self, c: Component, d: dict) -> str:
        if not c.role and not d.get("blok"):
            return "düşük"
        from .topology import is_generic_role
        if is_generic_role(c.role) or (is_ic(c) and (d.get("datasheet") or {}).get("durum") != "kayıt var"):
            return "orta"
        return "yüksek"

    # ------------------------------------------------------- raylar
    def raylar(self) -> list[dict]:
        ic_bes: dict[str, list[str]] = {}
        for ref, dev in self.elek.items():
            for s in dev.get("supplies") or []:
                for n in s.get("nets") or []:
                    ic_bes.setdefault(n, []).append(f"{ref} ({s.get('name')})")
        reg_out = {o: r for r in self.regs for o in r.get("outputs") or []}
        tolr = {k.get("rail"): k for k in self.tol if k.get("tur") == "regülatör çıkışı"}
        # referans bölücüsünün çıktığı ray (entegre pininin neti) — hesaplanan
        # değer ad nominalinin yerine beklenen değer olur
        for k in self.tol:
            if k.get("tur") != "referans bölücüsü":
                continue
            c = self.b.components.get(k.get("entegre") or "")
            p = next((q for q in (c.pins if c else []) if q.name == k.get("pin") and q.net), None)
            if p is not None and p.net in self.rails:
                tolr.setdefault(p.net, k)
        yuk = {x.get("net"): x for x in (self.a.get("electrical") or {}).get("rail_budget") or []
               if isinstance(x, dict)}
        pasif_yuk = {x.get("net"): x for x in (self.a.get("net_values") or {}).get("rails") or []
                     if isinstance(x, dict)}
        out = []
        netler = sorted(set(self.rails) | self.ground)
        for n in netler:
            r = self.rails.get(n) or {}
            v = r.get("voltage") if n not in self.ground else 0.0
            tur = ("toprak" if n in self.ground else
                   "negatif besleme" if isinstance(v, (int, float)) and v < 0 else
                   "referans" if re.search(r"REF", n, re.I) else "pozitif besleme")
            e: dict = {"net": n, "tur": tur, "nominal_v": v}
            if n not in self.ground:
                e["gerilim_kaynagi"] = r.get("voltage_source")
            kaynak = list(r.get("sources") or [])
            uret = [x for x in r.get("produced_by") or [] if x not in kaynak]
            if uret:
                e["uretici"] = uret
            if kaynak:
                e["dis_kaynak"] = kaynak
            if n in reg_out:
                e["regulator"] = reg_out[n].get("refdes")
            if n in tolr:
                k = tolr[n]
                e["tolerans_v"] = [k.get("min"), k.get("max")]
                if k.get("hesap"):
                    e["tolerans_hesabi"] = k.get("hesap")
                if isinstance(k.get("nominal"), (int, float)) and isinstance(v, (int, float)) \
                        and abs(k["nominal"] - v) > max(0.005 * abs(v), 0.005):
                    e["hesap_v"] = k["nominal"]          # ad nominali değil, devre hesabı
            pins = []
            net = self.b.net(n)
            if net:
                for ref, p in net.connections:
                    c = self.b.components.get(ref)
                    if c is not None and is_ic(c):
                        pins.append(f"{ref}.{p}")
            e["ic_sayisi"] = len({p.split(".")[0] for p in pins})
            if n not in self.ground:
                e["ic_pinleri"] = pins[:_AZAMI_RAY_PINI] + (
                    [f"(+{len(pins) - _AZAMI_RAY_PINI})"] if len(pins) > _AZAMI_RAY_PINI else [])
                if r.get("consumers"):
                    e["tuketiciler"] = r["consumers"]
                e["dekuplaj_kondansatoru"] = r.get("decoupling_caps", 0)
            if n in yuk:
                y = yuk[n]
                e["entegre_yuku_ma"] = {k: y.get(k) for k in ("i_typ_ma", "i_max_ma", "capacity_ma")
                                        if y.get(k) is not None}
            if n in pasif_yuk and pasif_yuk[n].get("i_static_ma") is not None:
                e["pasif_yuk_ma"] = pasif_yuk[n]["i_static_ma"]
            # tespit kanıtları
            tespit = []
            nc = self.b.nets[n].net_class if n in self.b.nets else None
            if nc in ("power", "ground"):
                tespit.append("net sınıfı")
            if n in reg_out:
                tespit.append("regülatör çıkışı")
            if kaynak:
                tespit.append("konnektör girişi")
            if n in ic_bes:
                tespit.append("datasheet besleme pini")
            if net and any(self._pintype(ref, p) in ("power_in", "power_out")
                           for ref, p in net.connections):
                tespit.append("pin tipi")
            if parse_voltage(n) is not None:
                tespit.append("net adı")
            e["tespit"] = tespit
            if n in ic_bes:
                e["datasheet_besleme_pinleri"] = ic_bes[n][:_AZAMI_RAY_PINI]
            # uyarılar
            uy = []
            if n not in self.ground:
                vad = parse_voltage(n)
                if vad is not None and isinstance(v, (int, float)) and \
                        r.get("voltage_source") not in (None, "net-adı", "ray-adı") and \
                        abs(vad - v) > max(0.05 * abs(vad), 0.05):
                    uy.append(f"ad {vad:g} V diyor, hesap {v:g} V ({r.get('voltage_source')})")
                if r.get("voltage_source") in ("net-adı", "ray-adı") and not uret and not kaynak:
                    uy.append("gerilim yalnız net adından; üreten eleman bulunamadı")
                if e.get("ic_sayisi") and not r.get("decoupling_caps"):
                    uy.append("rayda entegre pini var ama dekuplaj kondansatörü bulunamadı")
                for ref, dev in self.elek.items():
                    for s in dev.get("supplies") or []:
                        if n in (s.get("nets") or []) and s.get("status") in ("AŞIM", "düşük"):
                            uy.append(f"{ref} {s.get('name')}: {s.get('status')} "
                                      f"(datasheet {_f(s.get('v_min'), 'V')}–{_f(s.get('v_max'), 'V')})")
                if "entegre_yuku_ma" in e:
                    y = e["entegre_yuku_ma"]
                    if y.get("capacity_ma") and y.get("i_max_ma") and y["i_max_ma"] > y["capacity_ma"]:
                        uy.append(f"azami yük {y['i_max_ma']:g} mA > kapasite {y['capacity_ma']:g} mA")
            e["uyarilar"] = uy
            out.append(e)
        return out

    def _pintype(self, ref, pin):
        return self.pin_bilgisi(ref, pin)[1]

    # ------------------------------------------------------- iddialar
    def iddialar(self) -> list[dict]:
        out: list[dict] = []

        def ekle(tur, metin, dayanak, refs, guven="yüksek", hesap=None):
            k = {"tur": tur, "metin": metin, "dayanak": dayanak,
                 "refs": list(dict.fromkeys(x for x in refs if x)), "guven": guven}
            if hesap:
                k["hesap"] = hesap
            out.append(k)

        for reg in self.regs:
            ref = reg.get("refdes")
            for o in reg.get("outputs") or []:
                tk = next((k for k in self.tol if k.get("rail") == o and k.get("entegre") == ref), None)
                metin = (f"{ref} ({reg.get('part_number') or '?'}) "
                         f"{', '.join(reg.get('inputs') or ['?'])} girişinden {o} rayını üretir"
                         + (f" ({_f(self.v.get(o), 'V')})" if self.v.get(o) is not None else ""))
                refs = [ref, o, *(reg.get("inputs") or [])]
                if tk:
                    metin += f"; {tk.get('formul')}: nominal {_f(tk.get('nominal'), 'V')}, " \
                             f"en kötü durum {_f(tk.get('min'), 'V')}–{_f(tk.get('max'), 'V')}"
                    refs += list((tk.get("elemanlar") or {}).values())
                ekle("regülatör", metin, "netlist+datasheet" if tk else "netlist", refs,
                     hesap=tk.get("hesap") if tk else None)
        for ref, dev in sorted(self.op_ops.items()):
            for kn in dev.get("channels") or []:
                nets = kn.get("nets") or {}
                pins = kn.get("pins") or {}
                g = kn.get("gain") or {}
                el = kn.get("elements") or {}
                parca = [x.split(" ")[0] for v in el.values() for x in (v or [])]
                metin = (f"{ref}{kn.get('channel') or ''} {kn.get('label') or kn.get('config')}: "
                         f"IN+ {nets.get('in_p')}, IN− {nets.get('in_n')}, çıkış {nets.get('out')}"
                         + (f"; kazanç {g.get('formula')} = {g.get('v_per_v')} V/V" if g.get("v_per_v") else "")
                         + (f"; fc ≈ {_f(kn.get('cutoff_hz'), 'Hz')}" if kn.get("cutoff_hz") else ""))
                ekle("op-amp katı", metin, "netlist", [ref, *nets.values(),
                     *(f"{ref}.{p}" for p in pins.values() if p), *parca],
                     hesap=kn.get("evidence"))
        for ref, st in sorted(self.tr.items()):
            el = st.get("elements") or {}
            parca = [str(v).split(" ")[0] for v in el.values() if v]
            yuk = (st.get("load") or {}).get("refdes")
            metin = (f"{ref} {st.get('label') or st.get('config')}"
                     + (f", sürücü neti {st['drive_net']}" if st.get("drive_net") else "")
                     + (f", yük {yuk}" if yuk else "")
                     + (f" — {st['evidence']}" if st.get("evidence") else ""))
            ekle("transistör katı", metin, "netlist", [ref, st.get("drive_net"), yuk, *parca],
                 guven="orta" if st.get("polarity_source") not in ("parça-no", "ic-db") else "yüksek")
        out += self._toplama_dugumleri()
        out += self._korumali_girisler()
        # atıf denetimi
        for k in out:
            k["refs"] = [r for r in k["refs"] if self._atif_var(r)] or k["refs"]
        return out

    def _atif_var(self, r: str) -> bool:
        if r in self.b.components or r in self.b.nets:
            return True
        if "." in r:
            ref, pin = r.split(".", 1)
            c = self.b.components.get(ref)
            return bool(c and any(str(p.pin) == pin for p in c.pins))
        return False

    def _surulen_netler(self) -> set[str]:
        """Entegre/regülatör çıkışının sürdüğü netler (yüksek empedans değil)."""
        if hasattr(self, "_surulen"):
            return self._surulen
        s: set[str] = set()
        self._surulen = s
        for d in self.op_ops.values():
            for kn in d.get("channels") or []:
                if (kn.get("nets") or {}).get("out"):
                    s.add(kn["nets"]["out"])
        for r in self.regs:
            s.update(r.get("outputs") or [])
        for c in self.b.components.values():
            if is_ic(c):
                for p in c.pins:
                    if p.net and (p.pintype or "").lower() in ("output", "power_out"):
                        s.add(p.net)
        return s

    def _belirsiz_netler(self) -> set[str]:
        """Entegre çıkışının sürdüğü netler ve onlara dirençle (ray/toprak
        üzerinden geçmeden) bağlı netler: statik DC çözümün değeri burada
        gerçek değildir (çözüm entegre çıkışını yüksek empedans sayar)."""
        if hasattr(self, "_belirsiz"):
            return self._belirsiz
        sabit = self.ground | self.power | set(self.rails)
        komsu: dict[str, set[str]] = {}
        for c in self.b.components.values():
            if c.populated and (c.type or "") in ("Resistor", "Inductor", "FerriteBead") and \
                    len(c.connected_nets()) == 2:
                a, b = c.connected_nets()
                komsu.setdefault(a, set()).add(b)
                komsu.setdefault(b, set()).add(a)
        bas = {n for n in self._surulen_netler() if n not in sabit}
        gorulen, yigin = set(bas), list(bas)
        while yigin:
            n = yigin.pop()
            for m in komsu.get(n, ()):
                if m not in gorulen and m not in sabit:
                    gorulen.add(m)
                    yigin.append(m)
        self._belirsiz = gorulen
        return gorulen

    def _guvenilir_v(self, n: str, surulen: set[str] | None = None) -> float | None:
        """Gerilim yalnız entegre çıkışının etkilemediği (ya da ray olan) nette."""
        if n not in self.v:
            return None
        if n in self.ground or n in self.rails or n in self.power:
            return self.v[n]
        return None if n in self._belirsiz_netler() else self.v[n]

    def _bilinmiyor_nedeni(self, n: str) -> str:
        if n in self.rails:
            return "ray gerilimi bilinmiyor (entegrenin kendi ürettiği/adında gerilim olmayan ray)"
        if n in self._surulen_netler():
            return "entegre çıkışı sürer — statik DC çözümde bilinmiyor"
        if n in self._belirsiz_netler():
            return "entegre çıkışına dirençle bağlı — statik DC çözümde bilinmiyor"
        return "net gerilimi statik DC çözümde bulunamadı (sinyal hattı)"

    def _kesin_v(self, n: str) -> float | None:
        """Yalnız sabit kaynaklı gerilim (toprak, ray): süperpozisyon sayısı için."""
        if n in self.ground:
            return 0.0
        if n in self.rails or n in self.power:
            return self.v.get(n)
        return None

    def _toplama_dugumleri(self) -> list[dict]:
        """Yalnız direnç + yüksek empedanslı entegre girişi + kondansatörden oluşan
        düğümler: V = Σ (Gᵢ/ΣG)·Vᵢ (süperpozisyon; entegre girişi akım çekmez)."""
        out = []
        surulen = self._surulen_netler()
        for n in sorted(self.b.nets):
            if n in self.ground or n in self.power or n in self.rails or n in surulen:
                continue
            net = self.b.nets[n]
            dirs, ic_pin, engel = [], [], False
            for ref, pin in net.connections:
                c = self.b.components.get(ref)
                if c is None or not c.populated:
                    continue
                t = c.type or ""
                if t == "Resistor" and len(c.connected_nets()) == 2:
                    r = parse_r(c.value)
                    if r is None or r <= 0.5:
                        engel = True
                        break
                    diger = next(x for x in c.connected_nets() if x != n)
                    dirs.append((ref, r, diger))
                elif t == "Capacitor" or t in _MEKANIK:
                    continue
                elif is_ic(c):
                    pt = (self._pintype(ref, pin) or "").lower()
                    if pt in ("output", "power_out", "open_collector", "open_drain",
                              "bidirectional", "tri_state", "power_in"):
                        engel = True
                        break
                    ad = (self.pin_bilgisi(ref, pin)[0] or "").upper()
                    if re.fullmatch(r"(V?OUT\w*|OUT[A-D]?|Q\d*|TXD?|DO|SDO|MISO)", ad):
                        engel = True
                        break
                    ic_pin.append(f"{ref}.{pin}")
                else:
                    engel = True
                    break
            if engel or len(dirs) < 2 or not ic_pin:
                continue
            g_top = sum(1 / r for _x, r, _d in dirs)
            terimler, sayi, bilinen = [], 0.0, True
            for ref, r, d in dirs:
                k = (1 / r) / g_top
                vd = self._kesin_v(d)
                if d in self.ground:
                    continue
                terimler.append(f"{k:.4g}·V({d})")
                if vd is None:
                    bilinen = False
                else:
                    sayi += k * vd
            if not terimler:
                continue
            kollar = ", ".join(f"{ref} {_ohm(r)} → {d}" for ref, r, d in dirs)
            tur = "toplama düğümü" if len(dirs) >= 3 else "bölücü düğümü"
            metin = (f"{n} {len(dirs)} kollu {tur} ({kollar}); entegre girişi "
                     f"{', '.join(ic_pin)} akım çekmediği için V({n}) = " + " + ".join(terimler)
                     + (f" ≈ {_f(sayi, 'V')}" if bilinen else ""))
            hesap = (f"ΣG = {' + '.join(f'1/{_ohm(r)}' for _x, r, _d in dirs)} = "
                     f"{_f(g_top, 'S')}; kᵢ = Gᵢ/ΣG"
                     + ("" if bilinen else "; sayısal değer için diğer uç gerilimleri "
                        "sabit kaynaklı değil (formül geçerli)"))
            out.append({"tur": tur, "metin": metin, "dayanak": "netlist+hesap",
                        "refs": [n, *(x for x, _r, _d in dirs), *(d for _x, _r, d in dirs), *ic_pin],
                        "guven": "yüksek" if bilinen else "orta", "hesap": hesap})
        return out

    def _korumali_girisler(self) -> list[dict]:
        """Entegre girişine seri direnç + toprağa C ve/veya kenetleme diyotu."""
        out = []
        for n in sorted(self.b.nets):
            if n in self.ground or n in self.power:
                continue
            net = self.b.nets[n]
            seri, cap, kenet, ic_pin = [], [], [], []
            for ref, pin in net.connections:
                c = self.b.components.get(ref)
                if c is None or not c.populated:
                    continue
                t = c.type or ""
                if is_ic(c):
                    ad, pt = self.pin_bilgisi(ref, pin)
                    if (pt or "").lower() in ("input", "passive", "") or "adc" in (ad or "").lower():
                        ic_pin.append(f"{ref}.{pin}")
                    continue
                if len(c.pins) > 3:
                    continue
                diger = [x for x in c.connected_nets() if x != n]
                if t == "Resistor" and len(diger) == 1 and diger[0] not in self.ground:
                    seri.append((ref, c.value, diger[0]))
                elif t == "Capacitor" and len(diger) == 1 and diger[0] in self.ground:
                    cap.append((ref, c.value))
                elif t in ("Diode", "Zener", "TVS") and len(diger) == 1 and \
                        (diger[0] in self.ground or diger[0] in self.power):
                    kenet.append((ref, c.value, diger[0]))
            if len(seri) != 1 or not ic_pin or not (cap or kenet):
                continue
            rref, rval, kaynak = seri[0]
            parcalar = [f"seri {rref} ({rval})"]
            hesap = None
            if cap:
                parcalar.append(f"toprağa {cap[0][0]} ({cap[0][1]})")
                rv, cv = parse_r(rval), parse_c(cap[0][1])
                if rv and cv:
                    fc = 1 / (2 * 3.141592653589793 * rv * cv)
                    hesap = f"fc = 1/(2π·R·C) = 1/(2π·{_ohm(rv)}·{_f(cv, 'F')}) = {_f(fc, 'Hz')}"
            for k in kenet:
                parcalar.append(f"{'toprağa' if k[2] in self.ground else k[2] + ' rayına'} "
                                f"kenetleme {k[0]} ({k[1]})")
            metin = (f"{kaynak} → {n} → {', '.join(ic_pin)}: korumalı/süzgeçli giriş — "
                     + ", ".join(parcalar)
                     + (f"; {hesap.split(' = ')[-1]} kesim" if hesap else ""))
            out.append({"tur": "korumalı giriş", "metin": metin, "dayanak": "netlist+hesap" if hesap else "netlist",
                        "refs": [kaynak, n, rref, *(x[0] for x in cap), *(x[0] for x in kenet), *ic_pin],
                        "guven": "yüksek", **({"hesap": hesap} if hesap else {})})
        return out

    # ------------------------------------------------------- veri kalitesi
    def veri_kalitesi(self) -> dict:
        b = self.b
        comps = list(b.components.values())
        ics = [c for c in comps if is_ic(c)]
        pasif = [c for c in comps if (c.type or "") in ("Resistor", "Capacitor", "Inductor",
                                                         "FerriteBead")]
        uy: list[dict] = []

        def ekle(kod, metin, liste):
            if liste:
                uy.append({"kod": kod, "metin": metin, "adet": len(liste),
                           "ornekler": sorted(liste)[:20]})

        ekle("DEGER_YOK", "değeri bilinmeyen pasif — hesaplara girmez",
             [c.refdes for c in pasif if not c.value])
        ekle("DEGER_MPN", "değeri üretici parça numarasından çözülen pasif",
             [c.refdes for c in pasif if str(c.extra.get("value_source") or "").startswith("mpn")])
        if b.have_bom:
            ekle("BOM_YOK", "BOM'da bulunmayan parça — parça no/üretici/açıklama boş",
                 [c.refdes for c in comps if not c.extra.get("in_bom")
                  and (c.type or "") not in _MEKANIK])
            ekle("MPN_YOK_ENTEGRE", "üretici parça numarası olmayan entegre — IC bilgisi aranamaz",
                 [c.refdes for c in ics if not c.manufacturer_pn])
        ekle("IC_KAYDI_YOK", "IC veritabanında kaydı olmayan entegre — datasheet denetimleri yapılamaz",
             [r for r, rec in self.ic_kaydi.items() if not rec])
        ic_pin = [(c.refdes, p) for c in ics for p in c.pins if p.net]
        ekle("PIN_TIPI_YOK", "pin tipi bilinmeyen entegre pini (ilk 20)",
             [f"{r}.{p.pin}" for r, p in ic_pin if not p.pintype])
        un = (self.a.get("signal_review") or {}).get("unconnected_pins") or []
        ekle("BOSTA_PIN", "hiçbir nete bağlı olmayan entegre pini",
             [f"{u.get('refdes')}.{u.get('pin')}" if isinstance(u, dict) else str(u) for u in un])
        tek = [n for n, x in b.nets.items() if len(x.connections) == 1]
        ekle("TEK_BAGLANTILI_NET", "tek bağlantılı net (açık uç / test noktası / eksik bağlantı)", tek)
        ekle("DNP", "dizilmeyen parça", [c.refdes for c in comps if not c.populated])
        gerilimli = sum(1 for n in b.nets if n in self.v)

        def oran(a, t):
            return {"var": a, "toplam": t, "yuzde": round(100.0 * a / t, 1) if t else None}
        return {
            "tamamlik": {
                "degeri_bilinen_pasif": oran(sum(1 for c in pasif if c.value), len(pasif)),
                "ic_kaydi_olan_entegre": oran(sum(1 for rec in self.ic_kaydi.values() if rec),
                                              len(ics)),
                "pin_tipi_bilinen_entegre_pini": oran(sum(1 for _r, p in ic_pin if p.pintype),
                                                      len(ic_pin)),
                "gerilimi_bilinen_net": oran(gerilimli, len(b.nets)),
                **({"bomda_olan_parca": oran(sum(1 for c in comps if c.extra.get("in_bom")),
                                             len(comps))} if b.have_bom else {}),
            },
            "uyarilar": uy,
            "donusturucu_uyarilari": list(b.warnings or []),
        }

    # ------------------------------------------------------- kart özeti
    def ozet(self, parcalar: dict, raylar: list, iddialar: list) -> dict:
        b = self.b
        comps = list(b.components.values())
        ics = sorted((c for c in comps if is_ic(c)), key=lambda c: c.refdes)
        blk = self.a.get("bloklama") or {}
        alt = blk.get("alt_sistemler") or {}
        refs_tum: list[str] = []

        def bolum(metin, refs):
            refs = [r for r in dict.fromkeys(refs) if r]
            refs_tum.extend(refs)
            return {"metin": metin, "refs": refs}

        sayim = {}
        for c in comps:
            sayim[_kategori(c)] = sayim.get(_kategori(c), 0) + 1
        ana = [c for c in ics if (c.type or "") in ("MCU", "FPGA", "CPU", "DSP", "SoC", "Driver",
                                                    "ADC", "DAC", "Regulator", "OpAmp")]
        ana_txt = "; ".join(f"{c.refdes} {c.manufacturer_pn or c.value or ''} ({c.type})".strip()
                            for c in (ana or ics)[:8])
        yonetici = (f"{b.name}: {len(comps)} parça ("
                    + ", ".join(f"{v} {k}" for k, v in sorted(sayim.items(), key=lambda x: (-x[1], x[0])))
                    + f"), {len(b.nets)} net, {len(blk.get('bloklar') or b.circuits)} işlevsel blok. "
                    + (f"Alt sistemler: {', '.join(f'{k} ({len(v)})' for k, v in alt.items())}. "
                       if alt else "")
                    + (f"Ana entegreler: {ana_txt}." if ana_txt else ""))
        teknik_satir = []
        for bl in (blk.get("bloklar") or [])[:40]:
            cek = [r for r in bl.get("cekirdek") or [] if r not in (bl.get("ad") or "")]
            teknik_satir.append(f"{bl.get('ad')}" + (f" [{', '.join(cek)}]" if cek else "")
                                + f" — {len(bl.get('uyeler') or {})} parça")
        teknik = "; ".join(teknik_satir) or "; ".join(c.name for c in b.circuits[:40])
        # güç mimarisi: kaynak → (eleman) → ray
        gm = []
        for e in self.pt_edges:
            gm.append(f"{e.get('from')} →[{e.get('via')}]→ {e.get('to')}")
        ray_txt = ", ".join(f"{r['net']} {_f(r['nominal_v'], 'V')} ({r.get('ic_sayisi', 0)} entegre)"
                            for r in raylar if r["tur"] != "toprak")
        guc = ((("Güç yolu: " + "; ".join(gm) + ". ") if gm else "")
               + (f"Raylar: {ray_txt}." if ray_txt else "Güç rayı bulunamadı."))
        guc_refs = [e.get("via") for e in self.pt_edges] + [r["net"] for r in raylar]
        # sinyal zinciri
        zin = [c for c in (self.a.get("signal_chains") or {}).get("chains") or [] if isinstance(c, dict)]
        sz = []
        for z in zin[:15]:
            sz.append(f"{z.get('from')} ({z.get('from_net')}) → {', '.join(z.get('reaches') or [])}"
                      + (" [KOPUK]" if z.get("broken") else ""))
        akis = [x for x in blk.get("sinyal_akisi") or [] if x.get("tur") != "güç"]
        for x in akis[:15]:
            if x.get("kaynak"):
                yol = f"{x.get('kaynak')} → {x.get('hedef')}"
            else:
                yol = " ↔ ".join(x.get("bloklar") or [])
            sz.append(f"{yol} ({', '.join(x.get('netler') or [])})")
        op_k = [k["metin"] for k in iddialar if k["tur"] == "op-amp katı"][:6]
        sinyal = "; ".join(sz + op_k) or "sinyal zinciri bulunamadı"
        # arayüzler
        sis = self.a.get("sistem_analizi") or {}
        ar = []
        for k in sis.get("konnektorler") or []:
            pins = k.get("pinler") or []
            guc_p = [p["net"] for p in pins if p.get("yon") == "güç" and p.get("net")]
            sin = [p["net"] for p in pins if p.get("yon") not in ("güç", "toprak") and p.get("net")]
            ar.append(f"{k.get('konnektor')} ({len(pins)} pin"
                      + (f"; güç: {', '.join(dict.fromkeys(guc_p))}" if guc_p else "")
                      + (f"; sinyal: {', '.join(list(dict.fromkeys(sin))[:8])}"
                         + (" …" if len(set(sin)) > 8 else "") if sin else "") + ")")
        for itf in (self.a.get("buses") or {}).get("interfaces") or []:
            if isinstance(itf, dict) and itf.get("comm"):
                ar.append(f"{itf.get('type')}: {', '.join(itf.get('members') or [])}")
        arayuz = "; ".join(ar) or "dış arayüz bulunamadı"
        # test önerileri: her ray/referans için beklenen değer (doğrulanmış
        # raylarla AYNI sayı: hesaplanan değer varsa o, yoksa nominal) —
        # açılış sırası içinde, ray adı bir kez yazılır
        test = []
        tps = [(r["net"], r) for r in raylar if r["tur"] != "toprak"]

        def beklenen(n: str) -> str:
            r = next((x for _n, x in tps if _n == n), None)
            if r is None:
                return n
            v = r.get("hesap_v", r.get("nominal_v"))
            if not isinstance(v, (int, float)):
                return n
            t = f"{n}: {_f(v, 'V')}"
            if r.get("tolerans_v"):
                t += f" ({_f(r['tolerans_v'][0], 'V')}–{_f(r['tolerans_v'][1], 'V')})"
            net = b.net(n)
            tp = [x for x, _p in (net.connections if net else []) if b.components.get(x)
                  and b.components[x].type == "TestPoint"]
            return t + (f" @ {tp[0]}" if tp else "")
        sira = (sis.get("guc_siralamasi") or {}).get("kademeler") or {}
        sirali = [n for _k, v in sira.items() for n in v]
        if sira:
            test.append("Rayları açılış sırasıyla ölçün: " + " → ".join(
                " / ".join(beklenen(n) for n in v)
                for _k, v in sorted(sira.items(), key=lambda x: int(x[0]))))
        for n, r in tps:
            if n not in sirali and beklenen(n) != n:
                test.append(beklenen(n))
        for rz in (sis.get("guc_siralamasi") or {}).get("reset_zinciri") or []:
            test.append(f"{rz.get('denetleyici')} {rz.get('izlenen')} izliyor: reset çıkışı "
                        + ", ".join(c.get("net") or "?" for c in rz.get("cikislar") or []))
        test_txt = "; ".join(test) or "test önerisi üretilemedi"
        # riskler
        rs, rs_refs = [], []
        for bg in (self.a.get("tasarim_dogrulama") or {}).get("bulgular") or []:
            if isinstance(bg, dict) and bg.get("seviye") in ("hata", "uyarı"):
                rs.append(f"[{bg.get('seviye')}] {bg.get('mesaj') or bg.get('metin')}")
                rs_refs += bg.get("parcalar") or []
        for r in raylar:
            for u in r.get("uyarilar") or []:
                rs.append(f"[ray] {r['net']}: {u}")
                rs_refs.append(r["net"])
        for t in sis.get("termal") or []:
            if isinstance(t, dict) and t.get("uyari"):
                rs.append(f"[termal] {t.get('eleman')}: {t['uyari']}")
                rs_refs.append(t.get("eleman"))
        risk = rs[:25] if rs else ["deterministik denetimlerde hata/uyarı yok"]

        ozet = {
            "yonetici_ozeti": bolum(yonetici, [c.refdes for c in (ana or ics)[:8]]),
            "teknik": bolum(teknik, [r for bl in (blk.get("bloklar") or [])[:40]
                                     for r in bl.get("cekirdek") or []]),
            "guc_mimarisi": bolum(guc, guc_refs),
            "sinyal_zinciri": bolum(sinyal, [z.get("from", "").split(".")[0] for z in zin[:15]]),
            "arayuzler": bolum(arayuz, [k.get("konnektor") for k in sis.get("konnektorler") or []]),
            "test_onerileri": bolum(test_txt, [n for n, _r in tps]),
            "riskler": {"maddeler": risk, "refs": [r for r in dict.fromkeys(rs_refs) if r]},
        }
        refs_tum.extend(ozet["riskler"]["refs"])
        bilinmeyen = sorted({r for r in refs_tum if not self._atif_var(r)})
        idd_bilinmeyen = sorted({r for k in iddialar for r in k["refs"] if not self._atif_var(r)})
        ozet["kod_dogrulama"] = {
            "bilinmeyen_atif": bilinmeyen,
            "iddialarda_bilinmeyen_atif": idd_bilinmeyen,
            "iddia_sayisi": len(iddialar),
            "gecti": not bilinmeyen and not idd_bilinmeyen,
        }
        ozet["yazan"] = "pcbai (deterministik — yalnız analiz bölümlerinden)"
        return ozet


def analyze_kart_dosyasi(board: Board) -> dict:
    """Beş bölümü üretir ve ``board.analysis``e yazar."""
    # analog zincir sayıları (kazanç, kutuplar, ADC tam skalası) bütün
    # analizler bittikten sonra çıkarılır — kart özeti de bunları okur
    from .signalchain import isle_analog
    isle_analog(board)
    # I2C pull-up hükmü sayılarla (Rp(min), Cb(maks)) — tasarım doğrulamasıyla tutarlı
    from .buses import td_pullup_esitle
    td_pullup_esitle(board)
    k = _Kurucu(board)
    parcalar = k.parcalar()
    raylar = k.raylar()
    iddialar = k.iddialar()
    vk = k.veri_kalitesi()
    ozet = k.ozet(parcalar, raylar, iddialar)
    # kartın ve blokların gerçek işlevi (yalnız analizlerden, kanıtlı)
    from . import kart_islevi
    kart, bloklar = kart_islevi.hesapla(k, iddialar)
    bilinmeyen = sorted({r for x in [kart, *kart.get("yetenekler", []), *bloklar]
                         for r in x.get("refs", []) if not k._atif_var(r)})
    ozet["yonetici_ozeti"]["metin"] = kart["metin"].split(". ")[0].rstrip(".") + ". " + \
        ozet["yonetici_ozeti"]["metin"]
    ozet = {"kart_islevi": kart, **ozet, "blok_islevleri": bloklar}
    kd = ozet["kod_dogrulama"]
    kd["islevlerde_bilinmeyen_atif"] = bilinmeyen
    kd["gecti"] = kd["gecti"] and not bilinmeyen
    from .eleman import _yuvarla
    board.analysis["parca_dosyalari"] = _yuvarla(parcalar)
    board.analysis["dogrulanmis_raylar"] = _yuvarla(raylar)
    board.analysis["devre_iddialari"] = iddialar
    board.analysis["veri_kalitesi"] = vk
    board.analysis["kart_ozeti"] = ozet
    return ozet


BOLUMLER = ("kart_ozeti", "veri_kalitesi", "dogrulanmis_raylar", "devre_iddialari",
            "parca_dosyalari")


# ------------------------------------------------------------- metinler
_OZET_BASLIK = (("yonetici_ozeti", "Yönetici özeti"), ("teknik", "Teknik (bloklar)"),
                ("guc_mimarisi", "Güç mimarisi"), ("sinyal_zinciri", "Sinyal zinciri"),
                ("arayuzler", "Arayüzler"), ("test_onerileri", "Test önerileri"))


def ozet_metni(oz: dict | None) -> list[str]:
    if not oz:
        return ["Kart özeti yok — kartı yeniden işleyin."]
    s = []
    ki = oz.get("kart_islevi") or {}
    if ki.get("metin"):
        t = ki.get("kart_turu") or {}
        s += ["▶ Kartın işlevi" + (f" (güven: {t.get('guven')})" if t.get("guven") else ""),
              f"   {ki['metin']}", ""]
    for k, baslik in _OZET_BASLIK:
        b = oz.get(k) or {}
        if b.get("metin"):
            s += [f"▶ {baslik}", f"   {b['metin']}", ""]
    if oz.get("blok_islevleri"):
        s.append("▶ Blokların işlevi")
        s += [f"   • {b['ad']}: {b['islev']}" for b in oz["blok_islevleri"]]
        s.append("")
    r = oz.get("riskler") or {}
    if r.get("maddeler"):
        s.append("▶ Riskler")
        s += [f"   • {m}" for m in r["maddeler"]]
    kd = oz.get("kod_dogrulama") or {}
    s.append("")
    s.append(f"Kod doğrulaması: {'GEÇTİ' if kd.get('gecti') else 'KALDI'} — "
             f"{kd.get('iddia_sayisi', 0)} devre iddiası, bilinmeyen atıf: "
             f"{', '.join(kd.get('bilinmeyen_atif') or []) or 'yok'}")
    return s


def veri_kalitesi_metni(vk: dict | None) -> list[str]:
    if not vk:
        return ["Veri kalitesi raporu yok."]
    s = ["VERİ KALİTESİ — kapsam:"]
    ad = {"degeri_bilinen_pasif": "değeri bilinen pasif",
          "ic_kaydi_olan_entegre": "IC veritabanı kaydı olan entegre",
          "pin_tipi_bilinen_entegre_pini": "pin tipi bilinen entegre pini",
          "gerilimi_bilinen_net": "gerilimi bilinen net",
          "bomda_olan_parca": "BOM'da bulunan parça"}
    for k, v in (vk.get("tamamlik") or {}).items():
        s.append(f"   • {ad.get(k, k)}: {v.get('var')}/{v.get('toplam')}"
                 + (f" (%{v['yuzde']:g})" if v.get("yuzde") is not None else ""))
    if vk.get("uyarilar"):
        s.append("Eksikler:")
        for u in vk["uyarilar"]:
            s.append(f"   • [{u['kod']}] {u['metin']}: {u['adet']} — "
                     + ", ".join(u["ornekler"][:12]) + (" …" if u["adet"] > 12 else ""))
    if vk.get("donusturucu_uyarilari"):
        s.append("Dönüştürücü uyarıları:")
        s += [f"   • {w}" for w in vk["donusturucu_uyarilari"]]
    return s


def raylar_metni(raylar: list | None) -> list[str]:
    if not raylar:
        return ["Doğrulanmış ray yok."]
    s = []
    for r in raylar:
        if r["tur"] == "toprak":
            s.append(f"■ {r['net']} (toprak) — {r.get('ic_sayisi', 0)} entegre")
            continue
        s.append(f"■ {r['net']} {_f(r.get('nominal_v'), 'V')} [{r['tur']}] — kaynak: "
                 f"{r.get('gerilim_kaynagi') or '?'}"
                 + (f", üreten {', '.join(r['uretici'])}" if r.get("uretici") else "")
                 + (f", dış kaynak {', '.join(r['dis_kaynak'])}" if r.get("dis_kaynak") else "")
                 + (f", tolerans {_f(r['tolerans_v'][0], 'V')}–{_f(r['tolerans_v'][1], 'V')}"
                    if r.get("tolerans_v") else ""))
        s.append(f"   {r.get('ic_sayisi', 0)} entegre, {r.get('dekuplaj_kondansatoru', 0)} dekuplaj C"
                 + f"; tespit: {', '.join(r.get('tespit') or [])}")
        for u in r.get("uyarilar") or []:
            s.append(f"   ⚠ {u}")
    return s


def iddialar_metni(iddialar: list | None, ref: str | None = None) -> list[str]:
    liste = [k for k in iddialar or [] if ref is None or ref in k.get("refs", [])]
    if not liste:
        return ["Devre iddiası yok" + (f" ({ref} için)" if ref else "") + "."]
    s = []
    for k in liste:
        s.append(f"• [{k['tur']} · {k['dayanak']} · güven {k['guven']}] {k['metin']}")
        if k.get("hesap"):
            s.append(f"    hesap: {k['hesap']}")
    return s


def parca_metni(ref: str, d: dict | None, yalniz_sinir: bool = False) -> list[str]:
    if not d:
        return [f"{ref} için parça dosyası yok."]
    s: list[str] = []
    sin = d.get("calisma_sinirlari") or []
    if not yalniz_sinir:
        s.append(f"■ {ref} — {d.get('deger') or ''} {d.get('parca_no') or ''} "
                 f"[{d.get('kategori')}/{d.get('tur')}] güven: {d.get('guven')}".replace("  ", " "))
        if d.get("blok"):
            s.append(f"   blok: {d['blok']}" + (f" ({d['blok_gerekcesi']})" if d.get("blok_gerekcesi") else ""))
        if d.get("gorev"):
            s.append(f"   görev: {d['gorev']}")
        ds = d.get("datasheet")
        if ds:
            s.append(f"   datasheet: {ds.get('durum')}" + (f" — {ds['amac']}" if ds.get("amac") else ""))
        s.append("   pinler:")
        for p in d.get("pinler") or []:
            s.append(f"     {p['pin']}" + (f" {p['ad']}" if p.get("ad") else "")
                     + f" → {p.get('karttaki_baglanti') or p.get('net')}"
                     + (f" [{_f(p['gerilim'], 'V')}]" if p.get("gerilim") is not None else "")
                     + (f" ⚠ {p['uyusmazlik']}" if p.get("uyusmazlik") else ""))
        for h in d.get("hesaplar") or []:
            s.append(f"   hesap: {h}")
        for b in d.get("beklenen_calisma") or []:
            s.append(f"   beklenen: {b}")
    if sin:
        s.append("   çalışma sınırları:")
        for k in sin:
            durum = {True: "✔ sınır içinde", False: "✖ SINIR DIŞI", None: "? denetlenemedi"}[k.get("sinir_icinde")]
            mn, mx, br = k.get("min"), k.get("maks"), k.get("birim", "")
            aralik = (f"{_f(mn)}…{_f(mx)} {br}" if mn is not None and mx is not None else
                      f"≤ {_f(mx)} {br}" if mx is not None else
                      f"≥ {_f(mn)} {br}" if mn is not None else "sınır verisi yok")
            s.append(f"     {durum}: {k['parametre']} — kart {_f(k.get('kart_degeri'), k.get('birim', ''))}, "
                     f"sınır {aralik}" + (f" ({k['kaynak']})" if k.get("kaynak") else "")
                     + (f" — {k['neden']}" if k.get("neden") else ""))
    elif yalniz_sinir:
        s.append(f"{ref}: çalışma sınırı verisi yok (IC veritabanı/BOM'da sınır değeri bulunmuyor).")
    if not yalniz_sinir:
        for b in d.get("bulgular") or []:
            s.append(f"   bulgu [{b.get('seviye')}] {b.get('metin')}")
    return s
