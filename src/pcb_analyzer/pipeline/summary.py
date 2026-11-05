"""Birleştirilmiş kart özeti (SPEC 5 Adım 7).

- Birleştirmeden **sonra** yazılır. Yazan model varsayılan olarak genel skoru en yüksek modeldir.
- Girdi yalnızca birleştirilmiş blok özetleri, güç mimarisi, blok arayüzleri ve uyumsuzluklardır;
  ham netlist'e dönülmez. İkinci model kontrolü yoktur; kod doğrulaması yapılır.
- Her modelin kendi özetiyle farklar kısaca (kodla) yorumlanır.
"""
from __future__ import annotations

import hashlib
import json
import re

from ..llm.client import LLMError
from ..llm.prompts import summary_messages
from ..text import natural_key, refdes_prefix
from ..tokens import TokenCalibrator
from .block_schema import SUMMARY_SCHEMA, check_summary, normalize_summary, repair_summary, schema_errors  # noqa: F401
from .produce import CallFailed, ProductionRun, ask_json

SUMMARY_FIELDS = ("executive", "technical", "power_architecture", "signal_chain", "interfaces",
                  "test_considerations", "risks")
_TOKEN = re.compile(r"\b([A-Z]{1,4}\d{1,5})\b")


def summary_input(doc: dict) -> dict:
    """Birleştirilmiş belgeden özet girdisi: bloklar, raylar, güç ağacı, arayüzler, uyumsuzluk kararları."""
    return {
        "name": doc["meta"].get("board_name"),
        "verified_rails": doc["verified_rails"],
        "power_tree": doc["test_knowledge"]["power_tree"],
        "blocks": [{k: b.get(k) for k in ("block_id", "kind", "name", "function", "summary", "signal_flow",
                                          "supply_rails", "ground", "interfaces", "status")}
                   for b in doc["blocks"]],
        "discrepancies": [{k: d.get(k) for k in ("id", "refdes", "block_id", "kind", "model_decision", "severity")}
                          for d in doc["discrepancies"]],
        "test_points": len(doc["test_knowledge"]["test_points"]),
        "inaccessible_critical_nets": doc["test_knowledge"]["inaccessible_critical_nets"],
    }


def mentioned(text: str, refdes: set[str], block_ids: set[str]) -> tuple[set[str], set[str]]:
    tokens = set(_TOKEN.findall(text or ""))
    return tokens & refdes, tokens & block_ids


def validate_summary(summary: dict | None, doc: dict) -> dict:
    """Anlatılan refdes ve bloklar gerçekten var mı, her bölüm bir refdes/bloğa bağlanmış mı."""
    if not summary:
        return {"unknown_refdes": [], "unknown_blocks": [], "unlinked_claims": 0, "passed": False}
    refdes = {c["refdes"] for c in doc["components"]}
    nets = {p["net"] for c in doc["components"] for p in c["pins"] if p["net"]}
    block_ids = {b["block_id"] for b in doc["blocks"]}
    prefixes = {refdes_prefix(r) for r in refdes}
    text = " ".join(str(summary.get(k) or "") for k in SUMMARY_FIELDS)
    tokens = set(_TOKEN.findall(text))
    unknown_blocks = sorted(t for t in tokens if re.fullmatch(r"B\d{2,}", t) and t not in block_ids)
    unknown = sorted((t for t in tokens if refdes_prefix(t) in prefixes and t not in refdes and t not in nets
                      and not re.fullmatch(r"B\d{2,}", t)), key=natural_key)
    # Yönetici özeti dışındaki her bölüm en az bir refdes veya bloğa bağlanmalı.
    unlinked = 0
    for k in SUMMARY_FIELDS[1:]:
        r, b = mentioned(str(summary.get(k) or ""), refdes, block_ids)
        if not r and not b:
            unlinked += 1
    return {"unknown_refdes": unknown, "unknown_blocks": unknown_blocks, "unlinked_claims": unlinked,
            "passed": not unknown and not unknown_blocks}


def compare_summaries(merged: dict | None, own: dict[str, dict | None], doc: dict) -> list[str]:
    """Birleştirilmiş özet ile her modelin kendi özeti arasındaki farkların kısa Türkçe yorumu."""
    if not merged:
        return ["Birleştirilmiş özet yok; karşılaştırma yapılamadı."]
    refdes = {c["refdes"] for c in doc["components"]}
    block_ids = {b["block_id"] for b in doc["blocks"]}
    m_text = " ".join(str(merged.get(k) or "") for k in SUMMARY_FIELDS)
    m_refs = set().union(*mentioned(m_text, refdes, block_ids))
    lines = []
    for model_id, summary in own.items():
        if not summary:
            lines.append(f"{model_id}: kendi kart özeti yok (başarısız).")
            continue
        text = " ".join(str(summary.get(k) or "") for k in SUMMARY_FIELDS)
        refs = set().union(*mentioned(text, refdes, block_ids))
        only_m = sorted(m_refs - refs, key=natural_key)
        only_o = sorted(refs - m_refs, key=natural_key)
        ratio = len(text) / max(len(m_text), 1)
        parts = [f"{model_id}: ortak atıf {len(m_refs & refs)}"]
        if only_m:
            parts.append("yalnız birleştirilmiş özette: " + ", ".join(only_m[:10]))
        if only_o:
            parts.append("yalnız bu modelin özetinde: " + ", ".join(only_o[:10]))
        parts.append(f"uzunluk oranı {ratio:.1f}×")
        lines.append("; ".join(parts) + ".")
    return lines


def write_board_summary(run: ProductionRun, doc: dict, writer_id: str, token=None) -> dict:
    """Seçilen modelle birleştirilmiş özeti yazar; girdi değişmedikçe kayıttan kullanır."""
    info = summary_input(doc)
    digest = hashlib.sha256(json.dumps(info, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    saved = run.store.load(writer_id, "_merged_summary")
    if saved and saved.get("status") == "ok" and saved.get("input_hash") == digest:
        return saved
    model = run.config.model(writer_id)
    client = run.client_factory(model)
    record = {"status": "ok", "writer": writer_id, "input_hash": digest, "response": None, "error": None, "raw": []}
    try:
        resp, rec = ask_json(client, summary_messages(info), check_summary,
                             run.config.thresholds.max_correction_rounds,
                             TokenCalibrator(run.config.thresholds.chars_per_token), None, None, token,
                             repair=repair_summary)
        record.update(response=normalize_summary(resp), raw=rec["raw"])
        if rec.get("repaired"):
            record["repaired"] = rec["repaired"]
    except (CallFailed, LLMError) as exc:
        record.update(status="failed", error=str(exc), raw=getattr(exc, "record", {}).get("raw", []))
    run.store.save(writer_id, "_merged_summary", record)
    return record


def attach_summary(doc: dict, record: dict) -> dict:
    summary = record.get("response") if record.get("status") == "ok" else None
    board_summary = {k: (summary or {}).get(k) for k in SUMMARY_FIELDS}
    board_summary["written_by"] = record.get("writer")
    board_summary["code_validation"] = validate_summary(summary, doc)
    if record.get("status") != "ok":
        board_summary["error"] = record.get("error")
    doc["board_summary"] = board_summary
    return board_summary
