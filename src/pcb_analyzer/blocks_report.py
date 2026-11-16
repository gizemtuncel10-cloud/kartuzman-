"""Blok ayırma sonucunu okunur Markdown dosyalarına yazar: blok başına bir dosya (``B03_<ad>.md``) ve özet
(``00_ozet.md``). Blok önizleme → "Blokları kaydet", analizde çıktı klasöründe ``bloklar/``. Model
kullanılmaz; içerik yalnız kodun çıkardığı (ve kullanıcının onayladığı) bloklardır."""
from __future__ import annotations

import re
import time
from pathlib import Path
from urllib.parse import quote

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


INDEX_MD = "00_ozet.md"
_BLOCK_FILE = re.compile(r"^B\d+(_.*)?\.md$")


def block_filename(block) -> str:
    """Blok dosyası adı: ``B03_TIA_olcum_kanali.md`` gibi (Windows'ta geçersiz karakter yok)."""
    slug = re.sub(r"[^\w]+", "_", block.name or "", flags=re.UNICODE).strip("_")[:40].rstrip("_")
    return f"{block.block_id}_{slug}.md" if slug else f"{block.block_id}.md"


def _title(board: LoadedBoard) -> str:
    nl = board.netlist
    return str(nl.board.get("name") or nl.source_file)


def index_markdown(board: LoadedBoard, result: BlockResult, discrepancies: list | None = None,
                   edits: list[dict] | None = None) -> str:
    """Özet dosyası: blok tablosu (blok dosyalarına bağlantılı), merkezler, düzenlemeler, ayırma notları."""
    discs = discrepancies or []
    lines = [f"# Blok ayırma: {_title(board)}", "",
             f"Oluşturma: {time.strftime('%Y-%m-%d %H:%M')} · {len(result.blocks)} blok · "
             f"{sum(len(b.components) for b in result.blocks)} dizili parça · blok girdi bütçesi {result.budget} token",
             "", "Her blok ayrı dosyadadır; tablodaki bağlantıdan açın.", ""]
    if result.hubs:
        lines += [f"Merkez entegreler: {', '.join(result.hubs)}", ""]
    if edits:
        lines += ["Onaylanan düzenlemeler:", ""] + [f"- {describe_edit(e)}"
                                                     + (f" ({'yapay zekâ' if e.get('source') == 'model' else 'kullanıcı'})")
                                                     for e in edits] + [""]
    lines += ["## Özet", "", "| Blok | Ad | Tür | Parça | Entegre | Tahmini token | Uyumsuzluk | Arayüz net'i |",
              "|---|---|---|---|---|---|---|---|"]
    for b in result.blocks:
        n_disc = sum(1 for d in discs if d.block_id == b.block_id)
        n_iface = sum(len(v) for v in b.interfaces.values())
        link = f"[{b.block_id}]({quote(block_filename(b))})"
        lines.append(f"| {link} | {_cell(b.name)} | {KIND_LABELS.get(b.kind, b.kind)} | {len(b.components)} | "
                     f"{len(b.ics)} | {b.est_tokens} | {n_disc or '-'} | {n_iface or '-'} |")
    lines.append("")
    if result.notes:
        lines += ["## Ayırma notları", ""] + [f"- {n}" for n in result.notes] + [""]
    return "\n".join(lines)


def block_markdown(board: LoadedBoard, block, discrepancies: list | None = None,
                   rail_nets: set[str] | None = None) -> str:
    """Tek bloğun dosyası: parçalar, raylar, arayüz + blok dışı pinler, konnektör hatları, uyumsuzluklar."""
    nl = board.netlist
    b = block
    lines = [f"# {b.block_id} · {b.name}", "",
             f"Kart: {_title(board)} · [Tüm bloklar]({INDEX_MD})", "",
             f"- Tür: {KIND_LABELS.get(b.kind, b.kind)}",
             f"- Besleme: {', '.join(b.supply_rails) or '-'}",
             f"- Ground: {', '.join(b.ground) or '-'}",
             f"- Entegreler: {', '.join(b.ics) or '-'}",
             f"- Parça sayısı: {len(b.components)}",
             f"- Tahmini girdi: {b.est_tokens} token"
             + (f" ({b.est_calls} çağrıda üretilir: {b.call_note})" if b.est_calls > 1 else "")]
    if b.warnings:
        lines.append(f"- ⚠ {' '.join(b.warnings)}")
    lines += ["", "## Parçalar", "", "| Refdes | Sınıf | Tür | Değer | MPN | Açıklama | Datasheet |",
              "|---|---|---|---|---|---|---|"]
    for r in sorted(b.components, key=lambda x: (board.category(x) != IC, natural_key(x))):
        c = nl.components[r]
        lines.append(f"| {r} | {CATEGORY_LABELS.get(board.category(r), board.category(r))} | {_cell(c.type)} | "
                     f"{_cell(c.value)} | {_cell(c.mpn)} | {_cell(c.description)} | "
                     f"{'var' if board.datasheet_for(r) else '-'} |")
    lines.append("")
    context = interface_context(board, b, rail_nets or set())
    outside = context.get("interface_pins", {})
    if any(b.interfaces.values()):
        lines += ["## Arayüz", "", "| Yön | Net | Diğer bloklar | Blok dışındaki pinler |", "|---|---|---|---|"]
        for kind, title in IFACE_TITLES.items():
            for it in b.interfaces.get(kind, []):
                other = it.get("to_block") or it.get("from_block") or it.get("blocks") or []
                title_k = f"{title} (sürücü: {', '.join(it['from'])})" if kind == "control" and it.get("from") else title
                lines.append(f"| {title_k} | {_cell(it['net'])} | {', '.join(other) or '-'} | "
                             f"{_cell(', '.join(outside.get(it['net'], [])))} |")
        lines.append("")
    paths = context.get("interface_paths", {})
    if paths:
        lines += ["## Seri parçalar üzerinden karşı uçlar", "",
                  "Arayüz net'i blok dışındaki seri direnç/bobin/ferrit/0 Ω üzerinden nereye gidiyor "
                  "(direnç yolu bitirir; seri ya da çekme direnci olabilir).", ""]
        for net, found in paths.items():
            for path in found:
                lines.append(f"- {_cell(net)} {_cell(path)}")
        lines.append("")
    links = context.get("connector_links", [])
    if links:
        lines += ["## Konnektörden konnektöre hatlar", ""]
        for ln in links:
            via = f" ({', '.join(ln['via'])} üzerinden)" if ln.get("via") else ""
            lines.append(f"- {ln['from']} → {', '.join(ln['to'])}{via} · net {ln['net']}")
        lines.append("")
    found = [d for d in discrepancies or [] if d.block_id == b.block_id]
    if found:
        lines += ["## Uyumsuzluklar", ""]
        for d in found:
            lines.append(f"- **{d.id}** {d.refdes} – {DISC_LABELS.get(d.kind, d.kind)}: "
                         f"datasheet: {_cell(d.datasheet_claim)}; netlist: {_cell(d.netlist_evidence)}")
        lines.append("")
    return "\n".join(lines)


def blocks_markdown_files(board: LoadedBoard, result: BlockResult, discrepancies: list | None = None,
                          edits: list[dict] | None = None, rails: list[dict] | None = None) -> dict[str, str]:
    """Dosya adı -> Markdown: ``00_ozet.md`` ve her blok için bir dosya."""
    rail_nets = {r["net"] for r in rails or []}
    files = {INDEX_MD: index_markdown(board, result, discrepancies, edits)}
    for b in result.blocks:
        files[block_filename(b)] = block_markdown(board, b, discrepancies, rail_nets)
    return files


def write_blocks_markdown(folder: Path, board: LoadedBoard, result: BlockResult, discrepancies=None, edits=None,
                          rails=None) -> list[Path]:
    """Blokları ``folder`` içine blok başına bir .md olarak yazar. Klasördeki eski blok dosyaları (önceki
    ayırmadan kalan ``B..md``) silinir; başka dosyalara dokunulmaz."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.iterdir():
        if old.is_file() and (old.name == INDEX_MD or _BLOCK_FILE.match(old.name)):
            old.unlink()
    paths = []
    for name, text in blocks_markdown_files(board, result, discrepancies, edits, rails).items():
        path = folder / name
        path.write_text(text, encoding="utf-8")
        paths.append(path)
    return paths
