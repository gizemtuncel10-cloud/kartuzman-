"""Şematik soru motoru — kartın kendisine dair sorulara anında, LLM'siz cevap.

Sohbet (``chatbot.py``) bu motoru ilk sıralarda dener. Cevaplar yalnız kart
verisinden (netlist, BOM, güç ağacı, topoloji rolleri, IC veritabanı pin
metinleri, tasarım doğrulama sonuçları) üretilir. Soru tanınmazsa None döner
ve sohbet diğer motorlara geçer.

Tanınan soru türleri:

* pin adıyla bağlantı: "U0901'in REF pini nereye bağlı?", "U0101 PB1 hangi net"
* pin listesi / pin sayısı: "U0901'in pinleri neler", "U0101'in kaç pini var"
* rail kaynağı ve tüketicileri: "3V3 hangi entegreleri besliyor",
  "3V3 rail’inin kaynağı ne", "U0202 neyi besliyor"
* iki parça arası: "U0101 ile U2901 nasıl bağlı", "R0901 ile TR0901 arasında ne var"
* boşta pinler: "hangi pinler boşta", "U0901'de bağlanmamış pin var mı"
* değer: "R3001 değeri ne", "C0901 kaç nF"
* nette tip: "3V3 üzerindeki kondansatörler", "12V'ta kaç direnç var"
* transistör ucu: "TR0901 gate'i nereden sürülüyor"
* I2C: "I2C hattında kaç pull-up var", "I2C adres pinleri", "I2C'de hangi cihazlar var"
* tasarım doğrulama: "tasarımı doğrula", "U0901 bağlantıları datasheet'e uygun mu",
  "U3001 SENSE pini doğru bağlanmış mı", "seviye uyumsuzluğu var mı",
  "kondansatör gerilim değerleri yeterli mi"
"""
from __future__ import annotations

import re
from collections import deque

from .classify import is_ic
from .model import Board, Component, Pin

_TIP_KELIME = {
    "kondansat": "Capacitor", "kapasit": "Capacitor", "capacitor": "Capacitor",
    "direnç": "Resistor", "direnc": "Resistor", "resistor": "Resistor",
    "diyot": "Diode", "diode": "Diode", "transist": "Transistor", "mosfet": "Transistor",
    "bobin": "Inductor", "ferrit": "FerriteBead", "konnektör": "Connector",
    "konektör": "Connector", "led": "LED",
}
_UC_KELIME = {
    "gate": "g", "kapı": "g", "kapi": "g", "geçit": "g", "base": "g", "baz": "g", "taban": "g",
    "source": "s", "kaynak ucu": "s", "emiter": "s", "emitter": "s",
    "drain": "d", "akaç": "d", "kollektör": "d", "kolektör": "d", "collector": "d",
}
_UC_PIN = {"g": ("G", "GATE", "B", "BASE"), "s": ("S", "SOURCE", "E", "EMITTER"),
           "d": ("D", "DRAIN", "C", "COLLECTOR")}
_KISA_PIN = {"IN", "EN", "CS", "NC", "A", "B", "K", "C", "D", "G", "S", "E", "OUT", "ON",
             "OR", "IS", "DE", "SE", "BU", "VE", "NE"}


def _norm(ad) -> str:
    return re.sub(r"\s+", "", str(ad or "")).upper().lstrip("/~!").replace("#", "")


class SemaSoru:
    def __init__(self, board: Board):
        self.b = board
        self.ust_net = {n.upper(): n for n in board.nets}
        self.ust_ref = {r.upper(): r for r in board.components}
        nets = board.nets
        self.ground = {n for n, x in nets.items() if x.net_class == "ground"}
        pt = board.analysis.get("power_tree") or {}
        self.rails = {r["net"]: r for r in pt.get("rails", [])}
        self.power = {n for n, x in nets.items() if x.net_class == "power"} | set(self.rails)

    # ------------------------------------------------------------ ayrıştırma
    def _tokenlar(self, q: str) -> list[tuple[str, str]]:
        """(ham, ek) çiftleri: "U0901'in" → ("U0901", "in")."""
        out = []
        for m in re.finditer(r"[A-Za-z0-9_.+/\-#]+(?:['’][a-zA-ZçğıöşüÇĞİÖŞÜ]+)?", q):
            t = m.group(0)
            parca = re.split(r"['’]", t, maxsplit=1)
            ham, ek = parca[0], (parca[1] if len(parca) > 1 else "")
            out.append((ham.strip(".,?!:;"), ek))
        return out

    def refdesler(self, q: str) -> list[str]:
        out = []
        for ham, _ek in self._tokenlar(q):
            r = self.ust_ref.get(ham.upper())
            if r and r not in out:
                out.append(r)
        return out

    def netler(self, q: str) -> list[str]:
        out = []
        for ham, _ek in self._tokenlar(q):
            n = self.ust_net.get(ham.upper())
            if n and n not in out and n.upper() not in self.ust_ref:
                out.append(n)
        return out

    def pin_bul(self, comp: Component, q: str) -> Pin | None:
        from .knowledge.pinspec import ad_anahtarlari
        toks = self._tokenlar(q)
        kelimeler = [h for h, _e in toks]
        # "pin 12" / "12. pin" numarayla
        m = re.search(r"\bpin\s*#?\s*([A-Z]?\d+)\b|\b([A-Z]?\d+)\.?\s*(?:numaralı\s+)?pin", q, re.I)
        for i, (ham, ek) in enumerate(toks):
            if ham.upper() == comp.refdes.upper():
                continue
            h = _norm(ham)
            if len(h) < 1:
                continue
            for p in comp.pins:
                if not p.name:
                    continue
                if h == _norm(p.name) or set(ad_anahtarlari(ham)) & set(ad_anahtarlari(p.name)):
                    kisa = h in _KISA_PIN or len(h) <= 2
                    sonraki = kelimeler[i + 1].lower() if i + 1 < len(kelimeler) else ""
                    if kisa and not (ham.isupper() and (ek or sonraki.startswith(("pin", "uc", "bacak"))
                                                        or ham == p.name)):
                        continue
                    return p
        if m:
            no = (m.group(1) or m.group(2) or "").upper()
            for p in comp.pins:
                if str(p.pin).upper() == no:
                    return p
        return None

    # ------------------------------------------------------------ yardımcılar
    def _pin_metni(self, comp: Component, p: Pin) -> str:
        return f"{comp.refdes}.{p.name} (pin {p.pin})" if p.name else f"{comp.refdes} pin {p.pin}"

    def _net_uyeleri(self, net: str, haric: tuple = ()) -> list[str]:
        n = self.b.net(net)
        out = []
        for r, pn in (n.connections if n else []):
            if (r, str(pn)) in haric:
                continue
            c = self.b.components.get(r)
            if c is None:
                continue
            p = next((x for x in c.pins if str(x.pin) == str(pn)), None)
            t = self._pin_metni(c, p) if p is not None else f"{r}.{pn}"
            if not is_ic(c):
                t += f" — {c.type or '?'}" + (f" {c.value}" if c.value else "")
                if c.role:
                    t += f": {c.role}"
            elif c.manufacturer_pn or c.part_number:
                t += f" — {c.manufacturer_pn or c.part_number}"
            out.append(t)
        return out

    def _pin_tasarim(self, refdes: str, pin: str | None = None) -> list[dict]:
        td = self.b.analysis.get("tasarim_dogrulama") or {}
        return [e for e in td.get("pin_denetimi", [])
                if e["refdes"] == refdes and (pin is None or e["pin"] == str(pin))]

    @staticmethod
    def _cevap(intent: str, satirlar: list[str], data: dict | None = None) -> dict:
        return {"intent": intent, "engine": "sema", "answer": "\n".join(satirlar),
                "data": data or {}}

    def _isaret(self, sonuc: str) -> str:
        return {"uygun": "✔", "uyumsuz": "✖", "doğrulanamadı": "?"}.get(sonuc, "•")

    # ------------------------------------------------------- kart dosyası
    def _kart_dosyasi(self, ql: str, comp) -> dict | None:
        from . import kart_dosyasi as kd
        a = self.b.analysis
        if not a.get("kart_ozeti"):
            try:
                kd.analyze_kart_dosyasi(self.b)
            except Exception:  # noqa: BLE001
                return None
        oz = a.get("kart_ozeti") or {}
        islev_k = r"ne işe yar|ne iş yap|ne yapar|işlevi|görevi|amacı|ne için|fonksiyon|ne işe"
        if re.search(r"\bblo(k|ğ)", ql) and re.search(islev_k, ql) and oz.get("blok_islevleri"):
            from . import kart_islevi as ki
            bl = oz["blok_islevleri"]
            sec = ki.blok_bul(bl, self._orj_soru, self.b)
            if sec:
                return self._cevap("block_function", ki.blok_metni(bl, sec), {"bloklar": sec})
            if re.search(r"bloklar|tüm blok|bütün blok|her blo", ql):
                return self._cevap("block_function", ki.blok_metni(bl), {"bloklar": [b["ad"] for b in bl]})
        if re.search(r"(bu |)kart(ı|ın|)\s*(\w+\s+)?(" + islev_k + r")|kartın (işlev|görev|amac)|"
                     r"kart ne iş|bu kart ne|kart nedir|ne kartı", ql) and comp is None and \
                oz.get("kart_islevi"):
            from . import kart_islevi as ki
            return self._cevap("board_function",
                               ki.islev_metni(oz["kart_islevi"], oz.get("blok_islevleri")),
                               {"kart_turu": oz["kart_islevi"].get("kart_turu")})
        if comp is not None and re.search(r"sınır|limit|mutlak maks|abs\.? ?max|aralık içinde|"
                                          r"aralıkta mı|datasheet aralı|within", ql):
            d = (a.get("parca_dosyalari") or {}).get(comp.refdes)
            return self._cevap("part_limits", kd.parca_metni(comp.refdes, d, yalniz_sinir=True),
                               {"refdes": comp.refdes})
        if comp is not None and (re.search(r"parça dosya|dosyası|künye|her şey|tüm bilgi", ql) or (
                not is_ic(comp) and re.search(r"ne iş yapar|ne işe yarar|nedir\b|hakkında", ql))):
            d = (a.get("parca_dosyalari") or {}).get(comp.refdes)
            satir = kd.parca_metni(comp.refdes, d)
            idd = kd.iddialar_metni(a.get("devre_iddialari"), comp.refdes)
            if not idd[0].startswith("Devre iddiası yok"):
                satir += ["   devre iddiaları:"] + ["     " + x for x in idd]
            return self._cevap("part_dossier", satir, {"refdes": comp.refdes})
        if re.search(r"kart(ı|ın)? özet|kartı anlat|genel özet|yönetici özet|"
                     r"executive|kart hakkında|kartı tanıt", ql):
            return self._cevap("board_summary", kd.ozet_metni(a.get("kart_ozeti")))
        if re.search(r"veri kalite|eksik veri|veri eksi|tamamlık|veri kapsam", ql):
            return self._cevap("data_quality", kd.veri_kalitesi_metni(a.get("veri_kalitesi")))
        if re.search(r"doğrulanmış ray|ray listesi|rayları listele|besleme rayları|rail list|"
                     r"tüm raylar|raylar neler", ql):
            return self._cevap("verified_rails", kd.raylar_metni(a.get("dogrulanmis_raylar")))
        if re.search(r"devre iddia|iddialar|toplama düğüm|süperpozisyon|korumalı giriş|"
                     r"devre açıklamaları", ql):
            return self._cevap("circuit_claims", kd.iddialar_metni(
                a.get("devre_iddialari"), comp.refdes if comp is not None else None))
        return None

    # ------------------------------------------------------------ ana giriş
    def cevapla(self, q: str) -> dict | None:
        self._orj_soru = q
        ql = q.lower()
        refs = self.refdesler(q)
        nets = self.netler(q)
        ref = refs[0] if refs else None
        comp = self.b.components.get(ref) if ref else None

        # alan özel motorların soruları (JTAG/XJTAG, ERC-lite, DC hesap) onlara kalır
        baska_motor = re.search(r"jtag|boundary|tap\b|tasarım kontrol|tasarım kural|\berc\b|"
                                r"akım|akim|current|gerilimi ne|kaç volt|kac volt|watt|güç harca",
                                ql)
        tasarim = not baska_motor and re.search(r"doğru\s*bağlan|dogru\s*baglan|doğru mu|uygun mu|datasheet|"
                            r"veri sayfa|tasarım|tasarim|doğrula|dogrula|hata var mı|"
                            r"sorun var mı|hatalar neler|hataları neler|kurala uy", ql)
        # düğüm analizi: gerilim + hesabı (dallar/KCL, Thevenin, bölücü, eşik payı)
        if nets and not refs and re.search(
                r"düğüm|dugum|\bnode|hesab|nasıl hesap|kcl|thevenin|gerilim|volt|kaç v\b", ql):
            return self._dugum(nets[0])
        # eleman analizi: çalışma noktası, değer payları, hesap
        if comp is not None and not is_ic(comp) and re.search(
                r"analiz|hesab|ayrıntı|detay|çalışma noktası|vgs|vds|vth|rds|zener|doyma|"
                r"güç oranı|gerilim payı|ters gerilim|yük kapasite|dalgalanma|sargı|oran", ql):
            return self._eleman(comp.refdes)
        if re.search(r"gözden geçir|gozden gecir|kontrol listesi|review", ql):
            from . import gozden_gecirme as gg
            from .jsonbuild import build_board_json
            kt = next((k for k, kal in (("analog", r"analog"), ("dijital", r"dijital|sayısal"),
                                        ("mixed", r"karma|mixed|karışık")) if re.search(kal, ql)), None)
            sonuc = gg.gozden_gecir(build_board_json(self.b), kart_turu=kt)
            return self._cevap("schematic_review", gg.metin(sonuc, azami=25), {"ozet": sonuc["ozet"]})
        kd = self._kart_dosyasi(ql, comp)
        if kd is not None:
            return kd
        bolumler = (("termal", r"termal|sıcaklık|isı|ısınma|jonksiyon|tj\b|güç kaybı"),
                    ("guc", r"güç sıralama|sıralama|power.?sequenc|açılış sırası|enable zinciri|reset zinciri"),
                    ("seviye", r"seviye harita|gerilim alanı|lojik alan|voltage domain"),
                    ("saat", r"saat ağacı|clock tree|saat kaynağı|kristal(ler)? nere"),
                    ("yapilandirma", r"strap|boot pin|yapılandırma pin|adres pin|mode pin"),
                    ("konnektor", r"konnekt[öo]r\w* (?:pin|pinout|liste)|kablo bağlantı"),
                    ("bom", r"bom kontrol|bom tutarl|e.?seri|dnp liste"))
        for bolum, kalip in bolumler:
            if re.search(kalip, ql) and not (bolum == "konnektor" and comp is not None and is_ic(comp)):
                from .sistem import analyze_sistem, sistem_metni
                sa = self.b.analysis.get("sistem_analizi") or analyze_sistem(self.b)
                return self._cevap(f"system_{bolum}", sistem_metni(sa, bolum), {bolum: True})
        if re.search(r"tolerans|en kötü durum|worst.?case|min.?max aralı|üretim saçılım", ql):
            from .tolerans import analyze_tolerans, tolerans_metni
            t = self.b.analysis.get("tolerans") or analyze_tolerans(self.b)
            if comp is not None:
                t = {**t, "kayitlar": [e for e in t["kayitlar"]
                                       if comp.refdes == e.get("entegre") or
                                       comp.refdes in (e.get("elemanlar") or {}).values()],
                     "bulgular": [b for b in t["bulgular"] if comp.refdes in b.get("parcalar", [])]}
                t["ozet"] = {"kayit": len(t["kayitlar"]), "bulgu": len(t["bulgular"])}
            return self._cevap("tolerance", tolerans_metni(t), {"tolerans": t})
        if re.search(r"seviye uyum|seviye uyumsuz|level shift|lojik seviye|seviye farkı", ql):
            return self._tasarim_kural("TD.SEVIYE", "Seviye uyumu")
        if re.search(r"kondansatör(lerin)? gerilim|gerilim değer\w* yeterli|voltage rating|"
                     r"kondansatör(ün)? voltaj", ql):
            return self._c_gerilim()
        if tasarim:
            if comp is not None:
                p = self.pin_bul(comp, q) if is_ic(comp) else None
                return self._tasarim_parca(comp, p)
            return self._tasarim_ozet()

        if re.search(r"\bi2c\b|\biic\b", ql):
            r = self._i2c(ql)
            if r:
                return r

        if re.search(r"boşta|bosta|bağlanmamış|baglanmamis|bağlantısız|baglantisiz|yüzen|"
                     r"floating|açıkta kalan|unconnected", ql) and \
                re.search(r"pin|bacak|uç|net", ql):
            return self._bostaki(comp if comp is not None and is_ic(comp) else None)

        if re.search(r"blok diyagram|alt sistem|blok şema|bloklar arası akış|sinyal akışı", ql):
            return self._diyagram()
        if comp is not None and re.search(r"hangi blok|neden bu blok|bloğu ne|hangi alt sistem|"
                                          r"blokta mı|bloğa ait", ql):
            return self._blok_uyeligi(comp.refdes)

        if len(refs) >= 2 and re.search(r"\bile\b|arası|arasında|bağlı mı|nasıl bağlı|bağlantı",
                                        ql):
            return self._iki_parca(refs[0], refs[1])

        if comp is not None and comp.type == "Transistor":
            uc = next((v for k_, v in _UC_KELIME.items() if k_ in ql), None)
            if uc:
                return self._transistor_ucu(comp, uc)

        if comp is not None and re.search(r"pinleri|pin listesi|pinout|bacakları|bacak listesi|"
                                          r"kaç pin|kac pin|pin sayısı", ql) and \
                not re.search(r"hangi entegre|hangi transist|gidiyor|gider|erişi|xjtag", ql):
            return self._pin_listesi(comp, sayi=bool(re.search(r"kaç|kac|sayı", ql)))

        if comp is not None and is_ic(comp):
            p = self.pin_bul(comp, q)
            if p is not None:
                return self._pin(comp, p)

        # ray: kaynak / tüketiciler
        ray = next((n for n in nets if n in self.power and n not in self.ground), None)
        if ray and re.search(r"kaynağ|kaynag|nereden gel|kim üret|üreten|nereden besl|source", ql):
            return self._ray_kaynagi(ray)
        # tip sözcüğü net/parça adının içinden okunmaz ("LED_A" bir LED değil)
        sade = ql
        for x in sorted(nets + refs, key=len, reverse=True):
            sade = sade.replace(x.lower(), " ")
        tip = next((v for k_, v in _TIP_KELIME.items()
                    if re.search(r"(?<![\w])" + re.escape(k_), sade)), None)
        if nets and tip and not re.search(r"besl", ql):
            return self._nette_tip(nets[0], tip, sayi=bool(re.search(r"kaç|kac", ql)))
        if ray and re.search(r"besli|besle|beslen|tüketic|tuketic|kimler|hangi entegre|"
                             r"hangi parça|yük", ql):
            return self._ray_tuketicileri(ray)
        if comp is not None and re.search(r"neyi besli|neleri besli|hangi (?:ray|rail)\w* üret|"
                                          r"ne üretiyor|çıkışı ne|kimi besli", ql):
            return self._besledikleri(comp)

        if comp is not None and not is_ic(comp) and not baska_motor and re.search(
                r"değer|deger|kaç ohm|kac ohm|ohm|kaç (?:µ|u|n|p)?f\b|kapasite|kaç k\b|"
                r"ne kadar|kaç nf|kaç uf|kaç pf|value", ql):
            return self._deger(comp)
        return None

    # ------------------------------------------------------------ eleman / düğüm
    def _dugum(self, net: str) -> dict:
        from .eleman import dugum_analizi, dugum_metni
        a = dugum_analizi(self.b, net)
        return self._cevap("node_analysis", dugum_metni(a),
                           {"net": net, "voltage": a.get("gerilim_v"), **a})

    def _eleman(self, ref: str) -> dict:
        from .eleman import analyze_elemanlar, eleman_metni
        ea = self.b.analysis.get("eleman_analizi") or analyze_elemanlar(self.b)
        e = (ea.get("elemanlar") or {}).get(ref)
        return self._cevap("component_analysis", eleman_metni(ref, e), {"refdes": ref, **(e or {})})

    # ------------------------------------------------------------ bloklama
    def _diyagram(self) -> dict:
        from .bloklama import diyagram_metni
        bl = self.b.analysis.get("bloklama")
        if not bl:
            return self._cevap("block_diagram", ["İşlevsel bloklama yok (kart yeniden işlenmeli)."])
        return self._cevap("block_diagram", diyagram_metni(bl),
                           {"alt_sistemler": bl.get("alt_sistemler")})

    def _blok_uyeligi(self, ref: str) -> dict:
        for x in (self.b.analysis.get("bloklama") or {}).get("bloklar", []):
            if ref in x["uyeler"]:
                s = [f"{ref} → {x['ad']} (alt sistem: {x.get('alt_sistem', '—')})",
                     f"Neden: {x['uyeler'][ref]}",
                     f"Güven: {x.get('guven', {}).get(ref, '—')}",
                     "Bloğun ana elemanı: " + (", ".join(x["cekirdek"]) or "—"),
                     f"Bloktaki elemanlar ({len(x['uyeler'])}): " + ", ".join(x["uyeler"])]
                return self._cevap("block_membership", s, {"refdes": ref, "blok": x["ad"]})
        return self._cevap("block_membership", [f"{ref} hiçbir işlevsel blokta değil."])

    # ------------------------------------------------------------ cevaplar
    def _pin(self, comp: Component, p: Pin) -> dict:
        s = [f"{self._pin_metni(comp, p)}"
             + (f" [{p.pintype}]" if p.pintype else "")]
        n = self.b.net(p.net) if p.net else None
        if not p.net or n is None:
            s.append("Bağlantı: yok (pin boşta)")
        else:
            s.append(f"Net: {p.net}" + (f" ({n.node_count} uç)" if n else ""))
            uy = self._net_uyeleri(p.net, haric=((comp.refdes, str(p.pin)),))
            if uy:
                s.append("Aynı nette:")
                s += [f"  • {u}" for u in uy]
            else:
                s.append("Netin başka ucu yok (tek uçlu net)")
            v = self.rails.get(p.net, {}).get("voltage")
            if v is not None:
                s.append(f"Gerilim: {v:g} V (güç ağacı)")
        if p.function:
            s.append(f"Görevi (veri sayfası): {p.function}")
        if p.connection:
            s.append(f"Önerilen bağlantı (veri sayfası): {p.connection}")
        for e in self._pin_tasarim(comp.refdes, p.pin):
            s.append(f"{self._isaret(e['sonuc'])} Tasarım: beklenen {e['beklenen']} — "
                     f"bulunan {e['bulunan']} ({e['sonuc']})")
        return self._cevap("pin_detail", s, {"refdes": comp.refdes, "pin": p.pin,
                                             "name": p.name, "net": p.net})

    def _pin_listesi(self, comp: Component, sayi: bool = False) -> dict:
        pins = sorted(comp.pins, key=lambda p: (len(str(p.pin)), str(p.pin)))
        bagli = sum(1 for p in pins if p.net and self.b.net(p.net) and
                    self.b.net(p.net).node_count >= 2)
        s = [f"{comp.refdes} ({comp.manufacturer_pn or comp.part_number or comp.type}): "
             f"kartta {len(pins)} pin, {bagli} tanesi başka parçaya bağlı"]
        if not sayi or len(pins) <= 64:
            for p in pins:
                t = f"  {p.pin:>4} {p.name or '':<10} → {p.net or 'boşta'}"
                if p.function:
                    t += f"  ({p.function[:70]})"
                s.append(t)
        return self._cevap("pin_list", s, {"refdes": comp.refdes, "pin_count": len(pins)})

    def _ray_kaynagi(self, ray: str) -> dict:
        r = self.rails.get(ray) or {}
        s = [f"{ray}" + (f" ({r['voltage']:g} V)" if r.get("voltage") is not None else "")]
        ureten = r.get("produced_by") or []
        if ureten:
            for u in ureten:
                c = self.b.components.get(u)
                giris = [p.net for p in (c.pins if c else []) if p.net and p.net in self.power
                         and p.net != ray and p.net not in self.ground]
                s.append(f"Üreten: {u} ({(c.manufacturer_pn or c.part_number) if c else ''})"
                         + (f" — girişi: {', '.join(sorted(set(giris)))}" if giris else ""))
        else:
            n = self.b.net(ray)
            kaynak = []
            for rr, pn in (n.connections if n else []):
                c = self.b.components.get(rr)
                if c is None:
                    continue
                if c.type in ("Connector", "Diode", "FerriteBead", "Inductor", "Fuse") or \
                        (c.type == "Resistor" and c.role and "0" == (c.value or "").strip("Rr")):
                    diger = [x for x in c.connected_nets() if x != ray]
                    kaynak.append(f"{rr} ({c.type}" + (f", {c.role}" if c.role else "") + ")"
                                  + (f" ← {', '.join(diger)}" if diger and c.type != "Connector"
                                     else ""))
            s.append("Üreten regülatör yok. Rail’i besleyebilecek elemanlar: "
                     + ("; ".join(kaynak) if kaynak else "bulunamadı (kart dışı kaynak olabilir)"))
        return self._cevap("rail_source", s, {"rail": ray, "produced_by": ureten})

    def _ray_tuketicileri(self, ray: str) -> dict:
        n = self.b.net(ray)
        r = self.rails.get(ray) or {}
        ic, diger, seviye_pin = [], [], []
        for rr, pn in (n.connections if n else []):
            c = self.b.components.get(rr)
            if c is None or rr in (r.get("produced_by") or []):
                continue
            p = next((x for x in c.pins if str(x.pin) == str(pn)), None)
            if is_ic(c):
                t = (f"{self._pin_metni(c, p) if p else rr} — "
                     f"{c.manufacturer_pn or c.part_number or c.type}")
                besleme = p is not None and ((p.pintype or "") == "power_in" or re.match(
                    r"^(VCC\w*|VDD\w*|V\+|VIN\d?|AVDD|DVDD|PVDD\d?|VS|VBAT|VIO|IN)$",
                    _norm(p.name)))
                (ic if besleme else seviye_pin).append(t)
            else:
                diger.append(f"{rr} ({c.type}" + (f" {c.value}" if c.value else "") + ")"
                             + (f": {c.role}" if c.role else ""))
        s = [f"{ray}" + (f" ({r['voltage']:g} V)" if r.get("voltage") is not None else "")
             + (f" — üreten: {', '.join(r['produced_by'])}" if r.get("produced_by") else "")]
        s.append(f"Beslenen entegreler ({len(ic)}):")
        s += [f"  • {x}" for x in ic] or ["  (yok)"]
        if seviye_pin:
            s.append(f"Rail’e bağlı diğer entegre pinleri (besleme değil, ör. adres/etkinleştirme "
                     f"seviyesi) ({len(seviye_pin)}):")
            s += [f"  • {x}" for x in seviye_pin]
        if diger:
            s.append(f"Rail’deki diğer elemanlar ({len(diger)}):")
            s += [f"  • {x}" for x in diger]
        return self._cevap("rail_consumers", s, {"rail": ray, "ics": ic})

    def _besledikleri(self, comp: Component) -> dict:
        rails = [n for n, r in self.rails.items() if comp.refdes in (r.get("produced_by") or [])]
        if not rails:
            return self._cevap("feeds", [f"{comp.refdes} hiçbir rail üretmiyor (güç ağacına göre)."])
        s = []
        for ray in sorted(rails):
            s += self._ray_tuketicileri(ray)["answer"].split("\n")
        return self._cevap("feeds", s, {"refdes": comp.refdes, "rails": rails})

    def _iki_parca(self, a: str, b: str) -> dict:
        ca, cb = self.b.components[a], self.b.components[b]
        ortak = sorted(set(ca.connected_nets()) & set(cb.connected_nets()))
        s = []
        dogrudan = [n for n in ortak if n not in self.ground]
        if dogrudan:
            s.append(f"{a} ile {b} doğrudan bağlı:")
            for n in dogrudan:
                pa = [self._pin_metni(ca, p) for p in ca.pins if p.net == n]
                pb = [self._pin_metni(cb, p) for p in cb.pins if p.net == n]
                s.append(f"  • {n}: {', '.join(pa)} ↔ {', '.join(pb)}"
                         + (" (güç rail’i)" if n in self.power else ""))
        # tek seri eleman üzerinden (sönümleme direnci, ferrit, kuplaj C)
        seri = []
        bn = set(cb.connected_nets())
        for na in ca.connected_nets():
            if na in self.ground or na in self.power:
                continue
            for r, _p in self.b.net(na).connections:
                c = self.b.components.get(r)
                if c is None or r in (a, b) or is_ic(c) or len(c.connected_nets()) != 2:
                    continue
                nb = [x for x in c.connected_nets() if x != na][0]
                if nb in bn and nb not in self.ground and nb not in self.power:
                    pa = [self._pin_metni(ca, p) for p in ca.pins if p.net == na]
                    pb = [self._pin_metni(cb, p) for p in cb.pins if p.net == nb]
                    seri.append(f"  • {', '.join(pa)} → {na} → {r} ({c.type} {c.value or ''}"
                                f"{', ' + c.role if c.role else ''}) → {nb} → {', '.join(pb)}")
        if seri:
            s.append("Seri eleman üzerinden:")
            s += seri
        yol = None
        if not dogrudan and not seri:
            yol = self._yol(a, b)
            if yol:
                s.append("Sinyal yolu: " + " → ".join(yol))
        if not s:
            s.append(f"{a} ile {b} arasında toprak ve güç rail’leri dışında bağlantı bulunamadı"
                     + (" (ortak: " + ", ".join(ortak) + ")" if ortak else "") + ".")
        return self._cevap("between", s, {"a": a, "b": b, "shared_nets": ortak, "path": yol})

    def _yol(self, a: str, b: str, derinlik: int = 5) -> list[str] | None:
        """a'dan b'ye, toprak/rail netleri hariç en kısa parça-net yolu."""
        hedef = b
        bas = ("C", a)
        q = deque([(bas, [a])])
        gorulen = {bas}
        while q:
            (tur, ad), yol = q.popleft()
            if len(yol) > derinlik * 2:
                continue
            if tur == "C":
                c = self.b.components.get(ad)
                for n in (c.connected_nets() if c else []):
                    if n in self.ground or n in self.power or ("N", n) in gorulen:
                        continue
                    gorulen.add(("N", n))
                    q.append((("N", n), yol + [n]))
            else:
                net = self.b.net(ad)
                for r, _p in (net.connections if net else []):
                    if r == hedef:
                        return yol + [r]
                    c = self.b.components.get(r)
                    if ("C", r) in gorulen or c is None or is_ic(c):
                        continue                  # yol başka entegreden geçmez
                    gorulen.add(("C", r))
                    q.append((("C", r), yol + [r]))
        return None

    def _bostaki(self, comp: Component | None) -> dict:
        hedef = [comp] if comp is not None else sorted(
            (c for c in self.b.components.values() if is_ic(c)), key=lambda c: c.refdes)
        s, toplam = [], 0
        for c in hedef:
            bos = []
            for p in sorted(c.pins, key=lambda p: (len(str(p.pin)), str(p.pin))):
                n = self.b.net(p.net) if p.net else None
                if n is None or n.node_count < 2:
                    izin = ""
                    for e in self._pin_tasarim(c.refdes, p.pin):
                        if e["kural"] == "TD.BOS_GIRIS":
                            izin = " ✔ veri sayfası izin veriyor" if e["sonuc"] == "uygun" \
                                else " ⚠ giriş boşta (veri sayfası izin vermiyor)"
                    bos.append(f"{p.pin}" + (f" ({p.name})" if p.name else "")
                               + (f" [{p.net}]" if p.net else "") + izin)
            if bos:
                toplam += len(bos)
                s.append(f"{c.refdes}: " + ", ".join(bos))
        tek = [n for n, x in self.b.nets.items() if x.node_count == 1]
        bas = [f"Boşta/bağlantısız pin: {toplam}" + (f" ({comp.refdes})" if comp else "")]
        if comp is None and tek:
            bas.append(f"Tek uçlu netler ({len(tek)}): " + ", ".join(sorted(tek)))
        bas.append("Not: netlist'te hiç yer almayan pinler (kılıfta olup şematikte "
                   "çizilmeyenler) burada görünmez.")
        return self._cevap("unconnected", bas + s, {"count": toplam})

    def _deger(self, comp: Component) -> dict:
        from .topology import parse_c, parse_r
        s = [f"{comp.refdes} ({comp.type or '?'}): değer {comp.value or 'yok'}"]
        if comp.type == "Resistor":
            v = parse_r(comp.value)
            if v is not None:
                s[0] += f" = {v:g} Ω"
        elif comp.type == "Capacitor":
            v = parse_c(comp.value)
            if v is not None:
                s[0] += f" = {v:g} F"
        for etiket, x in (("Üretici PN", comp.manufacturer_pn), ("Parça no", comp.part_number),
                          ("Kılıf", comp.footprint), ("Tanım", comp.description)):
            if x:
                s.append(f"{etiket}: {x}")
        s.append("Bağlı netler: " + ", ".join(comp.connected_nets()))
        if comp.role:
            s.append(f"Rolü: {comp.role}")
        if not comp.populated:
            s.append("DİZİLMİYOR (DNP)")
        return self._cevap("value", s, {"refdes": comp.refdes, "value": comp.value})

    def _nette_tip(self, net: str, tip: str, sayi: bool = False) -> dict:
        n = self.b.net(net)
        bulunan = []
        for r, _p in (n.connections if n else []):
            c = self.b.components.get(r)
            if c is None or (c.type != tip and not (tip == "LED" and c.type == "Diode" and
                                                     "LED" in (c.value or "").upper())):
                continue
            if r not in [x[0] for x in bulunan]:
                bulunan.append((r, c))
        s = [f"{net} netinde {len(bulunan)} {tip}:"]
        for r, c in bulunan:
            s.append(f"  • {r}" + (f" {c.value}" if c.value else "") + (f" — {c.role}" if c.role else ""))
        return self._cevap("net_type", s, {"net": net, "type": tip,
                                           "refs": [r for r, _c in bulunan]})

    def _transistor_ucu(self, comp: Component, uc: str) -> dict:
        p = next((x for x in comp.pins if _norm(x.name) in _UC_PIN[uc]), None)
        if p is None:
            st = next((s for s in (self.b.analysis.get("transistors") or {}).get("stages", [])
                       if s["refdes"] == comp.refdes), None)
            kk = {"g": "ctrl", "s": "com", "d": "load"}[uc]
            t = (st or {}).get("terminals", {}).get(kk)
            if t:
                p = next((x for x in comp.pins if str(x.pin) == str(t["pin"])), None)
        if p is None:
            return self._cevap("transistor_terminal",
                               [f"{comp.refdes}: bu uç pin adından/bağlantıdan belirlenemedi."])
        r = self._pin(comp, p)
        st = next((s for s in (self.b.analysis.get("transistors") or {}).get("stages", [])
                   if s["refdes"] == comp.refdes), None)
        ek = []
        if st:
            ek.append(f"Kat: {st.get('label')}" + (f" — {st['evidence']}" if st.get("evidence") else ""))
            if uc == "g":
                if st.get("driver"):
                    ek.append(f"Sürücü: {st['driver']}")
                if st.get("drive_net"):
                    ek.append(f"Sürme neti: {st['drive_net']}")
                for k_, v in (st.get("elements") or {}).items():
                    ek.append(f"{k_}: {v}")
        r["answer"] = r["answer"] + ("\n" + "\n".join(ek) if ek else "")
        r["intent"] = "transistor_terminal"
        return r

    def _i2c(self, ql: str) -> dict | None:
        i2c = sorted(n for n, x in self.b.nets.items() if x.net_class == "i2c")
        if not i2c:
            return self._cevap("i2c", ["Kartta I2C sınıfında net bulunamadı."])
        if "pull" in ql:
            s = []
            for n in i2c:
                pr = []
                hatlar = [n]
                for r, _p in self.b.net(n).connections:
                    c = self.b.components.get(r)
                    if c is not None and c.type == "Resistor" and c.role and \
                            "seri sonlandırma" in c.role:
                        hatlar += [x for x in c.connected_nets() if x != n]
                for h in hatlar:
                    for r, _p in self.b.net(h).connections:
                        c = self.b.components.get(r)
                        if c is not None and c.type == "Resistor" and \
                                any(x in self.power for x in c.connected_nets() if x != h):
                            pr.append(f"{r} {c.value or ''} → "
                                      f"{[x for x in c.connected_nets() if x != h][0]}"
                                      + (f" (seri direncin öbür tarafında, {h})" if h != n else ""))
                s.append(f"  • {n}: " + (", ".join(pr) if pr else "pull-up YOK"))
            say = sum(0 if "YOK" in x else x.count("→") for x in s)
            return self._cevap("i2c_pullup", [f"I2C hatlarında {say} pull-up:"] + s)
        cihaz: dict[str, list] = {}
        for n in i2c:
            for r, pn in self.b.net(n).connections:
                c = self.b.components.get(r)
                if c is not None and is_ic(c):
                    p = next((x for x in c.pins if str(x.pin) == str(pn)), None)
                    cihaz.setdefault(r, []).append(f"{p.name if p and p.name else pn}={n}")
        if "adres" in ql or "address" in ql:
            s = ["I2C adres pinleri (seviyeleri):"]
            for r in sorted(cihaz):
                c = self.b.components[r]
                adr = [p for p in c.pins if re.match(r"^(A\d|ADD\d?|ADDR\d?|ADR\d?|SA\d)$",
                                                      _norm(p.name))]
                if not adr:
                    continue
                parca = []
                for p in adr:
                    if not p.net or self.b.net(p.net).node_count < 2:
                        sv = "boşta"
                    elif p.net in self.ground:
                        sv = "GND"
                    elif p.net in self.power:
                        sv = f"{p.net} (yüksek)"
                    else:
                        sv = p.net
                        for rr, _q in self.b.net(p.net).connections:
                            cc = self.b.components.get(rr)
                            if cc is not None and cc.role and ("pull-down" in cc.role or
                                                                "pull-up" in cc.role):
                                sv += f" ({cc.role})"
                    parca.append(f"{p.name}={sv}")
                s.append(f"  • {r} ({c.manufacturer_pn or c.part_number}): " + ", ".join(parca))
            if len(s) == 1:
                s.append("  Adres pini olan I2C cihazı bulunamadı.")
            s.append("7-bit adresin hesabı için veri sayfasındaki adres tablosu gerekir; "
                     "pin seviyeleri yukarıdadır.")
            return self._cevap("i2c_address", s)
        s = [f"I2C hatları: {', '.join(i2c)}", f"Bağlı entegreler ({len(cihaz)}):"]
        for r in sorted(cihaz):
            c = self.b.components[r]
            s.append(f"  • {r} ({c.manufacturer_pn or c.part_number}): {', '.join(cihaz[r])}")
        return self._cevap("i2c_devices", s)

    # ------------------------------------------------------------ tasarım
    def _td(self) -> dict:
        return self.b.analysis.get("tasarim_dogrulama") or {}

    def _tasarim_ozet(self) -> dict:
        from .tasarim_dogrulama import ozet_metni
        td = self._td()
        if not td:
            return self._cevap("design_review", ["Tasarım doğrulaması yok (kart yeniden işlenmeli)."])
        bul = [f for f in td["bulgular"] if f["seviye"] in ("hata", "uyarı")]
        metin = ozet_metni({**td, "bulgular": bul}).split("\n")
        metin += self._llm_tasarim()
        return self._cevap("design_review", metin, {"ozet": td["ozet"]})

    def _llm_tasarim(self, refdes: str | None = None, pin: str | None = None) -> list[str]:
        tl = self.b.analysis.get("tasarim_llm") or {}
        bul = [f for f in tl.get("bulgular", [])
               if (refdes is None or f["refdes"] == refdes) and (pin is None or f["pin"] == pin)]
        if not bul:
            return []
        s = [f"LLM değerlendirmesi ({tl.get('model') or 'LLM'}; veri sayfası alıntısı "
             "denetlendi, mühendis onayı gerekir):"]
        for f in bul:
            s.append(f"  {'⚠' if f['durum'] == 'riskli' else '✖'} {f['refdes']}."
                     f"{f.get('ad') or f['pin']}: {f['gerekce']}")
            s.append(f"      veri sayfası: \"{f['alinti']}\"")
        return s

    def _tasarim_parca(self, comp: Component, p: Pin | None) -> dict:
        td = self._td()
        pins = self._pin_tasarim(comp.refdes, p.pin if p is not None else None)
        bul = [f for f in td.get("bulgular", []) if comp.refdes in (f.get("parcalar") or [])
               and (p is None or f.get("kaynak") != "datasheet-pin" or
                    f"pin {p.pin}," in f["mesaj"])]
        bas = self._pin_metni(comp, p) if p is not None else comp.refdes
        s = []
        if is_ic(comp) and comp.refdes in (td.get("ozet") or {}).get("kayitsiz_entegre", []):
            s.append(f"{comp.refdes} için IC veritabanında kayıt yok — pin bağlantıları veri "
                     "sayfasına göre denetlenemedi.")
        if pins:
            u = sum(1 for e in pins if e["sonuc"] == "uyumsuz")
            s.append(f"{bas}: veri sayfası gereksinimi {len(pins)}, uyumsuz {u}")
            for e in pins:
                s.append(f"  {self._isaret(e['sonuc'])} {e['ad'] or e['pin']}: beklenen "
                         f"{e['beklenen']} — bulunan {e['bulunan']}")
                if e["sonuc"] != "uygun" and e.get("kanit"):
                    s.append(f"      veri sayfası: {e['kanit']}")
        elif p is not None:
            s.append(f"{bas}: veri sayfası metninde denetlenebilir bir bağlantı gereksinimi yok.")
            if p.connection:
                s.append(f"Önerilen bağlantı (veri sayfası): {p.connection}")
            s.append(f"Karttaki bağlantı: {p.net or 'boşta'}")
            if p.net:
                s += [f"  • {x}" for x in self._net_uyeleri(p.net, ((comp.refdes, str(p.pin)),))]
        diger = [f for f in bul if f.get("kaynak") != "datasheet-pin"]
        if diger:
            s.append("İlgili diğer bulgular:")
            s += [f"  [{f['seviye'].upper()}] {f['kural']}: {f['mesaj']}" for f in diger]
        s += self._llm_tasarim(comp.refdes, str(p.pin) if p is not None else None)
        if not s:
            s.append(f"{bas}: tasarım bulgusu yok.")
        return self._cevap("design_part", s, {"refdes": comp.refdes,
                                              "pin": p.pin if p is not None else None})

    def _tasarim_kural(self, kural: str, ad: str) -> dict:
        bul = [f for f in self._td().get("bulgular", []) if f["kural"] == kural]
        if not bul:
            return self._cevap("design_rule", [f"{ad}: sorun bulunmadı (farklı tek gerilimle "
                                               "beslenen entegreler arasında sinyal denetlendi)."])
        return self._cevap("design_rule", [f"{ad}: {len(bul)} bulgu"] +
                           [f"  [{f['seviye'].upper()}] {f['mesaj']}" for f in bul])

    def _c_gerilim(self) -> dict:
        td = self._td()
        bul = [f for f in td.get("bulgular", []) if f["kural"] == "TD.C_GERILIM"]
        n = (td.get("ozet") or {}).get("c_gerilim_denetlenen", 0)
        topl = sum(1 for c in self.b.components.values() if c.type == "Capacitor")
        s = [f"Kondansatör gerilim değeri: {topl} kondansatörden {n} tanesinin değer metninde "
             "gerilim değeri var ve denetlendi."]
        if bul:
            s += [f"  [{f['seviye'].upper()}] {f['mesaj']}" for f in bul]
        elif n:
            s.append("  Denetlenenlerin hepsinde yeterli pay var.")
        if topl > n:
            s.append("  Diğerlerinde BOM değerinde gerilim (ör. '10uF/16V') yok; denetlenemedi.")
        return self._cevap("cap_voltage", s, {"checked": n})


def cevapla(board: Board, soru: str) -> dict | None:
    return SemaSoru(board).cevapla(soru)
