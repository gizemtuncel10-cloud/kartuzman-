"""Türü bilinmeyen parçalar için yapay zekâ ile tür tamamlama (SPEC 4.1).

Sıra: netlist ``type`` -> datasheet "Tip" alanı (``loading.build_board``) -> model çıkarımı (burası).
Modele yalnızca refdes, ``manufacturer_pn``, ``description`` ve ``manufacturer`` gider; bağlantı
bilgisi gitmez. Model türü serbest yazar (``TYPE_VOCABULARY`` yalnız örnek/tercih edilen adlardır;
listede olmayan "LED", "Buzzer" gibi türler de kabul edilir) ve parçanın sınıfını (entegre / pasif /
ayrık / konnektör / test noktası / mekanik) ayrıca bildirir; sınıflandırma tür listede tanınmıyorsa
bu sınıfa göre yapılır. Emin olmadığında "Unknown" der, tür boş kalır ve belirsizlik listesine girer
(uydurma yok).
"""
from __future__ import annotations

from dataclasses import dataclass

from .config import Patterns
from .loading import LoadedBoard
from .netlist.classify import classify_component
from .netlist.loader import TYPE_FROM_MODEL, TYPE_FROM_USER
from .text import fold, norm_token

UNKNOWN = "Unknown"
TYPE_VOCABULARY = [
    # Pasif / ayrık
    "Resistor", "Capacitor", "Inductor", "FerriteBead", "Diode", "Transformer", "Crystal", "Fuse",
    "Transistor", "Relay", "LED", "Switch", "Potentiometer", "Varistor", "Thermistor", "Battery", "Buzzer",
    "Optocoupler", "Resistor-Array", "TestPoint", "Connector", "Mechanical",
    # Entegre
    "Op-Amp", "Comparator", "Analog-Switch", "Multiplexer", "Regulator", "DC-DC-Converter",
    "Voltage-Reference", "ADC", "DAC", "Microcontroller", "FPGA", "Memory", "Logic", "Interface-IC",
    "Oscillator", "Sensor", "Driver", "Power-Switch", "Other-IC",
    UNKNOWN,
]
CONFIDENCES = ("low", "medium", "high")
CATEGORIES = ("ic", "passive", "discrete", "connector", "test_point", "mechanical")
MAX_TYPE_LEN = 40
_VOCAB = {norm_token(t): t for t in TYPE_VOCABULARY}

# Kullanıcının Türkçe/kısaltma yazdığı türler -> listedeki ad (karşılaştırma aksansız, harf/rakam).
TYPE_SYNONYMS = {
    "Resistor": ["direnç", "direnc", "res", "rezistör", "rezistans", "r"],
    "Capacitor": ["kondansatör", "kondansator", "kapasitör", "kapasitor", "kapasite", "cap", "c"],
    "Inductor": ["bobin", "endüktans", "indüktör", "ind", "l"],
    "FerriteBead": ["ferrit", "ferrite", "fb", "boncuk"],
    "Diode": ["diyot", "diot", "tvs", "zener", "d"],
    "Transformer": ["trafo", "transformatör"],
    "Crystal": ["kristal", "xtal", "rezonatör"],
    "Fuse": ["sigorta"],
    "Transistor": ["transistör", "mosfet", "fet", "bjt", "q"],
    "Relay": ["röle", "role"],
    "LED": ["led", "ışık yayan diyot", "isik yayan diyot", "gösterge ledi"],
    "Switch": ["buton", "düğme", "tuş", "anahtar (mekanik)", "dip switch", "sw"],
    "Potentiometer": ["potansiyometre", "pot", "trimpot", "trimmer"],
    "Varistor": ["varistör", "mov"],
    "Thermistor": ["termistör", "ntc", "ptc"],
    "Battery": ["pil", "batarya", "akü"],
    "Buzzer": ["buzzer", "zil", "sesli uyarıcı"],
    "Optocoupler": ["optokuplör", "opto", "optocoupler"],
    "Resistor-Array": ["direnç dizisi", "rn", "resistor network"],
    "Mechanical": ["mekanik", "montaj deliği", "fiducial", "vida"],
    "TestPoint": ["test noktası", "testnoktasi", "tp"],
    "Connector": ["konnektör", "konektör", "konnektor", "soket", "header", "conn"],
    "Op-Amp": ["opamp", "op amp", "işlemsel yükselteç", "yükselteç"],
    "Comparator": ["karşılaştırıcı", "komparatör"],
    "Analog-Switch": ["analog anahtar", "anahtar"],
    "Multiplexer": ["mux", "çoklayıcı"],
    "Regulator": ["regülatör", "regulator", "ldo", "reg"],
    "DC-DC-Converter": ["dcdc", "dc dc", "çevirici", "dönüştürücü", "buck", "boost"],
    "Voltage-Reference": ["referans", "gerilim referansı", "vref"],
    "Microcontroller": ["mikrodenetleyici", "mcu", "işlemci", "cpu"],
    "Memory": ["bellek", "hafıza", "eeprom", "flash", "ram"],
    "Logic": ["lojik", "mantık kapısı"],
    "Oscillator": ["osilatör", "osc"],
    "Sensor": ["sensör", "algılayıcı"],
    "Driver": ["sürücü"],
    "Other-IC": ["entegre", "ic", "diğer entegre"],
}
_SYNONYMS = {norm_token(fold(w)): t for t, words in TYPE_SYNONYMS.items() for w in words}


def normalize_user_type(text: str | None) -> str | None:
    """Kullanıcının yazdığı türü listedeki ada çevirir ('direnç' -> 'Resistor', 'kondansatör' -> 'Capacitor').
    Listede karşılığı yoksa yazılan metin olduğu gibi kullanılır; boşsa None."""
    text = (text or "").strip()
    if not text:
        return None
    key = norm_token(fold(text))
    if key in _VOCAB:
        return _VOCAB[key]
    return _SYNONYMS.get(key, text)


def apply_type(board: LoadedBoard, refdes: str, type_name: str, source: str, patterns: Patterns,
               category: str | None = None) -> None:
    """Parçanın türünü yazar ve sınıflandırmasını (entegre/pasif/ayrık…) yeniler. ``category``: modelin
    bildirdiği sınıf; tür, pasif/ayrık/konnektör listelerinde tanınmıyorsa sınıflandırmada kullanılır."""
    comp = board.netlist.components[refdes]
    if comp.raw_type is None and comp.type and comp.type_source != source:
        comp.raw_type = comp.type
    comp.type = type_name
    comp.type_source = source
    comp.category_hint = category if category in CATEGORIES else None
    has_ds = board.matches[refdes].status == "found"
    board.classes[refdes] = classify_component(comp, patterns, has_ds)


@dataclass
class TypeInference:
    refdes: str
    type: str | None
    confidence: str | None
    reason: str | None
    accepted: bool
    note: str | None = None   # reddedilme gerekçesi (Türkçe)
    category: str | None = None   # modelin bildirdiği sınıf (CATEGORIES)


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
    """OpenAI uyumlu mesaj listesi. Cevap biçimi:
    {"types": [{"refdes", "type", "category", "confidence", "reason"}]}."""
    import json
    system = (
        "Sen elektronik kart test tasarımı uzmanısın. Sana parça numarası ve açıklaması verilen "
        "elektronik parçaların türünü belirle. Türü serbestçe, kısa İngilizce bir adla yaz (ör. 'LED', 'Buzzer', "
        "'TVS Diode', 'Potentiometer'). 'suggested_types' yalnız örnektir, bir kısıtlama DEĞİLDİR: uyan bir ad varsa "
        "onu kullan, yoksa parçanın gerçek türünü yaz; listede yok diye benzer başka bir tür (ör. LED için "
        "'Other-IC') seçme. Ayrıca 'category' alanında parçanın sınıfını belirt: ic (entegre), passive (direnç, "
        "kondansatör, bobin, ferrit, diyot…), discrete (transistör, LED, kristal, sigorta, röle, anahtar…), "
        "connector, test_point, mechanical (montaj deliği, vida, fiducial). "
        "Türü belirlerken ÖNCELİKLE 'description' alanını (BOM açıklaması) referans al: içindeki kısaltmalar "
        "(RES, CAP, IND, FB/FERRITE, DIODE/TVS, XTAL, FUSE, CONN/HDR, OPAMP, COMP, ASW/SWITCH, MUX, LDO/REG, "
        "DCDC, VREF, ADC, DAC, MCU, EEPROM/FLASH, OSC…) türü doğrudan söyler. 'manufacturer_pn' ve "
        "'manufacturer' yalnız destekleyici bilgidir; açıklama ile çelişirse açıklamayı esas al ve bunu "
        "'reason' alanında belirt. Açıklama yoksa türü MPN'den yalnız eminsen çıkar. "
        "Emin değilsen 'Unknown' yaz; tahmin uydurma. 'reason' alanını Türkçe ve kısa yaz, açıklamadaki "
        "dayanağı alıntıla. Yalnızca JSON döndür."
    )
    user = {
        "reference_field": "description",
        "suggested_types": TYPE_VOCABULARY,
        "categories": list(CATEGORIES),
        "response_format": {"types": [{"refdes": "", "type": "", "category": "|".join(CATEGORIES),
                                       "confidence": "low|medium|high", "reason": ""}]},
        "parts": requests,
    }
    return [{"role": "system", "content": system},
            {"role": "user", "content": json.dumps(user, ensure_ascii=False)}]


def apply_inferred_types(board: LoadedBoard, response: dict, patterns: Patterns,
                         apply: bool = True) -> list[TypeInference]:
    """Model cevabını doğrular; ``apply`` ise geçerli önerileri parçalara yazar ve sınıflandırmayı yeniler.
    ``apply=False``: yalnız öneri listesi döner (arayüzde kullanıcı tek tek onaylar).

    Geçerlilik koşulları: refdes istenmiş olmalı, tür boş ve "Unknown" olmamalı. Tür serbesttir: listede
    karşılığı varsa (eş anlamlılar dahil) listedeki ad, yoksa modelin yazdığı ad kullanılır.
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
        raw_type = " ".join(raw_type.split())[:MAX_TYPE_LEN]
        canonical = normalize_user_type(raw_type)
        category = str(item.get("category") or "").strip().lower().replace("-", "_").replace(" ", "_") or None
        category = category if category in CATEGORIES else None
        if refdes not in asked or refdes in seen:
            results.append(TypeInference(refdes, raw_type or None, conf, reason, False,
                                         "istenmeyen veya tekrarlanan parça"))
            continue
        seen.add(refdes)
        if canonical is None or canonical == UNKNOWN or norm_token(canonical) in {"na", ""}:
            results.append(TypeInference(refdes, None, conf, reason, False, "model emin değil"))
            continue
        if apply:
            apply_type(board, refdes, canonical, TYPE_FROM_MODEL, patterns, category)
        results.append(TypeInference(refdes, canonical, conf if conf in CONFIDENCES else None, reason, True,
                                     category=category))
    for refdes in sorted(asked - seen):
        results.append(TypeInference(refdes, None, None, None, False, "cevapta yok"))
    return results


def run_type_inference(board: LoadedBoard, client, patterns: Patterns, batch_size: int = 40,
                       report=None, token=None, apply: bool = True) -> tuple[list[TypeInference], list[str]]:
    """Türü bilinmeyen parçaları gruplar hâlinde modele sorar; ``apply`` ise geçerli önerileri uygular
    (arayüz ``apply=False`` ile çağırır, kullanıcı önerileri tek tek onaylar).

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
        results.extend(r for r in apply_inferred_types(board, {"types": items}, patterns, apply=apply)
                       if r.refdes in asked)
    if report:
        report(len(batches), len(batches), "Tür tamamlama bitti")
    return results, errors
