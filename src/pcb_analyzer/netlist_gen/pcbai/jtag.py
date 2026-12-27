"""JTAG sinyal tespiti + zincir (daisy-chain) çıkarımı — devre analizi Faz 7.

Tamamen deterministik, iki bilgi kaynağı birleştirilir:

1. **Net adları** — token bazlı: ``MCU_JTAG_TCK`` → {MCU, JTAG, TCK}. TCK/TMS/
   TDI/TDO/TRST/RTCK (+ SWD: SWCLK/SWDIO/SWO) tokenleri aranır.
2. **Pin adları** — netlist pin fonksiyon adı verdiyse (``p.name``) aynı token
   analizi pinlere uygulanır; net adları anlamsız olsa bile sinyaller bulunur
   ve zincir yönü (TDI girişi / TDO çıkışı) kesinleşir.

Zincir çıkarımı: TDI/TDO **veri netleri** düğüm sayılır (araya giren 2 uçlu
seri direnç/FB köprüleri union-find ile birleştirilir). Konnektörün TDI
netinden başlanır; her adımda gruptaki ziyaret edilmemiş IC'ye geçilir, IC'nin
diğer veri neti üzerinden yürünür; son net konnektörün TDO'suna döner:

    J5 (TDI) → U1 → U2 → J5 (TDO)

Pin adı yoksa bile bu topolojik yürüyüş zincir SIRASINI verir (hangi ucun
TDI/TDO olduğu net adından okunur). Belirsizlikler uydurulmaz, uyarı yazılır.

Zincirin her bacağı (konnektör→U1, U1→U2, … →konnektör) ``segments`` olarak
raporlanır: geçilen netler + üzerinden geçilen köprü malzemeleri (seri
direnç/FB, refdes+tip+değerle). ``path_text`` köprüleri köşeli parantezle
gösterir: ``J5 (TDI) → U1 → [R10] → U2 → J5 (TDO)``.

Çıktı ``board.analysis["jtag"]`` → board JSON ``jtag`` bölümü.
"""
from __future__ import annotations

import re

from .classify import is_ic, refdes_prefix
from .model import Board, Component
from .topology import parse_r

_TOKEN = re.compile(r"[A-Z0-9]+")

# token → sinyal rolü (JTAG + SWD)
_TOKEN_ROLE = {
    "TCK": "tck", "JTCK": "tck", "JTAGCLK": "tck",
    "TMS": "tms", "JTMS": "tms",
    "TDI": "tdi", "JTDI": "tdi",
    "TDO": "tdo", "JTDO": "tdo",
    "TRST": "trst", "NTRST": "trst", "TRSTN": "trst", "JTRST": "trst",
    "NJTRST": "trst",
    "RTCK": "rtck",
    "SWCLK": "swclk", "SWDCLK": "swclk",
    "SWDIO": "swdio",
    "SWO": "swo", "JTDOSWO": "swo",
}
_JTAG_ROLES = ("tck", "tms", "tdi", "tdo", "trst", "rtck")
_SWD_ROLES = ("swclk", "swdio", "swo")
# zincir yürüyüşünde düğüm sayılan veri rolleri
_DATA_ROLES = {"tdi", "tdo"}
# veri hattını bölen 2 uçlu seri köprüler
_BRIDGE_PREFIX = {"R", "FB", "L", "JP"}


def _roles_of(text: str | None) -> set[str]:
    """Bir net/pin adındaki JTAG-SWD rol tokenleri."""
    if not text:
        return set()
    tokens = set(_TOKEN.findall(text.upper()))
    return {_TOKEN_ROLE[t] for t in tokens if t in _TOKEN_ROLE}


def _is_connector(comp: Component) -> bool:
    return comp.type == "Connector" or refdes_prefix(comp.refdes) in ("J", "P", "CN")


class _Union:
    """Veri netlerini seri köprüler üzerinden birleştirmek için union-find."""

    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def find(self, x: str) -> str:
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def _ray_mi(board: Board, name: str) -> bool:
    from .circuits import classify_net
    net = board.nets.get(name)
    sinif = (net.net_class if net is not None else None) or classify_net(name)
    return sinif in ("power", "ground") or bool(re.search(r"(?i)v_?t?ref|vtg|vio|vcc|vdd", name))


def analyze_jtag(board: Board) -> dict:
    """JTAG sinyallerini bulur, zinciri çıkarır; ``analysis['jtag']``e yazar."""
    warnings: list[str] = []

    # --- 1) sinyal tespiti: net adı + pin adı ---------------------------------
    net_roles: dict[str, set[str]] = {}          # net -> roller
    pin_role_of: dict[tuple, str] = {}           # (refdes, pin) -> rol
    for name in board.nets:
        r = _roles_of(name)
        if r:
            net_roles.setdefault(name, set()).update(r)
    for comp in board.components.values():
        for p in comp.pins:
            roles = _roles_of(p.name)
            # pin adında birden çok rol (ör. TDO/SWO) → veri rolünü tercih et
            role = next((x for x in ("tdi", "tdo", "tck", "tms", "trst",
                                     "rtck", "swclk", "swdio", "swo")
                         if x in roles), None)
            if role and p.net:
                pin_role_of[(comp.refdes, p.pin)] = role
                net_roles.setdefault(p.net, set()).add(role)

    signals = {r: sorted(n for n, rs in net_roles.items() if r in rs)
               for r in (*_JTAG_ROLES, *_SWD_ROLES)}
    signals = {r: nets for r, nets in signals.items() if nets}
    has_jtag = any(r in signals for r in _JTAG_ROLES)
    has_swd = any(r in signals for r in _SWD_ROLES)
    if not has_jtag and not has_swd:
        result = {"present": False, "signals": {}, "devices": [],
                  "connectors": [], "chain": [], "chain_text": "",
                  "segments": [], "path_text": "", "warnings": []}
        board.analysis["jtag"] = result
        return result

    # --- 2) veri netleri + seri köprüleri birleştir ---------------------------
    data_nets = {n for n, rs in net_roles.items() if rs & _DATA_ROLES}
    uf = _Union()
    for n in data_nets:
        uf.find(n)
    bridge_edges: list[tuple[str, str, str]] = []   # (refdes, netA, netB)
    for comp in board.components.values():
        if refdes_prefix(comp.refdes) not in _BRIDGE_PREFIX or comp.pin_count != 2:
            continue
        nets = [p.net for p in comp.pins if p.net]
        # pull-up/pull-down direnci köprü değildir: güç/toprak rayı veri
        # grubuna katılırsa tüm raydaki IC'ler 'zincirde' görünür (h_kr vakası)
        if any(_ray_mi(board, n) for n in nets) or not comp.populated:
            continue
        r_deger = parse_r(comp.value) if refdes_prefix(comp.refdes) == "R" else None
        if r_deger is not None and r_deger > 330:
            continue                     # seri sönümleme 0–100 Ω; 1k+ pull direncidir
        if len(nets) == 2 and nets[0] != nets[1] and \
                (nets[0] in data_nets or nets[1] in data_nets):
            data_nets.update(nets)
            uf.union(nets[0], nets[1])
            bridge_edges.append((comp.refdes, nets[0], nets[1]))

    # grup -> bağlı (IC'ler, konnektörler); cihaz -> grupları
    group_ics: dict[str, list[str]] = {}
    group_conns: dict[str, list[str]] = {}
    dev_groups: dict[str, list[str]] = {}
    group_names: dict[str, set[str]] = {}
    for n in sorted(data_nets):          # küme sırası hash tohumuna bağlı: sıralı gez
        g = uf.find(n)
        group_names.setdefault(g, set()).add(n)
        net = board.net(n)
        if not net:
            continue
        for refdes, _pin in net.connections:
            comp = board.component(refdes)
            if not comp or refdes_prefix(refdes) in _BRIDGE_PREFIX:
                continue
            if _is_connector(comp):
                if refdes not in group_conns.setdefault(g, []):
                    group_conns[g].append(refdes)
            elif is_ic(comp):
                if refdes not in group_ics.setdefault(g, []):
                    group_ics[g].append(refdes)
                if g not in dev_groups.setdefault(refdes, []):
                    dev_groups[refdes].append(g)

    connectors = sorted({c for lst in group_conns.values() for c in lst})

    # cihaz başına pin-adı temelli giriş/çıkış neti (varsa — yönü kesinleştirir)
    dev_io: dict[str, dict] = {}
    for (refdes, pin), role in pin_role_of.items():
        if role in _DATA_ROLES and refdes in dev_groups:
            comp = board.component(refdes)
            p = next((x for x in comp.pins if x.pin == pin), None)
            if p and p.net:
                dev_io.setdefault(refdes, {})[role] = p.net

    # --- 3) zincir yürüyüşü ---------------------------------------------------
    # başlangıç adayları: konnektörlü ve adında TDI geçen gruplar; yoksa
    # konnektörlü gruplar; konnektör yoksa tek IC'li uç grupları. Hepsinden
    # yürünür, en çok cihazı kapsayan zincir seçilir (tek bir 'ilk' aday
    # seçmek, küme sırasına bağlı olarak zinciri kısa kesiyordu).
    conn_groups = sorted(g for g in group_conns if group_conns[g])
    tdi_groups = [g for g in conn_groups
                  if any("tdi" in net_roles.get(n, set()) for n in group_names[g])]
    starts = tdi_groups or conn_groups
    if not tdi_groups and conn_groups and has_jtag:
        warnings.append("JTAG: konnektörün TDI neti ayırt edilemedi — "
                        "zincir yönü net adlarından doğrulanamadı")
    if not starts and dev_groups:
        tips = sorted(g for g, ics in group_ics.items() if len(ics) == 1)
        starts = tips or sorted(group_ics)[:1]
        if starts:
            warnings.append("JTAG: veri netlerinde konnektör bulunamadı — "
                            "zincir bir uçtan başlatıldı")

    butce = [5000]   # dallanmalı aramada en çok adım (büyük kartlarda üst sınır)

    def yuru(g, visited_dev=frozenset(), visited_grp=frozenset()):
        """g grubundan zincir yürüyüşü. Bir grupta birden çok aday cihaz varsa
        her biri denenir, en çok cihazı kapsayan dal seçilir.
        Dönüş: (zincir, uyarılar, gezilen cihazlar, geçilen gruplar, kapanış grubu)."""
        butce[0] -= 1
        if g is None or g in visited_grp:
            return [], [], set(visited_dev), [], None
        visited_grp = visited_grp | {g}
        cands = sorted(d for d in group_ics.get(g, []) if d not in visited_dev)
        if not cands:
            return [], [], set(visited_dev), [], (g if visited_dev and group_conns.get(g) else None)
        en_iyi = None
        for dev in (cands if butce[0] > 0 else cands[:1]):
            vd = visited_dev | {dev}
            nxt = sorted(x for x in dev_groups.get(dev, []) if x not in visited_grp)
            alt = yuru(nxt[0] if nxt else None, vd, visited_grp)
            aday = ([dev] + alt[0], alt[1], alt[2] | vd, [g] + alt[3], alt[4])
            if en_iyi is None or (len(aday[0]), aday[4] is not None) > \
                    (len(en_iyi[0]), en_iyi[4] is not None):
                en_iyi = aday
        if len(cands) > 1:
            en_iyi[1].insert(0,
                f"JTAG: {'/'.join(sorted(group_names[g]))} netinde birden çok "
                f"cihaz ({', '.join(cands)}) — zincir sırası belirsiz, "
                f"en uzun zinciri veren {en_iyi[0][0]} izlendi")
        return en_iyi

    yuruyusler = [yuru(st) for st in starts] or [yuru(None)]
    chain, uyari, visited_dev, seg_groups, close_group = max(
        yuruyusler, key=lambda y: (len(y[0]), y[4] is not None))
    warnings.extend(uyari)

    leftover = sorted(set(dev_groups) - visited_dev)
    if leftover:
        warnings.append("JTAG: zincire bağlanamayan cihaz(lar): "
                        + ", ".join(leftover))

    # --- 4) rapor -------------------------------------------------------------
    devices = []
    for d in chain or sorted(dev_groups):
        comp = board.component(d)
        devices.append({
            "refdes": d,
            "part_number": comp.part_number or comp.manufacturer_pn if comp else None,
            "tdi_net": dev_io.get(d, {}).get("tdi"),
            "tdo_net": dev_io.get(d, {}).get("tdo"),
        })

    def _brief(refdes: str) -> dict:
        comp = board.component(refdes)
        return {"refdes": refdes,
                "type": comp.type if comp else None,
                "value": comp.value if comp else None,
                "part_number": (comp.part_number or comp.manufacturer_pn)
                               if comp else None}

    def _seg_walk(grp: str, entry: str | None) -> tuple[list[str], list[str]]:
        """Gruptaki netleri ve köprüleri giriş netinden BFS sırasıyla döndürür."""
        adj: dict[str, list[tuple[str, str]]] = {}
        for ref, a, b in bridge_edges:
            if uf.find(a) == grp:
                adj.setdefault(a, []).append((ref, b))
                adj.setdefault(b, []).append((ref, a))
        nets_in = group_names[grp]
        queue = [entry] if entry in nets_in else sorted(nets_in)[:1]
        net_order: list[str] = []
        br_order: list[str] = []
        while queue:
            n = queue.pop(0)
            if n in net_order:
                continue
            net_order.append(n)
            for ref, other in adj.get(n, []):
                if ref not in br_order:
                    br_order.append(ref)
                queue.append(other)
        net_order += sorted(nets_in - set(net_order))   # kopuk kalan olursa
        return net_order, br_order

    def _attached_net(grp: str, refdes: str, prefer: str | None) -> str | None:
        """refdes'in bu gruptaki neti (pin adından bilinen tercih edilir)."""
        if prefer and prefer in group_names[grp]:
            return prefer
        for n in sorted(group_names[grp]):
            net = board.net(n)
            if net and any(r == refdes for r, _p in net.connections):
                return n
        return None

    # zincirin her bacağı: önceki eleman → cihaz; en sonda cihaz → konnektör (TDO)
    conn = connectors[0] if connectors else None
    segments: list[dict] = []
    prev: str | None = conn
    for i, dev in enumerate(chain):
        grp = seg_groups[i]
        prefer = dev_io.get(prev, {}).get("tdo") if prev else None
        entry = _attached_net(grp, prev, prefer) if prev else None
        nets_o, bridges_o = _seg_walk(grp, entry)
        segments.append({"from": prev, "to": dev, "nets": nets_o,
                         "bridges": [_brief(r) for r in bridges_o]})
        prev = dev
    if close_group is not None and prev and conn:
        entry = _attached_net(close_group, prev,
                              dev_io.get(prev, {}).get("tdo"))
        nets_o, bridges_o = _seg_walk(close_group, entry)
        segments.append({"from": prev, "to": conn, "nets": nets_o,
                         "bridges": [_brief(r) for r in bridges_o]})

    chain_text = ""
    path_text = ""
    if chain:
        head = f"{conn} (TDI) → " if conn else ""
        tail = f" → {conn} (TDO)" if conn else ""
        chain_text = head + " → ".join(chain) + tail
        # köprü malzemeleri köşeli parantezle gösterilen ayrıntılı yol
        parts = [f"{conn} (TDI)"] if conn else []
        for seg in segments:
            parts += [f"[{b['refdes']}]" for b in seg["bridges"]]
            parts.append(f"{seg['to']} (TDO)"
                         if conn and seg["to"] == conn else seg["to"])
        if conn and (not segments or segments[-1]["to"] != conn):
            parts.append(f"{conn} (TDO)")
        path_text = " → ".join(parts)
    elif has_jtag:
        warnings.append("JTAG sinyalleri bulundu ancak zincir çıkarılamadı "
                        "(TDI/TDO veri netine bağlı IC yok)")

    result = {
        "present": True,
        "mode": "jtag" if has_jtag else "swd",
        "signals": signals,
        "connectors": connectors,
        "devices": devices,
        "chain": chain,
        "chain_text": chain_text,
        "segments": segments,
        "path_text": path_text,
        "warnings": warnings,
    }
    board.analysis["jtag"] = result
    return result
