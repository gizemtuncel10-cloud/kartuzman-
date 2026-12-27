"""Op-amp / karşılaştırıcı katı tanıma — devre analizi Faz 10.

Bir op-amp'ın NE İŞ YAPTIĞI parça numarasında değil, **geri besleme yolunda**
yazılıdır: çıkış eksi girişe bir dirençle dönüyorsa yükselteç, kondansatörle
dönüyorsa entegratör, doğrudan dönüyorsa izleyici, hiç dönmüyorsa
karşılaştırıcıdır. Bu modül o yolu netlist'ten okur ve **sayıyı da hesaplar**
(kazanç, kesim frekansı, eşik gerilimi).

Tanınan kalıplar (ilk eşleşen kazanır):

* ``voltage_follower`` — çıkış doğrudan IN−'e (kazanç ×1, tampon)
* ``inverting_amp`` — Rf (OUT↔IN−) + Rin (IN−↔kaynak), IN+ referansta:
  kazanç ``−Rf/Rin``
* ``summing_amp`` — aynı kalıp ama IN−'de birden çok giriş direnci
* ``non_inverting_amp`` — Rf (OUT↔IN−) + Rg (IN−↔GND), sinyal IN+'ta:
  kazanç ``1 + Rf/Rg``
* ``difference_amp`` — IN−'de Rin, IN+'ta kaynak+GND bölücüsü (fark alıcı)
* ``integrator`` — geri beslemede yalnız C: ``τ = Rin·Cf``
* ``active_low_pass`` — geri beslemede R ∥ C: ``fc = 1/(2π·Rf·Cf)``
* ``transimpedance`` — geri beslemede Rf, IN−'de giriş direnci YOK
  (foto-diyot/akım girişi): ``Vout = −Iin·Rf``
* ``schmitt_trigger`` — geri besleme IN+'a (pozitif): histerezisli eşik
* ``comparator`` — hiç geri besleme yok: açık çevrim eşik karşılaştırma

Pin rolleri (IN+/IN−/OUT) pin ADINDAN okunur; ad netlist'ten ya da IC bilgi
veritabanı künyesinden gelir (``pintypes.fill_pin_identity``). **Pin adı yoksa
cihaz analiz edilmez** — numara tahminiyle kanal uydurulmaz; bu durum
``coverage`` altında raporlanır.

Sayısal sonuçlar ``net_values``/``simulation`` DC çözümünden beslenir:
IN+'taki referans gerilimi çözülmüşse karşılaştırıcı eşiği ve Schmitt
histerezisi gerçek voltlarla yazılır.

Çıktı: ``board.analysis["opamps"]`` → board JSON ``opamps`` bölümü.
Bulunan kat, bloklara da işlenir (``circuits[].details.opamp_stages``) ve
kullanılan pasiflere rol yazılır ("U3A geri besleme direnci — kazanç ×11").
"""
from __future__ import annotations

import math
import re

from .circuits import annotate_net_classes
from .classify import is_ic, part_key
from .model import Board, Component
from .power import parse_voltage
from .topology import is_generic_role, parse_c, parse_r

# op-amp/karşılaştırıcı sayılan parça tipleri (classify) — tip yoksa pin
# adlarından (IN+/IN−/OUT üçlüsü) de tanınır
_ANALOG_TYPES = {"OpAmp", "Comparator"}
# karşılaştırıcı parça numarası kalıpları (classify bunları OpAmp'a sokar;
# açık kolektör çıkışlı olduklarından ayrı etiketlenirler). IC veritabanında
# kaydı olan parçada kategori kazanır; kalıp yalnız kayıt yoksa kullanılır.
# Aileler dar tutulur: LMV321/LMV358 (LMV3xx op-amp) ve TLV333/TLV316/TLV365
# (TLV3 + 2 hane, op-amp) karşılaştırıcı DEĞİLDİR; karşılaştırıcılar LMV331/
# LMV339/LMV393/LMV7219/LMV76x, TLV3 + 3 hane (TLV3011, TLV3201, TLV3501 …),
# TLV17xx/TLV70xx'tir.
_COMPARATOR_PAT = re.compile(
    r"LM(?:111|211|311|139|239|339|2901|193|293|393|2903|319|397)(?!\d)|"
    r"LMV(?:331|339|393|7219|72[3-7]\d|76[12])(?!\d)|"
    r"TLV(?:3\d{3}|17\d\d|70[1-4]1|7211)(?!\d)|TL(?:331|3016|3116)(?!\d)|"
    r"MAX9\d\d(?!\d)|MCP65\d\d|ADCMP\d|NCS2[2-5]\d\d", re.I)
_KAT_KARSILASTIRICI = re.compile(r"karşılaştırıcı|karsilastirici|comparator", re.I)
_KAT_OPAMP = re.compile(r"op-?amp|işlemsel yükselteç|islemsel yukseltec|operational amplifier",
                        re.I)


def comparator_mu(board: Board, comp: Component) -> bool:
    """Karşılaştırıcı mı? Önce IC veritabanı kategorisi, kayıt yoksa tip ve
    parça numarası kalıbı (dar aile listesi)."""
    from .circuits import ic_kategori
    kat = ic_kategori(board, comp)
    if kat:
        if _KAT_KARSILASTIRICI.search(kat):
            return True
        if _KAT_OPAMP.search(kat):
            return False
    return comp.type == "Comparator" or \
        bool(_COMPARATOR_PAT.search(part_key(comp) or ""))

# Kanal ayracı YALNIZ ardından kanal işareti geliyorsa yenir; aksi halde
# "IN-" adındaki eksi kutup işareti ayraç sanılıp yutulurdu.
_OUT_RE = re.compile(r"^V?OUT(?:PUT)?(?:[_\-]?([A-D]|\d))?$")
_IN_RE = re.compile(
    r"^([+\-]?)(?:V?IN(?:PUT)?|NONINV|INV)(?:[_\-]?([A-D]|\d))?([+\-]?)$")
_NONINV_RE = re.compile(r"NONINV")
_INV_RE = re.compile(r"^INV|[_\-]INV")
# ad sonundaki P/N kutup harfi (INP / INA_N / VINP) → +/−
_POL_SUFFIX = re.compile(r"^(.*?IN[A-D0-9_\-]*?)([PN])$")

_MAX_INPUTS = 8         # toplayıcı yükselteçte listelenen giriş sayısı


def _norm_pin_name(name: str | None) -> str:
    txt = str(name or "").strip().upper().replace(" ", "")
    if not txt:
        return ""
    m = _POL_SUFFIX.match(txt)
    if m and not txt.endswith(("PUT",)):
        txt = m.group(1) + ("+" if m.group(2) == "P" else "-")
    return txt


def pin_role(name: str | None) -> tuple[str, str | None] | None:
    """Pin adı → ``(rol, kanal)``; rol: ``in_p`` / ``in_n`` / ``out``.

    Kanal çok kanallı parçalarda A/B/C/D ya da 1/2/3/4 (``OUTA``, ``IN2+``);
    tek kanallıda ``None``.
    """
    txt = _norm_pin_name(name)
    if not txt:
        return None
    m = _OUT_RE.match(txt)
    if m:
        return "out", m.group(1)
    m = _IN_RE.match(txt)
    if not m:
        return None
    sign = m.group(1) or m.group(3)
    if not sign:
        if _NONINV_RE.search(txt):
            sign = "+"
        elif _INV_RE.search(txt):
            sign = "-"
    if sign == "+":
        return "in_p", m.group(2)
    if sign == "-":
        return "in_n", m.group(2)
    return None


# ------------------------------------------------------------ ağ yardımcıları
class _Passives:
    """İki uçlu pasiflerin net çiftine göre dizini (R / C / L)."""

    def __init__(self, board: Board):
        self.by_pair: dict[frozenset, list[Component]] = {}
        self.by_net: dict[str, list[Component]] = {}
        for comp in board.components.values():
            if comp.type not in ("Resistor", "Capacitor", "Inductor",
                                 "FerriteBead"):
                continue
            if not comp.populated:            # DNP → yok sayılır
                continue
            nets = []
            for p in comp.pins:
                if p.net and p.net not in nets:
                    nets.append(p.net)
            if len(nets) != 2:
                continue
            self.by_pair.setdefault(frozenset(nets), []).append(comp)
            for n in nets:
                self.by_net.setdefault(n, []).append(comp)

    def between(self, a: str, b: str, kind: str | None = None) -> list[Component]:
        out = self.by_pair.get(frozenset((a, b)), [])
        if kind:
            out = [c for c in out if c.type == kind]
        return sorted(out, key=lambda c: c.refdes)

    def on(self, net: str, kind: str | None = None) -> list[Component]:
        out = self.by_net.get(net, [])
        if kind:
            out = [c for c in out if c.type == kind]
        return sorted(out, key=lambda c: c.refdes)

    @staticmethod
    def other_net(comp: Component, net: str) -> str | None:
        for p in comp.pins:
            if p.net and p.net != net:
                return p.net
        return None


def _fmt_r(comp: Component) -> str:
    return f"{comp.refdes} ({comp.value})" if comp.value else comp.refdes


def _r_of(comp: Component) -> float | None:
    return parse_r(comp.value)


def _c_of(comp: Component) -> float | None:
    return parse_c(comp.value)


def _round(x: float | None, digits: int = 4) -> float | None:
    return None if x is None else float(f"{x:.{digits}g}")


def _fmt_freq(hz: float) -> str:
    if hz >= 1e6:
        return f"{hz / 1e6:.3g} MHz"
    if hz >= 1e3:
        return f"{hz / 1e3:.3g} kHz"
    return f"{hz:.3g} Hz"


CONFIG_LABELS = {
    "voltage_follower": "Gerilim izleyici (tampon, ×1)",
    "inverting_amp": "Evirici yükselteç",
    "non_inverting_amp": "Evirmeyen yükselteç",
    "summing_amp": "Toplayıcı (evirici) yükselteç",
    "difference_amp": "Fark yükselteci",
    "integrator": "Entegratör",
    "active_low_pass": "Aktif alçak geçiren süzgeç",
    "transimpedance": "Transempedans (akım→gerilim)",
    "schmitt_trigger": "Schmitt tetikleyici (histerezisli eşik)",
    "comparator": "Karşılaştırıcı (açık çevrim eşik)",
    "unknown": "Çözülemedi",
}


# ------------------------------------------------------------- kanal analizi
def _analyze_channel(board: Board, comp: Component, ch: dict, pas: _Passives,
                     ground: set[str], power: set[str],
                     volts: dict[str, float]) -> dict:
    """Tek kanalın (IN+/IN−/OUT) topolojisini çözer."""
    out_net, inn, inp = ch["out"], ch["in_n"], ch["in_p"]
    name = f"{comp.refdes}{ch['channel']}" if ch["channel"] else comp.refdes
    entry: dict = {
        "channel": ch["channel"],
        "name": name,
        "pins": {k: v for k, v in ch["pins"].items()},
        "nets": {"in_p": inp, "in_n": inn, "out": out_net},
        "config": "unknown",
        "elements": {},
        "warnings": [],
    }
    if not (out_net and inn and inp):
        missing = [k for k in ("in_p", "in_n", "out") if not entry["nets"][k]]
        entry["warnings"].append(
            "eksik bağlantı: " + ", ".join(missing) + " nete bağlı değil")
        return entry

    # --- geri besleme yolu: OUT ↔ IN−
    if out_net == inn:
        entry["config"] = "voltage_follower"
        entry["gain"] = {"v_per_v": 1.0, "db": 0.0,
                         "formula": "çıkış doğrudan IN−'e (birim kazanç)"}
        entry["evidence"] = f"OUT ve IN− aynı net ({out_net})"
        return entry

    fb_r = pas.between(out_net, inn, "Resistor")
    fb_c = pas.between(out_net, inn, "Capacitor")
    pos_fb_r = pas.between(out_net, inp, "Resistor")

    # IN−'e bağlı diğer elemanlar: GND'ye giden (Rg) ve kaynaktan gelen (Rin)
    rg = []          # IN− → GND
    rin = []         # IN− → sinyal kaynağı
    cin = []
    for c in pas.on(inn):
        if c in fb_r or c in fb_c:
            continue
        other = pas.other_net(c, inn)
        if other is None:
            continue
        if c.type == "Resistor":
            (rg if other in ground else rin).append((c, other))
        elif c.type == "Capacitor" and other not in ground:
            cin.append((c, other))

    # IN+ ucu: referans mı, sinyal mi?
    inp_ref_v = volts.get(inp)
    if inp_ref_v is None and inp in power:
        inp_ref_v = parse_voltage(inp)
    inp_is_ref = inp in ground or (inp_ref_v is not None and inp in power)
    inp_divider = [c for c in pas.on(inp, "Resistor")
                   if pas.other_net(c, inp) in ground or
                   pas.other_net(c, inp) in power]
    if inp_ref_v is not None and len(inp_divider) >= 2:
        inp_is_ref = True

    def _fb_note() -> str:
        parts = [_fmt_r(c) for c in fb_r + fb_c]
        return ", ".join(parts)

    # --- 1) hiç negatif geri besleme yok → karşılaştırıcı / Schmitt
    if not fb_r and not fb_c:
        if pos_fb_r:
            entry["config"] = "schmitt_trigger"
            entry["elements"]["r_hyst"] = [_fmt_r(c) for c in pos_fb_r]
            entry["evidence"] = (f"geri besleme IN+'a ({_fmt_r(pos_fb_r[0])}) — "
                                 "pozitif geri besleme = histerezis")
            _schmitt_numbers(entry, pas, inp, out_net, ground, power, volts,
                             pos_fb_r)
        else:
            entry["config"] = "comparator"
            entry["evidence"] = ("OUT ile IN− arasında geri besleme elemanı yok "
                                 "— açık çevrim")
            if inp_divider:
                entry["elements"]["r_bias"] = [_fmt_r(c) for c in inp_divider]
            if inp_ref_v is not None:
                entry["reference_v"] = _round(inp_ref_v)
                entry["evidence"] += (f"; eşik IN+ = {inp_ref_v:g} V "
                                      f"({inp})")
            elif inp_divider:
                entry["warnings"].append(
                    "IN+ eşiği bölücüden geliyor ama gerilim çözülemedi "
                    "(direnç değeri ya da rail gerilimi bilinmiyor)")
        if pas.on(out_net, "Resistor") and any(
                pas.other_net(c, out_net) in power
                for c in pas.on(out_net, "Resistor")):
            entry["elements"]["pullup"] = [
                _fmt_r(c) for c in pas.on(out_net, "Resistor")
                if pas.other_net(c, out_net) in power]
            entry["notes"] = ["çıkışta güç rail’ine direnç var — açık kolektör/"
                              "drain çıkış pull-up'ı olabilir"]
        return entry

    # --- 2) geri beslemede yalnız kondansatör → entegratör
    if fb_c and not fb_r:
        entry["config"] = "integrator"
        entry["elements"]["cf"] = [_fmt_r(c) for c in fb_c]
        cf = _c_of(fb_c[0])
        if rin:
            r_comp, src = rin[0]
            entry["elements"]["rin"] = [_fmt_r(r_comp)]
            entry["source_net"] = src
            rv = _r_of(r_comp)
            if rv and cf:
                tau = rv * cf
                entry["time_constant_s"] = _round(tau)
                entry["unity_gain_hz"] = _round(1.0 / (2 * math.pi * tau))
                entry["evidence"] = (
                    f"geri beslemede C ({_fmt_r(fb_c[0])}), girişte R "
                    f"({_fmt_r(r_comp)}) → τ = {tau:.3g} s, birim kazanç "
                    f"frekansı {_fmt_freq(1.0 / (2 * math.pi * tau))}")
        if "evidence" not in entry:
            entry["evidence"] = f"geri beslemede yalnız kondansatör: {_fb_note()}"
            entry["warnings"].append(
                "giriş direnci bulunamadı — zaman sabiti hesaplanamadı")
        return entry

    # --- 3) geri beslemede R (+ varsa paralel C)
    rf = fb_r[0]
    rf_v = _r_of(rf)
    entry["elements"]["rf"] = [_fmt_r(c) for c in fb_r]
    if fb_c:
        entry["elements"]["cf"] = [_fmt_r(c) for c in fb_c]

    if len(fb_r) > 1:
        entry["warnings"].append(
            "geri besleme yolunda birden çok direnç var — ilki (%s) esas "
            "alındı" % rf.refdes)

    # 3a) transempedans: IN−'de giriş direnci yok, doğrudan akım kaynağı
    if not rin and not rg:
        entry["config"] = "transimpedance"
        entry["evidence"] = (f"geri beslemede {_fmt_r(rf)}, IN−'de giriş "
                             "direnci yok — akım girişi (foto-diyot vb.)")
        if rf_v:
            entry["transimpedance_ohm"] = _round(rf_v)
            entry["gain"] = {"formula": f"Vout = −Iin × {rf.value or '?'}"}
        return entry

    # 3b) evirmeyen: IN−'de GND'ye giden Rg var, sinyal IN+'ta
    # 3c) evirici / toplayıcı: IN−'de kaynaktan gelen Rin(ler) var
    if rin and not (rg and not inp_is_ref):
        srcs = [(c, n) for c, n in rin][:_MAX_INPUTS]
        entry["elements"]["rin"] = [_fmt_r(c) for c, _ in srcs]
        entry["source_nets"] = [n for _, n in srcs]
        gains = []
        for c, n in srcs:
            rv = _r_of(c)
            gains.append({"net": n, "resistor": c.refdes,
                          "gain": _round(-rf_v / rv) if (rf_v and rv) else None})
        if len(srcs) > 1:
            entry["config"] = "summing_amp"
            entry["input_gains"] = gains
            entry["evidence"] = (
                f"{len(srcs)} giriş direnci IN−'de, geri besleme {_fmt_r(rf)} "
                "— evirici toplayıcı")
        else:
            # IN+'ta kaynak + GND bölücüsü varsa fark yükselteci
            inp_src = [c for c in pas.on(inp, "Resistor")
                       if pas.other_net(c, inp) not in ground
                       and pas.other_net(c, inp) != out_net]
            inp_gnd = [c for c in pas.on(inp, "Resistor")
                       if pas.other_net(c, inp) in ground]
            if inp_src and inp_gnd:
                entry["config"] = "difference_amp"
                entry["elements"]["r_inp"] = [_fmt_r(c) for c in inp_src + inp_gnd]
                entry["evidence"] = (
                    f"IN−'de {_fmt_r(srcs[0][0])}, IN+'ta kaynak+GND bölücüsü "
                    f"({', '.join(_fmt_r(c) for c in inp_src + inp_gnd)}) — "
                    "fark alıcı")
            else:
                entry["config"] = "inverting_amp"
                entry["evidence"] = (
                    f"geri besleme {_fmt_r(rf)}, girişte {_fmt_r(srcs[0][0])} "
                    f"({srcs[0][1]}), IN+ referansta")
            rv = _r_of(srcs[0][0])
            if rf_v and rv:
                g = (rf_v / rv) if entry["config"] == "difference_amp" \
                    else -(rf_v / rv)
                entry["gain"] = {
                    "v_per_v": _round(g), "db": _round(20 * math.log10(abs(g)))
                    if g else None,
                    "formula": (f"{'' if g > 0 else '−'}Rf/Rin = "
                                f"{rf.value or '?'}/{srcs[0][0].value or '?'}")}
    elif rg:
        rg_comp, _ = rg[0]
        entry["config"] = "non_inverting_amp"
        entry["elements"]["rg"] = [_fmt_r(c) for c, _ in rg]
        entry["source_nets"] = [inp]
        rgv = _r_of(rg_comp)
        entry["evidence"] = (f"geri besleme {_fmt_r(rf)}, IN−'den toprağa "
                             f"{_fmt_r(rg_comp)}, sinyal IN+'ta ({inp})")
        if rf_v and rgv:
            g = 1.0 + rf_v / rgv
            entry["gain"] = {"v_per_v": _round(g),
                             "db": _round(20 * math.log10(g)),
                             "formula": (f"1 + Rf/Rg = 1 + {rf.value or '?'}/"
                                         f"{rg_comp.value or '?'}")}
    else:
        entry["config"] = "inverting_amp"
        entry["evidence"] = f"geri besleme {_fmt_r(rf)}; giriş yolu çözülemedi"
        entry["warnings"].append(
            "IN−'de giriş/kazanç direnci bulunamadı — kazanç hesaplanamadı")

    # geri beslemede R ∥ C → aktif alçak geçiren süzgeç
    if fb_c and rf_v:
        cf = _c_of(fb_c[0])
        if cf:
            fc = 1.0 / (2 * math.pi * rf_v * cf)
            entry["cutoff_hz"] = _round(fc)
            entry["evidence"] += (f"; geri beslemede C ({_fmt_r(fb_c[0])}) "
                                  f"paralel → fc = {_fmt_freq(fc)}")
            if entry["config"] in ("inverting_amp", "non_inverting_amp",
                                   "summing_amp"):
                entry["config"] = "active_low_pass"
    return entry


def _schmitt_numbers(entry: dict, pas: _Passives, inp: str, out_net: str,
                     ground: set[str], power: set[str],
                     volts: dict[str, float], pos_fb_r: list) -> None:
    """Schmitt tetikleyicide üst/alt eşik — bölücü dirençler biliniyorsa."""
    r_h = _r_of(pos_fb_r[0])
    r_top = r_bot = None
    for c in pas.on(inp, "Resistor"):
        if c in pos_fb_r:
            continue
        other = pas.other_net(c, inp)
        if other in ground:
            r_bot = c
        elif other in power:
            r_top = c
    if not (r_h and r_top and r_bot):
        return
    rt, rb = _r_of(r_top), _r_of(r_bot)
    v_rail = None
    for c in (r_top,):
        other = pas.other_net(c, inp)
        v_rail = volts.get(other) or parse_voltage(other or "")
    if not (rt and rb and v_rail):
        return
    # çıkış HIGH ≈ v_rail, LOW ≈ 0 kabul: IN+ üç dirençli düğüm
    g_t, g_b, g_h = 1 / rt, 1 / rb, 1 / r_h
    v_high = (g_t * v_rail + g_h * v_rail) / (g_t + g_b + g_h)
    v_low = (g_t * v_rail) / (g_t + g_b + g_h)
    entry["thresholds"] = {
        "v_upper": _round(v_high), "v_lower": _round(v_low),
        "hysteresis_v": _round(v_high - v_low),
        "assumption": (f"çıkış salınımı 0–{v_rail:g} V kabul edildi "
                       f"({r_top.refdes}/{r_bot.refdes} bölücü, "
                       f"{pos_fb_r[0].refdes} histerezis)"),
    }
    entry["elements"]["r_bias"] = [_fmt_r(r_top), _fmt_r(r_bot)]


# ------------------------------------------------------------- cihaz tarama
# KiCad'in genel op-amp sembolleri (Amplifier_Operational:*) pinleri yalnız
# '+', '-' ve '~' (çıkış; okuyucu adsız saklar) diye adlandırır; kanal harfi
# yoktur. Kanal, endüstri standardı çok kanallı pin dizilimlerinden bulunur
# (TL072/LM358/MCP6002: 1-2-3 / 7-6-5; TL074/LM324: + 8-9-10 / 14-13-12).
_STD_KANAL = {
    2: {"1": "A", "2": "A", "3": "A", "7": "B", "6": "B", "5": "B"},
    4: {"1": "A", "2": "A", "3": "A", "7": "B", "6": "B", "5": "B",
        "8": "C", "9": "C", "10": "C", "14": "D", "13": "D", "12": "D"},
}


def _cip_rolu(pin) -> tuple[str, str | None] | None:
    txt = str(pin.name or "").strip()
    if txt == "+":
        return "in_p", None
    if txt == "-":
        return "in_n", None
    if not txt and (pin.pintype or "") == "output":
        return "out", None
    return pin_role(pin.name)


def _channels_of(comp: Component) -> tuple[list[dict], int]:
    """Parçanın kanallarını pin adlarından kurar → (kanallar, adlı pin sayısı)."""
    chans: dict[str | None, dict] = {}
    named = 0
    roller = [(pin, _cip_rolu(pin)) for pin in comp.pins]
    cikis = sum(1 for _pin, r in roller if r and r[0] == "out")
    ciplak = any(r and r[1] is None for _pin, r in roller)
    # kanalsız ('+'/'-') pin varsa ve parça çok kanallıysa standart dizilim
    # bütün pinlere uygulanır (OUT1 + '-' karışık adlandırmada kanallar tutarlı kalır)
    tablo = _STD_KANAL.get(cikis) if (cikis >= 2 and ciplak) else None
    if tablo is not None and not all(str(pin.pin) in tablo for pin, r in roller if r):
        tablo = None                      # standart dizilime uymuyor: uydurma yok
    for pin, role in roller:
        if role is None:
            continue
        if tablo is not None:
            role = (role[0], tablo[str(pin.pin)])
        named += 1
        kind, ch = role
        entry = chans.setdefault(ch, {"channel": ch, "pins": {},
                                      "in_p": None, "in_n": None, "out": None})
        if entry[kind] is None:
            entry[kind] = pin.net
            entry["pins"][kind] = pin.pin
    ordered = [chans[k] for k in sorted(chans, key=lambda x: (x is None, x))]
    return ordered, named


def _looks_like_opamp(comp: Component) -> bool:
    """Tip OpAmp/Comparator değilse bile IN+/IN−/OUT üçlüsü varsa op-amp'tır."""
    if comp.type in _ANALOG_TYPES:
        return True
    if not is_ic(comp):
        return False
    roles = {r[0] for p in comp.pins if (r := _cip_rolu(p))}
    return {"in_p", "in_n", "out"} <= roles


def analyze_opamps(board: Board) -> dict:
    """Op-amp/karşılaştırıcı katlarını çözer; ``board.analysis['opamps']``e yazar."""
    annotate_net_classes(board)
    ground = {n for n, net in board.nets.items() if net.net_class == "ground"}
    power = {n for n, net in board.nets.items() if net.net_class == "power"}
    volts = {}
    for name, e in ((board.analysis.get("net_values") or {}).get("by_net")
                    or {}).items():
        if isinstance(e, dict) and e.get("voltage") is not None:
            volts[name] = float(e["voltage"])

    pas = _Passives(board)
    devices: list[dict] = []
    no_pin_names: list[str] = []
    config_counts: dict[str, int] = {}

    for refdes in sorted(board.components):
        comp = board.components[refdes]
        if not _looks_like_opamp(comp):
            continue
        chans, named = _channels_of(comp)
        if not chans or named < 2:
            no_pin_names.append(refdes)
            continue
        is_cmp = comparator_mu(board, comp)
        dev = {
            "refdes": refdes,
            # KiCad netlist'inde parça no çoğu zaman value alanındadır
            # → part_key aynı sırayı uygular (üretici PN → PN → value)
            "part": part_key(comp),
            # anahtar adı "device" DEĞİL: doğrulayıcı o adı refdes
            # taşıyan alan sayıyor ("opamp" diye parça arardı)
            "kind": "comparator" if is_cmp else "opamp",
            "channel_count": len(chans),
            "channels": [],
        }
        for ch in chans:
            entry = _analyze_channel(board, comp, ch, pas, ground, power, volts)
            entry["label"] = CONFIG_LABELS.get(entry["config"], entry["config"])
            if is_cmp and entry["config"] == "comparator":
                entry["label"] = "Karşılaştırıcı (açık çevrim eşik)"
            config_counts[entry["config"]] = \
                config_counts.get(entry["config"], 0) + 1
            dev["channels"].append(entry)
        devices.append(dev)

    _annotate_roles(board, devices)

    result = {
        "method": ("geri besleme yolunun netlist'ten okunması (pin adı → "
                   "IN+/IN−/OUT) + R/C değerlerinden kazanç/frekans hesabı"),
        "devices": devices,
        "counts": {"devices": len(devices),
                   "channels": sum(d["channel_count"] for d in devices),
                   "by_config": config_counts},
        "coverage": {
            "analyzed": [d["refdes"] for d in devices],
            "no_pin_names": sorted(no_pin_names),
            "note": ("pin adı taşımayan parçada kanal çıkarımı yapılmaz — "
                     "IC bilgi veritabanına pin künyesi eklenirse çözülür"),
        },
    }
    board.analysis["opamps"] = result
    return result


_ROLE_TEXT = {
    "rf": "geri besleme direnci",
    "rg": "kazanç direnci (IN− → GND)",
    "rin": "giriş direnci",
    "cf": "geri besleme kondansatörü",
    "r_hyst": "histerezis direnci (pozitif geri besleme)",
    "r_bias": "eşik bölücü direnci",
    "r_inp": "IN+ giriş/bölücü direnci",
    "pullup": "açık kolektör çıkış pull-up'ı",
}


def _annotate_roles(board: Board, devices: list[dict]) -> None:
    """Kullanılan pasiflere rol yazar.

    Rolü boş olanlara her zaman; ``topology.annotate_roles``ın GENEL tahminine
    ("gerilim bölücü …") sahip olanların üzerine de yazılır — op-amp bağlamı
    daha spesifiktir. Diğer roller (decoupling, kristal yükü…) korunur.
    """
    for dev in devices:
        for ch in dev["channels"]:
            gain = (ch.get("gain") or {}).get("v_per_v")
            tail = f", kazanç ×{gain:g}" if gain else ""
            for key, refs in (ch.get("elements") or {}).items():
                text = _ROLE_TEXT.get(key)
                if not text:
                    continue
                for ref in refs:
                    comp = board.component(ref.split(" ")[0])
                    if comp is None:
                        continue
                    if not is_generic_role(comp.role):
                        continue
                    comp.role = (f"{ch['name']} {text} — "
                                 f"{ch['label'].lower()}{tail}")


def stages_for_members(board: Board, members) -> list[dict]:
    """Bloğun üyelerine ait op-amp katları (funcblocks detayları için)."""
    wanted = set(members)
    out = []
    for dev in (board.analysis.get("opamps") or {}).get("devices", []):
        if dev["refdes"] not in wanted:
            continue
        for ch in dev["channels"]:
            out.append({
                "name": ch["name"], "refdes": dev["refdes"],
                "config": ch["config"], "label": ch["label"],
                "gain": (ch.get("gain") or {}).get("v_per_v"),
                "cutoff_hz": ch.get("cutoff_hz"),
                "evidence": ch.get("evidence"),
            })
    return out


def summarize(result: dict | None) -> str:
    """Op-amp analizini kısa metne çevirir (rapor/sohbet için)."""
    if not result or not result.get("devices"):
        return "Op-amp/karşılaştırıcı katı bulunamadı."
    lines = [f"Op-amp/karşılaştırıcı: {result['counts']['devices']} parça, "
             f"{result['counts']['channels']} kanal"]
    for dev in result["devices"]:
        for ch in dev["channels"]:
            seg = f"  • {ch['name']}: {ch['label']}"
            g = (ch.get("gain") or {}).get("v_per_v")
            if g is not None:
                seg += f" (kazanç ×{g:g}"
                db = (ch.get("gain") or {}).get("db")
                seg += f", {db:g} dB)" if db is not None else ")"
            if ch.get("cutoff_hz"):
                seg += f", fc {_fmt_freq(ch['cutoff_hz'])}"
            if ch.get("thresholds"):
                t = ch["thresholds"]
                seg += (f", eşikler {t['v_lower']:g}/{t['v_upper']:g} V "
                        f"(histerezis {t['hysteresis_v']:g} V)")
            if ch.get("reference_v") is not None:
                seg += f", eşik {ch['reference_v']:g} V"
            lines.append(seg)
            if ch.get("evidence"):
                lines.append(f"      {ch['evidence']}")
    cov = result.get("coverage") or {}
    if cov.get("no_pin_names"):
        lines.append("  Pin adı olmadığı için çözülemeyen: "
                     + ", ".join(cov["no_pin_names"][:20]))
    return "\n".join(lines)
