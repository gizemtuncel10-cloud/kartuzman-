"""Bir bloğun modele gidecek girdisi (SPEC 5 Adım 4, 6).

Aynı içerik hem token tahmininde hem istemlerde kullanılır, böylece tahmin gerçeğe yakın olur.
Datasheet'ler aynı MPN için bir kez eklenir; boş ve "Datasheet'te bulunmuyor" alanları atılır.
"""
from __future__ import annotations

from .datasheets.loader import NOT_IN_DATASHEET, Datasheet
from .loading import LoadedBoard
from .text import fold


def _keep(value) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip()) and fold(value.strip()) != NOT_IN_DATASHEET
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


def compact_datasheet(ds: Datasheet) -> dict:
    pins = [_prune({"pin": p.number, "name": p.name, "function": p.function, "electrical": p.electrical,
                    "connection": p.connection, "details": p.details}) for p in ds.pins]
    return _prune({
        "mpn": ds.key_mpn,
        "basic": ds.basic,
        "purpose": ds.purpose,
        "specs": ds.specs,
        "pins": pins,
    })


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


def block_payload(board: LoadedBoard, block, rail_nets: set[str], discrepancies: list[dict] | None = None) -> dict:
    datasheets: dict[str, dict] = {}
    for refdes in block.components:
        ds = board.datasheet_for(refdes)
        if ds is not None and ds.key_mpn not in datasheets:
            datasheets[ds.key_mpn] = compact_datasheet(ds)
    payload = {
        "block_id": block.block_id,
        "kind": block.kind,
        "supply_rails": block.supply_rails,
        "ground": block.ground,
        "interfaces": block.interfaces,
        "components": [component_entry(board, r, rail_nets) for r in block.components],
        "datasheets": list(datasheets.values()),
    }
    if discrepancies:
        payload["discrepancies"] = discrepancies
    return payload
