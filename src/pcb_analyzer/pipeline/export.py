"""Çıktıları dışa aktarma ve blok bazında bölme (SPEC 8 kuralları, 9.6).

Büyük kartlarda arıza analizi aracı yalnız ilgili bloğu yüklesin diye ``merged_best.json``
blok başına dosyalara bölünebilir: ``blocks/B03.json`` = blok + o bloğun parçaları,
uyumsuzlukları, test bilgisi ve ilgili belirsizlikler; ``blocks/index.json`` = genel bilgiler.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

OUTPUT_FILES = ["model1.json", "model2.json", "model3.json", "merged_best.json",
                "scoring_log.md", "scoring_log.json", "test_plan.xlsx", "test_plan.csv",
                "design_control.json", "design_control.md", "design_control.xlsx",
                "design_control.pdf",   # 7. ekran (2026-12-22'den beri bu adla)
                "schematic_analysis.pdf",   # şematik analiz PDF raporu (2026-12-24)
                "tasarim_kontrolu.json", "tasarim_kontrolu.md", "tasarim_kontrolu.xlsx",
                "tasarim_kontrolu.pdf"]   # eski adla yazılmış sonuçlar da dışa aktarılsın
# Kart no önekli adlar (kullanıcı isteği, 2026-12-27): <kart>_<model>_analiz.json, <kart>_merged_analiz.json,
# <kart>_scoring_log.*, <kart>_test_plan.*, <kart>_design_control.*, <kart>_schematic_analysis.pdf
OUTPUT_PATTERNS = ["*_analiz.json", "*_scoring_log.md", "*_scoring_log.json", "*_test_plan.xlsx", "*_test_plan.csv",
                   "*_design_control.json", "*_design_control.md", "*_design_control.xlsx", "*_design_control.pdf",
                   "*_schematic_analysis.pdf"]
OUTPUT_DIRS = ["bloklar"]          # blok başına Markdown


def merged_file(folder: Path) -> Path | None:
    """Klasördeki birleştirilmiş analiz dosyası (yeni ad, yoksa eski merged_best.json)."""
    folder = Path(folder)
    found = sorted(folder.glob("*_merged_analiz.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if found:
        return found[0]
    old = folder / "merged_best.json"
    return old if old.exists() else None


def split_by_block(doc: dict) -> dict[str, dict]:
    """Belgeyi blok başına parçalara ayırır. Dönüş: dosya adı -> içerik."""
    out: dict[str, dict] = {}
    tk = doc["test_knowledge"]
    rail_nets = {r["net"] for r in doc["verified_rails"]}
    for block in doc["blocks"]:
        bid = block["block_id"]
        refs = set(block["components"])
        comps = [c for c in doc["components"] if c["block_id"] == bid]
        nets = {p["net"] for c in comps for p in c["pins"] if p["net"] and p["net"] not in rail_nets}
        # DNP etkisi blok kimliği taşımaz: bu bloğun sinyal net'lerine dokunan DNP parçalarınınki alınır
        # (raylar her bloğa dokunduğu için sayılmaz).
        dnp_refs = {c["refdes"] for c in doc["components"]
                    if not c["populated"] and any(p["net"] in nets for p in c["pins"])}

        def mine(item):
            return item.get("block_id") == bid

        out[f"{bid}.json"] = {
            "schema_version": doc["schema_version"],
            "board_name": doc["meta"].get("board_name"),
            "netlist_hash": doc["meta"].get("netlist_hash"),
            "block": block,
            "components": comps,
            "discrepancies": [d for d in doc["discrepancies"] if d.get("block_id") == bid],
            "verified_rails": [r for r in doc["verified_rails"]
                               if r["net"] in block["supply_rails"] or r["net"] in block["ground"]],
            "test_knowledge": {
                "power_tree": [p for p in tk["power_tree"]
                               if bid in p.get("feeds_blocks", []) or p.get("source") in refs],
                "test_points": [t for t in tk["test_points"] if mine(t)],
                "inaccessible_critical_nets": [t for t in tk["inaccessible_critical_nets"] if mine(t)],
                "expected_measurements": [t for t in tk["expected_measurements"] if mine(t)],
                "fault_hints": [t for t in tk["fault_hints"] if mine(t)],
                "dnp_impact": [d for d in tk["dnp_impact"] if d["refdes"] in dnp_refs],
                "power_tree_code": [p for p in tk.get("power_tree_code", [])
                                    if bid in p.get("feeds_blocks", []) or p.get("source") in refs],
                "dc_operating_points": [d for d in tk.get("dc_operating_points", []) if bid in d.get("block_ids", [])],
                "test_access": {
                    "block": next((b for b in tk.get("test_access", {}).get("blocks", []) if b["block_id"] == bid), None),
                    "nets": [n for n in tk.get("test_access", {}).get("nets", []) if bid in n.get("blocks", [])]},
                "test_plan": [t for t in tk.get("test_plan", []) if mine(t)],
            },
            "uncertainties": [u for u in doc["uncertainties"] if bid in u["refs"] or refs & set(u["refs"])],
        }
    out["index.json"] = {
        "schema_version": doc["schema_version"],
        "meta": doc["meta"],
        "board_summary": doc["board_summary"],
        "verified_rails": doc["verified_rails"],
        "blocks": [{k: b.get(k) for k in ("block_id", "name", "function", "kind", "supply_rails", "ground",
                                          "interfaces", "source_model", "block_score", "status")}
                   for b in doc["blocks"]],
        "files": sorted(k for k in out if k != "index.json"),
    }
    return out


def write_split(doc: dict, folder: Path) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, content in split_by_block(doc).items():
        path = folder / name
        path.write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")
        paths.append(path)
    return paths


def export_outputs(src: Path, dst: Path, split: bool = False) -> list[Path]:
    """Çıktı dosyalarını hedef klasöre kopyalar. ``.pcb_run`` (ham cevaplar) kopyalanmaz."""
    src, dst = Path(src), Path(dst)
    if src.resolve() == dst.resolve():
        raise ValueError("Hedef klasör çıktı klasörüyle aynı.")
    dst.mkdir(parents=True, exist_ok=True)
    copied = []
    names = [n for n in OUTPUT_FILES if (src / n).exists()]
    for pattern in OUTPUT_PATTERNS:
        names += sorted(p.name for p in src.glob(pattern) if p.is_file() and p.name not in names)
    for name in names:
        shutil.copy2(src / name, dst / name)
        copied.append(dst / name)
    for name in OUTPUT_DIRS:
        if (src / name).is_dir():
            shutil.copytree(src / name, dst / name, dirs_exist_ok=True)
            copied += [p for p in (dst / name).rglob("*") if p.is_file()]
    merged = merged_file(src) if split else None
    if merged is not None:
        doc = json.loads(merged.read_text(encoding="utf-8"))
        copied += write_split(doc, dst / "merged_blocks")
    return copied


def clear_run_cache(out_dir: Path) -> int:
    """``.pcb_run`` klasörünü siler (ilerleme kaydı ve ham model cevapları). Silinen dosya sayısını döndürür."""
    run_dir = Path(out_dir) / ".pcb_run"
    if not run_dir.exists():
        return 0
    count = sum(1 for p in run_dir.rglob("*") if p.is_file())
    shutil.rmtree(run_dir)
    return count
