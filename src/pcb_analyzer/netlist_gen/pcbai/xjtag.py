"""XJTAG erişim haritası — boundary-scan test kapsamı altyapısı.

FPGA/DSP/CPU/CPLD/MCU gibi programlanabilir cihazların ("tarayıcı") her
pininden çıkan hattın hangi entegre ve transistörlere ulaştığını çıkarır.
XJTAG'de bir netin test edilebilmesi için zincirdeki bir cihazın pinine
(gerekirse seri direnç/FB üzerinden) bağlı olması gerekir; bu harita hangi
hedefin hangi tarayıcı pininden sürülebileceğini/okunabileceğini söyler.

Tamamen deterministik:

- Tarayıcılar = tipi FPGA/DSP/CPU/CPLD/MCU olan IC'ler ∪ JTAG zincirindeki
  cihazlar (``analysis['jtag']['chain']`` — analiz varsa).
- Her tarayıcı pini için net, 2 uçlu seri köprüler (R/FB/L/JP) üzerinden
  genişletilir; güç/toprak sınıfı netlere GENİŞLETİLMEZ (pull-up direnci
  rail’i hedefe çevirmesin) ve güç/toprak pinleri atlanır.
- Hedefler: genişletilmiş netlere bağlı entegreler (``is_ic``) ve
  transistörler; köprü elemanlarının kendisi hedef sayılmaz.

Çıktı ``board.analysis["xjtag"]`` → board JSON ``xjtag`` bölümü:

- ``devices``: tarayıcı başına pin→hedef listesi (net, üzerinden geçilen
  köprüler, hedef refdes+pin)
- ``coverage``: hedef başına hangi tarayıcıdan kaç pinle erişildiği
- ``unreachable``: hiçbir tarayıcı pininden erişilemeyen IC'ler (test
  kapsamı boşluğu)
- ``definitions``: XJTAG projesine girilecek tanımlar — power/ground
  netleri (gerilimle), sabit seviyeli pinler (rail’e doğrudan bağlı strap
  pinleri: mantık 1/0), pull-up/pull-down ile zayıf sabitler, sinyal
  netleri (pin rolleri + hangi tarayıcı pininden test edilebildiği),
  NC/tek-pinli netler. Belirsizlik uydurulmaz — ``notes``'a yazılır.
"""
from __future__ import annotations

import re

from .classify import is_ic, refdes_prefix
from .model import Board
from .power import parse_voltage

# tarayıcı sayılan IC kategorileri
_SCAN_TYPES = {"FPGA", "CPLD", "DSP", "CPU", "MCU"}
# sinyali bölmeyen 2 uçlu seri köprüler (jtag.py ile aynı kural)
_BRIDGE_PREFIX = {"R", "FB", "L", "JP"}

# pin adında besleme anlamına gelen tokenler ([A-Z]+ tokenleri: VDD1 → VDD).
# Raya bağlı pin adı bunlardan birini içeriyorsa besleme pinidir; içermiyorsa
# sabit seviyeli strap pinidir (BOOT0→GND gibi) ve XJTAG'de constant tanımlanır.
_SUPPLY_TOKENS = {
    "VCC", "VDD", "AVDD", "DVDD", "VDDA", "VDDD", "VDDIO", "VDDC", "VCCO",
    "VCCIO", "VCCINT", "VCCAUX", "VCORE", "VBAT", "VIN", "VOUT", "VREF",
    "VREFP", "VREFN", "VTT", "VPP", "VAA", "VEE", "PWR", "POWER",
    "GND", "VSS", "AGND", "DGND", "PGND", "GNDA", "VSSA", "AVSS", "DVSS",
    "EP", "EPAD", "EXP", "THERMAL",
}
_ALPHA_TOKEN = re.compile(r"[A-Z]+")


def _is_supply_pin_name(name: str | None) -> bool | None:
    """Pin adı besleme mi? Ad yoksa ``None`` (bilinmiyor — uydurma yok)."""
    if not name:
        return None
    return any(t in _SUPPLY_TOKENS for t in _ALPHA_TOKEN.findall(name.upper()))


def _is_bridge(comp) -> bool:
    return (refdes_prefix(comp.refdes) in _BRIDGE_PREFIX
            and comp.pin_count == 2)


def build_access_map(board: Board) -> dict:
    """Tarayıcı pinlerinden erişilen entegre/transistör haritasını çıkarır."""
    jt = board.analysis.get("jtag") or {}
    zincir = [r for r in jt.get("chain", []) if r in board.components]
    if jt.get("present") and zincir:
        # JTAG zinciri çıkarıldıysa tarayıcılar YALNIZ zincirdeki cihazlardır:
        # JTAG pinleri bağlı olmayan bir FPGA/MCU boundary-scan ile sürülemez
        scanners = sorted(zincir)
    else:
        scanners = sorted(
            {r for r, c in board.components.items() if c.type in _SCAN_TYPES}
            | set(zincir))

    def _skip_net(name: str | None) -> bool:
        net = board.net(name) if name else None
        return net is None or net.net_class in ("power", "ground")

    if not scanners:
        result = {"scanners": [], "devices": [], "coverage": [],
                  "unreachable": [],
                  "definitions": _build_definitions(board, {}, set()),
                  "summary": {}}
        board.analysis["xjtag"] = result
        return result

    # net → [(köprü refdes, karşı net)] komşuluğu
    bridge_adj: dict[str, list[tuple[str, str]]] = {}
    for comp in board.components.values():
        if not _is_bridge(comp):
            continue
        nets = [p.net for p in comp.pins if p.net]
        if len(nets) == 2 and nets[0] != nets[1]:
            bridge_adj.setdefault(nets[0], []).append((comp.refdes, nets[1]))
            bridge_adj.setdefault(nets[1], []).append((comp.refdes, nets[0]))

    def _expand(net0: str) -> tuple[list[str], list[str]]:
        """Neti seri köprüler üzerinden genişletir (güç/toprağa geçmez)."""
        nets, via = [net0], []
        queue = [net0]
        while queue:
            n = queue.pop(0)
            for ref, other in bridge_adj.get(n, []):
                if other in nets or _skip_net(other):
                    continue
                nets.append(other)
                via.append(ref)
                queue.append(other)
        return nets, via

    devices = []
    # hedef refdes → {tarayıcı → pin sayısı}
    cov_from: dict[str, dict[str, int]] = {}
    # net → o nete (köprüler dahil) erişen tarayıcı pinleri
    net_access: dict[str, list[dict]] = {}
    for sref in scanners:
        comp = board.component(sref)
        pins_out = []
        for p in comp.pins:
            if not p.net or _skip_net(p.net):
                continue
            nets, via = _expand(p.net)
            for n in nets:
                net_access.setdefault(n, []).append(
                    {"scanner": sref, "pin": p.pin})
            targets = []
            for n in nets:
                net = board.net(n)
                for tref, tpin in net.connections:
                    if tref == sref:
                        continue
                    tc = board.component(tref)
                    if not tc or _is_bridge(tc):
                        continue
                    if is_ic(tc) or tc.type == "Transistor":
                        targets.append({"refdes": tref, "pin": tpin,
                                        "type": tc.type, "net": n})
            if not targets:
                continue
            pins_out.append({"pin": p.pin, "name": p.name, "net": p.net,
                             "via": via, "targets": targets})
            for t in targets:
                per = cov_from.setdefault(t["refdes"], {})
                per[sref] = per.get(sref, 0) + 1
        devices.append({
            "refdes": sref,
            "category": comp.type,
            "part_number": comp.part_number or comp.manufacturer_pn,
            "pin_count": comp.pin_count,
            "access_pins": len(pins_out),
            "target_count": len({t["refdes"] for pin in pins_out
                                 for t in pin["targets"]}),
            "pins": pins_out,
        })

    coverage = []
    for tref in sorted(cov_from):
        tc = board.component(tref)
        coverage.append({
            "refdes": tref,
            "type": tc.type if tc else None,
            "part_number": (tc.part_number or tc.manufacturer_pn) if tc else None,
            "from": cov_from[tref],
            "pin_total": sum(cov_from[tref].values()),
        })
    coverage.sort(key=lambda c: -c["pin_total"])

    # erişilemeyen IC'ler: tarayıcı olmayan, hiçbir tarayıcı pininden
    # ulaşılamayan entegreler — XJTAG test kapsamı boşluğu
    unreachable = sorted(
        r for r, c in board.components.items()
        if is_ic(c) and r not in cov_from and r not in scanners)

    n_ic = sum(1 for c in coverage if c["type"] != "Transistor")
    n_tr = sum(1 for c in coverage if c["type"] == "Transistor")
    result = {
        "scanners": scanners,
        "devices": devices,
        "coverage": coverage,
        "unreachable": unreachable,
        "definitions": _build_definitions(board, net_access, set(scanners)),
        "summary": {
            "scanner_count": len(scanners),
            "reachable_ic": n_ic,
            "reachable_transistor": n_tr,
            "unreachable_ic": len(unreachable),
        },
    }
    board.analysis["xjtag"] = result
    return result


def _build_definitions(board: Board, net_access: dict[str, list[dict]],
                       scanners: set[str]) -> dict:
    """XJTAG projesine girilecek tanımları çıkarır.

    XJTAG kurulumunda dört şey tanımlanır; hepsi burada karttan
    deterministik olarak üretilir:

    1. **Power/ground netleri** — test sırasında sürülmemesi gereken netler
       (power'a net adından çözülen nominal gerilim eklenir).
    2. **Sabit (constant) pinler** — rail’e DOĞRUDAN bağlı, adı besleme
       olmayan IC pinleri (BOOT0→GND gibi strap'ler): mantık 1/0.
    3. **Pull-up/pull-down** — rail’e 2 uçlu direnç/jumper ile bağlı sinyal
       netleri: netin boştaki (zayıf) seviyesi.
    4. **Sinyal netleri** — pin rolleri (tarayıcı/IC/transistör/konnektör/
       pasif) ve hangi tarayıcı pininden test edilebildiği; erişimi olmayan
       net ``testable: false`` ile işaretlenir.

    Adı bilinmeyen rail’e bağlı pinler besleme VARSAYILIR ve bu varsayım
    ``notes``'a yazılır — sessizce sabit pin uydurulmaz.
    """
    notes: list[str] = []
    # pin adları: (refdes, pin) → ad (sinyal neti pin listeleri için)
    pin_name: dict[tuple[str, str], str | None] = {}
    for comp in board.components.values():
        for p in comp.pins:
            pin_name[(comp.refdes, p.pin)] = p.name

    # --- 1) power / ground netleri -------------------------------------------
    power_nets, ground_nets = [], []
    for name in sorted(board.nets):
        net = board.net(name)
        if net.net_class == "power":
            power_nets.append({"net": name, "voltage": parse_voltage(name),
                               "pin_count": len(net.connections)})
        elif net.net_class == "ground":
            ground_nets.append({"net": name,
                                "pin_count": len(net.connections)})
    no_volt = [p["net"] for p in power_nets if p["voltage"] is None]
    if no_volt:
        notes.append("Gerilimi adından çözülemeyen power netleri (XJTAG'e "
                     "elle girilmeli): " + ", ".join(no_volt[:10])
                     + (" …" if len(no_volt) > 10 else ""))

    # --- 2) sabit (strap) pinleri: raya doğrudan bağlı IC pinleri -------------
    constant_pins: list[dict] = []
    unnamed_supply = 0
    for refdes in sorted(board.components):
        comp = board.components[refdes]
        if not is_ic(comp):
            continue
        for p in comp.pins:
            net = board.net(p.net) if p.net else None
            if not net or net.net_class not in ("power", "ground"):
                continue
            sup = _is_supply_pin_name(p.name)
            if sup is True:
                continue                      # besleme pini — power netinde
            if sup is None:
                unnamed_supply += 1           # ad yok: besleme varsayılır
                continue
            level = 1 if net.net_class == "power" else 0
            constant_pins.append({
                "refdes": refdes, "pin": p.pin, "name": p.name,
                "rail": p.net, "level": level,
                "voltage": parse_voltage(p.net) if level else 0.0,
                "tie": "direct",
            })
    if unnamed_supply:
        notes.append(f"Rail’e bağlı {unnamed_supply} pinin adı netlist'te yok — "
                     "besleme varsayıldı; strap (sabit) pin olabilecekler "
                     "pin adlı netlist ile doğrulanmalı")

    # --- 3) pull-up / pull-down: sinyal netinin boştaki seviyesi --------------
    pulls: dict[str, list[dict]] = {}
    for comp in board.components.values():
        prefix = refdes_prefix(comp.refdes)
        if prefix not in ("R", "JP") or comp.pin_count != 2:
            continue
        nets = [p.net for p in comp.pins if p.net]
        if len(nets) != 2 or nets[0] == nets[1]:
            continue
        cls = [board.net(n).net_class if board.net(n) else None for n in nets]
        rail_ix = [i for i, c in enumerate(cls) if c in ("power", "ground")]
        if len(rail_ix) != 1:
            continue                          # iki ucu da ray / ikisi de sinyal
        rail, sig = nets[rail_ix[0]], nets[1 - rail_ix[0]]
        level = 1 if cls[rail_ix[0]] == "power" else 0
        pulls.setdefault(sig, []).append({
            "via": comp.refdes, "via_type": prefix, "value": comp.value,
            "rail": rail, "level": level,
            "kind": ("pull-up" if level else "pull-down")
                    if prefix == "R" else "jumper-strap",
        })
    for sig, lst in sorted(pulls.items()):
        if len({p["level"] for p in lst}) > 1:
            notes.append(f"'{sig}' netinde hem pull-up hem pull-down var "
                         f"({', '.join(p['via'] for p in lst)}) — boştaki "
                         "seviye bölücüye bağlı, XJTAG'de elle doğrulanmalı")

    # --- 4) sinyal netleri: pin rolleri + test erişimi ------------------------
    signal_nets: list[dict] = []
    single_pin_nets: list[str] = []
    for name in sorted(board.nets):
        net = board.net(name)
        if net.net_class in ("power", "ground"):
            continue
        if len(net.connections) < 2:
            single_pin_nets.append(name)
            continue
        pull_refs = {p["via"] for p in pulls.get(name, [])}
        pins = []
        for refdes, pnum in net.connections:
            comp = board.component(refdes)
            if comp is None:
                kind = "unknown"
            elif refdes in scanners:
                kind = "scanner"
            elif refdes in pull_refs:
                kind = "pull"
            elif _is_bridge(comp):
                kind = "bridge"
            elif comp.type == "Transistor":
                kind = "transistor"
            elif is_ic(comp):
                kind = "ic"
            elif comp.type == "Connector":
                kind = "connector"
            else:
                kind = "passive"
            pins.append({"refdes": refdes, "pin": pnum,
                         "name": pin_name.get((refdes, pnum)), "kind": kind})
        access = net_access.get(name, [])
        signal_nets.append({
            "net": name, "class": net.net_class,
            "pull": pulls.get(name),
            "pins": pins,
            "scan_access": access,
            "testable": bool(access),
        })

    # --- 5) bağlantısız pinler ------------------------------------------------
    nc_pins = sorted(f"{c.refdes}.{p.pin}"
                     for c in board.components.values()
                     for p in c.pins if not p.net)

    untestable = [s["net"] for s in signal_nets if not s["testable"]]
    return {
        "power_nets": power_nets,
        "ground_nets": ground_nets,
        "constant_pins": constant_pins,
        "signal_nets": signal_nets,
        "single_pin_nets": single_pin_nets,
        "nc_pins": nc_pins,
        "notes": notes,
        "summary": {
            "power": len(power_nets), "ground": len(ground_nets),
            "constant_pins": len(constant_pins),
            "pulled_nets": len(pulls),
            "signal": len(signal_nets),
            "testable": len(signal_nets) - len(untestable),
            "untestable": len(untestable),
            "single_pin": len(single_pin_nets),
            "nc_pins": len(nc_pins),
        },
    }
