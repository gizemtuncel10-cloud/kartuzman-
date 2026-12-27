"""Bağlantı denetimleri — gerçek kartlardaki düzeltmelerden çıkan genel kurallar.

Açık kaynak kart benchmark'ının holdout kümesinde (benchmark/sonuclar) en sık
düzeltilen hata türü, ad/yön düzeyinde görülebilen BAĞLANTI hatalarıydı:

* **Yön çelişkisi**: iki verici (TX↔TX, PET↔TX, DOUT↔DOUT) ya da iki alıcı
  (RX↔RX, DIN↔PCM_IN) birbirine bağlı. Seri dirençler (≤ 100 Ω), AC kuplaj
  kondansatörleri ve direnç dizileri üzerinden izlenir; pin ADLARI kullanılır
  (net adının bakış açısı belirsizdir).
* **Kanal çaprazı**: seviye çeviricide/tamponda aynı kanalın iki tarafındaki
  netlerin adı farklı sinyali söylüyor (A1 = SCL, B1 = SDA; A = _P, B = _N).
* **DisplayPort AUX bias**: AUX çiftinde hiç bias direnci yok (kaynak: AUX+
  pull-down, AUX− pull-up; DP standardı).
* **PCIe AC kuplaj**: seri kondansatör < 176 nF — Gen3+ (8 GT/s ve üstü) için
  176–265 nF gerekir (PCIe CEM).
* **Bölücü kolu 0 Ω**: bölücü bölmüyor; çıkış doğrudan bir raya eşit.
* **Güç katı**: FB bölücüsü eksik/oransız, bootstrap yanlış düğümde, toprak
  adası, kaynaksız ray, güç yolu MOSFET'inden geri besleme.
* **Sinyal**: kutuplamasız AC kuplaj, aynı yaprak adlı ayrı yerel netler,
  sabit DIR'li *245 tamponda ters yön, DDR bayt şeridi tutarsızlığı.

DNP (dizilmeyen) parçalar sürücü/kaynak/tüketici sayılmaz.

Her kural yalnız ad ve topolojiyle çalışır; IC veritabanı gerektirmez. Çıktı
``erc.run_checks`` bulgularına eklenir.
"""
from __future__ import annotations

import re

from .classify import is_ic
from .model import Board
from .topology import parse_c, parse_r
from .power import parse_voltage

_SERI_R_AZAMI = 100.0       # Ω: seri sonlandırma/köprü sayılan direnç üst sınırı
_TOKEN = re.compile(r"[A-Z0-9]+")
# PET/PER BİLİNÇLİ OLARAK YOK: PCIe/M.2 standardı adları ana kart tarafından
# yazar (PET = ana kartın vericisi) ama kütüphane sembolleri tutarsız (benchmark:
# Antmicro M.2 Key M sembolü standarda uygun, Key E sembolü ters). Güvenilmez.
_TX = re.compile(r"^(TXD?\d*[PN]?|DOUT\d*|SDOUT\d*|SDO\d*)$")
_RX = re.compile(r"^(RXD?\d*[PN]?|DIN\d*|SDIN\d*|SDI\d*)$")
_SES_BAGLAM = {"PCM", "I2S", "AUD", "AUDIO", "DAI", "TDM", "SAI"}


def _tokenlar(ad: str) -> list[str]:
    return _TOKEN.findall((ad or "").upper())


def pin_yonu(ad: str | None) -> str | None:
    """Pin adından veri yönü: 'tx' / 'rx' / None (belirsiz)."""
    t = _tokenlar(ad or "")
    if not t:
        return None
    yon = set()
    for i, x in enumerate(t):
        if _TX.match(x):
            yon.add("tx")
        elif _RX.match(x):
            yon.add("rx")
        elif x in ("OUT", "IN") and i and t[i - 1] in _SES_BAGLAM:
            yon.add("tx" if x == "OUT" else "rx")
    return yon.pop() if len(yon) == 1 else None


def _yaprak(net: str | None) -> str:
    return (net or "").rstrip("/").rsplit("/", 1)[-1]


def _otomatik(net: str) -> bool:
    return _yaprak(net).startswith("Net-(") or _yaprak(net).startswith("unconnected-")


# ------------------------------------------------------------ seri gruplar
def seri_gruplar(board: Board) -> dict[str, int]:
    """Netleri seri elemanlarla (≤100 Ω direnç, sinyal hattında AC kuplaj
    kondansatörü, direnç dizisi çiftleri) birleştirip ``{net: grup no}`` verir."""
    ust: dict[str, str] = {}

    def bul(n):
        while ust.get(n, n) != n:
            ust[n] = ust.get(ust[n], ust[n])
            n = ust[n]
        return n

    def birlestir(a, b):
        ra, rb = bul(a), bul(b)
        if ra != rb:
            ust[ra] = rb
    guc = {n for n, net in board.nets.items() if net.net_class in ("power", "ground")}
    for c in board.components.values():
        if not c.populated:
            continue
        pins = {str(p.pin): p.net for p in c.pins}
        tip = c.type or ""
        if tip in ("Resistor", "ResistorNetwork") or c.refdes.upper().startswith(("R", "RN")):
            r = parse_r(c.value)
            dizi = re.search(r"(\d)\s*x|x\s*\d|array|network", (c.value or ""), re.I) or len(pins) in (4, 8, 16) \
                and len(pins) > 2
            if len(pins) == 2 and r is not None and r <= _SERI_R_AZAMI:
                a, b = list(pins.values())
                if a and b and a not in guc and b not in guc:
                    birlestir(a, b)
            elif dizi and len(pins) >= 4 and (r is None or r <= _SERI_R_AZAMI):
                n = len(pins)
                for i in range(1, n // 2 + 1):
                    a, b = pins.get(str(i)), pins.get(str(n + 1 - i))
                    if a and b and a not in guc and b not in guc:
                        birlestir(a, b)
        elif tip == "Capacitor" or c.refdes.upper().startswith("C"):
            if len(pins) == 2:
                a, b = list(pins.values())
                if a and b and a not in guc and b not in guc:
                    birlestir(a, b)       # iki ucu da sinyal: seri (AC kuplaj) kondansatör
    gruplar: dict[str, int] = {}
    kok_no: dict[str, int] = {}
    for n in board.nets:
        k = bul(n)
        gruplar[n] = kok_no.setdefault(k, len(kok_no))
    return gruplar


def _aktif_pinler(board: Board, netler: set[str]):
    """Gruptaki IC/konnektör/modül pinleri (pasif seri elemanlar hariç)."""
    for n in netler:
        net = board.net(n)
        for r, pin in (net.connections if net else []):
            c = board.component(r)
            if c is None or not c.populated:
                continue
            if c.type in ("Resistor", "ResistorNetwork", "Capacitor", "Inductor", "FerriteBead",
                          "TestPoint"):
                continue
            p = next((x for x in c.pins if str(x.pin) == str(pin)), None)
            if p is not None:
                yield c, p, n


# ------------------------------------------------------------ kurallar
def yon_celiskisi(board: Board, gruplar: dict[str, int]) -> list[tuple]:
    out = []
    uyeler: dict[int, set[str]] = {}
    for n, g in gruplar.items():
        if board.nets[n].net_class not in ("power", "ground"):
            uyeler.setdefault(g, set()).add(n)
    for netler in uyeler.values():
        yonlu = {}
        for c, p, n in _aktif_pinler(board, netler):
            # yalnız ENTEGRE pinleri: konnektör/soket pin adları karşıdaki cihazın
            # bakış açısıyla yazılır ve kütüphaneler arasında tutarsızdır
            # (benchmark: Jetson USB-C, SoM soketi, M.2 sembolleri)
            if not is_ic(c) or c.type == "Connector" or c.refdes.upper().startswith(("J", "P", "CN", "X")):
                continue
            y = pin_yonu(p.name)
            if y:
                yonlu.setdefault(y, []).append((c.refdes, p, n))
        for y, liste in yonlu.items():
            parcalar = {r for r, _p, _n in liste}
            if len(parcalar) < 2:
                continue
            ad = "verici" if y == "tx" else "alıcı"
            yazi = ", ".join(f"{r}.{p.pin} ({p.name})" for r, p, _n in liste[:4])
            out.append(("warn", "direction-conflict",
                        f"İki {ad} birbirine bağlı: {yazi} — {'TX↔TX' if y == 'tx' else 'RX↔RX'} "
                        "(hat çapraz olmalı; pin adlarının bakış açısını doğrulayın)",
                        {"refs": sorted(parcalar), "nets": sorted({n for _r, _p, n in liste})}))
    return out


_KANAL = re.compile(r"^(?:([AB])(\d+)|(\d+)([AB]))$", re.I)
_CIFT = (("SDA", "SCL"), ("TX", "RX"), ("TXD", "RXD"), ("MOSI", "MISO"))


def _sinyal_cekirdegi(net: str) -> set[str]:
    t = set(_tokenlar(_yaprak(net)))
    return t


def kanal_caprazi(board: Board) -> list[tuple]:
    """Seviye çevirici / tampon: An ↔ Bn aynı sinyali taşımalı."""
    out = []
    for c in board.components.values():
        if not is_ic(c):
            continue
        kanallar: dict[str, dict] = {}
        for p in c.pins:
            m = _KANAL.match((p.name or "").strip())
            if not m or not p.net:
                continue
            taraf = (m.group(1) or m.group(4)).upper()
            no = m.group(2) or m.group(3)
            kanallar.setdefault(no, {})[taraf] = p
        for no, k in kanallar.items():
            if "A" not in k or "B" not in k:
                continue
            na, nb = k["A"].net, k["B"].net
            if _otomatik(na) or _otomatik(nb):
                continue
            ta, tb = _sinyal_cekirdegi(na), _sinyal_cekirdegi(nb)
            celiski = None
            for x, y in _CIFT:
                if (x in ta and y in tb and y not in ta) or (y in ta and x in tb and x not in ta):
                    celiski = f"{x}/{y}"
            ya, yb = _yaprak(na).upper(), _yaprak(nb).upper()
            if celiski is None and re.search(r"[_-]P$", ya) and re.search(r"[_-]N$", yb) or \
                    re.search(r"[_-]N$", ya) and re.search(r"[_-]P$", yb):
                celiski = "P/N"
            if celiski:
                out.append(("warn", "channel-cross",
                            f"{c.refdes} kanal {no}: A{no} '{_yaprak(na)}' ↔ B{no} '{_yaprak(nb)}' — "
                            f"{celiski} çaprazı (aynı kanal aynı sinyali taşımalı)",
                            {"refdes": c.refdes, "nets": [na, nb]}))
    return out


def dp_aux_bias(board: Board, gruplar: dict[str, int]) -> list[tuple]:
    out = []
    guc = {n for n, net in board.nets.items() if net.net_class in ("power", "ground")}
    adaylar: dict[str, dict] = {}
    for n in board.nets:
        y = _yaprak(n).upper()
        if "AUX" not in y or not re.search(r"E?DP|DISPLAY", n.upper()):
            continue
        m = re.search(r"(.*AUX.*?)(?:[_-]?(P|N|\+|-))$", y)
        if not m:
            continue
        kutup = {"+": "P", "-": "N"}.get(m.group(2), m.group(2))
        adaylar.setdefault(m.group(1).rstrip("_-"), {})[kutup] = n
    # bias yalnız AUX netinin kendisinde ya da AC kuplaj kondansatörünün öbür
    # tarafında aranır (0 Ω köprüyle başka işleve — ör. HDMI DDC pull-up'ı —
    # geçilmez)
    kap = {}
    for c in board.components.values():
        if c.type == "Capacitor" and len(c.pins) == 2 and c.populated:
            a, b = (p.net for p in c.pins)
            if a and b and a not in guc and b not in guc:
                kap.setdefault(a, set()).add(b)
                kap.setdefault(b, set()).add(a)
    for taban, cift in adaylar.items():
        if set(cift) != {"P", "N"}:
            continue
        bias = False
        for n in cift.values():
            grup = {n} | kap.get(n, set())
            for x in grup:
                net = board.net(x)
                for r, _pin in (net.connections if net else []):
                    c = board.component(r)
                    if c is not None and c.type == "Resistor" and c.populated and \
                            any(m in guc for m in c.connected_nets() if m != x):
                        bias = True
        # konnektöre doğrudan (kondansatör üzerinden) giden çift: kaynak tarafı
        # bias'ı kartta olmalı → uyarı; mux/redriver entegresine giden çiftte
        # bias entegrenin içinde olabilir → bilgi
        konnektore = False
        for n in cift.values():
            for x in {n} | kap.get(n, set()):
                net = board.net(x)
                for r, _pin in (net.connections if net else []):
                    c = board.component(r)
                    if c is not None and (c.type == "Connector" or r.upper().startswith(("J", "CN"))):
                        konnektore = True
        if not bias:
            out.append(("warn" if konnektore else "info", "dp-aux-bias",
                        f"DisplayPort AUX çifti '{_yaprak(cift['P'])}/{_yaprak(cift['N'])}': bias direnci "
                        "yok (kaynak tarafı: AUX+ pull-down, AUX− pull-up, tipik 100k; alıcı tarafında "
                        "tersi) — DP standardı", {"nets": [cift["P"], cift["N"]]}))
    return out


def pcie_kuplaj(board: Board) -> list[tuple]:
    out = []
    guc = {n for n, net in board.nets.items() if net.net_class in ("power", "ground")}
    dusuk = []
    for c in board.components.values():
        if c.type != "Capacitor" or len(c.pins) != 2 or not c.populated:
            continue
        a, b = (p.net for p in c.pins)
        if not a or not b or a in guc or b in guc:
            continue
        ad = (a + " " + b).upper()
        if "PCIE" not in ad and not re.search(r"\bPE[TR][PN]?\d", ad):
            continue
        if not re.search(r"TX|PET|C2M|M2C|RX|PER", ad):
            continue
        f = parse_c(c.value)
        if f is not None and f < 176e-9:
            dusuk.append((c.refdes, c.value))
    if dusuk:
        out.append(("warn", "pcie-ac-coupling",
                    f"PCIe AC kuplaj kondansatörleri {', '.join(f'{r} ({v})' for r, v in dusuk[:8])}"
                    + (" …" if len(dusuk) > 8 else "")
                    + ": < 176 nF — Gen1/2 (≤5 GT/s) için 75–200 nF uygun, Gen3+ (≥8 GT/s) için "
                      "176–265 nF gerekir; kartın PCIe neslini doğrulayın",
                    {"refs": [r for r, _v in dusuk]}))
    return out


def sifir_ohm_strap_kisa(board: Board) -> list[tuple]:
    """Aynı düğümden biri üst raya, biri toprağa/başka raya giden İKİ dizili
    0 Ω direnç: seçim (strap) seçeneğinin iki kolu birden dizili — ray
    doğrudan kısa devre. Biri DNP olmalı (benchmark h3_ov_sch: R7/R8, R16/R17)."""
    out, gorulen = [], set()
    sinif = {n: net.net_class for n, net in board.nets.items()}
    guc = {n for n, k in sinif.items() if k in ("power", "ground")}
    # yalnız gerçek 0 Ω köprü: 10 mΩ–0R22 akım şöntleri dahil değil
    sifir = [c for c in board.components.values()
             if c.type == "Resistor" and c.populated and len(c.pins) == 2
             and (lambda r: r is not None and r < 0.005)(parse_r(c.value))]
    orta: dict[str, list] = {}
    for c in sifir:
        a, b = (p.net for p in c.pins)
        if not a or not b or a == b:
            continue
        if a in guc and b in guc and {sinif[a], sinif[b]} == {"power", "ground"}:
            out.append(("warn", "zero-ohm-strap-short",
                        f"{c.refdes} ({c.value}): '{_yaprak(a)}' ile '{_yaprak(b)}' arasında dizili 0 Ω — "
                        "besleme rayı doğrudan toprağa kısa devre", {"refs": [c.refdes], "nets": [a, b]}))
            continue
        for m, o in ((a, b), (b, a)):
            if m not in guc and o in guc:
                orta.setdefault(m, []).append((c, o))
    for m, kollar in orta.items():
        raylar = {o for _c, o in kollar}
        if len(raylar) < 2 or all(sinif[r] == "ground" for r in raylar):
            continue                     # AGND/DGND yıldız birleştirme
        gerilim = {r: (0.0 if sinif[r] == "ground" else parse_voltage(_yaprak(r))) for r in raylar}
        if None not in gerilim.values() and len(set(gerilim.values())) == 1:
            continue                     # aynı rayın iki adı (SOM_5V0 / SOM_5V_OUT): dağıtım, kısa değil
        refs = sorted({c.refdes for c, _o in kollar})
        if tuple(refs) in gorulen:
            continue
        gorulen.add(tuple(refs))
        out.append(("warn", "zero-ohm-strap-short",
                    f"{' + '.join(refs)}: '{_yaprak(m)}' düğümünden {', '.join(sorted(_yaprak(r) for r in raylar))} "
                    "raylarına giden 0 Ω dirençlerin hepsi dizili — strap seçeneğinin iki kolu birden takılırsa "
                    "raylar kısa devre olur; birini DNP işaretleyin",
                    {"refs": refs, "nets": [m]}))
    ciftler = [o for o in out if len(o[3]["refs"]) > 1]
    if len(ciftler) > 3:
        # çok sayıda seçenek çifti: KiCad'de DNP yalnız BOM varyantında tutuluyor
        # olabilir — tek tek bilgi, özet uyarı (Antigravity: h2_rd_vddq SA0..SA2)
        out = [o for o in out if o not in ciftler] + [("info",) + o[1:] for o in ciftler]
        out.append(("warn", "zero-ohm-strap-short",
                    f"{len(ciftler)} strap düğümünde 0 Ω seçeneğin iki kolu birden dizili "
                    f"({', '.join('+'.join(o[3]['refs']) for o in ciftler[:6])}…) — DNP bilgisi şematikte yoksa "
                    "BOM varyantını doğrulayın", {"refs": [r for o in ciftler for r in o[3]["refs"]][:20]}))
    return out


# TI kılıf ekleri → footprint ailesi (yalnız TI tarzı parça kökleriyle)
_TI_KILIF = {"LP": ("TO-92", "TO92"), "DBZ": ("SOT-23", "SOT23"), "DBV": ("SOT-23", "SOT23"),
             "DDC": ("SOT-23", "SOT23", "TSOT"),
             "DCK": ("SC-70", "SC70", "SOT-323", "SOT323"), "DGK": ("MSOP", "VSSOP", "TSSOP-8_3X3"),
             "PW": ("TSSOP",), "DRL": ("SOT-5X3", "SOT-563", "SOT563")}
_KILIF_AILE = ("TO-92", "TO92", "SOT-23", "SOT23", "SC-70", "SC70", "SOT-323", "SOT323", "MSOP",
               "VSSOP", "TSSOP", "SOIC", "SOT-563", "SOT563", "QFN", "DFN", "SOT-89", "SOT-223", "DIP")
_TI_KOK = re.compile(r"^(LM|LMV|LMR|LP|TL|TLV|TPS|OPA|INA|REF|ADS|DAC|SN74\w*?)\d{2,}[A-Z0-9\-]{0,7}?"
                     r"(LP|DBZ|DBV|DDC|DCK|DGK|PW|DRL)[RT]?(?:Q1|G4|E4|E3|M)?(?:-[\d.]+)?$", re.I)


def kilif_uyumsuz(board: Board) -> list[tuple]:
    """Parça kodundaki kılıf eki footprint ailesiyle çelişiyor: LM4040LP (TO-92)
    SOT-23 footprint'ine konmuş → pin sırası farklı, parça ters/kısa çalışır
    (benchmark h4_bhb_zener_pinout; Antigravity önerisi)."""
    out = []
    for c in board.components.values():
        m = next((m for m in (_TI_KOK.match((x or "").strip())
                               for x in (c.manufacturer_pn, c.part_number, c.value)) if m), None)
        fp = (c.footprint or "").upper()
        if not m or not c.populated or not fp:
            continue
        bek = _TI_KILIF[m.group(2).upper()]
        if any(b in fp for b in bek):
            continue
        aile = next((a for a in _KILIF_AILE if a in fp), None)
        if aile is None:
            continue
        out.append(("warn", "package-mismatch",
                    f"{c.refdes} ({m.group(0)}): '{m.group(2).upper()}' kılıf eki {bek[0]} demek ama footprint "
                    f"{aile} ({c.footprint}) — pin numaralandırması farklı olabilir; MPN ya da footprint yanlış",
                    {"refs": [c.refdes]}))
    return out


def bolucu_sifir(board: Board) -> list[tuple]:
    out = []
    kisa = {r for o in sifir_ohm_strap_kisa(board) for r in o[3]["refs"]}
    for c in board.components.values():
        if c.refdes in kisa:
            continue                     # zero-ohm-strap-short daha kesin teşhis

        if c.type != "Resistor" or not c.populated:
            continue
        rol = (c.role or "").lower()
        if "bölücü" not in rol:
            continue
        r = parse_r(c.value)
        guc = {n for n, net in board.nets.items() if net.net_class in ("power", "ground")}
        # 0 Ω kolun bir ucu RAY olmalı (raydan orta noktaya); bir entegre
        # çıkışından gelen 0 Ω seri köprü + pull-down bölücü değildir
        if r is not None and r < 0.5 and any(n in guc for n in c.connected_nets()):
            out.append(("warn", "divider-zero-leg",
                        f"{c.refdes} ({c.value}) bölücü kolu 0 Ω — bölücü bölmüyor, orta nokta doğrudan "
                        f"{'üst raya' if 'üst' in rol else 'toprağa/alt düğüme'} eşit (yapılandırma/eşik "
                        "bölücüsüyse değeri doğrulayın)", {"refdes": c.refdes}))
    return out


_GND_PIN = re.compile(r"^(GND|AGND|DGND|PGND|SGND|GNDA|GNDD|GND_?\d*|[APDS]GND_?\d+|EP|EPAD|PAD|TAB|"
                      r"VSS[AQD]?\d*)$", re.I)
_VDD_PIN = re.compile(r"^(VCC|VDD|VDDA|VDDIO|VDDQ|VIN|AVDD|DVDD|VBAT|VCCIO|VCCA|VCCB)[_\dA-Z]*$", re.I)


def pin_net_sinifi(board: Board) -> list[tuple]:
    """Pin adı toprak ama net besleme rayı (ya da tersi): etiket hatasıyla iki
    ray birleşmiş olabilir (benchmark: LPDDR4 test kartında GND pinleri 1V1_SYS
    etiketinde). EP/EPAD/VSS yalnız GND'den farklı bir RAYDA uyarılır."""
    out = []
    say: dict[tuple, list] = {}
    for c in board.components.values():
        if not is_ic(c):
            continue
        for p in c.pins:
            if not p.net or not p.name:
                continue
            sinif = board.nets[p.net].net_class if p.net in board.nets else None
            ad = p.name.strip()
            if _GND_PIN.match(ad) and not re.match(r"^(EP|EPAD|PAD|TAB|VSS[AQD]?\d*)$", ad, re.I) and sinif == "power":
                say.setdefault(("gnd→ray", p.net), []).append(f"{c.refdes}.{p.pin} ({ad})")
            elif _VDD_PIN.match(ad) and sinif == "ground":
                say.setdefault(("ray→gnd", p.net), []).append(f"{c.refdes}.{p.pin} ({ad})")
    for (tur, net), pinler in say.items():
        if tur == "gnd→ray":
            msg = (f"Toprak pinleri besleme rayına bağlı: '{_yaprak(net)}' netinde {len(pinler)} GND pini "
                   f"({', '.join(pinler[:4])}{' …' if len(pinler) > 4 else ''}) — etiket hatasıyla ray ve "
                   "toprak birleşmiş olabilir (kısa devre)")
        else:
            msg = (f"Besleme pinleri toprağa bağlı: '{_yaprak(net)}' netinde {', '.join(pinler[:4])}"
                   f"{' …' if len(pinler) > 4 else ''} — entegre beslenmez / ray topraklanmış")
        out.append(("warn", "pin-net-class", msg, {"net": net}))
    return out


def ray_kisa_devresi(board: Board) -> list[tuple]:
    """Bilinen gerilimleri farklı iki besleme rayı arasında düşük empedanslı
    eleman (≤ 1 Ω direnç/şönt, bobin, ferrit, sigorta) = raylar arası kısa
    devre (benchmark: DDR5 test kartında 10 mΩ şönt 1V8'i 0V85'e bağlıyordu)."""
    from .power import parse_voltage
    out = []
    for c in board.components.values():
        if not c.populated or len(c.pins) != 2:
            continue
        a, b = (p.net for p in c.pins)
        if not a or not b or a == b:
            continue
        na, nb = board.nets.get(a), board.nets.get(b)
        if na is None or nb is None or na.net_class != "power" or nb.net_class != "power":
            continue
        tip = c.type or ""
        dusuk = tip in ("Inductor", "FerriteBead", "Fuse") or (
            tip == "Resistor" and (parse_r(c.value) is not None and parse_r(c.value) <= 1.0))
        if not dusuk:
            continue
        va, vb = parse_voltage(_yaprak(a)), parse_voltage(_yaprak(b))
        if va is None or vb is None or abs(va - vb) < 0.1:
            continue
        out.append(("warn", "rail-short",
                    f"{c.refdes} ({c.value or tip}) iki farklı rayı düşük empedansla bağlıyor: "
                    f"'{_yaprak(a)}' ({va:g} V) ↔ '{_yaprak(b)}' ({vb:g} V) — raylar arası kısa devre "
                    "(etiket/bağlantı hatası olabilir)", {"refdes": c.refdes, "nets": [a, b]}))
    return out


# ------------------------------------------------------------ regülatör yapısı
_FB_PIN = re.compile(r"^(V?FB|ADJ|FEEDBACK)\d*$", re.I)
_ANAHTAR_PIN = re.compile(r"^(SW|LX|PH|VOUT|OUT|VO)\d*$", re.I)
# SH_A/HS: köprü sürücüsünde fazın anahtarlama düğümü (DRV8301 BST_A ↔ SH_A)
# PHASE: bazı entegrelerde bootstrap dönüş pini (SIC431 BOOT ↔ PHASE)
# 'PH' YALNIZ ekisiz/alt çizgili: PH0/PH1 STM32 Port H GPIO'sudur
_SW_PIN = re.compile(r"^(SW|LX|PHASE|HS)(_?\d+)?$|^PH(_\d+)?$|^SH_?([A-D])$", re.I)
_BST_PIN = re.compile(r"^(BST|BOOT|BTST|CBOOT)(_?[A-D]|_?\d+)?$", re.I)
# işlemci/programlanabilir lojik: BOOT0 ve PH0 gibi pinleri regülatör sanma
_ISLEMCI = {"MCU", "CPU", "FPGA", "CPLD", "DSP", "SoC", "Microcontroller", "Processor"}
_PASIF = ("Resistor", "Capacitor", "TestPoint")


def _uye_parcalar(board: Board, net: str, haric: str | None = None, dnp: bool = False):
    """Netteki parçalar; DNP (dizilmeyen) parçalar ``dnp=True`` değilse atlanır."""
    n = board.net(net)
    for r in sorted({r for r, _p in (n.connections if n else [])}):
        c = board.component(r)
        if c is not None and r != haric and (dnp or c.populated):
            yield c


def _diger_uc(c, net: str) -> str | None:
    """İki uçlu parçanın öbür ucunun neti; iki ucu aynı nette (kısa) ise None."""
    ns = [p.net for p in c.pins if p.net]
    if len(ns) != 2 or net not in ns or ns[0] == ns[1]:
        return None
    return ns[1] if ns[0] == net else ns[0]


def _kucuk_r(c, sinir: float = _SERI_R_AZAMI) -> bool:
    """Değeri OKUNABİLEN ve ≤ sinir olan direnç (0 Ω dahil: parse_r 0.0 döner)."""
    r = parse_r(c.value)
    return r is not None and r <= sinir


def _sabit_cikis(pn: str) -> bool:
    """Parça no'su sabit çıkışlı sürüm mü? erc._SABIT_CIKIS'e ek olarak TI
    otomotiv '-Q1' eki ve 3+ haneli sipariş eki ('MPM54304-0001') sabit sürüm
    SAYILMAZ."""
    from .erc import _SABIT_CIKIS
    pn = re.sub(r"[-_]?Q1$", "", (pn or "").strip(), flags=re.I)
    if re.search(r"[-_]\d{3,}$", pn):
        return False
    return bool(_SABIT_CIKIS.search(pn))


def fb_bolucu_yapisi(board: Board) -> list[tuple]:
    """Ayarlı regülatörün FB bölücüsü eksik bacaklı ya da bölmüyor.

    * Üst bacak yok: FB yalnız toprağa dirençle bağlı → çıkış ayarlanamaz
      (benchmark: Kria K26 RT6236 FB üst direnci eksik).
    * Alt bacak yok: FB yalnız çıkışa dirençle bağlı, toprağa direnç yok →
      çıkış ≈ VREF (benchmark: LPDDR5 testbed MPM54304 alt direnci VOUT–GND'de).
    * Oran mantıksız: bölücü rayın %90'ından fazlasını FB'ye veriyor → üst
      direnç yanlış (benchmark: DDR5 test kartı R23 49R9, 200k olmalıydı).

    FB neti güç rayıysa ``fb-direct-output`` (erc) bakar. FB netinde direnç/
    kondansatör dışında parça (LED sürücüsünde diyot, marj ayarında DAC/
    transistör) varsa susulur."""
    from .power import parse_voltage
    out = []
    for comp in board.components.values():
        if not comp.populated or not is_ic(comp) or comp.type in _ISLEMCI | {"OpAmp", "Comparator"}:
            continue
        if not any(_ANAHTAR_PIN.match((p.name or "").strip()) for p in comp.pins):
            continue
        pn = comp.manufacturer_pn or comp.part_number or comp.value or ""
        if _sabit_cikis(pn):
            continue
        for p in comp.pins:
            if not p.net or not _FB_PIN.match((p.name or "").strip()):
                continue
            net = board.net(p.net)
            if net is None or net.net_class in ("power", "ground") or _yaprak(p.net).startswith("unconnected-"):
                continue
            uyeler = list(_uye_parcalar(board, p.net, haric=comp.refdes))
            if any(c.type not in _PASIF for c in uyeler):
                continue
            alt, ust = [], []
            for c in uyeler:
                if c.type != "Resistor" or not c.populated:
                    continue
                o = _diger_uc(c, p.net)
                if o is None:
                    continue
                on = board.net(o)
                (alt if on is not None and on.net_class == "ground" else ust).append((c, o))
            if not alt and not ust:
                continue
            fb = f"{comp.refdes}.{p.name}"
            if alt and not ust:
                # FB'yi ≤100 Ω ile toprağa çekmek bazı entegrelerde sabit çıkış seçimidir
                if all(_kucuk_r(c) for c, _ in alt):
                    continue
                out.append(("warn", "fb-missing-leg",
                            f"{fb} ({pn}): geri besleme bölücüsünün ÜST direnci yok — FB yalnız "
                            f"{', '.join(c.refdes for c, _ in alt)} ile toprağa bağlı, çıkışa dönen "
                            "direnç yok; çıkış ayarlanamaz/regülasyon yok",
                            {"refs": [comp.refdes] + [c.refdes for c, _ in alt], "nets": [p.net]}))
                continue
            if ust and not alt:
                # ≤100 Ω: uzaktan algılama/seri köprü — çıkışa doğrudan bağlı FB (sabit sürüm)
                if all(_kucuk_r(c) for c, _ in ust):
                    continue
                # üst direnç bir ara düğüme gidiyor ve oradan toprağa direnç iniyor:
                # alt bacak seri iki dirençli (ya da bölücü bir kademe yukarıda)
                # ya da alt bacak bir transistörle anahtarlanıyor (şarj denetleyicisi
                # LTC4020: bölücü Q18 ile kesilir)
                def _toprakta_r(n):
                    nn = board.net(n)
                    return nn is not None and nn.net_class not in ("power", "ground") and any(
                        (x.type == "Resistor" and (o2 := _diger_uc(x, n))
                         and board.net(o2) is not None and board.net(o2).net_class == "ground")
                        or x.type == "Transistor"
                        for x in _uye_parcalar(board, n))
                if any(_toprakta_r(o) for _c, o in ust):
                    continue
                out.append(("warn", "fb-missing-leg",
                            f"{fb} ({pn}): geri besleme bölücüsünün ALT (toprak) direnci yok — FB yalnız "
                            f"{', '.join(f'{c.refdes}→{_yaprak(o)}' for c, o in ust)} ile bağlı; çıkış "
                            "≈ VREF'e oturur (alt direnç FB yerine başka düğüme bağlanmış olabilir)",
                            {"refs": [comp.refdes] + [c.refdes for c, _ in ust], "nets": [p.net]}))
                continue
            if len(ust) != 1 or len(alt) != 1:
                continue
            (rc_u, o_u), (rc_a, _o) = ust[0], alt[0]
            ru, ra = parse_r(rc_u.value), parse_r(rc_a.value)
            vout = parse_voltage(_yaprak(o_u))
            if not ru or not ra or vout is None or vout < 1.0:
                continue
            vfb = vout * ra / (ru + ra)
            if vfb >= 0.9 * vout:
                out.append(("warn", "fb-ratio-implausible",
                            f"{fb} ({pn}): bölücü neredeyse bölmüyor — {rc_u.refdes} {rc_u.value} / "
                            f"{rc_a.refdes} {rc_a.value}, '{_yaprak(o_u)}' {vout:g} V iken FB ≈ "
                            f"{vfb:.3g} V (referans gerilimi tipik 0.5–1.25 V); üst direnç değeri "
                            "yanlış olabilir", {"refs": [comp.refdes, rc_u.refdes, rc_a.refdes],
                                                "nets": [p.net, o_u]}))
    return out


def bootstrap_baglantisi(board: Board) -> list[tuple]:
    """Anahtarlamalı regülatörün BST pini yanlış düğümde: bootstrap
    kondansatörü SW/LX düğümüne değil çıkış rayına ya da toprağa bağlı
    (benchmark: LPDDR4 test kartı AP62600 BST + C158 '1V8_REG' rayında)."""
    out = []
    for comp in board.components.values():
        if not comp.populated or not is_ic(comp) or comp.type in _ISLEMCI:
            continue
        sw_pin = {(p.name or "").strip().upper(): p.net for p in comp.pins
                  if p.net and _SW_PIN.match((p.name or "").strip())}
        if not sw_pin:
            continue
        pn = comp.manufacturer_pn or comp.part_number or comp.value or ""
        for p in comp.pins:
            if not p.net or not _BST_PIN.match((p.name or "").strip()):
                continue
            # çok fazlı (BST_A ↔ SH_A, BST2 ↔ SW2): aynı ekli SW pini varsa YALNIZ o
            ek = re.sub(r"^(BST|BOOT|BTST|CBOOT)_?", "", (p.name or "").strip().upper())
            esli = {n for ad, n in sw_pin.items()
                    if ek and re.sub(r"^(SW|LX|PHASE|PH|HS|SH)_?", "", ad) == ek}
            # BOOT0/BOOT1 eşli SW'si yoksa (BOOT1 ↔ SW1 değil) MCU/PMIC açılış strap
            # pinidir, bootstrap değil (Antigravity incelemesi: PMIC'te yanlış alarm)
            if re.fullmatch(r"BOOT\d", (p.name or "").strip(), re.I) and not esli:
                continue
            sw = esli or set(sw_pin.values())
            net = board.net(p.net)
            if net is None or p.net in sw:
                continue
            bst = f"{comp.refdes}.{p.name}"
            # BST neti (ve ≤100 Ω seri dirençten sonraki düğüm) üstündeki kondansatörler
            dugumler = {p.net}
            for c in _uye_parcalar(board, p.net, haric=comp.refdes):
                o = _diger_uc(c, p.net)
                if c.type == "Resistor" and o and _kucuk_r(c):
                    dugumler.add(o)
            caps = [(c, _diger_uc(c, d)) for d in dugumler
                    for c in _uye_parcalar(board, d, haric=comp.refdes)
                    if c.type == "Capacitor" and _diger_uc(c, d)]
            def sw_e_varir(o):
                # C_BST'nin uzak ucu SW'de ya da ≤100 Ω seri dirençle SW'ye gidiyor
                # (SIC477: C57 → R89 3R3 → PHASE; yükselme hızını yumuşatma direnci)
                return o in sw or any(c.type == "Resistor" and _kucuk_r(c) and _diger_uc(c, o) in sw
                                      for c in _uye_parcalar(board, o, haric=comp.refdes))
            # BST pini bobinin ÇIKIŞ ucunda (bobinin öbür ucu SW): BST çıkış rayına
            # bağlı, C_BST bobinin üstünde kalır (LPDDR4 test kartı: AP62600 BST
            # '1V8_REG' netinde, C158 1V8_REG ↔ 1V8_SW)
            # çok kanallı parçada BST↔SW eşi bulunamadıysa hangi SW olduğu belirsiz
            belirsiz = not esli and len(sw_pin) > 1
            bobin = [] if belirsiz else [
                (c, d) for d in dugumler for c in _uye_parcalar(board, d, haric=comp.refdes)
                if c.type == "Inductor" and _diger_uc(c, d) in sw]
            if bobin:
                c_l, d_l = bobin[0]
                out.append(("warn", "bootstrap-miswired",
                            f"{bst} ({pn}): BST {'neti' if d_l == p.net else 'seri direnç üzerinden'} "
                            f"'{_yaprak(d_l)}' düğümünde, yani {c_l.refdes} bobininin SW'nin karşısındaki "
                            "ucunda — bootstrap kondansatörü bobinin üstünde kalır; BST ayrı bir düğümde, "
                            "C_BST ile SW/LX arasında olmalı (etiket hatası); üst MOSFET sürülemez",
                            {"refs": [comp.refdes, c_l.refdes] + [c.refdes for c, _ in caps][:4],
                             "nets": [p.net]}))
                continue
            if any(sw_e_varir(o) for _c, o in caps):
                continue                              # doğru: C_BST → SW
            sinif = net.net_class
            yanlis = [(c, o) for c, o in caps if board.net(o) is not None
                      and board.net(o).net_class in ("power", "ground")]
            if sinif in ("power", "ground") or yanlis or any(
                    c.type == "Inductor" for c in _uye_parcalar(board, p.net, haric=comp.refdes)):
                neden = (f"BST neti '{_yaprak(p.net)}' bir {'besleme rayı' if sinif == 'power' else 'toprak'}"
                         if sinif in ("power", "ground") else
                         f"bootstrap kondansatörü {', '.join(f'{c.refdes}→{_yaprak(o)}' for c, o in yanlis)}"
                         if yanlis else "BST netinde bobin var")
                out.append(("warn", "bootstrap-miswired",
                            f"{bst} ({pn}): {neden} — bootstrap kondansatörü BST ile SW/LX "
                            f"({', '.join(_yaprak(n) for n in sorted(sw))}) arasında olmalı; üst "
                            "MOSFET sürülemez",
                            {"refs": [comp.refdes] + [c.refdes for c, _ in (yanlis if sinif in ("power", "ground")
                                                                             else caps)][:6],
                             "nets": [p.net]}))
    return out


# ------------------------------------------------------------ toprak / ray varlığı
def toprak_adasi(board: Board) -> list[tuple]:
    """Bir parçanın GND pinleri yalnız birbirine bağlı, ana toprağa değmiyor
    (benchmark: SODIMM DDR5 kartında PCIe konnektörünün tüm GND pinleri
    'Net-(J12001-GND-PadA12)' netinde kalmış)."""
    ana = sorted((n for n, net in board.nets.items() if net.net_class == "ground"
                  and len({r for r, _p in net.connections}) >= 2),
                 key=lambda n: (-len(board.nets[n].connections), n))
    if not ana:
        return []
    yan = ("TestPoint", "MountingHole", "Mechanical")
    out = []
    for n, net in board.nets.items():
        asil = [c for c in _uye_parcalar(board, n) if c.type not in yan]
        if len(asil) != 1 or len(net.connections) < 2:
            continue
        c = asil[0]
        adlar = [(p.name or "").strip() for p in c.pins if p.net == n]
        if len(adlar) < 2:
            continue
        gnd_ad = sum(1 for a in adlar if _GND_PIN.match(a) and not re.match(r"^(EP|EPAD|PAD|TAB)$", a, re.I))
        if not (gnd_ad >= 2 or (net.net_class == "ground" and gnd_ad >= 1)):
            continue
        out.append(("warn", "ground-island",
                    f"{c.refdes}: {len(net.connections)} toprak pini yalnız kendi aralarında "
                    f"'{_yaprak(n)}' netinde — ana toprağa ({_yaprak(ana[0])}) bağlantı yok "
                    "(eksik etiket/bağlantı; parça topraksız kalır)", {"refdes": c.refdes, "net": n}))
    return out


def kaynaksiz_ray(board: Board) -> list[tuple]:
    """Güç adlı net yalnız pasif uçlardan oluşuyor ve hiçbir yerden beslenmiyor
    (benchmark: LPDDR4 test kartında pull-up'lar kaynaksız 'VCC5V0' etiketine
    bağlı; doğrusu 'VCC5V0_INT')."""
    out = []
    for n, net in board.nets.items():
        if net.net_class != "power" or _otomatik(n) or net.node_count < 2:
            continue
        if re.search(r"V?REF|SENSE|SNS|(^|_)FB", _yaprak(n), re.I):
            continue                     # referans/algılama düğümü: 0 Ω ile kompanzasyona bağlanır, ray değil
        uyeler = list(_uye_parcalar(board, n))
        if not uyeler or any(c.type not in _PASIF for c in uyeler):
            continue
        dirence_gelen = [c for c in uyeler if c.type == "Resistor"]
        if not dirence_gelen:
            continue                     # yalnız kondansatör: dekuplaj adası, ayrı mesele
        besleyen = False
        for c in uyeler:
            o = _diger_uc(c, n)
            on = board.net(o) if o else None
            if c.type == "Resistor" and on is not None and on.net_class == "power":
                besleyen = True          # RC süzgeç / akım sınırlama: raydan beslenir
        if besleyen:
            continue
        out.append(("warn", "unpowered-rail",
                    f"'{_yaprak(n)}' güç rayı adı taşıyor ama hiçbir kaynağa bağlı değil — üzerinde "
                    f"yalnız {', '.join(c.refdes for c in uyeler[:8])} pasifleri var (etiket adı yanlış "
                    "olabilir: pull-up/bias gerilimsiz kalır)", {"net": n, "refs": [c.refdes for c in uyeler[:20]]}))
    return out


# ------------------------------------------------------------ güç yolu yönü
_GIRIS_TIP = ("Connector", "Battery", "Fuse")
_KANAL_P = re.compile(r"P[-_ ]?(CH|CHANNEL|MOS)|PMOS|MOSFET[-_ ]?P\b|PFET", re.I)
_KANAL_N = re.compile(r"N[-_ ]?(CH|CHANNEL|MOS)|NMOS|MOSFET[-_ ]?N\b|NFET", re.I)


def _dis_giris(board: Board, net: str) -> bool:
    from .classify import refdes_prefix
    return any(c.populated and (c.type in _GIRIS_TIP or refdes_prefix(c.refdes) in ("J", "P", "CN", "BT"))
               for c in _uye_parcalar(board, net))


def _fet_kanallari(c) -> list[dict]:
    """MOSFET'in kanal(lar)ı: {"ctrl": net, "load": net, "com": net}. Çift
    paketlerde (G1/D1/S1, G2/D2/S2) ad sonundaki rakam kanalı ayırır; eski
    KiCad netlistinde uç adı pin NUMARASIDIR ('D'/'G'/'S', ad boş)."""
    from .transistor import terminal_role
    kanal: dict[str, dict] = {}
    for p in c.pins:
        ad = p.name if terminal_role(p.name) else (p.pin if terminal_role(p.pin) else None)
        r = terminal_role(ad)
        if not r or r[1] != "fet" or not p.net:
            continue
        m = re.search(r"(\d+)$", str(ad).strip())
        kanal.setdefault(m.group(1) if m else "", {}).setdefault(r[0], p.net)
    if "" in kanal and len(kanal) > 1:          # adsız + numaralı karışık: belirsiz
        return []
    return [k for k in kanal.values() if set(k) == {"ctrl", "load", "com"}]


def _baska_kaynak(board: Board, net: str, haric: str) -> list[str]:
    """Rayı ``haric`` dışında İÇERİDEN besleyebilecek parçalar: anodu başka
    rayda seri diyot, kanalının öbür ucu başka rayda olan MOSFET, öbür ucu
    kaynaklı bir raya giden bobin/ferrit, çıkış pinli entegre.

    Konnektör SAYILMAZ: anot tarafı doğrudan bir giriş konnektörüyse gövde
    diyotu zaten istenen akış yönündedir (USB VBUS → +5V seçici). TVS/zener
    (anodu toprakta), kapısı rayda olan transistör ve aşağı akış süzgeci
    (5V_SW → ferrit → 5V_FILT) kaynak değildir."""
    from .classify import is_zener
    out = []
    for c in _uye_parcalar(board, net, haric=haric):
        pin = [p for p in c.pins if p.net == net]
        adlar = [(p.name or "").strip().upper() for p in pin]
        if c.type == "Transistor":
            for k in _fet_kanallari(c):
                diger = k["com"] if k["load"] == net else k["load"] if k["com"] == net else None
                if diger and diger != net and _ray_gibi(board, diger):
                    out.append(c.refdes)
                    break
        elif c.type == "Diode" and set(adlar) & {"K", "C", "CATHODE"} and not is_zener(c) \
                and not re.search(r"TVS|ESD|SMBJ|SMAJ|SMF|PESD|TPD", " ".join(
                    x for x in (c.value, c.part_number, c.description) if x), re.I):
            anot = next((p.net for p in c.pins if (p.name or "").strip().upper() in ("A", "ANODE")), None)
            if anot and anot != net and board.net(anot) is not None \
                    and board.net(anot).net_class != "ground":
                out.append(c.refdes)
        elif c.type in ("Inductor", "FerriteBead"):
            o = _diger_uc(c, net)
            if o and _ray_gibi(board, o) and (_dis_giris(board, o) or any(
                    is_ic(x) and any(re.match(r"^(V?OUT|VO)\d*$", (q.name or "").strip(), re.I)
                                     or (q.pintype or "") == "power_out" for q in x.pins if q.net == o)
                    for x in _uye_parcalar(board, o))):
                out.append(c.refdes)
        elif is_ic(c) and any(re.match(r"^(V?OUT|VO|SW|LX)\d*$", a) or (p.pintype or "") == "power_out"
                              for a, p in zip(adlar, pin)):
            out.append(c.refdes)
    return out


def _ray_gibi(board: Board, net: str) -> bool:
    """Güç rayı mı? Sınıfı power ya da adı gerilim taşımasa da (VEXT) dış
    girişten gelen ve toprağa kondansatörü olan net."""
    n = board.net(net)
    if n is None or n.net_class == "ground":
        return False
    if n.net_class == "power":
        return True
    toprakta_c = any(c.type == "Capacitor" and c.populated and (o := _diger_uc(c, net)) is not None
                     and board.net(o) is not None and board.net(o).net_class == "ground"
                     for c in _uye_parcalar(board, net))
    return n.net_class == "signal" and toprakta_c and _dis_giris(board, net)


def mosfet_geri_besleme(board: Board) -> list[tuple]:
    """İki güç rayı arasındaki tek MOSFET'in gövde diyotu, girişi besleyen
    taraftan bağımsız ikinci kaynağı GİRİŞE geri besliyor.

    P-MOS gövde diyotu D→S (anot drain), N-MOS S→D yönündedir. Diyotun KATOT
    tarafı dış giriş (konnektör/batarya/sigorta) ve ANOT tarafının başka bir
    kaynağı varsa, o kaynak MOSFET kapalıyken bile girişe akım basar
    (benchmark: HackRF Q6 P-MOS S=VEXT D=VIN — VIN, VEXT'i geri besliyordu;
    holdout2 USB-OTG VBUS geri beslemesi). Ters akımı engellemek için ters
    seri ikinci MOSFET (back-to-back) ya da ideal diyot denetleyicisi gerekir;
    bu durumda MOSFET uçları ara (sinyal) netine düştüğünden kural tetiklenmez."""
    from .transistor import _NMOS, _PMOS, part_text
    out = []
    for c in board.components.values():
        if not c.populated or c.type != "Transistor":
            continue
        metin = part_text(c).strip().upper()
        aciklama = " ".join(x for x in (c.value, c.description, c.part_number) if x)
        for k in _fet_kanallari(c):
            g, d, s_ = k["ctrl"], k["load"], k["com"]
            ng = board.net(g)
            if d == s_ or board.net(d) is None or board.net(s_) is None:
                continue
            if _PMOS.match(metin) or _KANAL_P.search(aciklama):
                kutup = "pmos"
            elif _NMOS.match(metin) or _KANAL_N.search(aciklama):
                kutup = "nmos"
            elif ng is not None and ng.net_class == "ground":
                kutup = "pmos"      # kapısı toprakta, iki rayı bağlayan N-MOS hiç iletmez
            else:
                continue
            anot, katot = (d, s_) if kutup == "pmos" else (s_, d)
            # katot = dış giriş (konnektör; adı gerilim taşımasa da: VEXT), anot = gerçek ray
            if not _dis_giris(board, katot) or not _ray_gibi(board, anot) \
                    or board.net(katot).net_class == "ground":
                continue
            diger = _baska_kaynak(board, anot, haric=c.refdes)
            if not diger:
                continue
            out.append(("warn", "power-path-backfeed",
                        f"{c.refdes} ({c.value or kutup.upper()}, {kutup.upper()}): gövde diyotu "
                        f"'{_yaprak(anot)}' → '{_yaprak(katot)}' yönünde iletir — '{_yaprak(anot)}' başka "
                        f"kaynaktan ({', '.join(diger[:4])}) beslendiğinde giriş '{_yaprak(katot)}' MOSFET "
                        "kapalıyken de geri beslenir; ters akımı engellemek için ters seri ikinci MOSFET ya "
                        "da ideal diyot gerekir", {"refs": [c.refdes] + diger[:4], "nets": [katot, anot]}))
    return out


# ------------------------------------------------------------ AC kuplajlı lojik giriş
_HIZLI_SINIF = {"pcie", "sata", "usb", "hdmi", "lvds", "mipi", "rf", "ddr", "ethernet"}
# alıcı pin biçimleri: GPIO (iç kutuplaması yok) her alıcıda; saat girişi adları
# (CLKIN, GP_CLKIN …) yalnız işlemci/FPGA alıcıda — PLL/saat tamponu/RF
# yongalarının CLKIN girişleri çoğu kez içeriden kutuplanır (LMK04828, AD9517)
_GPIO_PIN = re.compile(r"^(P\d{1,2}[_.]\d{1,2}|P[A-K]\d{1,2}|GPIO_?\d+|PIO\d*_?\d+|IO_?[A-Z0-9_]*)$", re.I)
_SAAT_GIRIS_PIN = re.compile(r"^([A-Z]*CLK_?IN\d*|CLKIN\w*|GP_?CLK\w*|EXTCLK\w*|MCLK\w*)$", re.I)
_OSC_PIN = re.compile(r"XTAL|XIN|^XI\d*$|^XO|OSC|TCXO|REF_?IN|REFCLK", re.I)
_DIFF_AD = re.compile(r"([_\-](P|N)|[+\-])$|(CLK|REF)_?[PN]$|_D[PN]$", re.I)


def _ad_parcalari(ad: str | None) -> list[str]:
    """Çok işlevli pin adı ('P4_7/GP_CLKIN', 'PA8/MCO') → parçaları."""
    return [x.strip() for x in re.split(r"[/|,]", ad or "") if x.strip()]


def _lojik_alici(x, p) -> bool:
    parca = _ad_parcalari(p.name)
    if any(_OSC_PIN.search(a) for a in parca):
        return False
    if any(_GPIO_PIN.match(a) for a in parca):
        return True
    return x.type in _ISLEMCI and any(_SAAT_GIRIS_PIN.match(a) for a in parca)


def ac_kuplaj_kutuplama(board: Board) -> list[tuple]:
    """Saat çıkışı lojik girişe seri kondansatörle (AC kuplaj) bağlı ve alıcı
    tarafta DC kutuplama yok: giriş eşik bölgesinde yüzer, saat kaçırılır/çift
    sayılır (benchmark: HackRF Si5351 CLK7 → 100 pF → LPC4320 P4_7 GP_CLKIN;
    39 Ω seri dirençle değiştirildi).

    Yalnız alıcı pin GPIO / saat girişi biçimindeyse uyarır; kristal/TCXO
    girişi (XTAL/XIN/OSC/REFCLK — kendi kendini kutuplar), yüksek hızlı ve
    diferansiyel hatlar (kuplaj kondansatörü standarttır) kapsam dışıdır."""
    out = []
    for c in board.components.values():
        if not c.populated or c.type != "Capacitor" or len(c.pins) != 2:
            continue
        a, b = (p.net for p in c.pins)
        if not a or not b or a == b:
            continue
        na, nb = board.net(a), board.net(b)
        if na is None or nb is None:
            continue
        siniflar = {na.net_class, nb.net_class}
        if siniflar & {"power", "ground"} or siniflar & _HIZLI_SINIF or "clock" not in siniflar:
            continue
        if _DIFF_AD.search(_yaprak(a)) or _DIFF_AD.search(_yaprak(b)):
            continue
        for surucu_net, alici_net in ((a, b), (b, a)):
            surucu = [(x, p) for x, p, _n in _aktif_pinler(board, {surucu_net})
                      if is_ic(x) and (p.pintype or "") in ("output", "tri_state")]
            alici = [(x, p) for x, p, _n in _aktif_pinler(board, {alici_net})
                     if is_ic(x) and (p.pintype or "") in ("input", "bidirectional", "")
                     and _lojik_alici(x, p)]
            surucu_ic = {x.refdes for x, _p in surucu}
            alici = [(x, p) for x, p in alici if x.refdes not in surucu_ic]
            if not surucu or not alici:
                continue
            if any(_OSC_PIN.search(p.name or "") for x, p, _n in _aktif_pinler(board, {alici_net})
                   if is_ic(x)):
                continue
            # alıcı tarafta bias: herhangi bir direnç ya da bobin (raya, toprağa, bölücü)
            if any(u.type in ("Resistor", "ResistorNetwork", "Inductor", "FerriteBead")
                   for u in _uye_parcalar(board, alici_net)):
                continue
            (sx, sp), (ax, ap) = surucu[0], alici[0]
            out.append(("warn", "ac-coupled-no-bias",
                        f"{c.refdes} ({c.value}) {sx.refdes}.{sp.name} saat çıkışını {ax.refdes}.{ap.name} "
                        f"girişine AC kuplajla bağlıyor ama '{_yaprak(alici_net)}' tarafında DC kutuplama "
                        "(bias direnci) yok — giriş eşik bölgesinde yüzer; seri direnç (DC kuplaj) ya da "
                        "VDD/2 bias bölücüsü gerekir",
                        {"refs": [c.refdes, sx.refdes, ax.refdes], "nets": [surucu_net, alici_net]}))
            break
    return out


# ------------------------------------------------------------ hiyerarşi etiketleri
_GENEL_YAPRAK = {"SW", "LX", "FB", "BST", "BOOT", "COMP", "SS", "PG", "EN", "IN", "OUT", "SDA", "SCL",
                 "TX", "RX", "CLK", "RST", "LED", "GATE", "DRAIN", "SOURCE", "VOUT", "VIN"}


def ayni_yaprak_net(board: Board) -> list[tuple]:
    """Aynı yaprak adı, farklı hiyerarşi yolunda iki AYRI net: yerel etiket
    kopyalanmış, tasarımcı tek sinyal sanıyor (benchmark: Cynthion
    'VBUS_A_TO_C_EN' iki sayfada iki ayrı EN netinde — biri VBUS_C_TO_A_EN
    olmalıydı).

    Susulan durumlar: güç/toprak, otomatik adlar, tek kelimelik genel iç
    düğümler (XTAL2, FB, EN), çok kanallı kopya sayfalar (iki sayfa ≥3 yaprak
    adını paylaşıyorsa ya da sayfa yolları yalnız numarada ayrılıyorsa)."""
    gruplar: dict[str, list[str]] = {}
    for n, net in board.nets.items():
        if "/" not in n.strip("/") or "Net-(" in n or _otomatik(n):
            continue
        if net.net_class in ("power", "ground"):
            continue
        yaprak = _yaprak(n).upper()
        if "_" not in yaprak or len(yaprak) < 6 or yaprak in _GENEL_YAPRAK:
            continue
        if not any(c.populated for c in _uye_parcalar(board, n)):
            continue
        gruplar.setdefault(yaprak, []).append(n)
    cok = {y: ns for y, ns in gruplar.items() if len(ns) > 1}
    if not cok:
        return []

    def sayfa(n):
        return n.rstrip("/").rsplit("/", 1)[0]
    ortak: dict[tuple, int] = {}
    for ns in cok.values():
        ss = sorted({sayfa(n) for n in ns})
        for i, a in enumerate(ss):
            for b in ss[i + 1:]:
                ortak[(a, b)] = ortak.get((a, b), 0) + 1
    out = []
    for yaprak, ns in sorted(cok.items()):
        ss = sorted({sayfa(n) for n in ns})
        if len(ss) < 2:
            continue
        sablon = {re.sub(r"\d+", "#", x) for x in ss}
        if len(sablon) == 1:
            continue                    # /CH1/…, /CH2/…: kanal kopyası
        if any(ortak.get((a, b), 0) >= 3 for i, a in enumerate(ss) for b in ss[i + 1:]):
            continue                    # klon sayfa çifti
        refs = sorted({c.refdes for n in ns for c in _uye_parcalar(board, n)})
        out.append(("warn", "duplicate-leaf-net",
                    f"'{yaprak}' adı {len(ns)} ayrı nette kullanılmış ({', '.join(ns)}) — yerel etiket "
                    "olduğu için bunlar BAĞLI DEĞİL; aynı sinyal amaçlandıysa küresel etiket kullanın, ayrı "
                    "sinyallerse adlardan biri yanlış (kopyalanmış etiket)", {"nets": ns, "refs": refs[:12]}))
    return out


# ------------------------------------------------------------ yönlü tampon (*245)
_YONLU_TAMPON = re.compile(r"74[A-Z]*\d*T?\d*245|74[A-Z]*\d+T45", re.I)
_DIR_PIN = re.compile(r"^(\d?)DIR(\d?)$", re.I)


def _sabit_seviye(board: Board, net: str, haric: str) -> str | None:
    """DIR netinin sabit lojik seviyesi: 'H' / 'L' / None (dinamik ya da belirsiz).
    Doğrudan ray/toprak ya da yalnız pull direnciyle (başka aktif sürücü yok)."""
    n = board.net(net)
    if n is None:
        return None
    if n.net_class == "power":
        return "H"
    if n.net_class == "ground":
        return "L"
    uyeler = list(_uye_parcalar(board, net, haric=haric))
    if any(c.type not in ("Resistor", "Capacitor", "TestPoint") for c in uyeler):
        return None                     # MCU/FPGA sürüyor: yön çalışırken değişir
    seviye = set()
    for c in uyeler:
        o = _diger_uc(c, net) if c.type == "Resistor" else None
        on = board.net(o) if o else None
        if on is not None and on.net_class in ("power", "ground"):
            seviye.add("H" if on.net_class == "power" else "L")
    return seviye.pop() if len(seviye) == 1 else None


def _surucu_var(board: Board, net: str, gruplar: dict[str, int], haric: str) -> list[str]:
    grup = {n for n, g in gruplar.items() if g == gruplar.get(net)} or {net}
    return [f"{x.refdes}.{p.name}" for x, p, _n in _aktif_pinler(board, grup)
            if x.refdes != haric and is_ic(x)
            and ((p.pintype or "") == "output" or pin_yonu(p.name) == "tx")]


def tampon_yonu(board: Board, gruplar: dict[str, int]) -> list[tuple]:
    """Yönlü tampon/seviye çevirici (74xx245, SN74AVC2T245, 74LVC1T45): DIR pini
    sabit seviyedeyken ÇIKIŞ tarafında başka bir sürücü var — yön ters
    (benchmark: Kria K26 SN74AVC2T245 DIR1/DIR2 ters bağlı). DIR=H: A→B,
    DIR=L: B→A. DIR'i işlemci sürüyorsa (dinamik yön) susulur."""
    out = []
    for c in board.components.values():
        if not c.populated or not is_ic(c):
            continue
        pn = " ".join(x for x in (c.manufacturer_pn, c.part_number, c.value) if x)
        if not _YONLU_TAMPON.search(pn):
            continue
        kanallar: dict[str, dict] = {}
        dirler: dict[str, str] = {}
        for p in c.pins:
            ad = (p.name or "").strip()
            m = _KANAL.match(ad)
            if m and p.net:
                kanallar.setdefault(m.group(2) or m.group(3), {})[(m.group(1) or m.group(4)).upper()] = p.net
            d = _DIR_PIN.match(ad)
            if d and p.net:
                dirler[d.group(1) or d.group(2) or ""] = p.net
        if not dirler:
            continue
        for no, k in sorted(kanallar.items()):
            if "A" not in k or "B" not in k:
                continue
            # 2T245'te '1A'/'1B' ↔ '1DIR'; tek DIR'li (74xx245) tüm kanallar
            dir_net = dirler.get(no) or dirler.get("")
            if dir_net is None and len(dirler) == 1:
                dir_net = next(iter(dirler.values()))
            if dir_net is None:
                continue
            sev = _sabit_seviye(board, dir_net, c.refdes)
            if sev is None:
                continue
            cikis, giris = ("B", "A") if sev == "H" else ("A", "B")
            if any(board.net(k[t]) is None or board.net(k[t]).net_class in ("power", "ground")
                   for t in "AB"):
                continue                    # kullanılmayan kanal
            ters = _surucu_var(board, k[cikis], gruplar, c.refdes)
            if not ters:
                continue
            out.append(("warn", "transceiver-dir-conflict",
                        f"{c.refdes} ({pn.split()[0]}) kanal {no}: DIR={'H (A→B)' if sev == 'H' else 'L (B→A)'} "
                        f"ama {cikis} tarafında sürücü var ({', '.join(ters[:3])}) — çevirici ile o sürücü aynı "
                        f"hattı sürer (çıkış çakışması), {giris} tarafına veri gitmez; DIR seviyesi ters olabilir",
                        {"refs": [c.refdes] + [t.split(".")[0] for t in ters[:3]],
                         "nets": [k["A"], k["B"], dir_net]}))
    return out


# ------------------------------------------------------------ DDR bayt şeridi
_DDR_AD = re.compile(r"(?<![A-Z])(R?DQS|DMI|DBI|DM|DQ)_?(\d{1,2})(?!\d)", re.I)
_DDR_KANAL = re.compile(r"(?:^|_|(?<=\d))(?:CH_?)?([AB])(?:_?[TCPN])?$", re.I)


def _ddr_coz(ad: str | None):
    """'DQ07_A' / 'DMI_0A' / 'DQS1_t' → (tür, şerit, kanal); DDR adı değilse None."""
    ad = (ad or "").strip().upper()
    m = _DDR_AD.search(ad)
    if not m:
        return None
    tur = {"DQ": "dq", "DM": "dm", "DMI": "dm", "DBI": "dm", "DQS": "dqs", "RDQS": "dqs"}[m.group(1)]
    no = int(m.group(2))
    kuyruk = ad[m.end():]
    if tur == "dqs":
        kuyruk = re.sub(r"_?(T|C|P|N)$", "", kuyruk) if re.search(r"[AB]_?[TCPN]$", kuyruk) else kuyruk
    k = _DDR_KANAL.search(kuyruk or ad)
    return tur, (no // 8 if tur == "dq" else no), (k.group(1) if k else "")


def ddr_bayt_seridi(board: Board) -> list[tuple]:
    """Bellek/konnektör pin adı (cihaz) ile net adı (denetleyici) DDR bayt
    şeridinde tutarsız.

    * Tür çaprazı: pin DMI0 iken net 'DQ7' (veri biti maske pinine gidiyor).
    * Şerit dağılması: pinin bayt grubundaki DQ/DM/DQS'lerin net adları birden
      çok şeride dağılıyor (DMI0/DMI1 yer değiştirmesi, bayt arası karışma —
      benchmark: LPDDR5 testbed).

    Bayt içi bit karıştırma ve bütün baytın topluca yer değiştirmesi serbesttir.
    Pin adı DDR adı değilse (FPGA IO_L5N_T0, sayısal konnektör pini) susulur."""
    out = []
    for c in board.components.values():
        if not c.populated:
            continue
        ciftler = []
        for p in c.pins:
            if not p.net or _otomatik(p.net):
                continue
            pc, nc = _ddr_coz(p.name), _ddr_coz(_yaprak(p.net))
            if pc and nc:
                ciftler.append((p, pc, nc))
        if sum(1 for _p, pc, _n in ciftler if pc[0] == "dq") < 8:
            continue
        capraz = [(p, pc, nc) for p, pc, nc in ciftler if pc[0] != nc[0]]
        for p, pc, nc in capraz[:6]:
            out.append(("warn", "ddr-byte-lane-mismatch",
                        f"{c.refdes}.{p.name} bir {pc[0].upper()} pini ama '{_yaprak(p.net)}' netine ({nc[0].upper()}) "
                        "bağlı — veri/maske/strobe türü çapraz (etiket ya da pin eşlemesi hatalı)",
                        {"refdes": c.refdes, "net": p.net}))
        gruplar: dict[tuple, list] = {}
        for p, pc, nc in ciftler:
            if pc[0] == nc[0]:
                gruplar.setdefault((pc[2], pc[1]), []).append((p, nc))
        for (kanal, serit), uyeler in sorted(gruplar.items()):
            if len(uyeler) < 4:
                continue
            # şerit çoğunlukla belirlenir; kanal harfi yalnız İKİ adda da varsa
            # karşılaştırılır ('DQ0' ile 'DMI0_DIR_A' kanal yüzünden ayrışmasın)
            say: dict[int, int] = {}
            for _p, nc in uyeler:
                say[nc[1]] = say.get(nc[1], 0) + 1
            serit_h = max(say, key=say.get)
            if say[serit_h] < len(uyeler) / 2:
                continue
            kanallar = {nc[2] for _p, nc in uyeler if nc[1] == serit_h and nc[2]}
            kanal_h = kanallar.pop() if len(kanallar) == 1 else ""
            hedef = (kanal_h, serit_h)
            sapan = [(p, nc) for p, nc in uyeler
                     if nc[1] != serit_h or (kanal_h and nc[2] and nc[2] != kanal_h)]
            if not sapan:
                continue
            out.append(("warn", "ddr-byte-lane-mismatch",
                        f"{c.refdes} bayt şeridi {kanal}{serit}: {len(uyeler) - len(sapan)} pin '{hedef[0]}{hedef[1]}' "
                        f"şeridine giderken {', '.join(f'{p.name}→{_yaprak(p.net)}' for p, _n in sapan[:4])} başka "
                        "şeride gidiyor — bayt grubu (DQ + DM/DMI + DQS) birlikte kalmalı",
                        {"refs": [c.refdes], "nets": [p.net for p, _n in sapan[:6]]}))
    return out


# ------------------------------------------------------------ LED polaritesi
_ANOT = re.compile(r"^(A|AN|ANODE|\+)$", re.I)
_KATOT = re.compile(r"^(K|C|CA|KA|CATHODE|-)$", re.I)


def _net_gerilimi(board: Board, net: str | None) -> float | None:
    from .power import parse_voltage
    n = board.net(net) if net else None
    if n is None:
        return None
    if n.net_class == "ground":
        return 0.0
    if n.net_class == "power":
        return parse_voltage(_yaprak(net))
    return None


def led_polaritesi(board: Board) -> list[tuple]:
    """LED ters bağlı: anot toprakta, ya da katot bir besleme rayında ve anot
    (doğrudan ya da seri dirençle) daha düşük ya da eşit bir raya/toprağa
    gidiyor — LED hiçbir durumda iletime girmez (benchmark h4: Antmicro FTDI
    toolkit'te 11 gösterge LED'i ters). Pin adı A/K olmayan LED'ler atlanır
    (pin numarası sırası kütüphaneye göre değişir)."""
    out = []
    yonler: dict[str, tuple[str, str]] = {}
    for c in board.components.values():
        if c.type != "LED" or not c.populated or len(c.pins) != 2:
            continue
        anot = next((p for p in c.pins if _ANOT.match((p.name or "").strip())), None)
        katot = next((p for p in c.pins if _KATOT.match((p.name or "").strip())), None)
        if anot and katot and anot.net and katot.net:
            yonler[c.refdes] = (anot.net, katot.net)
    ters_cift = {r for r, (a, k) in yonler.items() if (k, a) in set(yonler.values())}

    def negatif_uc(net):
        # katot seri dirençle negatif bir raya gidiyor mu (GND → LED → R → -12V)
        v = _net_gerilimi(board, net)
        if v is not None and v < 0:
            return True
        for r in _uye_parcalar(board, net):
            o = _diger_uc(r, net) if r.type == "Resistor" else None
            vo = _net_gerilimi(board, o) if o else None
            if vo is not None and vo < 0:
                return True
        return False

    for c in board.components.values():
        if c.refdes not in yonler or c.refdes in ters_cift:
            continue                     # anti-paralel çift: çift yönlü gösterge
        anot = next(p for p in c.pins if p.net == yonler[c.refdes][0])
        katot = next(p for p in c.pins if p.net == yonler[c.refdes][1] and p is not anot)
        if anot.net == katot.net:
            continue
        va, vk = _net_gerilimi(board, anot.net), _net_gerilimi(board, katot.net)
        neden = None
        if va == 0.0 and (vk is None or vk >= 0) and not negatif_uc(katot.net):
            neden = f"anot toprakta ('{_yaprak(anot.net)}')"
        elif vk is not None and vk > 0:
            if va is not None and va <= vk:
                neden = f"katot '{_yaprak(katot.net)}' ({vk:g} V) rayında, anot '{_yaprak(anot.net)}' ({va:g} V)"
            elif va is None:
                # anot seri dirençle bir raya/toprağa gidiyor mu
                for r in _uye_parcalar(board, anot.net, haric=c.refdes):
                    if r.type != "Resistor":
                        continue
                    o = _diger_uc(r, anot.net)
                    vo = _net_gerilimi(board, o)
                    if vo is not None and vo <= vk:
                        neden = (f"katot '{_yaprak(katot.net)}' ({vk:g} V) rayında, anot {r.refdes} üzerinden "
                                 f"'{_yaprak(o)}' ({vo:g} V) — anot katottan yüksek olamaz")
                        break
        if neden:
            out.append(("warn", "led-reversed",
                        f"{c.refdes} ({c.value or 'LED'}) ters bağlı görünüyor: {neden} — LED hiç iletime "
                        "girmez; sembol/kılıf A-K yönünü denetleyin",
                        {"refs": [c.refdes], "nets": [anot.net, katot.net]}))
    out += _led_dusuk_ray(board, yonler)
    ters = [o for o in out if o[1] == "led-reversed"]
    if len(ters) > 1:
        out = [o for o in out if o[1] != "led-reversed"] + ters
        # aynı hatanın kopyaları tek satırda da özetlenir (kütüphane sembolü ters olabilir)
        refs = [o[3]["refs"][0] for o in ters]
        out.append(("warn", "led-reversed",
                    f"{len(ters)} LED ters bağlı görünüyor ({', '.join(refs[:12])}"
                    f"{' …' if len(refs) > 12 else ''}) — ortak kütüphane sembolünün A/K pinleri ters olabilir",
                    {"refs": refs[:30]}))
    return out


_LED_RENK = re.compile(r"(?:^|[_\- ])(G|GN|GRN|GREEN|B|BL|BLU|BLUE|W|WH|WHT|WHITE)(?:[_\- ]|$)", re.I)
_LED_RENK_SOZ = re.compile(r"\b(green|blue|white|ye[sş]il|mavi|beyaz)\b", re.I)
_LED_KIRMIZI = re.compile(r"\b(red|rd|ir|infra|k[ıi]rm[ıi]z[ıi]|amber|orange|yellow)\b|(?:^|_)R(?:_|$)", re.I)


def _led_dusuk_ray(board: Board, yonler: dict) -> list[tuple]:
    """Yeşil/mavi/beyaz LED ≤ 2.0 V raydan besleniyor: Vf (GaP yeşil ≈ 2.1 V,
    InGaN ≈ 2.8–3.2 V) ray geriliminden büyük, LED yanmaz. 3.3 V'taki yeşil
    LED'ler bilerek DIŞARIDA (GaP/InGaN ayrımı parça numarasından bilinmez —
    Antigravity incelemesi)."""
    out = []
    for ref, (a, k) in yonler.items():
        c = board.components[ref]
        deger = f"{c.value or ''} {c.extra.get('lib_part') or ''}"
        aciklama = c.description or ""
        if _LED_KIRMIZI.search(deger) or _LED_KIRMIZI.search(aciklama):
            continue
        if not (_LED_RENK.search(deger) or _LED_RENK_SOZ.search(deger + " " + aciklama)):
            continue
        # katot toprakta ya da tek dirençle toprağa (negatif ray/sürücü değil)
        if _net_gerilimi(board, k) != 0.0 and not any(
                r.type == "Resistor" and _net_gerilimi(board, _diger_uc(r, k) or "") == 0.0
                for r in _uye_parcalar(board, k, haric=ref)):
            continue
        kaynaklar = []
        va = _net_gerilimi(board, a)
        if va is not None:
            kaynaklar.append((a, va))
        for r in _uye_parcalar(board, a, haric=ref):
            o = _diger_uc(r, a) if r.type == "Resistor" else None
            vo = _net_gerilimi(board, o) if o else None
            if vo is not None:
                kaynaklar.append((o, vo))
        dusuk = [(n, v) for n, v in kaynaklar if 0 < v <= 2.0]
        if dusuk and not any(v > 2.0 for _n, v in kaynaklar):
            n, v = dusuk[0]
            out.append(("warn", "led-vf-rail",
                        f"{ref} ({c.value}) yeşil/mavi/beyaz LED '{_yaprak(n)}' ({v:g} V) rayından besleniyor — "
                        "ileri gerilimi (≈2.1–3.2 V) ray geriliminden büyük, LED yanmaz; daha yüksek bir "
                        "raydan sürün ya da düşük Vf'li (kırmızı) LED seçin",
                        {"refs": [ref], "nets": [n]}))
    return out


def guc_sembolu_takma(board: Board) -> list[tuple]:
    """Güç sembolünün üstünde yazan ad (Value) bağlandığı netten farklı: KiCad
    ≤7 güç netini sembolün gizli pin adından kurar. 'GND' sembolünün Value'su
    'SHIELD_OTG' yapılırsa şematikte ayrı bir blendaj neti görünür ama devre
    GND'ye bağlanır (benchmark h2_jn_l7: USB OTG blendajı L7 ferritini
    atlayıp doğrudan toprağa)."""
    out = []
    gruplar: dict[tuple, list[dict]] = {}
    for g in board.analysis.get("guc_sembolu_takma") or []:
        gruplar.setdefault((g["yazi"], g["net"]), []).append(g)
    for (yazi, net), gs in sorted(gruplar.items()):
        # +3.3V ↔ +3V3, ground ↔ GND: aynı ray, yalnız yazım farkı
        vy, vn = parse_voltage(yazi.lstrip("+")), parse_voltage(net.lstrip("+"))
        if (vy is not None and vy == vn) or (re.fullmatch(r"(?i)gnd|ground|0v|vss", yazi.strip())
                                              and re.fullmatch(r"(?i)gnd|ground|0v|vss", net.strip())):
            continue
        n = board.net(net)
        refs = sorted({r for r, _p in (n.connections if n else [])})
        out.append(("warn", "power-symbol-alias",
                    f"Şematikte '{yazi}' yazan {len(gs)} güç sembolü ({', '.join(g['sembol'] for g in gs[:4])}; "
                    f"{gs[0]['sayfa']}) aslında '{net}' netine bağlı — sembolün gizli pini '{gs[0]['pin']}'; "
                    f"KiCad ≤7 netin adını pinden alır, yazı yalnız etikettir. '{yazi}' ayrı bir net "
                    "olarak amaçlandıysa doğru güç sembolünü kullanın",
                    {"nets": [net], "refs": [g["sembol"] for g in gs][:8]}))
    return out


def numarasiz_parca(board: Board) -> list[tuple]:
    eksik = sorted(r for r in board.components if "?" in r)
    if not eksik:
        return []
    return [("warn", "unannotated",
             f"Numaralandırılmamış parçalar ({len(eksik)}): {', '.join(eksik[:10])}"
             + (" …" if len(eksik) > 10 else "") + " — şematik annotasyonu tamamlanmamış; BOM ve montaj "
             "listesinde bu parçalar ayırt edilemez (okuyucu her örneği R?, R?_2 … diye ayırır)",
             {"refs": eksik[:20]})]


def denetle(board: Board) -> list[tuple]:
    """(severity, id, mesaj, refs) listesi."""
    gruplar = seri_gruplar(board)
    out = []
    for fn in (lambda: yon_celiskisi(board, gruplar), lambda: kanal_caprazi(board),
               lambda: dp_aux_bias(board, gruplar), lambda: pcie_kuplaj(board),
               lambda: bolucu_sifir(board), lambda: sifir_ohm_strap_kisa(board), lambda: kilif_uyumsuz(board),
               lambda: pin_net_sinifi(board),
               lambda: ray_kisa_devresi(board), lambda: numarasiz_parca(board),
               lambda: fb_bolucu_yapisi(board), lambda: bootstrap_baglantisi(board),
               lambda: toprak_adasi(board), lambda: kaynaksiz_ray(board),
               lambda: mosfet_geri_besleme(board), lambda: ac_kuplaj_kutuplama(board),
               lambda: ayni_yaprak_net(board), lambda: tampon_yonu(board, gruplar),
               lambda: ddr_bayt_seridi(board), lambda: led_polaritesi(board),
               lambda: guc_sembolu_takma(board)):
        try:
            out += fn()
        except Exception as e:  # noqa: BLE001 — bir kural tüm denetimi düşürmesin
            board.warnings.append(f"bağlantı denetimi atlandı: {type(e).__name__}: {e}")
    return out
