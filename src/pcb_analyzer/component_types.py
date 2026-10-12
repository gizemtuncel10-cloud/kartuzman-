"""Türü bilinmeyen parçalar için yapay zekâ ile tür tamamlama (SPEC 4.1).

Sıra: netlist ``type`` -> datasheet "Tip" alanı (``loading.build_board``) -> model çıkarımı (burası).
Modele yalnızca refdes, ``manufacturer_pn``, ``description`` ve ``manufacturer`` gider; bağlantı
bilgisi gitmez. Model serbest metin değil, ``TYPE_VOCABULARY`` içinden seçim yapar; böylece seçilen
tür pasif/entegre sınıflandırmasında doğrudan kullanılabilir. Emin olmadığında "Unknown" der,
tür boş kalır ve belirsizlik listesine girer (uydurma yok).
"""
from __future__ import annotations

from dataclasses import dataclass

from .config import Patterns
from .loading import LoadedBoard
from .netlist.classify import classify_component
from .netlist.loader import TYPE_FROM_MODEL
from .text import norm_token

UNKNOWN = "Unknown"
TYPE_VOCABULARY = [
    # Pasif / ayrık
    "Resistor", "Capacitor", "Inductor", "FerriteBead", "Diode", "Transformer", "Crystal", "Fuse",
    "Transistor", "Relay", "TestPoint", "Connector",
    # Entegre
    "Op-Amp", "Comparator", "Analog-Switch", "Multiplexer", "Regulator", "DC-DC-Converter",
    "Voltage-Reference", "ADC", "DAC", "Microcontroller", "FPGA", "Memory", "Logic", "Interface-IC",
    "Oscillator", "Sensor", "Driver", "Power-Switch", "Other-IC",
    UNKNOWN,
]
CONFIDENCES = ("low", "medium", "high")
_VOCAB = {norm_token(t): t for t in TYPE_VOCABULARY}


@dataclass
class TypeInference:
    refdes: str
    type: str | None
    confidence: str | None
    reason: str | None
    accepted: bool
    note: str | None = None   # reddedilme gerekçesi (Türkçe)


def inference_requests(board: LoadedBoard) -> list[dict]:
    """Modele gidecek kayıtlar. MPN ve açıklaması da olmayan parçalar sorulmaz (çıkarım yapılamaz)."""
    out = []
    for refdes in board.untyped():
        comp = board.netlist.components[refdes]
        if not (comp.mpn or comp.description):
            continue
        item = {"refdes": refdes, "manufacturer_pn": comp.mpn, "description": comp.description,
                "manufacturer": comp.manufacturer}
        out.append({k: v for k, v in item.items() if v})
    return out


def type_inference_prompt(requests: list[dict]) -> list[dict]:
    """OpenAI uyumlu mesaj listesi. Cevap biçimi: {"types": [{"refdes", "type", "confidence", "reason"}]}."""
    import json
    system = (
        "Sen elektronik kart test tasarımı uzmanısın. Sana parça numarası ve açıklaması verilen "
        "elektronik parçaların türünü belirle. Yalnızca verilen listedeki türlerden birini seç. "
        "Emin değilsen 'Unknown' yaz; tahmin uydurma. 'reason' alanını Türkçe ve kısa yaz. "
        "Yalnızca JSON döndür."
    )
    user = {
        "allowed_types": TYPE_VOCABULARY,
        "response_format": {"types": [{"refdes": "", "type": "", "confidence": "low|medium|high", "reason": ""}]},
        "parts": requests,
    }
    return [{"role": "system", "content": system},
            {"role": "user", "content": json.dumps(user, ensure_ascii=False)}]


def apply_inferred_types(board: LoadedBoard, response: dict, patterns: Patterns) -> list[TypeInference]:
    """Model cevabını doğrular ve kabul edilen türleri parçalara yazar, sınıflandırmayı yeniler.

    Kabul koşulları: refdes istenmiş olmalı, tür listede olmalı ve "Unknown" olmamalı.
    """
    asked = {r["refdes"] for r in inference_requests(board)}
    items = response.get("types") if isinstance(response, dict) else None
    results: list[TypeInference] = []
    seen: set[str] = set()
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        refdes = str(item.get("refdes") or "")
        raw_type = str(item.get("type") or "")
        conf = str(item.get("confidence") or "").lower() or None
        reason = item.get("reason") if isinstance(item.get("reason"), str) else None
        canonical = _VOCAB.get(norm_token(raw_type))
        if refdes not in asked or refdes in seen:
            results.append(TypeInference(refdes, raw_type or None, conf, reason, False,
                                         "istenmeyen veya tekrarlanan parça"))
            continue
        seen.add(refdes)
        if canonical is None:
            results.append(TypeInference(refdes, raw_type or None, conf, reason, False, "tür listede yok"))
            continue
        if canonical == UNKNOWN:
            results.append(TypeInference(refdes, None, conf, reason, False, "model emin değil"))
            continue
        comp = board.netlist.components[refdes]
        comp.type = canonical
        comp.type_source = TYPE_FROM_MODEL
        has_ds = board.matches[refdes].status == "found"
        board.classes[refdes] = classify_component(comp, patterns, has_ds)
        results.append(TypeInference(refdes, canonical, conf if conf in CONFIDENCES else None, reason, True))
    for refdes in sorted(asked - seen):
        results.append(TypeInference(refdes, None, None, None, False, "cevapta yok"))
    return results


def run_type_inference(board: LoadedBoard, client, patterns: Patterns, batch_size: int = 40,
                       report=None, token=None) -> tuple[list[TypeInference], list[str]]:
    """Türü bilinmeyen parçaları gruplar hâlinde modele sorar ve kabul edilenleri uygular.

    (sonuçlar, hata mesajları) döndürür. Bir grubun hatası diğer grupları durdurmaz.
    """
    from .llm.client import JSONParseError, LLMError, parse_json_response

    requests = inference_requests(board)
    batches = [requests[i:i + batch_size] for i in range(0, len(requests), batch_size)]
    results: list[TypeInference] = []
    errors: list[str] = []
    for i, batch in enumerate(batches):
        if token is not None and token.cancelled:
            break
        if report:
            report(i, len(batches), f"Tür tamamlama: grup {i + 1}/{len(batches)}")
        try:
            answer = client.chat(type_inference_prompt(batch), json_mode=True)
            response = parse_json_response(answer.content)
        except (LLMError, JSONParseError) as exc:
            errors.append(f"Grup {i + 1}: {exc}")
            continue
        asked = {r["refdes"] for r in batch}
        items = [it for it in response.get("types", []) if isinstance(it, dict) and it.get("refdes") in asked]
        results.extend(r for r in apply_inferred_types(board, {"types": items}, patterns)
                       if r.refdes in asked)
    if report:
        report(len(batches), len(batches), "Tür tamamlama bitti")
    return results, errors
