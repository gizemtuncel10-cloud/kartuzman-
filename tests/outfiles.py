"""Testlerde kart no önekli çıktı dosyalarını bulma (2026-12-27: <kart>_<model>_analiz.json …)."""
from __future__ import annotations

import json
from pathlib import Path


def model_json(folder, model_id: str) -> Path:
    """<kart>_<model adı>_analiz.json içinden meta.model.id'si verilen model olan dosya (yoksa var olmayan yol)."""
    folder = Path(folder)
    for p in sorted(folder.glob("*_analiz.json")):
        if p.name.endswith("_merged_analiz.json"):
            continue
        try:
            if (json.loads(p.read_text(encoding="utf-8")).get("meta") or {}).get("model", {}).get("id") == model_id:
                return p
        except (OSError, ValueError):
            continue
    return folder / f"__yok__{model_id}_analiz.json"


def named(folder, base: str) -> Path:
    """<kart>_<base> (ör. merged_analiz.json, scoring_log.md, test_plan.xlsx, design_control.pdf)."""
    folder = Path(folder)
    found = sorted(folder.glob(f"*_{base}"))
    return found[0] if found else folder / f"__yok___{base}"


def merged(folder) -> Path:
    return named(folder, "merged_analiz.json")
