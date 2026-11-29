"""Modelin blok cevabı için şema ve hafif kod kontrolü (SPEC 5 Adım 4).

Hata mesajları İngilizcedir; düzeltme turunda modele aynen gönderilir (istem dili İngilizce).
Asıl doğruluk puanlaması Aşama 8'de (pipeline/validate.py) yapılır; burada yalnız modelin
blokta olmayan şeylerden bahsetmesi, eksik karar ve biçim hataları yakalanır.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from jsonschema import Draft7Validator

from ..text import split_pin_ref

CONFIDENCE = {"type": "string", "enum": ["low", "medium", "high"]}
TEXT = {"type": "string", "minLength": 1}
OPT_TEXT = {"type": ["string", "null"]}

CLAIM = {
    "type": "object",
    "required": ["text", "basis", "refs", "confidence"],
    "properties": {
        "text": TEXT,
        "basis": {"type": "string", "enum": ["netlist", "datasheet", "inferred"]},
        "refs": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
        "confidence": CONFIDENCE,
    },
}
NUMBER_OR_NULL = {"type": ["number", "null"]}
PIN_CHECK = {
    "type": "object",
    "required": ["pin", "expected", "status"],
    "properties": {
        "pin": TEXT,
        "expected": TEXT,                       # datasheet'e göre nasıl bağlanmalı
        "status": {"type": "string", "enum": ["ok", "mismatch", "unclear"]},
        "note": OPT_TEXT,
    },
}
OPERATING_LIMIT = {
    "type": "object",
    "required": ["parameter", "min", "max", "unit", "source"],
    "properties": {
        "parameter": TEXT,                      # ör. "Giriş ortak mod gerilimi"
        "pins": {"type": "array", "items": {"type": "string"}},
        "min": NUMBER_OR_NULL, "typ": NUMBER_OR_NULL, "max": NUMBER_OR_NULL,
        "unit": TEXT,
        "condition": OPT_TEXT,
        "board_value": OPT_TEXT,                # kartta beklenen değer (ray gerilimi, sinyal seviyesi)
        "within_limits": {"type": ["boolean", "null"]},
        "source": {"type": "string", "enum": ["datasheet", "inferred"]},
    },
}
COMPONENT = {
    "type": "object",
    "required": ["refdes", "role", "expected_operation", "confidence"],
    "properties": {
        "refdes": TEXT,
        "role": TEXT,
        "key_specs": {"type": "object"},
        "expected_operation": TEXT,
        "confidence": CONFIDENCE,
        "pin_checks": {"type": "array", "items": PIN_CHECK},
        "operating_limits": {"type": "array", "items": OPERATING_LIMIT},
        "default_state": OPT_TEXT,              # kontrol pinlerinin varsayılan seviyesine göre çalışma modu
    },
}
PIN_FUNCTION = {
    "type": "object",
    "required": ["refdes", "pin", "effective_function"],
    "properties": {"refdes": TEXT, "pin": TEXT, "effective_function": TEXT,
                   "discrepancy_id": {"type": ["string", "null"]}},
}
DECISION = {
    "type": "object",
    "required": ["id", "model_decision", "reasoning", "confidence", "needs_human_check", "severity"],
    "properties": {
        "id": TEXT,
        "model_decision": {"type": "string", "enum": ["netlist_trusted", "datasheet_trusted", "unresolved"]},
        "reasoning": TEXT,
        "confidence": CONFIDENCE,
        "needs_human_check": {"type": "boolean"},
        "severity": {"type": "string", "enum": ["low", "medium", "high"]},
    },
}
TEST_KNOWLEDGE = {
    "type": "object",
    "properties": {
        "expected_measurements": {"type": "array", "items": {
            "type": "object", "required": ["net", "condition", "expected", "basis"],
            "properties": {"net": TEXT, "condition": TEXT, "expected": TEXT, "basis": TEXT}}},
        "fault_hints": {"type": "array", "items": {
            "type": "object", "required": ["symptom", "possible_causes", "check_order"],
            "properties": {"symptom": TEXT,
                           "possible_causes": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                           "check_order": {"type": "array", "items": {"type": "string"}},
                           "basis": {"type": "string"}}}},
        "inaccessible_critical_nets": {"type": "array", "items": {
            "type": "object", "required": ["net", "reason"], "properties": {"net": TEXT, "reason": TEXT}}},
        "dnp_impact": {"type": "array", "items": {
            "type": "object", "required": ["refdes", "effect"], "properties": {"refdes": TEXT, "effect": TEXT}}},
        "power_tree": {"type": "array", "items": {
            "type": "object", "required": ["rail", "source"],
            "properties": {"rail": TEXT, "source": TEXT, "expected_voltage": {"type": ["number", "null"]},
                           "tolerance": OPT_TEXT}}},
    },
}

BLOCK_RESPONSE_SCHEMA = {
    "type": "object",
    "required": ["block_id", "name", "function", "summary", "signal_flow", "claims", "components",
                 "pin_functions", "discrepancy_decisions", "test_knowledge"],
    "properties": {
        "block_id": TEXT, "name": TEXT, "function": TEXT, "summary": TEXT, "signal_flow": {"type": "string"},
        "claims": {"type": "array", "items": CLAIM},
        "components": {"type": "array", "items": COMPONENT},
        "pin_functions": {"type": "array", "items": PIN_FUNCTION},
        "discrepancy_decisions": {"type": "array", "items": DECISION},
        "test_knowledge": TEST_KNOWLEDGE,
    },
}
COMPONENT_BATCH_SCHEMA = {
    "type": "object", "required": ["components"],
    "properties": {"components": {"type": "array", "items": COMPONENT}},
}
SUMMARY_SCHEMA = {
    "type": "object",
    "required": ["executive", "technical", "power_architecture", "signal_chain", "interfaces",
                 "test_considerations", "risks"],
    "properties": {k: TEXT for k in ("executive", "technical", "power_architecture", "signal_chain",
                                     "interfaces", "test_considerations", "risks")},
}

SUMMARY_KEYS = ("executive", "technical", "power_architecture", "signal_chain", "interfaces",
                "test_considerations", "risks")


def _to_text(value):
    """Özet bölümünü düz metne çevirir: liste/nesne yazan model ("power_architecture": [{...}]) reddedilmez."""
    if value is None:
        return None
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, dict):
        parts = [f"{k}: {t}" for k, v in value.items() if (t := _to_text(v))]
        return "; ".join(parts) or None
    if isinstance(value, list):
        parts = [t for v in value if (t := _to_text(v))]
        return "\n".join(parts) or None
    return str(value)


def normalize_summary(obj):
    """Kart özeti cevabını şemaya yaklaştırır (hiçbir şey uydurulmaz): {"board_summary": {...}} sarmalı açılır,
    anahtarlar büyük/küçük harfe duyarsız eşlenir, liste/nesne değerler metne çevrilir, boş bölüm null olur."""
    if not isinstance(obj, dict):
        return obj
    if not any(k in obj for k in SUMMARY_KEYS):
        inner = [v for v in obj.values() if isinstance(v, dict) and any(k in v for k in SUMMARY_KEYS)]
        if len(inner) == 1:
            obj = inner[0]
    lower = {str(k).strip().lower(): v for k, v in obj.items()}
    return {k: _to_text(lower.get(k)) for k in SUMMARY_KEYS}


def check_summary(obj) -> list[str]:
    """Yönetici özeti ve teknik özet zorunlu; diğer bölümler güvenilir bilgi yoksa null olabilir
    (kullanıcı bildirimi 2026-11-05: iki kartta kart özeti başarısız oldu)."""
    if not isinstance(obj, dict):
        return ["schema: (root): cevap bir JSON nesnesi olmalı"]
    norm = normalize_summary(obj)
    return [f"schema: {k}: boş olamaz (Türkçe metin yazın)" for k in ("executive", "technical") if not norm.get(k)]


def repair_summary(obj) -> tuple[dict, list[str]]:
    norm = normalize_summary(obj) if isinstance(obj, dict) else {k: None for k in SUMMARY_KEYS}
    return norm, [f"özet bölümü boş kaldı: {k}" for k in SUMMARY_KEYS if not norm.get(k)]


_VALIDATORS = {id(s): Draft7Validator(s) for s in (BLOCK_RESPONSE_SCHEMA, COMPONENT_BATCH_SCHEMA, SUMMARY_SCHEMA)}


def schema_errors(obj, schema: dict, limit: int = 20) -> list[str]:
    validator = _VALIDATORS.get(id(schema)) or Draft7Validator(schema)
    out = []
    for err in sorted(validator.iter_errors(obj), key=lambda e: list(e.absolute_path)):
        path = "/".join(str(p) for p in err.absolute_path) or "(root)"
        out.append(f"schema: {path}: {err.message[:200]}")
        if len(out) >= limit:
            break
    return out


@dataclass
class BlockContext:
    """Kontrol için blok bilgisi."""
    block_id: str
    components: set[str]                      # bloktaki dizili parçalar
    required_components: set[str]             # rolü yazılması zorunlu olanlar (bu çağrıda)
    pins: dict[str, set[str]]                 # refdes -> pin numaraları
    discrepancies: dict[str, list[str]]       # id -> ["U4.6", ...]
    dnp_refs: set[str]                        # modele verilen DNP komşuları
    board_refdes: set[str] = field(default_factory=set)
    datasheet_ics: set[str] = field(default_factory=set)   # pin değerlendirmesi beklenen entegreler
    board_nets: set[str] = field(default_factory=set)
    # "REF.PIN" -> (net, izin verilen refdes'ler, net'teki diğer parçalar); raydaki pinler yok (pin_text_check)
    pin_near: dict[str, tuple[str, set[str], list[str]]] = field(default_factory=dict)


def _known_ref(ref: str, ctx: BlockContext) -> bool:
    if ref in ctx.board_refdes or ref in ctx.board_nets or ref in ctx.discrepancies:
        return True
    return split_pin_ref(ref, ctx.board_refdes) is not None


def _pin_ref_ok(p: str, ref: str, pins: set[str], ctx: BlockContext) -> bool:
    split = split_pin_ref(p, ctx.board_refdes)
    return bool(split) and (split[0] != ref or split[1] in pins)


def _pin_text_errors(where: str, ref: str, pin: str, texts, ctx: BlockContext) -> list[str]:
    """Pin açıklamasında geçen refdes o pinin bağlantısında olmalı (kullanıcı bildirimi, 2026-11-29: U4102 çekme
    direnci açıklamada "R4102" yazıldı, kartta başka bir R4102 vardı)."""
    from ..pin_text_check import mentioned_refdes
    near = ctx.pin_near.get(f"{ref}.{pin}")
    if near is None:
        return []
    bad = []
    for t in texts:
        bad += [r for r in mentioned_refdes(t, ctx.board_refdes) if r not in near[1] and r not in bad]
    if not bad:
        return []
    parts = ", ".join(near[2][:8]) or "no other parts"
    return [f"{where}: {ref}.{pin} text mentions {', '.join(bad)}, which is not connected to this pin "
            f"(net {near[0]}: {parts}). Copy refdes exactly as given in the board connection; never change a "
            f"prefix (e.g. a resistor named U4102 stays U4102)."]


def check_block_response(resp: dict, ctx: BlockContext) -> list[str]:
    errors = schema_errors(resp, BLOCK_RESPONSE_SCHEMA)
    if errors:
        return errors
    if resp["block_id"] != ctx.block_id:
        errors.append(f"block_id must be '{ctx.block_id}', got '{resp['block_id']}'")

    seen_comp = set()
    for c in resp["components"]:
        if c["refdes"] not in ctx.components:
            errors.append(f"components: '{c['refdes']}' is not a populated part of block {ctx.block_id}")
        seen_comp.add(c["refdes"])
        errors += _component_detail_errors(c, ctx)
    missing = sorted(ctx.required_components - seen_comp)
    if missing:
        errors.append(f"components: missing entries for {', '.join(missing)}")

    ids = set(ctx.discrepancies)
    decided = [d["id"] for d in resp["discrepancy_decisions"]]
    unknown = sorted(set(decided) - ids)
    if unknown:
        errors.append(f"discrepancy_decisions: unknown ids {', '.join(unknown)} (valid: {', '.join(sorted(ids)) or 'none'})")
    undecided = sorted(ids - set(decided))
    if undecided:
        errors.append(f"discrepancy_decisions: missing decisions for {', '.join(undecided)}")

    covered = set()
    for p in resp["pin_functions"]:
        ref, pin = p["refdes"], str(p["pin"])
        if ref not in ctx.components:
            errors.append(f"pin_functions: '{ref}' is not in block {ctx.block_id}")
            continue
        if pin not in ctx.pins.get(ref, set()):
            errors.append(f"pin_functions: {ref} has no pin '{pin}'")
        did = p.get("discrepancy_id")
        if did and did not in ids:
            errors.append(f"pin_functions: unknown discrepancy_id '{did}'")
        errors += _pin_text_errors("pin_functions", ref, pin, [p["effective_function"]], ctx)
        covered.add(f"{ref}.{pin}")
    needed = sorted({pin for pins in ctx.discrepancies.values() for pin in pins} - covered)
    if needed:
        errors.append(f"pin_functions: give effective_function for discrepancy pins {', '.join(needed)}")

    for i, claim in enumerate(resp["claims"]):
        bad = [r for r in claim["refs"] if not _known_ref(r, ctx)]
        if bad:
            errors.append(f"claims/{i}: refs not found on the board: {', '.join(bad[:5])}")

    tk = resp["test_knowledge"]
    for item in tk.get("dnp_impact", []):
        if item["refdes"] not in ctx.dnp_refs:
            errors.append(f"test_knowledge/dnp_impact: '{item['refdes']}' is not one of the given DNP parts")
    for key in ("expected_measurements", "inaccessible_critical_nets"):
        for item in tk.get(key, []):
            if item["net"] not in ctx.board_nets:
                errors.append(f"test_knowledge/{key}: net '{item['net']}' does not exist")
    return errors


def _component_detail_errors(c: dict, ctx: BlockContext) -> list[str]:
    """pin_checks / operating_limits: pinler parçada var mı, min <= max mı, datasheet'li entegrede pin değerlendirmesi var mı."""
    ref = c["refdes"]
    pins = ctx.pins.get(ref, set())
    errors = []
    for chk in c.get("pin_checks", []):
        if str(chk["pin"]) not in pins:
            errors.append(f"components/{ref}/pin_checks: {ref} has no pin '{chk['pin']}'")
        else:
            errors += _pin_text_errors(f"components/{ref}/pin_checks", ref, str(chk["pin"]),
                                       [chk.get("expected"), chk.get("note")], ctx)
    for lim in c.get("operating_limits", []):
        for p in lim.get("pins", []):
            if not _pin_ref_ok(p, ref, pins, ctx):
                errors.append(f"components/{ref}/operating_limits: pin '{p}' must be REFDES.PIN of an existing pin")
        lo, hi = lim.get("min"), lim.get("max")
        if isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and lo > hi:
            errors.append(f"components/{ref}/operating_limits: '{lim['parameter']}' has min > max")
    if ref in ctx.datasheet_ics and ref in ctx.required_components and not c.get("pin_checks"):
        errors.append(f"components/{ref}: pin_checks missing (compare each datasheet pin with its board connection)")
    return errors


def check_component_batch(resp: dict, ctx: BlockContext) -> list[str]:
    errors = schema_errors(resp, COMPONENT_BATCH_SCHEMA)
    if errors:
        return errors
    seen = {c["refdes"] for c in resp["components"]}
    errors += [f"components: '{r}' was not requested" for r in sorted(seen - ctx.required_components)]
    for c in resp["components"]:
        errors += _component_detail_errors(c, ctx)
    missing = sorted(ctx.required_components - seen)
    if missing:
        errors.append(f"components: missing entries for {', '.join(missing)}")
    return errors


# --- kurtarma: düzeltme turları bittiğinde bloğu düşürmek yerine geçersiz kısımları ayıkla ---------

def _valid(item, schema) -> bool:
    return isinstance(item, dict) and not any(Draft7Validator(schema).iter_errors(item))


def _clean_component(c: dict, ctx: BlockContext, notes: list[str]) -> dict | None:
    if not isinstance(c, dict) or c.get("refdes") not in ctx.components:
        notes.append(f"blokta olmayan parça yorumu atıldı: {c.get('refdes') if isinstance(c, dict) else c!r}")
        return None
    c = dict(c)
    ref = c["refdes"]
    pins = ctx.pins.get(ref, set())
    if not isinstance(c.get("key_specs"), dict):
        c.pop("key_specs", None)
    checks = [chk for chk in c.get("pin_checks") or [] if _valid(chk, PIN_CHECK) and str(chk["pin"]) in pins]
    if len(checks) != len(c.get("pin_checks") or []):
        notes.append(f"{ref}: geçersiz pin değerlendirmeleri atıldı")
    c["pin_checks"] = checks
    limits = []
    for lim in c.get("operating_limits") or []:
        if not _valid(lim, OPERATING_LIMIT):
            notes.append(f"{ref}: biçimi bozuk çalışma sınırı atıldı")
            continue
        lim = dict(lim)
        good = [p for p in lim.get("pins", []) if _pin_ref_ok(p, ref, pins, ctx)]
        if len(good) != len(lim.get("pins", [])):
            notes.append(f"{ref}: '{lim['parameter']}' sınırındaki geçersiz pin adları atıldı")
        lim["pins"] = good
        lo, hi = lim.get("min"), lim.get("max")
        if isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and lo > hi:
            notes.append(f"{ref}: '{lim['parameter']}' sınırında min > max; sınır atıldı")
            continue
        limits.append(lim)
    c["operating_limits"] = limits
    for key in ("role", "expected_operation"):
        if not isinstance(c.get(key), str) or not c[key].strip():
            c[key] = None
            notes.append(f"{ref}: '{key}' boş")
    if c.get("confidence") not in ("low", "medium", "high"):
        c["confidence"] = "low"
    return c


def repair_block_response(resp, ctx: BlockContext) -> tuple[dict, list[str]]:
    """Kod kontrolünden geçemeyen cevabın geçerli kısımlarını tutar, geçersizleri atar. Hiçbir şey
    uydurulmaz: eksik yorumlar boş kalır, eksik uyumsuzluk kararı karar yok olarak kalır (belirsizliklere girer)."""
    notes: list[str] = []
    resp = dict(resp) if isinstance(resp, dict) else {}
    out = {"block_id": ctx.block_id}
    for key in ("name", "function", "summary"):
        out[key] = resp[key] if isinstance(resp.get(key), str) and resp[key].strip() else None
    out["signal_flow"] = resp.get("signal_flow") if isinstance(resp.get("signal_flow"), str) else ""
    claims = []
    for cl in resp.get("claims") or []:
        if not isinstance(cl, dict) or not isinstance(cl.get("text"), str):
            continue
        refs = [r for r in cl.get("refs") or [] if isinstance(r, str) and _known_ref(r, ctx)]
        if not refs:
            notes.append("kaynağı kartta olmayan iddia atıldı")
            continue
        cl = {**cl, "refs": refs}
        if cl.get("basis") not in ("netlist", "datasheet", "inferred"):
            cl["basis"] = "inferred"
        if cl.get("confidence") not in ("low", "medium", "high"):
            cl["confidence"] = "low"
        claims.append(cl)
    out["claims"] = claims
    comps, seen = [], set()
    for c in resp.get("components") or []:
        cc = _clean_component(c, ctx, notes)
        if cc and cc["refdes"] not in seen:
            seen.add(cc["refdes"])
            comps.append(cc)
    missing = sorted(ctx.required_components - seen)
    if missing:
        notes.append("yorumu yazılmayan parçalar: " + ", ".join(missing))
    out["components"] = comps
    pfs = []
    for p in resp.get("pin_functions") or []:
        if _valid(p, PIN_FUNCTION) and p["refdes"] in ctx.components and str(p["pin"]) in ctx.pins.get(p["refdes"], set()):
            if p.get("discrepancy_id") and p["discrepancy_id"] not in ctx.discrepancies:
                p = {**p, "discrepancy_id": None}
            pfs.append(p)
    out["pin_functions"] = pfs
    decisions, decided = [], set()
    for d in resp.get("discrepancy_decisions") or []:
        if _valid(d, DECISION) and d["id"] in ctx.discrepancies and d["id"] not in decided:
            decided.add(d["id"])
            decisions.append(d)
    undecided = sorted(set(ctx.discrepancies) - decided)
    if undecided:
        notes.append("karar verilmeyen uyumsuzluklar: " + ", ".join(undecided))
    out["discrepancy_decisions"] = decisions
    tk_in = resp.get("test_knowledge") if isinstance(resp.get("test_knowledge"), dict) else {}
    tk = {}
    for key, schema in TEST_KNOWLEDGE["properties"].items():
        items = [i for i in tk_in.get(key) or [] if _valid(i, schema["items"])]
        if key == "dnp_impact":
            items = [i for i in items if i["refdes"] in ctx.dnp_refs]
        if key in ("expected_measurements", "inaccessible_critical_nets"):
            items = [i for i in items if i["net"] in ctx.board_nets]
        if len(items) != len(tk_in.get(key) or []):
            notes.append(f"test bilgisi ({key}) içindeki geçersiz kayıtlar atıldı")
        tk[key] = items
    out["test_knowledge"] = tk
    return out, notes


def repair_component_batch(resp, ctx: BlockContext) -> tuple[dict, list[str]]:
    notes: list[str] = []
    comps, seen = [], set()
    for c in (resp.get("components") if isinstance(resp, dict) else None) or []:
        cc = _clean_component(c, ctx, notes)
        if cc and cc["refdes"] in ctx.required_components and cc["refdes"] not in seen:
            seen.add(cc["refdes"])
            comps.append(cc)
    missing = sorted(ctx.required_components - seen)
    if missing:
        notes.append("yorumu yazılmayan parçalar: " + ", ".join(missing))
    return {"components": comps}, notes
