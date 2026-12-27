"""Sinyal zinciri izleme — devre analizi Faz 11.

``graph.trace_signal`` bir netten *yayılır* ("neye bağlı"); bu modül **sıralı
uçtan uca yol** çıkarır: sinyal konnektörden çıkıp hangi elemanlardan geçerek
hangi entegre pinine varıyor.

    J1.3 (AE_SERIAL_IN) → R10 (49.9R seri) → U50.1 (RO)
        ⇢ U50 içinden geçer (RS-422 alıcı: RO → A/B)
        → R5001 (120R sonlandırma, ✗ DİZİLMİYOR) → U1.88 (FPGA RX)

Üç geçiş türü ayrılır:

* **seri eleman** — 2 uçlu direnç/ferrit/bobin/0 Ω köprü: sinyal içinden geçer,
  yol devam eder (eleman zincire yazılır).
* **geçiş entegresi** — tampon/alıcı-verici/seviye çevirici/izolatör: pin adı
  kalıbı eşleşirse karşı pinden yola devam edilir (``via_ic``). Eşleşme
  kurulamazsa zincir orada *biter* — uydurulmaz.
* **op-amp** — girişe (IN±) varan sinyal aynı kanalın çıkışından sürer;
  kanalın öbür girişi (geri besleme düğümü) yola katılmaz.
* **yük** — pull-up, sonlandırma, koruma, decoupling gibi yola *asılı*
  elemanlar: yolu sürdürmez ama her adımda ``loads`` olarak raporlanır.
  Seri eleman güç/toprak netine geçilmez (pull-up yolu raya taşımaz).

``analog`` (kart dosyası adımında): op-amp / akım ölçme yükseltecinden ADC
pinine giden zincirin kazancı, kutupları, −3 dB frekansı, ADC tam skalasına
karşılık gelen giriş aralığı ve çıkış salınımı.

**DNP kritiktir**: yol üzerindeki dizilmeyen seri eleman zinciri **KOPARIR**
(``broken: true``) — kartta sinyalin neden gitmediğinin en sık sebebi budur.

Çıktı ``board.analysis["signal_chains"]`` → board JSON ``signal_chains``.
"""
from __future__ import annotations

import re

import cmath
import math

from .classify import is_ic, refdes_prefix
from .model import Board
from .opamp import pin_role as _opamp_pin_role

# sinyalin İÇİNDEN geçtiği 2 uçlu seri elemanlar
_SERIES_PREFIX = {"R", "L", "FB", "JP", "LK", "SB", "W"}
# yola asılı (yolu sürdürmeyen) eleman önekleri
_LOAD_PREFIX = {"C", "CB", "D", "SD", "ZD", "TVS", "CD", "VR", "TP", "T"}
# geçiş entegresi sayılan tipler (pin adı eşleşirse içinden geçilir)
_PASS_IC_TYPES = {"Transceiver", "Logic", "Driver", "IO-Expander"}
_PASS_IC_HINT = re.compile(
    r"(BUF|BUFFER|TRCV|TRANSCEIVER|LVC|LVT|AHC|HCT|245|244|125|126|"
    r"ISO|OPTO|LEVEL|LVL_SHFT|SHIFT|DRV_RCV|RS4|RS2|LVDS|CAN|MUX|SWITCH|ASW)",
    re.I)

# geçiş entegrelerinde karşılıklı pin çiftleri (giriş adı ↔ çıkış adı kalıbı)
_PIN_PAIRS = [
    # RS-422/485 alıcı-verici: lojik taraf ↔ hat tarafı
    (re.compile(r"^R?O$|^RXD?$|^RO\b", re.I), re.compile(r"^[AB]$|^R?[AB]\b", re.I)),
    (re.compile(r"^D?I$|^TXD?$|^DI\b", re.I), re.compile(r"^[YZ]$|^D?[YZ]\b", re.I)),
    # tampon/seviye çevirici: A ↔ Y, An ↔ Yn, An ↔ Bn
    (re.compile(r"^(\d?)A(\d*)$", re.I), re.compile(r"^(\d?)Y(\d*)$", re.I)),
    (re.compile(r"^(\d?)A(\d*)$", re.I), re.compile(r"^(\d?)B(\d*)$", re.I)),
    # genel giriş/çıkış
    (re.compile(r"^IN\d*$|^INPUT", re.I), re.compile(r"^OUT\d*$|^OUTPUT", re.I)),
    (re.compile(r"^D\d*$", re.I), re.compile(r"^Q\d*$", re.I)),
    # analog anahtar / mux: ortak uç ↔ kanallar
    (re.compile(r"^D$|^COM$", re.I), re.compile(r"^S\d+$", re.I)),
]
_MAX_HOPS = 12          # sonsuz döngü ve saçaklanmaya karşı üst sınır


def _comp_of(board: Board, refdes: str):
    return board.components.get(refdes)


def _is_series(comp) -> bool:
    return (refdes_prefix(comp.refdes) in _SERIES_PREFIX
            and comp.pin_count == 2
            and len({p.net for p in comp.pins if p.net}) == 2)


def _is_connector(comp) -> bool:
    return comp.type in ("Connector", "Battery") or \
        refdes_prefix(comp.refdes) in ("J", "P", "CN", "KN", "TERM")


def _is_pass_ic(comp) -> bool:
    if not is_ic(comp):
        return False
    if comp.type in _PASS_IC_TYPES:
        return True
    text = " ".join(filter(None, [comp.part_number, comp.manufacturer_pn,
                                  comp.description, comp.type]))
    return bool(_PASS_IC_HINT.search(text))


def _pin_name(comp, pin: str) -> str:
    p = next((x for x in comp.pins if str(x.pin) == str(pin)), None)
    return (p.name or "") if p else ""


def _counterpart_pins(comp, pin: str) -> list[str]:
    """Geçiş entegresinde bu pinin karşılığı olabilecek pinler (pin adından).

    Eşleşme kurulamazsa boş liste — zincir orada biter, tahmin yürütülmez.
    """
    name = _pin_name(comp, pin).strip()
    if not name:
        return []
    out: list[str] = []
    for left, right in _PIN_PAIRS:
        for a, b in ((left, right), (right, left)):
            if not a.match(name):
                continue
            for other in comp.pins:
                if str(other.pin) == str(pin) or not other.net:
                    continue
                oname = (other.name or "").strip()
                if oname and b.match(oname):
                    # kanal numarası varsa aynı kanal tercih edilir (1A↔1Y)
                    digits_a = re.findall(r"\d", name)
                    digits_b = re.findall(r"\d", oname)
                    if digits_a and digits_b and digits_a != digits_b:
                        continue
                    out.append(str(other.pin))
    return out


def _loads_on_net(board: Board, net_name: str, exclude: set[str]) -> list[dict]:
    """Nete asılı yükler: sonlandırma, pull, koruma, decoupling, test noktası."""
    net = board.net(net_name)
    if not net:
        return []
    out, seen = [], set()
    for refdes, _pin in net.connections:
        if refdes in exclude or refdes in seen:
            continue
        comp = _comp_of(board, refdes)
        if comp is None:
            continue
        pref = refdes_prefix(refdes)
        if pref not in _LOAD_PREFIX and not (
                pref == "R" and (comp.role or "")):
            continue
        seen.add(refdes)
        out.append({"refdes": refdes, "value": comp.value,
                    "role": comp.role, "populated": bool(comp.populated)})
    return out


def _opamp_kanali(comp, pin: str) -> tuple[str | None, list[str], str | None]:
    """Op-amp girişi pinse → (çıkış pini, aynı kanalın öbür giriş netleri,
    giriş rolü). Pin adı yoksa / giriş değilse (None, [], None) — uydurulmaz."""
    if not is_ic(comp):
        return None, [], None
    rol = _opamp_pin_role(_pin_name(comp, pin))
    if rol is None or rol[0] not in ("in_p", "in_n"):
        return None, [], None
    kanal = rol[1]
    cikis, diger = None, []
    for p in comp.pins:
        r = _opamp_pin_role(p.name)
        if r is None or r[1] != kanal or str(p.pin) == str(pin):
            continue
        if r[0] == "out" and p.net:
            cikis = str(p.pin)
        elif r[0] in ("in_p", "in_n") and p.net:
            diger.append(p.net)
    roles = {(_opamp_pin_role(p.name) or ("", None))[0] for p in comp.pins
             if (_opamp_pin_role(p.name) or ("", "x"))[1] == kanal}
    if not {"in_p", "in_n", "out"} <= roles:
        return None, [], None
    return cikis, diger, rol[0]


def _guc_neti(board: Board, net_name: str) -> bool:
    net = board.net(net_name)
    return bool(net and net.net_class in ("power", "ground"))


def trace_chain(board: Board, start_refdes: str, start_pin: str,
                max_hops: int = _MAX_HOPS, engel: set[str] | None = None) -> dict:
    """Bir pinden başlayarak sinyalin uçtan uca yolunu çıkarır.

    Dönüş: ``{start, steps[], endpoints[], broken, broken_at, text}``
    Her adım: net, üzerinden geçilen eleman (varsa), o netteki yükler.

    Seri eleman güç/toprak netine **geçilmez** (pull-up/pull-down yoldur
    değil yüktür). Op-amp girişine varan sinyal aynı kanalın çıkışından
    sürer (pin adından: IN± → OUT); kanalın öbür girişi (geri besleme düğümü)
    yola katılmaz. ``engel``: yola katılmayacak ek netler.
    """
    comp = _comp_of(board, start_refdes)
    if comp is None:
        return {"start": f"{start_refdes}.{start_pin}", "found": False,
                "steps": [], "endpoints": [], "broken": False, "text": ""}
    pin = next((p for p in comp.pins if str(p.pin) == str(start_pin)), None)
    if pin is None or not pin.net:
        return {"start": f"{start_refdes}.{start_pin}", "found": False,
                "steps": [], "endpoints": [], "broken": False, "text": ""}

    steps: list[dict] = []
    endpoints: list[dict] = []
    broken_at: list[dict] = []
    engel = set(engel or ())
    visited_nets: set[str] = set()
    visited_comps: set[str] = {start_refdes}
    # kuyruk: (net, o nete gelinen eleman, derinlik)
    queue = [(pin.net, None, 0)]

    while queue:
        net_name, arrived_via, depth = queue.pop(0)
        if net_name in visited_nets or depth > max_hops:
            continue
        visited_nets.add(net_name)

        net = board.net(net_name)
        if net is None:
            continue
        step = {"net": net_name, "depth": depth, "via": arrived_via,
                "reaches": [], "loads": []}

        for refdes, pin_no in net.connections:
            if refdes in visited_comps and refdes != arrived_via:
                continue
            c = _comp_of(board, refdes)
            if c is None:
                continue
            if refdes == arrived_via and is_ic(c):
                continue            # içinden geçilen entegrenin çıkış pini
            pref = refdes_prefix(refdes)

            # 1) seri eleman → içinden geç (güç/toprak netine ve geri
            #    besleme düğümüne geçilmez: o eleman yola asılı yüktür)
            if _is_series(c) and refdes != arrived_via:
                other = next((p.net for p in c.pins
                              if p.net and p.net != net_name), None)
                if other is None or other in engel or _guc_neti(board, other):
                    continue
                visited_comps.add(refdes)
                if not c.populated:
                    broken_at.append({
                        "refdes": refdes, "value": c.value,
                        "between": [net_name, other],
                        "reason": "DİZİLMİYOR (DNP) — sinyal yolu KOPUK"})
                    continue                    # DNP seri eleman yolu keser
                queue.append((other, refdes, depth + 1))
                continue

            # 2) entegre / konnektör → varış noktası
            if is_ic(c) or _is_connector(c):
                ep = {"refdes": refdes, "pin": str(pin_no),
                      "pin_name": _pin_name(c, pin_no) or None,
                      "type": c.type,
                      "part_number": c.part_number or c.manufacturer_pn,
                      "kind": ("konnektör" if _is_connector(c) else "entegre"),
                      "populated": bool(c.populated)}
                step["reaches"].append(ep)
                # op-amp girişi → aynı kanalın çıkışından devam et
                out_pin, diger_giris, _rol = _opamp_kanali(c, pin_no)
                if out_pin and refdes not in visited_comps:
                    cnet = next((p.net for p in c.pins
                                 if str(p.pin) == out_pin and p.net), None)
                    if cnet and cnet not in visited_nets:
                        visited_comps.add(refdes)
                        engel.update(n for n in diger_giris if n != cnet)
                        ep["continues_through"] = {
                            "in_pin": str(pin_no), "out_pin": out_pin,
                            "out_net": cnet}
                        queue.append((cnet, refdes, depth + 1))
                # geçiş entegresiyse karşı pinden devam et
                elif _is_pass_ic(c) and refdes not in visited_comps:
                    for cp in _counterpart_pins(c, pin_no):
                        cnet = next((p.net for p in c.pins
                                     if str(p.pin) == cp and p.net), None)
                        if cnet and cnet not in visited_nets:
                            visited_comps.add(refdes)
                            ep["continues_through"] = {
                                "in_pin": str(pin_no), "out_pin": cp,
                                "out_net": cnet}
                            queue.append((cnet, refdes, depth + 1))
                # kopya EN SON alınır: continues_through da taşınsın
                endpoints.append(dict(ep, net=net_name))
                continue

            # 3) diğer her şey → yük (yolu sürdürmez)
            if pref in _LOAD_PREFIX or (c.role or ""):
                pass    # aşağıda toplu alınır

        step["loads"] = _loads_on_net(board, net_name, visited_comps)
        steps.append(step)

    text = _format_chain(board, start_refdes, start_pin, steps, broken_at)
    return {
        "start": f"{start_refdes}.{start_pin}",
        "start_net": pin.net,
        "found": True,
        "steps": steps,
        "endpoints": endpoints,
        "broken": bool(broken_at),
        "broken_at": broken_at,
        "text": text,
    }


def _format_chain(board: Board, ref: str, pin: str, steps: list[dict],
                  broken: list[dict]) -> str:
    """Zinciri okunur tek metne çevirir (GUI/sohbet/rapor için)."""
    comp = _comp_of(board, ref)
    head = f"{ref}.{pin}"
    if comp is not None:
        pn = _pin_name(comp, pin)
        if pn:
            head += f" ({pn})"
    lines = [head]
    for st in steps:
        prefix = "  " * min(st["depth"], 6)
        via = ""
        if st["via"]:
            vc = _comp_of(board, st["via"])
            via = f" ─[{st['via']}{' ' + vc.value if vc and vc.value else ''}]→"
        lines.append(f"{prefix}{via} {st['net']}")
        for ep in st["reaches"]:
            name = f" ({ep['pin_name']})" if ep.get("pin_name") else ""
            cont = ""
            if ep.get("continues_through"):
                ct = ep["continues_through"]
                cont = f"  ⇢ içinden geçer: pin {ct['in_pin']} → {ct['out_pin']}"
            lines.append(f"{prefix}    → {ep['refdes']}.{ep['pin']}{name}"
                         f" [{ep['kind']}]{cont}")
        for ld in st["loads"]:
            mark = "" if ld["populated"] else "  ✗DNP"
            lines.append(f"{prefix}    ⊥ {ld['refdes']} "
                         f"{ld.get('value') or ''} {ld.get('role') or ''}{mark}")
    for b in broken:
        lines.append(f"  ✗ KOPUK: {b['refdes']} ({b.get('value') or ''}) "
                     f"{' ↮ '.join(b['between'])} — {b['reason']}")
    return "\n".join(lines)


def find_signal_chains(board: Board, max_chains: int = 200) -> list[dict]:
    """Konnektör pinlerinden başlayan sinyal zincirlerini otomatik çıkarır.

    Güç/ground pinleri atlanır — yalnız sinyal yolları izlenir.
    """
    from .circuits import annotate_net_classes
    annotate_net_classes(board)

    out: list[dict] = []
    for refdes in sorted(board.components):
        comp = board.components[refdes]
        if not _is_connector(comp):
            continue
        for p in comp.pins:
            if not p.net:
                continue
            net = board.net(p.net)
            if net and net.net_class in ("power", "ground"):
                continue
            chain = trace_chain(board, refdes, str(p.pin))
            if not chain.get("found"):
                continue
            # yalnız bir entegreye ulaşan zincirler anlamlı
            ics = [e for e in chain["endpoints"] if e["kind"] == "entegre"]
            if not ics and not chain["broken"]:
                continue
            out.append({
                "from": chain["start"],
                "from_net": chain.get("start_net"),
                "reaches": sorted({e["refdes"] for e in ics}),
                "endpoint_count": len(chain["endpoints"]),
                "hops": len(chain["steps"]),
                "broken": chain["broken"],
                "broken_at": chain["broken_at"],
                "text": chain["text"],
            })
            if len(out) >= max_chains:
                return out
    return out


def analyze_signal_chains(board: Board) -> dict:
    """Zincirleri çıkarır ve ``analysis['signal_chains']``e yazar."""
    chains = find_signal_chains(board)
    broken = [c for c in chains if c["broken"]]
    warnings = []
    for c in broken:
        for b in c["broken_at"]:
            warnings.append(
                f"{c['from']} sinyali {b['refdes']} üzerinde KOPUK "
                f"({b['reason']}) — {' ↮ '.join(b['between'])}")
    result = {
        "chains": chains,
        "summary": {
            "chain_count": len(chains),
            "broken_count": len(broken),
            "reached_ics": sorted({r for c in chains for r in c["reaches"]}),
        },
        "warnings": warnings,
    }
    board.analysis["signal_chains"] = result
    return result


# ============================================================ analog zincir
# Sinyal zinciri op-amp'tan ya da akım ölçme yükseltecinden geçip bir
# ADC/MCU pinine varıyorsa zincirin SAYILARI çıkarılır: toplam kazanç, süzgeç
# kutupları ve toplam −3 dB frekansı, ADC tam skalasına karşılık gelen giriş
# aralığı, op-amp çıkış salınımı ↔ ray. Her sayı kart değerlerinden ya da IC
# veritabanından gelir; bilinmeyen (ör. SPI ile seçilen kazanç) bilinmiyor
# diye yazılır. Analizler (op-amp katları, DC çözüm) bittikten sonra
# ``kart_dosyasi`` başında çalışır → ``signal_chains.analog``.
_ADC_PIN = re.compile(r"ADC|AIN|^AN\d|ANALOG", re.I)
_ADC_IPUCU = re.compile(r"ADC|AIN|ANALOG", re.I)
_VREF_PIN = re.compile(r"^(VREF\+?|VREFP|VREFH|VDDA|AVDD|AREF|VREF_?ADC)$", re.I)
_VDD_PIN = re.compile(r"^(VDD\d*|VCC|DVDD)$", re.I)
_OPAMP_BESLEME = re.compile(r"^(V\+|VCC|VDD|VS\+|V\+S|VCC\+|VPOS)$", re.I)
_VO_FORMUL = re.compile(
    r"VO\s*=\s*V?REF\s*/\s*2\s*[−\-]\s*G\s*[×x*·]\s*\(\s*(\w+)\s*[−\-]\s*(\w+)\s*\)", re.I)
_G_SECENEK = re.compile(r"G\s*=\s*((?:\d+(?:\.\d+)?\s*/\s*)+\d+(?:\.\d+)?)\s*V/V")
_RRO = re.compile(r"rail[- ]?to[- ]?rail[^.;]*(çıkış|output)|(çıkış|output)[^.;]*rail[- ]?to[- ]?rail",
                  re.I)
_DUZ_KAZANC = ("non_inverting_amp", "voltage_follower", "active_low_pass")


def _yuvarla(x: float | None, n: int = 4) -> float | None:
    if x is None or x == 0:
        return x
    return round(x, max(0, n - 1 - int(math.floor(math.log10(abs(x))))))


class _Analog:
    def __init__(self, board: Board):
        from . import fault
        self.b = board
        try:
            self.v = dict(fault.baglam(board).base_v)
        except Exception:  # noqa: BLE001 — DC çözüm yoksa net değerleri
            self.v = {}
        for n, e in ((board.analysis.get("net_values") or {}).get("by_net") or {}).items():
            if isinstance(e, dict) and isinstance(e.get("voltage"), (int, float)):
                self.v.setdefault(n, float(e["voltage"]))
        self.ground = {n for n, x in board.nets.items() if x.net_class == "ground"}
        self.kapsanan: set[tuple[str, str]] = set()     # (op-amp, çıkış neti)
        self.kanallar: dict[str, list[dict]] = {}
        for d in (board.analysis.get("opamps") or {}).get("devices") or []:
            if isinstance(d, dict):
                self.kanallar[d.get("refdes")] = d.get("channels") or []

    # ---------------------------------------------------------- yardımcılar
    def _ohm(self, ref: str) -> float | None:
        from .topology import parse_r
        c = self.b.components.get(ref.split(" ")[0])
        return parse_r(c.value) if c is not None else None

    def _farad(self, ref: str) -> float | None:
        from .topology import parse_c
        c = self.b.components.get(ref.split(" ")[0])
        return parse_c(c.value) if c is not None else None

    def _diger(self, comp, net):
        return next((p.net for p in comp.pins if p.net and p.net != net), None)

    def _kanal(self, ref: str, out_net: str) -> dict | None:
        return next((k for k in self.kanallar.get(ref) or []
                     if (k.get("nets") or {}).get("out") == out_net), None)

    def _yol(self, ch: dict, ep: dict) -> list[tuple[str, str | None, str | None]]:
        """Uç noktadan geriye (net, üzerinden gelinen eleman, önceki net)."""
        adim = {s["net"]: s for s in ch["steps"]}
        yol, net, gorulen = [], ep["net"], set()
        while net in adim and net not in gorulen:
            gorulen.add(net)
            via = adim[net]["via"]
            onceki = None
            if via:
                gecis = next((e for e in ch["endpoints"] if e["refdes"] == via and
                              (e.get("continues_through") or {}).get("out_net") == net), None)
                if gecis:
                    onceki = gecis["net"]
                else:
                    c = self.b.components.get(via)
                    onceki = self._diger(c, net) if c is not None else None
            yol.append((net, via, onceki))
            net = onceki
            if net is None:
                break
        return list(reversed(yol))

    def _sont_yukleri(self, net: str) -> tuple[list[tuple[str, float]], list[tuple[str, float]]]:
        """Netten toprağa giden (direnç, kondansatör) — RC/bölücü kutbu için."""
        rs, cs = [], []
        for r, _p in self.b.nets[net].connections:
            c = self.b.components.get(r)
            if c is None or c.pin_count != 2 or not c.populated:
                continue
            if self._diger(c, net) not in self.ground:
                continue
            if c.type == "Resistor" and self._ohm(r):
                rs.append((r, self._ohm(r)))
            elif c.type == "Capacitor" and self._farad(r):
                cs.append((r, self._farad(r)))
        return rs, cs

    # ---------------------------------------------------------- katlar
    def _opamp_kati(self, ref: str, kn: dict) -> dict:
        g = (kn.get("gain") or {})
        el = kn.get("elements") or {}
        k = {"tur": "op-amp", "refdes": ref, "yapi": kn.get("label"),
             "kazanc": g.get("v_per_v")}
        formul = str(g.get("formula") or "")
        rf = sum(filter(None, (self._ohm(x) for x in el.get("rf") or []))) or None
        cf = sum(filter(None, (self._farad(x) for x in el.get("cf") or []))) or None
        rg = self._ohm((el.get("rg") or [""])[0]) if el.get("rg") else None
        rin = self._ohm((el.get("rin") or [""])[0]) if el.get("rin") else None
        model = None
        if kn.get("config") == "voltage_follower":
            model = lambda w: 1.0  # noqa: E731
        elif rf and formul.startswith("1 +") and rg:
            model = (lambda w, rf=rf, cf=cf, rg=rg:
                     1 + (rf / (1 + 1j * w * rf * cf) if cf else rf) / rg)
        elif rf and rin and formul.lstrip().startswith(("−", "-")):
            model = (lambda w, rf=rf, cf=cf, rin=rin:
                     -(rf / (1 + 1j * w * rf * cf) if cf else rf) / rin)
        k["_model"] = model
        if kn.get("cutoff_hz"):
            k["_kutup"] = {"kaynak": f"{ref} geri besleme Rf∥Cf ("
                           + "/".join(x.split(" ")[0] for x in (el.get("rf") or []) + (el.get("cf") or []))
                           + ")", "fc_hz": _yuvarla(kn["cutoff_hz"])}
        k["_duz"] = kn.get("config") in _DUZ_KAZANC and (
            kn.get("config") == "voltage_follower" or formul.startswith("1 +"))
        return k

    def _rc_kati(self, via: str, net: str, onceki: str | None) -> dict | None:
        rs_ohm = self._ohm(via)
        if not rs_ohm:
            return None
        rps, cs = self._sont_yukleri(net)
        rp = 1.0 / sum(1.0 / o for _r, o in rps) if rps else None
        c = sum(f for _r, f in cs) if cs else None
        if rp is None and c is None:
            return {"tur": "seri direnç", "r": f"{via} ({self.b.components[via].value})",
                    "_model": lambda w: 1.0}
        bol = rp / (rs_ohm + rp) if rp else 1.0
        rth = rs_ohm * rp / (rs_ohm + rp) if rp else rs_ohm
        k = {"tur": ("RC alçak geçiren" if c else "direnç bölücü"),
             "r": f"{via} ({self.b.components[via].value})"}
        if rps:
            k["r_toprak"] = ", ".join(f"{r} ({self.b.components[r].value})" for r, _o in rps)
            k["bolme"] = _yuvarla(bol)
        if c:
            k["c"] = ", ".join(f"{r} ({self.b.components[r].value})" for r, _f in cs)
            fc = 1 / (2 * math.pi * rth * c)
            k["fc_hz"] = _yuvarla(fc)
            k["_kutup"] = {"kaynak": f"{via}/" + "/".join(r for r, _f in cs) + " RC",
                           "fc_hz": _yuvarla(fc)}
        k["_model"] = (lambda w, bol=bol, rth=rth, c=c: bol / (1 + 1j * w * rth * c) if c else bol)
        k["_duz"] = True
        return k

    @staticmethod
    def _f3db(modeller) -> float | None:
        def h(f):
            w = 2 * math.pi * f
            t = 1.0 + 0j
            for m in modeller:
                t *= m(w)
            return abs(t)
        h0 = h(1e-3)
        if not h0:
            return None
        hedef = h0 / math.sqrt(2)
        f, onceki = 0.01, 1e-3
        while f < 1e9:
            if h(f) < hedef:
                lo, hi = onceki, f
                for _ in range(60):
                    mid = math.sqrt(lo * hi)
                    if h(mid) < hedef:
                        hi = mid
                    else:
                        lo = mid
                return _yuvarla(math.sqrt(lo * hi))
            onceki, f = f, f * 1.1
        return None

    # ---------------------------------------------------------- ADC ucu
    def _adc(self, ref: str, pin: str, net: str) -> dict:
        from .circuits import ic_bilgisi, ic_metinleri, ic_pin_kaydi
        c = self.b.components[ref]
        ad = _pin_name(c, pin)
        e: dict = {"pin": f"{ref}.{pin}" + (f" ({ad})" if ad else "")}
        info = ic_bilgisi(self.b, c)
        pk = ic_pin_kaydi(info, ad) if info else {}
        pk_metin = " ".join(str(v) for v in pk.values()) if pk else ""
        tum = " ".join(ic_metinleri(info)) + " " + str(info.get("how_it_works") or "")
        if ad and _ADC_PIN.search(ad):
            e["kanit"] = "pin adı"
        elif re.search(r"\bADC\b|analog giriş|analog input", pk_metin, re.I):
            e["kanit"] = "IC veritabanı pin tablosu"
        elif _ADC_IPUCU.search(net) and re.search(r"\bADC\b", tum):
            e["kanit"] = f"ipucu: net adı {net} + IC veritabanında ADC çevre birimi"
        else:
            e["kanit"] = None
            e["not"] = "ADC girişi olduğu doğrulanamadı (pin adı / IC veritabanı pin tablosu yok)"
            return e
        vref = kaynak = None
        for p in c.pins:
            if p.name and _VREF_PIN.match(p.name.strip()) and self.v.get(p.net):
                vref, kaynak = self.v[p.net], f"{ref}.{p.name} ({p.net})"
                break
        if vref is None:
            sup = [s.get("name", "") for s in (info.get("electrical") or {}).get("supply") or []
                   if isinstance(s, dict)]
            vdd = next((p for p in c.pins if p.name and _VDD_PIN.match(p.name.strip())
                        and self.v.get(p.net)), None)
            if vdd is not None and any(re.search(r"VDDA|VREF", x, re.I) for x in sup):
                vref = self.v[vdd.net]
                kaynak = (f"varsayım: VREF+/VDDA pini netlistte yok — {ref} VDD rayı "
                          f"({vdd.net}) kabul edildi")
        if vref is not None:
            e["vref_v"] = _yuvarla(vref)
            e["vref_kaynagi"] = kaynak
        return e

    # ---------------------------------------------------------- zincirler
    def zincir(self, ch: dict, kaynak: str) -> list[dict]:
        """İzdeki her son entegre ucu için (op-amp'tan geçen) analog zincir."""
        out = []
        for ep in ch["endpoints"]:
            if ep["kind"] != "entegre" or ep.get("continues_through"):
                continue
            yol = self._yol(ch, ep)
            katlar, metin = [], [kaynak]
            for net, via, onceki in yol:
                if via:
                    vc = self.b.components.get(via)
                    gecis = next((e for e in ch["endpoints"] if e["refdes"] == via and
                                  (e.get("continues_through") or {}).get("out_net") == net), None)
                    if gecis and via in self.kanallar:
                        kn = self._kanal(via, net)
                        if kn is None:
                            continue
                        k = self._opamp_kati(via, kn)
                        katlar.append(k)
                        self.kapsanan.add((via, net))
                        metin.append(f"{via} ({kn.get('label')}"
                                     + (f", ×{k['kazanc']:g}" if k.get("kazanc") else "") + ")")
                    elif gecis:
                        katlar.append({"tur": "geçiş entegresi", "refdes": via, "_model": None})
                        metin.append(via)
                    elif vc is not None and vc.type == "Resistor":
                        k = self._rc_kati(via, net, onceki)
                        if k:
                            katlar.append(k)
                        metin.append(f"{via} {vc.value or ''}".strip())
                    else:
                        katlar.append({"tur": "seri eleman", "refdes": via, "_model": None})
                        metin.append(via)
                metin.append(net)
            if not any(k["tur"] == "op-amp" for k in katlar):
                continue
            ep_pin = f"{ep['refdes']}.{ep['pin']}" + (f" ({ep['pin_name']})"
                                                       if ep.get("pin_name") else "")
            metin.append(ep_pin)
            e: dict = {"kaynak": kaynak, "hedef": ep_pin, "yol": " → ".join(metin)}
            gor = []
            for k in katlar:
                g = {x: k[x] for x in ("tur", "refdes", "yapi", "kazanc", "r", "r_toprak",
                                       "bolme", "c", "fc_hz") if k.get(x) is not None}
                gor.append(g)
            e["katlar"] = gor
            modeller = [k.get("_model") for k in katlar]
            kazanc = None
            if modeller and all(modeller):
                kazanc = 1.0
                for m in modeller:
                    kazanc *= m(0.0).real
                e["kazanc_v_v"] = _yuvarla(kazanc)
            kutup = [k["_kutup"] for k in katlar if k.get("_kutup")]
            if kutup:
                e["kutuplar"] = kutup
                if modeller and all(modeller):
                    f3 = self._f3db(modeller)
                    if f3:
                        e["f_3db_hz"] = f3
            adc = self._adc(ep["refdes"], ep["pin"], ep["net"])
            vref = adc.get("vref_v")
            if vref and kazanc and all(k.get("_duz") for k in katlar
                                       if k["tur"] in ("op-amp", "RC alçak geçiren",
                                                       "direnç bölücü")):
                adc["tam_skala_giris_v"] = [0.0, _yuvarla(vref / kazanc)]
            e["adc"] = adc
            son_op = next((k for k in reversed(katlar) if k["tur"] == "op-amp"), None)
            if son_op:
                e["cikis_salinimi"] = self._salinim(son_op["refdes"], vref)
            out.append(e)
        return out

    def _salinim(self, ref: str, vref: float | None) -> dict:
        from .circuits import ic_bilgisi, ic_metinleri
        c = self.b.components[ref]
        bes = next((self.v.get(p.net) for p in c.pins
                    if p.name and _OPAMP_BESLEME.match(p.name.strip()) and self.v.get(p.net)), None)
        info = ic_bilgisi(self.b, c)
        e: dict = {"besleme_v": _yuvarla(bes) if bes else None}
        pn = c.manufacturer_pn or c.part_number or c.value
        if not info:
            e["rail_to_rail"] = None
            e["not"] = (f"{pn} IC veritabanında yok — çıkış salınımı bilinmiyor; "
                        "rail-to-rail varsayılmadı")
        else:
            rr = bool(_RRO.search(" ".join(ic_metinleri(info)) + " " + str(info.get("category"))))
            e["rail_to_rail"] = True if rr else None
            if not rr:
                e["not"] = "IC veritabanında rail-to-rail çıkış bilgisi yok"
        if bes and vref and vref >= bes - 0.05 and e["rail_to_rail"] is not True:
            e["uyari"] = (f"ADC tam skalası {vref:g} V = op-amp beslemesi {bes:g} V: çıkış "
                          "raya kadar çıkamıyorsa üst uç kırpılır — veri sayfasından doğrulanmalı")
        return e

    def akim_olcme(self) -> list[dict]:
        """IC veritabanında 'VO = VREF/2 − G × (SNx − SPx)' formülü olan akım
        ölçme yükselteci çıkışları: şönt, ofset, ölçek (kazanç seçeneğiyle)."""
        from .circuits import ic_bilgisi, ic_pin_kaydi
        out = []
        for ref in sorted(self.b.components):
            c = self.b.components[ref]
            if not is_ic(c):
                continue
            info = ic_bilgisi(self.b, c)
            if not info:
                continue
            adlar = {(p.name or "").upper(): p for p in c.pins if p.name}
            for p in sorted(c.pins, key=lambda x: str(x.pin)):
                if not p.name or not p.net:
                    continue
                pk = ic_pin_kaydi(info, p.name)
                txt = " ".join(str(v) for v in pk.values()) if pk else ""
                m = _VO_FORMUL.search(txt)
                if not m:
                    continue
                sn, sp = adlar.get(m.group(1).upper()), adlar.get(m.group(2).upper())
                ref_pin = next((q for q in c.pins if q.name and
                                q.name.strip().upper() in ("REF", "VREF")), None)
                e: dict = {"kaynak": f"{ref}.{p.pin} ({p.name})",
                           "formul": f"{m.group(0)} (IC veritabanı)"}
                if sn is None or sp is None or not sn.net or not sp.net:
                    continue        # genel formül (SNx/SPx) ya da giriş pinleri bağlı değil
                sont = next((r for r, _q in self.b.nets[sp.net].connections
                             if self.b.components.get(r) is not None
                             and self.b.components[r].type == "Resistor"
                             and set(self.b.components[r].connected_nets()) == {sp.net, sn.net}),
                            None)
                rs = self._ohm(sont) if sont else None
                vref = self.v.get(ref_pin.net) if ref_pin is not None and ref_pin.net else None
                gm = _G_SECENEK.search(txt)
                gler = [float(x) for x in re.split(r"\s*/\s*", gm.group(1))] if gm else []
                o: dict = {"sont": f"{sont} ({self.b.components[sont].value})" if sont else None,
                           "yon": f"akım {sp.net} → {sn.net} yönünde arttıkça çıkış artar"}
                if vref is not None:
                    o["vref_v"] = _yuvarla(vref)
                    o["sifir_akim_v"] = _yuvarla(vref / 2)
                if gler:
                    o["kazanc_secenekleri"] = gler
                if "SPI" in txt:
                    o["kazanc_secimi"] = "SPI yazmacıyla — karttan belirlenemez"
                if rs and gler:
                    o["olcek_mv_per_a"] = {f"{g:g}": _yuvarla(g * rs * 1000) for g in gler}
                e["olcum"] = o
                ch = trace_chain(self.b, ref, str(p.pin))
                hedef = [x for x in ch.get("endpoints") or []
                         if x["kind"] == "entegre" and x["refdes"] != ref]
                if hedef:
                    x = hedef[0]
                    e["hedef"] = f"{x['refdes']}.{x['pin']}" + (f" ({x['pin_name']})"
                                                               if x.get("pin_name") else "")
                    adc = self._adc(x["refdes"], x["pin"], x["net"])
                    if adc.get("vref_v") and vref is not None and rs and gler:
                        adc["akim_araligi_a"] = {
                            f"{g:g}": [_yuvarla((0 - vref / 2) / (g * rs)),
                                       _yuvarla((adc["vref_v"] - vref / 2) / (g * rs))]
                            for g in gler}
                    e["adc"] = adc
                out.append(e)
        return out


def analog_zincirleri(board: Board) -> list[dict]:
    """Op-amp'tan / akım ölçme yükseltecinden ADC/MCU pinine giden zincirler."""
    an = _Analog(board)
    out: list[dict] = []
    for c in (board.analysis.get("signal_chains") or {}).get("chains") or []:
        ref, _, pin = str(c.get("from") or "").partition(".")
        if not ref or ref not in board.components:
            continue
        ch = trace_chain(board, ref, pin)
        if not ch.get("found"):
            continue
        out += an.zincir(ch, f"{c['from']} ({c.get('from_net')})")
    for ref, kanallar in an.kanallar.items():
        if ref not in board.components:
            continue
        for kn in kanallar:
            pin = (kn.get("pins") or {}).get("in_p")
            if not pin or (ref, (kn.get("nets") or {}).get("out")) in an.kapsanan:
                continue
            # bağlantısı konnektörden gelmeyen op-amp: zincir kendi girişinden
            kaynak = f"{ref}.{pin} (IN+, {(kn.get('nets') or {}).get('in_p')})"
            out += an.zincir(_girisli(board, ref, pin), kaynak)
    out += an.akim_olcme()
    return out


def _girisli(board: Board, ref: str, pin: str) -> dict:
    """Op-amp girişinden başlayan iz: trace_chain başlangıç bileşenini
    ziyaret edilmiş saydığından op-amp içinden geçemez; iz çıkış pininden
    kurulur, başa giriş neti ve op-amp geçişi eklenir."""
    comp = board.components[ref]
    net = next((p.net for p in comp.pins if str(p.pin) == str(pin)), None)
    out_pin, diger, _r = _opamp_kanali(comp, pin)
    if not net or not out_pin:
        return {"steps": [], "endpoints": []}
    out_net = next((p.net for p in comp.pins if str(p.pin) == out_pin), None)
    yeni = trace_chain(board, ref, out_pin, engel=set(diger) | {net})
    ep = {"refdes": ref, "pin": str(pin), "pin_name": _pin_name(comp, pin) or None,
          "kind": "entegre", "net": net,
          "continues_through": {"in_pin": str(pin), "out_pin": out_pin, "out_net": out_net}}
    adim = [{"net": net, "depth": 0, "via": None, "reaches": [], "loads": []}]
    for s in yeni["steps"]:
        s = dict(s)
        if s["net"] == out_net and s["via"] is None:
            s["via"] = ref
        adim.append(s)
    return {**yeni, "steps": adim, "endpoints": [ep] + yeni["endpoints"]}


def isle_analog(board: Board) -> list[dict]:
    """``signal_chains.analog`` bölümünü yazar (kart dosyası adımında)."""
    sc = board.analysis.get("signal_chains")
    if not isinstance(sc, dict):
        return []
    try:
        analog = analog_zincirleri(board)
    except Exception as e:  # noqa: BLE001 — tek analiz hatası kartı düşürmez
        analog = []
        sc.setdefault("warnings", []).append(f"analog zincir analizi: {type(e).__name__}: {e}")
    if analog:
        sc["analog"] = analog
        sc.setdefault("summary", {})["analog_count"] = len(analog)
    return analog
