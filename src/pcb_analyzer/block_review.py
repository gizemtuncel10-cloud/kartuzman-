"""Blok ayırmanın yapay zekâ ile kontrolü (isteğe bağlı, blok önizleme ekranındaki düğme).

Bloklar yine kodla çıkarılır; model yalnız kompakt bir özete bakıp öneri verir:
  - kopan bağlam: bir işlevsel zincirin (algılayıcı → yükselteç → ADC, regülatör ve FB/EN parçaları,
    op-amp + anahtar + referans kanalı, bus ve pull-up'ları) bloklar arasında bölünmesi
  - birleştirme, parça taşıma, anlamlı blok adı
Modele ham netlist gitmez: blok başına entegreler (MPN, açıklama), konnektörler, pasif sayıları,
arayüz net'leri ve bloklar arası ortak net sayıları gider. Öneriler kodla doğrulanır (blok/parça
var mı, bütçe aşılıyor mu) ve kullanıcı onaylamadan uygulanmaz.
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field

from .blocks import KIND_LABELS, BlockResult, anchor_of
from .loading import LoadedBoard
from .netlist.classify import CONNECTOR, DISCRETE, IC
from .text import natural_key

MAX_IFACE_PER_BLOCK = 20
MAX_DESC = 60
CONF_LABELS = {"low": "düşük", "medium": "orta", "high": "yüksek"}

SYSTEM_BLOCK_REVIEW = """You are an expert in electrical/electronic board TEST DESIGN. Code has split a circuit board \
into functional blocks; each block will later be analysed SEPARATELY by AI models, so a block must make sense on \
its own. Review the split and look for:
1. BROKEN CONTEXT: a functional chain split across blocks so that one block cannot be understood alone (e.g. \
sensor -> amplifier -> ADC, a regulator separated from its feedback/enable parts, an op-amp channel separated from \
its switch or reference, a bus separated from its pull-ups/terminations, a connector separated from the circuit it \
serves).
2. Parts that clearly belong to another block.
3. Blocks with unclear names: give a short Turkish functional name.
Rules: use ONLY the given block ids and refdes. Suggest only well-justified changes; do not merge everything — \
every block must stay within the token budget given. Many interface nets between two blocks is a hint, not proof. \
Power blocks and connector-to-connector blocks are fine as they are unless clearly wrong. Write "reason" and \
"note" in TURKISH, short, citing refdes/nets. Output ONLY one JSON object following the template."""

RESPONSE_TEMPLATE = {
    "broken_context": [{"blocks": ["B03", "B04"], "nets": ["<net>"], "note": "<what is split and why it matters>"}],
    "suggestions": [
        {"op": "merge", "blocks": ["B03", "B04"], "reason": "<why>", "confidence": "low|medium|high"},
        {"op": "move", "refdes": ["<refdes>", "<refdes>"], "to": "<block id or 'new'>",
         "new_name": "<only for 'new'>",
         "reason": "<why>", "confidence": "low|medium|high"},
        {"op": "rename", "block": "B02", "name": "<short Turkish functional name>", "reason": "<why>",
         "confidence": "low|medium|high"},
    ],
}


def review_summary(board: LoadedBoard, result: BlockResult) -> dict:
    nl = board.netlist
    shared: Counter = Counter()
    blocks = []
    for b in result.blocks:
        ics, conns, others = [], [], Counter()
        for r in b.components:
            c = nl.components[r]
            cat = board.category(r)
            desc = (c.description or "")[:MAX_DESC] or None
            if cat in (IC, DISCRETE):
                ics.append({k: v for k, v in (("refdes", r), ("type", c.type), ("mpn", c.mpn), ("description", desc))
                            if v})
            elif cat == CONNECTOR:
                conns.append({k: v for k, v in (("refdes", r), ("description", desc)) if v})
            else:
                others[c.type or cat] += 1
        iface = []
        for kind in ("inputs", "outputs", "control", "unknown"):
            for it in b.interfaces.get(kind, []):
                other = it.get("to_block") or it.get("from_block") or it.get("blocks") or []
                iface.append({"net": it["net"], "dir": kind, "other_blocks": other})
                for o in other:
                    shared[tuple(sorted((b.block_id, o)))] += 1
        entry = {"block_id": b.block_id, "name": b.name, "kind": KIND_LABELS.get(b.kind, b.kind),
                 "est_tokens": b.est_tokens, "parts": len(b.components), "ics": ics, "connectors": conns,
                 "other_parts": dict(others), "interfaces": iface[:MAX_IFACE_PER_BLOCK]}
        if len(iface) > MAX_IFACE_PER_BLOCK:
            entry["more_interfaces"] = len(iface) - MAX_IFACE_PER_BLOCK
        blocks.append(entry)
    pairs = [{"blocks": list(k), "shared_nets": v // 2 or v} for k, v in shared.most_common(40)]
    return {"token_budget_per_block": result.budget, "blocks": blocks, "block_pairs_by_shared_nets": pairs}


def review_messages(summary: dict) -> list[dict]:
    task = {"task": "Review this block split and suggest corrections.", "board_split": summary,
            "response_template": RESPONSE_TEMPLATE}
    return [{"role": "system", "content": SYSTEM_BLOCK_REVIEW},
            {"role": "user", "content": json.dumps(task, ensure_ascii=False)}]


@dataclass
class BlockSuggestion:
    text: str                     # Türkçe, ekranda gösterilen
    edit: dict | None             # apply_block_edits biçimi; geçersizse None
    reason: str | None
    confidence: str | None
    valid: bool
    note: str | None = None       # reddedilme gerekçesi


@dataclass
class BlockReview:
    suggestions: list[BlockSuggestion] = field(default_factory=list)
    broken_context: list[dict] = field(default_factory=list)


def parse_review(response: dict, board: LoadedBoard, result: BlockResult) -> BlockReview:
    """Model cevabını doğrular ve blok kimliklerini çapa refdes'e çevirir."""
    ids = {b.block_id for b in result.blocks}
    block_of = result.block_of
    out = BlockReview()
    for item in response.get("broken_context") or [] if isinstance(response, dict) else []:
        if isinstance(item, dict):
            bl = [x for x in item.get("blocks") or [] if x in ids]
            nets = [n for n in item.get("nets") or [] if n in board.netlist.nets]
            if bl:
                out.broken_context.append({"blocks": bl, "nets": nets, "note": item.get("note")})
    items = response.get("suggestions") if isinstance(response, dict) else None
    for s in items if isinstance(items, list) else []:
        if not isinstance(s, dict):
            continue
        op = s.get("op")
        reason = s.get("reason") if isinstance(s.get("reason"), str) else None
        conf = s.get("confidence") if s.get("confidence") in CONF_LABELS else None
        edit, text, note = None, str(s), None
        if op == "merge":
            bl = [x for x in s.get("blocks") or [] if isinstance(x, str)]
            bad = [x for x in bl if x not in ids]
            text = "Birleştir: " + " + ".join(bl)
            if bad or len(set(bl)) < 2:
                note = f"geçersiz blok: {', '.join(bad)}" if bad else "en az iki blok gerekli"
            else:
                edit = {"op": "merge", "anchors": [anchor_of(result, x) for x in dict.fromkeys(bl)]}
        elif op == "move":
            # Model bir öneride birden çok parça yazabilir (kullanıcı bildirimi, 2026-11-30: "TR180, TR181, …"
            # tek refdes sanılıp bütün taşıma önerileri "kartta/blokta yok" diye geçersiz sayılıyordu).
            refs = _refdes_list(s.get("refdes") if s.get("refdes") is not None else s.get("refs"))
            to = s.get("to")
            shown = ", ".join(refs) or str(s.get("refdes"))
            text = f"Taşı: {shown} → {to}"
            unknown = [r for r in refs if r not in block_of]
            if to not in ids and to != "new":
                note = f"geçersiz hedef blok: {to}"
            else:
                movable = [r for r in refs if r in block_of and (to == "new" or block_of[r] != to)]
                already = [r for r in refs if r in block_of and to != "new" and block_of[r] == to]
                if not movable:
                    note = ("parça yok" if not refs else
                            "; ".join(x for x in (f"kartta/blokta yok: {', '.join(unknown)}" if unknown else "",
                                                  f"zaten {to} bloğunda: {', '.join(already)}" if already else "")
                                      if x))
                else:
                    payload = movable[0] if len(movable) == 1 else movable
                    if to == "new":
                        name = s.get("new_name") if isinstance(s.get("new_name"), str) else None
                        text = f"Taşı: {', '.join(movable)} → yeni blok" + (f" ({name})" if name else "")
                        edit = {"op": "move", "refdes": payload, "to": None, "new_name": name}
                    else:
                        text = f"Taşı: {', '.join(movable)} → {to}"
                        edit = {"op": "move", "refdes": payload, "to": anchor_of(result, to)}
                    skipped = [x for x in (f"kartta/blokta yok, atlandı: {', '.join(unknown)}" if unknown else "",
                                           f"zaten {to} bloğunda: {', '.join(already)}" if already else "") if x]
                    note = "; ".join(skipped) or None
        elif op == "rename":
            bid, name = s.get("block"), s.get("name")
            text = f"Ad: {bid} → \"{name}\""
            if bid not in ids:
                note = f"geçersiz blok: {bid}"
            elif not isinstance(name, str) or not name.strip():
                note = "ad boş"
            else:
                edit = {"op": "rename", "anchor": anchor_of(result, bid), "name": name.strip()}
        else:
            note = f"bilinmeyen işlem: {op}"
        if edit is not None:
            edit["source"] = "model"
            if reason:
                edit["reason"] = reason
        out.suggestions.append(BlockSuggestion(text, edit, reason, conf, edit is not None, note))
    return out


def _refdes_list(value) -> list[str]:
    """'R1', ['R1', 'C2'] ya da 'R1, C2 C3' -> ['R1', 'C2', 'C3'] (tekrarsız, sırayla)."""
    import re
    items = value if isinstance(value, list) else [value] if isinstance(value, str) else []
    out = []
    for item in items:
        for tok in re.split(r"[,;\s]+", str(item).strip()):
            if tok and tok not in out:
                out.append(tok)
    return out


_SUGGESTION_KEYS = ("suggestions", "oneriler", "öneriler", "recommendations", "edits", "changes")
_BROKEN_KEYS = ("broken_context", "broken_contexts", "kopan_baglam", "kopan_bağlam", "issues")


def normalize_review(obj) -> dict | None:
    """Model cevabını {"suggestions": [...], "broken_context": [...]} biçimine getirir (anahtarlar büyük/küçük
    harfe duyarsız, eş anlamlılar kabul); tanınacak hiçbir şey yoksa None."""
    if isinstance(obj, list):
        return {"suggestions": obj, "broken_context": []}
    if not isinstance(obj, dict):
        return None
    if len(obj) == 1 and isinstance(next(iter(obj.values())), dict):     # {"review": {...}} sarmalı
        inner = normalize_review(next(iter(obj.values())))
        if inner is not None:
            return inner
    low = {str(k).strip().lower(): v for k, v in obj.items()}
    sug = next((low[k] for k in _SUGGESTION_KEYS if isinstance(low.get(k), list)), None)
    broken = next((low[k] for k in _BROKEN_KEYS if isinstance(low.get(k), list)), None)
    if sug is None and broken is None:
        return None
    return {"suggestions": sug or [], "broken_context": broken or []}


def _json_in_reasoning(text: str) -> dict | None:
    """Sunucu cevabı yanlışlıkla düşünme alanına yazdıysa oradaki son geçerli öneri nesnesini bulur."""
    from .llm.client import JSONParseError, parse_json_response
    starts = [i for i, ch in enumerate(text) if ch == "{"][-60:]
    for i in reversed(starts):
        try:
            found = normalize_review(parse_json_response(text[i:]))
        except JSONParseError:
            continue
        if found is not None:
            return found
    return None


def run_block_review(board: LoadedBoard, result: BlockResult, client, max_rounds: int = 3) -> BlockReview:
    """Kullanıcı bildirimi (2026-11-17: üç modelden ikisinde "JSONParseError: Cevap boş"): boş cevapta neden
    açıklanır (düşünen model çıktı sınırını düşünmeye harcamış olabilir), cevap düşünme alanındaysa oradan
    alınır, bozuk/tanınmayan cevapta düzeltme turu yapılır."""
    from .llm.client import JSONParseError, LLMError, empty_answer_note, parse_json_response
    from .llm.prompts import correction_message
    convo = review_messages(review_summary(board, result))
    problem = "Model geçerli bir cevap vermedi."
    for _ in range(max_rounds):
        answer = client.chat(convo, json_mode=True)
        text = answer.content or ""
        if not text.strip():
            found = _json_in_reasoning(answer.reasoning) if answer.reasoning else None
            if found is not None:
                return parse_review(found, board, result)
            problem = empty_answer_note(answer)
            if answer.reasoning or answer.finish_reason == "length":
                break                     # aynı istek yine sınırda biter; ayar gerekir
            continue
        try:
            found = normalize_review(parse_json_response(text))
            error = None if found is not None else (
                'the JSON object must have "suggestions" and "broken_context" arrays (see response_template)')
        except JSONParseError as exc:
            found, error = None, f"invalid JSON: {exc}"
        if found is not None:
            return parse_review(found, board, result)
        problem = f"Cevap anlaşılamadı ({error}). Cevabın başı: {text.strip()[:200]}"
        convo = convo + [{"role": "assistant", "content": text}, correction_message([error])]
    raise LLMError(problem)


def sorted_ids(ids) -> list[str]:
    return sorted(ids, key=natural_key)
