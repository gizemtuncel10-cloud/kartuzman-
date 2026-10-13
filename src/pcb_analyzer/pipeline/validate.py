"""Kod doğrulama skoru (SPEC 5 Adım 5). Model kullanılmaz; 0-10 arası.

Bileşenler (ağırlık):
  - refs_valid (0.40): iddiaların, ölçümlerin ve pin işlevlerinin bahsettiği refdes / REF.PIN / net'ler kartta var mı
  - connections_valid (0.20): "netlist" dayanaklı iddialarda bir pin ile bir net birlikte geçiyorsa pin gerçekten o net'te mi
  - claims_with_refs (0.10): her iddiada en az bir kaynak var mı
  - component_coverage (0.10): bloğun zorunlu parçalarının (entegre, konnektör) yorumu var mı
  - decision_coverage (0.10): bloğun her uyumsuzluğuna karar verilmiş mi
  - schema_valid (0.10): cevap şemaya uyuyor mu
Başarısız blok 0 alır.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..loading import LoadedBoard
from ..netlist.classify import CONNECTOR, DISCRETE, IC
from .block_schema import BLOCK_RESPONSE_SCHEMA, schema_errors

WEIGHTS = {"refs_valid": 0.40, "connections_valid": 0.20, "claims_with_refs": 0.10,
           "component_coverage": 0.10, "decision_coverage": 0.10, "schema_valid": 0.10}
_PIN_REF = re.compile(r"^([A-Za-z]+\d+[A-Za-z]*)\.(\S+)$")


@dataclass
class CodeScore:
    score: float
    parts: dict[str, float]
    problems: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"score": round(self.score, 2), "parts": {k: round(v, 3) for k, v in self.parts.items()},
                "problems": self.problems[:30]}


def _ratio(good: int, total: int) -> float:
    return 1.0 if total == 0 else good / total


def code_validation_score(board: LoadedBoard, block, block_discrepancy_ids: list[str],
                          response: dict | None) -> CodeScore:
    if not response:
        return CodeScore(0.0, {k: 0.0 for k in WEIGHTS}, ["blok başarısız / cevap yok"])
    nl = board.netlist
    problems: list[str] = []

    def ref_ok(ref: str) -> bool:
        if ref in nl.components or ref in nl.nets or ref in block_discrepancy_ids:
            return True
        m = _PIN_REF.match(ref)
        return bool(m and m.group(1) in nl.components and m.group(2) in nl.components[m.group(1)].pin_map())

    refs: list[str] = []
    claims = response.get("claims") or []
    for c in claims:
        refs.extend(c.get("refs") or [])
    tk = response.get("test_knowledge") or {}
    for key in ("expected_measurements", "inaccessible_critical_nets"):
        refs.extend(item.get("net") for item in tk.get(key, []) if item.get("net"))
    for p in response.get("pin_functions") or []:
        refs.append(f"{p.get('refdes')}.{p.get('pin')}")
    bad = [r for r in refs if not ref_ok(str(r))]
    problems += [f"kartta yok: {r}" for r in bad[:15]]

    conn_total = conn_ok = 0
    for c in claims:
        if c.get("basis") != "netlist":
            continue
        crefs = c.get("refs") or []
        pins = [m for m in (_PIN_REF.match(str(r)) for r in crefs) if m]
        nets = [r for r in crefs if r in nl.nets]
        if len(pins) == 1 and len(nets) == 1:
            conn_total += 1
            comp = nl.components.get(pins[0].group(1))
            pin = comp.pin_map().get(pins[0].group(2)) if comp else None
            if pin is not None and pin.net == nets[0]:
                conn_ok += 1
            else:
                problems.append(f"bağlantı iddiası tutmuyor: {pins[0].group(0)} - {nets[0]}")

    required = {r for r in block.components if board.category(r) in (IC, DISCRETE, CONNECTOR)}
    described = {c.get("refdes") for c in response.get("components") or []}
    missing = sorted(required - described)
    if missing:
        problems.append("yorumu olmayan: " + ", ".join(missing[:10]))
    decided = {d.get("id") for d in response.get("discrepancy_decisions") or []}
    undecided = sorted(set(block_discrepancy_ids) - decided)
    if undecided:
        problems.append("kararsız uyumsuzluk: " + ", ".join(undecided))
    schema_ok = not schema_errors(response, BLOCK_RESPONSE_SCHEMA, limit=1)

    parts = {
        "refs_valid": _ratio(len(refs) - len(bad), len(refs)),
        "connections_valid": _ratio(conn_ok, conn_total),
        "claims_with_refs": _ratio(sum(1 for c in claims if c.get("refs")), len(claims)),
        "component_coverage": _ratio(len(required) - len(missing), len(required)),
        "decision_coverage": _ratio(len(block_discrepancy_ids) - len(undecided), len(block_discrepancy_ids)),
        "schema_valid": 1.0 if schema_ok else 0.0,
    }
    if not claims:
        parts["claims_with_refs"] = 0.0
        problems.append("hiç iddia yok")
    score = 10.0 * sum(WEIGHTS[k] * v for k, v in parts.items())
    return CodeScore(score, parts, problems)
