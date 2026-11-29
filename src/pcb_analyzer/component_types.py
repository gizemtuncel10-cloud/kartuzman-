"""Türü bilinmeyen parçalar için yapay zekâ ile tür tamamlama (SPEC 4.1).

Sıra: netlist ``type`` -> datasheet "Tip" alanı (``loading.build_board``) -> model çıkarımı (burası).
Modele yalnızca refdes, ``manufacturer_pn``, ``description`` ve ``manufacturer`` gider; bağlantı
bilgisi gitmez. Model türü serbest yazar (``TYPE_VOCABULARY`` yalnız örnek/tercih edilen adlardır;
listede olmayan "LED", "Buzzer" gibi türler de kabul edilir) ve parçanın sınıfını (entegre / pasif /
ayrık / konnektör / test noktası / mekanik) ayrıca bildirir; sınıflandırma tür listede tanınmıyorsa
bu sınıfa göre yapılır. Serbest yazılan tür listedeki bir ada açıkça karşılık geliyorsa
("Ceramic Capacitor", "MLCC" -> Capacitor) listedeki ad kullanılır, modelin yazdığı ayrıca saklanır.
Emin olmadığında "Unknown" der, tür boş kalır ve belirsizlik listesine girer (uydurma yok).

Açıklama kuralı (modelsiz): açıklamada tek bir türü söyleyen kısaltma (CAP, RES, IND, FERRITE,
DIODE, LED, XTAL, FUSE, CONN…) varsa ve entegre sözcüğü (DRIVER, CONTROLLER, IC, REGULATOR…) yoksa
kod türü kendisi önerir (``type_source: "description"``). Refdes öneki de aynı türü gösteriyorsa
(C + CAP) parça modele sorulmaz; göstermiyorsa kural yalnız modelin cevap veremediği parçada kullanılır.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .config import Patterns
from .loading import LoadedBoard
from .netlist.classify import classify_component
from .netlist.loader import TYPE_FROM_DESCRIPTION, TYPE_FROM_MODEL, TYPE_FROM_NETLIST, TYPE_FROM_USER
from .text import fold, norm_token, refdes_prefix

UNKNOWN = "Unknown"
TYPE_VOCABULARY = [
    # Pasif / ayrık
    "Resistor", "Capacitor", "Inductor", "FerriteBead", "Diode", "Zener-Diode", "Schottky-Diode", "TVS-Diode",
    "Transformer", "Crystal", "Fuse",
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
    "Capacitor": ["kondansatör", "kondansator", "kapasitör", "kapasitor", "kapasite", "cap", "c", "mlcc",
                  "capacitors", "elko"],
    "Inductor": ["bobin", "endüktans", "indüktör", "ind", "l"],
    "FerriteBead": ["ferrit", "ferrite", "fb", "boncuk"],
    "Diode": ["diyot", "diot", "d", "rectifier", "doğrultucu diyot"],
    # Diyot türleri ayrı (kullanıcı isteği, 2026-11-29): yazılınca "Diode"a çevrilip bilgi kaybolmasın.
    "Zener-Diode": ["zener", "zener diyot", "zener diyodu", "zd"],
    "Schottky-Diode": ["schottky", "schottky diyot", "schottky diyodu", "şotki"],
    "TVS-Diode": ["tvs", "tvs diyot", "tvs diyodu", "transil"],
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
    "Memory": ["bellek", "hafıza", "eeprom", "flash", "ram", "sram", "sdram", "ddr"],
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


# Serbest metinde türü taşıyan sözcük taranırken kullanılmaz: tek harfler ve genel "entegre" adları.
_SCAN_SKIP = {"Other-IC", UNKNOWN}


def canonical_type(text: str | None) -> str | None:
    """Modelin serbest yazdığı türü listedeki ada çevirir; karşılığı yoksa metni olduğu gibi döndürür.
    'Ceramic Capacitor' -> 'Capacitor', 'TVS Diode' -> 'Diode', 'LED' -> 'LED', 'Mounting Bracket' -> aynı.
    Birden çok sözcük eşleşirse sondaki esas alınır (İngilizcede baş sözcük sondadır: 'LED Driver' -> Driver)."""
    whole = normalize_user_type(text)
    if whole is None or whole in TYPE_VOCABULARY:
        return whole
    found = None
    for word in re.findall(r"[A-Za-z]+", text or ""):
        key = norm_token(fold(word))
        if len(key) < 2:
            continue
        hit = _VOCAB.get(key) or _SYNONYMS.get(key)
        if hit and hit not in _SCAN_SKIP:
            # "Schottky Barrier Diode": sondaki genel "Diode" önceki özel diyot türünü silmesin.
            if not (hit == "Diode" and found in DIODE_TYPES):
                found = hit
    return found or whole


# Açıklama kuralı: sözcük -> (tür, sınıf). Sözcükler büyük harf, açıklama sözcüklere bölünerek karşılaştırılır.
DESCRIPTION_RULES = {
    "Capacitor": (("CAP", "CAPS", "CAPACITOR", "MLCC", "TANTALUM", "ELECTROLYTIC"), "passive"),
    "Resistor": (("RES", "RESISTOR", "RESISTANCE"), "passive"),
    "Inductor": (("IND", "INDUCTOR", "CHOKE"), "passive"),
    "FerriteBead": (("FERRITE", "BEAD"), "passive"),
    "Diode": (("DIODE", "RECTIFIER"), "passive"),
    "Zener-Diode": (("ZENER",), "passive"),
    "Schottky-Diode": (("SCHOTTKY",), "passive"),
    "TVS-Diode": (("TVS",), "passive"),
    "LED": (("LED",), "discrete"),
    "Crystal": (("XTAL", "CRYSTAL"), "discrete"),
    "Fuse": (("FUSE", "POLYFUSE"), "discrete"),
    "Relay": (("RELAY",), "discrete"),
    "Transistor": (("TRANSISTOR", "MOSFET", "BJT", "NPN", "PNP"), "discrete"),
    "Connector": (("CONN", "CONNECTOR", "HEADER", "HDR", "SOCKET", "RECEPTACLE"), "connector"),
    "TestPoint": (("TESTPOINT",), "test_point"),
}
_RULE_WORDS = {w: t for t, (words, _cat) in DESCRIPTION_RULES.items() for w in words}
# Bu sözcükler varsa açıklama bir entegreyi anlatıyor olabilir ("LED DRIVER", "CAP SENSE CONTROLLER"): kural yok.
_IC_WORDS = {"IC", "DRIVER", "CONTROLLER", "REGULATOR", "LDO", "CONVERTER", "AMP", "AMPLIFIER", "OPAMP",
             "COMPARATOR", "MCU", "MICROCONTROLLER", "ADC", "DAC", "MUX", "MULTIPLEXER", "SENSOR", "TRANSCEIVER",
             "PHY", "FPGA", "MEMORY", "EEPROM", "FLASH", "LOGIC", "GATE", "BUFFER", "OSCILLATOR", "OSC", "SUPERVISOR",
             "ISOLATOR", "OPTOCOUPLER", "MODULE", "ARRAY", "NETWORK"}
# Refdes öneki -> beklenen tür (kural ile önek aynı türü gösteriyorsa öneri kesindir).
_PREFIX_TYPES = {"C": "Capacitor", "R": "Resistor", "L": "Inductor", "IND": "Inductor", "FB": "FerriteBead",
                 "D": "Diode", "ZD": "Zener-Diode", "T": "TestPoint",
                 "LED": "LED", "Y": "Crystal", "X": "Crystal", "F": "Fuse", "RLY": "Relay", "Q": "Transistor",
                 "J": "Connector", "P": "Connector", "CN": "Connector", "K": "Connector", "KN": "Connector", "TP": "TestPoint"}


DIODE_TYPES = {"Diode", "Zener-Diode", "Schottky-Diode", "TVS-Diode"}


def _same_family(prefix_type: str | None, type_name: str) -> bool:
    """Refdes öneki türle uyuşuyor mu? D öneki bütün diyot türleriyle uyuşur (D + ZENER = Zener-Diode);
    ZD öneki yalnız zener ve genel diyotla."""
    if prefix_type is None:
        return False
    if prefix_type == type_name:
        return True
    if prefix_type == "Diode":
        return type_name in DIODE_TYPES
    return prefix_type == "Zener-Diode" and type_name == "Diode"


@dataclass(frozen=True)
class RuleMatch:
    type: str
    category: str
    word: str
    prefix_agrees: bool


def description_rule(comp) -> RuleMatch | None:
    """Açıklamadan modelsiz tür: tek bir türü gösteren sözcük varsa ve entegre sözcüğü yoksa."""
    words = re.findall(r"[A-Z]+", fold(comp.description or "").upper())
    if not words or _IC_WORDS & set(words):
        return None
    hits = {(_RULE_WORDS[w], w) for w in words if w in _RULE_WORDS}
    types = {t for t, _w in hits}
    if len(types) > 1 and types <= DIODE_TYPES:
        # "DIODE ZENER 5V1": genel "Diode" ile tek bir özel diyot türü birlikteyse özel tür geçerlidir.
        specific = types - {"Diode"}
        if len(specific) == 1:
            types = specific
            hits = {h for h in hits if h[0] in specific}
    if len(types) != 1:
        return None
    (type_name,) = types
    word = next(w for t, w in sorted(hits))
    return RuleMatch(type_name, DESCRIPTION_RULES[type_name][1], word,
                     _same_family(_PREFIX_TYPES.get(refdes_prefix(comp.refdes)), type_name))


def _rule_inference(comp, rule: RuleMatch, extra: str | None = None) -> "TypeInference":
    reason = (f"açıklamada '{rule.word}' geçiyor" + (f", refdes öneki {refdes_prefix(comp.refdes)}"
                                                      if rule.prefix_agrees else "") + " (kod kuralı)")
    if extra:
        reason += f"; {extra}"
    return TypeInference(comp.refdes, rule.type, "high" if rule.prefix_agrees else "medium", reason, True,
                         category=rule.category, source=TYPE_FROM_DESCRIPTION)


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


def apply_category(board: LoadedBoard, refdes: str, category: str | None, patterns: Patterns) -> None:
    """Kullanıcının seçtiği sınıfı (entegre/pasif/ayrık/konnektör/test noktası) yazar; ``None`` kuralların
    sınıflandırmasına döner. Seçilen sınıf tür ve önek kurallarının önündedir."""
    comp = board.netlist.components[refdes]
    comp.category_user = category if category in ("ic", "passive", "discrete", "connector", "test_point") else None
    board.classes[refdes] = classify_component(comp, patterns, board.matches[refdes].status == "found")


@dataclass
class TypeInference:
    refdes: str
    type: str | None
    confidence: str | None
    reason: str | None
    accepted: bool
    note: str | None = None   # reddedilme gerekçesi (Türkçe)
    category: str | None = None   # modelin bildirdiği sınıf (CATEGORIES)
    source: str = TYPE_FROM_MODEL  # öneriyi kim yaptı: model | description (kod kuralı) | user
    model_type: str | None = None  # modelin yazdığı tür, listedeki ada çevrildiyse ('Ceramic Capacitor')


def candidates(board: LoadedBoard) -> list[str]:
    """Türü tamamlanabilecek parçalar: dizili, türü yok ve MPN ya da açıklaması var (DNP parçalar yapay zekâya
    sorulmaz; analizde yalnız "dizilmeyen komşu" olarak geçerler)."""
    comps = board.netlist.components
    return [r for r in board.untyped() if comps[r].populated and (comps[r].mpn or comps[r].description)]


def rule_suggestions(board: LoadedBoard) -> dict[str, "TypeInference"]:
    """Açıklama kuralının kesin (refdes öneki de aynı türü gösteren) önerileri; bunlar modele sorulmaz."""
    out = {}
    for refdes in candidates(board):
        rule = description_rule(board.netlist.components[refdes])
        if rule and rule.prefix_agrees:
            out[refdes] = _rule_inference(board.netlist.components[refdes], rule)
    return out


def type_conflicts(board: LoadedBoard) -> dict[str, "TypeInference"]:
    """Netlist türü açıklamayla çelişen dizili parçalar (kullanıcı bildirimi 2026-11-08: C22, açıklama
    "CAP,330PF…", netlist türü "Logic"; türü dolu olduğu için hiç önerilmiyordu). Yalnız açıklama kuralı ile
    refdes öneki aynı türü gösterdiğinde (C + CAP) öneri yapılır; kendiliğinden uygulanmaz."""
    out = {}
    for refdes, comp in board.netlist.components.items():
        if not comp.populated or not comp.type or comp.type_source != TYPE_FROM_NETLIST:
            continue
        rule = description_rule(comp)
        if not rule or not rule.prefix_agrees:
            continue
        if rule.type in (comp.type, canonical_type(comp.type)):
            continue
        if rule.type in DIODE_TYPES and canonical_type(comp.type) in DIODE_TYPES:
            continue      # netlist "Diode", açıklama "ZENER": çelişki değil, aynı aile
        out[refdes] = _rule_inference(comp, rule, f"netlist türü '{comp.type}' açıklamayla çelişiyor")
    return out


def inference_requests(board: LoadedBoard, skip: set[str] | None = None) -> list[dict]:
    """Modele gidecek kayıtlar. MPN ve açıklaması da olmayan parçalar sorulmaz (çıkarım yapılamaz);
    ``skip`` (kuralla kesinleşen parçalar) da sorulmaz."""
    out = []
    for refdes in candidates(board):
        if skip and refdes in skip:
            continue
        comp = board.netlist.components[refdes]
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
                         apply: bool = True, skip: set[str] | None = None) -> list[TypeInference]:
    """Model cevabını doğrular; ``apply`` ise geçerli önerileri parçalara yazar ve sınıflandırmayı yeniler.
    ``apply=False``: yalnız öneri listesi döner (arayüzde kullanıcı tek tek onaylar).

    Geçerlilik koşulları: refdes istenmiş olmalı, tür boş ve "Unknown" olmamalı. Tür serbesttir: listede
    karşılığı varsa (eş anlamlılar dahil) listedeki ad, yoksa modelin yazdığı ad kullanılır.
    """
    asked = {r["refdes"] for r in inference_requests(board, skip)}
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
        canonical = canonical_type(raw_type)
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
                                     category=category, model_type=raw_type if raw_type != canonical else None))
    for refdes in sorted(asked - seen):
        results.append(TypeInference(refdes, None, None, None, False, "cevapta yok"))
    return results


def run_type_inference(board: LoadedBoard, client, patterns: Patterns, batch_size: int = 40,
                       report=None, token=None, apply: bool = True) -> tuple[list[TypeInference], list[str]]:
    """Türü bilinmeyen parçaları tamamlar; ``apply`` ise geçerli önerileri uygular (arayüz ``apply=False``
    ile çağırır, kullanıcı önerileri tek tek onaylar).

    1. Açıklama kuralı refdes önekiyle örtüşüyorsa (C + CAP) öneri koddan gelir, parça modele sorulmaz.
    2. Kalanlar gruplar hâlinde modele sorulur.
    3. Modelin emin olmadığı / cevap vermediği parçada açıklama kuralı (önek örtüşmese de) kullanılır.

    (sonuçlar, hata mesajları) döndürür. Bir grubun hatası diğer grupları durdurmaz.
    """
    from .llm.client import JSONParseError, LLMError, parse_json_response

    comps = board.netlist.components
    rules = rule_suggestions(board)
    requests = inference_requests(board, skip=set(rules))
    batches = [requests[i:i + batch_size] for i in range(0, len(requests), batch_size)]
    results: list[TypeInference] = list(rules.values())
    errors: list[str] = []
    for i, batch in enumerate(batches):
        if token is not None and token.cancelled:
            break
        if report:
            report(i, len(batches), f"Tür tamamlama: grup {i + 1}/{len(batches)}")
        asked = {r["refdes"] for r in batch}
        try:
            answer = client.chat(type_inference_prompt(batch), json_mode=True)
            response = parse_json_response(answer.content)
        except (LLMError, JSONParseError) as exc:
            errors.append(f"Grup {i + 1}: {exc}")
            results.extend(TypeInference(r, None, None, None, False, "cevap alınamadı") for r in sorted(asked))
            continue
        items = [it for it in response.get("types", []) if isinstance(it, dict) and it.get("refdes") in asked]
        results.extend(r for r in apply_inferred_types(board, {"types": items}, patterns, apply=False,
                                                       skip=set(rules))
                       if r.refdes in asked)
    final: list[TypeInference] = []
    for r in results:
        rule = description_rule(comps[r.refdes]) if r.refdes in comps and r.source == TYPE_FROM_MODEL else None
        if rule and not r.accepted:
            r = _rule_inference(comps[r.refdes], rule, f"yapay zekâ: {r.note}")
        elif rule and r.type != rule.type:
            r.reason = ((r.reason + "; ") if r.reason else "") + f"açıklama kuralına göre {rule.type}"
        final.append(r)
    if apply:
        for r in final:
            if r.accepted:
                apply_type(board, r.refdes, r.type, r.source, patterns, r.category)
    if report:
        report(len(batches), len(batches), "Tür tamamlama bitti")
    return final, errors
