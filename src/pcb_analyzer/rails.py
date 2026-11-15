"""Besleme ve ground tespiti (SPEC 5 Adım 1). Model kullanılmaz.

Tespit kaynakları (``detected_by``):
  - ``name_regex``: net adı ray desenine tam uyuyor (hiyerarşi öneki atılarak)
  - ``net_class``: netlist ``nets[].class`` değeri power/ground
  - ``datasheet_pin``: bağlı bir entegrenin datasheet pin adı besleme/ground
  - ``pintype``: netlist ``pintype: power_in`` (dönüştürücü çıkarımı, zayıf kanıt)
  - ``ic_count``: eşikten fazla entegreye gidiyor
  - ``supply_pins_only``: datasheet'i olan en az iki entegre bağlı ve hepsinin bu net'teki pini aynı
    türde besleme/ground pini (ferritten sonraki "N$77" gibi adsız yerel besleme) -> işaretli
  - ``user``: kullanıcı elle ekledi
  - ``model``: kullanıcı isteğiyle yapay zekâ önerdi (``rail_inference.py``, varsayılan işaretsiz)

Listeye giriş:
  - ad deseni (olası değil) veya net sınıfı -> ana liste, işaretli
  - "olası" ad deseni (VREF...) veya entegre sayısı eşiği aşan -> ana liste, işaretsiz
  - yalnız datasheet pini / pintype kanıtı -> "Elenenler", işaretsiz
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .config import Patterns, compile_rail_pattern
from .loading import LoadedBoard
from .netlist.classify import IC

POSITIVE = "positive_supply"
NEGATIVE = "negative_supply"
GROUND = "ground"
NOT_RAIL = "not_rail"
RAIL_KINDS = (POSITIVE, NEGATIVE, GROUND, NOT_RAIL)
KIND_LABELS = {POSITIVE: "Pozitif besleme", NEGATIVE: "Negatif besleme", GROUND: "Ground", NOT_RAIL: "Ray değil"}

GROUND_KINDS = ("analog", "digital", "chassis")
GROUND_KIND_LABELS = {None: "-", "analog": "Analog", "digital": "Dijital", "chassis": "Şasi"}

SOURCE_LABELS = {
    "name_regex": "ad", "net_class": "net sınıfı", "datasheet_pin": "datasheet pini",
    "pintype": "pintype", "ic_count": "entegre sayısı", "user": "kullanıcı", "model": "yapay zekâ",
    "supply_pins_only": "tüm IC pinleri besleme",
    "filtered_branch": "filtre sonrası yerel besleme",
}

MAIN = "main"
REJECTED = "rejected"

# Datasheet'lerde sık görülen, net desenlerinde olmayan besleme pin adları.
_EXTRA_PIN_NAMES = {
    POSITIVE: [r"\+?VS\+?", r"\+VS", r"VDDA?", r"VCCA?", r"V\+[A-Z]?"],
    NEGATIVE: [r"-VS", r"VS-", r"V-[A-Z]?"],
    GROUND: [r"A?GND\d*", r"EP", r"PAD"],
}
_VOLTAGE_SIGNED = re.compile(r"^([+-]?)(\d+(?:\.\d+)?)V", re.IGNORECASE)
_VOLTAGE_SPLIT = re.compile(r"^([+-]?)(\d+)V(\d+)", re.IGNORECASE)


def strip_hierarchy(net_name: str) -> str:
    """'/BLOK/+5V' -> '+5V', '/-5V' -> '-5V'."""
    stripped = net_name.strip().rstrip("/")
    return stripped.rsplit("/", 1)[-1] if "/" in stripped else stripped


@dataclass
class RailMatcher:
    """Derlenmiş desenler: ad -> (tür, olası mı)."""

    positive: list[re.Pattern]
    negative: list[re.Pattern]
    ground: list[re.Pattern]
    ambiguous: list[re.Pattern]
    pin_names: dict[str, list[re.Pattern]]
    exclude: list[re.Pattern] = field(default_factory=list)   # VCC_EN, VDD_PG: ray değil

    @classmethod
    def from_patterns(cls, patterns: Patterns) -> "RailMatcher":
        suffix = patterns.rail_suffix

        def comp(items, sfx=suffix):
            return [compile_rail_pattern(p, sfx) for p in items]

        pin_names = {
            POSITIVE: comp(patterns.positive_supply, "") + comp(_EXTRA_PIN_NAMES[POSITIVE], ""),
            NEGATIVE: comp(patterns.negative_supply, "") + comp(_EXTRA_PIN_NAMES[NEGATIVE], ""),
            GROUND: comp(patterns.ground, "") + comp(_EXTRA_PIN_NAMES[GROUND], ""),
        }
        return cls(comp(patterns.positive_supply), comp(patterns.negative_supply),
                   comp(patterns.ground), comp(patterns.ambiguous), pin_names, comp(patterns.signal_exclude, ""))

    def net_kind(self, net_name: str) -> tuple[str | None, bool]:
        name = strip_hierarchy(net_name)
        if any(p.match(name) for p in self.exclude):
            return None, False
        # Sıra önemli: "0V" hem ground hem pozitif desene uyar.
        for kind, pats in ((GROUND, self.ground), (NEGATIVE, self.negative), (POSITIVE, self.positive)):
            if any(p.match(name) for p in pats):
                return kind, False
        if any(p.match(name) for p in self.ambiguous):
            return None, True
        return None, False

    def pin_kind(self, pin_name: str | None) -> str | None:
        if not pin_name:
            return None
        name = pin_name.strip()
        names = [name]
        inner = re.search(r"\(([^()]{1,16})\)\s*$", name)     # "Exposed Pad (GND)" -> "GND"
        if inner:
            names.append(inner.group(1).strip())
        for n in names:
            if any(p.match(n) for p in self.exclude):
                continue
            for kind in (GROUND, NEGATIVE, POSITIVE):
                if any(p.match(n) for p in self.pin_names[kind]):
                    return kind
        return None


def parse_voltage(net_name: str) -> float | None:
    """Ad içinden nominal gerilim: '+5V' -> 5.0, '-12V' -> -12.0, '3V3' -> 3.3, 'VCC' -> None."""
    name = strip_hierarchy(net_name)
    m = _VOLTAGE_SPLIT.match(name)
    if m:
        value = float(f"{m.group(2)}.{m.group(3)}")
        return -value if m.group(1) == "-" else value
    m = _VOLTAGE_SIGNED.match(name)
    if m:
        value = float(m.group(2))
        return -value if m.group(1) == "-" else value
    # Ad parçalarından: 'VIN_24V' -> 24, 'VREF_2V5' -> 2.5, 'VCC_3V3_IO' -> 3.3, 'P3V3' -> 3.3, 'N5V' -> -5,
    # 'AVDD_1P8' -> 1.8. Birden çok gerilim geçen adda ('5V_TO_3V3') karar verilmez.
    found = {v for token in name.split("_") if (v := _token_voltage(token)) is not None}
    return found.pop() if len(found) == 1 else None


_TOKEN_VOLTAGE = re.compile(r"^([PN+-]?)(?:(\d+)[VP](\d+)|(\d+(?:\.\d+)?)V)$", re.IGNORECASE)


def _token_voltage(token: str) -> float | None:
    m = _TOKEN_VOLTAGE.match(token)
    if not m:
        return None
    value = float(f"{m.group(2)}.{m.group(3)}") if m.group(2) else float(m.group(4))
    return -value if m.group(1).upper() in ("N", "-") else value


def default_ground_kind(net_name: str) -> str | None:
    name = strip_hierarchy(net_name).upper()
    if name.startswith(("AGND", "AVSS")) or name.endswith("_A"):
        return "analog"
    if name.startswith(("DGND", "DVSS")) or name.endswith("_D"):
        return "digital"
    if name.startswith(("CHASSIS", "EARTH", "PE")):
        return "chassis"
    return None


@dataclass
class RailCandidate:
    net: str
    kind: str
    nominal_voltage: float | None
    ground_kind: str | None
    ic_count: int
    ic_pins: list[str]
    detected_by: list[str]
    checked: bool
    section: str
    possible: bool = False          # "olası" (VREF gibi belirsiz ad)
    warning: str | None = None
    pin_evidence: dict[str, list[str]] = field(default_factory=dict)  # tür -> ["U4.4 (V+)"]
    model_note: str | None = None   # yapay zekâ önerisi ve gerekçesi
    filtered_from: str | None = None  # filtre sonrası yerel besleme: "kaynak ray (seri eleman)"
    block_link: bool | None = None  # blok ayırmada bağlantı sayılsın mı (None: koddaki yerel ray önerisi)

    def to_verified(self, user_changed: bool) -> dict:
        """SPEC 8 ``verified_rails`` kaydı."""
        record = {
            "net": self.net, "type": self.kind, "nominal_voltage": self.nominal_voltage,
            "ground_kind": self.ground_kind if self.kind == GROUND else None,
            "ic_count": self.ic_count, "ic_pins": list(self.ic_pins),
            "detected_by": list(self.detected_by), "user_confirmed": True,
            "user_changed": user_changed, "warning": self.warning,
        }
        if self.model_note:
            record["model_note"] = self.model_note
        if self.filtered_from:
            record["filtered_from"] = self.filtered_from
        if self.block_link is not None:
            record["block_link"] = self.block_link
        return record


def _pin_sort_key(item: str):
    refdes, _, pin = item.partition(".")
    m = re.match(r"([A-Za-z]*)(\d*)", refdes)
    pin_num = int(pin) if pin.isdigit() else 0
    return (m.group(1), int(m.group(2) or 0), refdes, pin_num, pin)


def detect_rails(board: LoadedBoard, patterns: Patterns, ic_threshold: int) -> list[RailCandidate]:
    matcher = RailMatcher.from_patterns(patterns)
    netlist = board.netlist
    candidates: list[RailCandidate] = []
    branch_nets: set[str] = set()     # yalnız entegre besleme pinlerine giden net'ler (filtre sonrası yerel besleme adayı)

    for net in netlist.nets.values():
        ic_pins: list[str] = []
        ic_refs: set[str] = set()
        pin_evidence: dict[str, list[str]] = {}
        ds_pin_count = 0          # datasheet'te karşılığı olan entegre pini sayısı
        ds_ics: set[str] = set()
        power_in = 0
        for refdes, pin_no in net.members:
            comp = netlist.components[refdes]
            if not comp.populated or board.category(refdes) != IC:
                continue
            ic_refs.add(refdes)
            ic_pins.append(f"{refdes}.{pin_no}")
            pin = comp.pin_map().get(pin_no)
            if pin is not None and pin.pintype == "power_in":
                power_in += 1
            ds = board.datasheet_for(refdes)
            if ds is not None:
                ds_pin = next((p for p in ds.pins if p.number == pin_no), None)
                if ds_pin is not None:
                    ds_pin_count += 1
                    ds_ics.add(refdes)
                    kind = matcher.pin_kind(ds_pin.name)
                    if kind:
                        pin_evidence.setdefault(kind, []).append(f"{refdes}.{pin_no} ({ds_pin.name})")

        name_kind, possible = matcher.net_kind(net.name)
        class_kind = {"power": POSITIVE, "ground": GROUND}.get((net.net_class or "").lower())
        pin_kind = _majority(pin_evidence)

        detected_by = []
        if name_kind or possible:
            detected_by.append("name_regex")
        if class_kind:
            detected_by.append("net_class")
        if pin_evidence:
            detected_by.append("datasheet_pin")
        if power_in:
            detected_by.append("pintype")
        over_threshold = len(ic_refs) > ic_threshold
        if over_threshold:
            detected_by.append("ic_count")
        all_supply = (len(pin_evidence) == 1 and len(next(iter(pin_evidence.values()))) == ds_pin_count)
        supply_only = len(ds_ics) >= 2 and all_supply
        if ds_ics and all_supply:
            branch_nets.add(net.name)
        if supply_only:
            detected_by.append("supply_pins_only")
        if not detected_by:
            continue

        # Tür önceliği: ad deseni > datasheet pini > net sınıfı. Net sınıfı "power" negatif
        # beslemeyi ayırt etmez; datasheet pini V- diyorsa negatif kabul edilir.
        if name_kind:
            kind = name_kind
        elif class_kind == POSITIVE and pin_kind == NEGATIVE:
            kind = NEGATIVE
        elif class_kind:
            kind = class_kind
        elif pin_kind:
            kind = pin_kind
        else:
            kind = NOT_RAIL

        if (name_kind and not possible) or class_kind or (supply_only and not name_kind and not possible):
            section, checked = MAIN, True
        elif possible or over_threshold:
            section, checked = MAIN, False
        else:
            section, checked = REJECTED, False

        voltage = 0.0 if kind == GROUND else parse_voltage(net.name)
        candidates.append(RailCandidate(
            net=net.name, kind=kind, nominal_voltage=voltage,
            ground_kind=default_ground_kind(net.name) if kind == GROUND else None,
            ic_count=len(ic_refs), ic_pins=sorted(ic_pins, key=_pin_sort_key),
            detected_by=detected_by, checked=checked, section=section, possible=possible,
            warning=_warning(net.name, name_kind, class_kind, pin_evidence),
            pin_evidence=pin_evidence,
        ))

    _mark_filtered_branches(board, candidates, branch_nets)
    candidates.sort(key=lambda c: (c.section != MAIN, not c.checked, RAIL_KINDS.index(c.kind), -c.ic_count, c.net))
    return candidates


def _is_series_short(comp) -> bool:
    """İki pinli ferrit / bobin / 0 Ω: DC'de rayı olduğu gibi geçirir."""
    from .circuit import parse_resistance
    from .text import norm_token, refdes_prefix
    if len([p for p in comp.pins if p.net]) != 2:
        return False
    t = norm_token(comp.type or "")
    if t in ("ferrite", "ferritebead", "inductor", "bead") or (not t and refdes_prefix(comp.refdes) in ("FB", "L", "IND")):
        return True
    return (t == "resistor" or (not t and refdes_prefix(comp.refdes) == "R")) and parse_resistance(comp.value) == 0


def _mark_filtered_branches(board: LoadedBoard, candidates: list[RailCandidate], branch_nets: set[str]) -> None:
    """Ferrit/bobin/0 Ω arkasındaki yerel besleme (MCU'nun VDDA'sı gibi tek entegreli adsız "N$12"): net'te
    yalnız entegre besleme pinleri varsa ve seri elemanla aynı türde işaretli bir raya bağlıysa işaretli gelir,
    gerilimi o raydan alınır (``filtered_branch``). Tanınmazsa yanlış "besleme pini raya bağlı değil" çıkar."""
    nl = board.netlist
    by_net = {c.net: c for c in candidates}
    changed = True
    while changed:                     # zincir: rail -> FB1 -> N$1 -> L2 -> N$2
        changed = False
        for c in candidates:
            if c.checked or c.net not in branch_nets or c.kind not in (POSITIVE, NEGATIVE):
                continue
            for refdes, _pin in nl.nets[c.net].members:
                comp = nl.components[refdes]
                if not comp.populated or not _is_series_short(comp):
                    continue
                other = next((p.net for p in comp.pins if p.net and p.net != c.net), None)
                src = by_net.get(other)
                if src is not None and src.checked and src.kind == c.kind:
                    c.checked, c.section = True, MAIN
                    c.detected_by.append("filtered_branch")
                    if c.nominal_voltage is None:
                        c.nominal_voltage = src.nominal_voltage
                    c.filtered_from = f"{src.net} ({refdes})"
                    changed = True
                    break


def _majority(pin_evidence: dict[str, list[str]]) -> str | None:
    """En çok pinin gösterdiği tür; eşitlikte karar verilmez."""
    counts = sorted(((len(v), k) for k, v in pin_evidence.items()), reverse=True)
    if not counts or (len(counts) > 1 and counts[0][0] == counts[1][0]):
        return None
    return counts[0][1]


def _warning(net_name: str, name_kind, class_kind, pin_evidence: dict[str, list[str]]) -> str | None:
    notes = []
    # Net sınıfı "power" negatif beslemeyi ayırmaz; ad negatifse çelişki sayılmaz.
    if name_kind and class_kind and name_kind != class_kind and not (name_kind == NEGATIVE and class_kind == POSITIVE):
        notes.append(f"ad {KIND_LABELS[name_kind].lower()} diyor, net sınıfı {KIND_LABELS[class_kind].lower()}")
    if name_kind:
        for kind, pins in pin_evidence.items():
            # Negatif besleme pini (V-, VEE) ground'da: tek beslemeli kullanım, çelişki değil.
            if kind != name_kind and not (name_kind == GROUND and kind == NEGATIVE):
                notes.append(f"{KIND_LABELS[kind].lower()} pinine bağlı: {', '.join(pins)}")
    elif len(pin_evidence) > 1:
        notes.append("datasheet pinleri farklı türler gösteriyor: " +
                     "; ".join(f"{KIND_LABELS[k].lower()} {', '.join(v)}" for k, v in pin_evidence.items()))
    elif class_kind == GROUND and pin_evidence and GROUND not in pin_evidence:
        kind, pins = next(iter(pin_evidence.items()))
        notes.append(f"net sınıfı ground ama {KIND_LABELS[kind].lower()} pinine bağlı: {', '.join(pins)}")
    return "; ".join(notes) or None


def manual_candidate(board: LoadedBoard, net_name: str) -> RailCandidate:
    """Kullanıcının elle eklediği net için satır (tür kullanıcı tarafından seçilir)."""
    net = board.netlist.nets[net_name]
    ic_pins = [f"{r}.{p}" for r, p in net.members
               if board.netlist.components[r].populated and board.category(r) == IC]
    return RailCandidate(
        net=net_name, kind=NOT_RAIL, nominal_voltage=parse_voltage(net_name), ground_kind=None,
        ic_count=len({p.split(".")[0] for p in ic_pins}), ic_pins=sorted(ic_pins, key=_pin_sort_key),
        detected_by=["user"], checked=True, section=MAIN,
    )


@dataclass
class RailEdit:
    net: str
    field: str
    old: object
    new: object

    def describe(self) -> str:
        labels = {"checked": "onay", "kind": "tür", "nominal_voltage": "gerilim",
                  "ground_kind": "ground türü", "added": "elle eklendi", "block_link": "bloklarda bağlantı"}
        if self.field == "added":
            return f"{self.net}: elle eklendi"
        fmt = {"kind": lambda v: KIND_LABELS.get(v, v), "ground_kind": lambda v: GROUND_KIND_LABELS.get(v, v),
               "checked": lambda v: "işaretli" if v else "işaretsiz",
               "block_link": lambda v: "öneri" if v is None else ("yerel" if v else "ortak")}.get(self.field, lambda v: "-" if v is None else v)
        return f"{self.net}: {labels[self.field]} {fmt(self.old)} -> {fmt(self.new)}"


def diff_rails(original: list[RailCandidate], final: list[RailCandidate]) -> list[RailEdit]:
    before = {c.net: c for c in original}
    edits = []
    for cand in final:
        old = before.get(cand.net)
        if old is None:
            edits.append(RailEdit(cand.net, "added", None, True))
            continue
        for name in ("checked", "kind", "nominal_voltage", "ground_kind", "block_link"):
            if getattr(old, name) != getattr(cand, name):
                edits.append(RailEdit(cand.net, name, getattr(old, name), getattr(cand, name)))
    return edits


def verified_rails(original: list[RailCandidate], final: list[RailCandidate]) -> list[dict]:
    """İşaretli satırlar -> SPEC 8 ``verified_rails`` listesi."""
    changed = {e.net for e in diff_rails(original, final)}
    return [c.to_verified(c.net in changed) for c in final if c.checked and c.kind != NOT_RAIL]
