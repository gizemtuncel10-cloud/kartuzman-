"""Yerel ray: blok ayırmada bağlantı sayılan besleme (kullanıcı kararı 2026-11-03).

Ortak raylar (GND, birçok parçayı besleyen dağıtım rayları, kart dışından gelen besleme) blok ayırmada kesilir;
yoksa her şey tek bloğa yapışır. Ama bir regülatörün, ferritin ya da yük anahtarının ürettiği ve az parçayı
besleyen ray, şematikte aynı sayfadaki iki devreyi birbirine bağlayan bir hattır: "sinyal → MOSFET → regülatör
EN → yerel ray → sıcaklık sensörü" zinciri kesilirse sensör kendisini besleyen devreden ayrı düşer.

Ray yerel sayılır ancak:
- ground değilse,
- kartta üretiliyorsa: regülatör çıkışı, başka bir raydan ferrit/bobin/0 Ω ile ayrılmış dal ya da yük anahtarı
  (MOSFET/transistörün diğer ucu başka bir rayda),
- hiçbir konnektör pinine gitmiyorsa (kart dışı besleme değil),
- üreten parça(lar) dışında en fazla ``max_consumers`` entegre/ayrık parçayı besliyorsa.
Kullanıcı ray onay ekranında kararı değiştirebilir (``block_link``: True/False; None = koddaki öneri).
"""
from __future__ import annotations

from dataclasses import dataclass

from .netlist.classify import CONNECTOR, DISCRETE, IC
from .text import natural_key

GROUND = "ground"


@dataclass
class LocalRailInfo:
    local: bool
    reason: str
    producers: list[str]
    consumers: list[str]


def _series_short(comp) -> bool:
    from .rails import _is_series_short
    return _is_series_short(comp)


def _is_switch(board, comp) -> bool:
    if board.category(comp.refdes) != DISCRETE:
        return False
    text = f"{comp.type or ''} {comp.description or ''}".upper()
    return any(w in text for w in ("MOSFET", "FET", "TRANSISTOR", "TRANSİSTÖR", "LOAD SWITCH")) \
        or comp.refdes.upper().startswith("Q")


def analyse_local_rails(board, verified_rails: list[dict], max_consumers: int = 3) -> dict[str, LocalRailInfo]:
    """Her onaylı ray için koddaki öneri (yerel mi) ve gerekçesi."""
    from .dc_analysis import analysis_for
    nl = board.netlist
    rail_map = {r["net"]: r for r in verified_rails}
    other_rails = {n for n, r in rail_map.items() if r.get("type") != GROUND}
    regulators = analysis_for(board, rail_map).regulators
    reg_out = {}
    for ref, reg in regulators.items():
        if reg.get("output_net"):
            reg_out.setdefault(reg["output_net"], []).append(ref)
    out: dict[str, LocalRailInfo] = {}
    for net, rail in rail_map.items():
        if rail.get("type") == GROUND:
            out[net] = LocalRailInfo(False, "ground her zaman ortak", [], [])
            continue
        if net not in nl.nets:
            out[net] = LocalRailInfo(False, "net netlist'te yok", [], [])
            continue
        members = [(r, p) for r, p in nl.nets[net].members if nl.components[r].populated]
        producers: dict[str, str] = {r: "regülatör çıkışı" for r in reg_out.get(net, [])}
        connectors = sorted({r for r, _ in members if board.category(r) == CONNECTOR}, key=natural_key)
        for r, pin in members:
            comp = nl.components[r]
            others = {p.net for p in comp.pins if p.net and p.net != net}
            if not others & other_rails:
                continue
            if _series_short(comp):
                producers.setdefault(r, "filtre/seri eleman")
            elif _is_switch(board, comp):
                producers.setdefault(r, "yük anahtarı")
        consumers = sorted({r for r, _ in members if r not in producers
                            and board.category(r) in (IC, DISCRETE)}, key=natural_key)
        prod = sorted(producers, key=natural_key)
        if connectors:
            out[net] = LocalRailInfo(False, f"konnektöre gidiyor ({', '.join(connectors[:3])}): kart dışı besleme",
                                     prod, consumers)
        elif not producers:
            out[net] = LocalRailInfo(False, "kartta üretildiği bulunamadı", prod, consumers)
        elif len(consumers) > max_consumers:
            out[net] = LocalRailInfo(False, f"{len(consumers)} parçayı besliyor (yerel sınır {max_consumers})",
                                     prod, consumers)
        elif not consumers:
            out[net] = LocalRailInfo(False, "besledi­ği entegre/ayrık parça yok".replace("­", ""), prod, consumers)
        else:
            src = ", ".join(f"{r} ({producers[r]})" for r in prod)
            out[net] = LocalRailInfo(True, f"kaynak {src}; besler: {', '.join(consumers)}", prod, consumers)
    return out


def link_rails(board, verified_rails: list[dict], max_consumers: int = 3) -> tuple[set[str], dict[str, LocalRailInfo]]:
    """Blok ayırmada bağlantı sayılacak raylar: kullanıcının kararı (``block_link``), yoksa koddaki öneri."""
    info = analyse_local_rails(board, verified_rails, max_consumers)
    linked = set()
    for r in verified_rails:
        choice = r.get("block_link")
        if r.get("type") == GROUND:
            continue
        if choice is True or (choice is None and info.get(r["net"]) and info[r["net"]].local):
            linked.add(r["net"])
    return linked, info
