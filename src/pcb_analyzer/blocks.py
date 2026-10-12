"""Fonksiyonel blok ayırma (SPEC 5 Adım 2). Model kullanılmaz; blok sınırlarını kod belirler.

Algoritma:
  1. DNP parçalar ve onaylı ray net'leri çıkarılır.
  2. Konnektör ve test noktaları dışarıda tutularak sinyal net'leri üzerinden kümeler bulunur.
     Hiç sinyal net'i olmayan parçalar (regülatör, dekuplaj kondansatörü) ve dışarıyla sinyal
     bağı olmayıp en az iki farklı beslemeye bağlı entegre kümeleri (şarj pompası gibi)
     "Güç" bloğuna gider.
  3. Entegre sayısı veya token bütçesi aşan kümeler entegre merkezlerine göre bölünür
     (her pasif en yakın entegreye), sonra sınırlar içinde en çok net paylaşan gruplar
     yeniden birleştirilir.
  4. Entegresiz küçük kümeler, aynı konnektörü paylaştığı bloğa katılır.
  5. Test noktaları net'inin bloğuna, konnektörler tek bloğa gidiyorsa o bloğa, birden
     fazla bloğa gidiyorsa "Arayüz" bloğuna atanır.
  6. Her blok için raylar ve blok arayüzü (bloklar arası net'ler) çıkarılır.
  7. Bütçeyi hâlâ aşan bloklar sırayla paketlenerek bölünür; tek parçası bile sığmayan
     blok uyarıyla işaretlenir.
"""
from __future__ import annotations

import re
from collections import defaultdict, deque
from dataclasses import dataclass, field

import networkx as nx

from .loading import LoadedBoard
from .netlist.classify import CONNECTOR, IC, TEST_POINT
from .payload import block_payload, compact_datasheet, component_entry
from .rails import GROUND
from .text import natural_key
from .tokens import estimate_tokens

POWER = "power"
FUNCTIONAL = "functional"
INTERFACE = "interface"
KIND_LABELS = {POWER: "Güç", FUNCTIONAL: "Fonksiyonel", INTERFACE: "Arayüz"}

_OUTPUT_PIN = re.compile(r"^(V?OUT|OUT[A-Z0-9_+-]*|[A-Z]?OUT\d*|Q\d*|TX[D]?|SDO|DOUT)$", re.IGNORECASE)
_INPUT_PIN = re.compile(r"^([+-]?IN[A-Z0-9_+-]*|IN\d*[+-]?|[+-]IN[A-Z]?|RX[D]?|SDI|DIN|S\d*)$", re.IGNORECASE)
_CONTROL_NET = re.compile(r"(CTRL|_EN\b|^EN|ENABLE|SEL|_CS\b|^CS|RST|RESET|SHDN|SCL|SDA|I2C|SPI|CLK|WP\b)",
                          re.IGNORECASE)


@dataclass
class Block:
    block_id: str
    name: str
    kind: str
    components: list[str]
    supply_rails: list[str] = field(default_factory=list)
    ground: list[str] = field(default_factory=list)
    interfaces: dict = field(default_factory=lambda: {"inputs": [], "outputs": [], "control": [], "unknown": []})
    ics: list[str] = field(default_factory=list)
    est_tokens: int = 0
    warnings: list[str] = field(default_factory=list)


@dataclass
class BlockResult:
    blocks: list[Block]
    block_of: dict[str, str]
    budget: int
    notes: list[str] = field(default_factory=list)

    def over_budget(self) -> list[Block]:
        return [b for b in self.blocks if b.est_tokens > self.budget]


class _Splitter:
    def __init__(self, board: LoadedBoard, rail_types: dict[str, str], budget: int,
                 chars_per_token: float, max_ics: int, min_components: int) -> None:
        self.board = board
        self.rail_types = rail_types
        self.rail_nets = set(rail_types)
        self.budget = budget
        self.cpt = chars_per_token
        self.max_ics = max(1, max_ics)
        self.min_components = min_components
        self.notes: list[str] = []
        nl = board.netlist
        self.populated = [c.refdes for c in nl.components.values() if c.populated]
        self.cat = {r: board.category(r) for r in self.populated}
        self.signal_nets = {
            r: sorted({p.net for p in nl.components[r].pins if p.net and p.net not in self.rail_nets})
            for r in self.populated
        }
        self.rails_of = {
            r: sorted({p.net for p in nl.components[r].pins if p.net in self.rail_nets}) for r in self.populated
        }
        self.net_members: dict[str, set[str]] = defaultdict(set)
        for r in self.populated:
            for n in self.signal_nets[r]:
                self.net_members[n].add(r)
        self._comp_cost = {r: estimate_tokens(component_entry(board, r, self.rail_nets), self.cpt) for r in self.populated}
        self._ds_cost: dict[str, int] = {}

    # --- maliyet ---
    def cost(self, refs) -> int:
        seen, total = set(), 0
        for r in refs:
            total += self._comp_cost[r]
            ds = self.board.datasheet_for(r)
            if ds is not None and ds.key_mpn not in seen:
                seen.add(ds.key_mpn)
                if ds.key_mpn not in self._ds_cost:
                    self._ds_cost[ds.key_mpn] = estimate_tokens(compact_datasheet(ds), self.cpt)
                total += self._ds_cost[ds.key_mpn]
        return total + 200  # blok başlığı, raylar, arayüz için pay

    def ics(self, refs) -> list[str]:
        return [r for r in refs if self.cat[r] == IC]

    # --- adımlar ---
    def run(self) -> list[tuple[str, list[str]]]:
        core = [r for r in self.populated if self.cat[r] not in (CONNECTOR, TEST_POINT)]
        power = [r for r in core if not self.signal_nets[r]]
        graph = nx.Graph()
        for r in core:
            if self.signal_nets[r]:
                graph.add_node(r)
        for members in self.net_members.values():
            inner = sorted(m for m in members if m in graph)
            for a, b in zip(inner, inner[1:]):
                graph.add_edge(a, b)
        clusters = [set(c) for c in nx.connected_components(graph)]

        functional: list[set[str]] = []
        for cluster in clusters:
            if self._is_converter(cluster):
                power.extend(cluster)
                self.notes.append(f"{', '.join(sorted(self.ics(cluster), key=natural_key))}: dışa sinyali olmayan, "
                                  "birden fazla beslemeye bağlı küme güç bloğuna alındı.")
            else:
                functional.extend(self._split_large(cluster, graph))

        functional = self._merge_small(functional)
        groups = [(POWER, sorted(power, key=natural_key))] if power else []
        groups += [(FUNCTIONAL, sorted(g, key=natural_key)) for g in functional]
        groups.sort(key=lambda g: (g[0] != POWER, natural_key(g[1][0])))
        return self._attach_edges(groups)

    def _is_converter(self, cluster: set[str]) -> bool:
        ics = self.ics(cluster)
        if not ics:
            return False
        for r in cluster:
            for n in self.signal_nets[r]:
                if self.net_members[n] - cluster:
                    return False
                if any(self.cat[m] in (CONNECTOR, TEST_POINT) for m in self.net_members[n]):
                    return False
        return all(len([n for n in self.rails_of[ic] if self.rail_types[n] != GROUND]) >= 2 for ic in ics)

    def _split_large(self, cluster: set[str], graph: nx.Graph) -> list[set[str]]:
        ics = sorted(self.ics(cluster), key=natural_key)
        if len(ics) <= self.max_ics and self.cost(cluster) <= self.budget:
            return [cluster]
        if len(ics) < 2:
            return [cluster]   # 7. adımda paketlenerek bölünür
        # Çok kaynaklı BFS: her parça en yakın entegreye.
        owner = {ic: ic for ic in ics}
        queue = deque(ics)
        sub = graph.subgraph(cluster)
        while queue:
            node = queue.popleft()
            for nb in sorted(sub.neighbors(node), key=natural_key):
                if nb not in owner:
                    owner[nb] = owner[node]
                    queue.append(nb)
        groups: dict[str, set[str]] = defaultdict(set)
        for r in cluster:
            groups[owner.get(r, ics[0])].add(r)

        # Sınırlar içinde en çok net paylaşan komşu grupları birleştir (yalnız komşu çiftler taranır).
        group_nets = {k: {n for r in g for n in self.signal_nets[r]} for k, g in groups.items()}
        group_cost = {k: self.cost(g) for k, g in groups.items()}
        group_ics = {k: len(self.ics(g)) for k, g in groups.items()}
        net_groups: dict[str, set[str]] = defaultdict(set)
        for k, nets in group_nets.items():
            for n in nets:
                net_groups[n].add(k)
        adj: dict[str, set[str]] = {k: set() for k in groups}
        for ks in net_groups.values():
            for k in ks:
                adj[k] |= ks - {k}
        while True:
            best = None
            for a in sorted(groups, key=natural_key):
                for b in adj[a]:
                    if natural_key(b) <= natural_key(a):
                        continue
                    if group_ics[a] + group_ics[b] > self.max_ics or group_cost[a] + group_cost[b] > self.budget:
                        continue
                    shared = len(group_nets[a] & group_nets[b])
                    if best is None or shared > best[0]:
                        best = (shared, a, b)
            if best is None:
                break
            _, a, b = best
            groups[a] |= groups.pop(b)
            group_nets[a] |= group_nets.pop(b)
            group_cost[a] = self.cost(groups[a])
            group_ics[a] += group_ics.pop(b)
            group_cost.pop(b)
            for n in adj.pop(b):
                adj[n].discard(b)
                if n != a:
                    adj[n].add(a)
                    adj[a].add(n)
            adj[a].discard(a)
        self.notes.append(f"{len(ics)} entegreli küme {len(groups)} bloğa bölündü "
                          f"(sınır: {self.max_ics} entegre, {self.budget} token).")
        return list(groups.values())

    def _connectors_of(self, refs) -> set[str]:
        out = set()
        for r in refs:
            for n in self.signal_nets[r]:
                out |= {m for m in self.net_members[n] if self.cat[m] == CONNECTOR}
        return out

    def _merge_small(self, groups: list[set[str]]) -> list[set[str]]:
        big = [g for g in groups if self.ics(g) or len(g) >= self.min_components]
        small = [g for g in groups if not (self.ics(g) or len(g) >= self.min_components)]
        for g in small:
            conns = self._connectors_of(g)
            scored = sorted(((len(conns & self._connectors_of(b)), -len(b), i) for i, b in enumerate(big)), reverse=True)
            if scored and scored[0][0] > 0:
                big[scored[0][2]] |= g
            else:
                big.append(g)
        return big

    def _attach_edges(self, groups):
        block_of = {}
        for idx, (_, refs) in enumerate(groups):
            for r in refs:
                block_of[r] = idx
        interface: list[str] = []
        for r in sorted((r for r in self.populated if self.cat[r] in (CONNECTOR, TEST_POINT)), key=natural_key):
            targets = set()
            for n in self.signal_nets[r]:
                targets |= {block_of[m] for m in self.net_members[n] if m in block_of}
            if len(targets) == 1:
                target = targets.pop()
            elif not targets and not self.signal_nets[r] and groups and groups[0][0] == POWER:
                target = 0   # yalnızca raya bağlı test noktası / konnektör
            else:
                interface.append(r)
                continue
            groups[target][1].append(r)
            block_of[r] = target
        for _, refs in groups:
            refs.sort(key=natural_key)
        if interface:
            groups.append((INTERFACE, interface))
        return groups


def _name(kind: str, refs: list[str], ic_refs: list[str]) -> str:
    if kind == POWER:
        return "Güç kaynağı ve dekuplaj"
    if kind == INTERFACE:
        return "Konnektör ve test arayüzü"
    if ic_refs:
        shown = ", ".join(ic_refs[:4]) + (f" … (+{len(ic_refs) - 4})" if len(ic_refs) > 4 else "")
        return f"{shown} çevresi"
    return f"Pasif devre ({refs[0]})"


def _pack(splitter: _Splitter, refs: list[str]) -> list[list[str]]:
    chunks, current = [], []
    for r in refs:
        if current and splitter.cost(current + [r]) > splitter.budget:
            chunks.append(current)
            current = []
        current.append(r)
    if current:
        chunks.append(current)
    return chunks


def split_blocks(board: LoadedBoard, verified_rails: list[dict], budget: int, chars_per_token: float = 3.0,
                 max_ics: int = 6, min_components: int = 3, discrepancies: list | None = None) -> BlockResult:
    """``discrepancies`` (Aşama 5) verilirse her kaydın ``block_id`` alanı doldurulur ve
    bloğun token tahmini kendi uyumsuzluklarını da içerir."""
    rail_types = {r["net"]: r["type"] for r in verified_rails}
    splitter = _Splitter(board, rail_types, budget, chars_per_token, max_ics, min_components)
    groups = splitter.run()

    # 7. Bütçeyi aşan grupları paketleyerek böl.
    final: list[tuple[str, list[str], str]] = []
    for kind, refs in groups:
        if len(refs) > 1 and splitter.cost(refs) > budget:
            chunks = _pack(splitter, refs)
            splitter.notes.append(f"{KIND_LABELS[kind]} grubu ({refs[0]}…) bütçeyi aştığı için {len(chunks)} parçaya bölündü.")
            final.extend((kind, c, f" ({i}/{len(chunks)})") for i, c in enumerate(chunks, start=1))
        else:
            final.append((kind, refs, ""))

    blocks: list[Block] = []
    block_of: dict[str, str] = {}
    for i, (kind, refs, part) in enumerate(final, start=1):
        block_id = f"B{i:02d}"
        ic_refs = splitter.ics(refs)
        block = Block(block_id, _name(kind, refs, ic_refs) + part, kind, refs, ics=ic_refs)
        rails = sorted({n for r in refs for n in splitter.rails_of[r]}, key=natural_key)
        block.supply_rails = [n for n in rails if rail_types[n] != GROUND]
        block.ground = [n for n in rails if rail_types[n] == GROUND]
        blocks.append(block)
        for r in refs:
            block_of[r] = block_id
    _interfaces(board, blocks, block_of, splitter)
    by_block: dict[str, list[dict]] = defaultdict(list)
    for d in discrepancies or []:
        d.block_id = block_of.get(d.refdes)
        if d.block_id:
            by_block[d.block_id].append(d.to_dict())
    for b in blocks:
        b.est_tokens = estimate_tokens(block_payload(board, b, splitter.rail_nets, by_block.get(b.block_id)),
                                       chars_per_token)
        if b.est_tokens > budget:
            b.warnings.append(f"Tahmini {b.est_tokens} token, bütçe {budget}. Tek parça/datasheet bütçeyi aşıyor.")
    return BlockResult(blocks, block_of, budget, splitter.notes)


def _interfaces(board: LoadedBoard, blocks: list[Block], block_of: dict[str, str], sp: _Splitter) -> None:
    by_id = {b.block_id: b for b in blocks}
    for net in sorted(sp.net_members, key=natural_key):
        members = sp.net_members[net]
        touching = sorted({block_of[m] for m in members if m in block_of})
        if len(touching) < 2:
            continue
        # Pin adlarından yön kanıtı: hangi blokta çıkış/giriş pini var?
        drivers, sinks = set(), set()
        for refdes, pin_no in board.netlist.nets[net].members:
            if refdes not in block_of:
                continue
            ds = board.datasheet_for(refdes)
            pin = next((p for p in ds.pins if p.number == pin_no), None) if ds else None
            if pin is None or not pin.name:
                continue
            if _OUTPUT_PIN.match(pin.name):
                drivers.add(block_of[refdes])
            elif _INPUT_PIN.match(pin.name):
                sinks.add(block_of[refdes])
        control = bool(_CONTROL_NET.search(net))
        for bid in touching:
            others = [o for o in touching if o != bid]
            block = by_id[bid]
            if control:
                # "from": çıkış pini olan bloklar; kanıt yoksa boş (bilinmiyor).
                block.interfaces["control"].append({"net": net, "from": sorted(drivers), "blocks": others,
                                                    "kind": None})
            elif bid in drivers and bid not in sinks:
                block.interfaces["outputs"].append({"net": net, "to_block": others, "kind": None})
            elif drivers - {bid}:
                block.interfaces["inputs"].append({"net": net, "from_block": sorted(drivers - {bid}), "kind": None})
            elif bid in sinks:
                # Çıkış pini yok ama bu blokta giriş pini var: sinyal diğer bloktan (ör. dirençle) geliyor.
                block.interfaces["inputs"].append({"net": net, "from_block": others, "kind": None})
            elif sinks - {bid}:
                block.interfaces["outputs"].append({"net": net, "to_block": sorted(sinks - {bid}), "kind": None})
            else:
                block.interfaces["unknown"].append({"net": net, "blocks": others, "kind": None})
