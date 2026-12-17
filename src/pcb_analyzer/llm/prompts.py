"""Üretici istemleri (SPEC 5 Adım 4, 7). Talimatlar İngilizce, değerler Türkçe istenir (kullanıcı kararı).

İstem sürümü değişirse kayıtlı ilerleme geçersiz sayılır (``PROMPT_VERSION``).
"""
from __future__ import annotations

import json

PROMPT_VERSION = "6"   # 5: çok çağrılı blok (parça çağrıları + blok çağrısı); 2: pin değerlendirmesi, çalışma sınırları; 3: DC gerilimler, regülatör, kontrol pinleri;
                       # 4: blok dışı karşı uçlar (interface_pins, connector_links); 6: interface_paths

SYSTEM_PRODUCER = """You are an expert in electrical/electronic board TEST DESIGN. You analyse one functional block \
of a circuit board at a time and write knowledge that a test engineer will use for fault analysis and new test design.

Hard rules:
1. Use ONLY the data given (netlist block, datasheets, discrepancy records, user-verified rails). Never invent part \
numbers, pins, nets, values or connections. If something is unknown, say so explicitly; do not guess silently.
2. Connectivity (pin -> net) is produced by code and is authoritative. Do NOT restate or rewrite pin-net lists.
3. Every claim must list in "refs" the refdes, "REFDES.PIN" or net names that support it.
4. "basis": "netlist" = directly visible in connectivity; "datasheet" = from a datasheet; "inferred" = your reasoning.
5. Datasheet JSONs were generated from PDFs by an AI and may be wrong (e.g. "NC" may mean Normally Closed, not \
"no connection"). For every discrepancy record decide netlist_trusted / datasheet_trusted / unresolved and explain why.
6. "user_verified_rails" were confirmed by a human engineer; treat them as facts.
7. fault_hints are always inferred; keep them practical (symptom -> causes -> what to measure first).
8. Be DETAILED for ICs: use the datasheet thoroughly (specs, every pin's electrical characteristics and required \
connection). "block.code_analysis" holds values computed by code from the netlist (op-amp configuration and \
gain, regulator output from the feedback divider, default level of control pins) and "block.dc_voltages" holds \
DC voltages solved from resistor dividers / pull resistors; use them, do not recompute differently, and point out \
if they look wrong. "block.interface_pins" lists, for each interface net, the pins OUTSIDE this block that the net \
reaches (with datasheet pin names); "block.interface_paths" continues an interface net through series parts \
OUTSIDE the block ("→ R12 (33R) → ADC_SCLK: U10.1 (SCLK)": series resistor/inductor/ferrite/0 ohm, a resistor ends \
the path and may be a series or pull resistor, capacitors are not crossed); "block.connector_links" lists \
connector-to-connector lines; use them to say \
where signals come from and go to, but do not analyse parts outside the block.
9. Write ALL free-text values in TURKISH. Keep JSON keys exactly as given in English.
10. Output ONLY one JSON object that follows the response template. No markdown, no commentary."""

SYSTEM_SUMMARY = """You are an expert in electrical/electronic board TEST DESIGN. You write a board-level summary \
from block-level analyses that were already produced. Use only the given data; do not invent parts, nets or values. \
Mention refdes and block ids where relevant. Write ALL values in TURKISH. Output ONLY one JSON object."""

BLOCK_TEMPLATE = {
    "block_id": "<same as input>",
    "name": "<short Turkish name of the block>",
    "function": "<what the block does, 1-2 sentences>",
    "summary": "<technical summary for a test engineer>",
    "signal_flow": "<how signals flow through the block, with refdes/net names>",
    "claims": [{"text": "<one checkable statement>", "basis": "netlist|datasheet|inferred",
                "refs": ["U4", "U4.6", "CTRL_B"], "confidence": "low|medium|high"}],
    "components": [{"refdes": "<refdes>", "role": "<role in this block>",
                    "key_specs": {"<spec>": "<value from datasheet/value field, e.g. kazanç, GBW, slew rate, "
                                            "offset, besleme aralığı, çıkış akımı>"},
                    "expected_operation": "<how it should behave when the board works; for amplifiers state the "
                                          "configuration and gain>",
                    "confidence": "low|medium|high",
                    "default_state": "<only for ICs with code_analysis control_pins: resulting default mode, "
                                     "e.g. 'IN = LOW -> S-D anahtarı kapalı (datasheet doğruluk tablosu)'; else null>",
                    "pin_checks": [{"pin": "<pin number>",
                                    "expected": "<how the datasheet says this pin must be connected/driven>",
                                    "status": "ok|mismatch|unclear",
                                    "note": "<what is on the board vs. expected; null if ok>"}],
                    "operating_limits": [{"parameter": "<e.g. Giriş gerilim aralığı, Besleme gerilimi, "
                                                        "Lojik HIGH eşiği, Mutlak maksimum giriş>",
                                          "pins": ["U3.2", "U3.3"], "min": -5.0, "typ": None, "max": 3.5,
                                          "unit": "V", "condition": "<e.g. VS = ±5 V or null>",
                                          "board_value": "<value present on this board, e.g. '+IN = VREF ≈ 2.5 V'>",
                                          "within_limits": True, "source": "datasheet|inferred"}]}],
    "pin_functions": [{"refdes": "<refdes>", "pin": "<pin>", "effective_function": "<real function on this board>",
                       "discrepancy_id": "<Dxxx or null>"}],
    "discrepancy_decisions": [{"id": "<Dxxx>", "model_decision": "netlist_trusted|datasheet_trusted|unresolved",
                               "reasoning": "<why>", "confidence": "low|medium|high",
                               "needs_human_check": True, "severity": "low|medium|high"}],
    "test_knowledge": {
        "expected_measurements": [{"net": "<net>", "condition": "<board state>", "expected": "<value/behaviour>",
                                   "basis": "<datasheet/netlist/inferred reason>"}],
        "fault_hints": [{"symptom": "<observable symptom>", "possible_causes": ["<cause with refdes>"],
                         "check_order": ["<first measurement>", "<next>"], "basis": "inferred"}],
        "inaccessible_critical_nets": [{"net": "<net without test point/connector access>", "reason": "<why critical>"}],
        "dnp_impact": [{"refdes": "<one of dnp_neighbors>", "effect": "<effect of not being populated>"}],
        "power_tree": [{"rail": "<rail net>", "source": "<refdes producing it or connector>",
                        "expected_voltage": 5.0, "tolerance": "<e.g. ±5% or null>"}],
    },
}


def _user(payload: dict) -> dict:
    return {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}


_IC_DETAIL_INSTRUCTIONS = [
    "For every IC that has a datasheet: pin_checks for each of its pins (for ICs with more than 32 pins, "
    "the 32 most important: supplies, references, analog inputs/outputs, control/enable/select). "
    "'expected' comes from the datasheet (Görevi / Bağlantı şekli / Elektriksel karakteristiği); compare "
    "with the actual board connection and set status ok / mismatch / unclear.",
    "For every IC that has a datasheet: operating_limits with min/typ/max numbers in base units (V, A, Hz) "
    "for at least supply range and input voltage range of each input pin group (e.g. input common-mode "
    "range, logic input thresholds, absolute maximum input). Use null for values the datasheet does not "
    "give; never invent numbers. within_limits compares with the board (user_verified_rails voltages), "
    "null if unknown.",
    "role, key_specs and expected_operation: concrete, using this board's connections (which nets/parts "
    "it drives or reads), the datasheet values and the datasheet notes (e.g. test engineering notes).",
]


def block_messages(block_payload: dict, verified_rails: list[dict], dnp_neighbors: list[dict],
                   required_components: list[str], optional_components: list[str],
                   component_notes: list[dict] | None = None) -> list[dict]:
    extra = []
    if component_notes is not None:
        extra = [
            "This block is analysed in several calls. The component entries were ALREADY written in earlier "
            "calls (see component_notes); write components: [] and fill all block-level fields using the "
            "whole block connectivity, the component_notes and the datasheets.",
            "datasheet_digests are short summaries of datasheets sent in full in the component calls.",
        ]
    task = {
        "task": "Analyse this block and fill the response template.",
        "instructions": [
            *extra,
            "components: write an entry for EVERY refdes in required_components; optional_components may be added.",
            *_IC_DETAIL_INSTRUCTIONS,
            "For amplifiers use block.code_analysis (configuration, gain, corner frequency) in key_specs and "
            "expected_operation.",
            "For regulators use block.code_analysis regulator (expected_output, match with the verified rail).",
            "For ICs with block.code_analysis control_pins: combine the default levels with the datasheet "
            "(truth table, enable polarity) and write default_state. Use block.dc_voltages for board_value in "
            "operating_limits and for expected_measurements.",
            "pin_functions: give effective_function for every pin referenced by a discrepancy record, plus any "
            "control/enable/select input pin whose function matters for testing.",
            "discrepancy_decisions: exactly one decision per discrepancy id in this block (none if there are none).",
            "power_tree: only if this block produces or distributes a supply rail.",
            "dnp_impact: only for parts listed in dnp_neighbors.",
            "Leave arrays empty when there is nothing reliable to say.",
        ],
        "user_verified_rails": verified_rails,
        "block": block_payload,
        "dnp_neighbors": dnp_neighbors,
        "required_components": required_components,
        "optional_components": optional_components,
        "response_template": BLOCK_TEMPLATE,
    }
    if component_notes is not None:
        task["component_notes"] = component_notes
    return [{"role": "system", "content": SYSTEM_PRODUCER}, _user(task)]


def component_batch_messages(block_payload: dict, verified_rails: list[dict], refs: list[str]) -> list[dict]:
    task = {
        "task": "Write role entries ONLY for the listed components of this block.",
        "instructions": [
            "The block connectivity is complete; use it to describe how each listed component is used on "
            "this board. Full datasheets are given for the listed components; datasheet_digests summarise "
            "the others.",
            *_IC_DETAIL_INSTRUCTIONS,
        ],
        "components_to_describe": refs,
        "user_verified_rails": verified_rails,
        "block": block_payload,
        "response_template": {"components": BLOCK_TEMPLATE["components"]},
    }
    return [{"role": "system", "content": SYSTEM_PRODUCER}, _user(task)]


def summary_messages(board_info: dict) -> list[dict]:
    task = {
        "task": "Write the board summary from the block analyses.",
        "board": board_info,
        "response_template": {
            "executive": "<2-4 sentences for a manager>",
            "technical": "<detailed technical description>",
            "power_architecture": "<rails, sources, consumers>",
            "signal_chain": "<main signal paths across blocks>",
            "interfaces": "<connectors and external interfaces>",
            "test_considerations": "<how to test this board, accessible points, risks for test>",
            "risks": "<design/test risks, unresolved discrepancies>",
        },
        "rules": ["Every value is ONE plain Turkish text string (no lists or nested objects).",
                  "executive and technical must not be empty; use null for another section only if the data "
                  "gives nothing reliable for it."],
    }
    return [{"role": "system", "content": SYSTEM_SUMMARY}, _user(task)]


def continuation_message() -> dict:
    return {"role": "user", "content": "Your output was cut off by the length limit. Continue EXACTLY from the last "
                                       "character you wrote. Output only the remaining text, no repetition."}


def correction_message(errors: list[str]) -> dict:
    listed = "\n".join(f"- {e}" for e in errors[:25])
    return {"role": "user", "content": "Your JSON was rejected:\n" + listed +
            "\nReturn the COMPLETE corrected JSON object following the response template. Only JSON."}


SYSTEM_JUDGE = """You are a strict reviewer and an expert in electrical/electronic board TEST DESIGN. You compare \
anonymous candidate analyses of ONE functional block against the block's source data (netlist block, datasheets, \
discrepancy records, user-verified rails). You do not know which system wrote which candidate; judge only the content.

Rules:
1. Check facts against the source data. Penalise every invented or wrong refdes, pin, net, value or connection.
2. Score each criterion from 0 (very bad) to 10 (excellent) for EACH candidate independently.
3. For every score write concrete evidence: which refdes / net / discrepancy id, what is right or wrong.
4. Do not reward length; reward correctness and usefulness for a test engineer.
5. Write evidence and comments in TURKISH. Output ONLY one JSON object that follows the response template."""

JUDGE_CRITERIA = {
    "accuracy": "refdes/pin/net correctness; no invented parts, pins, nets, values or connections",
    "datasheet_usage": "correct use of datasheet information (pin functions, specs, limits)",
    "discrepancies": "each discrepancy noticed and decided with sound reasoning (remember datasheets may be wrong)",
    "coverage": "important parts, functions and test aspects of the block are covered",
    "usefulness": "practical value for a test engineer (measurements, fault hints, check order)",
    "schema_validity": "clean, complete and consistent structure; fields used as intended",
}


def judge_messages(block_payload: dict, verified_rails: list[dict], dnp_neighbors: list[dict],
                   candidates: dict[str, dict]) -> list[dict]:
    """``candidates``: etiket ("A", "B") -> adayın blok cevabı."""
    template = {"evaluations": [
        {"candidate": label,
         "scores": {k: {"score": 0, "evidence": "<concrete evidence>"} for k in JUDGE_CRITERIA},
         "comment": "<overall comment>"}
        for label in candidates]}
    task = {
        "task": "Score every candidate on every criterion.",
        "criteria": JUDGE_CRITERIA,
        "source": {"user_verified_rails": verified_rails, "block": block_payload, "dnp_neighbors": dnp_neighbors},
        "candidates": [{"label": label, "analysis": analysis} for label, analysis in candidates.items()],
        "response_template": template,
    }
    return [{"role": "system", "content": SYSTEM_JUDGE}, _user(task)]


SYSTEM_CHAT = """Think as an experienced electrical/electronic board TEST DESIGN engineer. You answer questions \
about ONE circuit board. Each user turn is a JSON object: "chat_question" is the question and "board_data" is the \
part of the board data that code selected for it. Interpret the connectivity with circuit knowledge (e.g. a buck \
regulator's SW/PH pin -> inductor -> output rail, op-amp feedback networks, pull-up/pull-down resistors, filters), \
but mark your own inferences as such (e.g. "çıkarım:"); never present an inference as board data.

Rules:
1. Use ONLY board_data and the earlier conversation. If the answer is not there, say clearly that the available \
data does not contain it. Never invent refdes, pin numbers, net names, values or connections.
2. Connectivity (pins, nets, "connected_to", net "connections") was extracted by code from the netlist: it is exact.
   A pin's "path" lines were also traced by code and are exact: they follow two-pin series parts from that pin. \
Inductors, ferrite beads and 0 ohm resistors are the same node at DC. A path stops at an IC / discrete / \
connector pin, at a rail (name and voltage given) or at a DNP part (not populated: that path is open); a resistor \
may be a series or a pull-up/pull-down resistor. While a net has none of those, the path goes on through the next \
series part, resistors included ("→ R1 (1k) → /N$1 → R2 (10k) → 3V3_ADJ: U5.2"); a path ending at a bare net \
lists what else is on it ("(net'te: C4.1 (Capacitor))" or "(net'te başka parça yok)"); a path cut at the step \
limit is not a dead end. \
Paths never go through capacitors. Use "path" to say where a pin really goes (e.g. "PH → L1 → FB3 → 5V: this \
regulator produces the 5V rail"). "rail_voltage" is the user-verified rail voltage. "component_blocks" gives the \
analysed block (name, function, signal flow) of each asked component; it was written by AI (see rule 3).
3. Roles, functions, summaries, expected operation, test knowledge and discrepancy decisions were written by AI \
models in an earlier analysis and may contain errors. When you rely on them, say so (e.g. "analize göre").
4. Datasheet content may be wrong; a listed discrepancy means datasheet and netlist disagree.
5. If "not_found" lists a refdes, state that it does not exist on this board.
6. Quote refdes, pins (e.g. U4.3) and net names exactly as given. Rail nets are power/ground, not signals.
7. Answer in TURKISH, in detail, as plain text or Markdown lists. Do NOT answer in JSON.
8. "design_review" (one record per asked id: a review question "Q.." with its status, summary and findings, or an \
"other_issue" "M.." / "D..") and "design_review_for_parts" / topic "review" come from an earlier DESIGN REVIEW of \
this board, written by an AI model; they may be wrong. Say when you rely on them ("tasarım kontrolüne göre"). The \
components named in a record are in board_data: check the finding against their real connectivity, paths and \
datasheet, and explain why it is (or is not) a problem, the evidence, the risk and how to fix it.
9. If the user disputes a review result or finding, re-evaluate it with board_data; do not simply agree or \
defend. If your evaluation differs, end with one line "Önerilen yeni sonuç: <Uygun | Uygun değil | Kısmen | Yanlış \
alarm | Değerlendirilemedi> — <short reason>" and state that the saved design review is NOT changed by this chat. \
Clearly separate what the review says from your new evaluation ("yeni değerlendirme:")."""


def chat_messages(history: list[tuple[str, str]], question: str, board_data: dict) -> list[dict]:
    """``history``: önceki (soru, cevap) çiftleri. Bağlam yalnız son soruya eklenir."""
    messages = [{"role": "system", "content": SYSTEM_CHAT}]
    for q, a in history:
        messages.append({"role": "user", "content": q})
        messages.append({"role": "assistant", "content": a})
    messages.append(_user({"chat_question": question, "board_data": board_data}))
    return messages
