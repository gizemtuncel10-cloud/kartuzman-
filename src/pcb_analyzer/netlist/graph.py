"""Bağlantı grafiği (SPEC 5 Adım 2.1).

İki parçalı grafik: parça düğümleri ``C:<refdes>``, net düğümleri ``N:<net>``.
Kenar özniteliği ``pins``: o parçanın o net'e bağlı pin numaraları.
DNP parçalar varsayılan olarak grafiğe girmez.
"""
from __future__ import annotations

from collections.abc import Iterable

import networkx as nx

from .loader import Netlist


def comp_node(refdes: str) -> str:
    return "C:" + refdes


def net_node(name: str) -> str:
    return "N:" + name


def build_graph(
    netlist: Netlist,
    categories: dict[str, str] | None = None,
    exclude_nets: Iterable[str] = (),
    include_dnp: bool = False,
) -> nx.Graph:
    excluded = set(exclude_nets)
    graph = nx.Graph()
    for comp in netlist.components.values():
        if not comp.populated and not include_dnp:
            continue
        node = comp_node(comp.refdes)
        graph.add_node(node, kind="component", refdes=comp.refdes,
                       category=(categories or {}).get(comp.refdes), populated=comp.populated)
        for pin in comp.pins:
            if pin.net is None or pin.net in excluded:
                continue
            nnode = net_node(pin.net)
            if nnode not in graph:
                net = netlist.nets.get(pin.net)
                graph.add_node(nnode, kind="net", name=pin.net, net_class=net.net_class if net else None)
            if graph.has_edge(node, nnode):
                graph.edges[node, nnode]["pins"].append(pin.pin)
            else:
                graph.add_edge(node, nnode, pins=[pin.pin])
    return graph


def component_clusters(graph: nx.Graph) -> list[set[str]]:
    """Bağlı bileşen kümeleri (yalnız refdes'ler), büyükten küçüğe."""
    clusters = []
    for nodes in nx.connected_components(graph):
        refs = {graph.nodes[n]["refdes"] for n in nodes if graph.nodes[n]["kind"] == "component"}
        if refs:
            clusters.append(refs)
    clusters.sort(key=lambda c: (-len(c), sorted(c)[0]))
    return clusters
