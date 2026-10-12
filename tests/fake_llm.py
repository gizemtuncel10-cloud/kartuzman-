"""Sahte üretici: istemi okuyup geçerli (veya bilerek hatalı) cevap üretir. Gerçek model yerine testlerde."""
from __future__ import annotations

import json


def _user(messages):
    for m in messages:
        if m["role"] == "user":
            try:
                return json.loads(m["content"])
            except json.JSONDecodeError:
                continue
    return {}


def block_answer(task: dict) -> dict:
    block = task["block"]
    discs = block.get("discrepancies", [])
    first = block["components"][0]
    net = next((p[1] for c in block["components"] for p in c["pins"] if p[1] and not p[2]), None)
    tk = {"expected_measurements": [], "fault_hints": [{"symptom": "Çıkış yok", "possible_causes": [first["refdes"]],
                                                        "check_order": ["Beslemeyi ölç"], "basis": "inferred"}],
          "inaccessible_critical_nets": [], "dnp_impact": [], "power_tree": []}
    if net:
        tk["expected_measurements"].append({"net": net, "condition": "çalışırken", "expected": "sinyal var",
                                            "basis": "netlist"})
    for d in task.get("dnp_neighbors", []):
        tk["dnp_impact"].append({"refdes": d["refdes"], "effect": "dizilmediği için yük yok"})
    if block["kind"] == "power" and block["supply_rails"]:
        tk["power_tree"].append({"rail": block["supply_rails"][0], "source": first["refdes"],
                                 "expected_voltage": None, "tolerance": None})
    return {
        "block_id": block["block_id"], "name": f"Blok {block['block_id']}", "function": "Sentetik işlev",
        "summary": "Sentetik özet", "signal_flow": "Girişten çıkışa",
        "claims": [{"text": f"{first['refdes']} blokta", "basis": "netlist", "refs": [first["refdes"]],
                    "confidence": "high"}],
        "components": [{"refdes": r, "role": "rol", "key_specs": {}, "expected_operation": "çalışır",
                        "confidence": "medium"} for r in task["required_components"]],
        "pin_functions": [{"refdes": p.split(".")[0], "pin": p.split(".")[1], "effective_function": "gerçek işlev",
                           "discrepancy_id": d["id"]} for d in discs for p in d["pins"]],
        "discrepancy_decisions": [{"id": d["id"], "model_decision": "netlist_trusted", "reasoning": "netlist esas",
                                   "confidence": "medium", "needs_human_check": True, "severity": "medium"}
                                  for d in discs],
        "test_knowledge": tk,
    }


def answer(messages, model="good"):
    task = _user(messages)
    if "components_to_describe" in task:
        return {"components": [{"refdes": r, "role": "pasif", "expected_operation": "çalışır",
                                "confidence": "low"} for r in task["components_to_describe"]]}
    if "block" in task:
        return block_answer(task)
    if "board" in task:
        blocks = task["board"]["blocks"]
        return {k: f"Kartta {len(blocks)} blok var: " + ", ".join(b["block_id"] for b in blocks)
                for k in ("executive", "technical", "power_architecture", "signal_chain", "interfaces",
                          "test_considerations", "risks")}
    return {"ok": True}


def responder(messages, model):
    """MockLLMServer için. Model adı davranışı seçer:
    good      : her zaman geçerli
    flaky     : her konuşmanın ilk cevabında uyumsuzluk kararları eksik (düzeltme turu gerekir)
    hallucin  : her zaman blokta olmayan parça uydurur (blok başarısız olmalı)
    fail_B02  : B02 bloğunda her zaman bozuk JSON
    """
    ans = answer(messages, model)
    is_correction = any(m["role"] == "user" and m["content"].startswith("Your JSON was rejected") for m in messages)
    task = _user(messages)
    if "block" in task:
        if model == "flaky" and not is_correction and task["block"].get("discrepancies"):
            ans["discrepancy_decisions"] = []
        if model == "hallucin":
            ans["components"].append({"refdes": "U999", "role": "uydurma", "expected_operation": "x",
                                      "confidence": "high"})
        if model == "fail_B02" and task["block"]["block_id"] == "B02":
            return "bozuk { json"
    return ans


class FakeResult:
    def __init__(self, content, finish="stop", prompt=100, completion=50, chars=300):
        self.content = content
        self.finish_reason = finish
        self.prompt_tokens = prompt
        self.completion_tokens = completion
        self.request_chars = chars

    @property
    def truncated(self):
        return self.finish_reason == "length"


class ScriptedClient:
    """Sıradaki cevapları sırayla döndüren istemci (HTTP'siz birim testleri için)."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def chat(self, messages, json_mode=True, max_tokens=None):
        self.calls.append(messages)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item
