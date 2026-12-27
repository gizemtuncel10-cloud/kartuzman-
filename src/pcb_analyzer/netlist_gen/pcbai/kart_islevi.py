"""Kartın ve blokların GERÇEK işlevi — yalnız analiz sonuçlarından.

"Bu kart ne işe yarar?" ve "şu blok ne işe yarar?" sorularının cevabı burada
üretilir. Her cümle bir analizden gelir ve kanıtıyla yazılır:

* güç ağacı (regülatör girişi → çıkışı, ray gerilimi, tolerans),
* transistör katları (yarım köprü, low-side anahtar, yük tipi),
* op-amp katları (yapılandırma, kazanç, kesim frekansı),
* güç sıralaması / reset zinciri (denetleyici neyi izler, çıkışı nereye gider),
* konnektör pinout'u ve sinyal zincirleri (dış dünyaya ne çıkar),
* bus/arayüz analizi (I2C, SPI, UART …),
* IC veritabanı kaydı (entegrenin kullanım amacı — yalnız doğrulanmış kayıt).

Kanıt yoksa cümle kurulmaz; işlevi bulunamayan blok için "belirlenemedi"
yazılır. Net adları (MTR, MOTOR …) yalnız **ipucu** olarak ve öyle
etiketlenerek kullanılır; tek başına işlev kanıtı sayılmaz.

Çıktı ``kart_ozeti.kart_islevi`` ve ``kart_ozeti.blok_islevleri``.
"""
from __future__ import annotations

import re

from .classify import is_ic

_KONTROL_TIP = {"MCU", "FPGA", "CPU", "DSP", "SoC", "CPLD", "Microcontroller"}
_HABERLESME = re.compile(r"I2C|SPI|UART|USART|CAN|RS-?485|RS-?232|USB|Ethernet|LIN|"
                         r"SMBus|1-Wire|JTAG|QSPI|SDIO|MDIO", re.I)
_SENSOR = re.compile(r"sıcaklık|temperature|sensör|sensor|akım ölç|current sens|ADC|"
                     r"basınç|pressure|nem\b|humidity|ivme|accelero|hall|enkoder|encoder", re.I)


def _ilk_cumle(t: str | None, n: int = 240) -> str | None:
    """Kayıt metninin ilk tam cümlesi (en az 40 karakter; ';' cümle sonu sayılmaz)."""
    if not t:
        return None
    t = " ".join(str(t).split())
    m = re.search(r"^(.{40,}?\.)\s", t + " ")
    s = (m.group(1) if m else t).rstrip(" ;,")
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


# blok işlevinde IC veritabanından alınan amaç cümlesinin azami uzunluğu
_AMAC_AZAMI = 160


def _v(x) -> str:
    return "?" if x is None else f"{x:.4g} V"


class _Islev:
    def __init__(self, k):
        self.k = k                      # kart_dosyasi._Kurucu
        b = k.b
        self.b = b
        self.dev = {c.name: c for c in b.circuits}
        self.bloklar = list((k.a.get("bloklama") or {}).get("bloklar") or [])
        if not self.bloklar:            # bloklama yoksa devreler
            self.bloklar = [{"ad": c.name, "tur": c.block_type, "alt_sistem": None,
                             "cekirdek": [m for m in c.members if b.components.get(m) and
                                          is_ic(b.components[m])][:1],
                             "uyeler": {m: None for m in c.members}} for c in b.circuits]
        self.akis = [x for x in (k.a.get("bloklama") or {}).get("sinyal_akisi") or []
                     if isinstance(x, dict)]
        sis = k.a.get("sistem_analizi") or {}
        self.reset = [r for r in (sis.get("guc_siralamasi") or {}).get("reset_zinciri") or []
                      if isinstance(r, dict)]
        self.konn = {x.get("konnektor"): x for x in sis.get("konnektorler") or []
                     if isinstance(x, dict)}
        self.saat = [x for x in sis.get("saat_agaci") or [] if isinstance(x, dict)]
        self.zincir = [z for z in (k.a.get("signal_chains") or {}).get("chains") or []
                       if isinstance(z, dict)]
        self.itf = [x for x in (k.a.get("buses") or {}).get("interfaces") or []
                    if isinstance(x, dict)]
        self.esik = {x.get("entegre"): x for x in k.tol if x.get("tur") == "eşik"}

    # ------------------------------------------------------------ yardımcı
    def pn(self, ref) -> str:
        c = self.b.components.get(ref)
        return (c.manufacturer_pn or c.part_number or c.value or "") if c else ""

    def ic_amac(self, ref) -> str | None:
        """Veritabanı kaydından KISA amaç: kullanım amacı → kısa tanım →
        çalışma özeti; ilk cümle, ';' sonrası uygulama listesi atılır. Kısalmayan
        metin kırpılmaz, sıradaki kaynağa geçilir (yarım cümle yazılmaz)."""
        rec = self.k.ic_kaydi.get(ref) or {}
        for t in (rec.get("intended_use"), rec.get("summary"), rec.get("ne_ise_yarar")):
            s = _ilk_cumle(t, n=10_000)
            if not s:
                continue
            s = s.split(";")[0].strip().rstrip(".,")
            if 15 <= len(s) <= _AMAC_AZAMI:
                return s
        return None

    def i2c_slave(self, ref) -> tuple[dict, dict] | None:
        """(bus, slave kaydı) — ``buses.i2c``'den."""
        for bus in (self.k.a.get("buses") or {}).get("i2c") or []:
            for sl in bus.get("slaves") or []:
                if sl.get("refdes") == ref:
                    return bus, sl
        return None

    def bagli_bloklar(self, ad: str) -> list[tuple[str, str, list[str]]]:
        """(yön, diğer blok, netler) — bloklama sinyal akışından."""
        out = []
        for x in self.akis:
            if x.get("kaynak") == ad:
                out.append(("→", x.get("hedef"), x.get("netler") or [], x.get("tur")))
            elif x.get("hedef") == ad:
                out.append(("←", x.get("kaynak"), x.get("netler") or [], x.get("tur")))
            elif ad in (x.get("bloklar") or []):
                for o in x["bloklar"]:
                    if o != ad:
                        out.append(("↔", o, x.get("netler") or [], x.get("tur")))
        return out

    def uye_rol(self, bl, kalip) -> list[tuple[str, str]]:
        out = []
        for ref in sorted(bl.get("uyeler") or {}):
            c = self.b.components.get(ref)
            if c is not None and c.role and re.search(kalip, c.role, re.I):
                out.append((ref, c.role))
        return out

    # ------------------------------------------------------------ bloklar
    def blok(self, bl: dict) -> dict:
        ad = bl.get("ad")
        dev = self.dev.get(ad)
        det = (dev.details if dev is not None else None) or {}
        btype = (dev.block_type if dev is not None else None) or bl.get("tur")
        cek = list(bl.get("cekirdek") or [])
        e = {"ad": ad, "tur": btype, "alt_sistem": bl.get("alt_sistem"), "cekirdek": cek,
             "islev": None, "ayrinti": [], "kanit": [], "refs": list(cek), "guven": "yüksek"}
        if dev is not None and dev.evidence:
            e["kanit"].append(f"blok tipi: {btype} ({dev.evidence})")
        fn = {"voltage_regulator": self._regulator, "regulator": self._regulator,
              "power_input": self._giris, "giris": self._giris,
              "mcu_core": self._islemci, "islemci": self._islemci,
              "driver": self._surucu, "supervisor": self._denetleyici,
              "switch": self._anahtar, "kat": self._anahtar,
              "analog": self._analog, "amplifier": self._analog, "buffer": self._analog,
              "filter": self._analog, "comparator": self._analog,
              "connector_interface": self._konnektor, "konnektor": self._konnektor,
              "interface_bus": self._hat, "hat": self._hat,
              "sensor": self._sensor, "programmable_logic": self._pld}.get(btype)
        if fn is not None:
            fn(bl, det, e)
        if not e["islev"]:
            self._genel(bl, det, e)
        # diğer bloklarla bağlantı (güç ve sinyal)
        for yon, diger, netler, tur in self.bagli_bloklar(ad):
            e["ayrinti"].append(f"{tur if tur in ('güç', 'referans', 'pull-up') else 'sinyal'} {yon} {diger}: "
                                f"{', '.join(netler[:8])}")
        # bu bloktaki parçaları anan hata/uyarı (işlev bozuk olabilir)
        dikkat = []
        uyeler = set(bl.get("uyeler") or {})
        for ref in sorted(uyeler):
            for bg in self.k.bulgu.get(ref) or []:
                # bulgu bloğun KENDİ parçasına ait olmalı (ilk parça): bir rayın
                # bulgusu o rayı kullanan her blokta tekrarlanmasın
                ilk = (bg.get("parcalar") or [bg.get("refdes")])[0]
                if ilk not in uyeler:
                    continue
                if bg.get("seviye") in ("hata", "uyarı"):
                    m = bg.get("mesaj") or bg.get("metin")
                    if m and m not in dikkat:
                        dikkat.append(m)
        if dikkat:
            e["dikkat"] = dikkat[:6]
        e["refs"] = [r for r in dict.fromkeys(e["refs"]) if r]
        return e

    def _regulator(self, bl, det, e):
        for reg in self.k.regs:
            if reg.get("refdes") not in e["cekirdek"]:
                continue
            ref = reg["refdes"]
            for o in reg.get("outputs") or []:
                ins = reg.get("inputs") or []
                vin = ", ".join(f"{i} ({_v(self.k.v.get(i))})" for i in ins) or "?"
                tk = next((t for t in self.k.tol if t.get("rail") == o and
                           t.get("entegre") == ref), None)
                e["islev"] = (f"{ref} ({self.pn(ref)}) {vin} girişinden {o} rayını "
                              f"({_v(self.k.v.get(o))}) üretir"
                              + (f"; en kötü durum {_v(tk['min'])}–{_v(tk['max'])}" if tk else ""))
                tuk = (self.k.rails.get(o) or {}).get("consumers") or []
                if tuk:
                    e["ayrinti"].append(f"{o} rayını kullanan entegreler: {', '.join(tuk)}")
                e["refs"] += [o, *ins, *tuk]
                e["kanit"].append("güç ağacı: regülatör girişi/çıkışı")
                if tk:
                    e["kanit"].append(f"tolerans analizi: {tk.get('formul')}")
                return

    def _giris(self, bl, det, e):
        konn = [r for r in e["cekirdek"] if r in self.konn] or \
            [r for r in (bl.get("uyeler") or {}) if r in self.konn]
        for j in konn:
            pins = self.konn[j].get("pinler") or []
            guc = [f"{p['net']} ({_v(p.get('gerilim'))})" for p in pins if p.get("yon") == "güç"]
            if guc:
                e["islev"] = f"Kartın güç girişi: {j} konnektöründen {', '.join(dict.fromkeys(guc))} alınır"
                e["refs"] += [j] + [p["net"] for p in pins if p.get("yon") == "güç"]
                e["kanit"].append("konnektör pinout'u (sistem analizi)")
        kor = self.uye_rol(bl, r"koruma|ters polarite|TVS|sigorta|fuse|kenetle")
        if kor:
            e["ayrinti"].append("koruma: " + "; ".join(f"{r} — {rol}" for r, rol in kor))
            e["refs"] += [r for r, _ in kor]
        for yon, diger, netler, tur in self.bagli_bloklar(bl.get("ad")):
            if tur == "güç" and yon == "→":
                e.setdefault("_besler", []).append(diger)
        if e.get("_besler"):
            e["ayrinti"].append(f"beslediği bloklar: {len(e['_besler'])}")
        e.pop("_besler", None)

    def _islemci(self, bl, det, e):
        ref = e["cekirdek"][0] if e["cekirdek"] else None
        if not ref:
            return
        c = self.b.components.get(ref)
        amac = self.ic_amac(ref)
        e["islev"] = (f"{ref} ({self.pn(ref)}, {c.type if c else '?'}) kartın kontrol/işlem birimi"
                      + (f" — {amac}" if amac else ""))
        if amac:
            e["kanit"].append(f"IC veritabanı ({ref})")
        e["kanit"].append(f"entegre tipi: {c.type if c else '?'}")
        for s in self.saat:
            if any(str(p).startswith(ref + ".") for p in s.get("tuketen_pinler") or []):
                e["ayrinti"].append(f"saat: {s.get('kaynak')} ({s.get('rol')})")
                e["refs"].append(s.get("kaynak"))
        for r in self.reset:
            for cik in r.get("cikislar") or []:
                if any(str(h).startswith(ref + ".") for h in cik.get("hedef") or []):
                    e["ayrinti"].append(f"{', '.join(cik['hedef'])} ← {r.get('denetleyici')} "
                                        f"({r.get('izlenen')} izleme, {cik.get('net')})")
                    e["refs"].append(r.get("denetleyici"))

    def _surucu(self, bl, det, e):
        ref = e["cekirdek"][0] if e["cekirdek"] else None
        uyeler = set(bl.get("uyeler") or {})
        trs = sorted(r for r, s in self.k.tr.items() if r in uyeler)
        hb = [r for r in trs if str(self.k.tr[r].get("config", "")).startswith("half_bridge")]
        faz = self._faz_dugumleri(hb)
        amac = self.ic_amac(ref) if ref else None
        if hb:
            e["islev"] = (f"{ref} ({self.pn(ref)}) sürücü entegresi {len(hb)} transistörlü "
                          f"{max(1, len(faz))} yarım köprüyü ({', '.join(hb)}) sürer"
                          + (f"; faz çıkış düğümü: {', '.join(faz)}" if faz else ""))
            e["kanit"].append("transistör katı analizi: yarım köprü high/low-side")
            e["refs"] += hb + faz
        elif ref:
            e["islev"] = f"{ref} ({self.pn(ref)}) sürücü entegresi" + (f" — {amac}" if amac else "")
        if amac and hb:
            e["ayrinti"].append(f"{ref} (IC veritabanı): {amac}")
        if amac:
            e["kanit"].append(f"IC veritabanı ({ref})")
        sont = self.uye_rol(bl, r"akım ölçme|şönt|shunt")
        if sont:
            e["ayrinti"].append("akım ölçümü: " + "; ".join(f"{r} — {rol}" for r, rol in sont))
            e["refs"] += [r for r, _ in sont]
        a = next((x for x in det.get("alt_bloklar") or [] if x.get("refdes") == ref), None)
        if a and a.get("besleme"):
            e["ayrinti"].append("besleme: " + ", ".join(
                f"{x['pin']} ← {x['net']} ({_v(x.get('gerilim'))})" for x in a["besleme"]))

    def _faz_dugumleri(self, hb: list[str]) -> list[str]:
        sayac: dict[str, int] = {}
        for r in hb:
            c = self.b.components.get(r)
            for n in (c.connected_nets() if c else []):
                if n in self.k.ground or n in self.k.power or n in self.k.rails:
                    continue
                if any((c2.type or "") == "Resistor" for c2 in
                       (self.b.components.get(x) for x, _p in self.b.nets[n].connections) if c2) and \
                        n.upper().endswith("_G"):
                    continue
                sayac[n] = sayac.get(n, 0) + 1
        return sorted(n for n, s in sayac.items() if s >= 2)

    def _denetleyici(self, bl, det, e):
        ref = e["cekirdek"][0] if e["cekirdek"] else None
        r = next((x for x in self.reset if x.get("denetleyici") == ref), None)
        es = self.esik.get(ref)
        if r:
            cik = "; ".join(f"{c.get('net')} → {', '.join(c.get('hedef') or []) or '?'}"
                            for c in r.get("cikislar") or [])
            e["islev"] = (f"{ref} ({self.pn(ref)}) {r.get('izlenen')} rayını izler"
                          + (f"; tetikleme {_v(es.get('min'))}–{_v(es.get('max'))}" if es else "")
                          + (f"; ray düşünce reset/güç-iyi çıkışı: {cik}" if cik else ""))
            e["refs"] += [r.get("izlenen")] + [c.get("net") for c in r.get("cikislar") or []]
            e["kanit"].append("güç sıralaması: reset zinciri")
            if es:
                e["kanit"].append("tolerans analizi: eşik bölücüsü")

    def _anahtar(self, bl, det, e):
        for ref in e["cekirdek"]:
            st = self.k.tr.get(ref)
            if not st:
                continue
            yuk = st.get("load") or {}
            el = st.get("elements") or {}
            e["islev"] = (f"{ref} ({self.pn(ref)}) {st.get('label') or st.get('config')}: "
                          f"{st.get('drive_net') or '?'} sinyaliyle "
                          + (f"{yuk.get('refdes')} ({yuk.get('type')}, {yuk.get('value')}) yükünü "
                             f"{yuk.get('to')} rayından anahtarlar" if yuk else "yükü anahtarlar"))
            if el.get("flyback"):
                e["ayrinti"].append(f"endüktif yük koruması: {el['flyback']} (flyback diyotu)")
            sur = self._surucu_blok(st.get("drive_net"), bl.get("ad"))
            if sur:
                e["ayrinti"].append(f"sürücü sinyali {st.get('drive_net')} ← {sur}")
            e["refs"] += [st.get("drive_net"), yuk.get("refdes"), yuk.get("to"), el.get("flyback")]
            e["kanit"].append("transistör katı analizi")
            return

    def _surucu_blok(self, net, haric=None):
        if not net:
            return None
        for x in self.akis:
            if net in (x.get("netler") or []):
                adaylar = [x.get("kaynak")] if x.get("kaynak") else list(x.get("bloklar") or [])
                adaylar = [o for o in adaylar if o and o != haric]
                if adaylar:
                    return " / ".join(adaylar)
        return None

    def _analog(self, bl, det, e):
        for ref in e["cekirdek"]:
            d = self.k.op_ops.get(ref)
            if not d:
                continue
            for kn in d.get("channels") or []:
                n = kn.get("nets") or {}
                g = kn.get("gain") or {}
                cumle = (f"{ref}{kn.get('channel') or ''} ({self.pn(ref)}) {kn.get('label') or kn.get('config')}: "
                         f"{n.get('in_p') or '?'} girişini işler"
                         + (f", kazanç {g.get('v_per_v')} V/V ({g.get('formula')})" if g.get("v_per_v") else "")
                         + (f", fc ≈ {kn['cutoff_hz']:g} Hz" if kn.get("cutoff_hz") else "")
                         + f", çıkış {n.get('out') or '?'}")
                if e["islev"]:
                    e["ayrinti"].append(cumle)
                else:
                    e["islev"] = cumle
                hedef = self._net_entegreleri(n.get("out"), ref)
                if hedef:
                    e["ayrinti"].append(f"çıkış {n.get('out')} → {', '.join(hedef)}")
                kaynak = [z.get("from") for z in self.zincir if z.get("from_net") == n.get("in_p")]
                if kaynak:
                    e["ayrinti"].append(f"giriş {n.get('in_p')} ← {', '.join(kaynak)}")
                e["refs"] += [x for x in n.values() if x]
                e["kanit"].append("op-amp katı analizi (geri besleme yolu)")

    def _net_entegreleri(self, net, haric) -> list[str]:
        """Netten (doğrudan ya da tek seri direnç üzerinden) ulaşılan entegre pinleri."""
        if not net or net not in self.b.nets:
            return []
        out = []
        for r, p in self.b.nets[net].connections:
            c = self.b.components.get(r)
            if c is None or r == haric:
                continue
            if is_ic(c):
                out.append(self.k.pin_etiketi(r, p))
            elif (c.type or "") == "Resistor" and len(c.connected_nets()) == 2:
                diger = next(x for x in c.connected_nets() if x != net)
                if diger in self.k.ground or diger in self.k.power:
                    continue
                for r2, p2 in self.b.nets[diger].connections:
                    c2 = self.b.components.get(r2)
                    if c2 is not None and is_ic(c2) and r2 != haric:
                        out.append(f"{self.k.pin_etiketi(r2, p2)} (üzerinden {r})")
        return sorted(dict.fromkeys(out))

    def _sensor(self, bl, det, e):
        """Sensör: tür (IC veritabanı bileşen tipi) + hat + kartta seçili adres."""
        from .funcblocks import sensor_turu
        ref = next((r for r in e["cekirdek"] if self.b.components.get(r) and
                    is_ic(self.b.components[r])), None)
        if not ref:
            return
        tur = sensor_turu(self.b, self.b.components[ref]) or "sensör"
        ek = ""
        i2c = self.i2c_slave(ref)
        if i2c:
            bus, sl = i2c
            ek = " — I2C slave" + (f", adres {sl['adres']}" if sl.get("adres") else
                                   " (adres belirlenemedi)")
            if bus.get("master"):
                ek += f", master {'/'.join(bus['master'])}"
            if sl.get("adres_pinleri"):
                e["ayrinti"].append(f"adres pinleri: {sl['adres_pinleri']}")
            elif sl.get("adres_notu"):
                e["ayrinti"].append(f"adres: {sl['adres_notu']}")
            hatlar = [n for ns in (bus.get("hatlar") or {}).values() for n in ns]
            e["refs"] += list(bus.get("master") or []) + hatlar
            e["kanit"].append("I2C analizi: IC veritabanı adres tablosu + adres pini seviyeleri")
        elif det.get("interfaces"):
            ek = f" — arayüz: {', '.join(det['interfaces'])}"
        e["islev"] = f"{ref} ({self.pn(ref)}): {tur}{ek}"
        e["kanit"].append(f"IC veritabanı bileşen tipi ({ref})")

    def _pld(self, bl, det, e):
        """FPGA/CPLD: tip, bağlı arayüzler, sürdüğü gösterge LED'leri."""
        ref = next((r for r in e["cekirdek"] if self.b.components.get(r) and
                    is_ic(self.b.components[r])), None)
        if not ref:
            return
        c = self.b.components[ref]
        amac = self.ic_amac(ref)
        e["islev"] = (f"{ref} ({self.pn(ref)}) {c.type or 'programlanabilir mantık'} — "
                      "programlanabilir mantık" + (f": {amac}" if amac else "")
                      + (f"; arayüzler: {', '.join(det['interfaces'])}" if det.get("interfaces")
                         else ""))
        led = self.uye_rol(bl, r"^gösterge LED")
        if led:
            e["ayrinti"].append("durum göstergesi: " + ", ".join(r for r, _ in led))
            e["refs"] += [r for r, _ in led]
        e["kanit"].append(f"entegre tipi: {c.type}" + (f"; IC veritabanı ({ref})" if amac else ""))

    def _konnektor(self, bl, det, e):
        for j in e["cekirdek"] or list(bl.get("uyeler") or {}):
            k = self.konn.get(j)
            if not k:
                continue
            pins = k.get("pinler") or []
            guc = list(dict.fromkeys(p["net"] for p in pins if p.get("yon") == "güç"))
            sin = list(dict.fromkeys(p["net"] for p in pins if p.get("yon") not in ("güç", "toprak", "boşta") and p.get("net")))
            e["islev"] = (f"{j} dış bağlantı konnektörü ({len(pins)} pin)"
                          + (f"; güç: {', '.join(guc)}" if guc else "")
                          + (f"; sinyal: {', '.join(sin[:10])}" + (" …" if len(sin) > 10 else "")
                             if sin else ""))
            for z in self.zincir:
                if str(z.get("from", "")).startswith(j + "."):
                    e["ayrinti"].append(f"{z.get('from_net')} → {', '.join(z.get('reaches') or [])}"
                                        + (" (KOPUK)" if z.get("broken") else ""))
            e["refs"] += [j, *guc, *sin[:10]]
            e["kanit"].append("konnektör pinout'u + sinyal zinciri")
            return

    def _hat(self, bl, det, e):
        ad = bl.get("ad") or ""
        netler = []
        for x in self.akis:
            if ad in (x.get("bloklar") or []) or ad in (x.get("kaynak"), x.get("hedef")):
                netler += x.get("netler") or []
        netler = [n for n in dict.fromkeys(netler)
                  if n not in self.k.power and n not in self.k.ground and n not in self.k.rails]
        tip = _HABERLESME.search(ad)
        uc = re.findall(r"\b([A-Z]+\d+)\b", ad.split("—")[-1])
        e["islev"] = (f"{tip.group(0).upper() + ' haberleşme' if tip else 'Sinyal'} hattı: "
                      f"{' ↔ '.join(uc) or '?'}" + (f" ({', '.join(netler[:8])})" if netler else ""))
        pas = self.uye_rol(bl, r"pull-?up|pull-?down|seri|sonlandırma|termination")
        if pas:
            e["ayrinti"].append("hat elemanları: " + "; ".join(f"{r} — {rol}" for r, rol in pas))
            e["refs"] += [r for r, _ in pas]
        e["refs"] += uc + netler[:8]
        e["kanit"].append("blok çekirdeği: entegreler arası hat" + (" + bus analizi" if tip else ""))

    def _genel(self, bl, det, e):
        ref = next((r for r in e["cekirdek"] if self.b.components.get(r) and
                    is_ic(self.b.components[r])), None)
        if ref:
            amac = self.ic_amac(ref)
            if amac:
                e["islev"] = f"{ref} ({self.pn(ref)}): {amac}"
                e["kanit"].append(f"IC veritabanı ({ref})")
                e["guven"] = "orta"
            else:
                e["islev"] = (f"{ref} ({self.pn(ref)}) — işlevi belirlenemedi: IC veritabanında "
                              "doğrulanmış kayıt yok (bağlantıları aşağıda)")
                e["guven"] = "düşük"
            a = next((x for x in det.get("alt_bloklar") or [] if x.get("refdes") == ref), None)
            if a and a.get("sinyal_baglantilari"):
                e["ayrinti"].append("bağlı entegreler: " + ", ".join(
                    f"{x['ic']} ({', '.join(x['netler'])})" for x in a["sinyal_baglantilari"]))
            return
        roller = [self.b.components[r].role for r in sorted(bl.get("uyeler") or {})
                  if self.b.components.get(r) and self.b.components[r].role]
        if roller:
            e["islev"] = f"{bl.get('ad')}: {roller[0]}"
            e["guven"] = "orta"
        else:
            e["islev"] = f"{bl.get('ad')} — işlevi belirlenemedi"
            e["guven"] = "düşük"

    # ------------------------------------------------------------ kart
    def kart(self, bloklar: list[dict]) -> dict:
        b, k = self.b, self.k
        tip = {bl["tur"] for bl in bloklar}
        by = lambda *t: [x for x in bloklar if x["tur"] in t]  # noqa: E731
        ics = [c for c in b.components.values() if is_ic(c)]
        kontrol = sorted(c.refdes for c in ics if (c.type or "") in _KONTROL_TIP)
        hb = sorted(r for r, s in k.tr.items() if str(s.get("config", "")).startswith("half_bridge"))
        yetenek: list[dict] = []

        def ekle(ad, metin, kanit, refs, guven="yüksek"):
            yetenek.append({"yetenek": ad, "metin": metin, "kanit": kanit,
                            "refs": [r for r in dict.fromkeys(refs) if r], "guven": guven})

        # güç
        giris = [x for x in by("power_input", "giris")]
        regs = [(r.get("refdes"), r.get("inputs") or [], o) for r in k.regs for o in r.get("outputs") or []]
        if giris or regs:
            parca = []
            if giris:
                parca.append("giriş: " + "; ".join(x["islev"].replace("Kartın güç girişi: ", "")
                                                   for x in giris))
            if regs:
                parca.append("dönüşüm: " + ", ".join(
                    f"{','.join(i)}→{o} ({_v(k.v.get(o))}, {r})" for r, i, o in regs))
            ekle("güç", ". ".join(parca), ["güç ağacı", "konnektör pinout'u"],
                 [r for r, _i, _o in regs] + [o for _r, _i, o in regs] +
                 [y for x in giris for y in x["refs"]])
        # kontrol
        if kontrol:
            amac = [f"{r} ({self.pn(r)})" for r in kontrol]
            bagli = []
            for x in by("mcu_core", "islemci"):
                for _y, diger, _n, tur in self.bagli_bloklar(x["ad"]):
                    if tur != "güç" and diger not in bagli:
                        bagli.append(diger)
            ekle("kontrol/işlem", f"{', '.join(amac)} kartı yönetir"
                 + (f"; sinyal alışverişi yaptığı bloklar: {'; '.join(bagli)}" if bagli else ""),
                 ["entegre tipi (MCU/FPGA…)", "blok diyagramı (sinyal akışı)"], kontrol)
        # yük sürme
        sur = by("driver")
        anah = by("switch", "kat")
        if sur or anah:
            m = [x["islev"] for x in sur + anah]
            ipucu = sorted({n for n in b.nets if re.search(r"MTR|MOTOR|\bMOT\d|PHASE|FAZ", n, re.I)})
            ekle("yük sürme", "; ".join(m)
                 + (f". Net adı ipucu: {', '.join(ipucu[:6])} (motor/faz adlandırması — "
                    "işlev kanıtı değil, ipucu)" if ipucu and hb else ""),
                 ["transistör katı analizi", "blok tipi: sürücü/anahtar"],
                 [y for x in sur + anah for y in x["refs"]])
        # ölçüm / algılama
        olc, olc_refs = [], []
        for x in by("analog", "amplifier", "filter", "buffer", "comparator"):
            olc.append(x["islev"])
            olc_refs += x["refs"]
        for x in by("supervisor"):
            olc.append(x["islev"])
            olc_refs += x["refs"]
        sont = sorted(c.refdes for c in b.components.values()
                      if c.role and re.search(r"akım ölçme|şönt", c.role))
        if sont:
            olc.append(f"akım ölçme şöntleri: {', '.join(sont)}")
            olc_refs += sont
        for x in by("sensor"):
            olc.append(x["islev"])
            olc_refs += x["refs"]
        for c in sorted(ics, key=lambda c: c.refdes):
            amac = self.ic_amac(c.refdes)
            if amac and _SENSOR.search(amac) and c.refdes not in olc_refs:
                olc.append(f"{c.refdes} ({self.pn(c.refdes)}): {amac}")
                olc_refs.append(c.refdes)
        adc = [x for x in k.iddialar_cache if x["tur"] == "korumalı giriş"] \
            if hasattr(k, "iddialar_cache") else []
        for x in adc:
            olc.append(x["metin"].split(":")[0] + " (süzgeçli/korumalı ölçüm girişi)")
            olc_refs += x["refs"]
        if olc:
            ekle("ölçüm/izleme", "; ".join(olc), ["op-amp katı", "reset zinciri", "topoloji rolü",
                                                  "IC veritabanı"], olc_refs)
        # haberleşme
        hat = [x for x in by("interface_bus", "hat") if _HABERLESME.search(x["islev"])]
        hab = [x for x in self.itf if x.get("comm")
               and not any(str(x.get("type") or "").split("/")[0].upper() in h["islev"].upper()
                           for h in hat)]
        if hab or hat:
            ekle("haberleşme", "; ".join([x["islev"] for x in hat] +
                                         [f"{x.get('type')}: {', '.join(x.get('members') or [])}"
                                          for x in hab]),
                 ["bus analizi", "blok çekirdeği: entegreler arası hat"],
                 [m for x in hab for m in x.get("members") or []]
                 + [y for x in hat for y in x["refs"]])
        # dış arayüz
        kon = sorted(self.konn)
        if kon:
            ekle("dış arayüz", "; ".join(
                f"{j}: " + ", ".join(dict.fromkeys(p["net"] for p in self.konn[j].get("pinler") or []
                                                   if p.get("yon") != "toprak" and p.get("net")))[:160]
                for j in kon), ["konnektör pinout'u"], kon)

        # kart türü (çıkarım — kanıtlarıyla)
        if (sur and hb) and kontrol:
            tur, g, ger = ("MCU kontrollü güç katı / motor-yük sürücü kartı", "yüksek",
                           f"sürücü entegresi + yarım köprü transistörleri ({', '.join(hb)}) + "
                           f"kontrol entegresi ({', '.join(kontrol)})")
        elif sur and hb:
            tur, g, ger = ("güç katı / sürücü kartı", "yüksek",
                           f"sürücü entegresi + yarım köprü ({', '.join(hb)})")
        elif kontrol and (hab or hat or olc):
            tur, g, ger = ("kontrol" + (" ve ölçüm" if olc else "")
                           + (" / haberleşme" if hab or hat else "") + " kartı", "orta",
                           f"kontrol entegresi ({', '.join(kontrol)})"
                           + (" + haberleşme hatları" if hab or hat else "")
                           + (" + ölçüm katları" if olc else ""))
        elif kontrol:
            tur, g, ger = ("kontrol kartı", "orta", f"kontrol entegresi ({', '.join(kontrol)})")
        elif regs and not sur and len(regs) >= max(1, len(ics) // 2):
            tur, g, ger = ("güç kaynağı / dönüştürücü kartı", "orta",
                           f"entegrelerin çoğu regülatör ({len(regs)} çıkış)")
        elif olc:
            tur, g, ger = ("ölçüm/algılama kartı", "orta", "ölçüm katları")
        else:
            tur, g, ger = (None, "düşük", "kart türünü belirleyecek kanıt yok")
        cumle = [f"Bu kart {tur}." if tur else "Kartın türü kanıtla belirlenemedi."]
        sira = ("güç", "kontrol/işlem", "yük sürme", "ölçüm/izleme", "haberleşme", "dış arayüz")
        for ad in sira:
            y = next((x for x in yetenek if x["yetenek"] == ad), None)
            if y:
                cumle.append(f"{ad.capitalize()}: {y['metin']}.")
        return {"kart_turu": {"ad": tur, "guven": g, "gerekce": ger},
                "metin": " ".join(cumle), "yetenekler": yetenek,
                "not": "Yalnız analiz sonuçlarından kurulmuştur; net adları yalnız ipucu olarak "
                       "ve öyle etiketlenerek kullanılır."}


def hesapla(k, iddialar: list) -> tuple[dict, list[dict]]:
    k.iddialar_cache = iddialar
    isl = _Islev(k)
    bloklar = [isl.blok(bl) for bl in isl.bloklar]
    return isl.kart(bloklar), bloklar


# ------------------------------------------------------------- metinler
def islev_metni(kart: dict | None, bloklar: list | None = None) -> list[str]:
    if not kart:
        return ["Kart işlevi çıkarımı yok — kartı yeniden işleyin."]
    t = kart.get("kart_turu") or {}
    s = [f"KART: {t.get('ad') or 'türü belirlenemedi'} (güven: {t.get('guven')}; "
         f"gerekçe: {t.get('gerekce')})", ""]
    for y in kart.get("yetenekler") or []:
        s.append(f"▶ {y['yetenek'].capitalize()}: {y['metin']}")
        s.append(f"   kanıt: {', '.join(y['kanit'])}")
    if bloklar:
        s += ["", "Bloklar ve işlevleri:"]
        s += [f"   • {b['ad']}: {b['islev']}" for b in bloklar]
    s += ["", kart.get("not") or ""]
    return s


def blok_metni(bloklar: list, sadece: list[str] | None = None) -> list[str]:
    secili = [b for b in bloklar if sadece is None or b["ad"] in sadece]
    if not secili:
        return ["Blok bulunamadı."]
    s = []
    for b in secili:
        s.append(f"■ {b['ad']}" + (f" [{b['alt_sistem']}]" if b.get("alt_sistem") else "")
                 + f" — güven: {b.get('guven')}")
        s.append(f"   İşlevi: {b['islev']}")
        s += [f"   • {a}" for a in b.get("ayrinti") or []]
        for d in b.get("dikkat") or []:
            s.append(f"   ⚠ {d}")
        if b.get("kanit"):
            s.append(f"   kanıt: {'; '.join(b['kanit'])}")
    return s


def blok_bul(bloklar: list, soru: str, board) -> list[str]:
    """Sorudaki refdes/blok adı/alt sistem/blok türü kelimesiyle eşleşen bloklar."""
    ql = soru.lower()
    adlar = []
    refs = [r for r in re.findall(r"\b([A-Za-z]{1,4}\d{1,5}[A-Za-z]?)\b", soru)
            if r.upper() in board.components]
    for r in refs:
        for b in bloklar:
            if r.upper() in b["cekirdek"] or r.upper() in b["refs"][:3]:
                adlar.append(b["ad"])
    if adlar:
        return list(dict.fromkeys(adlar))
    # blok adındaki özgül kelimeler (net adı, parça no, "regülatörü" …) önce
    for b in bloklar:
        kel = [w for w in re.findall(r"[\w.]{4,}", b["ad"].lower())]
        if len(kel) >= 2 and sum(1 for w in kel if w in ql) >= 2:
            adlar.append(b["ad"])
    if adlar:
        return list(dict.fromkeys(adlar))
    anahtar = {"sürücü": ("driver",), "surucu": ("driver",), "regülatör": ("voltage_regulator", "regulator"),
               "regulator": ("voltage_regulator", "regulator"), "işlemci": ("mcu_core", "islemci"),
               "mcu": ("mcu_core", "islemci"), "denetleyici": ("supervisor",), "reset": ("supervisor",),
               "anahtar": ("switch", "kat"), "röle": ("switch", "kat"), "analog": ("analog", "amplifier",
               "filter", "buffer", "comparator"), "op-amp": ("analog", "amplifier", "filter", "buffer"),
               "opamp": ("analog", "amplifier", "filter", "buffer"), "süzgeç": ("filter", "analog"),
               "konnektör": ("connector_interface", "konnektor"), "giriş": ("power_input", "giris"),
               "i2c": ("interface_bus", "hat"), "hat": ("interface_bus", "hat")}
    for kel, turler in anahtar.items():
        if re.search(r"(?<!\w)" + re.escape(kel), ql):
            adlar += [b["ad"] for b in bloklar if b["tur"] in turler
                      and (kel not in ("i2c",) or "i2c" in b["ad"].lower())]
    if adlar:
        return list(dict.fromkeys(adlar))
    for b in bloklar:
        alt = (b.get("alt_sistem") or "").lower()
        ilk = alt.split()[0] if alt else ""
        if ilk and len(ilk) >= 3 and re.search(r"(?<!\w)" + re.escape(ilk), ql):
            adlar.append(b["ad"])
    if adlar:
        return list(dict.fromkeys(adlar))
    return list(dict.fromkeys(adlar))
