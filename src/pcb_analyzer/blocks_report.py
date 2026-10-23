"""Blok ayırma sonucunu okunur Markdown belgesine yazar (blok önizleme → "Blokları kaydet", çıktı klasöründe
``bloklar.md``). Model kullanılmaz; içerik yalnız kodun çıkardığı (ve kullanıcının onayladığı) bloklardır."""
from __future__ import annotations

import time
from pathlib import Path

from .blocks import KIND_LABELS, BlockResult, describe_edit
from .discrepancy import KIND_LABELS as DISC_LABELS
from .loading import LoadedBoard
from .netlist.classify import CATEGORY_LABELS, IC
from .payload import interface_context
from .text import natural_key

IFACE_TITLES = {"inputs": "Girişler", "outputs": "Çıkışlar", "control": "Kontrol", "unknown": "Yönü belirsiz"}


def _cell(value) -> str:
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\n", " ").strip() or "-"


def blocks_markdown(board: LoadedBoard, result: BlockResult, discrepancies: list | None = None,
                    edits: list[dict] | None = None, rails: list[dict] | None = None) -> str:
    nl = board.netlist
    rail_nets = {r["net"] for r in rails or []}
    discs = discrepancies or []
    lines = [f"# Blok ayırma: {nl.board.get('name') or nl.source_file}", "",
             f"Oluşturma: {time.strftime('%Y-%m-%d %H:%M')} · {len(result.blocks)} blok · "
             f"{sum(len(b.components) for b in result.blocks)} dizili parça · blok girdi bütçesi {result.budget} token",
             ""]
    if result.hubs:
        lines += [f"Merkez entegreler: {', '.join(result.hubs)}", ""]
    if edits:
        lines += ["Onaylanan düzenlemeler:", ""] + [f"- {describe_edit(e)}"
                                                     + (f" ({'yapay zekâ' if e.get('source') == 'model' else 'kullanıcı'})")
                                                     for e in edits] + [""]

    # Özet tablo
    lines += ["## Özet", "", "| Blok | Ad | Tür | Parça | Entegre | Tahmini token | Uyumsuzluk | Arayüz net'i |",
              "|---|---|---|---|---|---|---|---|"]
    for b in result.blocks:
        n_disc = sum(1 for d in discs if d.block_id == b.block_id)
        n_iface = sum(len(v) for v in b.interfaces.values())
        lines.append(f"| {b.block_id} | {_cell(b.name)} | {KIND_LABELS.get(b.kind, b.kind)} | {len(b.components)} | "
                     f"{len(b.ics)} | {b.est_tokens} | {n_disc or '-'} | {n_iface or '-'} |")
    lines.append("")

    for b in result.blocks:
        lines += [f"## {b.block_id} · {b.name}", "",
                  f"- Tür: {KIND_LABELS.get(b.kind, b.kind)}",
                  f"- Besleme: {', '.join(b.supply_rails) or '-'}",
                  f"- Ground: {', '.join(b.ground) or '-'}",
                  f"- Entegreler: {', '.join(b.ics) or '-'}",
                  f"- Tahmini girdi: {b.est_tokens} token"]
        if b.warnings:
            lines.append(f"- ⚠ {' '.join(b.warnings)}")
        lines += ["", "### Parçalar", "", "| Refdes | Sınıf | Tür | Değer | MPN | Açıklama | Datasheet |",
                  "|---|---|---|---|---|---|---|"]
        for r in sorted(b.components, key=lambda x: (board.category(x) != IC, natural_key(x))):
            c = nl.components[r]
            lines.append(f"| {r} | {CATEGORY_LABELS.get(board.category(r), board.category(r))} | {_cell(c.type)} | "
                         f"{_cell(c.value)} | {_cell(c.mpn)} | {_cell(c.description)} | "
                         f"{'var' if board.datasheet_for(r) else '-'} |")
        lines.append("")
        context = interface_context(board, b, rail_nets)
        outside = context.get("interface_pins", {})
        if any(b.interfaces.values()):
            lines += ["### Arayüz", "", "| Yön | Net | Diğer bloklar | Blok dışındaki pinler |", "|---|---|---|---|"]
            for kind, title in IFACE_TITLES.items():
                for it in b.interfaces.get(kind, []):
                    other = it.get("to_block") or it.get("from_block") or it.get("blocks") or []
                    if kind == "control" and it.get("from"):
                        title_k = f"{title} (sürücü: {', '.join(it['from'])})"
                    else:
                        title_k = title
                    lines.append(f"| {title_k} | {_cell(it['net'])} | {', '.join(other) or '-'} | "
                                 f"{_cell(', '.join(outside.get(it['net'], [])))} |")
            lines.append("")
        links = context.get("connector_links", [])
        if links:
            lines += ["### Konnektörden konnektöre hatlar", ""]
            for ln in links:
                via = f" ({', '.join(ln['via'])} üzerinden)" if ln.get("via") else ""
                lines.append(f"- {ln['from']} → {', '.join(ln['to'])}{via} · net {ln['net']}")
            lines.append("")
        found = [d for d in discs if d.block_id == b.block_id]
        if found:
            lines += ["### Uyumsuzluklar", ""]
            for d in found:
                lines.append(f"- **{d.id}** {d.refdes} – {DISC_LABELS.get(d.kind, d.kind)}: "
                             f"datasheet: {_cell(d.datasheet_claim)}; netlist: {_cell(d.netlist_evidence)}")
            lines.append("")
    if result.notes:
        lines += ["## Ayırma notları", ""] + [f"- {n}" for n in result.notes] + [""]
    return "\n".join(lines)


def write_blocks_markdown(path: Path, board: LoadedBoard, result: BlockResult, discrepancies=None, edits=None,
                          rails=None) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(blocks_markdown(board, result, discrepancies, edits, rails), encoding="utf-8")
    return path
