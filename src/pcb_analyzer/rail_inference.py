"""Ray onayına yapay zekâ önerisi (SPEC 5 Adım 1, kullanıcı isteği 2026-10-13).

Kod tespitinin (ad deseni, net sınıfı, pin bilgisi) kaçırdığı besleme/ground net'lerini modele
sordurur. İsteğe bağlıdır ve kullanıcı düğmeye basınca çalışır. Modele her net için kısa bir
profil gider: ad, net sınıfı, bağlı entegre pinleri (datasheet pin adlarıyla) ve pasif türü
sayıları. Öneriler listeye **işaretsiz** eklenir, kararı kullanıcı verir. Ad deseni veya net
sınıfıyla zaten işaretli gelen net'ler ve çizim programının verdiği otomatik adlar (``$11N6624``,
``N$12``) sorulmaz (kullanıcı kararı, 2026-12-29).
"""
from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass

from .loading import LoadedBoard
from .netlist.classify import IC
from .rails import (
    GROUND, KIND_LABELS, MAIN, NEGATIVE, POSITIVE, RailCandidate, _pin_sort_key, default_ground_kind,
    parse_voltage, strip_hierarchy,
)

MODEL_SOURCE = "model"
SUGGESTED_KINDS = (POSITIVE, NEGATIVE, GROUND)
CONFIDENCE_LABELS = {"low": "düşük", "medium": "orta", "high": "yüksek"}
MAX_PINS_IN_PROFILE = 10
_AUTO_NAME = re.compile(r"^(\$.*|[nN]\$\d+|(?i:net)-?\(.*|(?i:net)\d+|Net[A-Z]+\d+_\w+|[nN]\d{3,}|(?i:xsig)\d+|(?i:unnamed).*)$")


def is_auto_name(net: str) -> bool:
    """Çizim programının verdiği, anlam taşımayan ad: "$11N6624", "/N$13935", "Net-(U1-Pad3)", "NetU1_5"."""
    return any(_AUTO_NAME.match(n) for n in (net.strip().lstrip("/"), strip_hierarchy(net)))

SYSTEM_RAILS = """You are an expert in electrical/electronic board TEST DESIGN. From a netlist summary, find \
nets that are most likely POWER SUPPLY rails (positive or negative) or GROUND, although their names did not \
match the usual patterns.

Evidence to weigh: datasheet pin names of connected ICs (VCC, VDD, V+, V-, VEE, GND, VSS, VIN, VOUT of a \
regulator), many decoupling capacitors to ground, ferrite beads/inductors in series with a supply, many ICs \
on one net, net class, voltage hints in the name (3V3, P5V, VCC_IO). A reference voltage (VREF) or a \
regulator feedback/enable net is NOT a rail unless it powers ICs.

Rules: list ONLY nets you consider rails; omit signal nets. Use only the given net names. Do not invent \
voltages: give nominal_voltage only when the name or a regulator output makes it clear, else null. \
Write "reason" in TURKISH, short, citing the evidence (refdes.pin). Output ONLY JSON."""


@dataclass
class RailSuggestion:
    net: str
    kind: str | None
    nominal_voltage: float | None
    confidence: str | None
    reason: str | None
    accepted: bool
    note: str | None = None      # reddedilme gerekçesi (Türkçe)

    def label(self) -> str:
        conf = CONFIDENCE_LABELS.get(self.confidence or "", "")
        text = f"Model: {KIND_LABELS[self.kind].lower()}" + (f" ({conf} güven)" if conf else "")
        return text + (f" — {self.reason}" if self.reason else "")


def net_profiles(board: LoadedBoard, candidates: list[RailCandidate]) -> list[dict]:
    """Modele sorulacak net'ler: ad deseni/net sınıfıyla işaretli gelmeyen, gerçek bir adı
    olan (otomatik ad değil) ve en az iki dizili parçaya bağlı olanlar."""
    settled = {c.net for c in candidates if c.checked and {"name_regex", "net_class"} & set(c.detected_by)}
    netlist = board.netlist
    out = []
    for net in sorted(netlist.nets.values(), key=lambda n: n.name):
        if net.name in settled or is_auto_name(net.name):
            continue
        members = [(r, p) for r, p in net.members if netlist.components[r].populated]
        if len(members) < 2:
            continue
        ic_pins, passives = [], Counter()
        for refdes, pin_no in sorted(members, key=lambda m: _pin_sort_key(f"{m[0]}.{m[1]}")):
            if board.category(refdes) == IC:
                ds = board.datasheet_for(refdes)
                ds_pin = next((p for p in ds.pins if p.number == pin_no), None) if ds else None
                ic_pins.append(f"{refdes}.{pin_no}" + (f" ({ds_pin.name})" if ds_pin and ds_pin.name else ""))
            else:
                passives[netlist.components[refdes].type or board.category(refdes)] += 1
        profile = {"net": net.name, "class": net.net_class, "connections": len(members),
                   "ic_pins": ic_pins[:MAX_PINS_IN_PROFILE], "other_parts": dict(passives)}
        if len(ic_pins) > MAX_PINS_IN_PROFILE:
            profile["more_ic_pins"] = len(ic_pins) - MAX_PINS_IN_PROFILE
        out.append({k: v for k, v in profile.items() if v not in (None, [], {})})
    return out


def rail_inference_messages(profiles: list[dict]) -> list[dict]:
    task = {
        "task": "Which of these nets are power supply rails or ground?",
        "allowed_types": list(SUGGESTED_KINDS),
        "response_format": {"rails": [{"net": "<net name exactly as given>", "type": "positive_supply",
                                       "nominal_voltage": None, "confidence": "low|medium|high",
                                       "reason": "<Türkçe kısa gerekçe>"}]},
        "nets_to_classify": profiles,
    }
    return [{"role": "system", "content": SYSTEM_RAILS},
            {"role": "user", "content": json.dumps(task, ensure_ascii=False)}]


def parse_suggestions(response: dict, asked: set[str]) -> list[RailSuggestion]:
    """Model cevabını doğrular: sorulmuş net, izinli tür, sayı veya boş gerilim."""
    items = response.get("rails") if isinstance(response, dict) else None
    out: list[RailSuggestion] = []
    seen: set[str] = set()
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        net = str(item.get("net") or "")
        kind = str(item.get("type") or "")
        conf = str(item.get("confidence") or "").lower()
        conf = conf if conf in CONFIDENCE_LABELS else None
        reason = item.get("reason") if isinstance(item.get("reason"), str) else None
        volt = item.get("nominal_voltage")
        voltage = float(volt) if isinstance(volt, (int, float)) and not isinstance(volt, bool) else None
        if net not in asked or net in seen:
            out.append(RailSuggestion(net, None, None, conf, reason, False, "sorulmayan veya tekrarlanan net"))
            continue
        seen.add(net)
        if kind not in SUGGESTED_KINDS:
            out.append(RailSuggestion(net, None, None, conf, reason, False, "geçersiz tür"))
            continue
        if kind == GROUND:
            voltage = 0.0
        out.append(RailSuggestion(net, kind, voltage, conf, reason, True))
    return out


def run_rail_inference(board: LoadedBoard, candidates: list[RailCandidate], client, batch_size: int = 100,
                       report=None, token=None) -> tuple[list[RailSuggestion], list[str]]:
    """Net profillerini gruplar hâlinde sorar. (öneriler, hata mesajları) döndürür; bir grubun hatası diğerlerini durdurmaz."""
    from .llm.client import JSONParseError, LLMError, parse_json_response

    profiles = net_profiles(board, candidates)
    batches = [profiles[i:i + batch_size] for i in range(0, len(profiles), batch_size)]
    suggestions: list[RailSuggestion] = []
    errors: list[str] = []
    for i, batch in enumerate(batches):
        if token is not None and token.cancelled:
            break
        if report:
            report(i, len(batches), f"Ray önerisi: grup {i + 1}/{len(batches)}")
        try:
            answer = client.chat(rail_inference_messages(batch), json_mode=True)
            response = parse_json_response(answer.content)
        except (LLMError, JSONParseError) as exc:
            errors.append(f"Grup {i + 1}: {exc}")
            continue
        suggestions.extend(parse_suggestions(response, {p["net"] for p in batch}))
    if report:
        report(len(batches), len(batches), "Ray önerisi bitti")
    return suggestions, errors


def apply_suggestions(board: LoadedBoard, candidates: list[RailCandidate],
                      suggestions: list[RailSuggestion]) -> list[RailCandidate]:
    """Kabul edilen önerileri listeye işler ve yeni listeyi döndürür (girdi değiştirilmez).

    - Listede olan net: tespit kaynağına "model" eklenir, model notu yazılır; "Elenenler"deyse ana
      listeye alınır. İşaret durumu ve kullanıcının seçtiği tür değişmez; tür farklıysa uyarı eklenir.
    - Listede olmayan net: modelin türüyle **işaretsiz** yeni satır.
    """
    import copy
    out = [copy.deepcopy(c) for c in candidates]
    by_net = {c.net: c for c in out}
    for s in suggestions:
        if not s.accepted:
            continue
        cand = by_net.get(s.net)
        if cand is None:
            cand = _new_candidate(board, s)
            out.append(cand)
            by_net[s.net] = cand
            continue
        if MODEL_SOURCE not in cand.detected_by:
            cand.detected_by.append(MODEL_SOURCE)
        cand.model_note = s.label()
        cand.section = MAIN
        if s.kind != cand.kind:
            note = f"model {KIND_LABELS[s.kind].lower()} diyor, satırdaki tür {KIND_LABELS[cand.kind].lower()}"
            cand.warning = f"{cand.warning}; {note}" if cand.warning else note
    return out


def _new_candidate(board: LoadedBoard, s: RailSuggestion) -> RailCandidate:
    net = board.netlist.nets[s.net]
    ic_pins = sorted((f"{r}.{p}" for r, p in net.members
                      if board.netlist.components[r].populated and board.category(r) == IC), key=_pin_sort_key)
    voltage = s.nominal_voltage if s.nominal_voltage is not None else parse_voltage(s.net)
    return RailCandidate(
        net=s.net, kind=s.kind, nominal_voltage=voltage,
        ground_kind=default_ground_kind(s.net) if s.kind == GROUND else None,
        ic_count=len({p.split(".")[0] for p in ic_pins}), ic_pins=ic_pins,
        detected_by=[MODEL_SOURCE], checked=False, section=MAIN, model_note=s.label(),
    )
