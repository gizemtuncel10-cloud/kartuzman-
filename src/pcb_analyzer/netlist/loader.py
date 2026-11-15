"""netlist.json yükleme ve iç tutarlılık kontrolü (SPEC 4.1, 5 Adım 0).

Bağlantı bilgisi iki yerde bulunur: ``components[].pins`` ve ``nets[].connections``.
Birincil kaynak parça pinleridir (dönüştürücü bunları komponent katmanlarından okur);
``nets`` listesi çapraz kontrol için kullanılır ve her fark ``issues`` listesine yazılır.
Eksik alanlar uydurulmaz, ``None`` kalır.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path


# Bu değerler "tür bilinmiyor" sayılır; tür datasheet'ten veya modelden tamamlanır.
UNKNOWN_TYPES = {"unknown", "undefined", "none", "null", "n/a", "na", "?", "-", "tbd", "other", "bilinmiyor"}

# Tür kaynağı: netlist alanı, datasheet "Tip" alanı veya model çıkarımı (SPEC 4.1).
TYPE_FROM_NETLIST = "netlist"
TYPE_FROM_DATASHEET = "datasheet"
TYPE_FROM_MODEL = "model"
TYPE_FROM_DESCRIPTION = "description"   # açıklama kuralı (CAP, RES… sözcüğü), modelsiz
TYPE_FROM_USER = "user"         # kullanıcı girdi ekranında elle yazdı / öneriyi onayladı


class NetlistFormatError(ValueError):
    """Netlist beklenen yapıda değil (Türkçe mesaj taşır)."""


@dataclass
class Pin:
    pin: str
    net: str | None
    pintype: str | None = None


@dataclass
class Component:
    refdes: str
    type: str | None = None
    type_source: str | None = None     # netlist | datasheet | description | model | user | None
    raw_type: str | None = None        # netlist'teki ham değer ("unknown" dahil)
    category_hint: str | None = None   # modelin bildirdiği sınıf (tür listede tanınmıyorsa sınıflandırmada)
    category_user: str | None = None   # kullanıcının girdi ekranında seçtiği sınıf (her kuralın önünde)
    part_number: str | None = None
    mpn: str | None = None
    manufacturer: str | None = None
    description: str | None = None
    value: str | None = None
    value_source: str | None = None
    populated: bool = True
    dnp_note: str | None = None
    pins: list[Pin] = field(default_factory=list)

    def pin_map(self) -> dict[str, Pin]:
        return {p.pin: p for p in self.pins}


@dataclass
class Net:
    name: str
    net_class: str | None = None
    # (refdes, pin) çiftleri, parça pinlerinden (birincil kaynak) türetilir.
    members: list[tuple[str, str]] = field(default_factory=list)
    listed_in_nets: bool = True


@dataclass
class NetlistIssue:
    kind: str
    message: str
    refs: list[str] = field(default_factory=list)


@dataclass
class Netlist:
    components: dict[str, Component]
    nets: dict[str, Net]
    board: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    issues: list[NetlistIssue] = field(default_factory=list)
    source_file: str = ""
    sha256: str = ""

    @property
    def pin_count(self) -> int:
        return sum(len(c.pins) for c in self.components.values())

    def populated(self) -> list[Component]:
        return [c for c in self.components.values() if c.populated]

    def dnp(self) -> list[Component]:
        return [c for c in self.components.values() if not c.populated]


_TRUE = {"true", "1", "yes", "y", "evet", "e", "dizili", "populated", "fit"}
_FALSE = {"false", "0", "no", "n", "hayir", "hayır", "dnp", "dnf", "nf", "nofit", "not populated", "dizilmez",
          "dizilmiyor"}


def _parse_populated(value) -> bool | None:
    """True/False; dönüştürücü metin ya da sayı yazmışsa ("false", "0", "DNP", 1) de anlaşılır."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        v = value.strip().lower()
        if v in _TRUE:
            return True
        if v in _FALSE:
            return False
    return None


def _opt_str(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _known_type(value) -> str | None:
    text = _opt_str(value)
    if text is None or text.strip().lower() in UNKNOWN_TYPES:
        return None
    return text


def load_netlist(path: str | Path) -> Netlist:
    path = Path(path)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise NetlistFormatError(f"Netlist dosyası okunamadı: {exc}") from exc
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise NetlistFormatError(f"Netlist geçerli bir JSON değil: {exc}") from exc
    netlist = parse_netlist(data)
    netlist.source_file = path.name
    netlist.sha256 = "sha256:" + hashlib.sha256(raw).hexdigest()
    return netlist


def parse_netlist(data) -> Netlist:
    if not isinstance(data, dict) or not isinstance(data.get("components"), list):
        raise NetlistFormatError("Netlist'te 'components' listesi bulunamadı.")
    issues: list[NetlistIssue] = []

    components: dict[str, Component] = {}
    for index, raw in enumerate(data["components"]):
        comp = _parse_component(raw, index, issues)
        if comp is None:
            continue
        if comp.refdes in components:
            issues.append(NetlistIssue("duplicate_refdes", f"{comp.refdes} birden fazla kez tanımlı; ilki kullanıldı.", [comp.refdes]))
            continue
        components[comp.refdes] = comp

    # Birincil kaynak: parça pinleri
    nets: dict[str, Net] = {}
    for comp in components.values():
        for pin in comp.pins:
            if pin.net is None:
                continue
            net = nets.get(pin.net)
            if net is None:
                net = nets[pin.net] = Net(pin.net, listed_in_nets=False)
            net.members.append((comp.refdes, pin.pin))

    listed = _parse_nets(data.get("nets"), issues)
    _cross_check(components, nets, listed, issues)

    board = data.get("board") if isinstance(data.get("board"), dict) else {}
    warnings = [str(w) for w in data.get("warnings", []) if isinstance(w, (str, int, float))] \
        if isinstance(data.get("warnings"), list) else []

    netlist = Netlist(components=components, nets=nets, board=board, warnings=warnings, issues=issues)
    _check_stats(netlist, issues)
    # Aynı sorun birden çok kez çıkabilir (ör. üç kez tanımlı refdes): tek satır, sayısıyla.
    counts: dict[tuple[str, str], int] = {}
    for i in issues:
        counts[(i.kind, i.message)] = counts.get((i.kind, i.message), 0) + 1
    unique, seen = [], set()
    for i in issues:
        key = (i.kind, i.message)
        if key in seen:
            continue
        seen.add(key)
        if counts[key] > 1:
            i = NetlistIssue(i.kind, f"{i.message} ({counts[key]} kez)", i.refs)
        unique.append(i)
    issues[:] = unique
    return netlist


def _parse_component(raw, index: int, issues: list[NetlistIssue]) -> Component | None:
    if not isinstance(raw, dict):
        issues.append(NetlistIssue("bad_component", f"components[{index}] bir nesne değil, atlandı."))
        return None
    refdes = _opt_str(raw.get("refdes"))
    if refdes is None:
        issues.append(NetlistIssue("missing_refdes", f"components[{index}] refdes içermiyor, atlandı."))
        return None
    populated = _parse_populated(raw.get("populated", True))
    if populated is None:
        issues.append(NetlistIssue("bad_populated", f"{refdes}: 'populated' değeri ({raw.get('populated')!r}) "
                                                    "anlaşılamadı, dizili kabul edildi.", [refdes]))
        populated = True
    comp = Component(
        refdes=refdes,
        type=_known_type(raw.get("type")),
        raw_type=_opt_str(raw.get("type")),
        part_number=_opt_str(raw.get("part_number")),
        mpn=_opt_str(raw.get("manufacturer_pn")),
        manufacturer=_opt_str(raw.get("manufacturer")),
        description=_opt_str(raw.get("description")),
        value=_opt_str(raw.get("value")),
        value_source=_opt_str(raw.get("value_source")),
        populated=populated,
        dnp_note=_opt_str(raw.get("dnp_note")),
    )
    if comp.type:
        comp.type_source = TYPE_FROM_NETLIST
    seen: set[str] = set()
    for p in raw.get("pins") or []:
        if not isinstance(p, dict) or _opt_str(p.get("pin")) is None:
            issues.append(NetlistIssue("bad_pin", f"{refdes}: pin numarası olmayan pin kaydı atlandı.", [refdes]))
            continue
        number = _opt_str(p.get("pin"))
        if number in seen:
            issues.append(NetlistIssue("duplicate_pin", f"{refdes}.{number} birden fazla kez tanımlı; ilki kullanıldı.", [refdes]))
            continue
        seen.add(number)
        comp.pins.append(Pin(number, _opt_str(p.get("net")), _opt_str(p.get("pintype"))))
    return comp


def _parse_nets(raw_nets, issues: list[NetlistIssue]) -> dict[str, tuple[str | None, list[tuple[str, str]]]]:
    listed: dict[str, tuple[str | None, list[tuple[str, str]]]] = {}
    if raw_nets is None:
        issues.append(NetlistIssue("missing_nets", "Netlist'te 'nets' listesi yok; çapraz kontrol yapılamadı."))
        return listed
    if not isinstance(raw_nets, list):
        issues.append(NetlistIssue("bad_nets", "'nets' bir liste değil; çapraz kontrol yapılamadı."))
        return listed
    for index, raw in enumerate(raw_nets):
        name = _opt_str(raw.get("name")) if isinstance(raw, dict) else None
        if name is None:
            issues.append(NetlistIssue("bad_net", f"nets[{index}] adı yok, atlandı."))
            continue
        if name in listed:
            issues.append(NetlistIssue("duplicate_net", f"{name} net listesinde birden fazla kez geçiyor.", [name]))
            continue
        conns = []
        for c in raw.get("connections") or []:
            if isinstance(c, dict) and _opt_str(c.get("refdes")) and _opt_str(c.get("pin")):
                conns.append((_opt_str(c["refdes"]), _opt_str(c["pin"])))
        listed[name] = (_opt_str(raw.get("class")), conns)
    return listed


def _cross_check(components, nets, listed, issues: list[NetlistIssue]) -> None:
    if not listed:
        return
    pin_maps = {refdes: comp.pin_map() for refdes, comp in components.items()}
    for name, (net_class, conns) in listed.items():
        net = nets.get(name)
        if net is None:
            # Hiçbir parça pini bu net'e bağlı değil; yine de kayıt tutulur.
            net = nets[name] = Net(name)
        net.net_class = net_class
        net.listed_in_nets = True
        conn_set = set(conns)
        for refdes, pin in conns:
            pins = pin_maps.get(refdes)
            if pins is None:
                issues.append(NetlistIssue("unknown_refdes_in_net", f"{name} net'inde bilinmeyen parça: {refdes}.{pin}", [name, refdes]))
                continue
            p = pins.get(pin)
            if p is None:
                issues.append(NetlistIssue("unknown_pin_in_net", f"{name} net'inde {refdes} parçasında olmayan pin: {pin}", [name, refdes]))
            elif p.net != name:
                issues.append(NetlistIssue(
                    "pin_net_conflict",
                    f"{refdes}.{pin}: parça listesinde '{p.net}', net listesinde '{name}'. Parça listesi esas alındı.",
                    [refdes, name],
                ))
        for refdes, pin in net.members:
            if (refdes, pin) not in conn_set:
                issues.append(NetlistIssue("missing_in_net_list", f"{refdes}.{pin} '{name}' net'ine bağlı ama net listesinde yok.", [refdes, name]))
    for name, net in nets.items():
        if not net.listed_in_nets:
            issues.append(NetlistIssue("net_not_listed", f"'{name}' parça pinlerinde geçiyor ama net listesinde yok.", [name]))


def _check_stats(netlist: Netlist, issues: list[NetlistIssue]) -> None:
    stats = netlist.board.get("stats")
    if not isinstance(stats, dict):
        return
    actual = {
        "components": len(netlist.components),
        "nets": sum(1 for n in netlist.nets.values() if n.listed_in_nets),
        "pins": netlist.pin_count,
    }
    labels = {"components": "bileşen", "nets": "net", "pins": "pin"}
    for key, count in actual.items():
        expected = stats.get(key)
        if isinstance(expected, int) and expected != count:
            issues.append(NetlistIssue("stats_mismatch", f"board.stats {labels[key]} sayısı {expected}, sayılan {count}."))
