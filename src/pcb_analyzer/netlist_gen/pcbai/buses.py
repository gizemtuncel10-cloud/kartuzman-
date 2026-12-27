"""Bus & diferansiyel çift analizi — devre analizi Faz 3.

Tamamen deterministik, ad + sınıf tabanlı:
- **Diff çiftler**: adları tek bir kutup karakterinde ayrışan net ikilileri
  (P↔N, P↔M (USB DP/DM), +↔-, H↔L (CAN)). Kutup karakteri kelime ortasında
  olamaz (SPI1_MOSI'deki P gibi yanlış pozitifler elenir).
- **Bus gruplama**: aynı taban ada sayısal indeksle bağlanan ≥3 net
  (DDR_DQ0..15, ADDR[0..12], A0..A12) tek mantıksal bus sayılır.
- **Arayüz envanteri**: net sınıflarından kartta hangi haberleşme
  arayüzlerinin bulunduğu (I2C/SPI/UART/USB/CAN/Ethernet/PCIe/HDMI…).
- **I2C hattı** (``i2c``): master/slave'ler, slave'in kartta seçili 7-bit
  adresi (IC veritabanı adres tablosu + adres pini seviyeleri), adres
  çakışması, pull-up hesabı (Rp(min), azami hat kapasitesi), seri dirençler.

Çıktı ``board.analysis["buses"]`` → board JSON ``buses`` bölümü.
"""
from __future__ import annotations

import re

from .circuits import annotate_net_classes
from .model import Board

# pozitif kutup karakteri → olası negatif karşılıkları
_POLARITY = [("P", ("N", "M")), ("+", ("-",)), ("H", ("L",))]
_POL_CHARS = set("PNMHL+-")

_IDX = re.compile(r"^(.*?)[_\[\(]?(\d+)[\]\)]?$")

# CAD'in kendi verdiği net adları (tasarımcı adı değil): ViewDraw/DxDesigner
# "$6N341", Eagle "N$12", OrCAD "N00123", Altium "NetU3_12", KiCad "Net-(U1-Pad3)"
_OTOMATIK_NET = re.compile(r"(?:^|[/\\])(?:\$\d*[A-Z]*\d+|N\$\d+|N\d{5,}|NET[A-Z]+\d+_\d+|NET-?\(.*|NET\d{4,}|"
                           r"UNCONNECTED-\(.*|UNNAMED.*)$", re.I)


def otomatik_net(ad: str) -> bool:
    """Ad CAD tarafından mı üretilmiş: sayı bir veri yolu indeksi değildir."""
    return bool(_OTOMATIK_NET.search(ad or ""))


_CLASS_LABEL = {
    "i2c": "I2C", "spi": "SPI", "uart": "UART", "usb": "USB", "can": "CAN",
    "ethernet": "Ethernet", "pcie": "PCI/PCIe", "hdmi": "HDMI", "sata": "SATA",
    "lvds": "LVDS", "mipi": "MIPI (DSI/CSI)", "rf": "RF", "ddr": "DDR Bellek",
    "clock": "Saat/Osilatör", "reset": "Reset",
}
# "haberleşme arayüzü" sayılan sınıflar (clock/reset hariç)
_COMM_CLASSES = {"i2c", "spi", "uart", "usb", "can", "ethernet", "pcie",
                 "hdmi", "sata", "lvds", "mipi", "rf", "ddr"}


def find_diff_pairs(board: Board) -> list[dict]:
    """Ad kalıbından diferansiyel çiftleri eşle."""
    sig_nets = [n for n, net in board.nets.items()
                if net.net_class not in ("power", "ground")]
    # kutup karakteri maskelenmiş ad → {karakter: net}
    buckets: dict[str, dict[str, str]] = {}
    for n in sig_nets:
        u = n.upper()
        for i, ch in enumerate(u):
            if ch not in _POL_CHARS:
                continue
            left = u[i - 1] if i > 0 else ""
            right = u[i + 1] if i + 1 < len(u) else ""
            # kelimenin ortasındaki harf kutup değildir (SPI1_MOSI'nin P'si)
            if left.isalpha() and right.isalpha():
                continue
            key = u[:i] + "\0" + u[i + 1:]
            buckets.setdefault(key, {})[ch] = n

    pairs, used = [], set()
    for chars in buckets.values():
        for p_ch, negs in _POLARITY:
            p = chars.get(p_ch)
            if not p or p in used:
                continue
            for n_ch in negs:
                neg = chars.get(n_ch)
                if not neg or neg in used or neg == p:
                    continue
                cls = board.net(p).net_class if board.net(p) else None
                pairs.append({
                    "p": p, "n": neg,
                    "class": cls if cls and cls != "signal" else "diff",
                })
                used.update((p, neg))
                break
    pairs.sort(key=lambda d: d["p"])
    return pairs


def find_buses(board: Board) -> list[dict]:
    """Sayısal indeksli net gruplarını mantıksal bus'lara topla."""
    from .circuits import classify_net
    groups: dict[str, dict] = {}
    for n, net in board.nets.items():
        if net.net_class in ("power", "ground") or otomatik_net(n):
            continue
        m = _IDX.match(n)
        if not m:
            continue
        base = m.group(1).rstrip("_[(").strip()
        if len(base) < 2:
            continue
        g = groups.setdefault(base.upper(), {"base": base, "indices": set(),
                                             "nets": []})
        g["indices"].add(int(m.group(2)))
        g["nets"].append(n)

    buses = []
    for g in groups.values():
        idx = g["indices"]
        # bitleri dağınık numaralar yol değildir ("SIG341, SIG977, SIG3336")
        if len(idx) < 3 or max(idx) - min(idx) + 1 > 8 * len(idx):
            continue
        cls = classify_net(g["nets"][0])
        buses.append({
            "base": g["base"],
            "width": len(idx),
            "range": [min(idx), max(idx)],
            "class": cls if cls != "signal" else None,
            "nets": sorted(g["nets"], key=lambda s: (len(s), s))[:40],
        })
    buses.sort(key=lambda b: -b["width"])
    return buses


def find_interfaces(board: Board) -> list[dict]:
    """Net sınıflarından arayüz envanteri çıkar."""
    by_class: dict[str, list[str]] = {}
    for n, net in board.nets.items():
        c = net.net_class
        if c in _CLASS_LABEL:
            by_class.setdefault(c, []).append(n)
    out = []
    for c in sorted(by_class):
        nets = sorted(by_class[c])
        out.append({
            "type": _CLASS_LABEL[c],
            "class": c,
            "comm": c in _COMM_CLASSES,
            "net_count": len(nets),
            "members": nets[:24],
        })
    return out


# ================================================================ I2C hattı
# I2C spesifikasyonu (NXP UM10204, standart/hızlı mod): VOL ≤ 0.4 V @ IOL =
# 3 mA; yükselme süresi tr(maks) 1000 ns (100 kHz) / 300 ns (400 kHz);
# %30→%70 yükselme tr = 0.8473·Rp·Cb; azami hat kapasitesi 400 pF.
I2C_VOL, I2C_IOL = 0.4, 3e-3
I2C_TR = (("standart_100kHz", 1000e-9), ("hizli_400kHz", 300e-9))
I2C_CB_MAX_PF = 400.0
_I2C_SERI_MAX = 1000.0          # bundan büyük sinyal↔sinyal R seri eleman sayılmaz
_MASTER_TIP = {"MCU", "CPU", "FPGA", "CPLD", "DSP", "SoC"}
# veri sayfası adres tablosu satırı: "ADD1=0, ADD0=FLOAT → 1001001" / "A0=GND, A1=VDD: 0x4A"
_ADR_SEV = r"(?:0|1|GND|V\+|VDD|VCC|VS|FLOAT|BOŞTA|BOSTA|OPEN|SDA|SCL|HIGH|LOW)"
_ADR_SATIR = re.compile(
    r"((?:\b[A-Z][A-Z0-9_]*\s*=\s*" + _ADR_SEV + r"\s*,?\s*)+)\s*(?:→|->|=>|:)\s*"
    r"(0x[0-9A-Fa-f]{2}\b|\b[01]{7}\b)", re.I)
_ADR_ESLESME = re.compile(r"\b([A-Z][A-Z0-9_]*)\s*=\s*(" + _ADR_SEV + r")", re.I)


def _seviye_kodu(t: str) -> str:
    t = t.upper()
    if t in ("0", "GND", "LOW"):
        return "0"
    if t in ("1", "V+", "VDD", "VCC", "VS", "HIGH"):
        return "1"
    if t in ("FLOAT", "BOŞTA", "BOSTA", "OPEN"):
        return "FLOAT"
    return t                                       # SDA / SCL


def adres_tablosu(info: dict) -> list[tuple[dict, int]]:
    """IC veritabanı metninden (pin → seviye) → 7-bit adres satırları."""
    from .circuits import ic_metinleri
    out: list[tuple[dict, int]] = []
    for metin in ic_metinleri(info):
        for satir in str(metin).splitlines():
            for m in _ADR_SATIR.finditer(satir):
                kosul = {a.upper(): _seviye_kodu(b) for a, b in _ADR_ESLESME.findall(m.group(1))}
                a = m.group(2)
                adr = int(a, 16) if a.lower().startswith("0x") else int(a, 2)
                if kosul and 0 < adr < 0x80 and (kosul, adr) not in out:
                    out.append((kosul, adr))
    return out


def _r_ohm(comp) -> float | None:
    from .topology import parse_r
    return parse_r(comp.value) if comp is not None else None


def _ray_gerilimi(board: Board) -> dict[str, float]:
    from .power import parse_voltage
    out: dict[str, float] = {}
    for r in (board.analysis.get("power_tree") or {}).get("rails") or []:
        if isinstance(r, dict) and isinstance(r.get("voltage"), (int, float)):
            out[r["net"]] = float(r["voltage"])
    for n, net in board.nets.items():
        if net.net_class == "power" and n not in out:
            v = parse_voltage(n)
            if v is not None:
                out[n] = v
    return out


def _i2c_hatlari(board: Board) -> list[dict]:
    """I2C sınıfı netleri seri dirençlerle (≤ 1 kΩ) birleştirip hatlar kurar:
    her hat SCL ya da SDA; üzerindeki entegre pinleri ve seri dirençler."""
    from .classify import is_ic
    i2c = sorted(n for n, net in board.nets.items() if net.net_class == "i2c")
    ana = {n: n for n in i2c}

    def kok(n):
        while ana[n] != n:
            ana[n] = ana[ana[n]]
            n = ana[n]
        return n
    seri: dict[str, dict] = {}
    for c in board.components.values():
        if c.type != "Resistor" or c.pin_count != 2:
            continue
        ns = [p.net for p in c.pins if p.net]
        if len(set(ns)) != 2 or not all(n in ana for n in ns):
            continue
        ohm = _r_ohm(c)
        if ohm is None or ohm > _I2C_SERI_MAX:
            continue
        ana[kok(ns[0])] = kok(ns[1])
        seri[c.refdes] = {"refdes": c.refdes, "deger": c.value, "netler": sorted(ns)}
    gruplar: dict[str, list[str]] = {}
    for n in i2c:
        gruplar.setdefault(kok(n), []).append(n)
    hatlar = []
    for netler in gruplar.values():
        icler, adlar = [], []
        for n in netler:
            for r, pin in board.nets[n].connections:
                c = board.component(r)
                if c is None or not is_ic(c):
                    continue
                p = next((x for x in c.pins if str(x.pin) == str(pin)), None)
                ad = (p.name if p else None) or ""
                icler.append({"refdes": r, "pin": str(pin), "ad": ad or None, "net": n})
                adlar.append(ad.upper())
        metin = " ".join(adlar) + " " + " ".join(n.upper() for n in netler)
        rol = "SCL" if "SCL" in " ".join(adlar) else \
            "SDA" if "SDA" in " ".join(adlar) else \
            "SCL" if "SCL" in metin else "SDA" if "SDA" in metin else None
        hatlar.append({"rol": rol, "netler": sorted(netler), "icler": icler,
                       "seri": [seri[r] for r in sorted(seri)
                                if set(seri[r]["netler"]) <= set(netler)]})
    return hatlar


def _pin_seviyesi(board: Board, pin, ground: set, power: dict, hat_netleri: dict) -> tuple:
    """Adres pininin kartta bağlandığı seviye: ('0'|'1'|'FLOAT'|'SDA'|'SCL'|None, açıklama)."""
    n = pin.net
    net = board.net(n) if n else None
    if not n or net is None or net.node_count < 2:
        return "FLOAT", "boşta"
    if n in ground:
        return "0", f"GND ({n})"
    if n in power and power[n] > 0:
        return "1", f"{n} rayı"
    if n in hat_netleri:
        return hat_netleri[n], f"{hat_netleri[n]} hattı"
    for r, _p in net.connections:
        c = board.component(r)
        if c is None or c.type != "Resistor" or c.pin_count != 2:
            continue
        diger = [p.net for p in c.pins if p.net and p.net != n]
        if not diger:
            continue
        if diger[0] in ground:
            return "0", f"pull-down {r} {c.value or ''}".strip()
        if diger[0] in power and power[diger[0]] > 0:
            return "1", f"pull-up {r} {c.value or ''} → {diger[0]}".strip()
    return None, f"{n} (seviye belirlenemedi)"


def _slave_adresi(board: Board, comp, ground, power, hat_netleri) -> dict:
    """Slave'in kartta seçili 7-bit adresi — veritabanı adres tablosu + strap."""
    from .circuits import ic_bilgisi
    e: dict = {"refdes": comp.refdes, "parca": comp.manufacturer_pn or comp.part_number}
    info = ic_bilgisi(board, comp)
    if not info:
        e["adres"] = None
        e["adres_notu"] = "IC veritabanında kayıt yok — adres bilinmiyor"
        return e
    tablo = adres_tablosu(info)
    if not tablo:
        e["adres"] = None
        e["adres_notu"] = "IC veritabanında adres tablosu yok — adres bilinmiyor"
        return e
    pinler = {(p.name or "").upper(): p for p in comp.pins if p.name}
    gereken = sorted({k for kosul, _a in tablo for k in kosul})
    sev, aciklama = {}, []
    for ad in gereken:
        p = pinler.get(ad)
        if p is None:
            continue
        k, acik = _pin_seviyesi(board, p, ground, power, hat_netleri)
        sev[ad] = k
        aciklama.append(f"{ad}={k if k is not None else '?'} ({acik})")
    eksik = [ad for ad in gereken if ad not in pinler]
    if eksik and not sev:
        e["adres"] = None
        e["adres_notu"] = (f"adres pinleri ({', '.join(eksik)}) netlistte yok — seviye "
                           "bilinmiyor, adres belirlenemedi")
        return e
    e["adres_pinleri"] = ", ".join(aciklama)
    uyan = [a for kosul, a in tablo
            if all(sev.get(pn) == lv for pn, lv in kosul.items())]
    if len(set(uyan)) == 1:
        e["adres"] = f"0x{uyan[0]:02X}"
        e["adres_kaynagi"] = "IC veritabanı adres tablosu + pin seviyeleri"
    else:
        e["adres"] = None
        e["adres_notu"] = ("pin seviyeleri adres tablosunda tek satıra uymuyor — "
                           "adres belirlenemedi" if not uyan else "birden çok satır uyuyor") + \
            (f" (netlistte olmayan adres pini: {', '.join(eksik)})" if eksik else "")
    return e


def i2c_pullup_hesabi(vdd: float, rp: float) -> dict:
    """Pull-up direncinin I2C sınırlarına göre değerlendirmesi (sayılarla)."""
    rp_min = (vdd - I2C_VOL) / I2C_IOL
    cb = {ad: round(tr / (0.8473 * rp) * 1e12, 1) for ad, tr in I2C_TR}
    return {"vdd_v": vdd, "rp_ohm": round(rp, 1), "rp_min_ohm": round(rp_min, 1),
            "rp_min_uygun": rp >= rp_min, "cb_max_pf": cb}


def find_i2c(board: Board) -> list[dict]:
    """I2C hatları: master/slave'ler, slave adresleri (veritabanı adres
    tablosu + adres pini seviyeleri), adres çakışması, pull-up hesabı, seri
    dirençler."""
    from .classify import is_ic
    hatlar = _i2c_hatlari(board)
    if not hatlar:
        return []
    ground = {n for n, net in board.nets.items() if net.net_class == "ground"}
    power = _ray_gerilimi(board)
    hat_netleri = {n: h["rol"] for h in hatlar if h["rol"] for n in h["netler"]}
    # SCL ve SDA hatlarını ortak entegreyle eşleştir → bus
    scl = [h for h in hatlar if h["rol"] == "SCL"]
    sda = [h for h in hatlar if h["rol"] != "SCL"]
    buslar: list[list[dict]] = []
    kalan = list(sda)
    for h in scl:
        ics = {i["refdes"] for i in h["icler"]}
        es = [d for d in kalan if ics & {i["refdes"] for i in d["icler"]}]
        for d in es:
            kalan.remove(d)
        buslar.append([h] + es)
    buslar += [[d] for d in kalan]

    out = []
    for grup in buslar:
        icler = sorted({i["refdes"] for h in grup for i in h["icler"]})
        if not icler:
            continue
        master, slave = [], []
        for r in icler:
            c = board.component(r)
            from .circuits import ic_bilgisi, ic_metinleri
            yazi = " ".join(ic_metinleri(ic_bilgisi(board, c))).lower()
            yalniz_slave = bool(re.search(r"slave", yazi)) and "master" not in \
                re.sub(r"slave\s*/\s*master|master\s*/\s*slave|master özelliği|"
                       r"master kodu", "", yazi)
            if (c.type or "") in _MASTER_TIP and not yalniz_slave:
                master.append(r)
            else:
                slave.append(r)
        e: dict = {
            "hatlar": {h["rol"] or "?": h["netler"] for h in grup},
            "master": master,
            "slaves": [_slave_adresi(board, board.component(r), ground, power, hat_netleri)
                       for r in slave],
        }
        seri = [x for h in grup for x in h["seri"]]
        if seri:
            e["seri_direncler"] = seri
        bulgu = []
        if not master:
            bulgu.append({"seviye": "bilgi", "mesaj": "master entegre tipi tanınamadı "
                          "(MCU/FPGA/CPLD yok) — master kart dışında olabilir"})
        # pull-up: her hat için (paralel eşdeğer) + hesap
        pull = {}
        for h in grup:
            rs, ray = [], set()
            for n in h["netler"]:
                for r, _p in board.nets[n].connections:
                    c = board.component(r)
                    if c is None or c.type != "Resistor" or c.pin_count != 2:
                        continue
                    diger = [p.net for p in c.pins if p.net and p.net != n]
                    ohm = _r_ohm(c)
                    if diger and diger[0] in power and power[diger[0]] > 0 and ohm \
                            and c.populated:
                        rs.append((r, ohm))
                        ray.add(diger[0])
            rol = h["rol"] or "?"
            if not rs:
                bulgu.append({"seviye": "hata", "mesaj": f"{rol} ({', '.join(h['netler'])}) "
                              "hattında dizili pull-up direnci yok — açık-drenaj hat yükselmez"})
                continue
            rp = 1.0 / sum(1.0 / o for _r, o in rs)
            vdd = max(power[x] for x in ray)
            hes = i2c_pullup_hesabi(vdd, rp)
            hes["direnc"] = [r for r, _o in rs]
            hes["ray"] = sorted(ray)
            pull[rol] = hes
            if not hes["rp_min_uygun"]:
                bulgu.append({"seviye": "hata", "mesaj":
                              f"{rol} pull-up {rp:.0f} Ω < Rp(min) {hes['rp_min_ohm']:.0f} Ω "
                              f"= ({vdd:g} − {I2C_VOL:g}) V / {I2C_IOL * 1e3:g} mA — "
                              "VOL ≤ 0.4 V garanti edilmez"})
            if hes["cb_max_pf"]["standart_100kHz"] < 50:
                bulgu.append({"seviye": "uyarı", "mesaj":
                              f"{rol} pull-up {rp:.0f} Ω çok büyük: 100 kHz için hat kapasitesi "
                              f"≤ {hes['cb_max_pf']['standart_100kHz']:g} pF olmalı"})
        if pull:
            e["pullup"] = pull
            e["pullup_formul"] = ("Rp(min) = (VDD − VOL)/IOL, VOL 0.4 V, IOL 3 mA; "
                                  "Cb(maks) = tr/(0.8473·Rp), tr 1000 ns (100 kHz) / "
                                  "300 ns (400 kHz); spesifikasyon üst sınırı 400 pF")
        sayac: dict[str, list[str]] = {}
        for sl in e["slaves"]:
            if sl.get("adres"):
                sayac.setdefault(sl["adres"], []).append(sl["refdes"])
        cak = [{"adres": a, "entegreler": r} for a, r in sorted(sayac.items()) if len(r) > 1]
        if cak:
            e["adres_cakismasi"] = cak
            for x in cak:
                bulgu.append({"seviye": "hata", "mesaj": f"I2C adres çakışması: "
                              f"{', '.join(x['entegreler'])} aynı adreste ({x['adres']})"})
        if bulgu:
            e["bulgular"] = bulgu
        out.append(e)
    return out


def i2c_pullup_hukmu(board: Board, net: str) -> tuple[bool, str] | None:
    """TD.PULLUP gibi denetimler için: net bir I2C hattındaysa (uygun mu,
    sayılı gerekçe). Hat analizi yoksa None."""
    for bus in (board.analysis.get("buses") or {}).get("i2c") or []:
        for rol, netler in (bus.get("hatlar") or {}).items():
            if net not in netler:
                continue
            h = (bus.get("pullup") or {}).get(rol)
            if not h:
                return None
            cb = h["cb_max_pf"]
            return (bool(h["rp_min_uygun"]),
                    f"I2C: Rp {h['rp_ohm']:g} Ω {'≥' if h['rp_min_uygun'] else '<'} "
                    f"Rp(min) {h['rp_min_ohm']:g} Ω @ {h['vdd_v']:g} V; Cb ≤ "
                    f"{cb['standart_100kHz']:g} pF (100 kHz) / {cb['hizli_400kHz']:g} pF (400 kHz)")
    return None


def td_pullup_esitle(board: Board) -> int:
    """Tasarım doğrulamasının veri sayfası pull-up denetimini (TD.PULLUP) I2C
    hattında Rp(min)/Cb(maks) hesabıyla eşitler: 'uygun' hükmü sayısız
    kalmaz, Rp(min) altındaki pull-up uyumsuz sayılır. Kart dosyası adımında
    (tasarım doğrulamadan sonra) çalışır; değişen kayıt sayısını döndürür."""
    td = board.analysis.get("tasarim_dogrulama")
    if not isinstance(td, dict):
        return 0
    degisen = 0
    for e in td.get("pin_denetimi") or []:
        if not isinstance(e, dict) or e.get("kural") != "TD.PULLUP" or not e.get("net"):
            continue
        h = i2c_pullup_hukmu(board, e["net"])
        if not h or h[1] in str(e.get("bulunan") or ""):
            continue
        e["bulunan"] = f"{e.get('bulunan') or ''}; {h[1]}".lstrip("; ")
        degisen += 1
        if h[0] or e.get("sonuc") == "uyumsuz":
            continue
        eski = e.get("sonuc")
        e["sonuc"], e["seviye"] = "uyumsuz", "hata"
        oz, ent = td.get("ozet") or {}, (td.get("entegreler") or {}).get(e.get("refdes")) or {}
        for d in (oz, ent):
            if eski in d:
                d[eski] -= 1
            d["uyumsuz"] = d.get("uyumsuz", 0) + 1
        oz["hata"] = oz.get("hata", 0) + 1
        td.setdefault("bulgular", []).insert(0, {
            "kural": "TD.PULLUP", "seviye": "hata", "kaynak": "datasheet-pin",
            "mesaj": f"{e['refdes']}.{e.get('ad') or e.get('pin')} (net {e['net']}): {h[1]}",
            "parcalar": [e["refdes"]], "netler": [e["net"]], "kanit": e.get("kanit")})
    return degisen


def analyze_buses(board: Board) -> dict:
    """Faz 3 analizini çalıştırır; ``board.analysis['buses']``e yazar."""
    annotate_net_classes(board)
    result = {
        "diff_pairs": find_diff_pairs(board),
        "buses": find_buses(board),
        "interfaces": find_interfaces(board),
    }
    i2c = find_i2c(board)
    if i2c:
        result["i2c"] = i2c
    board.analysis["buses"] = result
    return result
