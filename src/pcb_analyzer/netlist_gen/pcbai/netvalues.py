"""Sayısal elektriksel künye: net gerilimi, akım, güç (devre analizi Faz 9).

``simulate.py`` DC çalışma noktasını zaten çözüyordu ama sayılar YALNIZ
``simulation`` bölümünde kalıyordu: kart JSON'unda bir netin kaydına bakan
okuyucu (arayüz, sohbet, teknisyen) o netin kaç volt olduğunu göremiyordu.
Bu modül iki iş yapar:

1. **Sonuçları yerine taşır** — her net için gerilim + kaynağı tek yerde
   toplanır; ``jsonbuild`` bunu ``nets[].voltage``, ``components[].pins[].voltage``
   ve ``components[].operating_point`` alanlarına yazar.
2. **Simülasyonun vermediği sayıları hesaplar**:
   * net başına akım dengesi — netten pasif elemanlara AKAN (``i_out_ma``) ve
     nete GELEN (``i_in_ma``) akım, katkı veren elemanlarıyla;
   * rail başına statik yük akımı/gücü (yalnız pasif yollar: pull-up'lar,
     bölücüler, LED kolları — entegre tüketimi ``electrical.rail_budget``ta);
   * kartın toplam statik güç harcaması;
   * direnç güç harcaması ↔ **kılıf güç sınırı** (0402 = 63 mW…) karşılaştırması
     → aşan/sınırdaki dirençler uyarı olur.

İlke değişmedi: **veri yoksa sayı üretilmez.** Gerilimi çözülemeyen net,
değeri bilinmeyen direnç, kılıfı yazılmamış parça sessizce atlanır.

Çıktı: ``board.analysis["net_values"]`` → board JSON ``net_values`` bölümü.
"""
from __future__ import annotations

import re

from .model import Board

# Kılıf (imperial) → üretici veri sayfalarının tipik güç sınırı (mW).
# Muhafazakâr/standart değerler; özel serilerde daha yüksek olabilir → bu
# yüzden aşım "riski" olarak yazılır, kesin hüküm verilmez.
_PKG_POWER_MW = {
    "0201": 50.0, "0402": 63.0, "0603": 100.0, "0805": 125.0,
    "1206": 250.0, "1210": 500.0, "2010": 750.0, "2512": 1000.0,
}
_PKG_PAT = re.compile(r"(?<!\d)(0201|0402|0603|0805|1206|1210|2010|2512)(?!\d)")
# kılıf sınırının bu oranını aşan direnç "sınırda" sayılır
_TIGHT = 0.7


def _round(x: float | None) -> float | None:
    return None if x is None else float(f"{x:.4g}")


def package_power_mw(footprint: str | None) -> tuple[float | None, str | None]:
    """Kılıf adından güç sınırı (mW) ve tanınan kılıf kodu."""
    if not footprint:
        return None, None
    m = _PKG_PAT.search(str(footprint))
    if not m:
        return None, None
    return _PKG_POWER_MW[m.group(1)], m.group(1)


def _flow(flows: dict, net: str) -> dict:
    return flows.setdefault(net, {"in": 0.0, "out": 0.0, "unbounded": 0.0,
                                  "loads": []})


def element_power_mw(op: dict) -> float | None:
    """Elemanın harcadığı güç (mW): kayıtta yoksa düşüm × akımdan hesaplanır.

    ``simulate`` dirençlerde ``p_mw`` yazar ama diyot/LED'de yazmaz; oysa
    ledin harcadığı güç (Va−Vk)·I ile bilinir.
    """
    if op.get("p_mw") is not None:
        return float(op["p_mw"])
    volts = op.get("v") or []
    i_ma = op.get("i_ma")
    if not i_ma or len(volts) != 2 or volts[0] is None or volts[1] is None:
        return None
    return abs(float(volts[0]) - float(volts[1])) * abs(float(i_ma))


def _is_unbounded(op: dict) -> bool:
    """Akımı MODEL ÜST SINIRI olan eleman (seri akım sınırlama direnci yok).

    ``simulate`` böyle diyot/LED kollarını nota yazar: sabit düşüm modeli
    orada gerçek akımı değil üst sınırı verir. Bu sayıyı rail yüküne toplamak
    rail’i olduğundan çok daha yüklü gösterirdi → ayrı tutulur.
    """
    return "sınırlama direnci görünmüyor" in str(op.get("note") or "")


def _element_flows(sim: dict) -> dict[str, dict]:
    """Çalışma noktası çözümünden net başına akım dengesi.

    İki uçlu her elemanda akım YÜKSEK gerilimli uçtan DÜŞÜK olana akar:
    yüksek uç için ``out``, düşük uç için ``in``. Yönü belirsiz (bir ucunun
    gerilimi bilinmeyen) eleman hesaba katılmaz.
    """
    flows: dict[str, dict] = {}
    for op in sim.get("component_op") or []:
        i_ma = op.get("i_ma")
        nets = op.get("nets") or []
        volts = op.get("v") or []
        if not i_ma or len(nets) != 2 or len(volts) != 2:
            continue
        if volts[0] is None or volts[1] is None or nets[0] == nets[1]:
            continue
        i_ma = abs(float(i_ma))
        if i_ma <= 0:
            continue
        hi, lo = ((nets[0], nets[1]) if volts[0] >= volts[1]
                  else (nets[1], nets[0]))
        unbounded = _is_unbounded(op)
        if unbounded:
            _flow(flows, hi)["unbounded"] += i_ma
            _flow(flows, lo)["unbounded"] += i_ma
        else:
            _flow(flows, hi)["out"] += i_ma
            _flow(flows, lo)["in"] += i_ma
        entry = {"refdes": op.get("refdes"), "type": op.get("type"),
                 "i_ma": _round(i_ma), "p_mw": _round(element_power_mw(op))}
        if unbounded:
            entry["note"] = ("akım model üst sınırıdır (seri sınırlama direnci "
                             "yok) — rail toplamına katılmadı")
        _flow(flows, hi)["loads"].append({**entry, "to": lo})
        _flow(flows, lo)["loads"].append({**entry, "from": hi})
    return flows


_MAX_LOADS = 12          # net başına listelenen katkı sayısı (JSON şişmesin)


def _guc_yolu_elemanlari(board: Board) -> set[str]:
    """Güç ağacında ray→ray yolundaki seri elemanlar (diyot, ferrit, dahili
    regülatör): içlerinden geçen akım aşağı rayın TÜM yüküdür, "pasif yol"
    (pull-up, bölücü, LED kolu) değildir — ray pasif yüküne katılmaz."""
    pt = board.analysis.get("power_tree") or {}
    return {e.get("via") for e in pt.get("edges") or []
            if isinstance(e, dict) and e.get("kind") in ("diode", "filter", "internal")}


def pasif_ray_akimlari(board: Board, sim: dict | None = None) -> dict[str, float]:
    """{güç rayı: statik pasif yük (mA)} — çalışma noktasından, güç yolu
    elemanları hariç. ``electrical`` (ray bütçesi) ve ``net_values.rails``
    aynı sayıyı kullanır."""
    if sim is None:
        sim = board.analysis.get("simulation") or {}
    haric = _guc_yolu_elemanlari(board)
    ops = [op for op in sim.get("component_op") or [] if op.get("refdes") not in haric]
    out: dict[str, float] = {}
    for name, fl in _element_flows({"component_op": ops}).items():
        net = board.net(name)
        if net is not None and net.net_class == "power" and fl["out"]:
            out[name] = fl["out"]
    return out


def _dissipation(board: Board, sim: dict, add) -> list[dict]:
    """Direnç güç harcamasını kılıf sınırıyla karşılaştırır.

    Yalnız SONUCU olan kayıtlar döner: aşım ya da sınırda olanlar. Kılıfı
    tanınmayan ya da gücü hesaplanamayan direnç atlanır (uydurma sınır yok).
    """
    out: list[dict] = []
    for op in sim.get("component_op") or []:
        if op.get("type") != "R" or op.get("p_mw") is None:
            continue
        comp = board.component(op.get("refdes") or "")
        if comp is None:
            continue
        rating, pkg = package_power_mw(comp.footprint)
        if rating is None:
            continue
        p_mw = float(op["p_mw"])
        util = p_mw / rating
        if util <= _TIGHT:
            continue
        status = "AŞIM" if p_mw > rating else "sınırda"
        entry = {"refdes": comp.refdes, "value": comp.value,
                 "package": pkg, "p_mw": _round(p_mw),
                 "rating_mw": rating, "utilization": _round(util),
                 "status": status, "nets": op.get("nets") or []}
        out.append(entry)
        if status == "AŞIM":
            add("warn", "resistor-overdissipation",
                f"{comp.refdes} ({comp.value or '?'}) {p_mw:.4g} mW harcıyor, "
                f"{pkg} kılıfının sınırı {rating:g} mW — güç aşımı riski",
                refdes=comp.refdes, p_mw=_round(p_mw), rating_mw=rating)
        else:
            add("info", "resistor-tight-dissipation",
                f"{comp.refdes} ({comp.value or '?'}) {pkg} kılıf gücünün "
                f"%{util * 100:.0f}'ini kullanıyor ({p_mw:.4g}/{rating:g} mW)",
                refdes=comp.refdes, p_mw=_round(p_mw), rating_mw=rating)
    out.sort(key=lambda e: -(e["utilization"] or 0))
    return out


def annotate_net_values(board: Board) -> dict:
    """Sayısal sonuçları net/parça düzeyinde toplar; ``net_values``e yazar.

    ``simulate.run_simulation`` ÖNCE çalışmış olmalıdır (gerilimler oradan
    gelir); çalışmamışsa bölüm boş üretilir — uydurma yapılmaz.
    """
    sim = board.analysis.get("simulation") or {}
    checks: list[dict] = []

    def add(severity: str, check_id: str, message: str, **refs) -> None:
        checks.append({"id": check_id, "severity": severity,
                       "message": message, "refs": refs})

    volts: dict[str, float] = {}
    sources: dict[str, str] = {}
    for e in sim.get("net_voltages") or []:
        net = e.get("net")
        if net is None or e.get("voltage") is None:
            continue
        volts[net] = float(e["voltage"])
        sources[net] = e.get("source") or "düğüm-analizi"

    flows = _element_flows(sim)

    by_net: dict[str, dict] = {}
    for name in sorted(set(volts) | set(flows)):
        if name not in board.nets:
            continue
        net = board.net(name)
        entry: dict = {"class": net.net_class if net else None}
        if name in volts:
            entry["voltage"] = _round(volts[name])
            entry["source"] = sources.get(name)
        fl = flows.get(name)
        if fl:
            if fl["out"]:
                entry["i_out_ma"] = _round(fl["out"])
            if fl["in"]:
                entry["i_in_ma"] = _round(fl["in"])
            if fl["unbounded"]:
                entry["i_unbounded_ma"] = _round(fl["unbounded"])
                entry["note"] = ("bu netteki bir kolun akımı model üst sınırı "
                                 "(seri sınırlama direnci yok) — toplamdan "
                                 "ayrı tutuldu")
            if name in volts and fl["out"]:
                entry["p_out_mw"] = _round(abs(volts[name]) * fl["out"])
            loads = sorted(fl["loads"], key=lambda l: -(l["i_ma"] or 0))
            entry["load_count"] = len(loads)
            entry["loads"] = loads[:_MAX_LOADS]
            if len(loads) > _MAX_LOADS:
                entry["loads_truncated"] = len(loads) - _MAX_LOADS
        by_net[name] = entry

    # --- ray başına statik (pasif) yük — güç yolu seri elemanları hariç ---
    rails = []
    haric = _guc_yolu_elemanlari(board)
    for name, i_ma in sorted(pasif_ray_akimlari(board, sim).items()):
        e = by_net.get(name) or {}
        v = e.get("voltage")
        rails.append({
            "net": name, "voltage": v,
            "i_static_ma": _round(i_ma),
            "p_static_mw": _round(abs(v) * i_ma) if v is not None else None,
            "elements": e.get("load_count", 0) - sum(
                1 for l in e.get("loads") or [] if l.get("refdes") in haric),
            "note": ("yalnız PASİF yollar (pull-up, bölücü, LED kolu) — "
                     "entegre tüketimi electrical.rail_budget bölümünde"),
        })
    rails.sort(key=lambda r: -(r["i_static_ma"] or 0))

    dissipation = _dissipation(board, sim, add)

    # akımı MODEL ÜST SINIRI olan kollar: ray toplamına katılmadı, ama
    # görünmez de kalmamalı (seri sınırlama direnci yok = tasarım işareti)
    unbounded = [{"refdes": op.get("refdes"), "type": op.get("type"),
                  "nets": op.get("nets") or [], "i_ma": _round(op.get("i_ma")),
                  "note": op.get("note")}
                 for op in (sim.get("component_op") or []) if _is_unbounded(op)]

    # kartın statik güç harcaması: akımı model üst sınırı olan kollar
    # (sınırlama direnci olmayan LED) toplama katılmaz — sayıyı şişirirdi
    powers = [element_power_mw(op) for op in (sim.get("component_op") or [])
              if not _is_unbounded(op)]
    powers = [p for p in powers if p is not None]
    total_p = sum(powers)
    result = {
        "method": ("gerilimler DC düğüm analizinden (simulation); akım/güç "
                   "iki uçlu elemanların çalışma noktasından toplandı"),
        "by_net": by_net,
        "rails": rails,
        "dissipation": dissipation,
        "unbounded_branches": unbounded,
        "checks": checks,
        "totals": {
            "static_power_mw": _round(total_p) if powers else None,
            "nets_with_voltage": len(volts),
            "nets_with_current": sum(1 for e in by_net.values()
                                     if e.get("i_out_ma") or e.get("i_in_ma")),
            "nets_total": len(board.nets),
        },
        "counts": {"warn": sum(1 for c in checks if c["severity"] == "warn"),
                   "info": sum(1 for c in checks if c["severity"] == "info")},
    }
    board.analysis["net_values"] = result
    return result


def net_voltage_map(board: Board) -> dict[str, float]:
    """Net → gerilim (V) — JSON üretimi ve sorgular için tek kaynak."""
    nv = (board.analysis.get("net_values") or {}).get("by_net") or {}
    return {n: e["voltage"] for n, e in nv.items()
            if isinstance(e, dict) and e.get("voltage") is not None}


def component_op_map(board: Board) -> dict[str, dict]:
    """Refdes → çalışma noktası (gerilim/düşüm/akım/güç), JSON'a gömmek için."""
    sim = board.analysis.get("simulation") or {}
    out: dict[str, dict] = {}
    for op in sim.get("component_op") or []:
        refdes = op.get("refdes")
        if not refdes:
            continue
        entry = {k: v for k, v in op.items()
                 if k in ("v", "v_drop", "v_dc", "i_ma", "p_mw", "state",
                          "vf", "note") and v is not None}
        if entry and entry.get("p_mw") is None:
            # diyot/LED'de simulate güç yazmaz — düşüm × akımdan tamamlanır
            p_mw = element_power_mw(op)
            if p_mw is not None:
                entry["p_mw"] = _round(p_mw)
        if entry:
            out[refdes] = entry
    for d in (board.analysis.get("net_values") or {}).get("dissipation") or []:
        if d["refdes"] in out:
            out[d["refdes"]].update({"rating_mw": d["rating_mw"],
                                     "power_utilization": d["utilization"],
                                     "power_status": d["status"]})
    return out


def summarize(result: dict | None) -> str:
    """Sayısal sonuçları kısa metne çevirir (rapor/sohbet için)."""
    if not result:
        return "Sayısal devre analizi yok."
    t = result.get("totals") or {}
    lines = [f"Gerilimi hesaplanan net: {t.get('nets_with_voltage', 0)}"
             f"/{t.get('nets_total', 0)}"
             + (f" · statik güç ≈ {t['static_power_mw']:g} mW"
                if t.get("static_power_mw") else "")]
    for rail in (result.get("rails") or [])[:10]:
        seg = f"  {rail['net']}"
        if rail.get("voltage") is not None:
            seg += f" ({rail['voltage']:g} V)"
        seg += f": pasif yük {rail['i_static_ma']:g} mA"
        if rail.get("p_static_mw"):
            seg += f" ≈ {rail['p_static_mw']:g} mW"
        lines.append(seg)
    checks = result.get("checks") or []
    if checks:
        lines.append(f"Güç harcaması bulguları ({len(checks)}):")
        for c in checks[:10]:
            lines.append(f"  · [{c['severity']}] {c['message']}")
    return "\n".join(lines)
