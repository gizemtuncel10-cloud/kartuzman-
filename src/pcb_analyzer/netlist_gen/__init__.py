"""Kaynak dosyalardan netlist.json üretimi (kullanıcı isteği, 2026-12-27).

``pcbai/`` alt paketi schematic-ai uygulamasından AYNEN alınmıştır (kullanıcı izniyle): ODB++, BOM, KiCad, Altium,
Mentor, EDIF, PADS… okuyucuları ve netlist'teki tür / değer / net sınıfı / pin tipi alanlarını belirleyen analiz
zinciri. Çıktı schematic-ai'nin ``netlist_<kart>.json`` dosyasıyla aynıdır. Entegre bilgisi (LLM / datasheet
zenginleştirmesi) netlist'e girmez.

Pasif değerleri (kullanıcı kararı, 2026-12-28: üretilen netlist'te ``value`` boştu; schematic-ai bunları
zenginleştirme adımında veritabanı + LLM ile dolduruyordu): değeri boş direnç/kondansatör/bobin/ferrit için sırayla
(1) BOM tanımı kodla okunur ("RES,10K,1%" → 10k; ``value_source: "description"``), (2) yerel IC veritabanı,
(3) seçili model (schematic-ai'nin değer sorgusu; kalıba uymayan cevap reddedilir; ``value_source: "llm:<MPN>"``).
"""
from __future__ import annotations

import os
import re


def generate_netlist(paths: list[str], out_dir: str | None = None, board_name: str | None = None,
                     client=None, report=None, token=None) -> tuple[dict, str | None]:
    """Girdi dosyaları/klasörleri → (netlist sözlüğü, yazılan dosya). ``out_dir`` verilirse
    ``netlist_<kart>.json`` olarak (schematic-ai'deki gibi mühürlü) yazılır. ``client`` (KARTAI model istemcisi)
    verilirse tanımdan ve veritabanından çözülemeyen pasif değerleri modele sorulur."""
    from .pcbai import muhur
    from .pcbai.jsonbuild import build_netlist_json
    from .pcbai.pipeline import analyze, parse_inputs
    board = analyze(parse_inputs([str(p) for p in paths], board_name))
    fill_values(board, client, report, token)
    doc = build_netlist_json(board)
    for c in doc.get("components") or []:       # değerin kaynağı (SPEC 4.1 value_source): tanım, veritabanı, model…
        comp = board.components.get(c.get("refdes"))
        src = comp.extra.get("value_source") if comp is not None else None
        if src and c.get("value"):
            c["value_source"] = src
    path = None
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, f"netlist_{safe_name(board.name)}.json")
        muhur.json_yaz(path, doc)
    return doc, path


def safe_name(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name or "board").strip() or "board"


_DESC_SPLIT = re.compile(r"[\s;()/\[\]]+|,(?!\d)|(?<!\d),")


def value_from_description(text: str | None, kind: str) -> str | None:
    """BOM tanımındaki değer ("RES,10K,1%", "CAP,330PF(50V)", "4,7K"). Birden çok farklı değer varsa ``None``
    (tahmin yok)."""
    from .pcbai.partvalue import normalize_value_text
    found = {v for tok in _DESC_SPLIT.split(str(text or "")) if tok
             for v in [normalize_value_text(tok.strip(" *.:-"), kind)] if v}
    return found.pop() if len(found) == 1 else None


def fill_from_description(board) -> list[str]:
    from .pcbai.partvalue import value_kind
    filled = []
    for refdes in sorted(board.components):
        comp = board.components[refdes]
        kind = value_kind(comp.refdes, comp.type)
        if comp.value or kind is None:
            continue
        val = value_from_description(comp.description, kind)
        if val:
            comp.value = val
            comp.extra["value_source"] = "description"
            filled.append(refdes)
    if filled:
        board.warnings.append(f"{len(filled)} pasifin değeri BOM tanımından okundu (value_source: description)")
    return filled


class _ValueLLM:
    """schematic-ai değer sorgusunun beklediği ``available()`` / ``generate()`` arayüzü, KARTAI istemcisiyle."""

    def __init__(self, client, report=None, token=None):
        self.client, self.report, self.token, self.calls = client, report, token, 0

    def available(self) -> bool:
        return self.client is not None

    def generate(self, prompt: str, system: str = "") -> str:
        if self.token is not None and getattr(self.token, "cancelled", False):
            raise RuntimeError("iptal edildi")
        self.calls += 1
        if self.report:
            self.report(0, 1, f"Pasif değerleri modele soruluyor ({self.calls})")
        res = self.client.chat([{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                               json_mode=False)
        return res.content or ""


def fill_values(board, client=None, report=None, token=None) -> dict:
    """Değeri boş pasifler: tanım → yerel IC veritabanı → model (bkz. modül açıklaması)."""
    from types import SimpleNamespace
    from .pcbai.knowledge.icdb import ICDatabase
    from .pcbai.pipeline import fill_values_from_knowledge
    desc = fill_from_description(board)
    llm = _ValueLLM(client, report, token)
    out = fill_values_from_knowledge(board, SimpleNamespace(icdb=ICDatabase(), llm=llm))
    out["from_description"] = desc
    return out
