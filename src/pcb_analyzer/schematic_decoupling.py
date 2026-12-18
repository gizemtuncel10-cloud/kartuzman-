"""Besleme kondansatörlerinin hangi entegreye ait olduğu, şematikte yakınlıktan (kullanıcı kararı, 2026-12-18).

Bir rayla ground (ya da iki ray) arasındaki bütün kondansatörler elektriksel olarak paraleldir; netlist hangisinin
hangi entegrenin yanında olduğunu söylemez ("VCC–GND arasına 100 µF" diyen datasheet'te kartta 15 kondansatör
olabilir). Tasarımcı dekuplaj kondansatörünü entegrenin sembolünün yanına çizdiği için şematik PDF'te entegrenin
refdes'i ile kondansatörün refdes'i arasındaki uzaklık ölçülür. Değerler ve bağlantılar analiz dosyasından gelir.

Şematikte refdes yalnız netlist komşusunun da yakınında göründüğü yerde kabul edilir (``verified_schematic_hits``).
Sonuç bir ipucudur, kesin değildir: modele uzaklık ve "en yakın entegre" ile birlikte verilir.
"""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path

NEAR_PT = 300.0           # şematik sayfasında bu uzaklıktaki kondansatörler entegrenin yanında sayılır (~10,6 cm)
MAX_PER_RAIL = 12
PT_MM = 25.4 / 72


def rail_capacitors(view) -> dict[str, list[str]]:
    """Ray → o rayla başka bir ray (ground ya da ikinci besleme) arasındaki dizili kondansatörler."""
    out: dict[str, list[str]] = defaultdict(list)
    for r in view.sorted(view.pop):
        if view.kind(r) != "capacitor":
            continue
        nets = {n for _p, n in view.pins_of(r) if n}
        if len(nets) != 2 or not all(view.is_rail(n) for n in nets):
            continue
        for n in nets:
            if view.rail_type(n) in ("positive_supply", "negative_supply"):
                out[n].append(r)
    return dict(out)


def rail_capacitor_summary(view, caps: list[str]) -> str:
    """"100 µF ×2, 100 nF ×10 (12 kondansatör)" — değeri okunamayan "değer?" olarak sayılır."""
    count: dict[str, int] = defaultdict(int)
    for c in caps:
        count[view.value_short(c) or view.value_text(c) or "değer?"] += 1
    parts = [f"{v} ×{k}" if k > 1 else v for v, k in sorted(count.items(), key=lambda x: -x[1])]
    return ", ".join(parts) + f" ({len(caps)} kondansatör, hepsi paralel)"


def _centers(loc, r: str) -> list[tuple[int, float, float]]:
    hits, _counts, _filtered = loc.verified_schematic_hits(r)
    out = []
    for h in hits:
        l, b, rr, t = h.bbox()
        out.append((h.page, (l + rr) / 2, (b + t) / 2))
    return out


def _dist(a: list, b: list) -> tuple[float, int] | None:
    best = None
    for pa, xa, ya in a:
        for pb, xb, yb in b:
            if pa == pb:
                d = ((xa - xb) ** 2 + (ya - yb) ** 2) ** 0.5
                if best is None or d < best[0]:
                    best = (d, pa)
    return best


def decoupling_map(view, schematic: str | Path | None) -> tuple[dict[str, dict[str, list[str]]], list[str]]:
    """{entegre: {ray: ["C481 (100 µF) · şematikte 9 mm, s.3", …]}} ve notlar. Şematik yoksa boş."""
    notes: list[str] = []
    path = Path(schematic) if schematic else None
    if path is None or not path.is_file():
        return {}, notes
    from . import pdf_report as pr
    loc = pr._Locator(view, pr.PdfFolder(None), path)
    try:
        if loc.schematic() is None:
            notes.append(f"Şematik PDF ({path.name}) açılamadı: dekuplaj kondansatörleri şematikten eşleştirilmedi.")
            return {}, notes
        caps_by_rail = rail_capacitors(view)
        ics: dict[str, set[str]] = defaultdict(set)          # ray → o raydan beslenen entegre/ayrık parçalar
        for r in view.pop:
            if view.cat(r) in ("passive", "connector", "test_point"):
                continue
            for _p, n in view.pins_of(r):
                if n in caps_by_rail:
                    ics[n].add(r)
        centers: dict[str, list] = {}

        def at(r: str) -> list:
            if r not in centers:
                centers[r] = _centers(loc, r)
            return centers[r]

        out: dict[str, dict[str, list[str]]] = defaultdict(dict)
        unseen: set[str] = set()
        for rail, caps in caps_by_rail.items():
            users = view.sorted(ics.get(rail, ()))
            if not users:
                continue
            dist: dict[tuple[str, str], tuple[float, int]] = {}
            for c in caps:
                if not at(c):
                    unseen.add(c)
                    continue
                for u in users:
                    d = _dist(at(u), at(c))
                    if d is not None:
                        dist[(u, c)] = d
            nearest = {}
            for c in caps:
                ds = [(dist[(u, c)][0], u) for u in users if (u, c) in dist]
                if ds:
                    nearest[c] = min(ds)[1]
            for u in users:
                if not at(u):
                    continue
                near = sorted((dist[(u, c)], c) for c in caps if (u, c) in dist and dist[(u, c)][0] <= NEAR_PT)
                lines = []
                for (d, page), c in near[:MAX_PER_RAIL]:
                    val = view.value_short(c) or view.value_text(c) or "değer?"
                    line = f"{c} ({val}) · şematikte {d * PT_MM:.0f} mm, s.{page + 1}"
                    if nearest.get(c) not in (None, u):
                        line += f" · şematikte en yakın entegre {nearest[c]}"
                    lines.append(line)
                if len(near) > MAX_PER_RAIL:
                    lines.append(f"+{len(near) - MAX_PER_RAIL}")
                out[u][rail] = lines or [f"şematikte {u} yakınında bu raya bağlı kondansatör görünmedi"]
        if unseen:
            notes.append(f"Şematikte bulunamayan besleme kondansatörü {len(unseen)}: "
                         + ", ".join(view.sorted(unseen)[:15]) + (" …" if len(unseen) > 15 else ""))
        notes.insert(0, f"Dekuplaj: besleme pinlerindeki kondansatörler şematikte ({path.name}) entegreye uzaklıkla "
                        f"eşleştirildi ({sum(len(v) for v in out.values())} entegre–ray).")
        return dict(out), notes
    finally:
        loc.close()
