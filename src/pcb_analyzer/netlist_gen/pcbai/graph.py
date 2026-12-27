"""NetworkX pin↔net grafı + sinyal izleme (yol haritası Bölüm 3).

Model: iki tip düğüm — komponent ve net. Kenar = bir komponentin pini bir nete bağlı.
- "net nereye bağlı?" → net komşuları (komponentler).
- "sinyal izleme" → netten başla, bağlı komponentlere git; istenirse
  pasif/seri elemanlar (R/L/FB/ferrit) üzerinden diğer pinlerindeki netlere yayıl.
"""
from __future__ import annotations

import networkx as nx

from .classify import refdes_prefix
from .model import Board

# sinyal yayılımında "geçirgen" sayılan iki uçlu pasifler
_PASSTHROUGH_PREFIX = {"R", "L", "FB", "F"}


class BoardGraph:
    def __init__(self, board: Board):
        self.board = board
        self.g = nx.Graph()
        self._build()

    def _build(self) -> None:
        for refdes, comp in self.board.components.items():
            self.g.add_node(("C", refdes), kind="component", type=comp.type,
                            sheet=comp.sheet)
        for name, net in self.board.nets.items():
            self.g.add_node(("N", name), kind="net", net_class=net.net_class)
            for refdes, pin in net.connections:
                self.g.add_node(("C", refdes), kind="component")
                self.g.add_edge(("N", name), ("C", refdes), pin=pin)

    # ---- temel sorgular ----
    def net_connections(self, net_name: str) -> list[tuple[str, str]]:
        """Bir nete bağlı (refdes, pin) çiftleri."""
        net = self.board.net(net_name)
        return list(net.connections) if net else []

    def pin_net(self, refdes: str, pin: str) -> str | None:
        comp = self.board.component(refdes)
        if not comp:
            return None
        for p in comp.pins:
            if str(p.pin) == str(pin):
                return p.net
        return None

    def component_nets(self, refdes: str) -> list[str]:
        comp = self.board.component(refdes)
        return comp.connected_nets() if comp else []

    def neighbors_of_net(self, net_name: str) -> list[str]:
        """Nete bağlı komponentlerin refdes listesi."""
        if ("N", net_name) not in self.g:
            return []
        return sorted({n[1] for n in self.g.neighbors(("N", net_name)) if n[0] == "C"})

    # ---- sinyal izleme ----
    def trace_signal(self, start_net: str, max_depth: int = 4,
                     through_passives: bool = True) -> dict:
        """Bir netten başlayıp sinyal yolunu çıkarır.

        through_passives=True iken seri direnç/bobin/ferrit üzerinden devam eder
        (örn. seri sonlandırma direnci sonrası aynı sinyalin sürmesi).
        Dönüş: {nets, components, hops[]}.
        """
        if ("N", start_net) not in self.g:
            return {"start": start_net, "found": False, "nets": [], "components": [], "hops": []}

        visited_nets: set[str] = set()
        visited_comps: set[str] = set()
        hops: list[dict] = []
        frontier = [(start_net, 0)]
        visited_nets.add(start_net)

        while frontier:
            net_name, depth = frontier.pop(0)
            comps = self.neighbors_of_net(net_name)
            for refdes in comps:
                visited_comps.add(refdes)
            hops.append({"net": net_name, "depth": depth, "components": comps})

            if depth >= max_depth or not through_passives:
                continue

            # pasif/seri elemanlar üzerinden komşu netlere yayıl
            for refdes in comps:
                if refdes_prefix(refdes) not in _PASSTHROUGH_PREFIX:
                    continue
                comp = self.board.component(refdes)
                if not comp or comp.pin_count > 4:  # çok pinli ise pasif değil
                    continue
                for other_net in comp.connected_nets():
                    if other_net and other_net not in visited_nets:
                        visited_nets.add(other_net)
                        frontier.append((other_net, depth + 1))

        return {
            "start": start_net,
            "found": True,
            "nets": sorted(visited_nets),
            "components": sorted(visited_comps),
            "hops": hops,
        }

    # ---- görselleştirme için ----
    def to_cytoscape(self, max_nodes: int = 400) -> dict:
        """Cytoscape.js / vis-network uyumlu {nodes, edges}."""
        nodes, edges = [], []
        count = 0
        for node, attrs in self.g.nodes(data=True):
            if count >= max_nodes:
                break
            kind, label = node
            nodes.append({"data": {
                "id": f"{kind}:{label}",
                "label": label,
                "kind": attrs.get("kind"),
                "type": attrs.get("type"),
                "sheet": attrs.get("sheet"),
            }})
            count += 1
        node_ids = {n["data"]["id"] for n in nodes}
        for u, v, attrs in self.g.edges(data=True):
            uid = f"{u[0]}:{u[1]}"
            vid = f"{v[0]}:{v[1]}"
            if uid in node_ids and vid in node_ids:
                edges.append({"data": {"source": uid, "target": vid,
                                       "pin": attrs.get("pin")}})
        return {"nodes": nodes, "edges": edges, "truncated": count < self.g.number_of_nodes()}
