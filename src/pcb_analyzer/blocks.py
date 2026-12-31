"""Fonksiyonel blok ayırma (SPEC 5 Adım 2). Model kullanılmaz; blok sınırlarını kod belirler.

Algoritma:
  1. DNP parçalar ve onaylı ray net'leri çıkarılır.
  2. Konnektör ve test noktaları dışarıda tutularak sinyal net'leri üzerinden kümeler bulunur.
     Hiç sinyal net'i olmayan parçalar (regülatör, dekuplaj kondansatörü) ve dışarıyla sinyal
     bağı olmayıp en az iki farklı beslemeye bağlı entegre kümeleri (şarj pompası gibi)
     "Güç" bloğuna gider.
  2b. "Merkez" entegreler (FPGA, işlemci: çok sinyal net'i olan ve birçok entegreye bağlanan)
     raylar gibi kümelemeden çıkarılır; böylece çevre birimleri (ADC zinciri, bellek, PHY…)
     kendi devreleriyle gruplanır. Yalnız merkeze bağlı parçalar (LED, seri direnç, osilatör,
     konfigürasyon belleği) merkezin bloğuna gider; merkezle çevre arasındaki net'ler blok
     arayüzü olur.
  2c. Entegresiz ve en az iki konnektöre giden kümeler (konnektörden konnektöre hatlar: seri direnç,
     ESD, filtre) ve yalnız bu hatları taşıyan konnektörler "Konnektörler arası hatlar" bloğuna gider.
  2d. Merkez entegreden konnektöre giden hatlar (konnektör + aradaki seri/ESD pasifleri) konnektör
     başına ayrı "merkez ↔ konnektör" bloğu olur.
  3. Entegre sayısı sınırı (varsayılan yok) veya token bütçesi aşan kümeler entegre merkezlerine göre bölünür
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
from .netlist.classify import CONNECTOR, DISCRETE, IC, TEST_POINT
from .payload import block_payload, compact_datasheet, component_entry, connected_pins
from .rails import GROUND
from .text import natural_key
from .output_estimate import main_output_tokens
from .tokens import estimate_tokens

POWER = "power"
FUNCTIONAL = "functional"
INTERFACE = "interface"
PASSTHROUGH = "passthrough"      # konnektörden konnektöre hatlar
HUB_IO = "hub_io"                # merkez entegre (FPGA/işlemci) ↔ konnektör hatları
INDICATOR = "indicator"          # yalnız raylara giden küçük devreler (besleme gösterge LED'i…), tek blokta
KIND_LABELS = {POWER: "Güç", FUNCTIONAL: "Fonksiyonel", INTERFACE: "Arayüz",
               PASSTHROUGH: "Konnektörler arası", HUB_IO: "Merkez ↔ konnektör", INDICATOR: "Gösterge / küçük devre"}
# Hiçbir entegreye ya da konnektöre bağlı olmayan, yalnız raylara giden en fazla bu kadar parçalık küme
# (3V3 → R → LED → GND) tek başına blok olmaz; hepsi tek bir blokta toplanır (kullanıcı bildirimi 2026-11-15).
SMALL_ISOLATED_MAX = 4
HUB_HELPER_MAX_NETS = 8   # merkezle bundan çok net paylaşan entegre (bellek, PHY) kendi bloğunda kalır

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
    est_output_tokens: int | None = None   # tahmini cevap boyu (çıktı bütçesi verildiyse)
    # En büyük tek çağrının girdisi: bağlantı özeti + tek bir datasheet (blok birden çok çağrıda üretilebilir).
    est_call_tokens: int = 0
    est_calls: int = 1                      # tahmini model çağrısı (blok tek çağrıya sığmazsa > 1)
    call_note: str = ""                     # neden çok çağrı
    link_limit: int = 0                     # connector_links'te pin başına en fazla karşı uç (0: hepsi)
    warnings: list[str] = field(default_factory=list)


@dataclass
class BlockResult:
    blocks: list[Block]
    block_of: dict[str, str]
    budget: int
    notes: list[str] = field(default_factory=list)
    hubs: list[str] = field(default_factory=list)
    output_budget: int = 0                 # blok cevabı için çıktı bütçesi (0: kontrol edilmedi)
    output_factor: float = 1.0
    payloads: dict = field(default_factory=dict, repr=False)   # blok -> modele gidecek tam girdi
    link_rails: list[str] = field(default_factory=list)        # blok ayırmada bağlantı sayılan yerel raylar
    chars_per_token: float = 3.0
    link_limit: int = 0

    def over_budget(self) -> list[Block]:
        return [b for b in self.blocks if (b.est_call_tokens or b.est_tokens) > self.budget]


class _Splitter:
    def __init__(self, board: LoadedBoard, rail_types: dict[str, str], budget: int,
                 chars_per_token: float, max_ics: int, min_components: int,
                 hub_min_nets: int = 24, hub_min_ics: int = 3, output_budget: int = 0,
                 output_factor: float = 1.0, disc_refs: dict[str, int] | None = None,
                 link_rails: set[str] | None = None) -> None:
        self.board = board
        self.rail_types = rail_types
        self.rail_nets = set(rail_types)
        # Yerel raylar (local_rails.py) kümelemede bağlantı sayılır; ortak raylar kesilir.
        self.link_rails = set(link_rails or ()) & self.rail_nets
        cut = self.rail_nets - self.link_rails
        self.budget = budget
        self.cpt = chars_per_token
        self.max_ics = max_ics if max_ics > 0 else 0     # 0: entegre sayısı sınırı yok (yalnız token bütçesi)
        self.min_components = min_components
        self.hub_min_nets = hub_min_nets
        self.hub_min_ics = hub_min_ics
        self.hubs: list[str] = []
        self.hub_io_hub: dict[str, str] = {}       # konnektör -> merkez entegre
        self.notes: list[str] = []
        nl = board.netlist
        self.populated = [c.refdes for c in nl.components.values() if c.populated]
        self.cat = {r: board.category(r) for r in self.populated}
        self.signal_nets = {
            r: sorted({p.net for p in nl.components[r].pins if p.net and p.net not in cut})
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
        # Bölme sırasındaki tahmin bloğun tam girdisinden (arayüz pinleri, kod çözümlemesi, DC gerilimleri…)
        # küçüktür; tam girdi bütçeyi aşarsa split_blocks bu katsayıyı büyütüp yeniden böler.
        self.factor = 1.0
        # Çıktı sınırı: bloğun cevabı (entegre yorumları, pin kontrolleri, kararlar) en küçük modelin çıktı
        # sınırına sığmalı. Maliyet girdi ve çıktı tahmininin büyüğüdür (çıktı girdi bütçesine ölçeklenir).
        self.output_budget = output_budget
        self.output_factor = output_factor
        self.disc_refs = disc_refs or {}

    # --- maliyet ---
    def output_cost(self, refs) -> int:
        n_disc = sum(self.disc_refs.get(r, 0) for r in refs)
        return main_output_tokens(self.board, refs, n_disc, self.output_factor)

    def cost(self, refs) -> int:
        """Bölme maliyeti (kullanıcı isteği 2026-11-03: bağlam kopmasın): blok tek çağrıya sığmasa da bölünmez,
        çağrılara bölünür (``call_plan``). Bloğu bölmeyi gerektiren tek şey, her çağrıda bulunan bağlantı
        özetinin ve en büyük tek datasheet'in girdi bütçesini aşmasıdır. Datasheet toplamı ve cevap boyu
        yalnız çağrı sayısını artırır."""
        return self.input_cost(refs)

    def _datasheet_cost(self, ds) -> int:
        if ds.key_mpn not in self._ds_cost:
            users = [u for u in self.populated if self.board.datasheet_for(u) is ds]
            pins = connected_pins(self.board, users, ds)
            compact = compact_datasheet(ds, pins, getattr(self.board, "note_sections", None))
            self._ds_cost[ds.key_mpn] = estimate_tokens(compact, self.cpt)
        return self._ds_cost[ds.key_mpn]

    def input_cost(self, refs) -> int:
        total, biggest, seen = 0, 0, set()
        for r in refs:
            total += self._comp_cost[r]
            ds = self.board.datasheet_for(r)
            if ds is not None and ds.key_mpn not in seen:
                seen.add(ds.key_mpn)
                total += 40          # kısa datasheet özeti
                biggest = max(biggest, self._datasheet_cost(ds))
        return int((total + biggest + 200) * self.factor)  # blok başlığı, raylar, arayüz için pay

    def ics(self, refs) -> list[str]:
        return [r for r in refs if self.cat[r] == IC]

    # --- adımlar ---
    def run(self) -> list[tuple[str, list[str]]]:
        core = [r for r in self.populated if self.cat[r] not in (CONNECTOR, TEST_POINT)]
        graph, clusters = self.clusters()
        hub_set = set(self.hubs)
        hub_groups: dict[str, set[str]] = {h: {h} for h in self.hubs}
        power = []
        for r in core:
            if self.signal_nets[r] or r in hub_set:
                continue
            # Yalnız merkezi besleyen yerel raydaki filtre/dekuplaj (işlemcinin VDDA ferriti, FPGA PLL filtresi)
            # merkezin bloğuna; diğer sinyalsiz parçalar güç bloğuna.
            fed = sorted({h for n in self.rails_of[r] for h in self.hub_fed.get(n, ())}, key=natural_key)
            (hub_groups[fed[0]].add(r) if fed else power.append(r))

        functional: list[set[str]] = []
        self.passthrough: list[tuple[set[str], set[str]]] = []     # (küme, dokunduğu konnektörler)
        self.hub_io: dict[str, set[str]] = {}
        self.indicator: set[str] = set()
        for cluster in clusters:
            hub = self._private_hub(cluster) if hub_set else None
            conns = self._connectors_of(cluster)
            if not self.ics(cluster) and hub and conns:
                key = sorted(conns, key=natural_key)[0]
                self.hub_io.setdefault(key, set()).update(cluster)
                self.hub_io_hub[key] = hub
            elif not self.ics(cluster) and not hub and len(conns) >= 2 and not self._touches_ic(cluster) \
                    and not any(self.cat[r] == DISCRETE for r in cluster):
                # Yalnız pasifler: konnektörler arası hat. Transistör/röle sürücüsü gibi ayrık aktif parçalı
                # küme işlevsel bir devredir, kendi bloğu olur.
                self.passthrough.append((cluster, conns))
            elif not self.ics(cluster) and not hub and \
                    all(n in self.link_rails for r in cluster for n in self.signal_nets[r]):
                # Yalnız yerel raylarla bağlı entegresiz güç yolu (sigorta → ters polarite MOSFET'i → filtre):
                # ayrı bir küçük blok değil, güç bloğunun parçası (10 kartlık karşılaştırmada bulundu, 2026-11-04).
                power.extend(cluster)
            elif not self.ics(cluster) and not hub and not conns and not self._touches_ic(cluster) \
                    and len(cluster) <= SMALL_ISOLATED_MAX:
                # Yalnız raylara giden küçük devre (besleme gösterge LED'i ve direnci): tek tek blok olmasın.
                self.indicator |= cluster
            elif self._is_converter(cluster):
                power.extend(cluster)
                self.notes.append(f"{', '.join(sorted(self.ics(cluster), key=natural_key))}: dışa sinyali olmayan, "
                                  "birden fazla beslemeye bağlı küme güç bloğuna alındı.")
            elif hub:
                hub_groups[hub] |= cluster
            else:
                functional.extend(self._split_large(cluster, graph))
        for h in self.hubs:
            self.notes.append(f"{h} merkez entegre ({len(self.signal_nets[h])} sinyal net'i): çevre birimleri kendi "
                              f"bloklarına ayrıldı; yalnız merkeze bağlı {len(hub_groups[h]) - 1} parça merkezin "
                              "bloğuna alındı.")

        functional = self._merge_small(functional)
        groups = [(POWER, sorted(power, key=natural_key))] if power else []
        groups += [(FUNCTIONAL, sorted(g, key=natural_key)) for g in hub_groups.values()]
        groups += [(FUNCTIONAL, sorted(g, key=natural_key)) for g in functional]
        groups.sort(key=lambda g: (g[0] != POWER, natural_key(g[1][0])))
        groups += [(HUB_IO, sorted(g, key=natural_key)) for _, g in sorted(self.hub_io.items(),
                                                                          key=lambda kv: natural_key(kv[0]))]
        groups += [(PASSTHROUGH, sorted(g, key=natural_key)) for g in self._passthrough_groups()]
        if self.indicator:
            groups.append((INDICATOR, sorted(self.indicator, key=natural_key)))
        return self._attach_edges(groups)

    def _passthrough_groups(self) -> list[set[str]]:
        """Konnektörler arası hatlar konnektör kümesine göre ayrı bloklardır (kullanıcı bildirimi 2026-11-17:
        bütün hatlar tek blokta toplanıp refdes sırasıyla bölünüyordu; bir hattın direnci ile kondansatörü ayrı
        bloklara düşüyor, çağrılar bütçeyi aşıyordu). Aynı konnektörlere giden hatlar bir arada; ortak konnektörü
        olan küçük gruplar, birleşik grup bütçenin yarısını aşmadıkça birleştirilir."""
        merged: list[tuple[set[str], set[str]]] = []
        for cluster, conns in sorted(self.passthrough,
                                     key=lambda cc: [natural_key(c) for c in sorted(cc[1], key=natural_key)]):
            target = next((g for g in merged if g[1] == conns), None)
            if target is None:
                target = next((g for g in merged if g[1] & conns
                               and self.cost(g[0] | cluster) <= self.budget // 2), None)
            if target is None:
                merged.append((set(cluster), set(conns)))
            else:
                target[0].update(cluster)
                target[1].update(conns)
        return [g for g, _ in merged]

    def connected_units(self, refs: list[str]) -> list[list[str]]:
        """Parçaları sinyal net'leri üzerinden bağlı birimlere ayırır (konnektör ve merkez entegre üzerinden
        yayılmaz; onlar tek başına birimdir): bölmede bir hattın / devrenin parçaları (seri direnç ve
        kondansatörü) birlikte kalır."""
        pending = set(refs)
        units: list[list[str]] = []
        for start in sorted(refs, key=natural_key):
            if start not in pending:
                continue
            pending.discard(start)
            unit, queue = [], [start]
            while queue:
                r = queue.pop(0)
                unit.append(r)
                if self.cat.get(r) == CONNECTOR or r in self.hubs:
                    continue          # konnektör/merkez üzerinden yayılınca bütün hatlar birbirine karışır
                for n in sorted(self.signal_nets.get(r, ()), key=natural_key):
                    for m in sorted(self.net_members[n], key=natural_key):
                        if m in pending and self.cat.get(m) != CONNECTOR and m not in self.hubs:
                            pending.discard(m)
                            queue.append(m)
            units.append(unit)
        return units

    def clusters(self) -> tuple[nx.Graph, list[set[str]]]:
        """Merkez entegreler dışında, sinyal net'leri (ve yerel raylar) üzerinden bağlı parça kümeleri."""
        core = [r for r in self.populated if self.cat[r] not in (CONNECTOR, TEST_POINT)]
        self.hubs = self._find_hubs(core)
        hub_set = set(self.hubs)
        self._cut_hub_fed(hub_set)
        graph = nx.Graph()
        for r in core:
            if self.signal_nets[r] and r not in hub_set:
                graph.add_node(r)
        for members in self.net_members.values():
            inner = sorted(m for m in members if m in graph)
            for a, b in zip(inner, inner[1:]):
                graph.add_edge(a, b)
        return graph, [set(c) for c in nx.connected_components(graph)]

    def _cut_hub_fed(self, hub_set: set[str]) -> None:
        """Yalnız merkez entegreyi (ve en fazla bir üreticiyi) besleyen yerel ray (FPGA 1V0 çekirdeği, PLL ya da
        VDDA filtresi) kümelemede kesilir: yoksa merkezin besleme filtresi regülatörün bloğuna yapışır
        (10 kartlık karşılaştırmada bulundu, 2026-11-04). Raydaki filtre parçaları merkezin bloğuna gider."""
        self.hub_fed: dict[str, list[str]] = {}
        if not hub_set:
            return
        for n in sorted(self.link_rails):
            ics = {m for m in self.net_members.get(n, ()) if self.cat[m] == IC}
            hubs = ics & hub_set
            if hubs and len(ics - hub_set) <= 1:
                self.hub_fed[n] = sorted(hubs, key=natural_key)
        if not self.hub_fed:
            return
        for r in self.populated:
            self.signal_nets[r] = [n for n in self.signal_nets[r] if n not in self.hub_fed]
        for n in self.hub_fed:
            self.net_members.pop(n, None)
            self.notes.append(f"{n} yalnız merkez entegreyi ({', '.join(self.hub_fed[n])}) besliyor: filtre parçaları "
                              "merkezin bloğunda, regülatör güç tarafında kalır.")

    def _touches_ic(self, cluster: set[str]) -> bool:
        return any(self.cat[m] == IC for r in cluster for n in self.signal_nets[r] for m in self.net_members[n])

    def _find_hubs(self, core: list[str]) -> list[str]:
        """FPGA/işlemci gibi merkez entegreler: en az ``hub_min_nets`` sinyal net'i ve doğrudan veya tek bir
        pasif (seri direnç gibi) üzerinden en az ``hub_min_ics`` başka entegreye bağlantı."""
        hubs = []
        for r in core:
            if self.cat[r] != IC or len(self.signal_nets[r]) < self.hub_min_nets:
                continue
            reached: set[str] = set()
            for n in self.signal_nets[r]:
                for m in self.net_members[n] - {r}:
                    if self.cat[m] == IC:
                        reached.add(m)
                    elif self.cat[m] not in (CONNECTOR, TEST_POINT) and len(self.signal_nets[m]) <= 4:
                        for n2 in self.signal_nets[m]:
                            reached |= {m2 for m2 in self.net_members[n2] if m2 != r and self.cat[m2] == IC}
            if len(reached) >= self.hub_min_ics:
                hubs.append(r)
        return sorted(hubs, key=natural_key)

    def _private_hub(self, cluster: set[str]) -> str | None:
        """Küme yalnız merkez entegreye hizmet ediyorsa o merkezi döndürür: entegresiz kümeler (LED,
        seri direnç) ile kendi konnektörü olmayan, merkezle az net paylaşan küçük entegre kümeleri
        (osilatör, konfigürasyon belleği). Bellek veya PHY gibi geniş arayüzlü birimler ayrı kalır."""
        hubs = set(self.hubs)
        shared: dict[str, set[str]] = defaultdict(set)
        for r in cluster:
            for n in self.signal_nets[r]:
                for h in self.net_members[n] & hubs:
                    shared[h].add(n)
        if not shared:
            return None
        if self.ics(cluster):
            nets = set().union(*shared.values())
            if (len(cluster) > self.min_components or self._connectors_of(cluster)
                    or len(nets) > HUB_HELPER_MAX_NETS):
                return None
        return max(sorted(shared, key=natural_key), key=lambda h: len(shared[h]))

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
        if (not self.max_ics or len(ics) <= self.max_ics) and self.cost(cluster) <= self.budget:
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
                    if (self.max_ics and group_ics[a] + group_ics[b] > self.max_ics) \
                            or group_cost[a] + group_cost[b] > self.budget:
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
        limit = f"{self.max_ics} entegre, " if self.max_ics else ""
        self.notes.append(f"{len(ics)} entegreli küme {len(groups)} bloğa bölündü (sınır: {limit}{self.budget} token).")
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
        kinds = [k for k, _ in groups]
        hub_idx = {block_of[h] for h in self.hubs if h in block_of}
        interface: list[str] = []
        for r in sorted((r for r in self.populated if self.cat[r] in (CONNECTOR, TEST_POINT)), key=natural_key):
            targets, c2c = set(), False
            for n in self.signal_nets[r]:
                targets |= {block_of[m] for m in self.net_members[n] if m in block_of}
                others = [m for m in self.net_members[n] if m != r and self.cat[m] != TEST_POINT]
                if others and all(self.cat[m] == CONNECTOR for m in others):
                    c2c = True
            special = {i for i in targets if kinds[i] in (HUB_IO, PASSTHROUGH)}
            if self.cat[r] == CONNECTOR and hub_idx and targets and targets <= hub_idx | special \
                    and (targets & hub_idx or any(kinds[i] == HUB_IO for i in targets)):
                # Merkez entegreye (doğrudan veya seri pasiflerle) giden konnektör: kendi merkez ↔ konnektör bloğu.
                own = next((i for i in sorted(targets) if kinds[i] == HUB_IO), None)
                if own is None:
                    groups.append((HUB_IO, []))
                    kinds.append(HUB_IO)
                    own = len(groups) - 1
                    self.hub_io_hub[r] = next(h for h in self.hubs if block_of.get(h) in targets)
                target = own
            elif self.cat[r] == CONNECTOR and (c2c or special) and targets <= {i for i in targets if kinds[i] == PASSTHROUGH}:
                # Yalnız başka konnektörlere giden hatlar: hatlarının çoğunun bulunduğu "konnektörler arası" bloğu;
                # hiç pasifi olmayan (doğrudan konnektör–konnektör) hatlar karşı konnektörün bloğuna.
                shared = {i: sum(1 for n in self.signal_nets[r] if any(block_of.get(m) == i
                                                                      for m in self.net_members[n]))
                          for i in targets}
                own = max(sorted(shared), key=lambda i: shared[i]) if shared else None
                if own is None:
                    partners = {m for n in self.signal_nets[r] for m in self.net_members[n]
                                if m != r and self.cat[m] == CONNECTOR}
                    own = next((block_of[m] for m in sorted(partners, key=natural_key)
                                if m in block_of and kinds[block_of[m]] == PASSTHROUGH), None)
                if own is None:
                    groups.append((PASSTHROUGH, []))
                    kinds.append(PASSTHROUGH)
                    own = len(groups) - 1
                target = own
            elif len(targets) == 1:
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
        return [(k, refs) for k, refs in groups if refs]


def _name(kind: str, refs: list[str], ic_refs: list[str], hubs: list[str] = (), hub_io_hub: dict | None = None,
          discrete_refs=None, connector_refs=None) -> str:
    if kind == POWER:
        return "Güç kaynağı ve dekuplaj"
    if kind == INTERFACE:
        return "Konnektör ve test arayüzü"
    if kind == PASSTHROUGH:
        conns = list(connector_refs or [])
        if conns:
            shown = " ↔ ".join(conns[:4]) + (f" … (+{len(conns) - 4})" if len(conns) > 4 else "")
            return f"{shown} hatları"
        return "Konnektörler arası hatlar"
    if kind == INDICATOR:
        return "Besleme gösterge LED'leri ve küçük devreler"
    if kind == HUB_IO:
        conns = [r for r in refs if r in (hub_io_hub or {})] or refs[:1]
        hub = (hub_io_hub or {}).get(conns[0], "merkez")
        return f"{hub} ↔ {', '.join(conns)} hatları"
    hub = next((h for h in hubs if h in refs), None)
    if hub:
        return f"{hub} merkez entegre ve çevresi"
    if ic_refs:
        shown = ", ".join(ic_refs[:4]) + (f" … (+{len(ic_refs) - 4})" if len(ic_refs) > 4 else "")
        return f"{shown} çevresi"
    actives = [r for r in refs if r in (discrete_refs or ())]
    if actives:
        shown = ", ".join(actives[:4]) + (f" … (+{len(actives) - 4})" if len(actives) > 4 else "")
        return f"{shown} çevresi"
    return f"Pasif devre ({refs[0]})"


def no_net_names(board: LoadedBoard) -> list[str]:
    """ODB++'ta hattı olmayan pinlere verilen ad (``$NONE$``); gerçek bir net değildir."""
    return [n for n in board.netlist.nets if n.rsplit("/", 1)[-1].upper() == "$NONE$"]


def disconnect_nets(board: LoadedBoard, names: list[str]) -> int:
    """Bu net'lerdeki pinleri bağlantısız yapar (pin kalır, net ``None``). Bağlantısı kesilen pin sayısı döner."""
    drop, count = set(names), 0
    for comp in board.netlist.components.values():
        for p in comp.pins:
            if p.net in drop:
                p.net = None
                count += 1
    for n in drop:
        board.netlist.nets.pop(n, None)
    board.__dict__.pop("_dc_analysis_cache", None)
    return count


def analyse_blocks(board: LoadedBoard, verified_rails: list[dict], patterns, budget: int, **options):
    """Uyumsuzluklar + blok ayırma. Bütçe konnektör hat listesi yüzünden aşılmışsa ve kartta ``$NONE$`` varsa bu
    pinler bağlantısız sayılıp ikisi de yeniden hesaplanır (kullanıcı kararı, 2026-12-31: yalnız böyle kartlarda;
    diğer kartların analizi değişmesin). (BlockResult, uyumsuzluklar) döner."""
    from .discrepancy import find_discrepancies
    from .netlist.loader import NetlistIssue
    found = find_discrepancies(board, verified_rails, patterns)
    result = split_blocks(board, verified_rails, budget, discrepancies=found, **options)
    rails = {r["net"] for r in verified_rails}
    names = [n for n in no_net_names(board) if n not in rails] if result.link_limit else []
    if names:
        count = disconnect_nets(board, names)
        note = f"{count} pin $NONE$ (hattı yok) olarak işaretliydi; gerçek bir hat olmadığı için bağlantısız sayıldı."
        board.netlist.issues.append(NetlistIssue("no_net_pins", note))
        found = find_discrepancies(board, verified_rails, patterns)
        result = split_blocks(board, verified_rails, budget, discrepancies=found, **options)
    note = next((i.message for i in board.netlist.issues if i.kind == "no_net_pins"), None)
    if note:
        result.notes.append(note)
    return result, found


def _pack(splitter: _Splitter, refs: list[str]) -> list[list[str]]:
    """Bütçeyi aşan grubu bağlantı sırasıyla (refdes sırasıyla değil) paketler: devreler parçalanmasın."""
    chunks, current = [], []
    for unit in splitter.connected_units(refs):
        pieces = [unit] if splitter.cost(unit) <= splitter.budget else [[r] for r in unit]
        for piece in pieces:
            if current and splitter.cost(current + piece) > splitter.budget:
                chunks.append(current)
                current = []
            current.extend(piece)
    if current:
        chunks.append(current)
    return chunks


LINK_LIMIT = 8            # bütçe konnektör hatları yüzünden aşılırsa pin başına yazılan karşı uç sayısı


def _links_dominate(payload: dict, budget: int, chars_per_token: float) -> bool:
    links = payload.get("connector_links")
    return bool(links) and any(len(x["to"]) > LINK_LIMIT for x in links) \
        and estimate_tokens(links, chars_per_token) > budget * 0.25


def _split_rounds(board, verified_rails, budget, chars_per_token, max_ics, min_components, hub_min_nets, hub_min_ics,
                  output_budget, output_factor, disc_refs, linked, discrepancies, link_limit):
    rail_types = {r["net"]: r["type"] for r in verified_rails}
    factor, result, splitter = 1.0, None, None
    for _round in range(4):
        splitter = _Splitter(board, rail_types, budget, chars_per_token, max_ics, min_components,
                             hub_min_nets, hub_min_ics, output_budget, output_factor, disc_refs, linked)
        splitter.factor = factor
        splitter.link_limit = link_limit
        result = _split_once(board, verified_rails, splitter, budget, chars_per_token, discrepancies)
        # Tam girdisi bütçeyi aşan, bölünebilir (çok parçalı) blok varsa tahmin katsayısını büyütüp yeniden böl.
        over = [b for b in result.blocks if b.est_call_tokens > budget and len(b.components) > 1]
        if not over:
            break
        ratios = [b.est_call_tokens / max(1, splitter.input_cost(b.components) / factor) for b in over]
        new_factor = max(ratios) * 1.05
        if new_factor <= factor * 1.01:
            break
        factor = new_factor
    return factor, result, splitter


def split_blocks(board: LoadedBoard, verified_rails: list[dict], budget: int, chars_per_token: float = 3.0,
                 max_ics: int = 0, min_components: int = 3, discrepancies: list | None = None,
                 hub_min_nets: int = 24, hub_min_ics: int = 3, output_budget: int = 0,
                 output_factor: float = 1.0, local_rail_max: int = 0) -> BlockResult:
    """``discrepancies`` (Aşama 5) verilirse her kaydın ``block_id`` alanı doldurulur ve
    bloğun token tahmini kendi uyumsuzluklarını da içerir. ``local_rail_max``: yerel ray en fazla bu kadar
    entegre/ayrık parçayı besler (0: yerel ray yok, tüm raylar kesilir)."""
    from .local_rails import link_rails
    rail_types = {r["net"]: r["type"] for r in verified_rails}
    disc_refs: dict[str, int] = {}
    for d in discrepancies or []:
        disc_refs[d.refdes] = disc_refs.get(d.refdes, 0) + 1
    linked, rail_info = link_rails(board, verified_rails, local_rail_max) if local_rail_max > 0 else (
        {r["net"] for r in verified_rails if r.get("block_link") is True and r.get("type") != "ground"}, {})
    dropped: list[str] = []
    # Yerel ray bağlantısı bloğun bağlantı özetini bütçenin üstüne çıkarıyorsa o ray ortak sayılır.
    for _round in range(len(linked) + 1):
        probe = _Splitter(board, rail_types, budget, chars_per_token, max_ics, min_components,
                          hub_min_nets, hub_min_ics, output_budget, output_factor, disc_refs, linked)
        _, groups = probe.clusters()
        too_big = [g for g in groups if probe.cost(g) > budget]
        drop = sorted({n for g in too_big for r in g for n in probe.signal_nets[r] if n in linked}, key=natural_key)
        if not drop:
            break
        linked -= set(drop)
        dropped += drop
    local_notes = []
    for net in sorted(linked, key=natural_key):
        info = rail_info.get(net)
        why = info.reason if info and info.local else "kullanıcı bağlantı saydı"
        local_notes.append(f"{net} yerel ray, blok ayırmada bağlantı sayıldı ({why}).")
    local_notes += [f"{n} yerel ray olarak bağlantı sayılınca blok bütçeyi aşıyordu; ortak sayıldı." for n in dropped]
    factor, result, splitter = _split_rounds(board, verified_rails, budget, chars_per_token, max_ics, min_components,
                                             hub_min_nets, hub_min_ics, output_budget, output_factor, disc_refs,
                                             linked, discrepancies, 0)
    if any(_links_dominate(result.payloads[b.block_id], budget, chars_per_token) for b in result.over_budget()):
        # Yalnız bütçe aşıldıysa ve nedeni konnektör hat listesiyse: liste sınırlanıp blok ayırma yinelenir.
        # Bütçeye sığan kartların blokları ve girdileri değişmez.
        factor, result, splitter = _split_rounds(board, verified_rails, budget, chars_per_token, max_ics,
                                                 min_components, hub_min_nets, hub_min_ics, output_budget,
                                                 output_factor, disc_refs, linked, discrepancies, LINK_LIMIT)
        result.notes.append(f"Aynı net'e bağlı çok sayıda konnektör pini blok girdisini bütçenin üstüne çıkarıyordu; "
                            f"konnektör hatlarında pin başına en fazla {LINK_LIMIT} karşı uç yazıldı, kalanı sayıyla.")
    if factor > 1.0:
        result.notes.append(f"Blokların tam girdisi bölme tahmininden büyük çıktı; bölme {factor:.2f} katsayıyla "
                            "yeniden yapıldı.")
    result.output_budget, result.output_factor = output_budget, output_factor
    hub_fed = set(getattr(splitter, "hub_fed", {}))
    result.link_rails = sorted(linked - hub_fed, key=natural_key)
    result.notes[:0] = [n for n in local_notes if n.split(" ", 1)[0] not in hub_fed]
    plan_calls(board, result, disc_refs)
    multi = [b for b in result.blocks if b.est_calls > 1]
    if multi:
        result.notes.append(f"{len(multi)} blok tek çağrıya sığmadığı için bölünmedi, birden çok çağrıda üretilecek "
                            f"({', '.join(b.block_id for b in multi[:8])}{' …' if len(multi) > 8 else ''}); her "
                            "çağrıda bloğun tüm bağlantısı bulunur.")
    return result


def plan_calls(board, result: "BlockResult", disc_refs: dict[str, int] | None = None,
               chars_per_token: float | None = None) -> None:
    """Her blok için tahmini çağrı sayısı ve çıktı tahmini (blok önizlemede gösterilir)."""
    from .call_plan import plan_block_calls
    from .output_estimate import OUTPUT_SAFETY
    disc_refs = disc_refs or {}
    cpt = chars_per_token or result.chars_per_token
    for b in result.blocks:
        n_disc = sum(disc_refs.get(r, 0) for r in b.components)
        b.est_output_tokens = main_output_tokens(board, b.components, n_disc, result.output_factor) \
            if result.output_budget else None
        payload = result.payloads.get(b.block_id)
        if payload is None:
            continue
        model_out = int(result.output_budget / OUTPUT_SAFETY) if result.output_budget else 10 ** 9
        plan = plan_block_calls(board, b, payload, result.budget, model_out, cpt, n_disc, result.output_factor)
        b.est_calls, b.call_note = plan.calls, plan.reason


def _split_once(board, verified_rails, splitter, budget, chars_per_token, discrepancies) -> "BlockResult":
    groups = splitter.run()
    # 7. Bütçeyi aşan grupları paketleyerek böl.
    final: list[tuple[str, list[str], str]] = []
    for kind, refs in groups:
        name = _name(kind, refs, splitter.ics(refs), splitter.hubs, splitter.hub_io_hub,
                     [r for r in refs if splitter.cat.get(r) == DISCRETE],
                     sorted(splitter._connectors_of(refs) | {r for r in refs if splitter.cat.get(r) == CONNECTOR},
                            key=natural_key))
        if len(refs) > 1 and splitter.cost(refs) > budget:
            chunks = [sorted(c, key=natural_key) for c in _pack(splitter, refs)]
            splitter.notes.append(f"{KIND_LABELS[kind]} grubu ({refs[0]}…) bütçeyi aştığı için {len(chunks)} parçaya bölündü.")
            final.extend((kind, c, f"{name} ({i}/{len(chunks)})") for i, c in enumerate(chunks, start=1))
        else:
            final.append((kind, refs, name))
    return _assemble(board, verified_rails, splitter, final, budget, chars_per_token, discrepancies,
                     splitter.notes, splitter.hubs)


def _assemble(board, verified_rails, splitter, final, budget, chars_per_token, discrepancies, notes, hubs):
    rail_types = {r["net"]: r["type"] for r in verified_rails}
    rail_map = {r["net"]: r for r in verified_rails}
    blocks: list[Block] = []
    block_of: dict[str, str] = {}
    for i, (kind, refs, name) in enumerate(final, start=1):
        block_id = f"B{i:02d}"
        block = Block(block_id, name, kind, list(refs), ics=splitter.ics(refs),
                      link_limit=getattr(splitter, "link_limit", 0))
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
    from .call_plan import base_payload
    payloads = {}
    for b in blocks:
        payload = block_payload(board, b, rail_map, by_block.get(b.block_id))
        payloads[b.block_id] = payload
        b.est_tokens = estimate_tokens(payload, chars_per_token)
        biggest = max((estimate_tokens(d, chars_per_token) for d in payload.get("datasheets", [])), default=0)
        b.est_call_tokens = min(b.est_tokens,
                                estimate_tokens(base_payload(board, b, payload), chars_per_token) + biggest)
        if b.est_call_tokens > budget:
            b.warnings.append(f"Bağlantı özeti ve en büyük datasheet ~{b.est_call_tokens} token, bütçe {budget}. "
                              "Tek parça/datasheet bütçeyi aşıyor.")
    return BlockResult(blocks, block_of, budget, list(notes), hubs=list(hubs), payloads=payloads,
                       chars_per_token=chars_per_token, link_limit=getattr(splitter, "link_limit", 0))


# --- elle / yapay zekâ önerisiyle düzenleme -----------------------------------------------------
# Düzenlemeler blok kimliğiyle değil "çapa" refdes'le tutulur (bloğun ilk parçası); bloklar yeniden
# numaralansa da, ayarlar değişip bloklar yeniden hesaplansa da aynı düzenleme uygulanabilir.
#   {"op": "merge",  "anchors": ["U3", "U7"]}              bloklar birleşir (ilk çapanın bloğunda)
#   {"op": "move",   "refdes": "R12", "to": "U7" | None,   parça başka bloğa (None: yeni blok)
#                    "new_name": "..."}
#   {"op": "rename", "anchor": "U3", "name": "..."}

def anchor_of(result: BlockResult, block_id: str) -> str | None:
    block = next((b for b in result.blocks if b.block_id == block_id), None)
    return block.components[0] if block and block.components else None


def describe_edit(edit: dict) -> str:
    op = edit.get("op")
    if op == "merge":
        return "Birleştir: " + " + ".join(f"{a} bloğu" for a in edit.get("anchors", []))
    if op == "move":
        dest = f"{edit['to']} bloğuna" if edit.get("to") else f"yeni bloğa ({edit.get('new_name') or 'adsız'})"
        refs = edit.get("refdes")
        return f"Taşı: {', '.join(refs) if isinstance(refs, list) else refs} → {dest}"
    if op == "rename":
        return f"Ad: {edit.get('anchor')} bloğu → \"{edit.get('name')}\""
    return str(edit)


def apply_block_edits(board: LoadedBoard, verified_rails: list[dict], result: BlockResult, edits: list[dict],
                      chars_per_token: float = 3.0, discrepancies: list | None = None
                      ) -> tuple[BlockResult, list[dict], list[tuple[dict, str]]]:
    """Düzenlemeleri sırayla uygular. Her parça yine tam bir blokta kalır; bütçeyi aşan veya geçersiz
    düzenleme reddedilir. (yeni sonuç, uygulananlar, [(reddedilen, gerekçe)])."""
    budget = result.budget
    rail_types = {r["net"]: r["type"] for r in verified_rails}
    disc_refs: dict[str, int] = {}
    for d in discrepancies or []:
        disc_refs[d.refdes] = disc_refs.get(d.refdes, 0) + 1
    sp = _Splitter(board, rail_types, budget, chars_per_token, 0, 3, output_budget=result.output_budget,
                   output_factor=result.output_factor, disc_refs=disc_refs, link_rails=set(result.link_rails))
    # Bütçe kontrolü bloğun tam girdisine göre: mevcut blokların tam tahmini / bölme tahmini oranı.
    ratios = [b.est_call_tokens / max(1, sp.input_cost(b.components)) for b in result.blocks if b.est_call_tokens]
    sp.factor = max(1.0, max(ratios, default=1.0))
    groups = [{"kind": b.kind, "refs": list(b.components), "name": b.name} for b in result.blocks]
    applied, rejected = [], []

    def find(refdes):
        return next((g for g in groups if refdes in g["refs"]), None)

    for edit in edits:
        snapshot = [{**g, "refs": list(g["refs"])} for g in groups]
        op = edit.get("op")
        touched = []
        reason = None
        if op == "merge":
            targets = []
            for a in edit.get("anchors", []):
                g = find(a)
                if g is None:
                    reason = f"{a} hiçbir blokta yok"
                    break
                if all(g is not t for t in targets):
                    targets.append(g)
            if reason is None and len(targets) < 2:
                reason = "birleştirilecek en az iki farklı blok yok"
            if reason is None:
                dest = targets[0]
                for g in targets[1:]:
                    dest["refs"] += g["refs"]
                    if g["kind"] != dest["kind"]:
                        dest["kind"] = FUNCTIONAL
                    groups.remove(g)
                touched = [dest]
        elif op == "move":
            # "refdes" tek parça ya da parça listesi olabilir; liste birlikte taşınır (2026-11-30).
            refs = edit.get("refdes")
            refs = [refs] if isinstance(refs, str) else list(refs or [])
            missing = [r for r in refs if find(r) is None]
            dest = None
            if not refs:
                reason = "taşınacak parça yok"
            elif missing:
                reason = f"{', '.join(missing)} hiçbir blokta yok"
            elif edit.get("to"):
                dest = find(edit["to"])
                if dest is None:
                    reason = f"hedef {edit['to']} hiçbir blokta yok"
                elif all(find(r) is dest for r in refs):
                    reason = f"{', '.join(refs)} zaten o blokta"
                    dest = None
            else:
                name = (edit.get("new_name") or "").strip() or f"Yeni blok ({refs[0]})"
                dest = next((g for g in groups if g.get("new") and g["name"] == name), None)
                if dest is None:
                    dest = {"kind": FUNCTIONAL, "refs": [], "name": name, "new": True}
                    groups.append(dest)
            if reason is None and dest is not None:
                for r in refs:
                    src = find(r)
                    if src is not dest:
                        src["refs"].remove(r)
                        dest["refs"].append(r)
                touched = [dest]
            groups[:] = [g for g in groups if g["refs"]]
        elif op == "rename":
            g = find(edit.get("anchor"))
            name = (edit.get("name") or "").strip()
            if g is None:
                reason = f"{edit.get('anchor')} hiçbir blokta yok"
            elif not name:
                reason = "ad boş"
            else:
                g["name"] = name
        else:
            reason = f"bilinmeyen işlem: {op}"
        if reason is None:
            for g in touched:
                cost = sp.cost(g["refs"])
                if cost > budget:
                    reason = f"blok bütçeyi aşar (~{cost} > {budget} token)"
        if reason is not None:
            groups[:] = snapshot
            rejected.append((edit, reason))
        else:
            applied.append(edit)
    final = [(g["kind"], sorted(g["refs"], key=natural_key), g["name"]) for g in groups]
    notes = list(result.notes) + [f"Düzenleme: {describe_edit(e)}" for e in applied]
    sp.link_limit = result.link_limit
    edited = _assemble(board, verified_rails, sp, final, budget, chars_per_token, discrepancies, notes, result.hubs)
    edited.output_budget, edited.output_factor = result.output_budget, result.output_factor
    edited.link_rails = list(result.link_rails)
    plan_calls(board, edited, disc_refs)
    return edited, applied, rejected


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
