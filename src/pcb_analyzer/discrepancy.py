"""Datasheet <-> netlist uyumsuzluk tespiti (SPEC 5 Adım 3). Model kullanılmaz.

Kod yalnızca kanıtı yazar (``datasheet_claim``, ``netlist_evidence``); kimin haklı olduğuna karar
vermez. Karar alanları (``model_decision``, ``reasoning``, ``confidence``, ``severity``,
``needs_human_check``) boş bırakılır, Aşama 7'de modeller doldurur.

Kontroller:
  - supply_polarity: datasheet besleme/ground pini, onaylı rayın türüyle çelişiyor
  - supply_pin_not_on_rail: datasheet besleme/ground pini onaylı bir raya bağlı değil
  - nc_pin_connected: datasheet "NC / bağlantısız" diyor, netlist'te pin başka parçalara bağlı
  - pin_count_mismatch / unknown_pin: pin sayısı veya numarası datasheet'le tutmuyor
  - type_mismatch: netlist açıklaması ile datasheet tipi (SPST/SPDT, tek/çift/dörtlü) çelişiyor
  - ic_without_supply: hiçbir onaylı raya bağlı olmayan entegre
  - floating_pin: entegre pini başka hiçbir dizili parçaya bağlı değil (DNP sonrası dahil)
  - supply_out_of_range / output_voltage_mismatch: ray gerilimi datasheet aralığı/değeri dışında
  - logic_level: yalnız bir dirençle raya çekilen lojik girişte seviye eşiği karşılamıyor
  - regulator_output_mismatch: FB/ADJ bölücüsünden hesaplanan çıkış gerilimi onaylı ray geriliminden %5'ten fazla farklı
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .config import Patterns
from .datasheets.loader import Datasheet, DatasheetPin
from .loading import LoadedBoard
from .netlist.classify import IC, PASSIVE, TEST_POINT
from .rails import GROUND, NEGATIVE, POSITIVE, RailMatcher
from .text import fold, key_fold, natural_key

KIND_LABELS = {
    "supply_polarity": "Besleme polaritesi",
    "supply_pin_not_on_rail": "Besleme pini raya bağlı değil",
    "nc_pin_connected": "NC pininde bağlantı",
    "pin_count_mismatch": "Pin sayısı farklı",
    "unknown_pin": "Datasheet'te olmayan pin",
    "type_mismatch": "Tip uyuşmazlığı",
    "ic_without_supply": "Beslemesiz entegre",
    "floating_pin": "Boşta pin",
    "supply_out_of_range": "Besleme aralık dışı",
    "output_voltage_mismatch": "Çıkış gerilimi farklı",
    "logic_level": "Lojik seviye",
    "regulator_output_mismatch": "Regülatör bölücüsü rayla uyuşmuyor",
}

_NC_NAMES = {"nc", "n.c.", "n/c", "dnc", "nic"}
_NC_TEXT = ("baglantisiz", "baglanti yok", "no connect", "not connected", "no internal connection")
_AMBIGUOUS_SUPPLY = {"VSS", "AVSS", "DVSS"}   # bazı datasheet'lerde negatif besleme
_SWITCH_CONFIGS = ("SPST", "SPDT", "DPST", "DPDT", "SP3T", "SP4T", "SP8T")
_CHANNEL_WORDS = {
    1: ("SING", "SINGLE", "TEKLI"),
    2: ("DUAL", "CIFT", "IKILI"),
    4: ("QUAD", "DORTLU"),
}
_INPUT_NAME = re.compile(r"^(IN\d*|EN|ENA?B?L?E?|SEL\d*|A\d|CS|SHDN|RST|RESET|CTRL|LE|WR|RD|WP)$", re.IGNORECASE)
_INPUT_TEXT = ("lojik", "kontrol", "giris", "enable", "secim", "input", "control", "logic")
_NUM = r"(\d+(?:[.,]\d+)?)"
_RANGE = re.compile(rf"(±|\+/-)?\s*{_NUM}\s*V?\s*(?:-|–|~|to|ile|\.\.)\s*(±|\+/-)?\s*{_NUM}\s*V", re.IGNORECASE)
_SINGLE_V = re.compile(rf"^(±|\+/-)?\s*{_NUM}\s*V$", re.IGNORECASE)
# "3V ≤ VCC ≤ 3.6V" (datasheet'lerin pin tablosu/özellik biçimi, kullanıcı datasheet'i 2026-11-08)
_LE_RANGE = re.compile(rf"{_NUM}\s*V?\s*(?:≤|<=|<)\s*[A-Za-z_+#()\-]{{1,12}}\s*(?:≤|<=|<)\s*{_NUM}\s*V", re.IGNORECASE)
# Aynı metinde mutlak maksimum değer de yazıyorsa o kısım çalışma aralığı sayılmaz ("…; Absolute maximum: -0.3V to 7V").
_ABS_MAX = re.compile(r"(absolute\s*max|abs\.?\s*max|mutlak\s*maks)", re.IGNORECASE)


@dataclass
class Discrepancy:
    id: str
    refdes: str
    kind: str
    pins: list[str]
    datasheet_claim: str
    netlist_evidence: str
    block_id: str | None = None
    # Model doldurur (Aşama 7)
    model_decision: str | None = None
    reasoning: str | None = None
    confidence: str | None = None
    needs_human_check: bool | None = None
    severity: str | None = None

    def to_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class _Ctx:
    board: LoadedBoard
    rails: dict[str, dict]            # net -> verified rail kaydı
    matcher: RailMatcher
    found: list[tuple] = field(default_factory=list)

    def add(self, refdes, kind, pins, claim, evidence):
        self.found.append((refdes, kind, pins, claim, evidence))

    def other_members(self, net: str | None, refdes: str, pin: str) -> list[str]:
        if not net or net not in self.board.netlist.nets:
            return []
        comps = self.board.netlist.components
        return [f"{r}.{p}" for r, p in self.board.netlist.nets[net].members
                if (r, p) != (refdes, pin) and comps[r].populated]

    def drivers(self, net: str | None, refdes: str, pin: str) -> list[str]:
        """Test noktaları hariç diğer dizili bağlantılar (test noktası sinyali sürmez)."""
        return [m for m in self.other_members(net, refdes, pin)
                if self.board.category(m.split(".", 1)[0]) != TEST_POINT]

    def dnp_members(self, net: str | None) -> list[str]:
        if not net or net not in self.board.netlist.nets:
            return []
        comps = self.board.netlist.components
        return sorted({r for r, _ in self.board.netlist.nets[net].members if not comps[r].populated}, key=natural_key)

    def rail_desc(self, net: str) -> str:
        rail = self.rails[net]
        v = rail.get("nominal_voltage")
        kind = {POSITIVE: "pozitif besleme", NEGATIVE: "negatif besleme", GROUND: "ground"}.get(rail["type"], rail["type"])
        return f"{net} ({kind}" + (f", {v:g} V)" if v is not None else ")")


# Anahtar/röle uçları: "NC" burada "normalde kapalı" (Normally Closed) demektir, bağlantısız değil.
_NORMALLY_CLOSED_TEXT = ("normalde kapali", "normally closed", "normally-closed")


def _is_nc(pin: DatasheetPin) -> bool:
    text = fold(" ".join(filter(None, (pin.function, pin.connection))))
    says_unconnected = any(t in text for t in _NC_TEXT)
    if any(t in text for t in _NORMALLY_CLOSED_TEXT) and not says_unconnected:
        return False
    if pin.name:
        name = fold(pin.name).strip()
        # "N.C. (No Connect)" -> "n.c."
        if name in _NC_NAMES or name.split("(")[0].strip() in _NC_NAMES or any(t in name for t in _NC_TEXT):
            return True
    return says_unconnected


def _is_input(pin: DatasheetPin) -> bool:
    if pin.name and _INPUT_NAME.match(pin.name.strip()):
        return True
    text = fold(pin.function or "")
    return any(t in text for t in _INPUT_TEXT) and "cikis" not in text


def _ds_text(ds: Datasheet) -> str:
    parts = [str(v) for v in ds.basic.values()] + ([str(ds.purpose)] if ds.purpose else [])
    return fold(" ".join(parts)).upper()


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[A-Z0-9]+", fold(text).upper()))


def parse_voltage_range(text: str) -> tuple[float, float, bool] | None:
    """'4.5V - 5.5V' -> (4.5, 5.5, False); '±2.5V - ±6V' -> (2.5, 6.0, True); '5V' -> (5, 5, False)."""
    if not text:
        return None
    t = str(text).replace("−", "-").strip()
    cut = _ABS_MAX.search(t)
    if cut and cut.start() > 0:
        t = t[:cut.start()]
    m = _LE_RANGE.search(t)
    if m:
        lo, hi = float(m.group(1).replace(",", ".")), float(m.group(2).replace(",", "."))
        return (min(lo, hi), max(lo, hi), False)
    m = _RANGE.search(t)
    if m:
        lo, hi = float(m.group(2).replace(",", ".")), float(m.group(4).replace(",", "."))
        return (min(lo, hi), max(lo, hi), bool(m.group(1) or m.group(3)))
    m = _SINGLE_V.match(t)
    if m:
        v = float(m.group(2).replace(",", "."))
        return (v, v, bool(m.group(1)))
    return None


# "besleme" geçen ama besleme gerilim aralığı olmayan alanlar: "Geri besleme gerilimi (VFB)", "Besleme akımı",
# "Besleme gerilimi reddi (PSRR)".
_SPEC_EXCLUDE = ("geri besleme", "feedback", "akim", "current", "reddi", "rejection", "psrr")


def _spec(ds: Datasheet, *needles: str) -> tuple[str, str] | None:
    for key, value in ds.specs.items():
        k = key_fold(key)
        if any(n in k for n in needles) and not any(x in k for x in _SPEC_EXCLUDE) \
                and isinstance(value, (str, int, float)):
            return str(key), str(value)
    return None


def _check_part(ctx: _Ctx, refdes: str, ds: Datasheet) -> None:
    comp = ctx.board.netlist.components[refdes]
    pins = comp.pin_map()
    ds_pins = {p.number: p for p in ds.pins if p.number}

    # Pin sayısı ve bilinmeyen pinler
    # Büyük kılıflarda (BGA/FPGA) netlist çoğu kez yalnız bağlı pinleri listeler: pinleri datasheet'te olan
    # ve sayısı az olan 64 pinden büyük parça uyumsuzluk sayılmaz (fazla/bilinmeyen pin yine bildirilir).
    subset = all(p in ds_pins for p in pins)
    # Netlist'te olmayan exposed pad / termal ped (datasheet'te ayrı pin numarasıyla) sayıma girmez:
    # "PCB connection optional" ya da dönüştürücünün pad'i pin saymaması uyumsuzluk değildir.
    counted = {n: p for n, p in ds_pins.items() if n in pins or not _is_pad(p)}
    if counted and len(counted) != len(pins) and not (subset and len(pins) < len(counted) and len(counted) > 64):
        ctx.add(refdes, "pin_count_mismatch", [],
                f"Datasheet {len(counted)} pin listeliyor.", f"Netlist'te {len(pins)} pin var.")
    unknown = sorted((p for p in pins if p not in ds_pins), key=natural_key)
    if ds_pins and unknown:
        ctx.add(refdes, "unknown_pin", [f"{refdes}.{p}" for p in unknown],
                "Datasheet'te bu pin numaraları yok.",
                ", ".join(f"{refdes}.{p} -> {pins[p].net or 'bağlantısız'}" for p in unknown))

    supply_pins: dict[str, list[tuple[str, str]]] = {}   # tür -> [(pin, net)]
    for number, dsp in sorted(ds_pins.items(), key=lambda kv: natural_key(kv[0])):
        pin = pins.get(number)
        net = pin.net if pin else None
        tag = f"{refdes}.{number}"
        label = f"pin {number} ({dsp.name or '?'})"

        if _is_nc(dsp):
            others = ctx.other_members(net, refdes, number)
            if others:
                ctx.add(refdes, "nc_pin_connected", [tag],
                        f"{label}: {dsp.function or 'NC'}",
                        f"{tag} '{net}' net'ine bağlı; aynı net'te: {', '.join(others[:8])}"
                        + (" …" if len(others) > 8 else ""))
            continue

        if pin is None and _is_pad(dsp):
            continue   # netlist'te olmayan exposed pad: dönüştürücü pad'i pin saymamış olabilir, uyumsuzluk değil
        kind = ctx.matcher.pin_kind(dsp.name)
        if kind:
            if net and net in ctx.rails:
                rail_kind = ctx.rails[net]["type"]
                # VSS hem ground hem negatif raya; negatif besleme pini (V-, VEE) ground'a da bağlanabilir
                # (tek beslemeli kullanım). Pozitif besleme pininin ground'da olması ise hatadır.
                ok = rail_kind == kind or (dsp.name and dsp.name.strip().upper() in _AMBIGUOUS_SUPPLY
                                           and rail_kind in (GROUND, NEGATIVE)) \
                    or (kind == NEGATIVE and rail_kind == GROUND)
                if not ok:
                    ctx.add(refdes, "supply_polarity", [tag],
                            f"{label}: {dsp.function or kind}", f"{tag} -> {ctx.rail_desc(net)}")
                else:
                    supply_pins.setdefault(kind, []).append((number, net))
            else:
                ctx.add(refdes, "supply_pin_not_on_rail", [tag], f"{label}: {dsp.function or kind}",
                        f"{tag} -> {net or 'bağlantısız'} (onaylı ray değil)")
            continue

        if _is_input(dsp):
            if not net or not ctx.drivers(net, refdes, number):
                dnp = ctx.dnp_members(net)
                ctx.add(refdes, "floating_pin", [tag], f"{label}: {dsp.function or 'giriş'}",
                        f"{tag} " + (f"'{net}' net'inde başka dizili parça yok" if net else "netlist'te bağlantısız")
                        + (f" (DNP: {', '.join(dnp)})" if dnp else ""))
            else:
                _check_logic(ctx, refdes, ds, dsp, tag, net)

    _check_type(ctx, refdes, ds)
    _check_voltages(ctx, refdes, ds, pins, ds_pins, supply_pins)


def _check_type(ctx: _Ctx, refdes: str, ds: Datasheet) -> None:
    desc = ctx.board.netlist.components[refdes].description or ""
    net_tokens, ds_text = _tokens(desc), _ds_text(ds)
    ds_tokens = _tokens(ds_text)
    notes = []
    n_cfg = {c for c in _SWITCH_CONFIGS if c in net_tokens}
    d_cfg = {c for c in _SWITCH_CONFIGS if c in ds_tokens}
    if n_cfg and d_cfg and not (n_cfg & d_cfg):
        notes.append((f"anahtar yapısı {'/'.join(sorted(d_cfg))}", f"anahtar yapısı {'/'.join(sorted(n_cfg))}"))
    n_ch = {n for n, words in _CHANNEL_WORDS.items() if net_tokens & set(words)}
    d_ch = {n for n, words in _CHANNEL_WORDS.items() if ds_tokens & set(words)}
    if n_ch and d_ch and not (n_ch & d_ch):
        notes.append((f"kanal sayısı {'/'.join(map(str, sorted(d_ch)))}", f"kanal sayısı {'/'.join(map(str, sorted(n_ch)))}"))
    for ds_claim, nl_claim in notes:
        tip = ds.part_type or ""
        ctx.add(refdes, "type_mismatch", [], f"Datasheet: {ds_claim} ({tip})".strip(),
                f"Netlist açıklaması '{desc}': {nl_claim}")


_PAD_WORDS = ("exposed pad", "thermal pad", "termal ped", "epad", "power pad", "paddle")


def _is_pad(pin: DatasheetPin) -> bool:
    text = fold(" ".join(filter(None, (pin.name, pin.function))))
    return any(w in text for w in _PAD_WORDS) or fold(pin.name or "").strip() in ("ep", "pad", "tab")


def _fmt_v(value) -> str:
    """Gerilimi bilinmeyen ray (onaylanırken gerilim girilmemiş) kanıtta '?' yazılır; çökmesin."""
    return "? V (gerilim girilmemiş)" if value is None else f"{value:g} V"


def _check_voltages(ctx, refdes, ds, pins, ds_pins, supply_pins) -> None:
    def volts(net):
        return ctx.rails[net].get("nominal_voltage") if net in ctx.rails else None

    gnd = 0.0
    pos = [v for _, n in supply_pins.get(POSITIVE, []) if (v := volts(n)) is not None]
    neg = [v for _, n in supply_pins.get(NEGATIVE, []) if (v := volts(n)) is not None]
    spec = _spec(ds, "besleme", "supply", "calisma gerilimi")
    rng = parse_voltage_range(spec[1]) if spec else None
    if spec and rng and pos:
        lo, hi, dual = rng
        if dual:
            mags = [abs(v) for v in pos + neg]
            bad = [m for m in mags if not lo <= m <= hi]
            evidence = ", ".join(f"{n} = {_fmt_v(volts(n))}" for _, n in supply_pins.get(POSITIVE, []) + supply_pins.get(NEGATIVE, []))
        else:
            span = max(pos) - (min(neg) if neg else gnd)
            bad = [] if lo <= span <= hi else [span]
            evidence = f"besleme farkı {span:g} V (" + ", ".join(f"{n} = {_fmt_v(volts(n))}" for _, n in supply_pins.get(POSITIVE, []) + supply_pins.get(NEGATIVE, [])) + ")"
        if bad:
            ctx.add(refdes, "supply_out_of_range", [f"{refdes}.{p}" for k in (POSITIVE, NEGATIVE) for p, _ in supply_pins.get(k, [])],
                    f"{spec[0]}: {spec[1]}", evidence)

    # Giriş/çıkış gerilimi (regülatörler): IN/VIN ve OUT/VOUT adlı pinler
    for needles, names, kind, compare in (
        (("giris gerilimi", "input voltage"), {"IN", "VIN"}, "supply_out_of_range", "range"),
        (("cikis gerilimi", "output voltage"), {"OUT", "VOUT"}, "output_voltage_mismatch", "value"),
    ):
        spec = _spec(ds, *needles)
        rng = parse_voltage_range(spec[1]) if spec else None
        if not rng:
            continue
        for number, dsp in ds_pins.items():
            if not dsp.name or dsp.name.strip().upper() not in names or number not in pins:
                continue
            net = pins[number].net
            v = volts(net)
            if v is None:
                continue
            lo, hi, _ = rng
            if compare == "range":
                bad = not lo <= v <= hi
            else:
                bad = lo == hi and abs(v - lo) > max(0.05 * abs(lo), 0.05)
            if bad:
                ctx.add(refdes, kind, [f"{refdes}.{number}"], f"{spec[0]}: {spec[1]}",
                        f"{refdes}.{number} ({dsp.name}) -> {ctx.rail_desc(net)}")


def _check_logic(ctx, refdes, ds, dsp, tag, net) -> None:
    """Yalnız belirli durumda: girişin net'inde tek bir direnç var ve direncin öbür ucu bir raya gidiyor."""
    high = _spec(ds, "lojik high", "logic high", "vih", "yuksek seviye")
    low = _spec(ds, "lojik low", "logic low", "vil", "dusuk seviye")
    if not (high or low):
        return
    comps = ctx.board.netlist.components
    # Konnektör varsa dış sürücü bilinmediğinden kontrol yapılmaz (len != 1 veya direnç değil).
    others = [m.split(".", 1) for m in ctx.drivers(net, refdes, dsp.number)]
    if len(others) != 1:
        return
    r, p = others[0]
    if ctx.board.category(r) != PASSIVE or (comps[r].type or "").lower() != "resistor":
        return
    far = next((q.net for q in comps[r].pins if q.pin != p), None)
    if far not in ctx.rails or ctx.rails[far].get("nominal_voltage") is None:
        return
    level = ctx.rails[far]["nominal_voltage"]
    hv = parse_voltage_range(high[1]) if high else None
    lv = parse_voltage_range(low[1]) if low else None
    if level > 0 and hv and level < hv[0]:
        ctx.add(refdes, "logic_level", [tag], f"{high[0]}: {high[1]}",
                f"{tag} yalnız {r} ile {ctx.rail_desc(far)} rayına çekilmiş")
    elif level <= 0 and lv and level > lv[1]:
        ctx.add(refdes, "logic_level", [tag], f"{low[0]}: {low[1]}",
                f"{tag} yalnız {r} ile {ctx.rail_desc(far)} rayına çekilmiş")


def _check_regulator(ctx: _Ctx, refdes: str) -> None:
    """Geri besleme bölücüsüyle hesaplanan çıkış gerilimi onaylı rayı tutuyor mu? (Sabit çıkışlı
    regülatörün datasheet değeri ``output_voltage_mismatch`` ile ayrıca kontrol edilir.)"""
    from .dc_analysis import analysis_for
    reg = analysis_for(ctx.board, ctx.rails).regulators.get(refdes)
    if not reg or reg["basis"] != "feedback_divider" or reg["match"] is not False:
        return
    pins = [p for p in (reg["output_pin"], reg["feedback_pin"]) if p]
    ctx.add(refdes, "regulator_output_mismatch", pins,
            f"Geri besleme gerilimi {reg['feedback_voltage']:g} V; bölücüye göre çıkış {reg['expected_output']:g} V "
            f"({reg['expression']})",
            f"{reg['output_pin']} -> {ctx.rail_desc(reg['output_net'])}, fark %{reg['deviation_percent']:g}")


def find_discrepancies(board: LoadedBoard, verified_rails: list[dict], patterns: Patterns,
                       block_of: dict[str, str] | None = None) -> list[Discrepancy]:
    ctx = _Ctx(board, {r["net"]: r for r in verified_rails}, RailMatcher.from_patterns(patterns))
    for comp in sorted(board.netlist.populated(), key=lambda c: natural_key(c.refdes)):
        if board.category(comp.refdes) != IC:
            continue
        if not any(p.net in ctx.rails for p in comp.pins):
            ctx.add(comp.refdes, "ic_without_supply", [], "-",
                    f"{comp.refdes} hiçbir onaylı raya bağlı değil")
        ds = board.datasheet_for(comp.refdes)
        if ds is not None:
            _check_part(ctx, comp.refdes, ds)
            _check_regulator(ctx, comp.refdes)
        else:
            # Datasheet yoksa yalnız bağlantısı olmayan pinler bildirilir.
            for pin in comp.pins:
                if pin.net and pin.net not in ctx.rails and not ctx.drivers(pin.net, comp.refdes, pin.pin):
                    dnp = ctx.dnp_members(pin.net)
                    ctx.add(comp.refdes, "floating_pin", [f"{comp.refdes}.{pin.pin}"], "Datasheet yok.",
                            f"{comp.refdes}.{pin.pin} '{pin.net}' net'inde başka dizili parça yok"
                            + (f" (DNP: {', '.join(dnp)})" if dnp else ""))
    out = []
    for i, (refdes, kind, pins, claim, evidence) in enumerate(ctx.found, start=1):
        out.append(Discrepancy(f"D{i:03d}", refdes, kind, pins, claim, evidence,
                               block_id=(block_of or {}).get(refdes)))
    return out
