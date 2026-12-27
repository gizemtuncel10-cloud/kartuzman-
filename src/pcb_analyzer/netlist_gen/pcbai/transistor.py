"""Transistör katı tanıma — devre analizi Faz 11.

Op-amp'ta olduğu gibi transistörün ne iş yaptığı da **bağlantı düzeninde**
yazılıdır: emiter/kaynak toprakta + kollektör/drain yükte ise alçak taraf
anahtarı, emiter dirençli + kollektör direnci rail’de ise ortak emiterli
yükselteç, kollektör doğrudan rail’de + çıkış emiterde ise emiter izleyicidir.

Tanınan katlar (ilk eşleşen kazanır):

* ``low_side_switch`` — E/S toprakta, yük C/D ile rail arasında (röle, LED,
  motor). Taban akımı ``Ib = (Vsürücü − 0.7) / Rb``, yük akımı hesaplanabiliyorsa
  **doyum için gereken hFE** de yazılır
* ``high_side_switch`` — E/S rail’de (PNP / P-MOSFET), yük C/D ile toprak arasında
* ``common_emitter_amp`` — taban bölücüsü + Rc + Re: çalışma noktası
  (Vb, Ve, Ie, Vc) ve kazanç ``−Rc/Re`` (Re baypaslıysa ``−Rc/re``, re=26mV/Ie)
* ``emitter_follower`` — C/D doğrudan rail’de, çıkış E/S'de: ``Vout ≈ Vb − 0.7``
* ``level_shifter`` — MOSFET'in iki ucu FARKLI rail’lere pull-up'lı (I2C seviye
  çevirici), gate düşük rail’de
* ``diode_connected`` / ``unknown`` — kalıba uymayan, uydurulmayan

**Uç rolleri** (taban/gate, kollektör/drain, emiter/kaynak) önce pin ADINDAN
okunur (B/C/E, G/D/S, BASE/GATE…). Netlist ad taşımıyorsa **bağlantıdan
çıkarılır**: toprağa/rail’e giden uç ortak uç, seri direnç üzerinden sinyalden
sürülen uç kontrol ucu, kalan uç yüktür. Çıkarım da yapılamıyorsa kat
sınıflandırılmaz — pin numarasından kılıf varsayımıyla tahmin ÜRETİLMEZ
(SOT-23 pin dizilimi parçadan parçaya değişir).

Kutup (NPN/PNP, N/P kanal) parça numarası ailelerinden, o da yoksa ortak ucun
nereye bağlandığından çıkarılır (toprak → N tipi, rail → P tipi).

Sayısal sonuçlar ``net_values`` DC çözümünden beslenir (taban bölücüsünün
gerilimi oradan gelir). Varsayımlar açıkça yazılır: Vbe ≈ 0.7 V,
Vce(sat) ≈ 0.2 V, MOSFET'te Rds(on) yok sayılır.

Çıktı: ``board.analysis["transistors"]`` → board JSON ``transistors``.
"""
from __future__ import annotations

import re

from .circuits import annotate_net_classes
from .classify import is_ic
from .model import Board, Component
from .power import parse_voltage
from .topology import is_generic_role, parse_c, parse_r

_VBE = 0.7          # silisyum taban-emiter düşümü (varsayım)
_VCE_SAT = 0.2      # doyumdaki kollektör-emiter düşümü (varsayım)
_VT_MV = 26.0       # termal gerilim (re = 26 mV / Ie)

ASSUMPTIONS = [
    "Vbe ≈ 0.7 V (silisyum), Vce(sat) ≈ 0.2 V kabul edildi",
    "MOSFET'te Rds(on) ve eşik gerilimi datasheet'ten gelmediği sürece "
    "hesaba katılmaz",
    "Küçük işaret kazancı için re = 26 mV / Ie (oda sıcaklığı) alındı",
    "Sürücü gerilimi çözülemeyen katlarda akım hesabı yapılmaz",
]

# --- uç adları
_BJT_NAMES = {"B": "ctrl", "BASE": "ctrl", "TABAN": "ctrl",
              "C": "load", "COLLECTOR": "load", "KOLLEKTOR": "load",
              "E": "com", "EMITTER": "com", "EMITER": "com"}
_FET_NAMES = {"G": "ctrl", "GATE": "ctrl", "GEÇİT": "ctrl",
              "D": "load", "DRAIN": "load", "AKAÇ": "load",
              "S": "com", "SOURCE": "com", "KAYNAK": "com"}

# --- parça numarası aileleri (kutup + teknoloji)
_NPN = re.compile(r"^(2N(?:2222|3904|4401|5551)|BC(?:337|547|548|817|847|846|850)"
                  r"|BC(?:10[7-9]|18[2-4]|23[7-9])"      # eski TO-92 aileleri
                  r"|MMBT(?:2222|3904|5551)|S8050|KTC\d|BCX\d{2}|2SC\d)", re.I)
_PNP = re.compile(r"^(2N(?:2907|3906|4403|5401)|BC(?:327|557|558|807|857|856)"
                  r"|BC(?:17[7-9]|21[2-4]|30[7-9])"
                  r"|MMBT(?:2907|3906|5401)|S8550|KTA\d|2SA\d)", re.I)
# NOT: AO34xx ailesinde tek/çift numara kanal tipini belirler (AO3400 N,
# AO3401 P) — kalıba yazmak yanılma riski taşır, o aile bilerek DIŞARIDA:
# kutup ortak ucun nereye bağlandığından çıkarılır (anahtar katlarında kesin).
_NMOS = re.compile(r"^(2N7002|BSS(?:123|138)|IRLML2\d|IRLZ|IRF(?!9)\d"
                   r"|SI2302|DMN\d|NTR\d+N|CSD\d|STN\d|BSC\d|BUK\d"
                   r"|FDN3\d\dN|MMBF170|BSH103)", re.I)
_PMOS = re.compile(r"^(BSS84|IRLML6\d|IRF9\d|SI2301|DMG3\d"
                   r"|NTR\d+P|FDN340P|BSS215P|AOD4\d\dP|NDS\d+P"
                   r"|DMP\d|SI23(?:0[357]|33|43|51)|IRLML5\d|FDN3\d\dP|ZXMP\d)", re.I)

# Teknoloji İPUCU: kutup çıkarımla bulunsa da (ortak uç toprakta/rayda) BJT mi
# MOSFET mi olduğu ancak parça numarasından ya da pin adından anlaşılır.
# Eşleşme yoksa teknoloji boş bırakılır ve kutup "n"/"p" olarak yazılır —
# "PNP" demek uydurma olurdu.
_FET_HINT = re.compile(r"^(AO[DZ]?\d|IRL|IRF|BSS|BSC|BSH|SI\d{4}|DM[GN]\d|NTR"
                       r"|FDN|FDS|CSD|BUK|STN|MMBF|2N7|TSM|AP\d{4}|NDS)", re.I)
_BJT_HINT = re.compile(r"^(2N[2-5]\d{3}|BC\d{3}|BCX|MMBT|S8\d{3}|2S[AC]\d"
                       r"|KT[AC]\d|MJ\d|TIP\d|PN\d{4})", re.I)

# yük sayılan parça tipleri (kollektör/akaç ucunda)
_INDUCTIVE = {"Relay", "Inductor", "Transformer", "Motor"}
_LOAD_TYPES = _INDUCTIVE | {"Resistor", "LED", "Diode", "Connector",
                            "FerriteBead"}

CONFIG_LABELS = {
    "low_side_switch": "Low-side anahtar",
    "high_side_switch": "High-side anahtar",
    "common_emitter_amp": "Ortak emiterli yükselteç",
    "emitter_follower": "Emiter izleyici (tampon)",
    "level_shifter": "Seviye çevirici (MOSFET)",
    "diode_connected": "Diyot bağlı transistör",
    "half_bridge_high": "Yarım köprü high-side anahtarı",
    "half_bridge_low": "Yarım köprü low-side anahtarı",
    "unknown": "Çözülemedi",
}


def part_text(comp: Component) -> str:
    """Parça numarası metni. ``classify.part_key`` value alanını YALNIZ
    entegrelerde kullanır; KiCad netlist'inde transistörün parça numarası da
    çoğu zaman value'dadır (``(value AO3401)``) → burada o da denenir."""
    return (comp.manufacturer_pn or comp.part_number or comp.value or "")


def _terms_words(tech: str) -> tuple[str, str, str]:
    """Teknolojiye göre uç adları (bilinmiyorsa nötr): (kontrol, yük, ortak)."""
    if tech == "fet":
        return "gate", "drain", "source"
    if tech == "bjt":
        return "base", "kollektör", "emiter"
    return "kontrol ucu", "yük ucu", "ortak uç"


def _round(x: float | None, digits: int = 4) -> float | None:
    return None if x is None else float(f"{x:.{digits}g}")


def _fmt(comp: Component) -> str:
    return f"{comp.refdes} ({comp.value})" if comp.value else comp.refdes


def terminal_role(name: str | None) -> tuple[str, str] | None:
    """Pin adı → ``(rol, teknoloji)``; rol ctrl/load/com, tek: bjt/fet."""
    tok = str(name or "").strip().upper().replace(" ", "")
    tok = re.sub(r"[_\-]?\d+$", "", tok)
    if tok in _BJT_NAMES:
        return _BJT_NAMES[tok], "bjt"
    if tok in _FET_NAMES:
        return _FET_NAMES[tok], "fet"
    return None


class _Net:
    """Transistör çevresindeki pasif ağı sorgulamak için küçük yardımcı."""

    def __init__(self, board: Board):
        self.board = board
        self.by_net: dict[str, list[Component]] = {}
        for comp in board.components.values():
            if not comp.populated:
                continue
            nets = []
            for p in comp.pins:
                if p.net and p.net not in nets:
                    nets.append(p.net)
            if len(nets) != 2:
                continue
            for n in nets:
                self.by_net.setdefault(n, []).append(comp)

    def two_pin_on(self, net: str, kinds=None) -> list[Component]:
        out = self.by_net.get(net, [])
        if kinds:
            out = [c for c in out if c.type in kinds]
        return sorted(out, key=lambda c: c.refdes)

    @staticmethod
    def other(comp: Component, net: str) -> str | None:
        for p in comp.pins:
            if p.net and p.net != net:
                return p.net
        return None

    def between(self, a: str, b: str, kinds=None) -> list[Component]:
        return [c for c in self.two_pin_on(a, kinds) if self.other(c, a) == b]


# --------------------------------------------------------------- uç çıkarımı
def _terminals(comp: Component, net: _Net, ground: set[str], power: set[str]
               ) -> tuple[dict, str, str]:
    """Uçları belirler → (roller, teknoloji, kaynak).

    ``roller`` = {"ctrl": (pin, net), "load": (...), "com": (...)}.
    Kaynak: ``pin-adı`` ya da ``çıkarım: bağlantı``; belirlenemezse boş sözlük.
    """
    named: dict[str, tuple[str, str]] = {}
    tech = ""
    for p in comp.pins:
        r = terminal_role(p.name)
        if r and p.net and r[0] not in named:
            named[r[0]] = (p.pin, p.net)
            tech = tech or r[1]
    if len(named) == 3:
        return named, tech, "pin-adı"

    # --- ad yok/eksik: bağlantıdan çıkarım
    pins = [(p.pin, p.net) for p in comp.pins if p.net]
    uniq = {n for _p, n in pins}
    if len(pins) < 3 or len(uniq) != 3:
        return {}, tech, ""

    com = ctrl = load = None
    on_gnd = [(p, n) for p, n in pins if n in ground]
    on_pwr = [(p, n) for p, n in pins if n in power]
    if len(on_gnd) == 1 and not on_pwr:
        com = on_gnd[0]
    elif len(on_pwr) == 1 and not on_gnd:
        com = on_pwr[0]
    else:
        return {}, tech, ""

    rest = [(p, n) for p, n in pins if (p, n) != com]
    if len(rest) != 2:
        return {}, tech, ""

    def drives_from_signal(net_name: str) -> bool:
        """Nete seri direnç üzerinden bir SİNYAL geliyor mu (sürücü ucu)?"""
        for r in net.two_pin_on(net_name, ("Resistor",)):
            o = net.other(r, net_name)
            if o and o not in power and o not in ground:
                return True
        return False

    def reaches_load(net_name: str) -> bool:
        """Nette rail’e/toprağa giden bir YÜK var mı (kollektör/drain ucu)?"""
        for c in net.two_pin_on(net_name, _LOAD_TYPES):
            o = net.other(c, net_name)
            if o in power or o in ground:
                return True
        return False

    a, b = rest
    a_ctrl, b_ctrl = drives_from_signal(a[1]), drives_from_signal(b[1])
    a_load, b_load = reaches_load(a[1]), reaches_load(b[1])
    if a_ctrl and not b_ctrl:
        ctrl, load = a, b
    elif b_ctrl and not a_ctrl:
        ctrl, load = b, a
    elif a_load and not b_load:
        load, ctrl = a, b
    elif b_load and not a_load:
        load, ctrl = b, a
    else:
        return {}, tech, ""
    return ({"ctrl": ctrl, "load": load, "com": com}, tech,
            "çıkarım: bağlantı")


def _polarity(comp: Component, tech: str, com_net: str, ground: set[str],
              power: set[str]) -> tuple[str, str, str]:
    """(kutup, teknoloji, kaynak) — 'npn'/'pnp'/'nmos'/'pmos'/''."""
    key = part_text(comp).strip().upper()
    if _NPN.match(key):
        return "npn", "bjt", "parça-no"
    if _PNP.match(key):
        return "pnp", "bjt", "parça-no"
    if _NMOS.match(key):
        return "nmos", "fet", "parça-no"
    if _PMOS.match(key):
        return "pmos", "fet", "parça-no"
    # teknoloji pin adından bilinmiyorsa parça numarası ailesinden ipucu al
    if not tech:
        if _FET_HINT.match(key):
            tech = "fet"
        elif _BJT_HINT.match(key):
            tech = "bjt"
    # ortak uç toprakta → N tipi, rayda → P tipi (anahtar katlarında kesin).
    # Teknoloji hâlâ bilinmiyorsa yalnız TİP yazılır ("n"/"p"): NPN mi NMOS mu
    # olduğunu bağlantı söylemez, uydurulmaz.
    if com_net in ground:
        return ({"fet": "nmos", "bjt": "npn"}.get(tech, "n"), tech,
                "çıkarım: ortak uç")
    if com_net in power:
        return ({"fet": "pmos", "bjt": "pnp"}.get(tech, "p"), tech,
                "çıkarım: ortak uç")
    return "", tech, ""


# ------------------------------------------------------------- kat analizi
def _drive_voltage(net_name: str, volts: dict, power: set[str]) -> float | None:
    v = volts.get(net_name)
    if v is None and net_name in power:
        v = parse_voltage(net_name)
    return v


def _bias_voltage(net_name: str, net: "_Net", volts: dict, power: set[str],
                  ground: set[str]) -> tuple[float | None, str | None]:
    """Kontrol ucunun gerilimi → (V, kaynak).

    Önce DC çözümü; transistöre değen netler doğrusal çözümde raporlanmadığı
    için (``simulate``) çoğu zaman orada YOKTUR — o durumda taban bölücüsü
    doğrudan hesaplanır (taban akımı ihmal edilir, klasik el hesabı).
    """
    v = _drive_voltage(net_name, volts, power)
    if v is not None:
        return v, "dc-çözümü"
    top = bot = None
    for r in net.two_pin_on(net_name, ("Resistor",)):
        other = net.other(r, net_name)
        if other in power and top is None:
            top = (r, other)
        elif other in ground and bot is None:
            bot = (r, other)
    if not (top and bot):
        return None, None
    rt, rb = parse_r(top[0].value), parse_r(bot[0].value)
    rail_v = _drive_voltage(top[1], volts, power)
    if not (rt and rb) or rail_v is None:
        return None, None
    return rail_v * rb / (rt + rb), "taban bölücüsü (taban akımı ihmal edildi)"


# yük adayı önceliği: endüktif yük (röle/bobin) en önce — bobine paralel
# serbest geçiş diyotu da aynı iki net arasındadır ve refdes sırasına göre
# seçilseydi (D1 < K1) yük diyot sanılırdı
_LOAD_PRIORITY = {"Relay": 0, "Motor": 0, "Transformer": 0, "Inductor": 1,
                  "LED": 2, "Resistor": 3, "FerriteBead": 4, "Connector": 5,
                  "Diode": 6}


def _describe_load(net: _Net, load_net: str, ground: set[str], power: set[str]
                   ) -> dict | None:
    """Kollektör/drain ucundaki yükü tanımlar (röle bobini, LED kolu, R…)."""
    cands = []
    for comp in net.two_pin_on(load_net, _LOAD_TYPES):
        other = net.other(comp, load_net)
        if other not in power and other not in ground:
            continue
        cands.append((_LOAD_PRIORITY.get(comp.type or "", 9), comp.refdes,
                      comp, other))
    if not cands:
        return None
    _pri, _ref, comp, other = sorted(cands, key=lambda x: (x[0], x[1]))[0]
    return {"refdes": comp.refdes, "type": comp.type,
            "value": comp.value, "to": other,
            "inductive": comp.type in _INDUCTIVE}


def _analyze_stage(board: Board, comp: Component, terms: dict, tech: str,
                   role_source: str, net: _Net, ground: set[str],
                   power: set[str], volts: dict) -> dict:
    ctrl_pin, ctrl_net = terms["ctrl"]
    load_pin, load_net = terms["load"]
    com_pin, com_net = terms["com"]
    polarity, tech, pol_source = _polarity(comp, tech, com_net, ground, power)
    entry: dict = {
        "refdes": comp.refdes,
        "part": part_text(comp) or None,
        "technology": tech or ("fet" if polarity in ("nmos", "pmos") else
                               "bjt" if polarity in ("npn", "pnp") else ""),
        "polarity": polarity,
        "polarity_source": pol_source,
        "terminal_source": role_source,
        "terminals": {
            "ctrl": {"pin": ctrl_pin, "net": ctrl_net},
            "load": {"pin": load_pin, "net": load_net},
            "com": {"pin": com_pin, "net": com_net},
        },
        "config": "unknown",
        "elements": {},
        "warnings": [],
    }
    is_fet = entry["technology"] == "fet"
    w_ctrl, w_load, w_com = _terms_words(entry["technology"])

    # kontrol ucundaki seri direnç ve pull-up/pull-down
    r_series = None
    r_pull = None
    for r in net.two_pin_on(ctrl_net, ("Resistor",)):
        other = net.other(r, ctrl_net)
        if other in ground or other in power:
            r_pull = (r, other)
        else:
            r_series = r_series or (r, other)
    if r_series:
        entry["elements"]["r_ctrl"] = _fmt(r_series[0])
        entry["drive_net"] = r_series[1]
    if r_pull:
        entry["elements"]["r_pull"] = _fmt(r_pull[0])

    # ortak uçtaki direnç (Re / kaynak direnci) ve baypas kondansatörü
    r_com = None
    # Ortak uç DOĞRUDAN toprak/raydaysa emiter/kaynak direnci yoktur: o
    # düzlemde başka bir yerde duran (bölücünün alt direnci gibi) R, Re
    # sanılıp alçak taraf anahtarı "sınıflandırılamadı" oluyordu.
    for r in ([] if com_net in ground or com_net in power
              else net.two_pin_on(com_net, ("Resistor",))):
        other = net.other(r, com_net)
        if other in ground or other in power:
            r_com = (r, other)
            break
    load_info = _describe_load(net, load_net, ground, power)
    if load_info:
        entry["load"] = load_info

    # --- seviye çevirici: iki uç FARKLI raylara pull-up'lı MOSFET
    if is_fet:
        rails = set()
        for side in (load_net, com_net):
            for r in net.two_pin_on(side, ("Resistor",)):
                other = net.other(r, side)
                if other in power:
                    rails.add(other)
        if len(rails) >= 2:
            entry["config"] = "level_shifter"
            entry["elements"]["pullup_rails"] = sorted(rails)
            entry["evidence"] = (
                "iki uç farklı rail’lere pull-up'lı ("
                + ", ".join(sorted(rails)) + ") — çift yönlü seviye çevirici")
            return entry

    com_is_ground = com_net in ground
    com_is_rail = com_net in power
    load_is_rail = load_net in power

    # --- emiter izleyici: yük ucu DOĞRUDAN rayda, çıkış ortak uçta
    if load_is_rail and r_com:
        entry["config"] = "emitter_follower"
        entry["elements"]["r_com"] = _fmt(r_com[0])
        entry["evidence"] = (f"{w_load} doğrudan {load_net} rail’inde, çıkış "
                             f"{com_net}'te ({_fmt(r_com[0])} üzerinden)")
        vb, vb_source = _bias_voltage(ctrl_net, net, volts, power, ground)
        rv = parse_r(r_com[0].value)
        if vb is not None:
            vout = vb - (0 if is_fet else _VBE)
            entry["operating_point"] = {"v_ctrl": _round(vb),
                                        "v_ctrl_source": vb_source,
                                        "v_out": _round(vout)}
            if rv:
                entry["operating_point"]["i_com_ma"] = _round(vout / rv * 1000.0)
        entry["gain"] = {"v_per_v": 1.0,
                         "formula": "≈ ×1 (gerilim kazancı yok, akım tamponu)"}
        return entry

    # --- anahtar katları: ortak uç toprakta/rayda, yük öteki tarafta
    if (com_is_ground or com_is_rail) and not r_com and load_info:
        entry["config"] = ("low_side_switch" if com_is_ground
                           else "high_side_switch")
        side = "toprakta" if com_is_ground else f"{com_net} rail’inde"
        entry["evidence"] = (
            f"{w_com} {side}, {w_load} yükte "
            f"({load_info['refdes']} → {load_info['to']})")
        # Sürücü yolu: sinyalden gelen seri direnç; yoksa raya giden taban
        # direnci (sürekli açık kat) da sürücüdür.
        drive = r_series or (r_pull if r_pull and r_pull[1] in power else None)
        _switch_numbers(entry, comp, is_fet, drive, load_info, ctrl_net,
                        load_net, com_net, net, volts, power, ground)
        return entry

    # --- ortak emiterli yükselteç: Rc rayda + Re toprakta + taban bölücüsü
    r_load = None
    for r in net.two_pin_on(load_net, ("Resistor",)):
        other = net.other(r, load_net)
        if other in power or other in ground:
            r_load = (r, other)
            break
    if r_load and r_com:
        entry["config"] = "common_emitter_amp"
        entry["elements"]["r_load"] = _fmt(r_load[0])
        entry["elements"]["r_com"] = _fmt(r_com[0])
        _ce_numbers(entry, comp, is_fet, r_load, r_com, ctrl_net, com_net,
                    net, volts, power, ground)
        return entry

    # --- diyot bağlı (kontrol ile yük ucu aynı net)
    if ctrl_net == load_net:
        entry["config"] = "diode_connected"
        entry["evidence"] = (f"{w_ctrl} ile {w_load} aynı net ({ctrl_net})")
        return entry

    entry["warnings"].append(
        "bağlantı düzeni bilinen kalıplara uymadı — kat sınıflandırılmadı")
    return entry


def _switch_numbers(entry: dict, comp: Component, is_fet: bool, r_series,
                    load_info: dict, ctrl_net: str, load_net: str,
                    com_net: str, net: _Net, volts: dict, power: set[str],
                    ground: set[str]) -> None:
    """Anahtar katında sürücü akımı, yük akımı, doyum için gereken hFE."""
    v_drive = None
    if r_series:
        v_drive = _drive_voltage(r_series[1], volts, power)
    if v_drive is None:
        v_drive = _drive_voltage(ctrl_net, volts, power)

    op: dict = {}
    if v_drive is not None:
        op["v_drive"] = _round(v_drive)
    rb = parse_r(r_series[0].value) if r_series else None
    if not is_fet and rb and v_drive is not None and v_drive > _VBE:
        op["i_ctrl_ma"] = _round((v_drive - _VBE) / rb * 1000.0)
    if is_fet and v_drive is not None:
        op["v_gs"] = _round(v_drive if com_net in ground else -v_drive)
        entry["notes"] = [
            "Vgs eşiği (Vgs(th)) datasheet verisidir — mantık seviyesi "
            "MOSFET değilse bu sürücü gerilimi yetmeyebilir"]

    # Yük akımı, yük kolunun İKİ ucu arasındaki gerilimden: alçak tarafta
    # ray→yük→transistör→toprak, yüksek tarafta ray→transistör→yük→toprak.
    # (Yalnız yükün öteki ucuna bakmak yüksek taraf anahtarında 0 V verirdi.)
    v_far = _drive_voltage(load_info["to"], volts, power)
    v_com = _drive_voltage(com_net, volts, power)
    if v_com is None and com_net in ground:
        v_com = 0.0
    if v_far is None and load_info["to"] in ground:
        v_far = 0.0
    r_load = parse_r(load_info.get("value")) if load_info["type"] == "Resistor" \
        else None
    if v_far is not None and v_com is not None and r_load:
        i_load = max(abs(v_far - v_com) - _VCE_SAT, 0.0) / r_load
        op["i_load_ma"] = _round(i_load * 1000.0)
        if not is_fet and op.get("i_ctrl_ma"):
            op["hfe_required"] = _round(op["i_load_ma"] / op["i_ctrl_ma"])
    entry["operating_point"] = op

    if load_info["inductive"]:
        # bobin uçları arasında serbest geçiş (flyback) diyotu var mı?
        diodes = net.between(load_net, load_info["to"], ("Diode", "LED"))
        if not diodes:
            entry["warnings"].append(
                f"endüktif yük ({load_info['refdes']}) uçlarında serbest geçiş "
                "(flyback) diyotu görünmüyor — anahtarlama anında transistör "
                "ters gerilimle zorlanır")
        else:
            entry["elements"]["flyback"] = ", ".join(d.refdes for d in diodes)

    if is_fet and "r_pull" not in entry["elements"]:
        entry["warnings"].append(
            "gate'te pull-down/pull-up direnci görünmüyor — sürücü yüksek "
            "empedansta iken gate seviyesi belirsiz kalır")


def _ce_numbers(entry: dict, comp: Component, is_fet: bool, r_load, r_com,
                ctrl_net: str, com_net: str, net: _Net, volts: dict,
                power: set[str], ground: set[str]) -> None:
    """Ortak emiterli katta çalışma noktası ve küçük işaret kazancı."""
    rc = parse_r(r_load[0].value)
    re_v = parse_r(r_com[0].value)
    rail = r_load[1]
    rail_v = _drive_voltage(rail, volts, power)
    vb, vb_source = _bias_voltage(ctrl_net, net, volts, power, ground)

    # taban bölücüsü (kanıt ve rol için)
    divider = [r for r in net.two_pin_on(ctrl_net, ("Resistor",))
               if net.other(r, ctrl_net) in power
               or net.other(r, ctrl_net) in ground]
    if divider:
        entry["elements"]["r_bias"] = [_fmt(r) for r in divider]

    # emiter baypas kondansatörü → AC'de Re kısa devre
    bypass = [c for c in net.two_pin_on(com_net, ("Capacitor",))
              if net.other(c, com_net) in ground]
    if bypass:
        entry["elements"]["c_bypass"] = [_fmt(c) for c in bypass]

    w_ctrl, w_load, w_com = _terms_words(entry.get("technology") or "")
    ev = (f"{w_load} direnci {_fmt(r_load[0])} → {rail}, {w_com} direnci "
          f"{_fmt(r_com[0])}")
    if divider:
        ev += f", {w_ctrl} bölücüsü {', '.join(r.refdes for r in divider)}"
    entry["evidence"] = ev

    op: dict = {}
    if vb is not None:
        op["v_ctrl"] = _round(vb)
        op["v_ctrl_source"] = vb_source
        ve = vb - (0 if is_fet else _VBE)
        op["v_com"] = _round(ve)
        if re_v and ve > 0:
            ie = ve / re_v
            op["i_com_ma"] = _round(ie * 1000.0)
            if rc and rail_v is not None:
                op["v_load"] = _round(rail_v - ie * rc)
                if op["v_load"] < ve:
                    entry["warnings"].append(
                        f"hesaplanan {w_load} gerilimi {w_com}in altında — kat "
                        "doyumda olabilir (Rc/Re ya da bölücü değerleri)")
            if rc and not is_fet:
                re_ac = _VT_MV / 1000.0 / ie      # re = 26 mV / Ie
                if bypass:
                    entry["gain"] = {
                        "v_per_v": _round(-rc / re_ac),
                        "formula": (f"−Rc/re = −{r_load[0].value or '?'}/"
                                    f"{re_ac * 1000:.3g}mΩ… (Re baypaslı, "
                                    f"re = 26mV/{ie * 1000:.3g}mA)")}
                else:
                    entry["gain"] = {
                        "v_per_v": _round(-rc / re_v),
                        "formula": (f"−Rc/Re = −{r_load[0].value or '?'}/"
                                    f"{r_com[0].value or '?'}")}
    entry["operating_point"] = op
    if not op:
        entry["warnings"].append(
            f"{w_ctrl} gerilimi çözülemedi — çalışma noktası hesaplanamadı")


# ------------------------------------------------------------- ana giriş
_ROLE_TEXT = {
    "r_ctrl": {"bjt": "base direnci", "fet": "gate direnci",
               "": "kontrol ucu direnci"},
    "r_pull": {"bjt": "base pull-up/pull-down direnci",
               "fet": "gate pull-up/pull-down direnci",
               "": "kontrol ucu pull-up/pull-down direnci"},
    "r_com": {"bjt": "emiter direnci", "fet": "source direnci",
              "": "ortak uç direnci"},
    "r_load": {"bjt": "kollektör yük direnci", "fet": "drain yük direnci",
               "": "yük direnci"},
    "r_bias": {"bjt": "base bölücü direnci", "fet": "gate bölücü direnci",
               "": "kontrol ucu bölücü direnci"},
    "r_gs": {"bjt": "base–emiter direnci (kapalıyken base'i boşaltır)",
             "fet": "gate–source direnci (kapalıyken gate'i kaynağa çeker)",
             "": "kontrol–ortak uç direnci"},
    "d_kapatma": {"": "hızlı kapatma diyotu (kontrol direncine ters paralel)"},
    "r_sont": {"": "akım ölçme şöntü (alt anahtar akımı)"},
    "c_bypass": {"bjt": "emiter baypas kondansatörü",
                 "fet": "source baypas kondansatörü",
                 "": "ortak uç baypas kondansatörü"},
}


def analyze_transistors(board: Board) -> dict:
    """Transistör katlarını çözer; ``board.analysis['transistors']``e yazar."""
    annotate_net_classes(board)
    ground = {n for n, net in board.nets.items() if net.net_class == "ground"}
    power = {n for n, net in board.nets.items() if net.net_class == "power"}
    volts = {}
    for name, e in ((board.analysis.get("net_values") or {}).get("by_net")
                    or {}).items():
        if isinstance(e, dict) and e.get("voltage") is not None:
            volts[name] = float(e["voltage"])

    net = _Net(board)
    stages: list[dict] = []
    unresolved: list[str] = []
    counts: dict[str, int] = {}

    for refdes in sorted(board.components):
        comp = board.components[refdes]
        if comp.type != "Transistor" or not comp.populated:
            continue
        terms, tech, source = _terminals(comp, net, ground, power)
        if not terms:
            unresolved.append(refdes)
            continue
        entry = _analyze_stage(board, comp, terms, tech, source, net, ground,
                               power, volts)
        entry["label"] = CONFIG_LABELS.get(entry["config"], entry["config"])
        counts[entry["config"]] = counts.get(entry["config"], 0) + 1
        stages.append(entry)

    _yarim_kopru(board, stages, net, ground, power)
    for st in stages:
        st["label"] = CONFIG_LABELS.get(st["config"], st["config"])
    counts = {}
    for st in stages:
        counts[st["config"]] = counts.get(st["config"], 0) + 1
    _annotate_roles(board, stages)
    _surulen_kontrol(board, stages)

    result = {
        "method": ("uç rolleri pin adından ya da bağlantıdan; kat, ortak/yük "
                   "ucunun nereye gittiğinden — akım/kazanç R değerleri ve DC "
                   "çözümünden"),
        "stages": stages,
        "counts": {"transistors": len(stages), "by_config": counts},
        "coverage": {
            "unresolved": sorted(unresolved),
            "note": ("uçları pin adından ya da bağlantıdan belirlenemeyen "
                     "transistörde kat sınıflandırılmaz — pin numarasından "
                     "kılıf varsayımıyla tahmin üretilmez"),
        },
        "assumptions": ASSUMPTIONS,
    }
    board.analysis["transistors"] = result
    return result


def _surulen_kontrol(board: Board, stages: list[dict]) -> None:
    """Kontrol ucu sürülen bir hattaysa (MCU G/Ç pini, entegre çıkışı) statik
    VGS/VBE YOKTUR: DC çözümün 0 V'u (pull-down) yalnız sürücü boştayken
    geçerlidir. ``v_gs`` null + gerekçe yazılır — eleman analizindeki
    VGS(on) ile çelişen "v_gs = 0" raporlanmaz."""
    bilinmeyen = {u.get("net"): u.get("neden") for u in
                  (board.analysis.get("simulation") or {}).get("unknown_nets") or []
                  if isinstance(u, dict)}
    if not bilinmeyen:
        return
    for st in stages:
        drv = st.get("drive_net")
        if drv not in bilinmeyen:
            continue
        op = st.setdefault("operating_point", {})
        if op.get("v_drive") is None:
            op.pop("v_drive", None)
            anahtar = "v_gs" if st.get("technology") == "fet" else "v_be"
            op.setdefault(anahtar, None)
            op["neden"] = f"{drv}: {bilinmeyen[drv]}"


def _yarim_kopru(board: Board, stages: list[dict], net: _Net, ground: set[str],
                 power: set[str]) -> None:
    """Çözülemeyen katlarda yarım köprü: bir transistörün ORTAK ucu (kaynak/
    emiter) ötekinin YÜK ucuna (drain/kollektör) bağlıysa bu düğüm faz
    düğümüdür; ilki üst, ikincisi alt anahtardır. Gate sürücüsü çoğunlukla
    bir sürücü entegresidir (sinyal kat girişi değil), bu yüzden anahtar/
    yükselteç kalıplarına uymaz."""
    def uc(st, k):
        return (st.get("terminals") or {}).get(k, {}).get("net")
    for st in stages:
        if st["config"] != "unknown":
            continue
        com, load, ctrl = uc(st, "com"), uc(st, "load"), uc(st, "ctrl")
        if not (com and load and ctrl):
            continue
        alt = next((o for o in stages if o is not st and uc(o, "load") == com
                    and com not in power and com not in ground), None)
        ust = next((o for o in stages if o is not st and uc(o, "com") == load
                    and load not in power and load not in ground), None)
        if alt:
            st["config"], faz, es = "half_bridge_high", com, alt["refdes"]
            st["evidence"] = (f"ortak ucu faz düğümü {faz}'de, {es} ile seri; "
                              f"yük ucu {load} beslemesinde")
        elif ust:
            st["config"], faz, es = "half_bridge_low", load, ust["refdes"]
            st["evidence"] = (f"yük ucu faz düğümü {faz}'de, {es} ile seri; "
                              f"ortak ucu {com}")
        else:
            continue
        st["half_bridge"] = {"faz": faz, "es": es}
        st["warnings"] = [w for w in st.get("warnings", [])
                          if "bilinen kalıplara uymadı" not in w]
        el = st.setdefault("elements", {})
        gs = net.between(ctrl, com, ("Resistor",))
        if gs:
            el["r_gs"] = _fmt(gs[0])
        surucu = st.get("drive_net")
        if surucu:
            d = net.between(ctrl, surucu, ("Diode",))
            if d:
                el["d_kapatma"] = d[0].refdes
            # sürücü entegre pini
            for c in board.components.values():
                for p in c.pins:
                    if p.net == surucu and is_ic(c):
                        st["driver"] = f"{c.refdes} {p.name or p.pin}"
                        break
                if st.get("driver"):
                    break
        if st["config"] == "half_bridge_low" and com not in ground:
            for r in net.two_pin_on(com, ("Resistor",)):
                rv = parse_r(r.value)
                if net.other(r, com) in ground and rv is not None and 0 < rv <= 0.1:
                    el["r_sont"] = _fmt(r)
                    break


def _annotate_roles(board: Board, stages: list[dict]) -> None:
    """Kata giren pasiflere rol yazar (boş olanlara + genel tahminlerin üzerine)."""
    for st in stages:
        q = board.component(st["refdes"])
        if q is not None and not q.role and st["config"] != "unknown":
            q.role = st["label"] + (f" — {st['evidence']}" if st.get("evidence") else "")
        tech = st.get("technology") or ""
        label = st["label"].lower()
        for key, refs in (st.get("elements") or {}).items():
            texts = _ROLE_TEXT.get(key)
            if not texts:
                continue
            text = texts.get(tech) or texts[""]
            for ref in (refs if isinstance(refs, list) else [refs]):
                comp = board.component(str(ref).split(" ")[0])
                if comp is None:
                    continue
                if not is_generic_role(comp.role):
                    continue
                comp.role = f"{st['refdes']} {text} — {label}"


def stages_for_members(board: Board, members) -> list[dict]:
    """Bloğun üyelerine ait transistör katları (funcblocks detayları için)."""
    wanted = set(members)
    out = []
    for st in (board.analysis.get("transistors") or {}).get("stages", []):
        if st["refdes"] not in wanted:
            continue
        out.append({
            "refdes": st["refdes"], "config": st["config"],
            "label": st["label"], "polarity": st.get("polarity"),
            "gain": (st.get("gain") or {}).get("v_per_v"),
            "evidence": st.get("evidence"),
        })
    return out


def summarize(result: dict | None) -> str:
    """Transistör katlarını kısa metne çevirir (rapor/sohbet için)."""
    if not result or not result.get("stages"):
        return "Transistör katı bulunamadı."
    lines = [f"Transistör katı: {result['counts']['transistors']}"]
    for st in result["stages"]:
        seg = f"  • {st['refdes']}"
        if st.get("part"):
            seg += f" ({st['part']})"
        seg += f": {st['label']}"
        if st.get("polarity"):
            pol = st["polarity"]
            seg += f" [{pol.upper()}]" if len(pol) > 1 else f" [{pol.upper()} tipi]"
        op = st.get("operating_point") or {}
        bits = []
        if op.get("i_ctrl_ma"):
            bits.append(f"Ib {op['i_ctrl_ma']:g} mA")
        if op.get("i_load_ma"):
            bits.append(f"Ic {op['i_load_ma']:g} mA")
        if op.get("hfe_required"):
            bits.append(f"doyum için hFE ≥ {op['hfe_required']:g}")
        if op.get("v_com") is not None:
            bits.append(f"Ve {op['v_com']:g} V")
        if op.get("v_load") is not None:
            bits.append(f"Vc {op['v_load']:g} V")
        g = (st.get("gain") or {}).get("v_per_v")
        if g is not None:
            bits.append(f"kazanç ×{g:g}")
        if bits:
            seg += " — " + ", ".join(bits)
        lines.append(seg)
        if st.get("evidence"):
            lines.append(f"      {st['evidence']}")
        for w in st.get("warnings") or []:
            lines.append(f"      ⚠ {w}")
    cov = result.get("coverage") or {}
    if cov.get("unresolved"):
        lines.append("  Uçları belirlenemeyen: "
                     + ", ".join(cov["unresolved"][:20]))
    return "\n".join(lines)
