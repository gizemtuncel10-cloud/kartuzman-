"""BSDL (IEEE 1149.1 Boundary-Scan Description Language) desteği — OPSİYONEL.

BSDL dosyası bir cihazın boundary-scan özelliklerini kesin olarak tanımlar:
hangi pinin hangi port olduğu (kılıfa göre ``PIN_MAP_STRING``), TAP pinleri,
komut uzunluğu ve komutlar, IDCODE, boundary register hücreleri (pin giriş mi
çıkış mı çift yönlü mü, hangi kontrol hücresiyle kapatılabiliyor) ve test
modu için sabit tutulması gereken pinler (``COMPLIANCE_PATTERNS``).

Kaynak klasör sırası:

1. ``PCBAI_BSDL_DIR`` ortam değişkeni;
2. ayarlardaki ``bsdl_dir``;
3. ``~/.pcbai/bsdl``;
4. IC bilgi veritabanı klasörü (``ic_db_dir``).

Klasörler alt klasörleriyle birlikte taranır. Okunan uzantılar ``.bsd``,
``.bsdl`` ve ``.bsm``.

Klasör yoksa ya da cihazın dosyası yoksa hiçbir şey değişmez: JTAG analizi
pin adlarından tahmin yöntemine devam eder ve bunu açıkça yazar.

Eşleme: dosyadaki entity adı ve dosya adı, BOM'daki üretici parça
numarasıyla karşılaştırılır. Tam eşleşme, sonra en uzun ortak önek aranır
(en az 5 karakter). BSDL adlarındaki ``X`` / ``x`` joker karakterdir
(``STM32F40X``). Birden çok kılıf tanımı varsa kartın pin adlarıyla en çok
uyuşan kılıf seçilir ve uyuşma oranı kaydedilir.

Kartta kullanılan bilgi ``board.analysis["bsdl"]`` → board JSON ``bsdl``
bölümüne yazılır. Doğrulayıcı JSON'dan yeniden hesap yaparken BSDL
dosyalarına değil bu bölüme bakar.
"""
from __future__ import annotations

import os
import re

from .classify import is_ic
from .model import Board

_UZANTI = (".bsd", ".bsdl", ".bsm")
_ONBELLEK: dict[tuple, tuple] = {}


# ------------------------------------------------------------ ayrıştırma
def _yorumsuz(metin: str) -> str:
    """VHDL yorumlarını (--) atar; tırnak içindeki "--" korunur."""
    out = []
    for satir in metin.splitlines():
        tirnak = False
        kes = len(satir)
        for i, ch in enumerate(satir):
            if ch == '"':
                tirnak = not tirnak
            elif not tirnak and satir.startswith("--", i):
                kes = i
                break
        out.append(satir[:kes])
    return "\n".join(out)


def _dizgi(govde: str) -> str:
    """'"abc" & "def"' biçimindeki birleştirilmiş dizgileri tek dizgiye çevirir."""
    return "".join(re.findall(r'"([^"]*)"', govde))


def _deger(metin: str, ad: str) -> str | None:
    """``attribute AD of X : entity is <değer>;`` gövdesini döndürür (ham)."""
    m = re.search(rf"attribute\s+{ad}\s+of\s+\w+\s*:\s*entity\s+is\s+(.*?);",
                  metin, re.I | re.S)
    return m.group(1) if m else None


def _isaret(metin: str, ad: str) -> str | None:
    """``attribute TAP_SCAN_IN of TDI : signal is true;`` → 'TDI'."""
    m = re.search(rf"attribute\s+{ad}\s+of\s+(\w+)\s*:\s*signal\s+is", metin, re.I)
    return m.group(1) if m else None


def _parantezli(d: str):
    """'4 (BC_1, IO(40), output3, X), 3 (...)' → [(4, 'BC_1, IO(40), …'), …]
    (iç içe parantezleri dengeli okur)."""
    i, n = 0, len(d)
    while i < n:
        m = re.compile(r"\s*,?\s*(\d+)\s*\(").match(d, i)
        if not m:
            i += 1
            continue
        j, derin = m.end(), 1
        while j < n and derin:
            if d[j] == "(":
                derin += 1
            elif d[j] == ")":
                derin -= 1
            j += 1
        yield int(m.group(1)), d[m.end():j - 1]
        i = j


def _ust_virgul(g: str) -> list[str]:
    """Yalnız en üst düzeydeki virgüllerden böler."""
    out, derin, bas = [], 0, 0
    for k, ch in enumerate(g):
        if ch == "(":
            derin += 1
        elif ch == ")":
            derin -= 1
        elif ch == "," and derin == 0:
            out.append(g[bas:k])
            bas = k + 1
    out.append(g[bas:])
    return out


def parse(metin: str) -> dict:
    """BSDL metnini sözlüğe çevirir. Bulunamayan alanlar None/boş kalır."""
    t = _yorumsuz(metin)
    ent = re.search(r"\bentity\s+(\w+)\s+is", t, re.I)
    sonuc: dict = {"entity": ent.group(1) if ent else None}
    m = re.search(r'PHYSICAL_PIN_MAP\s*:\s*string\s*:=\s*"([^"]+)"', t, re.I)
    sonuc["varsayilan_paket"] = m.group(1) if m else None

    # port tanımları
    portlar: dict[str, dict] = {}
    pm = re.search(r"\bport\s*\((.*?)\)\s*;\s*(?:use|attribute|constant|end)", t, re.I | re.S)
    if pm:
        for parca in pm.group(1).split(";"):
            m = re.match(r"\s*([\w\s,]+?)\s*:\s*(in|out|inout|buffer|linkage)\s+"
                         r"(bit_vector\s*\(\s*(\d+)\s+(to|downto)\s+(\d+)\s*\)|bit)",
                         parca.strip(), re.I)
            if not m:
                continue
            mod = m.group(2).lower()
            for ad in [x.strip() for x in m.group(1).split(",") if x.strip()]:
                if m.group(4) is not None:
                    a, b = int(m.group(4)), int(m.group(6))
                    portlar[ad] = {"mod": mod, "vektor": (min(a, b), max(a, b))}
                else:
                    portlar[ad] = {"mod": mod}
    sonuc["portlar"] = portlar

    # kılıf pin haritaları: constant AD : PIN_MAP_STRING := "..." & "...";
    paketler: dict[str, dict[str, list[str]]] = {}
    for m in re.finditer(r"constant\s+(\w+)\s*:\s*PIN_MAP_STRING\s*:=\s*(.*?);", t, re.I | re.S):
        harita: dict[str, list[str]] = {}
        dizgi = _dizgi(m.group(2))
        # "PORT : PIN" ya da "PORT : (P1, P2, …)" — virgüller parantez içinde de var
        for pm2 in re.finditer(r"(\w+)\s*:\s*(\([^)]*\)|[\w\-]+)", dizgi):
            port, pins = pm2.group(1), pm2.group(2)
            liste = [p.strip() for p in pins.strip("()").split(",") if p.strip()]
            harita[port] = liste
        paketler[m.group(1)] = harita
    sonuc["paketler"] = paketler

    sonuc["tap"] = {r: _isaret(t, a) for r, a in (("tdi", "TAP_SCAN_IN"),
                                                    ("tdo", "TAP_SCAN_OUT"),
                                                    ("tms", "TAP_SCAN_MODE"),
                                                    ("tck", "TAP_SCAN_CLOCK"),
                                                    ("trst", "TAP_SCAN_RESET"))}
    m = re.search(r"attribute\s+TAP_SCAN_CLOCK\s+of\s+\w+\s*:\s*signal\s+is\s*\(\s*"
                  r"([\d.eE+]+)", t, re.I)
    sonuc["tck_maks_hz"] = float(m.group(1)) if m else None
    ir = _deger(t, "INSTRUCTION_LENGTH")
    sonuc["ir_uzunlugu"] = int(ir.strip()) if ir and ir.strip().isdigit() else None
    op = _deger(t, "INSTRUCTION_OPCODE")
    sonuc["komutlar"] = sorted({x.upper() for x in re.findall(r"(\w+)\s*\(", _dizgi(op))}) \
        if op else []
    idc = _deger(t, "IDCODE_REGISTER")
    sonuc["idcode"] = _dizgi(idc).replace(" ", "") if idc else None
    bl = _deger(t, "BOUNDARY_LENGTH")
    sonuc["boundary_uzunlugu"] = int(bl.strip()) if bl and bl.strip().isdigit() else None

    hucreler = []
    br = _deger(t, "BOUNDARY_REGISTER")
    if br:
        for no, govde in _parantezli(_dizgi(br)):
            alan = [x.strip() for x in _ust_virgul(govde)]
            if len(alan) < 4:
                continue
            h = {"no": no, "hucre": alan[0], "port": alan[1],
                 "islev": alan[2].upper(), "guvenli": alan[3]}
            if len(alan) >= 6:
                h["kontrol"] = alan[4]
                h["kapali"] = alan[5]
            hucreler.append(h)
    sonuc["hucreler"] = hucreler

    uyum = []
    cp = _deger(t, "COMPLIANCE_PATTERNS")
    if cp:
        d = _dizgi(cp)
        m = re.match(r"\s*\(([^)]*)\)\s*\(([^)]*)\)", d)
        if m:
            portlar_c = [x.strip() for x in m.group(1).split(",") if x.strip()]
            desen = re.sub(r"\s", "", m.group(2)).split(",")[0]
            for port, bit in zip(portlar_c, desen):
                uyum.append({"port": port, "deger": bit})
    sonuc["uyum"] = uyum
    sonuc["standart"] = bool(re.search(r"STD_1149_1|1149\.1", t, re.I))
    return sonuc


# ------------------------------------------------------------ port yetenekleri
def port_yetenekleri(b: dict) -> dict[str, dict]:
    """Port adı (vektör elemanı "D(3)") → {"yetenek", "kapatilabilir"}.

    yetenek: ``cift_yonlu`` (sürer+okur) / ``cikis`` / ``giris`` (okunur ya da
    yalnız gözlenir) / ``linkage`` (besleme, NC, analog) / ``hucresiz``
    (boundary register'da hücresi yok) / ``tap``."""
    hucre_port: dict[str, set] = {}
    kapat: dict[str, bool] = {}
    for h in b.get("hucreler") or []:
        p = re.sub(r"\s", "", h["port"])
        if p in ("*", ""):
            continue
        hucre_port.setdefault(p, set()).add(h["islev"])
        if h.get("kontrol") not in (None, "", "*"):
            kapat[p] = True
    tap = {v for v in (b.get("tap") or {}).values() if v}
    out: dict[str, dict] = {}
    for ad, bilgi in (b.get("portlar") or {}).items():
        adlar = ([f"{ad}({i})" for i in range(bilgi["vektor"][0], bilgi["vektor"][1] + 1)]
                 if bilgi.get("vektor") else [ad])
        for a in adlar:
            isl = hucre_port.get(a, set())
            if ad in tap:
                y = "tap"
            elif "BIDIR" in isl or ({"OUTPUT3", "INPUT"} <= isl) or ({"OUTPUT2", "INPUT"} <= isl):
                y = "cift_yonlu"
            elif isl & {"OUTPUT2", "OUTPUT3"}:
                y = "cikis"
            elif isl & {"INPUT", "OBSERVE_ONLY", "CLOCK"}:
                y = "giris"
            elif bilgi["mod"] == "linkage":
                y = "linkage"
            else:
                y = "hucresiz"
            out[a] = {"yetenek": y, **({"kapatilabilir": True} if kapat.get(a) else {})}
    return out


# ------------------------------------------------------------ kütüphane
def bsdl_dizinleri() -> list[str]:
    from . import config as config_mod
    try:
        cfg = config_mod.load()
    except Exception:  # noqa: BLE001
        cfg = {}
    adaylar = [os.environ.get("PCBAI_BSDL_DIR"), cfg.get("bsdl_dir"),
               os.path.join(os.path.expanduser("~"), ".pcbai", "bsdl"), cfg.get("ic_db_dir")]
    out = []
    for d in adaylar:
        if d and os.path.isdir(d) and d not in out:
            out.append(d)
    return out


def _dosyalar(dizinler) -> list[str]:
    out = []
    for d in dizinler:
        for kok, alt, ds in os.walk(d):
            alt[:] = sorted(a for a in alt if not a.startswith("."))
            for f in sorted(ds):
                if f.lower().endswith(_UZANTI):
                    out.append(os.path.join(kok, f))
    return out


def kutuphane(dizinler=None) -> tuple[list[dict], list[str]]:
    """Klasörlerdeki BSDL dosyalarını okur (değişmediyse önbellekten).

    Dönüş: (kayıtlar [{dosya, ad_anahtarlari, bsdl}], hatalar)."""
    dizinler = bsdl_dizinleri() if dizinler is None else list(dizinler)
    yollar = _dosyalar(dizinler)
    imza = tuple((y, os.path.getsize(y), os.path.getmtime(y)) for y in yollar)
    hit = _ONBELLEK.get(tuple(dizinler))
    if hit and hit[0] == imza:
        return hit[1], hit[2]
    kayitlar, hatalar = [], []
    for y in yollar:
        try:
            with open(y, encoding="utf-8", errors="replace") as fh:
                b = parse(fh.read())
        except OSError as e:
            hatalar.append(f"{y}: okunamadı ({e})")
            continue
        if not b.get("entity") or not b.get("portlar"):
            hatalar.append(f"{os.path.basename(y)}: BSDL entity/port tanımı bulunamadı")
            continue
        adlar = {_norm(b["entity"]), _norm(os.path.splitext(os.path.basename(y))[0])}
        kayitlar.append({"dosya": y, "adlar": sorted(a for a in adlar if a), "bsdl": b})
    _ONBELLEK[tuple(dizinler)] = (imza, kayitlar, hatalar)
    return kayitlar, hatalar


def _norm(s: str | None) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(s or "").upper())


def _onek_puani(bsdl_ad: str, pn: str) -> int:
    """Ortak önek uzunluğu; BSDL adındaki 'X' joker."""
    n = 0
    for a, b in zip(bsdl_ad, pn):
        if a == b or a == "X":
            n += 1
        else:
            break
    return n


def eslestir(comp, kayitlar: list[dict]) -> tuple[dict | None, str]:
    """Bileşene en uygun BSDL kaydı ve eşleme yöntemi."""
    pnler = [_norm(x) for x in (comp.manufacturer_pn, comp.part_number, comp.value) if x]
    en_iyi, puan, yontem = None, 0, ""
    for k in kayitlar:
        for ad in k["adlar"]:
            for pn in pnler:
                if ad == pn:
                    return k, "birebir"
                p = _onek_puani(ad, pn)
                if p >= 5 and p > puan and (p >= len(ad) - 4 or p >= len(pn) - 4 or p >= 7):
                    en_iyi, puan, yontem = k, p, f"önek ({p} karakter)"
    return en_iyi, yontem


def _paket_sec(b: dict, comp, yet: dict) -> tuple[str | None, dict[str, str], float]:
    """Kartın pin numara/adlarıyla en çok uyuşan kılıf: (ad, pin→port, oran)."""
    from .knowledge.pinspec import ad_uyumlu
    en_iyi = (None, {}, 0.0)
    for paket, harita in (b.get("paketler") or {}).items():
        pin_port: dict[str, str] = {}
        for port, pins in harita.items():
            if len(pins) == 1:
                pin_port[pins[0].upper()] = port
            else:
                for i, p in enumerate(pins):
                    v = (b["portlar"].get(port) or {}).get("vektor") or (0, len(pins) - 1)
                    pin_port[p.upper()] = f"{port}({v[0] + i})"
        uyan = toplam = 0
        for p in comp.pins:
            port = pin_port.get(str(p.pin).upper())
            if port is None:
                continue
            toplam += 1
            if not p.name or ad_uyumlu(p.name, re.sub(r"\(\d+\)$", "", port)) or \
                    ad_uyumlu(p.name, port):
                uyan += 1
        oran = uyan / toplam if toplam else 0.0
        if paket == b.get("varsayilan_paket"):
            oran += 1e-6                        # eşitlikte varsayılan kılıf
        if oran > en_iyi[2] or en_iyi[0] is None:
            en_iyi = (paket, pin_port, oran)
    return en_iyi[0], en_iyi[1], round(min(en_iyi[2], 1.0), 3)


def kart_icin_yukle(board: Board, dizinler=None) -> dict:
    """Karttaki entegrelere BSDL eşler → ``board.analysis['bsdl']``.

    JSON'dan yüklenmiş kartta bölüm zaten varsa korunur (doğrulayıcının
    yeniden hesabı dosyalara değil kayda bakar)."""
    if dizinler is None and getattr(board, "_bsdl_jsondan", False):
        return board.analysis.get("bsdl") or {}
    kayitlar, hatalar = kutuphane(dizinler)
    cihazlar = {}
    for ref in sorted(board.components):
        comp = board.components[ref]
        if not is_ic(comp) or not kayitlar:
            continue
        k, yontem = eslestir(comp, kayitlar)
        if k is None:
            continue
        b = k["bsdl"]
        yet = port_yetenekleri(b)
        paket, pin_port, oran = _paket_sec(b, comp, yet)
        pinler = {}
        for p in comp.pins:
            port = pin_port.get(str(p.pin).upper())
            if port is None:
                continue
            pinler[str(p.pin)] = {"port": port, **(yet.get(port) or {"yetenek": "bilinmiyor"})}
        tap_pin = {}
        for rol, port in (b.get("tap") or {}).items():
            if port:
                pins = (b["paketler"].get(paket) or {}).get(port) or []
                tap_pin[rol] = {"port": port, "pin": pins[0] if pins else None}
        uyum = []
        for u in b.get("uyum") or []:
            pins = (b["paketler"].get(paket) or {}).get(u["port"]) or []
            uyum.append({"port": u["port"], "pin": pins[0] if pins else None,
                         "deger": u["deger"]})
        say: dict[str, int] = {}
        for v in pinler.values():
            say[v["yetenek"]] = say.get(v["yetenek"], 0) + 1
        cihazlar[ref] = {
            "dosya": os.path.basename(k["dosya"]), "entity": b["entity"],
            "eslesme": yontem, "paket": paket, "pin_uyusma": oran,
            "standart_1149_1": b.get("standart"),
            "ir_uzunlugu": b.get("ir_uzunlugu"), "idcode": b.get("idcode"),
            "komutlar": b.get("komutlar"), "boundary_uzunlugu": b.get("boundary_uzunlugu"),
            "tck_maks_hz": b.get("tck_maks_hz"),
            "tap": tap_pin, "uyum_desenleri": uyum,
            "pin_yetenek_sayilari": dict(sorted(say.items())),
            "pinler": pinler,
        }
    result = {"dosya_sayisi": len(kayitlar), "cihazlar": cihazlar,
              "hatalar": [os.path.basename(h.split(":")[0]) + ":" + h.split(":", 1)[1]
                          if ":" in h else h for h in hatalar]}
    board.analysis["bsdl"] = result
    return result
