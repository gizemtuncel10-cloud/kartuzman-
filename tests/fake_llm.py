"""Sahte üretici: istemi okuyup geçerli (veya bilerek hatalı) cevap üretir. Gerçek model yerine testlerde."""
from __future__ import annotations

import json


def _user(messages):
    for m in reversed(messages):   # son JSON görev (sohbette önceki sorular düz metindir)
        if m["role"] == "user":
            try:
                task = json.loads(m["content"])
            except json.JSONDecodeError:
                continue
            if isinstance(task, dict):
                return task
    return {}


def component_answer(refdes: str, block: dict) -> dict:
    """Datasheet'li entegrede pin değerlendirmesi ve çalışma sınırı da yazar; kazancı code_analysis'ten alır."""
    entry = {"refdes": refdes, "role": "rol", "key_specs": {}, "expected_operation": "çalışır", "confidence": "medium"}
    comp = next(c for c in block["components"] if c["refdes"] == refdes)
    ds = next((d for d in block.get("datasheets", []) if d["mpn"] == comp.get("datasheet")), None)
    if comp["category"] == "ic" and ds:
        board_pins = {p[0] for p in comp["pins"]}
        entry["pin_checks"] = [{"pin": p["pin"], "expected": f"{p.get('name')}: {p.get('function', 'datasheet')}",
                                "status": "ok", "note": None} for p in ds.get("pins", []) if p["pin"] in board_pins]
        supply = [f"{refdes}.{p['pin']}" for p in ds.get("pins", []) if p.get("name") == "V+" and p["pin"] in board_pins]
        entry["operating_limits"] = [{"parameter": "Besleme gerilimi", "pins": supply, "min": None, "typ": None,
                                      "max": None, "unit": "V", "condition": None, "board_value": None,
                                      "within_limits": None, "source": "datasheet"}]
    for ch in block.get("code_analysis", {}).get(refdes, {}).get("opamp_channels", []):
        entry["key_specs"][f"kazanç {ch['channel'] or ''}".strip()] = ch["gain"]
    return entry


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
        "components": [component_answer(r, block) for r in task["required_components"]],
        "pin_functions": [{"refdes": p.split(".")[0], "pin": p.split(".")[1], "effective_function": "gerçek işlev",
                           "discrepancy_id": d["id"]} for d in discs for p in d["pins"]],
        "discrepancy_decisions": [{"id": d["id"], "model_decision": "netlist_trusted", "reasoning": "netlist esas",
                                   "confidence": "medium", "needs_human_check": True, "severity": "medium"}
                                  for d in discs],
        "test_knowledge": tk,
    }


CRITERIA = ["accuracy", "datasheet_usage", "discrepancies", "coverage", "usefulness", "schema_validity"]


def judge_answer(task: dict, model: str) -> dict:
    base = 3 if model == "harsh" else 8
    evals = []
    for cand in task["candidates"]:
        analysis = cand["analysis"]
        # Yanlış bağlantı iddiası olan aday doğrulukta düşük alır (iyi hakem fark eder).
        wrong = any("yanlış bağlantı" in c["text"] for c in analysis.get("claims", []))
        scores = {k: {"score": (2 if wrong and k == "accuracy" and model != "harsh" else base),
                      "evidence": f"{analysis['block_id']} incelendi"} for k in CRITERIA}
        evals.append({"candidate": cand["label"], "scores": scores, "comment": "sentetik değerlendirme"})
    return {"evaluations": evals}


def review_answer(task: dict) -> dict:
    """Tasarım kontrolü: her soruya cevap; kanıttaki ilk refdes'i bulguya yazar."""
    out = []
    for q in task["questions"]:
        refs = []
        for c in task["scope"].get("components", []) if task.get("report_other_issues") is not None else []:
            if c.get("category") == "ic":
                refs.append(c["refdes"])           # tüm sorular modelle: kapsamdaki entegreler
        for item in q.get("evidence", []):
            for key in ("ic", "regulator", "converter", "opamp", "device", "connector"):
                if isinstance(item.get(key), dict) and item[key].get("refdes"):
                    refs.append(item[key]["refdes"])
        out.append({"id": q["id"], "status": "kismen" if refs else "degerlendirilemedi",
                    "reasoning": f"{task['scope'].get('block_id', 'kart')} için sentetik değerlendirme",
                    "findings": [{"text": "datasheet önerisiyle karşılaştırıldı", "refs": refs[:2]}] if refs else []})
    body = {"answers": out}
    if task.get("report_other_issues") and task["scope"].get("components"):
        first = task["scope"]["components"][0]["refdes"]
        body["other_issues"] = [{"kind": "diğer", "text": f"{first}: sentetik uyumsuzluk", "refs": [first],
                                 "datasheet_claim": "datasheet", "netlist_evidence": "netlist",
                                 "reasoning": "sentetik", "severity": "low"}]
    return body


def answer(messages, model="good"):
    task = _user(messages)
    if "questions" in task and "scope" in task:
        return review_answer(task)
    if "candidates" in task:
        return judge_answer(task, model)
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


def chat_answer(task: dict, model: str) -> str:
    """Sohbet sorusu: düz metin cevap (JSON değil)."""
    data = task["board_data"]
    lines = []
    for ref in data.get("not_found", []):
        lines.append(f"{ref} bu kartta yok.")
    for comp in data.get("components", []):
        pins = ", ".join(f"{comp['refdes']}.{p['pin']} -> {p['net']}" for p in comp["pins"])
        lines.append(f"{comp['refdes']} ({comp.get('type')}) bağlantıları: {pins}")
    for net in data.get("nets", []):
        lines.append(f"{net['net']} net'inde {net['connection_count']} bağlantı var.")
    for topic in data.get("topics", []):
        if topic["topic"] == "power":
            lines.append("Raylar: " + ", ".join(r["net"] for r in topic["verified_rails"]))
        elif topic["topic"] == "general":
            lines.append(f"Analize göre: {topic.get('executive')}")
    if model == "hallucin":
        lines.append("Ayrıca U999 entegresi de bu işe katılır.")
    return "\n".join(lines) or "Veride bu bilgi yok."


def rail_answer(task: dict, model: str) -> dict:
    """Ray önerisi: VREF'i pozitif (listede "olası" olarak var), adlı bir net olan CTRL_B'yi negatif besleme der."""
    asked = {n["net"] for n in task["nets_to_classify"]}
    rails = []
    if "VREF" in asked:
        rails.append({"net": "VREF", "type": "positive_supply", "nominal_voltage": 2.5, "confidence": "low",
                      "reason": "U3.3 ve U4.8'e gidiyor, C8 ile dekuplajlı"})
    if "CTRL_B" in asked:
        rails.append({"net": "CTRL_B", "type": "negative_supply", "nominal_voltage": None, "confidence": "medium",
                      "reason": "U2.5 şarj pompası çıkışı"})
    if model == "hallucin":
        rails += [{"net": "UYDURMA_NET", "type": "ground"}, {"net": "SIG_IN", "type": "muz"}]
    return {"rails": rails}


def responder(messages, model):
    """MockLLMServer için. Model adı davranışı seçer:
    good      : her zaman geçerli
    flaky     : her konuşmanın ilk cevabında uyumsuzluk kararları eksik (düzeltme turu gerekir)
    hallucin  : her zaman blokta olmayan parça uydurur (blok başarısız olmalı)
    fail_B02  : B02 bloğunda her zaman bozuk JSON
    wrongconn : geçerli ama gerçek olmayan bir pin-net bağlantısı iddia eder (kod skoru düşmeli)
    harsh     : hakem olarak her kritere 3 verir (tartışmalı blok oluşturmak için)
    nosum     : kart özeti isteklerine bozuk cevap verir
    """
    if "nets_to_classify" in _user(messages):
        return rail_answer(_user(messages), model)
    if "chat_question" in _user(messages):
        return chat_answer(_user(messages), model)
    if model == "nosum" and "board" in _user(messages):
        return "özet yazamadım"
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
        if model == "wrongconn":
            ref = task["required_components"][0]
            comp = next(c for c in task["block"]["components"] if c["refdes"] == ref)
            pin = comp["pins"][0][0]
            ans["claims"].append({"text": "yanlış bağlantı iddiası", "basis": "netlist",
                                  "refs": [f"{ref}.{pin}", "GND" if comp["pins"][0][1] != "GND" else "+5V"],
                                  "confidence": "high"})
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
