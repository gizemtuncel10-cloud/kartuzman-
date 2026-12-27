"""Kaynak dosyalardan netlist.json üretimi (kullanıcı isteği, 2026-12-27).

``pcbai/`` alt paketi schematic-ai uygulamasından AYNEN alınmıştır (kullanıcı izniyle): ODB++, BOM, KiCad, Altium,
Mentor, EDIF, PADS… okuyucuları ve netlist'teki tür / değer / net sınıfı / pin tipi alanlarını belirleyen analiz
zinciri. Çıktı schematic-ai'nin ``netlist_<kart>.json`` dosyasıyla aynıdır. LLM / datasheet zenginleştirmesi
çalıştırılmaz: netlist'e model bilgisi girmez.
"""
from __future__ import annotations

import os
import re


def generate_netlist(paths: list[str], out_dir: str | None = None, board_name: str | None = None
                     ) -> tuple[dict, str | None]:
    """Girdi dosyaları/klasörleri → (netlist sözlüğü, yazılan dosya). ``out_dir`` verilirse
    ``netlist_<kart>.json`` olarak (schematic-ai'deki gibi mühürlü) yazılır."""
    from .pcbai import muhur
    from .pcbai.jsonbuild import build_netlist_json
    from .pcbai.pipeline import analyze, parse_inputs
    board = analyze(parse_inputs([str(p) for p in paths], board_name))
    doc = build_netlist_json(board)
    path = None
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, f"netlist_{safe_name(board.name)}.json")
        muhur.json_yaz(path, doc)
    return doc, path


def safe_name(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name or "board").strip() or "board"
