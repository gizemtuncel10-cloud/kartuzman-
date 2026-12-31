"""Bir bloğun modele gidecek girdisi (SPEC 5 Adım 4, 6).

Aynı içerik hem token tahmininde hem istemlerde kullanılır, böylece tahmin gerçeğe yakın olur.
Datasheet'ler aynı MPN için bir kez eklenir; boş ve "Datasheet'te bulunmuyor" alanları atılır.
"""
from __future__ import annotations

from .datasheets.loader import NOT_IN_DATASHEET, Datasheet
from .loading import LoadedBoard
from .text import fold, key_fold


# Modele giden datasheet'te bilgi taşımayan değerler (çıktı JSON'unda datasheet tam kalır).
_EMPTY_TEXTS = (NOT_IN_DATASHEET, "uygulanmaz", "n/a", "datasheet'te belirtilmemistir", "belirtilmemistir",
                "gecerli degildir", "datasheet'te belirtilmemis")


def _keep(value) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        text = fold(value.strip()).rstrip(".")
        return bool(text) and text not in _EMPTY_TEXTS
    if isinstance(value, (list, dict)):
        return bool(value)
    return True


def _prune(obj):
    if isinstance(obj, dict):
        out = {k: _prune(v) for k, v in obj.items()}
        return {k: v for k, v in out.items() if _keep(v)}
    if isinstance(obj, list):
        out = [_prune(v) for v in obj]
        return [v for v in out if _keep(v)]
    return obj


# Bundan çok pinli datasheet'lerde (FPGA, işlemci) yalnız kartta bağlı pinler gönderilir.
LARGE_PIN_COUNT = 64


def connected_pins(board: LoadedBoard, refs, ds: Datasheet) -> set[str] | None:
    """Büyük datasheet için ``refs`` içindeki bu datasheet'li parçaların net'e bağlı pin numaraları;
    küçük datasheet'te ``None`` (hepsi gönderilir)."""
    if len(ds.pins) <= LARGE_PIN_COUNT:
        return None
    out = set()
    for r in refs:
        if board.datasheet_for(r) is ds:
            out |= {p.pin for p in board.netlist.components[r].pins if p.net}
    return out


def analysis_notes(notes: dict, sections: list[str] | None) -> dict:
    """Analize gidecek ek bölümler: pin bölümü ekleri her zaman, diğerleri adı ``sections`` desenlerinden
    birini içeriyorsa (``None``: hepsi). Gitmeyenler bileşenin ``datasheet_notes`` alanında ve soru-cevapta kalır."""
    if sections is None or not notes:
        return notes
    import re
    pats = []
    for s in sections:
        try:
            pats.append(re.compile(s, re.IGNORECASE))
        except re.error:
            continue
    return {k: v for k, v in notes.items()
            if k == "pin_notes" or any(p.search(key_fold(k)) or p.search(str(k)) for p in pats)}


def compact_datasheet(ds: Datasheet, only_pins: set[str] | None = None,
                      note_sections: list[str] | None = None) -> dict:
    selected = [p for p in ds.pins if only_pins is None or p.number in only_pins]
    pins = [_prune({"pin": p.number, "name": p.name, "function": p.function, "electrical": p.electrical,
                    "connection": p.connection, "details": p.details}) for p in selected]
    out = _prune({
        "mpn": ds.key_mpn,
        "basic": ds.basic,
        "purpose": ds.purpose,
        "specs": ds.specs,
        "pins": pins,
        "notes": analysis_notes(ds.notes, note_sections),
    })
    if len(selected) < len(ds.pins):
        out["omitted_pins"] = f"{len(ds.pins) - len(selected)} pin kartta bağlı olmadığı için gönderilmedi"
    return out


def component_entry(board: LoadedBoard, refdes: str, rail_nets: set[str]) -> dict:
    comp = board.netlist.components[refdes]
    match = board.matches.get(refdes)
    entry = {
        "refdes": refdes,
        "category": board.category(refdes),
        "type": comp.type,
        "type_source": comp.type_source,
        "mpn": comp.mpn,
        "value": comp.value,
        "value_source": comp.value_source,
        "description": comp.description,
        "datasheet": match.datasheet.key_mpn if match and match.datasheet else None,
        # [pin, net, ray mı]: bağlantı verisi koddan gelir, model yeniden yazmaz.
        "pins": [[p.pin, p.net, p.net in rail_nets] for p in comp.pins],
    }
    return {k: v for k, v in entry.items() if v is not None}


def block_payload(board: LoadedBoard, block, rails, discrepancies: list[dict] | None = None) -> dict:
    """``rails``: net -> onaylı ray kaydı (gerilimler DC çözümünde kullanılır) veya yalnız net adları."""
    rail_nets = set(rails)
    datasheets: dict[str, dict] = {}
    for refdes in block.components:
        ds = board.datasheet_for(refdes)
        if ds is not None and ds.key_mpn not in datasheets:
            datasheets[ds.key_mpn] = compact_datasheet(ds, connected_pins(board, block.components, ds),
                                                       getattr(board, "note_sections", None))
    payload = {
        "block_id": block.block_id,
        "kind": block.kind,
        "supply_rails": block.supply_rails,
        "ground": block.ground,
        "interfaces": block.interfaces,
        "components": [component_entry(board, r, rail_nets) for r in block.components],
        "datasheets": list(datasheets.values()),
    }
    analysis = code_analysis(board, block.components, rails)
    if analysis:
        payload["code_analysis"] = analysis
    from .dc_analysis import analysis_for
    dc = analysis_for(board, rails).for_block(block.components).get("dc_voltages")
    if dc:
        payload["dc_voltages"] = dc
    links = interface_context(board, block, rails)
    payload.update(links)
    if discrepancies:
        payload["discrepancies"] = discrepancies
    return payload


MAX_CONTEXT_PINS = 8
MAX_CONTEXT_NETS = 150
MAX_PATH_STEPS = 4
MAX_PATHS_PER_NET = 3
_SHORT_TYPES = {"inductor", "ferritebead", "ferrite", "bead", "choke"}


def series_kind(board: LoadedBoard, refdes: str) -> str | None:
    """İki pinli seri pasif mi: 'short' (bobin, ferrit, 0 Ω; DC'de aynı düğüm) / 'resistor' / None
    (kondansatör, diyot ve diğerleri: hat bunlardan geçmez)."""
    from .circuit import parse_resistance
    from .text import norm_token, refdes_prefix
    c = board.netlist.components[refdes]
    if board.category(refdes) != "passive" or len([p for p in c.pins if p.net]) != 2:
        return None
    t, prefix = norm_token(c.type or ""), refdes_prefix(refdes)
    if t in _SHORT_TYPES or (not t and prefix in ("L", "IND", "FB")):
        return "short"
    if t in ("resistor", "res") or (not t and prefix == "R"):
        return "short" if parse_resistance(c.value) == 0 else "resistor"
    return None


def interface_paths(board: LoadedBoard, net: str, inside: set[str], rails, label) -> list[str]:
    """Arayüz net'inden blok DIŞINDAKİ seri pasifler üzerinden karşı uçlar (kullanıcı isteği, 2026-11-16:
    FPGA → 33 Ω seri direnç (başka blokta) → ADC hattında karşı uç modele hiç görünmüyordu).
    Bobin, ferrit, 0 Ω üzerinden devam eder; dirençte durur ve öbür ucunu yazar; kondansatörden geçmez;
    entegre/ayrık/konnektör pininde, rayda ya da DNP parçada durur."""
    from .netlist.classify import CONNECTOR, DISCRETE, IC
    nl = board.netlist
    paths: list[str] = []

    def end_of(other: str, skip: str) -> str | None:
        if other in rails:
            rail = rails[other] if isinstance(rails, dict) else {}
            volt = rail.get("nominal_voltage")
            kind = "ground" if rail.get("type") == "ground" else "ray"
            return f"{other} ({kind}" + (f", {volt:g} V" if isinstance(volt, (int, float)) else "") + ")"
        ends = [label(r, p) for r, p in nl.nets[other].members
                if r != skip and r not in inside and nl.components[r].populated
                and board.category(r) in (IC, DISCRETE, CONNECTOR)]
        if ends:
            return f"{other}: " + ", ".join(ends[:4]) + (f" (+{len(ends) - 4})" if len(ends) > 4 else "")
        return None

    def walk(cur: str, chain: list[str], seen_nets: set[str], seen_parts: set[str]) -> None:
        for r, _pin in nl.nets[cur].members:
            if len(paths) >= MAX_PATHS_PER_NET or r in seen_parts or r in inside:
                continue
            kind = series_kind(board, r)
            if kind is None:
                continue
            other = next((p.net for p in nl.components[r].pins if p.net and p.net != cur), None)
            if other is None or other in seen_nets or other not in nl.nets:
                continue
            c = nl.components[r]
            what = c.value or c.type or ""
            step = (f"{r} ({what})" if what else r) + ("" if c.populated else " [DNP, dizili değil]")
            if not c.populated:
                paths.append("→ " + " → ".join(chain + [step, other]))
                continue
            end = end_of(other, r)
            if kind == "resistor" or end is not None or len(chain) + 1 >= MAX_PATH_STEPS:
                paths.append("→ " + " → ".join(chain + [step, end or other]))
                continue
            walk(other, chain + [step], seen_nets | {other}, seen_parts | {r})

    if net in nl.nets and net not in rails:
        walk(net, [], {net}, set())
    return paths


# Yalnız sunucu isteği "bağlam penceresi aşıldı" diye reddederse kullanılır (kullanıcı bildirimi, 2026-12-31).
TRIM_LEVELS = [
    (1, "istek modele sığmadığı için datasheet'in ek notları ve uzun metinleri kısaltıldı"),
    (2, "istek modele sığmadığı için datasheet'ler yalnız pin adlarıyla gönderildi"),
]
_TRIM_TEXT = {1: 400, 2: 120}


def _shorten(value, limit: int):
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + "… (kısaltıldı)"
    if isinstance(value, dict):
        return {k: _shorten(v, limit) for k, v in value.items()}
    if isinstance(value, list):
        return [_shorten(v, limit) for v in value]
    return value


def trim_payload(payload: dict, rails: list[dict], level: int) -> tuple[dict, list[dict]]:
    """Blok girdisinin kısaltılmış kopyası. Parçaların pin-net bağlantıları, uyumsuzluklar ve kod çözümlemesi
    aynen kalır; datasheet metinleri, konnektör hat listeleri ve başka blokların rayları kısalır."""
    limit = _TRIM_TEXT[level]
    out = dict(payload)
    sheets = []
    for d in payload.get("datasheets", []):
        d = {k: v for k, v in d.items() if k != "notes"}
        if level >= 2:
            d = {k: d[k] for k in ("mpn", "basic", "purpose") if k in d} | {
                "pins": [{k: p[k] for k in ("pin", "name") if k in p} for p in d.get("pins", [])]}
        sheets.append(_shorten(d, limit) | {"shortened": "istek sığmadığı için kısaltıldı"})
    if sheets:
        out["datasheets"] = sheets
    if payload.get("connector_links"):
        out["connector_links"] = [dict(x, to=_capped([t for t in x["to"] if not t.startswith("…")], 8 // level))
                                  for x in payload["connector_links"]]
    own = set(payload.get("supply_rails", [])) | set(payload.get("ground", []))
    small_rails = [{k: v for k, v in r.items() if k in ("net", "type", "nominal_voltage", "ground_kind")}
                   for r in rails if r["net"] in own]
    return out, small_rails


def _capped(items: list[str], limit: int) -> list[str]:
    """``limit`` 0: liste aynen. Yüzlerce pinli tek net'te her pin için bütün karşı uçları yazmak konnektör
    bloğunu yüz binlerce token'a çıkarıyordu (kullanıcı bildirimi, 2026-12-31)."""
    return items[:limit] + [f"… (+{len(items) - limit})"] if limit and len(items) > limit else items


def interface_context(board: LoadedBoard, block, rail_nets) -> dict:
    """Bağlam kopmasın diye bloğun dışındaki karşı uçlar (kod, kesin). ``rail_nets``: ray net'leri kümesi ya
    da net -> onaylı ray kaydı (yollarda gerilim yazılır).

    - ``interface_pins``: arayüz net'inde başka bloklardaki entegre/ayrık parça/konnektör pinleri,
      datasheet pin adıyla ("U1.A5 (IO_L1P)").
    - ``interface_paths``: arayüz net'inden blok dışındaki seri direnç/bobin/ferrit/0 Ω üzerinden ulaşılan
      karşı uçlar (``interface_paths()``).
    - ``connector_links``: bloktaki konnektörlerin başka konnektörlere giden hatları (doğrudan veya
      seri direnç/bobin/ferrit üzerinden; kondansatör hat sayılmaz)."""
    from .netlist.classify import CONNECTOR, DISCRETE, IC
    nl = board.netlist
    inside = set(block.components)

    def label(r, p):
        ds = board.datasheet_for(r)
        dsp = next((x for x in ds.pins if x.number == p), None) if ds else None
        return f"{r}.{p}" + (f" ({dsp.name})" if dsp and dsp.name else "")

    pins: dict[str, list[str]] = {}
    nets = [i["net"] for kind in ("inputs", "outputs", "control", "unknown") for i in block.interfaces.get(kind, [])]
    for net in dict.fromkeys(nets):
        if len(pins) >= MAX_CONTEXT_NETS or net not in nl.nets:
            continue
        outside = [label(r, p) for r, p in nl.nets[net].members
                   if r not in inside and nl.components[r].populated and board.category(r) in (IC, DISCRETE, CONNECTOR)]
        if outside:
            pins[net] = outside[:MAX_CONTEXT_PINS] + ([f"… (+{len(outside) - MAX_CONTEXT_PINS})"]
                                                     if len(outside) > MAX_CONTEXT_PINS else [])
    paths: dict[str, list[str]] = {}
    for net in dict.fromkeys(nets):
        if len(paths) >= MAX_CONTEXT_NETS:
            break
        found = interface_paths(board, net, inside, rail_nets, label)
        if found:
            paths[net] = found
    links = []
    for refdes in block.components:
        if board.category(refdes) != CONNECTOR:
            continue
        for p in nl.components[refdes].pins:
            if not p.net or p.net in rail_nets or p.net not in nl.nets:
                continue
            far: list[str] = []
            via: list[str] = []
            for r, q in nl.nets[p.net].members:
                if r == refdes or not nl.components[r].populated:
                    continue
                cat = board.category(r)
                if cat == CONNECTOR:
                    far.append(f"{r}.{q}")
                elif series_kind(board, r) is not None:
                    other = next((x.net for x in nl.components[r].pins if x.pin != q), None)
                    if other and other not in rail_nets and other in nl.nets:
                        ends = [f"{r2}.{q2}" for r2, q2 in nl.nets[other].members
                                if r2 != r and board.category(r2) == CONNECTOR and nl.components[r2].populated]
                        if ends:
                            far.extend(ends)
                            via.append(r)
            if far:
                links.append({"from": f"{refdes}.{p.pin}", "net": p.net,
                              "to": _capped(sorted(set(far)), getattr(block, "link_limit", 0)),
                              **({"via": sorted(set(via))} if via else {})})
    out = {}
    if pins:
        out["interface_pins"] = pins
    if paths:
        out["interface_paths"] = paths
    if links:
        out["connector_links"] = links[:MAX_CONTEXT_NETS]
    return out


def code_analysis(board: LoadedBoard, refs, rails) -> dict:
    """Kodla devre çözümlemesi: refdes -> {"opamp_channels": [...], "regulator": {...}, "control_pins": [...]}.

    ``rails``: net -> onaylı ray kaydı (veya net adları kümesi; o zaman gerilimler bilinmez)."""
    from .circuit import analyse_opamp
    from .dc_analysis import analysis_for
    if not isinstance(rails, dict):
        rails = {n: {} for n in rails}
    dc = analysis_for(board, rails)
    out = {}
    for refdes in refs:
        if board.category(refdes) != "ic":
            continue
        entry = {}
        channels = analyse_opamp(board, refdes, rails)
        if channels:
            entry["opamp_channels"] = channels
        if refdes in dc.regulators:
            entry["regulator"] = dc.regulators[refdes]
        if dc.controls.get(refdes):
            entry["control_pins"] = dc.controls[refdes]
        if entry:
            out[refdes] = entry
    return out


def dnp_entry(board: LoadedBoard, refdes: str) -> dict:
    comp = board.netlist.components[refdes]
    entry = {"refdes": refdes, "type": comp.type, "value": comp.value, "mpn": comp.mpn,
             "dnp_note": comp.dnp_note, "pins": [[p.pin, p.net] for p in comp.pins]}
    return {k: v for k, v in entry.items() if v is not None}


def assign_dnp(board: LoadedBoard, blocks, rail_nets: set[str]) -> dict[str, list[str]]:
    """Her DNP parçayı, sinyal net'lerini en çok paylaştığı bloğa atar; yalnız raya bağlıysa güç bloğuna.

    ``blocks``: blocks.Block listesi. Dönüş: block_id -> DNP refdes listesi.
    """
    block_of = {r: b.block_id for b in blocks for r in b.components}
    power = next((b.block_id for b in blocks if b.kind == "power"), blocks[0].block_id if blocks else None)
    out: dict[str, list[str]] = {}
    for comp in board.netlist.dnp():
        counts: dict[str, int] = {}
        for p in comp.pins:
            if not p.net or p.net in rail_nets or p.net not in board.netlist.nets:
                continue
            for r, _ in board.netlist.nets[p.net].members:
                if r in block_of:
                    counts[block_of[r]] = counts.get(block_of[r], 0) + 1
        target = max(sorted(counts), key=lambda b: counts[b]) if counts else power
        if target:
            out.setdefault(target, []).append(comp.refdes)
    return out
