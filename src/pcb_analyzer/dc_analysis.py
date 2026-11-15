"""Kodla DC çözümleme ve test erişimi (model kullanılmaz).

- ``solve_dc``: onaylı rayların gerilimlerinden direnç ağlarını (bölücü, pull-up/pull-down) çözer.
  Bir net yalnız şu durumda çözülür: üzerindeki diğer bağlantılar DC'de akım çekmez (kondansatör,
  test noktası, datasheet'e göre giriş/NC olan entegre pini, boştaki konnektör). Bir entegre çıkışı,
  datasheet'i olmayan entegre, ayrık parça veya değeri okunamayan direnç ağı "çözülemez" yapar;
  tahmin yapılmaz. 0 Ω, ferrit ve bobin kısa devre sayılır.
- ``analyse_regulator``: regülatör girişi/çıkışı datasheet pin adlarından; çıkış gerilimi FB/ADJ
  bölücüsünden (Vout = Vfb·(1 + Rüst/Ralt)) veya datasheet'teki sabit değerden; onaylı rayla karşılaştırma.
- ``power_tree``: regülatörler ve raylar arasındaki ferrit/0 Ω/bobinlerle kod güç ağacı.
- ``control_pins``: EN/SEL/RESET/IN… pinlerinin varsayılan durumu (ray, çekme direnci, sürücü).
- ``test_access``: entegre pinlerinin net'lerine test noktası/konnektörden erişim ve blok kapsamı.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .circuit import _is_capacitor, _is_resistor, format_ohm, opamp_channels, parse_resistance
from .discrepancy import _is_input, _is_nc, parse_voltage_range
from .loading import LoadedBoard
from .netlist.classify import CONNECTOR, DISCRETE, IC, PASSIVE, TEST_POINT
from .rails import GROUND, NEGATIVE, POSITIVE
from .text import fold, key_fold, natural_key

MAX_SOLVE_NODES = 80
DEFAULT_TOLERANCE = 0.05          # direnç/ray toleransı bilinmediğinde ±%5
MATCH_TOLERANCE = 0.05

_REG_WORDS = ("regulator", "ldo", "dc/dc", "dc-dc", "buck", "boost", "converter", "donusturucu",
              "sarj pompa", "charge pump", "evirici", "inverter")
_IN_NAMES = {"IN", "VIN", "VI", "PVIN", "AVIN", "INPUT", "VIN1"}
_IN_FALLBACK = {"V+", "VCC", "VDD"}
_OUT_NAMES = {"OUT", "VOUT", "VO", "OUTPUT", "OUT1", "VOUT1"}
_SW_NAMES = {"SW", "LX", "PH", "SW1"}
_FB_NAMES = {"FB", "VFB", "ADJ", "FB/ADJ", "ADJ/FB", "VADJ", "ADJUST"}
_CONTROL_NAME = re.compile(
    r"^(EN\w*|\w+_EN|ENABLE|SHDN\w*|SD|RST\w*|RESET\w*|MR|SEL\w*|S[0-3]|A[0-3]|IN\d*|CS\w*|WP|CTRL\w*|LE|"
    r"MODE\w*|PD\w*|STBY|SYNC|INH|OE|PWDN|SLEEP)$")
_CONTROL_TEXT = ("kontrol", "enable", "etkin", "lojik", "logic", "secim", "select", "reset", "shutdown", "kapatma")
_CRITICAL_NAME = re.compile(r"(OUT|CLK|REF|FB|ADJ|RST|RESET|EN\b|SEL|PG|FAULT|ALERT|INT)")
_VIH = ("lojik high", "logic high", "vih", "yuksek seviye")
_VIL = ("lojik low", "logic low", "vil", "dusuk seviye")
_VFB = ("geri besleme", "feedback", "vfb", "referans gerilimi", "reference voltage", "vref", "adj")


def _clean_name(name: str | None) -> str:
    return (name or "").strip().upper().replace(" ", "").lstrip("~/!").rstrip("#")


def _is_short(comp) -> bool:
    t = fold(comp.type or "")
    prefix = re.match(r"[A-Za-z]*", comp.refdes).group(0).upper()
    if "ferrite" in t or "bead" in t or "inductor" in t or "bobin" in t:
        return True
    if not t and prefix in ("FB", "L", "IND"):
        return True
    return _is_resistor(comp) and parse_resistance(comp.value) == 0


def _is_diode(comp) -> bool:
    t = fold(comp.type or "")
    return "diode" in t or "diyot" in t or "tvs" in t or (not t and comp.refdes.upper().startswith("D"))


def _spec_value(ds, needles) -> tuple[str, str] | None:
    for key, value in ds.specs.items():
        k = key_fold(key)
        if any(n in k for n in needles) and isinstance(value, (str, int, float)):
            return str(key), str(value)
    return None


def _volts(text: str | None) -> float | None:
    rng = parse_voltage_range(text) if text else None
    if not rng:
        return None
    lo, hi, _ = rng
    return round((lo + hi) / 2, 4)


@dataclass
class DCResult:
    net: str
    voltage: float
    basis: str                        # "divider" | "pull" | "short"
    elements: list[str] = field(default_factory=list)
    fixed: list[str] = field(default_factory=list)
    conditions: list[str] = field(default_factory=list)
    expression: str | None = None
    confidence: str = "high"

    def to_dict(self) -> dict:
        return {"net": self.net, "voltage": self.voltage, "basis": self.basis, "elements": self.elements,
                "fixed_by": self.fixed, "conditions": self.conditions, "expression": self.expression,
                "confidence": self.confidence}


class BoardAnalysis:
    """Bir kart + onaylı raylar için kod çözümlemeleri; bir kez hesaplanır, her yerde aynı sonuç."""

    def __init__(self, board: LoadedBoard, rails: dict[str, dict]) -> None:
        self.board, self.rails = board, rails
        nl = board.netlist
        self.comps = nl.components
        self.members = {n.name: [(r, p) for r, p in n.members] for n in nl.nets.values()}
        self.net_of = {(c.refdes, p.pin): p.net for c in nl.components.values() for p in c.pins}
        self._ds_pin = {}
        for refdes in nl.components:
            ds = board.datasheet_for(refdes)
            if ds is not None:
                for p in ds.pins:
                    self._ds_pin[(refdes, p.number)] = p
        self._group_nets()
        self.dc: dict[str, DCResult] = {}
        self.unsolved: dict[str, str] = {}
        self._solve()
        self.regulators = {r: reg for r in sorted(nl.components, key=natural_key)
                           if (reg := self._regulator(r)) is not None}
        self.controls = {r: c for r in sorted(nl.components, key=natural_key) if (c := self._controls(r))}

    # --- yardımcılar -------------------------------------------------------------------------
    def ds_pin(self, refdes, pin):
        return self._ds_pin.get((refdes, pin))

    def pin_label(self, refdes, pin) -> str:
        dsp = self.ds_pin(refdes, pin)
        return f"{refdes}.{pin}" + (f" ({dsp.name})" if dsp and dsp.name else "")

    def rail_voltage(self, net) -> float | None:
        rail = self.rails.get(net)
        if not rail:
            return None
        if rail.get("type") == GROUND:
            return 0.0
        return rail.get("nominal_voltage")

    def known_voltage(self, net) -> float | None:
        """Ray (veya raya kısa devre) ya da çözülmüş net gerilimi."""
        if net in self.rails:
            return self.rail_voltage(net)
        res = self.dc.get(net)
        return res.voltage if res else None

    def populated_members(self, net):
        return [(r, p) for r, p in self.members.get(net, []) if self.comps[r].populated]

    def _hi_z(self, refdes, pin) -> bool:
        """Entegre pini DC'de akım çekmeyen giriş mi (datasheet'e göre)?"""
        dsp = self.ds_pin(refdes, pin)
        if dsp is None:
            return False
        if _is_nc(dsp):
            return True
        name = _clean_name(dsp.name)
        if name in _FB_NAMES:
            return True
        chans = opamp_channels(self.board, refdes)
        if any(pin in (ch["inv"], ch["ninv"]) for ch in chans.values()):
            return True
        if any(pin == ch["out"] for ch in chans.values()):
            return False
        return _is_input(dsp) and not name.startswith("OUT")

    # --- net grupları (kısa devreler) ---------------------------------------------------------
    def _group_nets(self) -> None:
        parent: dict[str, str] = {n: n for n in self.members}

        def find(n):
            while parent[n] != n:
                parent[n] = parent[parent[n]]
                n = parent[n]
            return n

        self.shorts: list[tuple[str, str, str]] = []      # (refdes, net_a, net_b)
        for c in self.comps.values():
            if not c.populated or len(c.pins) != 2 or self.board.category(c.refdes) != PASSIVE:
                continue
            a, b = (p.net for p in c.pins)
            if a and b and a != b and a in parent and b in parent and _is_short(c):
                self.shorts.append((c.refdes, a, b))
                parent[find(a)] = find(b)
        self.group = {n: find(n) for n in parent}
        self.group_nets: dict[str, list[str]] = {}
        for n, g in self.group.items():
            self.group_nets.setdefault(g, []).append(n)

    # --- DC çözümü ----------------------------------------------------------------------------
    def _solve(self) -> None:
        short_refs = {r for r, _, _ in self.shorts}
        fixed: dict[str, float] = {}
        blocked: dict[str, str] = {}
        conditions: dict[str, list[str]] = {}
        for g, nets in self.group_nets.items():
            volts = {n: self.rail_voltage(n) for n in nets if n in self.rails}
            if volts:
                values = set(volts.values())
                if None in values:
                    blocked[g] = f"{', '.join(sorted(n for n, v in volts.items() if v is None))} rayının gerilimi onaylanmadı"
                elif max(values) - min(values) > 0.01 * max(1.0, max(abs(v) for v in values)):
                    blocked[g] = "farklı gerilimli raylar kısa devre parçasıyla birleşiyor"
                else:
                    fixed[g] = next(iter(values))
        edges: dict[str, list[tuple[str, str, float, str]]] = {}   # (direnç, karşı grup, Ω, karşı net)
        for g, nets in self.group_nets.items():
            if g in fixed:
                continue
            notes = conditions.setdefault(g, [])
            for net in nets:
                for refdes, pin in self.populated_members(net):
                    comp = self.comps[refdes]
                    cat = self.board.category(refdes)
                    if refdes in short_refs or cat == TEST_POINT:
                        continue
                    if cat == PASSIVE and len(comp.pins) == 2 and _is_resistor(comp):
                        other = next((p.net for p in comp.pins if p.pin != pin), None)
                        value = parse_resistance(comp.value)
                        if not other or other not in self.group:
                            continue
                        if value is None:
                            blocked[g] = f"{refdes} değeri okunamadı ({comp.value!r})"
                            continue
                        if self.group[other] != g:
                            edges.setdefault(g, []).append((refdes, self.group[other], value, other))
                        if comp.value_source == "mpn":
                            notes.append(f"{refdes} değeri MPN'den çıkarıldı ({comp.value})")
                    elif cat == PASSIVE and _is_capacitor(comp):
                        continue
                    elif cat == PASSIVE and _is_diode(comp):
                        notes.append(f"{refdes} (diyot) iletimde değil varsayıldı")
                    elif cat == CONNECTOR:
                        notes.append(f"{refdes}.{pin} konnektörü boşta (dış bağlantı yok)")
                    elif cat == IC:
                        if self.board.datasheet_for(refdes) is None:
                            blocked[g] = f"{refdes}.{pin}: entegrenin datasheet'i yok, pin yönü bilinmiyor"
                        elif not self._hi_z(refdes, pin):
                            blocked[g] = f"{self.pin_label(refdes, pin)} bu net'i sürüyor olabilir"
                    elif cat == DISCRETE:
                        blocked[g] = f"{refdes} ayrık parçası DC akım yolu oluşturabilir"
                    else:
                        blocked[g] = f"{refdes} ({comp.type or 'türü bilinmiyor'}) DC davranışı bilinmiyor"
        # Bilinmeyen gruplar arası bağlı kümeler
        seen: set[str] = set()
        for start in self.group_nets:
            if start in fixed or start in seen:
                continue
            comp_groups, stack = [], [start]
            seen.add(start)
            while stack:
                g = stack.pop()
                comp_groups.append(g)
                for _r, other, _v, _n in edges.get(g, []):
                    if other not in fixed and other not in seen:
                        seen.add(other)
                        stack.append(other)
            touched = sorted({o for g in comp_groups for _r, o, _v, _n in edges.get(g, []) if o in fixed})
            reason = next((blocked[g] for g in comp_groups if g in blocked), None)
            if reason is None and not touched:
                reason = "hiçbir onaylı raya direnç yolu yok (yüzer)"
            if reason is None and len(comp_groups) > MAX_SOLVE_NODES:
                reason = "direnç ağı çok büyük"
            if reason is not None:
                for g in comp_groups:
                    for n in self.group_nets[g]:
                        self.unsolved[n] = reason
                continue
            self._solve_component(comp_groups, edges, fixed, conditions)
        # Raya kısa devre olan, kendisi ray olmayan net'ler
        for g, v in fixed.items():
            for n in self.group_nets[g]:
                if n not in self.rails:
                    rails = sorted(m for m in self.group_nets[g] if m in self.rails)
                    elems = sorted({r for r, a, b in self.shorts if self.group[a] == g}, key=natural_key)
                    self.dc[n] = DCResult(n, v, "short", elems, rails,
                                          expression=f"{', '.join(elems)} üzerinden {', '.join(rails)} rayına bağlı")

    def _solve_component(self, groups, edges, fixed, conditions) -> None:
        index = {g: i for i, g in enumerate(groups)}
        n = len(groups)
        a = [[0.0] * n for _ in range(n)]
        rhs = [0.0] * n
        elements: set[str] = set()
        for g in groups:
            i = index[g]
            for refdes, other, value, _net in edges.get(g, []):
                elements.add(refdes)
                gval = 1e9 if value <= 0 else 1.0 / value
                a[i][i] += gval
                if other in fixed:
                    rhs[i] += gval * fixed[other]
                else:
                    a[i][index[other]] -= gval
        volts = _gauss(a, rhs)
        if volts is None:
            for g in groups:
                for net in self.group_nets[g]:
                    self.unsolved[net] = "denklem çözülemedi"
            return
        fixed_nets = sorted({nn if nn in self.rails else self._rail_name(o)
                             for g in groups for _r, o, _v, nn in edges.get(g, []) if o in fixed}, key=natural_key)
        notes = sorted({c for g in groups for c in conditions.get(g, [])})
        elems = sorted(elements, key=natural_key)
        expression = None
        if n == 1:
            to_fixed = [(r, o, v, nn) for r, o, v, nn in edges.get(groups[0], []) if o in fixed]
            parts = [f"{r} {format_ohm(v)} → {nn if nn in self.rails else self._rail_name(o)} ({fixed[o]:g} V)"
                     for r, o, v, nn in to_fixed]
            expression = ("bölücü: " if len({o for _, o, _, _ in to_fixed}) > 1 else "çekme: ") + ", ".join(parts)
        for g in groups:
            v = round(volts[index[g]], 4)
            basis = "divider" if len({o for gg in groups for _r, o, _v, _n in edges.get(gg, []) if o in fixed}) > 1 else "pull"
            conf = "medium" if notes else "high"
            for net in self.group_nets[g]:
                self.dc[net] = DCResult(net, v, basis, elems, fixed_nets, list(notes), expression, conf)

    def _rail_name(self, group) -> str:
        nets = sorted((m for m in self.group_nets[group] if m in self.rails), key=natural_key)
        return nets[0] if nets else group

    # --- regülatörler ------------------------------------------------------------------------
    def _regulator(self, refdes: str) -> dict | None:
        comp = self.comps[refdes]
        ds = self.board.datasheet_for(refdes)
        if ds is None or not comp.populated or self.board.category(refdes) != IC:
            return None
        text = fold(" ".join(str(x) for x in (ds.part_type, ds.purpose, comp.description, comp.type) if x))
        roles: dict[str, str] = {}
        for p in ds.pins:
            name = _clean_name(p.name)
            for role, names in (("in", _IN_NAMES), ("out", _OUT_NAMES), ("sw", _SW_NAMES), ("fb", _FB_NAMES),
                                ("in_fallback", _IN_FALLBACK)):
                if name in names and (refdes, p.number) in self.net_of:
                    roles.setdefault(role, p.number)
        if not any(w in text for w in _REG_WORDS) or not ({"out", "sw"} & roles.keys()):
            return None
        in_pin = roles.get("in") or roles.get("in_fallback")
        out_pin = roles.get("out")
        notes: list[str] = []
        out_net = self.net_of.get((refdes, out_pin)) if out_pin else None
        if out_net is None and roles.get("sw"):
            sw_net = self.net_of.get((refdes, roles["sw"]))
            via = [(r, o) for r, a, b in self.shorts for o in (a, b) if sw_net in (a, b) and o != sw_net]
            if via:
                out_net = via[0][1]
                notes.append(f"Çıkış {via[0][0]} bobini üzerinden {out_net} olarak alındı.")
        in_net = self.net_of.get((refdes, in_pin)) if in_pin else None
        entry = {"refdes": refdes, "input_pin": f"{refdes}.{in_pin}" if in_pin else None, "input_net": in_net,
                 "input_voltage": self.known_voltage(in_net),
                 "output_pin": f"{refdes}.{out_pin or roles.get('sw')}", "output_net": out_net,
                 "rail_voltage": self.rail_voltage(out_net) if out_net in self.rails else None,
                 "feedback_pin": f"{refdes}.{roles['fb']}" if "fb" in roles else None,
                 "feedback_voltage": None, "expected_output": None, "basis": None, "expression": None,
                 "elements": [], "match": None, "deviation_percent": None, "notes": notes, "confidence": "high"}
        if "fb" in roles:
            self._feedback(entry, ds, refdes, roles["fb"], out_net)
        if entry["expected_output"] is None:
            spec = _spec_value(ds, ("cikis gerilimi", "output voltage"))
            rng = parse_voltage_range(spec[1]) if spec else None
            if rng and rng[0] == rng[1]:
                entry.update(expected_output=rng[0], basis="datasheet_fixed", expression=f"{spec[0]}: {spec[1]}")
            elif spec and "fb" not in roles:
                entry["notes"].append(f"Datasheet çıkış gerilimi aralık olarak verilmiş ({spec[1]}); sabit değer alınmadı.")
        if out_net and out_net not in self.rails:
            entry["notes"].append(f"Çıkış net'i ({out_net}) onaylı bir ray değil.")
        exp, rail_v = entry["expected_output"], entry["rail_voltage"]
        if exp is not None and rail_v is not None:
            entry["match"] = abs(exp - rail_v) <= max(MATCH_TOLERANCE * abs(rail_v), 0.05)
            if rail_v:
                entry["deviation_percent"] = round(100 * (exp - rail_v) / abs(rail_v), 1)
        return entry

    def _feedback(self, entry, ds, refdes, fb_pin, out_net) -> None:
        fb_net = self.net_of.get((refdes, fb_pin))
        spec = _spec_value(ds, _VFB)
        vfb = _volts(spec[1]) if spec else None
        entry["feedback_voltage"] = vfb
        if vfb is None:
            entry["notes"].append("Datasheet'te geri besleme (FB/ADJ) gerilimi bulunamadı; çıkış hesaplanmadı.")
            return
        if spec and parse_voltage_range(spec[1])[0] != parse_voltage_range(spec[1])[1]:
            entry["notes"].append(f"Geri besleme gerilimi aralığın ortası alındı ({spec[1]}).")
        if not fb_net or not out_net:
            entry["notes"].append("FB veya çıkış pini bir net'e bağlı değil.")
            return
        out_group = self.group.get(out_net)
        if self.group.get(fb_net) == out_group:
            entry.update(expected_output=vfb, basis="feedback_divider", expression=f"FB doğrudan çıkışa bağlı: Vout = Vfb = {vfb:g} V")
            return
        top, bottom, other = [], [], []
        for r, pin in self.populated_members(fb_net):
            comp = self.comps[r]
            if r == refdes or not (_is_resistor(comp) and len(comp.pins) == 2):
                continue
            far = next((p.net for p in comp.pins if p.pin != pin), None)
            value = parse_resistance(comp.value)
            if value is None:
                entry["notes"].append(f"{r} değeri okunamadı ({comp.value!r}).")
                return
            if comp.value_source == "mpn":
                entry["notes"].append(f"{r} değeri MPN'den çıkarıldı ({comp.value}), kesin değil.")
                entry["confidence"] = "medium"
            if self.group.get(far) == out_group:
                top.append((r, value))
            elif self.rail_voltage(far) == 0.0:
                bottom.append((r, value))
            else:
                other.append(r)
        if other or not top or not bottom:
            entry["notes"].append("FB bölücüsü tanınmadı" + (f" (başka dirençler: {', '.join(other)})" if other else "")
                                  + "; çıkış hesaplanmadı.")
            entry["confidence"] = "low"
            return
        rt = 1 / sum(1 / v for _, v in top) if all(v > 0 for _, v in top) else 0.0
        rb = 1 / sum(1 / v for _, v in bottom) if all(v > 0 for _, v in bottom) else 0.0
        if rb == 0:
            entry["notes"].append("Alt direnç 0 Ω; bölücü hesaplanamadı.")
            return
        vout = round(vfb * (1 + rt / rb), 4)
        names_t = "‖".join(r for r, _ in top)
        names_b = "‖".join(r for r, _ in bottom)
        entry.update(expected_output=vout, basis="feedback_divider",
                     elements=[r for r, _ in top + bottom],
                     expression=f"Vfb · (1 + {names_t}/{names_b}) = {vfb:g} · (1 + {format_ohm(rt)}/{format_ohm(rb)})")

    # --- kontrol pinleri ---------------------------------------------------------------------
    def _controls(self, refdes: str) -> list[dict]:
        comp = self.comps[refdes]
        ds = self.board.datasheet_for(refdes)
        if ds is None or not comp.populated or self.board.category(refdes) != IC:
            return []
        chans = opamp_channels(self.board, refdes)
        skip = {p for ch in chans.values() for p in ch.values()}
        reg = self.regulators.get(refdes) if hasattr(self, "regulators") else None
        if reg and reg["input_pin"]:
            skip.add(reg["input_pin"].split(".", 1)[1])
        supply = [self.rail_voltage(p.net) for p in comp.pins if p.net in self.rails
                  and self.rails[p.net].get("type") == POSITIVE and self.rail_voltage(p.net) is not None]
        vdd = max(supply) if supply else None
        vih = _volts((_spec_value(ds, _VIH) or (None, None))[1])
        vil = _volts((_spec_value(ds, _VIL) or (None, None))[1])
        out = []
        for p in comp.pins:
            dsp = self.ds_pin(refdes, p.pin)
            if dsp is None or p.pin in skip or _is_nc(dsp):
                continue
            name = _clean_name(dsp.name)
            text = fold(" ".join(filter(None, (dsp.function, dsp.electrical))))
            if "besleme" in text or "supply" in text or name.startswith("OUT"):
                continue
            if not (_CONTROL_NAME.match(name) or any(t in text for t in _CONTROL_TEXT)):
                continue
            out.append(self._control_state(refdes, p.pin, dsp, p.net, vdd, vih, vil))
        return out

    def _control_state(self, refdes, pin, dsp, net, vdd, vih, vil) -> dict:
        entry = {"pin": f"{refdes}.{pin}", "name": dsp.name, "function": dsp.function, "net": net,
                 "state": "belirsiz", "voltage": None, "basis": None, "via": [], "drivers": [], "dnp": [],
                 "condition": None, "thresholds": {"vih": vih, "vil": vil, "vdd": vdd}}
        if not net:
            entry.update(state="yüzer", basis="floating", condition="pin bağlantısız")
            return entry
        entry["dnp"] = sorted({r for r, _ in self.members.get(net, []) if not self.comps[r].populated}, key=natural_key)
        drivers = []
        for r, p in self.populated_members(net):
            if (r, p) == (refdes, pin):
                continue
            cat = self.board.category(r)
            if cat == CONNECTOR or (cat == IC and not self._hi_z(r, p)) or cat == DISCRETE:
                drivers.append(f"{r}.{p}")
        entry["drivers"] = sorted(drivers, key=natural_key)
        v = self.known_voltage(net)
        if net in self.rails:
            rtype = self.rails[net].get("type")
            entry.update(basis="rail", voltage=v, condition=f"doğrudan {net} rayına bağlı",
                         state="LOW" if rtype in (GROUND, NEGATIVE) or v == 0 else "HIGH")
            return entry
        res = self.dc.get(net)
        if res is not None:
            entry.update(voltage=res.voltage, basis=res.basis, via=res.elements,
                         condition="; ".join(res.conditions) or None)
            entry["state"] = _level(res.voltage, vdd, vih, vil)
            return entry
        ic_drivers = [d for d in drivers if self.board.category(d.split(".")[0]) in (IC, DISCRETE)]
        if ic_drivers:
            entry.update(state="sürülüyor", basis="driven", condition=f"{', '.join(ic_drivers)} tarafından sürülür")
        else:
            entry.update(state="yüzer", basis="floating",
                         condition=(f"dış sürücü ({', '.join(drivers)}) yokken çekme direnci yok" if drivers
                                    else "çekme direnci veya sürücü yok"))
        if entry["dnp"]:
            entry["condition"] += f"; dizilmeyen {', '.join(entry['dnp'])} takılırsa durum değişir"
        return entry

    # --- test erişimi ------------------------------------------------------------------------
    def access(self, net: str) -> dict:
        """Net'e nereden ölçüm yapılabilir: direct (TP/konnektör), via_short (ferrit/0 Ω), via_resistor, none."""
        def points_on(n):
            out = []
            for r, p in self.populated_members(n):
                cat = self.board.category(r)
                if cat == TEST_POINT:
                    out.append((0, r))
                elif cat == CONNECTOR:
                    out.append((1, f"{r}.{p}"))
            return [x for _, x in sorted(out, key=lambda t: (t[0], natural_key(t[1])))]

        direct = points_on(net)
        if direct:
            return {"access": "direct", "points": direct}
        group = self.group.get(net)
        for other in sorted(self.group_nets.get(group, []), key=natural_key):
            if other != net and (pts := points_on(other)):
                via = next((r for r, a, b in self.shorts if net in (a, b)), None)
                return {"access": "via_short", "points": [f"{x} ({via or other} üzerinden)" for x in pts]}
        for r, pin in self.populated_members(net):
            comp = self.comps[r]
            if self.board.category(r) == PASSIVE and len(comp.pins) == 2 and _is_resistor(comp):
                far = next((p.net for p in comp.pins if p.pin != pin), None)
                if far and far not in self.rails and (pts := points_on(far)):
                    return {"access": "via_resistor",
                            "points": [f"{x} ({r} {comp.value or ''} üzerinden)".replace("  ", " ") for x in pts],
                            "note": f"{r} seri direnci üzerinden ölçülür; dirençten akım akıyorsa ölçülen değer net'tekinden farklıdır."}
        return {"access": "none", "points": []}

    def test_access(self, block_of: dict[str, str], extra_critical: set[str] = frozenset()) -> dict:
        """Entegre pini olan her net için erişim; blok kapsamı ve erişilemeyen kritik net'ler."""
        controls = {c["pin"] for cs in self.controls.values() for c in cs}
        reg_pins = {reg[k] for reg in self.regulators.values() for k in ("output_pin", "feedback_pin") if reg[k]}
        ic_pins: dict[str, list[tuple[str, str]]] = {}
        for c in self.comps.values():
            if c.populated and self.board.category(c.refdes) == IC:
                for p in c.pins:
                    if p.net and not (p.net in self.rails and self.rails[p.net].get("type") == GROUND):
                        ic_pins.setdefault(p.net, []).append((c.refdes, p.pin))
        nets = []
        for net in sorted(ic_pins, key=natural_key):
            pins = sorted(ic_pins[net], key=lambda x: (natural_key(x[0]), natural_key(x[1])))
            acc = self.access(net)
            reasons = []
            if net in self.rails:
                reasons.append("ray")
            elif _CRITICAL_NAME.search(net.upper().rsplit("/", 1)[-1]):
                reasons.append("net adı")
            for r, p in pins:
                tag = f"{r}.{p}"
                dsp = self.ds_pin(r, p)
                if tag in controls:
                    reasons.append(f"{self.pin_label(r, p)} kontrol pini")
                elif tag in reg_pins:
                    reasons.append(f"{self.pin_label(r, p)} regülatör çıkış/geri besleme")
                elif tag in extra_critical:
                    reasons.append(f"{tag} uyumsuzluk pini")
                elif dsp and dsp.name and _CRITICAL_NAME.search(_clean_name(dsp.name)):
                    reasons.append(self.pin_label(r, p))
            blocks = sorted({block_of[r] for r, _ in pins if r in block_of})
            nets.append({"net": net, "rail": net in self.rails, "ic_pins": [self.pin_label(r, p) for r, p in pins],
                         "access": acc["access"], "points": acc["points"], "note": acc.get("note"),
                         "critical": bool(reasons),
                         "critical_reason": ", ".join(dict.fromkeys(reasons)) or None, "blocks": blocks})
        per_block: dict[str, dict] = {}
        for item in nets:
            for b in item["blocks"]:
                stat = per_block.setdefault(b, {"block_id": b, "nets": 0, "direct": 0, "indirect": 0, "none": 0,
                                                "critical_inaccessible": 0})
                stat["nets"] += 1
                key = {"direct": "direct", "none": "none"}.get(item["access"], "indirect")
                stat[key] += 1
                if item["critical"] and item["access"] == "none":
                    stat["critical_inaccessible"] += 1
        for stat in per_block.values():
            stat["coverage_percent"] = round(100 * (stat["direct"] + stat["indirect"]) / stat["nets"], 1)
        total = len(nets)
        reach = sum(1 for n in nets if n["access"] != "none")
        return {"summary": {"nets": total, "direct": sum(1 for n in nets if n["access"] == "direct"),
                            "indirect": sum(1 for n in nets if n["access"] in ("via_short", "via_resistor")),
                            "none": total - reach,
                            "coverage_percent": round(100 * reach / total, 1) if total else None,
                            "critical_inaccessible": sum(1 for n in nets if n["critical"] and n["access"] == "none")},
                "blocks": [per_block[b] for b in sorted(per_block)],
                "nets": nets}

    # --- güç ağacı ---------------------------------------------------------------------------
    def power_tree(self) -> list[dict]:
        """Kodla güç ağacı: kaynak (regülatör, filtre, giriş konnektörü) -> ray."""
        items = []
        fed: set[str] = set()
        for reg in self.regulators.values():
            if not reg["output_net"]:
                continue
            fed.add(reg["output_net"])
            items.append({"rail": reg["output_net"], "source": reg["refdes"], "source_kind": "regülatör",
                          "input_rail": reg["input_net"], "expected_voltage": reg["expected_output"],
                          "rail_voltage": reg["rail_voltage"], "voltage_basis": reg["basis"],
                          "expression": reg["expression"], "match": reg["match"], "basis": "netlist"})
        bridges = [(r, a, b) for r, a, b in sorted(self.shorts, key=lambda s: natural_key(s[0]))
                   if a in self.rails and b in self.rails and self.rails[a].get("type") != GROUND]
        while bridges:
            # Önce bir ucu zaten beslenen (regülatör çıkışı) köprüler; yoksa konnektörlü uç kaynak sayılır.
            pick = next((x for x in bridges if (x[1] in fed) != (x[2] in fed)), None)
            note = None
            if pick is None:
                pick = bridges[0]
                has_conn = [n for n in pick[1:] if any(self.board.category(r) == CONNECTOR
                                                       for r, _ in self.populated_members(n))]
                if len(has_conn) != 1:
                    note = "yön belirlenemedi"
                src = has_conn[0] if len(has_conn) == 1 else pick[1]
            else:
                src = pick[1] if pick[1] in fed else pick[2]
            refdes, a, b = pick
            bridges.remove(pick)
            dst = b if src == a else a
            if dst in fed:
                continue
            fed.add(dst)
            items.append({"rail": dst, "source": refdes, "source_kind": "filtre/köprü", "input_rail": src,
                          "expected_voltage": self.rail_voltage(src), "rail_voltage": self.rail_voltage(dst),
                          "voltage_basis": "short",
                          "expression": f"{refdes} ({self.comps[refdes].type or 'kısa devre'})" + (f"; {note}" if note else ""),
                          "match": None, "basis": "netlist"})
        sourced = {it["rail"] for it in items}
        for net in sorted(self.rails, key=natural_key):
            rail = self.rails[net]
            if rail.get("type") == GROUND or net in sourced:
                continue
            conns = [f"{r}.{p}" for r, p in self.populated_members(net) if self.board.category(r) == CONNECTOR]
            items.append({"rail": net, "source": conns[0] if conns else None,
                          "source_kind": "giriş konnektörü" if conns else "kaynak bulunamadı", "input_rail": None,
                          "expected_voltage": self.rail_voltage(net), "rail_voltage": self.rail_voltage(net),
                          "voltage_basis": "verified_rail", "expression": None, "match": None, "basis": "netlist"})
        return _topo(items)

    # --- blok girdisi ------------------------------------------------------------------------
    def for_block(self, refs) -> dict:
        refs = set(refs)
        nets = {p.net for r in refs for p in self.comps[r].pins if p.net and self.comps[r].populated}
        dc = [self.dc[n].to_dict() for n in sorted(nets, key=natural_key) if n in self.dc and n not in self.rails]
        regs = [self.regulators[r] for r in sorted(refs, key=natural_key) if r in self.regulators]
        ctrl = [c for r in sorted(refs, key=natural_key) for c in self.controls.get(r, [])]
        return {k: v for k, v in (("dc_voltages", dc), ("regulators", regs), ("control_pins", ctrl)) if v}


def _topo(items: list[dict]) -> list[dict]:
    """Girişten çıkışa sıralar: önce kaynağı olmayan raylar, sonra onlardan beslenenler."""
    by_rail = {}
    for it in items:
        by_rail.setdefault(it["rail"], it)
    depth: dict[str, int] = {}

    def d(rail, seen=()):
        if rail in depth:
            return depth[rail]
        it = by_rail.get(rail)
        if not it or not it["input_rail"] or rail in seen:
            depth[rail] = 0
        else:
            depth[rail] = d(it["input_rail"], seen + (rail,)) + 1
        return depth[rail]

    return sorted(items, key=lambda it: (d(it["rail"]), natural_key(it["rail"])))


def _level(v: float, vdd, vih, vil) -> str:
    if vih is not None and v >= vih:
        return "HIGH"
    if vil is not None and v <= vil:
        return "LOW"
    if vih is not None and vil is not None:
        return "ara seviye"
    if vdd:
        if v >= 0.7 * vdd:
            return "HIGH"
        if v <= 0.3 * vdd:
            return "LOW"
        return "ara seviye"
    return "LOW" if v <= 0.0 else "belirsiz"


def _gauss(a: list[list[float]], b: list[float]) -> list[float] | None:
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[pivot][col]) < 1e-15:
            return None
        m[col], m[pivot] = m[pivot], m[col]
        for r in range(n):
            if r != col and m[r][col]:
                f = m[r][col] / m[col][col]
                for c in range(col, n + 1):
                    m[r][c] -= f * m[col][c]
    return [m[i][n] / m[i][i] for i in range(n)]


def analysis_for(board: LoadedBoard, rails) -> BoardAnalysis:
    """Kart + ray kümesi için önbellekli çözümleme. ``rails``: net -> ray kaydı (veya net adları kümesi)."""
    if not isinstance(rails, dict):
        rails = {n: {} for n in rails}
    key = tuple(sorted((n, r.get("type"), r.get("nominal_voltage")) for n, r in rails.items()))
    cache = board.__dict__.setdefault("_dc_analysis_cache", {})
    if key not in cache:
        if len(cache) > 8:
            cache.clear()
        cache[key] = BoardAnalysis(board, rails)
    return cache[key]
