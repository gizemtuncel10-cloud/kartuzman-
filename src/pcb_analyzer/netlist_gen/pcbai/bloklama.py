"""İşlevsel devre bloklama — blokları net adına ya da şematik sayfasına göre
değil, ELEKTRONİK İŞLEVE göre kurar.

Her blok bir işlevsel ÇEKİRDEK etrafında kurulur:

* **entegre**: türü/işlevi IC veritabanından ve güç ağacından (rail üreten
  entegre regülatördür, sürdüğü yarım köprü sürücü bloğuna girer);
* **transistör katı**: yükü olan anahtar/yükselteç/seviye çevirici katı
  (ör. röle sürücü); yarım köprü ise sürücü entegresinin bloğundadır;
* **güç girişi**: güç konnektörü, giriş koruma elemanları;
* **haberleşme / sinyal hattı**: iki entegre arasında paylaşılan hattın
  elemanları (pull-up, seri sönümleme direnci). Hat türü entegre pin
  künyesinden (veri sayfası pin adı/görevi) gelir.

Pasif ve ayrık elemanlar, devrede gördükleri İŞE göre bir çekirdeğe atanır.
Her atamanın gerekçesi kaydedilir (``board.analysis['bloklama']``):

1. **rol**: topoloji/transistör/op-amp analizinin rolü bir parçayı adıyla
   işaret ediyorsa ("TR0901 gate direnci; sürücü: U0901 GH_A", "charge pump
   kondansatörü — U0901 CP1–CP2", "zamanlama kondansatörü — U3001 CT");
2. **transistör katı elemanı**: katın kontrol direnci, pull-down'ı, yükü,
   flyback diyotu, şöntü;
3. **bölücü**: bölücünün orta noktası hangi entegre pinine gidiyorsa
   (FB/ADJ/SENSE/REF — veri sayfasındaki pin görevi);
4. **lokal net**: elemanın bir neti yalnız tek bloğa dokunuyorsa;
5. **açık-drenaj çekme**: ortak hattaki pull-up, hattı süren çıkış pininin
   (open-drain/push-pull) sahibine;
6. **hat**: iki entegre arasındaki ortak hattın elemanları hat bloğuna;
7. **rail**: rail kondansatörü/bleeder o rail’i ÜRETEN regülatörün bloğuna
   (veri sayfası çıkış kondansatörü gereksinimi), kaynağı olmayan giriş
   rail’inde güç girişi bloğuna;
8. **bağlantı**: kalanlar, toprak ve ortak rail’ler dışındaki netlerle en
   yakın bloğa.

Şematik sayfası yalnız bilgi olarak (``sayfalar``) taşınır; bloğu belirlemez.
"""
from __future__ import annotations

import re

from .classify import is_ic
from .model import Board, Circuit

SOURCE = "fonksiyonel"

_REFDES = re.compile(r"\b([A-Z]{1,4}\d{1,6}[A-Z]?)\b")
_KAT_BLOK = {"low_side_switch", "high_side_switch", "level_shifter",
             "emitter_follower", "common_emitter_amp"}
_KAT_ELEMAN = ("r_ctrl", "r_pull", "r_gs", "d_kapatma", "r_sont", "flyback",
               "r_load", "r_com", "r_bias", "c_bypass")
_KOMUNIKASYON = {"i2c": "I2C", "spi": "SPI", "uart": "UART", "can": "CAN", "usb": "USB",
                 "ethernet": "Ethernet", "lvds": "LVDS", "mipi": "MIPI", "pcie": "PCIe",
                 "hdmi": "HDMI", "sata": "SATA", "ddr": "DDR", "rf": "RF",
                 "clock": "Saat", "reset": "Reset"}
_KATEGORI = {
    "MCU": "İşlemci", "CPU": "İşlemci", "DSP": "Sinyal işlemci", "FPGA": "FPGA",
    "CPLD": "CPLD", "Memory": "Bellek", "Driver": "Sürücü", "LED-Driver": "LED sürücü",
    "Transceiver": "Alıcı-verici", "Ethernet": "Ethernet PHY", "RF": "RF",
    "OpAmp": "Analog", "Comparator": "Karşılaştırıcı", "ADC": "ADC", "DAC": "DAC",
    "Supervisor": "Gerilim denetleyici", "RTC": "Gerçek zaman saati",
    "IO-Expander": "G/Ç genişletici", "Logic": "Mantık", "MUX": "Çoklayıcı",
    "Regulator": "Regülatör",
}
_SIRA = {"giris": 0, "regulator": 1, "islemci": 2, "ic": 3, "kat": 4, "konnektor": 5,
         "hat": 6, "mekanik": 7, "diger": 8}

# atama gerekçesi → güven (deneyimli tasarımcının o atamaya ne kadar güveneceği)
_GUVEN_YUKSEK = ("çekirdek", "rol:", "katının", "bölücü:", "RC süzgeç", "yarım köprü anahtarı",
                 "dekuplaj: en yakın", "koruma:")
_GUVEN_DUSUK = ("bağlantı:", "işlevi bağlantıdan", "giriş rail’i elemanı", "refdes grubu")

_MEKANIK = {"MountingHole", "Fiducial", "Shield", "Heatsink", "Logo"}
_ALT_SISTEM = {
    "giris": "Güç", "regulator": "Güç", "filtre": "Güç",
    "islemci": "Kontrol ve işlem", "konnektor": "Arayüz ve haberleşme",
    "mekanik": "Mekanik", "diger": "Diğer",
}
_TIP_ALT_SISTEM = {
    "Supervisor": "Güç", "Regulator": "Güç",
    "MCU": "Kontrol ve işlem", "CPU": "Kontrol ve işlem", "FPGA": "Kontrol ve işlem",
    "CPLD": "Kontrol ve işlem", "DSP": "Kontrol ve işlem", "Memory": "Kontrol ve işlem",
    "RTC": "Kontrol ve işlem", "IO-Expander": "Kontrol ve işlem", "Logic": "Kontrol ve işlem",
    "MUX": "Kontrol ve işlem",
    "Driver": "Güç katı ve yük sürme", "LED-Driver": "Güç katı ve yük sürme",
    "OpAmp": "Analog ve algılama", "Comparator": "Analog ve algılama",
    "ADC": "Analog ve algılama", "DAC": "Analog ve algılama",
    "Transceiver": "Arayüz ve haberleşme", "Ethernet": "Arayüz ve haberleşme",
    "RF": "Arayüz ve haberleşme",
}


def _guven(neden: str) -> str:
    if neden.startswith(_GUVEN_YUKSEK) or any(k in neden for k in _GUVEN_YUKSEK[1:4]):
        return "yüksek"
    if "grup kuralı doğrulandı" in neden:
        return "orta"
    if neden.startswith(_GUVEN_DUSUK) or "refdes grubu" in neden:
        return "düşük"
    return "orta"


def _refdes_grubu(ref: str) -> int | None:
    """Kurumsal refdes kuralı: 4+ haneli numaranın yüzlükleri sayfa/grup
    numarasıdır (C2901 ↔ U2901 → 29)."""
    m = re.match(r"^[A-Z]+(\d{4,})", ref or "")
    return int(m.group(1)) // 100 if m else None


class _Blok:
    def __init__(self, anahtar: str, tur: str, cekirdek: list[str]):
        self.anahtar = anahtar
        self.tur = tur
        self.cekirdek = list(cekirdek)
        self.uyeler: dict[str, str] = {r: "çekirdek" for r in cekirdek}
        self.ad = anahtar
        self.ozet = ""


class _Kurucu:
    def __init__(self, board: Board):
        self.b = board
        self.ground = {n for n, x in board.nets.items() if x.net_class == "ground"}
        pt = board.analysis.get("power_tree") or {}
        self.rails = {r["net"]: r for r in pt.get("rails", [])}
        self.power = {n for n, x in board.nets.items() if x.net_class == "power"} | set(self.rails)
        self.bloklar: dict[str, _Blok] = {}
        self.sahip: dict[str, str] = {}               # refdes → blok anahtarı
        self.stages = {s["refdes"]: s for s in
                       (board.analysis.get("transistors") or {}).get("stages", [])}

    # ---------------------------------------------------------- yardımcılar
    def blok_ekle(self, anahtar, tur, cekirdek) -> _Blok:
        b = self.bloklar.get(anahtar)
        if b is None:
            b = self.bloklar[anahtar] = _Blok(anahtar, tur, cekirdek)
        for r in cekirdek:
            self.sahip[r] = anahtar
            b.uyeler.setdefault(r, "çekirdek")
        return b

    def ata(self, ref: str, anahtar: str, neden: str) -> bool:
        if ref in self.sahip or anahtar not in self.bloklar:
            return False
        self.sahip[ref] = anahtar
        self.bloklar[anahtar].uyeler[ref] = neden
        return True

    def netler(self, ref):
        c = self.b.components.get(ref)
        return c.connected_nets() if c else []

    def pin(self, ref, pn):
        c = self.b.components.get(ref)
        return next((p for p in c.pins if str(p.pin) == str(pn)), None) if c else None

    def net_bloklari(self, net, haric=None) -> set[str]:
        n = self.b.net(net)
        out = set()
        for r, _p in (n.connections if n else []):
            if r != haric and r in self.sahip:
                out.add(self.sahip[r])
        return out

    def ortak_ray(self, net) -> bool:
        return net in self.ground or (net in self.power and
                                      len(self.net_bloklari(net)) > 1)

    # ---------------------------------------------------------- çekirdekler
    def cekirdekler(self):
        b = self.b
        uretici = {}
        for n, r in self.rails.items():
            for u in r.get("produced_by") or []:
                uretici.setdefault(u, []).append(n)
        for ref in sorted(b.components):
            c = b.components[ref]
            if not is_ic(c):
                continue
            tur = "regulator" if ref in uretici or c.type == "Regulator" else \
                "islemci" if c.type in ("MCU", "CPU", "FPGA", "DSP", "CPLD") else "ic"
            self.blok_ekle(ref, tur, [ref])
        # transistör katları: yarım köprü sürücünün bloğuna, yüklü katlar kendi bloğu
        for ref, st in sorted(self.stages.items()):
            if st.get("config", "").startswith("half_bridge"):
                drv = (st.get("driver") or "").split(" ")[0]
                if drv in self.bloklar:
                    self.ata(ref, drv, f"yarım köprü anahtarı; {st.get('driver')} pini sürer")
                    continue
                es = (st.get("half_bridge") or {}).get("es")
                anahtar = "kopru:" + "/".join(sorted([ref, es] if es else [ref]))
                self.blok_ekle(anahtar, "kat", [ref])
            elif st.get("config") in _KAT_BLOK:
                self.blok_ekle(ref, "kat", [ref])
        # güç girişi: güç konnektörü ve kaynağı olmayan giriş raylarındaki koruma
        giris = []
        for ref in sorted(b.components):
            c = b.components[ref]
            if c.type == "Connector":
                ns = c.connected_nets()
                if ns and all(n in self.power or n in self.ground for n in ns) and \
                        any(n in self.power for n in ns):
                    giris.append(ref)
        if giris:
            self.blok_ekle("giris", "giris", giris)
        # sinyal taşıyan konnektör: kendi arayüz bloğu (seri/koruma elemanları
        # özel net kuralıyla ona katılır)
        for ref in sorted(b.components):
            c = b.components[ref]
            if c.type == "Connector" and ref not in self.sahip and \
                    any(n not in self.power and n not in self.ground for n in c.connected_nets()):
                self.blok_ekle(ref, "konnektor", [ref])

    # ---------------------------------------------------------- kurallar
    def kural_kat(self) -> bool:
        degisti = False
        for ref, st in self.stages.items():
            anahtar = self.sahip.get(ref)
            if anahtar is None:
                continue
            el = st.get("elements") or {}
            refs = []
            for k in _KAT_ELEMAN:
                v = el.get(k)
                for x in (v if isinstance(v, list) else [v] if v else []):
                    refs.append((str(x).split(" ")[0], k))
            yuk = (st.get("load") or {}).get("refdes")
            if yuk:
                refs.append((yuk, "yük"))
            for r, k in refs:
                if r in self.b.components:
                    degisti |= self.ata(r, anahtar, f"{ref} katının {k} elemanı")
        return degisti

    def kural_rol(self) -> bool:
        degisti = False
        for ref in sorted(self.b.components):
            if ref in self.sahip:
                continue
            c = self.b.components[ref]
            rol = c.role or ""
            if not rol:
                continue
            # RC süzgeç kondansatörü: seri direnciyle aynı blok
            if rol.startswith("RC filtre kondansatörü"):
                for n in self.netler(ref):
                    es = next((r for r, _p in (self.b.net(n).connections if self.b.net(n) else [])
                               if r in self.sahip and (self.b.components[r].role or "")
                               .startswith("RC filtre seri direnci")), None)
                    if es:
                        degisti |= self.ata(ref, self.sahip[es], f"RC süzgeç: {es} ile birlikte")
                        break
                continue
            # bölücü: orta nokta netindeki entegre pini
            if "bölücü" in rol:
                m = re.search(r"—\s*(\S+)\s*→\s*(\S+)", rol)
                orta = None
                if m:
                    a, bnet = m.group(1), m.group(2).rstrip(",")
                    orta = bnet if "üst" in rol else a
                if orta and self.b.net(orta):
                    ic = [(r, p) for r, p in self.b.net(orta).connections
                          if r in self.b.components and is_ic(self.b.components[r])]
                    if ic and ic[0][0] in self.sahip:
                        pp = self.pin(*ic[0])
                        degisti |= self.ata(ref, self.sahip[ic[0][0]],
                                            f"bölücü: orta nokta {orta} → {ic[0][0]}."
                                            f"{pp.name if pp is not None and pp.name else ic[0][1]}")
                        continue
            for r in _REFDES.findall(rol):
                if r != ref and r in self.sahip:
                    degisti |= self.ata(ref, self.sahip[r], f"rol: {rol}")
                    break
        return degisti

    def kural_ozel_net(self) -> bool:
        degisti = False
        for ref in sorted(self.b.components):
            if ref in self.sahip:
                continue
            if (self.b.components[ref].role or "").startswith("RC filtre kondansatörü"):
                continue                    # seri direnciyle birlikte atanır (rol kuralı)
            for n in self.netler(ref):
                if n in self.ground:
                    continue
                bl = self.net_bloklari(n, haric=ref)
                if len(bl) == 1 and not (n in self.power and self._ray_paylasimli(n)):
                    hedef = next(iter(bl))
                    degisti |= self.ata(ref, hedef, f"lokal net: {n} yalnız bu bloğa gider")
                    break
        return degisti

    def _ray_paylasimli(self, net) -> bool:
        """Rail birden çok entegreyi besliyorsa (ortak rail) lokal net sayılmaz."""
        n = self.b.net(net)
        ics = {r for r, _p in (n.connections if n else [])
               if r in self.b.components and is_ic(self.b.components[r])}
        return len(ics) > 1

    def kural_cekme_ve_hat(self) -> bool:
        degisti = False
        for ref in sorted(self.b.components):
            if ref in self.sahip:
                continue
            c = self.b.components[ref]
            ns = c.connected_nets()
            if len(ns) != 2:
                continue
            sinyal = [n for n in ns if n not in self.power and n not in self.ground]
            if not sinyal:
                continue
            # pull-up/down: hattı süren çıkış pininin sahibi (yalnız direnç)
            if len(sinyal) == 1:
                if c.type != "Resistor":
                    continue
                n = sinyal[0]
                hat_ic = self._hat_icleri(n)
                sinif = self.b.net(n).net_class if self.b.net(n) else None
                if sinif in _KOMUNIKASYON and sinif not in ("reset", "clock") and len(hat_ic) >= 2:
                    degisti |= self._hat(ref, n, hat_ic, f"{_KOMUNIKASYON[sinif]} hattının "
                                         f"{'pull-down' if any(x in self.ground for x in ns) else 'pull-up'} direnci")
                    continue
                surucu, okuyan = [], []
                for r, pn in self.b.net(n).connections:
                    cc = self.b.components.get(r)
                    if cc is None or not is_ic(cc) or r not in self.sahip:
                        continue
                    p = self.pin(r, pn)
                    tip = (p.pintype or "") if p is not None else ""
                    (surucu if tip in ("output", "open_collector", "open_drain", "tristate")
                     else okuyan).append((r, p))
                yon = "pull-down" if any(x in self.ground for x in ns) else "pull-up"
                if len(surucu) == 1:
                    r, p = surucu[0]
                    degisti |= self.ata(ref, self.sahip[r],
                                        f"{yon} direnci: {n} hattını {r}."
                                        f"{p.name if p is not None and p.name else ''} çıkışı sürer")
                    continue
                ics = sorted({r for r, _p in surucu + okuyan})
                if len(ics) >= 2:
                    degisti |= self._hat(ref, n, ics, f"hattın {yon} direnci")
                elif len(ics) == 1:
                    degisti |= self.ata(ref, self.sahip[ics[0]],
                                        f"{yon} direnci: {n} → {ics[0]} girişi (seviye/strap)")
                continue
            # seri eleman: iki tarafta farklı entegreler
            a, bnet = sinyal
            ica = self._ic_on(a)
            icb = self._ic_on(bnet)
            if ica and icb and set(ica) != set(icb):
                degisti |= self._hat(ref, a, sorted(set(ica) | set(icb)),
                                     f"seri eleman: {a} ↔ {bnet}")
        return degisti

    def _jtag_netleri(self) -> set[str]:
        if not hasattr(self, "_jtag"):
            sig = (self.b.analysis.get("jtag") or {}).get("signals") or {}
            self._jtag = {n for nets in sig.values() for n in (nets or [])}
        return self._jtag

    def _hat_icleri(self, net) -> list[str]:
        """Hattaki entegreler: doğrudan ve seri sönümleme direnci (≤ 100 Ω)
        arkasındakiler."""
        from .topology import parse_r
        ics = set(self._ic_on(net))
        n = self.b.net(net)
        for r, _p in (n.connections if n else []):
            c = self.b.components.get(r)
            if c is None or c.type != "Resistor" or len(c.connected_nets()) != 2:
                continue
            v = parse_r(c.value)
            o = [x for x in c.connected_nets() if x != net][0]
            if v is not None and v <= 100 and o not in self.power and o not in self.ground:
                ics |= set(self._ic_on(o))
        return sorted(ics)

    def _ic_on(self, net):
        n = self.b.net(net)
        return [r for r, _p in (n.connections if n else [])
                if r in self.b.components and is_ic(self.b.components[r])]

    def _hat(self, ref, net, ics, neden) -> bool:
        sinif = self.b.net(net).net_class if self.b.net(net) else None
        # karşı tarafın hatlarına da bak (seri direnç arkasındaki asıl hat sınıfı)
        if sinif not in _KOMUNIKASYON:
            for n2 in self.netler(ref):
                s2 = self.b.net(n2).net_class if self.b.net(n2) else None
                if s2 in _KOMUNIKASYON:
                    sinif = s2
                    break
        etiket = _KOMUNIKASYON.get(sinif, "Sinyal")
        if etiket == "Sinyal" and any(n in self._jtag_netleri() for n in self.netler(ref)):
            etiket = "JTAG"
        anahtar = f"hat:{etiket}:{'/'.join(ics)}"
        if anahtar not in self.bloklar:
            bl = self.blok_ekle(anahtar, "hat", [])
            bl.ad = f"{etiket} hattı — {' ↔ '.join(ics)}"
        return self.ata(ref, anahtar, neden)

    def kural_koruma(self) -> bool:
        """Koruma elemanları: konnektör hattındaki TVS/ESD → konnektör bloğu;
        kaynağı kartta olmayan giriş rail’indeki TVS, sigorta, ters polarite →
        güç girişi."""
        degisti = False
        for ref in sorted(self.b.components):
            if ref in self.sahip:
                continue
            c = self.b.components[ref]
            rol = c.role or ""
            koruma = rol.startswith(("TVS/ESD", "ters polarite", "zener diyot")) or \
                c.type == "Fuse"
            if not koruma:
                continue
            for n in self.netler(ref):
                if n in self.ground:
                    continue
                kon = [r for r, _p in self.b.net(n).connections
                       if r in self.sahip and self.bloklar[self.sahip[r]].tur in ("konnektor",
                                                                                  "giris")]
                if kon:
                    degisti |= self.ata(ref, self.sahip[kon[0]],
                                        f"koruma: {n} hattı {kon[0]} konnektöründen gelir"
                                        + (f" ({rol})" if rol else ""))
                    break
                if n in self.power and "giris" in self.bloklar and not self._uretici(n):
                    degisti |= self.ata(ref, "giris", f"koruma: {n} giriş rail’i"
                                        + (f" ({rol})" if rol else ""))
                    break
        return degisti

    def _uretici(self, ray) -> list[str]:
        """Rail’i kartta üreten (konnektör olmayan) parçalar."""
        # güç ağacı "üretici" listesine seri pasifleri (ferrit, bölücü direnci)
        # de koyar; rayı gerçekten üreten yalnız entegredir (regülatör)
        return [u for u in (self.rails.get(ray, {}).get("produced_by") or [])
                if u in self.b.components and is_ic(self.b.components[u])]

    def _dis_kaynak(self, ray) -> list[str]:
        """Rail’i karta getiren konnektörler."""
        return [u for u in (self.rails.get(ray, {}).get("produced_by") or [])
                if u in self.b.components and (self.b.components[u].type or "") == "Connector"]

    def _konum(self, ref):
        c = self.b.components.get(ref)
        pos = getattr(c, "position", None) if c else None
        if pos and len(pos) >= 2 and all(isinstance(x, (int, float)) for x in pos[:2]):
            return float(pos[0]), float(pos[1])
        return None

    def kural_dekuplaj(self) -> bool:
        """Rail↔toprak kondansatörü (dekuplaj): o rail ile beslenen entegrelerden
        hangisine ait olduğu yerleşim (en yakın), şematik sayfası ya da refdes
        grubu ile belirlenir. Hiçbiri tek aday vermezse rail kuralına kalır
        (rail’i üreten regülatör)."""
        degisti = False
        for ref in sorted(self.b.components):
            if ref in self.sahip:
                continue
            c = self.b.components[ref]
            ns = self.netler(ref)
            if c.type != "Capacitor" or len(ns) != 2:
                continue
            raylar = [n for n in ns if n in self.power and n not in self.ground]
            if len(raylar) != 1 or not any(n in self.ground for n in ns):
                continue
            ray = raylar[0]
            aday = []                                  # (ic, pin) — rayla beslenen entegre pinleri
            for r, pn in self.b.net(ray).connections:
                cc = self.b.components.get(r)
                if cc is None or not is_ic(cc) or r not in self.sahip:
                    continue
                p = self.pin(r, pn)
                aday.append((r, p))
            ics = sorted({r for r, _p in aday})
            if len(ics) < 2:
                continue                               # tek aday: özel net/ray kuralı yeter
            secim, kanit = None, None
            kc = self._konum(ref)
            if kc:
                mesafe = sorted(((kc[0] - k[0]) ** 2 + (kc[1] - k[1]) ** 2, r)
                                for r in ics if (k := self._konum(r)))
                if mesafe and (len(mesafe) == 1 or mesafe[0][0] < mesafe[1][0] * 0.5):
                    secim, kanit = mesafe[0][1], f"en yakın yerleşim ({mesafe[0][0] ** 0.5:.1f})"
            if secim is None and c.sheet:
                ayni = [r for r in ics if self.b.components[r].sheet == c.sheet]
                if len(ayni) == 1:
                    secim, kanit = ayni[0], f"aynı şematik sayfası ({c.sheet})"
            if secim is None:
                g = _refdes_grubu(ref)
                ayni = [r for r in ics if g is not None and _refdes_grubu(r) == g]
                if len(ayni) == 1:
                    oran = self._grup_orani()
                    secim = ayni[0]
                    kanit = (f"aynı refdes grubu ({g:02d}xx; kartta grup kuralı doğrulandı: "
                             f"kesin atamaların %{oran * 100:.0f}'i çekirdeğiyle aynı grupta)"
                             if oran >= 0.6 else f"aynı refdes grubu ({g:02d}xx)")
            if secim is None:
                continue
            pin = next((p for r, p in aday if r == secim and p is not None), None)
            pin_txt = f"{secim}.{pin.name or pin.pin}" if pin is not None else secim
            onek = "dekuplaj: en yakın" if kanit.startswith("en yakın") else "dekuplaj:"
            degisti |= self.ata(ref, self.sahip[secim],
                                f"{onek} — {ray} rail’inde {pin_txt} beslemesi; {kanit}"
                                if onek != "dekuplaj:" else
                                f"dekuplaj: {ray} rail’inde {pin_txt} beslemesi; {kanit}")
        return degisti

    def _grup_orani(self) -> float:
        """Kartta refdes grup kuralı (C2901 ↔ U2901) kullanılıyor mu: kesin
        kanıtla (rol/kat/bölücü) atanmış pasiflerin çekirdeğiyle aynı grupta
        olma oranı."""
        if hasattr(self, "_oran"):
            return self._oran
        top = ayni = 0
        for b in self.bloklar.values():
            gc = {_refdes_grubu(r) for r in b.cekirdek} - {None}
            if not gc:
                continue
            for r, n in b.uyeler.items():
                g = _refdes_grubu(r)
                if g is None or r in b.cekirdek or _guven(n) != "yüksek":
                    continue
                top += 1
                ayni += g in gc
        self._oran = ayni / top if top >= 5 else 0.0
        return self._oran

    def _turetilmis(self) -> dict:
        """Filtreli/türetilmiş rail: kartta üreticisi olmayan, başka bir rail’den
        ferrit/bobin/küçük direnç (≤ 10 Ω) ile beslenen rail → (kaynak rail, eleman)."""
        if hasattr(self, "_turet"):
            return self._turet
        from .topology import parse_r
        out = {}
        for c in self.b.components.values():
            ns = c.connected_nets()
            if len(ns) != 2 or not all(n in self.power and n not in self.ground for n in ns):
                continue
            seri = c.type in ("FerriteBead", "Inductor") or \
                (c.type == "Resistor" and (parse_r(c.value) or 1e9) <= 10) or \
                (c.type == "Diode" and (c.role or "").startswith("ters polarite"))
            if not seri:
                continue
            a, b = ns
            for hedef, kaynak in ((a, b), (b, a)):
                if c.type == "Diode" and hedef != (c.role or "").split("→")[-1].split(";")[0].strip():
                    continue                       # diyot yalnız anot → katot yönünde besler
                if not self._uretici(hedef) and (self._uretici(kaynak) or
                                                 self.rails.get(kaynak, {}).get("produced_by")):
                    out.setdefault(hedef, (kaynak, c.refdes))
        self._turet = out
        return out

    def kural_filtreli_ray(self) -> bool:
        degisti = False
        tur = self._turetilmis()
        for ref in sorted(self.b.components):
            if ref in self.sahip:
                continue
            ns = self.netler(ref)
            if any(n not in self.power and n not in self.ground for n in ns):
                continue
            ray = next((n for n in ns if n in tur), None)
            if ray is None:
                continue
            kaynak, eleman = tur[ray]
            ics = sorted({r for r in self._ic_on(ray) if r in self.sahip})
            if len(ics) == 1:
                hedef, neden = self.sahip[ics[0]], f"{ics[0]} için yerel besleme filtresi"
            else:
                ureten = self._uretici(kaynak) or [u for u in (self.rails.get(kaynak, {})
                                                               .get("produced_by") or [])]
                ureten = [u for u in ureten if u in self.sahip]
                if not ureten:
                    continue
                hedef, neden = self.sahip[ureten[0]], f"{kaynak} rail’inden türetilmiş"
            degisti |= self.ata(ref, hedef, f"filtreli rail: {ray} ({eleman} ile {kaynak}'dan "
                                            f"türetilmiş); {neden}")
        return degisti

    def kural_test_noktasi(self) -> bool:
        degisti = False
        for ref in sorted(self.b.components):
            c = self.b.components[ref]
            if ref in self.sahip or c.type != "TestPoint":
                continue
            ns = [n for n in self.netler(ref) if n not in self.ground]
            if not ns:
                continue
            n = ns[0]
            hedef = None
            if n in self.power:
                u = self._uretici(n)
                hedef = self.sahip.get(u[0]) if u else ("giris" if "giris" in self.bloklar else None)
            if hedef is None:
                surucu = []
                for r, pn in self.b.net(n).connections:
                    p = self.pin(r, pn)
                    if r in self.sahip and p is not None and (p.pintype or "") in (
                            "output", "open_collector", "open_drain", "power_out"):
                        surucu.append(r)
                hedef = self.sahip[surucu[0]] if surucu else None
            if hedef is None:
                bl = sorted(self.net_bloklari(n, haric=ref))
                hedef = bl[0] if len(bl) == 1 else None
            if hedef:
                degisti |= self.ata(ref, hedef, f"test noktası: {n} erişimi")
        return degisti

    def kural_mekanik(self) -> bool:
        degisti = False
        for ref in sorted(self.b.components):
            c = self.b.components[ref]
            if ref in self.sahip:
                continue
            ns = self.netler(ref)
            if c.type in _MEKANIK or not ns or all(n in self.ground for n in ns):
                if "mekanik" not in self.bloklar:
                    self.blok_ekle("mekanik", "mekanik", [])
                degisti |= self.ata(ref, "mekanik",
                                    "mekanik/şasi: elektriksel işlevi yok"
                                    + (" (yalnız toprağa bağlı)" if ns else " (bağlantısız)"))
        return degisti

    def kural_ray(self) -> bool:
        degisti = False
        for ref in sorted(self.b.components):
            if ref in self.sahip:
                continue
            ns = self.netler(ref)
            raylar = [n for n in ns if n in self.power and n not in self.ground]
            if not raylar or any(n not in self.power and n not in self.ground for n in ns):
                continue
            for ray in raylar:
                # konnektör ray "üretmez", yalnız dışarıdan getirir; seri pasifler
                # de üretici değildir
                ureten = [u for u in self._uretici(ray) if u in self.sahip]
                if ureten:
                    degisti |= self.ata(ref, self.sahip[ureten[0]],
                                        f"rail elemanı: {ray} rail’ini {ureten[0]} üretir")
                    break
            else:
                # kaynağı kartta olmayan ray: tek entegre tüketicisi varsa onun
                # giriş elemanı (ör. regülatör giriş kondansatörü)
                tek = None
                for ray in raylar:
                    ics = {r for r in self._ic_on(ray) if r in self.sahip}
                    if len(ics) == 1:
                        tek = (ray, next(iter(ics)))
                        break
                if tek:
                    degisti |= self.ata(ref, self.sahip[tek[1]],
                                        f"giriş elemanı: {tek[0]} rail’inin tek entegre "
                                        f"tüketicisi {tek[1]}")
                elif "giris" in self.bloklar:
                    degisti |= self.ata(ref, "giris",
                                        f"giriş rail’i elemanı ({', '.join(raylar)}; kartta "
                                        "üreten regülatör yok)")
        return degisti

    def kural_ray_grubu(self) -> bool:
        """Yalnız rail’e ve toprağa dokunan atanmamış küçük grup (ör. güç
        göstergesi LED + akım direnci): o rail’i üreten bloğa."""
        degisti = False
        for ref in sorted(self.b.components):
            if ref in self.sahip:
                continue
            grup, raylar, sinir, dis = {ref}, set(), [ref], False
            while sinir and not dis:
                yeni = []
                for r in sinir:
                    for n in self.netler(r):
                        if n in self.ground:
                            continue
                        if n in self.power:
                            raylar.add(n)
                            continue
                        for r2, _p in self.b.net(n).connections:
                            if r2 in self.sahip:
                                dis = True
                            elif r2 not in grup:
                                grup.add(r2)
                                yeni.append(r2)
                sinir = yeni
            if dis or not raylar or len(grup) > 6:
                continue
            ray = sorted(raylar)[0]
            ureten = [u for u in (self.rails.get(ray, {}).get("produced_by") or [])
                      if u in self.sahip]
            hedef = self.sahip[ureten[0]] if ureten else ("giris" if "giris" in self.bloklar
                                                          else None)
            if hedef is None:
                continue
            for r in sorted(grup):
                rol = self.b.components[r].role or ""
                degisti |= self.ata(r, hedef, f"{ray} rail’inden beslenen yerel devre"
                                    + (f" ({rol})" if rol else ""))
        return degisti

    def kural_baglanti(self) -> bool:
        """Kalanlar: toprak ve ortak rail’ler dışındaki netlerle en yakın blok."""
        degisti = False
        for ref in sorted(self.b.components):
            if ref in self.sahip:
                continue
            gorulen, sinir = {ref}, [ref]
            for _ in range(4):
                yeni, bulunan = [], None
                for r in sinir:
                    for n in self.netler(r):
                        if n in self.ground or self._ray_paylasimli(n):
                            continue
                        for r2, _p in self.b.net(n).connections:
                            if r2 in gorulen:
                                continue
                            gorulen.add(r2)
                            if r2 in self.sahip:
                                bulunan = bulunan or (r2, n)
                            else:
                                yeni.append(r2)
                if bulunan:
                    degisti |= self.ata(ref, self.sahip[bulunan[0]],
                                        f"bağlantı: {bulunan[1]} üzerinden {bulunan[0]}")
                    break
                sinir = yeni
        return degisti

    # ---------------------------------------------------------- adlandırma
    def adlandir(self):
        for b in self.bloklar.values():
            if b.tur == "hat":
                b.ozet = "İki entegre arasındaki ortak hattın elemanları"
                continue
            if b.tur == "konnektor":
                c = self.b.components[b.cekirdek[0]]
                siniflar = sorted({_KOMUNIKASYON.get(self.b.net(n).net_class, "")
                                   for n in c.connected_nets() if self.b.net(n)} - {""})
                b.ad = f"Konnektör arayüzü — {c.refdes}" + (f" ({', '.join(siniflar)})"
                                                            if siniflar else "")
                b.ozet = "Kart dışı bağlantı: " + ", ".join(c.connected_nets())
                continue
            if b.tur == "giris":
                b.ad = "Güç girişi ve koruma"
                b.ozet = "Güç konnektörü ve giriş rail’indeki koruma/filtre elemanları"
                continue
            if b.anahtar == "mekanik":
                b.ad = "Mekanik / şasi"
                b.ozet = "Montaj delikleri, fiducial, ekran gibi elektriksel işlevi olmayan parçalar"
                continue
            if b.anahtar == "diger":
                b.ad = "Atanamayan elemanlar"
                b.ozet = "İşlevi bağlantıdan belirlenemeyen elemanlar"
                continue
            ref = b.cekirdek[0]
            c = self.b.components[ref]
            pn = c.manufacturer_pn or c.part_number or c.value or ""
            if b.tur == "kat":
                st = self.stages.get(ref) or {}
                yuk = (st.get("load") or {}).get("refdes")
                b.ad = f"{st.get('label') or 'Transistör katı'} — {ref}" + (f" → {yuk}" if yuk else "")
                b.ozet = st.get("evidence") or ""
                continue
            uretir = sorted(n for n, r in self.rails.items() if ref in (r.get("produced_by") or []))
            if uretir:
                b.ad = f"{', '.join(uretir)} regülatörü — {ref} ({pn})"
                giris = sorted({p.net for p in c.pins if p.net in self.power and p.net not in uretir
                                and p.net not in self.ground})
                b.ozet = f"{ref} {', '.join(giris) or '?'} → {', '.join(uretir)}"
                continue
            kat = _KATEGORI.get(c.type or "", "Entegre")
            if kat == "Entegre":
                # tipi bilinmeyen entegre: IC veritabanı kategorisi (ör. sensör)
                from .funcblocks import sensor_turu
                st = sensor_turu(self.b, c)
                if st:
                    kat = st[0].upper() + st[1:]
            kopru = sorted(r for r, a in self.sahip.items() if a == b.anahtar and
                           self.stages.get(r, {}).get("config", "").startswith("half_bridge"))
            if kopru:
                b.ad = f"{kat} + yarım köprü — {ref} ({pn}), {'/'.join(kopru)}"
            elif c.type == "Supervisor":
                izlenen = self._izlenen_ray(c)
                b.ad = f"{kat} — {ref} ({pn})" + (f", {izlenen} izleme" if izlenen else "")
            elif c.type == "OpAmp":
                st = next((s for s in (self.b.analysis.get("opamps") or {}).get("stages", [])
                           if (s.get("refdes") or s.get("name", "")).startswith(ref)), None)
                b.ad = f"{kat} — {ref} ({pn})" + (f": {st['label'].lower()}" if st and st.get("label")
                                                  else "")
            else:
                islev = ""
                if c.function and kat == "Entegre":
                    islev = re.split(r"[,;.(]", c.function, maxsplit=1)[0].strip()
                    islev = islev if len(islev) <= 70 else ""
                b.ad = f"{kat} — {ref} ({pn})" + (f": {islev}" if islev else "")
            b.ozet = (c.function or "")[:200]

    def _izlenen_ray(self, c) -> str | None:
        for p in c.pins:
            if (p.name or "").upper().lstrip("/") in ("SENSE", "VSENSE", "IN", "VIN_SENSE") and p.net:
                for r, _pn in self.b.net(p.net).connections:
                    rc = self.b.components.get(r)
                    if rc is not None and rc.type == "Resistor":
                        for n in rc.connected_nets():
                            if n != p.net and n in self.power and n not in self.ground:
                                return n
        return None

    # ---------------------------------------------------------- ana akış
    def kur(self) -> list[Circuit]:
        self.cekirdekler()
        for kural in (self.kural_kat, self.kural_rol, self.kural_kat, self.kural_koruma,
                      self.kural_test_noktasi, self.kural_cekme_ve_hat,
                      self.kural_filtreli_ray, self.kural_ozel_net, self.kural_rol,
                      self.kural_dekuplaj, self.kural_ray, self.kural_ozel_net,
                      self.kural_rol, self.kural_ray_grubu, self.kural_mekanik,
                      self.kural_baglanti):
            while kural():
                pass
        kalan = [r for r in sorted(self.b.components) if r not in self.sahip]
        if kalan:
            self.blok_ekle("diger", "diger", [])
            for r in kalan:
                self.ata(r, "diger", "işlevi bağlantıdan belirlenemedi")
        self.adlandir()
        # boş blokları at, adları benzersizleştir
        bloklar = [b for b in self.bloklar.values() if b.uyeler]
        bloklar.sort(key=lambda b: (_SIRA.get(b.tur, 9), b.anahtar))
        gorulen, out = set(), []
        for b in bloklar:
            ad, i = b.ad, 2
            while ad in gorulen:
                ad, i = f"{b.ad} ({i})", i + 1
            gorulen.add(ad)
            b.ad = ad
            uyeler = sorted(b.uyeler)
            netler = []
            for r in uyeler:
                for n in self.netler(r):
                    if n not in netler:
                        netler.append(n)
            out.append(Circuit(name=ad, members=uyeler, nets=sorted(netler),
                               summary=b.ozet or None, source=SOURCE))
        sayfalar = {}
        for b in bloklar:
            sayfalar[b.ad] = sorted({self.b.components[r].sheet for r in b.uyeler
                                     if self.b.components[r].sheet})
        alt = {b.ad: self._alt_sistem(b) for b in bloklar}
        akis = self._sinyal_akisi(bloklar)
        denetim = self._denetim(bloklar)
        guven_say: dict[str, int] = {}
        for b in bloklar:
            for r, n in b.uyeler.items():
                g = _guven(n)
                guven_say[g] = guven_say.get(g, 0) + 1
        alt_sistemler: dict[str, list] = {}
        for b in bloklar:
            alt_sistemler.setdefault(alt[b.ad], []).append(b.ad)
        self.b.analysis["bloklama"] = {
            "yontem": ("işlevsel bloklama: çekirdek (entegre / transistör katı / güç girişi / "
                       "konnektör / hat) + atama kuralları (rol, kat elemanı, bölücü orta "
                       "noktası, koruma, açık-drenaj çekme, hat, lokal net, dekuplaj yakınlığı "
                       "— yerleşim/sayfa/refdes grubu, filtreli rail, rail üreticisi/tek "
                       "tüketici, test noktası, rail’den beslenen yerel devre, mekanik, "
                       "bağlantı); net adı ve şematik sayfası bloğu belirlemez"),
            "bloklar": [{"ad": b.ad, "tur": b.tur, "alt_sistem": alt[b.ad],
                         "cekirdek": b.cekirdek,
                         "uyeler": {r: b.uyeler[r] for r in sorted(b.uyeler)},
                         "guven": {r: _guven(b.uyeler[r]) for r in sorted(b.uyeler)},
                         **({"sayfalar": sayfalar[b.ad]} if sayfalar[b.ad] else {})}
                        for b in bloklar],
            "alt_sistemler": {k: v for k, v in sorted(alt_sistemler.items())},
            "sinyal_akisi": akis,
            "denetim": denetim,
            "ozet": {"blok": len(bloklar),
                     "atanamayan": len(self.bloklar["diger"].uyeler) if "diger" in self.bloklar
                     else 0,
                     "guven": guven_say,
                     "denetim": len(denetim)},
        }
        return out

    # ---------------------------------------------------------- üst düzey görünüm
    def _alt_sistem(self, b: _Blok) -> str:
        if b.tur in _ALT_SISTEM:
            return _ALT_SISTEM[b.tur]
        if b.tur == "hat":
            return "Kontrol ve işlem" if b.ad.startswith(("JTAG", "Reset", "Saat")) else \
                "Arayüz ve haberleşme"
        c = self.b.components.get(b.cekirdek[0]) if b.cekirdek else None
        if c is None:
            return "Diğer"
        if b.tur == "kat":
            return "Güç katı ve yük sürme"
        if any(self.stages.get(r, {}).get("config", "").startswith("half_bridge")
               for r in b.uyeler):
            return "Güç katı ve yük sürme"
        if c.type in _TIP_ALT_SISTEM:
            return _TIP_ALT_SISTEM[c.type]
        from .funcblocks import ic_sinifi
        sinif = ic_sinifi(self.b, c)
        if sinif == "sensor":
            return "Analog ve algılama"
        if sinif == "pld":
            return "Kontrol ve işlem"
        f = (c.function or "").lower()
        if re.search(r"sens[oö]r|sıcaklık|temperature|akım ölç|current sense|referans|reference", f):
            return "Analog ve algılama"
        if re.search(r"sürücü|driver", f):
            return "Güç katı ve yük sürme"
        if re.search(r"regülatör|regulator|ldo|buck|boost|dc-dc", f):
            return "Güç"
        if re.search(r"bellek|memory|eeprom|flash", f):
            return "Kontrol ve işlem"
        if re.search(r"alıcı|transceiver|phy|uart|can|rs-?485|usb", f):
            return "Arayüz ve haberleşme"
        return "Diğer"

    def _yalniz_cekme(self, net: str, blok: str) -> str | None:
        """``blok``un ``net``e bağlantısı yalnız pull-up/pull-down direnci,
        bölücü direnci ya da kondansatör üzerindense blok bu raydan BESLENMEZ:
        "pull-up" (lojik seviye) ya da "referans" (bölücüyle türetilen gerilim)
        döner; gerçek tüketici varsa None."""
        uyeler = [r for r, _p in self.b.net(net).connections if self.sahip.get(r) == blok]
        if not uyeler:
            return None
        bolucu = False
        for r in uyeler:
            c = self.b.components.get(r)
            if c is None:
                return None
            if c.type == "Capacitor":
                continue
            rol = (c.role or "").lower()
            if c.type == "Resistor" and ("pull-up" in rol or "pull-down" in rol or "pull up" in rol):
                continue
            if c.type == "Resistor" and ("bölücü" in rol or "divider" in rol):
                bolucu = True
                continue
            return None
        return "referans" if bolucu else "pull-up"

    def _sinyal_akisi(self, bloklar: list[_Blok]) -> list[dict]:
        """Blok diyagramı: bloklar arasında geçen her net (toprak hariç), kaynağı
        (süren çıkış / rail üreticisi) ve hedefleri."""
        ad = {b.anahtar: b.ad for b in bloklar}
        akis: dict[tuple, dict] = {}
        for net in sorted(self.b.nets):
            if net in self.ground:
                continue
            bl = self.net_bloklari(net)
            if len(bl) < 2:
                continue
            kaynak = set()
            if net in self.power:
                for u in self._uretici(net) or self._dis_kaynak(net):
                    if u in self.sahip:
                        kaynak.add(self.sahip[u])
                if not kaynak and net in self._turetilmis():
                    kay, el = self._turetilmis()[net]
                    if el in self.sahip:
                        kaynak.add(self.sahip[el])
            else:
                for r, pn in self.b.net(net).connections:
                    p = self.pin(r, pn)
                    if r in self.sahip and p is not None and (p.pintype or "") in (
                            "output", "open_collector", "open_drain", "power_out", "tristate"):
                        kaynak.add(self.sahip[r])
            tur = "güç" if net in self.power else "sinyal"
            if len(kaynak) == 1:
                k = next(iter(kaynak))
                hedefler = sorted(bl - {k})
                for h in hedefler:
                    # bloğun bu raya bağlantısı yalnız pull-up/pull-down direnci ya da
                    # kondansatörse blok bu raydan BESLENMEZ (lojik seviye referansı)
                    t = (self._yalniz_cekme(net, h) or tur) if tur == "güç" else tur
                    e = akis.setdefault((k, h, t), {"kaynak": ad.get(k, k), "hedef": ad.get(h, h),
                                                    "tur": t, "netler": []})
                    e["netler"].append(net)
            else:
                e = akis.setdefault(("", "|".join(sorted(bl)), tur), {
                    "bloklar": [ad.get(x, x) for x in sorted(bl)], "tur": tur,
                    "yon": "çift yönlü / belirsiz", "netler": []})
                e["netler"].append(net)
        return list(akis.values())

    def _denetim(self, bloklar: list[_Blok]) -> list[dict]:
        """Bloklama bütünlük denetimi: deneyimli tasarımcının blok şemasına
        bakarken soracağı sorular."""
        out = []

        def ekle(seviye, kural, mesaj, blok=None, parcalar=None):
            out.append({"seviye": seviye, "kural": kural, "mesaj": mesaj,
                        **({"blok": blok} if blok else {}),
                        **({"parcalar": parcalar} if parcalar else {})})
        for b in bloklar:
            if b.anahtar == "diger" and b.uyeler:
                ekle("uyarı", "BL.ATANAMAYAN", "İşlevi belirlenemeyen elemanlar: "
                     + ", ".join(sorted(b.uyeler)), b.ad, sorted(b.uyeler))
            dusuk = sorted(r for r, n in b.uyeler.items() if _guven(n) == "düşük"
                           and b.anahtar != "diger")
            if dusuk:
                ekle("bilgi", "BL.DUSUK_GUVEN", f"{b.ad}: zayıf kanıtla (bağlantı yakınlığı / "
                     "doğrulanmamış refdes grubu) atanan elemanlar — işlevi doğrulanmalı: "
                     + ", ".join(dusuk), b.ad, dusuk)
            if b.tur in ("regulator", "islemci", "ic") and b.cekirdek:
                ref = b.cekirdek[0]
                c = self.b.components[ref]
                bes = sorted({p.net for p in c.pins if p.net and p.net in self.power
                              and p.net not in self.ground and
                              (p.pintype or "") != "power_out"})
                # yalnız besleme netine değen kondansatör dekuplajdır: bloğa atanmış
                # reset RC / zamanlama kondansatörü sayılmaz (COSIME U5 '!RST' RC'si)
                caps = [r for r in b.uyeler if self.b.components[r].type == "Capacitor"
                        and set(self.netler(r)) & set(bes)]
                rayda_c = [r for r in self.b.components
                           if self.b.components[r].type == "Capacitor"
                           and set(self.netler(r)) & set(bes)]
                if bes and not caps:
                    ekle("uyarı" if not rayda_c else "bilgi", "BL.DEKUPLAJ",
                         f"{ref} bloğunda dekuplaj kondansatörü yok (besleme: {', '.join(bes)})"
                         + ("; rail’deki kondansatörler başka bloklara atandı — yerleşim/"
                            "sayfa bilgisi olmadığından hangisinin bu entegreye ait olduğu "
                            "belirlenemedi" if rayda_c else "; rail’de hiç kondansatör yok"),
                         b.ad, [ref])
                if b.tur == "regulator":
                    uretir = [n for n, r in self.rails.items()
                              if ref in (r.get("produced_by") or [])]
                    cikis_c = [r for r in self.b.components
                               if self.b.components[r].type == "Capacitor" and
                               set(self.netler(r)) & set(uretir)]
                    if uretir and not cikis_c:
                        ekle("uyarı", "BL.REG_CIKIS_C", f"{ref} çıkış rail’inde "
                             f"({', '.join(uretir)}) kondansatör yok", b.ad, [ref])
            if b.tur == "kat":
                st = self.stages.get(b.cekirdek[0]) or {}
                yuk = (st.get("load") or {}).get("refdes")
                yc = self.b.components.get(yuk) if yuk else None
                if yc is not None and yc.type in ("Relay", "Inductor", "Motor") and \
                        not (st.get("elements") or {}).get("flyback"):
                    ekle("uyarı", "BL.FLYBACK", f"{b.cekirdek[0]} endüktif yükü ({yuk}) "
                         "flyback diyotu olmadan anahtarlıyor", b.ad, [b.cekirdek[0], yuk])
            if b.tur == "konnektor":
                c = self.b.components[b.cekirdek[0]]
                sinyal = [n for n in c.connected_nets() if n not in self.power
                          and n not in self.ground]
                korumali = any((self.b.components[r].role or "").startswith("TVS/ESD")
                               for r in b.uyeler)
                if sinyal and not korumali:
                    ekle("bilgi", "BL.ESD", f"{c.refdes} kart dışı sinyal hatlarında "
                         f"({', '.join(sinyal)}) ESD/TVS koruma elemanı görünmüyor",
                         b.ad, [c.refdes])
        return out


def build(board: Board) -> list[Circuit]:
    """İşlevsel blokları kurar → ``board.circuits`` ve ``analysis['bloklama']``."""
    circuits = _Kurucu(board).kur()
    board.circuits = circuits
    return circuits


def diyagram_metni(bl: dict | None) -> list[str]:
    """Alt sistemler, blok diyagramı ve bloklama denetimi — okunur satırlar."""
    if not bl:
        return []
    s = ["■ Alt sistemler (işlevsel bloklama)"]
    for alt, adlar in (bl.get("alt_sistemler") or {}).items():
        s.append(f"   {alt}:")
        s += [f"     – {a}" for a in adlar]
    akis = bl.get("sinyal_akisi") or []
    if akis:
        s.append("■ Blok diyagramı (bloklar arası güç / sinyal akışı)")
        for a in akis:
            ok = "⇒" if a["tur"] == "güç" else ("⇢" if a["tur"] in ("referans", "pull-up") else "→")
            if "kaynak" in a:
                s.append(f"   {a['kaynak']} {ok} {a['hedef']}: {', '.join(a['netler'])}")
            else:
                s.append(f"   {' ⇄ '.join(a['bloklar'])}: {', '.join(a['netler'])} "
                         f"({a.get('yon', '')})")
    den = bl.get("denetim") or []
    if den:
        s.append("■ Bloklama denetimi")
        isaret = {"hata": "✖", "uyarı": "⚠", "bilgi": "ⓘ"}
        s += [f"   {isaret.get(d['seviye'], '•')} [{d['kural']}] {d['mesaj']}" for d in den]
    o = bl.get("ozet") or {}
    g = o.get("guven") or {}
    s.append(f"   Atama güveni: yüksek {g.get('yüksek', 0)}, orta {g.get('orta', 0)}, "
             f"düşük {g.get('düşük', 0)} · atanamayan {o.get('atanamayan', 0)}")
    return s


def blok_bilgisi(board: Board, ad: str) -> dict | None:
    for b in (board.analysis.get("bloklama") or {}).get("bloklar", []):
        if b["ad"] == ad:
            return b
    return None
