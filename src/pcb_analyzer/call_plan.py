"""Bir bloğun model çağrılarına bölünmesi (kullanıcı isteği 2026-11-03: "amacım bağlamın kopmaması").

Blok sınırını devrenin yapısı belirler; token bütçesi yalnız **çağrıyı** böler. Blok tek çağrıya sığmazsa:

1. Parça çağrıları: entegre/ayrık parça/konnektörler bağlantı sırasına göre gruplanır. Her çağrıda bloğun
   TÜM bağlantı özeti, arayüzü, kod çözümlemesi ve uyumsuzlukları vardır; datasheet'lerin tamamı yalnız o
   grubun parçaları için gönderilir, diğerleri için kısa özet (MPN, tür, pin adları) gider.
2. Pasif çağrıları: pasifler küçük gruplarda, datasheet'siz.
3. Blok çağrısı (en son): blok alanları (işlev, özet, sinyal akışı, iddialar, uyumsuzluk kararları, test
   bilgisi) parça çağrılarında yazılan rollerle birlikte yazılır. Uyumsuzluğu olan parçaların datasheet'i
   bütçe izin verdikçe bu çağrıda da tamdır.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .netlist.classify import CONNECTOR, DISCRETE, IC, PASSIVE, TEST_POINT
from .output_estimate import BASE_OUTPUT_TOKENS, OUTPUT_SAFETY, TOKENS_PER_COMPONENT, \
    TOKENS_PER_DISCREPANCY, component_output_tokens
from .text import natural_key
from .tokens import estimate_tokens


@dataclass
class CallPlan:
    single: bool                                   # her şey tek çağrıda (eski "normal" yol)
    groups: list[list[str]] = field(default_factory=list)      # parça çağrıları (entegre/ayrık/konnektör)
    passive_batches: list[list[str]] = field(default_factory=list)
    optional: list[str] = field(default_factory=list)          # test noktaları (isteğe bağlı)
    reason: str = ""

    @property
    def calls(self) -> int:
        return 1 if self.single else len(self.groups) + len(self.passive_batches) + 1


def datasheet_digest(ds, only_pins: set[str] | None = None) -> dict:
    """Tam datasheet'in gönderilmediği çağrılarda bağlam için kısa özet."""
    pins = [[p.number, p.name] for p in ds.pins if p.name and (only_pins is None or p.number in only_pins)]
    out = {"mpn": ds.key_mpn, "type": ds.part_type, "pins": pins,
           "note": "kısa özet; tam datasheet bu parçanın kendi çağrısında verildi"}
    return {k: v for k, v in out.items() if v}


def _order(board, block, refs: list[str]) -> list[str]:
    """Parçaları bağlantı sırasına dizer (aynı sinyal net'ini paylaşanlar art arda), gruplar komşu kalsın."""
    nl = board.netlist
    pending = sorted(refs, key=natural_key)
    if not pending:
        return []
    nets = {r: {p.net for p in nl.components[r].pins if p.net} for r in pending}
    order = [pending.pop(0)]
    while pending:
        last = nets[order[-1]]
        nxt = max(pending, key=lambda r: (len(nets[r] & last), -pending.index(r)))
        pending.remove(nxt)
        order.append(nxt)
    return order


def plan_block_calls(board, block, full_payload: dict, input_budget: int, output_budget: int,
                     chars_per_token: float, n_discrepancies: int, factor: float = 1.0,
                     split_all: bool = False) -> CallPlan:
    """``input_budget``: girdi token sınırı (0: sınırsız). ``output_budget``: modelin çıktı sınırı
    (güvenlik payı burada uygulanır). ``split_all``: her entegre/konnektör kendi çağrısında."""
    cat = board.category
    main = [r for r in block.components if cat(r) in (IC, DISCRETE, CONNECTOR)]
    passives = [r for r in block.components if cat(r) == PASSIVE]
    optional = [r for r in block.components if cat(r) == TEST_POINT]
    out_budget = int(output_budget * OUTPUT_SAFETY)
    factor = max(1.0, factor)
    full_in = estimate_tokens(full_payload, chars_per_token)
    full_out = int((BASE_OUTPUT_TOKENS + sum(component_output_tokens(board, r) for r in main)
                    + TOKENS_PER_COMPONENT * len(passives) + TOKENS_PER_DISCREPANCY * n_discrepancies) * factor)
    fits_in = not input_budget or full_in <= input_budget
    if not split_all and fits_in and full_out <= out_budget:
        return CallPlan(True, optional=optional)

    reason = []
    if not fits_in:
        reason.append(f"girdi ~{full_in} > {input_budget} token")
    if full_out > out_budget:
        reason.append(f"cevap ~{full_out} > {out_budget} token")
    if split_all:
        reason.append("parça parça plan")

    # Parça çağrılarının ortak tabanı: datasheet'ler yerine kısa özetler.
    base = base_payload(board, block, full_payload)
    base_in = estimate_tokens(base, chars_per_token)
    ds_cost: dict[str, int] = {}
    for item in full_payload.get("datasheets", []):
        ds_cost[item.get("mpn")] = estimate_tokens(item, chars_per_token)

    def ds_key(r):
        ds = board.datasheet_for(r)
        return ds.key_mpn if ds is not None else None

    groups: list[list[str]] = []
    current: list[str] = []
    cur_ds: set[str] = set()
    cur_out = 0
    room_out = int(out_budget * 0.85)
    for r in _order(board, block, main):
        key = ds_key(r)
        add_in = ds_cost.get(key, 0) if key and key not in cur_ds else 0
        add_out = int(component_output_tokens(board, r) * factor)
        used_in = base_in + sum(ds_cost.get(k, 0) for k in cur_ds)
        if current and (split_all or (input_budget and used_in + add_in > input_budget)
                        or cur_out + add_out > room_out):
            groups.append(current)
            current, cur_ds, cur_out = [], set(), 0
        current.append(r)
        if key:
            cur_ds.add(key)
        cur_out += add_out
    if current:
        groups.append(current)
    size = max(3, int(room_out / (TOKENS_PER_COMPONENT * factor)))
    batches = [passives[i:i + size] for i in range(0, len(passives), size)]
    return CallPlan(False, groups, batches, optional, "; ".join(reason))


def base_payload(board, block, full_payload: dict) -> dict:
    """Datasheet'leri kısa özete indirilmiş blok girdisi (bağlantı, arayüz, çözümleme aynen)."""
    from .payload import connected_pins
    out = dict(full_payload)
    digests, seen = [], set()
    for r in block.components:
        ds = board.datasheet_for(r)
        if ds is not None and ds.key_mpn not in seen:
            seen.add(ds.key_mpn)
            digests.append(datasheet_digest(ds, connected_pins(board, block.components, ds)))
    out.pop("datasheets", None)
    if digests:
        out["datasheet_digests"] = digests
    return out


def payload_with_datasheets(board, block, full_payload: dict, refs, input_budget: int,
                            chars_per_token: float) -> dict:
    """Taban girdiye ``refs`` parçalarının tam datasheet'lerini ekler (bütçe izin verdikçe)."""
    keys = []
    for r in refs:
        ds = board.datasheet_for(r)
        if ds is not None and ds.key_mpn not in keys:
            keys.append(ds.key_mpn)
    out = base_payload(board, block, full_payload)
    full = {d.get("mpn"): d for d in full_payload.get("datasheets", [])}
    chosen = []
    for k in keys:
        if k not in full:
            continue
        trial = chosen + [full[k]]
        if input_budget and chosen and estimate_tokens({**out, "datasheets": trial}, chars_per_token) > input_budget:
            continue
        chosen = trial
    if chosen:
        out["datasheets"] = chosen
        names = {d.get("mpn") for d in chosen}
        rest = [d for d in out.get("datasheet_digests", []) if d.get("mpn") not in names]
        if rest:
            out["datasheet_digests"] = rest
        else:
            out.pop("datasheet_digests", None)
    return out
