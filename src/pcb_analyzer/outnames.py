"""Çıktı dosya adları (kullanıcı isteği, 2026-12-27): kart no (netlist'teki kart adı) başta.

- model JSON'u: ``<kart>_<API model adı>_analiz.json`` (model adı boşsa görünen ad, o da yoksa model kimliği;
  iki model aynı API model adını kullanıyorsa ayırt etmek için sonuna model kimliği eklenir)
- birleştirilmiş: ``<kart>_merged_analiz.json``
- diğerleri: ``<kart>_scoring_log.md/.json``, ``<kart>_test_plan.xlsx/.csv``, ``<kart>_schematic_analysis.pdf``,
  ``<kart>_design_control.json/.md/.xlsx/.pdf``
"""
from __future__ import annotations

import re

_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f\s]+')


def safe(text: str | None) -> str:
    return _BAD.sub("_", (text or "").strip()).strip("._") or ""


def board_tag(name: str | None = None, netlist_file: str | None = None) -> str:
    """Kart no: netlist'teki kart adı; yoksa netlist dosya adı (netlist_ öneki ve uzantısı atılır); o da yoksa 'kart'."""
    tag = safe(name)
    if not tag and netlist_file:
        stem = re.split(r"[\\/]", netlist_file)[-1].rsplit(".", 1)[0]
        tag = safe(re.sub(r"^netlist_", "", stem, flags=re.I))
    return tag or "kart"


def doc_tag(doc: dict | None) -> str:
    meta = (doc or {}).get("meta") or {}
    return board_tag(meta.get("board_name"), meta.get("netlist_file"))


def loaded_tag(board) -> str:
    """``LoadedBoard`` için kart no."""
    nl = getattr(board, "netlist", None)
    return board_tag(((getattr(nl, "board", None) or {}).get("name")), getattr(nl, "source_file", None))


def model_label(model, all_models=()) -> str:
    """Dosya adındaki model adı: API model adı (yoksa görünen ad / kimlik); çakışırsa kimlik eklenir."""
    def label(m):
        return safe(getattr(m, "model_name", "")) or safe(getattr(m, "display_name", "")) or m.model_id
    own = label(model)
    if sum(1 for m in all_models if label(m) == own) > 1:
        own = f"{own}-{model.model_id}"
    return own


def analysis_name(tag: str, model_label_: str) -> str:
    return f"{tag}_{model_label_}_analiz.json"


def merged_name(tag: str) -> str:
    return f"{tag}_merged_analiz.json"


def prefixed(tag: str, name: str) -> str:
    return f"{tag}_{name}"
