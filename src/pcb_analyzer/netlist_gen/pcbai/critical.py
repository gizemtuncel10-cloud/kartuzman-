"""Kritik devre bilgileri — devre analizi Faz 10.

Mevcut analizler *komponent rolü* (pull-up, decoupling…) ve *blok* seviyesinde
kalır. Bu modül arıza/bakım/test açısından kritik olan **devre seviyesi
ağları** çıkarır — hepsi deterministik, netlist + değerlerden:

1. **Sonlandırma ağları** — RS-422/485/CAN 120 Ω, LVDS 100 Ω, seri kaynak
   sonlandırma, Thevenin/paralel sonlandırma. *Dizilmeyen (DNP) sonlandırma
   ayrıca işaretlenir* — hat sonu kartlarında en sık arıza sebebidir.
2. **Reset ağı** — reset kaynağı (supervisor/RC/buton) → hangi IC'lerin reset
   pinlerine gidiyor, pull-up ve gecikme elemanları (denetleyicinin CT
   pinindeki kondansatör dahil; IC veritabanında formül varsa tD hesabı).
3. **Saat ağacı** — osilatör/kristal/saat tamponu → beslediği IC pinleri.
4. **Strap / konfigürasyon pinleri** — pull-up/down ile sabitlenmiş IC pinleri
   (boot modu, adres seçimi, MSEL). Yanlış strap = kart açılmaz.
5. **Koruma elemanları** — TVS/ESD dizisi, sigorta/PTC, ters kutup diyodu,
   flyback diyodu (topoloji rolünden) ve korudukları netler/anahtar.
6. **Test noktaları** — TP/test pedleri hangi netlere erişim veriyor.
7. **Montaj seçenekleri** — aynı işlevin dizili/dizilmeyen alternatifleri
   (option resistor): kart varyantlarını gösterir.

Çıktı ``board.analysis["critical"]`` → board JSON ``critical`` bölümü.
"""
from __future__ import annotations

import re

from .classify import is_ic, refdes_prefix
from .model import Board
from .shorts import net_alias
from .topology import parse_r

# --- sonlandırma ---------------------------------------------------------
# Standart hat empedansları: değer → hangi arayüz (tolerans ±%20)
_TERMINATION_STD = [
    (120.0, "RS-485 / RS-422 / CAN (120 Ω hat sonu)"),
    (100.0, "LVDS / diferansiyel çift (100 Ω)"),
    (110.0, "MIL-STD-1553 / RS-422 (110 Ω)"),
    (75.0, "video / SDI koaksiyel (75 Ω)"),
    (50.0, "RF / yüksek hız tek uçlu (50 Ω)"),
]
_TERM_TOL = 0.10
# seri (kaynak) sonlandırma tipik aralığı
_SERIES_TERM_MIN, _SERIES_TERM_MAX = 10.0, 100.0

_DIFF_HINT = re.compile(
    r"(RS4[28][25]|RS485|CAN|LVDS|1553|SDI|USB|ETH|SATA|PCIE|DIFF)", re.I)
_CLK_HINT = re.compile(r"(CLK|CLOCK|OSC|XTAL|XO_|_XO|MHZ|SCLK|MCLK|REFCLK)", re.I)
_RESET_HINT = re.compile(r"(RESET|RST|NRST|MR\b|POR\b|WDOG|WATCHDOG)", re.I)
# strap/konfigürasyon pin adları
_STRAP_PIN = re.compile(
    r"^(MSEL|BOOT|CONFIG|CFG|MODE|ADDR?|A[0-2]$|SEL|OPT|ID[0-9]?|"
    r"PHYAD|STRAP|JP)", re.I)
# koruma elemanı tipleri
_PROT_PREFIX = {"F": "sigorta/PTC", "TVS": "TVS", "ZD": "zener/TVS",
                "SD": "diyot",
                "D": "diyot", "CD": "ESD dizisi", "VR": "varistör"}
_PROT_HINT = re.compile(r"(TVS|ESD|CLAMP|SUPPRESS|PTC|FUSE|VARISTOR|"
                        r"ZNR|SCH|SMAJ|SMBJ|PESD|RCLAMP|SP[0-9])", re.I)
_TESTPOINT_PREFIX = {"TP", "TEST", "MP", "J", "T"}
# supervisor / reset üreticisi olabilecek parça kategorileri
_SUPERVISOR_HINT = re.compile(
    r"(SUPERVIS|RESET|VSPV|PSEQ|POR\b|MAX6|MAX8|LTC29|TPS3|ADM70|MIC80|"
    r"STM6|CAT8)", re.I)


def _is_type(comp, tip: str, onek: str) -> bool:
    """Tip ya da (tip atanmamışsa) refdes öneki — CB kondansatör, ZD diyot gibi
    kurum adlandırmaları tipten tanınır."""
    return comp.type == tip if comp.type else refdes_prefix(comp.refdes) == onek


def _two_nets(comp) -> list[str]:
    ns = []
    for p in comp.pins:
        if p.net and p.net not in ns:
            ns.append(p.net)
    return ns


def _ensure_classes(board: Board) -> None:
    """Net sınıfları (power/ground/…) hazır değilse hesapla — bu modülün her
    public fonksiyonu tek başına da doğru çalışsın diye."""
    from .circuits import annotate_net_classes
    annotate_net_classes(board)


def _net_class(board: Board, name: str) -> str:
    net = board.net(name)
    return (net.net_class if net and net.net_class else "signal")


def _ic_pins_on_net(board: Board, net_name: str) -> list[dict]:
    """Bir nete bağlı entegre pinleri (refdes/pin/pin adı)."""
    net = board.net(net_name)
    if not net:
        return []
    out = []
    for refdes, pin in net.connections:
        comp = board.component(refdes)
        if comp is None or not is_ic(comp):
            continue
        p = next((x for x in comp.pins if str(x.pin) == str(pin)), None)
        out.append({"refdes": refdes, "pin": str(pin),
                    "pin_name": (p.name if p else None)})
    return out


# ---------------------------------------------------------------- 1) sonlandırma
_CIFT_EK = (("_P", "_N"), ("P", "N"), ("+", "-"), ("_H", "_L"), ("H", "L"), ("_POS", "_NEG"))


def _cift_mi(a: str, b: str) -> bool:
    """İki net adı yalnız son ekleriyle ayrılan bir diferansiyel çift mi?"""
    for x, y in _CIFT_EK:
        for p, q in ((a, b), (b, a)):
            if p.upper().endswith(x) and q.upper().endswith(y) and \
                    p[: -len(x)].upper() == q[: -len(y)].upper():
                return True
    return False


def _ayni_entegre(board: Board, a: str, b: str) -> bool:
    def icler(n):
        net = board.net(n)
        return {r for r, _p in (net.connections if net else [])
                if board.component(r) is not None and is_ic(board.component(r))}
    return bool(icler(a) & icler(b))


def find_terminations(board: Board) -> list[dict]:
    """Hat sonlandırma dirençlerini bulur (paralel/diferansiyel + seri)."""
    _ensure_classes(board)
    out: list[dict] = []
    grounds = {n for n in board.nets if _net_class(board, n) == "ground"}

    for comp in board.components.values():
        if not _is_type(comp, "Resistor", "R") or comp.pin_count != 2:
            continue
        ohm = parse_r(comp.value)
        if ohm is None or ohm <= 0.1:
            continue
        nets = _two_nets(comp)
        if len(nets) != 2:
            continue
        a, b = nets
        kind = std = None

        # diferansiyel sonlandırma: standart empedansa EN YAKIN eşleşme
        # (aralıklar çakışabilir: 100/110/120 → en yakını kazanır)
        best = None
        for value, label in _TERMINATION_STD:
            if abs(ohm - value) <= value * _TERM_TOL:
                d = abs(ohm - value)
                if best is None or d < best[0]:
                    best = (d, label)
        # Değeri hat empedansına yakın olmak tek başına yetmez: gate direnci,
        # pull, LED ve bölücü direnci gibi rolü belli olanlar sonlandırma
        # değildir. Diferansiyel sonlandırma ayrıca iki netin bir çift olmasını
        # (_P/_N, H/L, +/−), adında arayüz ipucu olmasını ya da iki ucun aynı
        # entegreye gitmesini ister.
        rol = (comp.role or "").lower()
        if best is not None and re.search(r"gate|pull|led|bölücü|akım ölç|şönt|bootstrap", rol):
            best = None
        if best is not None and a not in grounds and b not in grounds and \
                not (_DIFF_HINT.search(" ".join(nets)) or _cift_mi(a, b) or
                     _ayni_entegre(board, a, b)):
            best = None
        if best is not None:
            std = best[1]
            kind = ("diferansiyel" if a not in grounds and b not in grounds
                    else "paralel (hat-GND)")

        # seri (kaynak) sonlandırma: küçük direnç, iki uç da sinyal, biri IC
        # çıkışı — topology zaten 'seri-sonlandırma' rolü koyuyorsa güçlendir
        if kind is None and _SERIES_TERM_MIN <= ohm <= _SERIES_TERM_MAX:
            if a not in grounds and b not in grounds and \
                    "sonlandırma" in (comp.role or ""):
                kind, std = "seri (kaynak)", f"{ohm:g} Ω seri sonlandırma"

        if kind is None:
            continue
        hint = _DIFF_HINT.search(" ".join(nets))
        out.append({
            "refdes": comp.refdes,
            "value": comp.value,
            "ohm": ohm,
            "kind": kind,
            "standard": std,
            "nets": nets,
            "interface": hint.group(1).upper() if hint else None,
            "populated": bool(comp.populated),
            "note": (None if comp.populated else
                     "DİZİLMİYOR — hat sonlandırması YOK; yansıma/veri hatası "
                     "beklenir (hat sonu kartıysa takılmalı)"),
        })
    out.sort(key=lambda d: d["refdes"])
    return out


# ---------------------------------------------------------------- 2) reset ağı
def find_reset_network(board: Board) -> list[dict]:
    """Reset netleri: kaynağı, hedef IC'leri, pull-up ve gecikme elemanları."""
    _ensure_classes(board)
    out: list[dict] = []
    alias = net_alias(board)
    seen_nodes: set[str] = set()

    for name in sorted(board.nets):
        if not _RESET_HINT.search(name):
            continue
        node = alias.get(name, name)
        if node in seen_nodes:
            continue
        seen_nodes.add(node)
        members = sorted(n for n in board.nets if alias.get(n, n) == node)

        targets, sources, passives = [], [], []
        for net_name in members:
            net = board.net(net_name)
            if not net:
                continue
            for refdes, pin in net.connections:
                comp = board.component(refdes)
                if comp is None:
                    continue
                pref = refdes_prefix(refdes)
                if is_ic(comp):
                    p = next((x for x in comp.pins if str(x.pin) == str(pin)), None)
                    pin_name = (p.name if p else None) or ""
                    part = f"{comp.part_number or comp.manufacturer_pn or ''}"
                    entry = {"refdes": refdes, "pin": str(pin),
                             "pin_name": pin_name or None}
                    # supervisor/reset üreticisi mi, yoksa reset alan mı?
                    if _SUPERVISOR_HINT.search(part) or \
                            _SUPERVISOR_HINT.search(comp.type or "") or \
                            re.search(r"(RESET|RST|OUT)", pin_name, re.I) and \
                            _SUPERVISOR_HINT.search(part or comp.refdes):
                        sources.append(entry)
                    else:
                        targets.append(entry)
                elif pref in ("R", "C", "CB", "D", "SD", "ZD", "SW", "JP"):
                    passives.append({"refdes": refdes, "value": comp.value,
                                     "role": comp.role,
                                     "populated": bool(comp.populated)})
        if not targets and not sources:
            continue
        rc = [p for p in passives if refdes_prefix(p["refdes"]) in ("C", "CB")]
        rc += _gecikme_kondansatorleri(board, sources, {p["refdes"] for p in rc})
        pull = [p for p in passives
                if any(k in (p.get("role") or "") for k in ("pull-up", "pull-down"))]
        out.append({
            "nets": members,
            "sources": sources,
            "targets": targets,
            "pullups": pull,
            "delay_caps": rc,
            "note": ("Reset kaynağı bulunamadı — dış konnektör/manuel reset "
                     "olabilir" if not sources else None),
        })
    return out


# denetleyicinin reset gecikmesini ayarlayan pin (veri sayfası adı)
_GECIKME_PIN = re.compile(r"^(CT|CDLY|CD|TD|TIMER|DELAY|DLY|CRESET|RESET_?DLY)$", re.I)
# IC veritabanındaki gecikme formülü: "tD = CT(nF)/175 + 0.5 ms" ya da
# "tD(s) = CT(nF) / 175 + 0.5 × 10⁻³ s"
_TD_FORMUL = re.compile(
    r"t\s*D\s*(?:\(s\))?\s*=\s*C\s*T\s*\(nF\)\s*/\s*(\d+(?:[.,]\d+)?)\s*\+\s*"
    r"(\d+(?:[.,]\d+)?)\s*(ms|×\s*10⁻³\s*s)", re.I)


def _gecikme_formulu(board: Board, comp) -> tuple[float, float] | None:
    """(nF başına bölen, sabit ms) — yalnız IC veritabanı metninden."""
    from .circuits import ic_bilgisi, ic_metinleri
    for t in ic_metinleri(ic_bilgisi(board, comp)):
        m = _TD_FORMUL.search(t)
        if m:
            return float(m.group(1).replace(",", ".")), float(m.group(2).replace(",", "."))
    return None


def _gecikme_kondansatorleri(board: Board, sources: list[dict], gorulen: set) -> list[dict]:
    """Reset kaynağının (denetleyici) CT/zamanlama pinindeki toprak
    kondansatörleri; veritabanında formül varsa gecikme süresi hesaplanır."""
    from .topology import parse_c
    out: list[dict] = []
    for src in sources:
        comp = board.component(src["refdes"])
        if comp is None:
            continue
        for p in comp.pins:
            if not p.net or not _GECIKME_PIN.match((p.name or "").strip().lstrip("/")):
                continue
            net = board.net(p.net)
            for r, _q in (net.connections if net else []):
                c = board.component(r)
                if c is None or r in gorulen or refdes_prefix(r) not in ("C", "CB"):
                    continue
                if not any(_net_class(board, n) == "ground" for n in _two_nets(c)):
                    continue
                gorulen.add(r)
                e = {"refdes": r, "value": c.value, "role": c.role,
                     "populated": bool(c.populated), "pin": f"{comp.refdes}.{p.name}"}
                f = parse_c(c.value)
                fm = _gecikme_formulu(board, comp)
                if f and fm and c.populated:
                    nf = f * 1e9
                    e["t_gecikme_ms"] = round(nf / fm[0] * 1000 + fm[1], 3)
                    e["formul"] = f"tD = CT(nF)/{fm[0]:g} + {fm[1]:g} ms (IC veritabanı)"
                out.append(e)
    return out


# ---------------------------------------------------------------- 3) saat ağacı
def find_clock_tree(board: Board) -> list[dict]:
    """Saat kaynakları (kristal/osilatör/tampon) → besledikleri IC pinleri."""
    _ensure_classes(board)
    out: list[dict] = []
    for comp in board.components.values():
        pref = refdes_prefix(comp.refdes)
        is_osc = (comp.type in ("Crystal", "Oscillator")
                  or pref in ("Y", "X", "OSC")
                  or _CLK_HINT.search(comp.part_number or "")
                  or _CLK_HINT.search(comp.manufacturer_pn or ""))
        if not is_osc:
            continue
        consumers, clk_nets = [], []
        for p in comp.pins:
            if not p.net:
                continue
            cls = _net_class(board, p.net)
            if cls in ("power", "ground"):
                continue
            clk_nets.append(p.net)
            for tgt in _ic_pins_on_net(board, p.net):
                if tgt["refdes"] != comp.refdes:
                    consumers.append(tgt)
        if not clk_nets:
            continue
        # frekans: değer ya da parça numarasından (10MHZ, 133.33MHz…)
        freq = None
        for text in (comp.value, comp.part_number, comp.manufacturer_pn):
            m = re.search(r"(\d+(?:\.\d+)?)\s*(M|K)?HZ", (text or ""), re.I)
            if m:
                freq = f"{m.group(1)} {(m.group(2) or '').upper()}Hz".strip()
                break
        out.append({
            "refdes": comp.refdes,
            "type": comp.type,
            "part_number": comp.part_number or comp.manufacturer_pn,
            "frequency": freq,
            "nets": sorted(set(clk_nets)),
            "consumers": consumers,
            "consumer_count": len({c["refdes"] for c in consumers}),
            "populated": bool(comp.populated),
        })
    out.sort(key=lambda d: d["refdes"])
    return out


# ---------------------------------------------------------------- 4) strap pinleri
def find_straps(board: Board) -> list[dict]:
    """Pull-up/down ile sabitlenmiş IC konfigürasyon pinleri (boot/adres/mod)."""
    _ensure_classes(board)
    out: list[dict] = []
    for comp in board.components.values():
        if not is_ic(comp):
            continue
        for p in comp.pins:
            if not p.net:
                continue
            name = p.name or ""
            # çok işlevli pin adlarında ("RXD0/MODE0", "RX_CLK/PHYAD2") her
            # bölüm ayrı denenir — strap işlevi çoğu zaman ikinci addadır
            if not any(_STRAP_PIN.match(x.strip()) for x in re.split(r"[/|,]", name) if x.strip()):
                continue
            cls = _net_class(board, p.net)
            level = None
            if cls == "power":
                level = "1 (yüksek — güç rail’ine bağlı)"
            elif cls == "ground":
                level = "0 (düşük — GND'ye bağlı)"
            else:
                # pull direnci üzerinden mi sabitlenmiş? Dizili olan çekme
                # belirler; hepsi dizilmiyorsa (DNP) seviye TANIMSIZDIR.
                net = board.net(p.net)
                dizili, dizilmeyen = [], []
                for refdes, _pin in (net.connections if net else []):
                    rc = board.component(refdes)
                    if rc is None or not _is_type(rc, "Resistor", "R"):
                        continue
                    role = rc.role or ""
                    # bölücü kolu da çekmedir: strap pininde üst kol = yukarı, alt kol = aşağı
                    yon = ("1" if ("pull-up" in role or "bölücü üst" in role) else
                           "0" if ("pull-down" in role or "bölücü alt" in role) else None)
                    if yon is None:
                        continue
                    (dizili if rc.populated else dizilmeyen).append((yon, rc, refdes))
                if dizili:
                    yon, rc, refdes = dizili[0]
                    level = (f"{yon} (pull-{'up' if yon == '1' else 'down'} {rc.value or ''} "
                             f"{refdes})").replace("  ", " ")
                elif dizilmeyen:
                    level = ("tanımsız (" + ", ".join(r for _y, _c, r in dizilmeyen)
                             + " — DİZİLMİYOR!)")
            if level is None:
                continue
            out.append({
                "refdes": comp.refdes,
                "pin": str(p.pin),
                "pin_name": name,
                "net": p.net,
                "level": level,
                "part_number": comp.part_number or comp.manufacturer_pn,
            })
    out.sort(key=lambda d: (d["refdes"], d["pin"]))
    return out


# ---------------------------------------------------------------- 5) koruma
# topoloji rolünden koruma görevi (rol devre bağlantısından çıkarılmıştır:
# seri diyot konnektör → ray, bobine ters paralel diyot, toprağa kenetleyici)
_PROT_ROLE = (
    ("ters polarite", "ters polarite (seri diyot)"),
    ("flyback", "flyback (endüktif yük kenetleme)"),
    ("TVS/ESD", "TVS/ESD kenetleme"),
    ("zener diyot", "zener kenetleme"),
)


def _rol_korumasi(comp) -> str | None:
    rol = comp.role or ""
    for bas, tur in _PROT_ROLE:
        if rol.startswith(bas) and (bas != "zener diyot" or "kenetler" in rol):
            return tur
    return None


def find_protection(board: Board) -> list[dict]:
    """TVS/ESD/sigorta/varistör, ters polarite ve flyback diyotları ile
    korudukları netler (ve flyback'te koruduğu anahtar)."""
    _ensure_classes(board)
    out: list[dict] = []
    for comp in board.components.values():
        pref = refdes_prefix(comp.refdes)
        text = " ".join(filter(None, [comp.part_number, comp.manufacturer_pn,
                                      comp.value, comp.type]))
        hit = _PROT_HINT.search(text)
        rol_turu = _rol_korumasi(comp)
        if pref not in _PROT_PREFIX and not hit and not rol_turu:
            continue
        # normal sinyal diyotlarını eleme: D/SD öneki yalnız koruma ipucu ya da
        # bağlantıdan çıkan koruma rolü varsa
        if pref in ("D", "SD") and not hit and not rol_turu:
            continue
        nets = [n for n in _two_nets(comp)
                if _net_class(board, n) != "ground"]
        if not nets:
            continue
        if rol_turu:
            kind = rol_turu
        else:
            kind = (_PROT_PREFIX.get(pref) or "koruma")
            if hit:
                kind = f"{kind} ({hit.group(1).upper()})"
        e = {
            "refdes": comp.refdes,
            "kind": kind,
            "part_number": comp.part_number or comp.manufacturer_pn,
            "protected_nets": sorted(nets),
            "populated": bool(comp.populated),
        }
        if rol_turu and rol_turu.startswith("flyback"):
            # bobin ucundaki anahtar (transistör) gerilim sıçramasından korunur
            anahtar = sorted({r for n in nets if _net_class(board, n) != "power"
                              for r, _p in (board.net(n).connections if board.net(n) else [])
                              if board.component(r) is not None
                              and board.component(r).type == "Transistor"})
            if anahtar:
                e["korunan_anahtar"] = anahtar
        out.append(e)
    out.sort(key=lambda d: d["refdes"])
    return out


# ---------------------------------------------------------------- 6) test noktaları
def find_test_points(board: Board) -> list[dict]:
    """Test noktaları / ölçüm pedleri → eriştikleri net ve o netin sınıfı."""
    _ensure_classes(board)
    out: list[dict] = []
    for comp in board.components.values():
        pref = refdes_prefix(comp.refdes)
        if pref not in _TESTPOINT_PREFIX:
            continue
        # J/konnektör yalnız tek pinliyse test noktası sayılır; T ön eki
        # transformatöre de verilir — yalnız TestPoint tipindeyse alınır
        if pref == "J" and comp.pin_count > 1:
            continue
        if pref == "T" and comp.type != "TestPoint":
            continue
        for p in comp.pins:
            if not p.net:
                continue
            out.append({"refdes": comp.refdes, "net": p.net,
                        "net_class": _net_class(board, p.net)})
    out.sort(key=lambda d: d["refdes"])
    return out


# ---------------------------------------------------------------- 7) montaj seçenekleri
def find_assembly_options(board: Board) -> list[dict]:
    """Dizilmeyen (DNP) parçalar — kart varyantı/opsiyon bilgisi.

    Aynı neti paylaşan dizili bir alternatif varsa 'seçenek çifti' olarak
    işaretlenir (option resistor): hangi seçeneğin aktif olduğunu gösterir.
    """
    dnp = [c for c in board.components.values() if not c.populated]
    out: list[dict] = []
    for comp in dnp:
        nets = _two_nets(comp)
        alternatives = []
        for other in board.components.values():
            if other.refdes == comp.refdes or not other.populated:
                continue
            if refdes_prefix(other.refdes) != refdes_prefix(comp.refdes):
                continue
            shared = set(nets) & set(_two_nets(other))
            if shared:
                alternatives.append({"refdes": other.refdes,
                                     "value": other.value,
                                     "shared_nets": sorted(shared)})
        out.append({
            "refdes": comp.refdes,
            "type": comp.type,
            "value": comp.value,
            "nets": nets,
            "dnp_note": comp.dnp_note,
            "active_alternative": alternatives or None,
        })
    out.sort(key=lambda d: d["refdes"])
    return out


# ---------------------------------------------------------------- toplu analiz
def analyze_critical(board: Board) -> dict:
    """Tüm kritik devre bilgilerini çıkarır; ``analysis['critical']``e yazar."""
    from .circuits import annotate_net_classes
    annotate_net_classes(board)

    terminations = find_terminations(board)
    resets = find_reset_network(board)
    clocks = find_clock_tree(board)
    straps = find_straps(board)
    protection = find_protection(board)
    testpoints = find_test_points(board)
    options = find_assembly_options(board)

    warnings: list[str] = []
    for t in terminations:
        if not t["populated"]:
            warnings.append(
                f"{t['refdes']} ({t['value']}, {t['standard']}) DİZİLMİYOR — "
                f"{' / '.join(t['nets'])} hattı sonlandırılmamış")
    for c in clocks:
        if not c["populated"]:
            warnings.append(f"{c['refdes']} saat kaynağı DİZİLMİYOR — "
                            f"{c['consumer_count']} entegre saatsiz kalır")
        elif c["consumer_count"] == 0:
            warnings.append(f"{c['refdes']} saat kaynağının tükettiği entegre "
                            f"bulunamadı (net adı/bağlantı kontrol edilmeli)")
    for r in resets:
        if r.get("note"):
            warnings.append(f"{', '.join(r['nets'])}: {r['note']}")
    for p in protection:
        if not p["populated"]:
            warnings.append(f"{p['refdes']} koruma elemanı ({p['kind']}) "
                            f"DİZİLMİYOR — {', '.join(p['protected_nets'])} korumasız")
    for s in straps:
        if "DİZİLMİYOR" in s["level"]:
            warnings.append(f"{s['refdes']}.{s['pin']} ({s['pin_name']}) strap "
                            f"direnci dizilmiyor — pin serbest, açılış hatası riski")

    result = {
        "terminations": terminations,
        "reset_network": resets,
        "clock_tree": clocks,
        "straps": straps,
        "protection": protection,
        "test_points": testpoints,
        "assembly_options": options,
        "summary": {
            "termination_count": len(terminations),
            "termination_dnp": sum(1 for t in terminations if not t["populated"]),
            "reset_net_count": len(resets),
            "clock_source_count": len(clocks),
            "strap_count": len(straps),
            "protection_count": len(protection),
            "test_point_count": len(testpoints),
            "dnp_count": len(options),
        },
        "warnings": warnings,
    }
    board.analysis["critical"] = result
    return result
