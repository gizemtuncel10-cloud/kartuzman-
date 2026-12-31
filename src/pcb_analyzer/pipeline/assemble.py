"""Bir modelin cevaplarını SPEC 8 kart bilgi JSON'una dönüştürür (``modelN.json``).

Kod doldurur: meta, verified_rails, blok kimliği/bileşen listesi/raylar/arayüzler, pin-net listesi,
datasheet_status, uyumsuzluk kanıtları, test noktaları, belirsizlikler.
Model doldurur: yorum alanları (blok, bileşen, pin işlevi, uyumsuzluk kararı, test bilgisi, kart özeti).
"""
from __future__ import annotations

import json
import re
import time
from importlib import resources

from jsonschema import Draft7Validator

from ..blocks import BlockResult
from ..circuit import board_connection
from ..dc_analysis import analysis_for
from ..payload import _prune, code_analysis
from ..discrepancy import Discrepancy
from ..loading import LoadedBoard
from ..netlist.classify import IC, PASSIVE, TEST_POINT
from ..text import fold, natural_key, refdes_prefix
from .test_plan import build_test_plan

SCHEMA_VERSION = "1.0"
_REFDES_TOKEN = re.compile(r"\b([A-Z]{1,4}\d{1,5})\b")


def load_schema() -> dict:
    text = resources.files("pcb_analyzer.schema").joinpath("board_info.schema.json").read_text(encoding="utf-8")
    return json.loads(text)


def validate_board_info(doc: dict) -> list[str]:
    validator = Draft7Validator(load_schema())
    return [f"{'/'.join(map(str, e.absolute_path)) or '(root)'}: {e.message[:200]}"
            for e in sorted(validator.iter_errors(doc), key=lambda e: list(e.absolute_path))][:50]


def summary_code_validation(summary: dict | None, board: LoadedBoard, blocks: BlockResult) -> dict:
    """Özet metninde geçen refdes ve blok kimlikleri gerçekten var mı?"""
    if not summary:
        return {"unknown_refdes": [], "unknown_blocks": [], "unlinked_claims": 0, "passed": False}
    text = " ".join(str(v) for v in summary.values() if isinstance(v, str))
    block_ids = {b.block_id for b in blocks.blocks}
    tokens = set(_REFDES_TOKEN.findall(text))
    unknown_blocks = sorted(t for t in tokens if re.fullmatch(r"B\d{2,}", t) and t not in block_ids)
    # Yalnız karttaki refdes önekleriyle başlayan kelimeler parça adı sayılır ("OPA2350" gibi MPN'ler değil).
    prefixes = {refdes_prefix(r) for r in board.netlist.components}
    unknown = sorted((t for t in tokens if refdes_prefix(t) in prefixes and t not in board.netlist.components
                      and t not in board.netlist.nets and not re.fullmatch(r"B\d{2,}", t)), key=natural_key)
    return {"unknown_refdes": unknown, "unknown_blocks": unknown_blocks, "unlinked_claims": 0,
            "passed": not unknown and not unknown_blocks}


def assemble_model_json(board: LoadedBoard, rails: list[dict], blocks: BlockResult,
                        discrepancies: list[Discrepancy], model_id: str, model_name: str,
                        result: dict, test_plan: bool = True) -> dict:
    nl = board.netlist
    block_records = result.get("blocks", {})
    responses = {bid: rec["response"] for bid, rec in block_records.items()
                 if rec.get("status") == "ok" and rec.get("response")}
    block_of = dict(blocks.block_of)

    out_blocks = []
    for b in blocks.blocks:
        resp = responses.get(b.block_id)
        rec = block_records.get(b.block_id, {})
        out_blocks.append({
            "block_id": b.block_id,
            "name": (resp or {}).get("name") or b.name,
            "function": (resp or {}).get("function"),
            "kind": b.kind,
            "components": list(b.components),
            "supply_rails": list(b.supply_rails),
            "ground": list(b.ground),
            "interfaces": b.interfaces,
            "summary": (resp or {}).get("summary"),
            "signal_flow": (resp or {}).get("signal_flow"),
            "claims": (resp or {}).get("claims", []),
            "status": "ok" if resp else ("failed" if rec else "not_run"),
            "error": rec.get("error") if not resp else None,
            "repaired": list(rec.get("repaired") or []) if resp else [],
            "source_model": None,
            "block_score": None,
            **({"input_trimmed": list(rec["input_trimmed"])} if resp and rec.get("input_trimmed") else {}),
        })

    comp_resp: dict[str, dict] = {}
    pin_resp: dict[tuple[str, str], dict] = {}
    decisions: dict[str, dict] = {}
    tk = {"power_tree": [], "inaccessible_critical_nets": [], "expected_measurements": [],
          "fault_hints": [], "dnp_impact": []}
    for bid, resp in responses.items():
        for c in resp["components"]:
            comp_resp.setdefault(c["refdes"], c)
        for p in resp["pin_functions"]:
            pin_resp[(p["refdes"], str(p["pin"]))] = p
        for d in resp["discrepancy_decisions"]:
            decisions[d["id"]] = d
        t = resp.get("test_knowledge") or {}
        for item in t.get("power_tree", []):
            tk["power_tree"].append({**item, "feeds_blocks": _rail_consumers(item.get("rail"), blocks)})
        for item in t.get("inaccessible_critical_nets", []):
            tk["inaccessible_critical_nets"].append({**item, "block_id": bid, "source": "model"})
        for item in t.get("expected_measurements", []):
            tk["expected_measurements"].append({**item, "block_id": bid})
        for item in t.get("fault_hints", []):
            tk["fault_hints"].append({**item, "block_id": bid, "basis": "inferred"})   # her zaman çıkarım
        tk["dnp_impact"].extend(t.get("dnp_impact", []))

    disc_by_pin = {pin: d.id for d in discrepancies for pin in d.pins}
    rail_map = {r["net"]: r for r in rails}
    analysis = code_analysis(board, [r for r in nl.components if nl.components[r].populated], rail_map)
    dc = analysis_for(board, rail_map)
    from ..pin_text_check import direct_parts, pin_neighbourhood, warning_text, wrong_mentions
    rail_nets = set(rail_map)
    board_refdes = set(nl.components)
    components = []
    for refdes in sorted(nl.components, key=natural_key):
        comp = nl.components[refdes]
        ds = board.datasheet_for(refdes)
        ds_pins = {p.number: p for p in ds.pins} if ds else {}
        model = comp_resp.get(refdes, {})
        checks = {str(c["pin"]): c for c in model.get("pin_checks", [])}
        pins = []
        passive = board.category(refdes) == PASSIVE
        for p in comp.pins:
            if passive:
                # Pasiflerde yalnız bağlantı (kullanıcı kararı 2026-11-03): datasheet/model pin alanları hep boştu.
                pins.append({"pin": p.pin, "net": p.net, "pintype": p.pintype,
                             "board_connection": board_connection(board, refdes, p.pin, rail_map)
                             if comp.populated else None})
                continue
            dsp = ds_pins.get(p.pin)
            mp = pin_resp.get((refdes, p.pin))
            chk = checks.get(p.pin)
            pins.append({
                "pin": p.pin, "net": p.net, "pintype": p.pintype,
                "datasheet_name": dsp.name if dsp else None,
                "datasheet_function": dsp.function if dsp else None,
                "effective_function": mp["effective_function"] if mp else (dsp.function if dsp else None),
                "function_source": "model_decision" if mp else ("datasheet" if dsp and dsp.function else None),
                "discrepancy_id": (mp or {}).get("discrepancy_id") or disc_by_pin.get(f"{refdes}.{p.pin}"),
                # Kod: datasheet'in pin için söyledikleri ve kartta pine gerçekte bağlı olanlar.
                "datasheet_electrical": dsp.electrical if dsp else None,
                "datasheet_connection": dsp.connection if dsp else None,
                "datasheet_details": dsp.details if dsp else None,
                "board_connection": board_connection(board, refdes, p.pin, rail_map) if comp.populated else None,
                # Model: datasheet'e göre nasıl bağlanmalı, kartta uygun mu.
                "expected_connection": chk["expected"] if chk else None,
                "check_status": chk["status"] if chk else None,
                "check_note": chk.get("note") if chk else None,
            })
            texts = [t for t in ((mp or {}).get("effective_function"), (chk or {}).get("expected"),
                                 (chk or {}).get("note")) if t]
            if texts and comp.populated:
                # Kod kontrolü (2026-11-29): modelin pin metninde andığı parça bu pinin bağlantısında mı?
                near = pin_neighbourhood(board, refdes, p.pin, rail_nets)
                bad = []
                for t in texts:
                    bad += [r for r in wrong_mentions(t, near, board_refdes) if r not in bad]
                if bad:
                    pins[-1]["code_warning"] = warning_text(bad, near[0], direct_parts(board, near[0], refdes))
        components.append({
            "refdes": refdes, "block_id": block_of.get(refdes),
            "category": board.category(refdes), "category_source": "user" if comp.category_user else "code",
            "type": comp.type, "type_source": comp.type_source,
            "mpn": comp.mpn, "manufacturer": comp.manufacturer, "description": comp.description,
            "value": comp.value, "value_source": comp.value_source,
            "populated": comp.populated, "dnp_note": comp.dnp_note,
            "datasheet_status": "found" if ds else "missing",
            "role": model.get("role"), "pins": pins,
            "key_specs": model.get("key_specs") or {},
            "expected_operation": model.get("expected_operation"),
            "confidence": model.get("confidence"),
            "operating_limits": _code_limits(model.get("operating_limits", []), dc),
            "circuit_analysis": analysis.get(refdes, {}).get("opamp_channels", []),
            "regulator_analysis": dc.regulators.get(refdes),
            "control_pins": dc.controls.get(refdes, []),
            "default_state": model.get("default_state"),
            "datasheet_purpose": ds.purpose if ds else None,
            "datasheet_specs": _prune(ds.specs) if ds else {},
            "datasheet_notes": _prune(ds.notes) if ds else {},
        })

    out_disc = []
    for d in discrepancies:
        dec = decisions.get(d.id, {})
        out_disc.append({
            "id": d.id, "refdes": d.refdes, "block_id": d.block_id, "kind": d.kind, "pins": d.pins,
            "datasheet_claim": d.datasheet_claim, "netlist_evidence": d.netlist_evidence,
            "model_decision": dec.get("model_decision"), "reasoning": dec.get("reasoning"),
            "confidence": dec.get("confidence"), "needs_human_check": dec.get("needs_human_check"),
            "severity": dec.get("severity"),
        })

    test_points = []
    for refdes in sorted(nl.components, key=natural_key):
        comp = nl.components[refdes]
        if board.category(refdes) == TEST_POINT and comp.populated:
            for p in comp.pins:
                res = dc.dc.get(p.net)
                volt = dc.rail_voltage(p.net) if p.net in rail_map else (res.voltage if res else None)
                test_points.append({"refdes": refdes, "net": p.net, "block_id": block_of.get(refdes),
                                    "accessible": True, "expected_voltage": volt,
                                    "voltage_basis": "verified_rail" if p.net in rail_map else (res.basis if res else None),
                                    "condition": "; ".join(res.conditions) if res and res.conditions else None})
    tk["test_points"] = test_points

    # Kod: güç ağacı, DC çalışma noktaları, test erişimi ve test planı (model kullanılmaz).
    tk["power_tree_code"] = [{**item, "feeds_blocks": _rail_consumers(item["rail"], blocks)} for item in dc.power_tree()]
    tk["dc_operating_points"] = [{**dc.dc[n].to_dict(),
                                  "block_ids": sorted({block_of[r] for r, _ in dc.populated_members(n) if r in block_of})}
                                 for n in sorted(dc.dc, key=natural_key) if n not in rail_map]
    disc_pins = {pin for d in discrepancies for pin in d.pins}
    access = dc.test_access(block_of, disc_pins)
    tk["test_access"] = access
    for item in access["nets"]:
        if item["critical"] and item["access"] == "none":
            tk["inaccessible_critical_nets"].append({
                "net": item["net"], "block_id": (item["blocks"] or [""])[0], "source": "code",
                "reason": f"Test noktası/konnektör yok; kritik: {item['critical_reason']} "
                          f"(bağlı: {', '.join(item['ic_pins'])})"})
    # Test planı ayardan kapatılabilir (kullanıcı isteği 2026-11-03); alan şema için boş liste kalır.
    tk["test_plan"] = (build_test_plan(dc, tk["power_tree_code"], block_of, tk["expected_measurements"])
                       if test_plan else [])

    summary_rec = result.get("summary") or {}
    summary = summary_rec.get("response") if summary_rec.get("status") == "ok" else None
    board_summary = {k: (summary or {}).get(k) for k in (
        "executive", "technical", "power_architecture", "signal_chain", "interfaces", "test_considerations", "risks")}
    board_summary["written_by"] = model_id
    board_summary["code_validation"] = summary_code_validation(summary, board, blocks)

    ok = sum(1 for b in out_blocks if b["status"] == "ok")
    return {
        "schema_version": SCHEMA_VERSION,
        "meta": {
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "netlist_file": nl.source_file, "netlist_hash": nl.sha256,
            "board_name": nl.board.get("name"),
            "datasheet_count": len(board.datasheets.datasheets),
            "component_count": len(nl.components), "dnp_count": len(nl.dnp()),
            "model": {"id": model_id, "name": model_name, "role": "producer"},
            "source_model_map": {},
            "blocks_ok": ok, "blocks_total": len(out_blocks),
            "complete": bool(result.get("complete")),
            "converter_warnings": list(nl.warnings),
        },
        "board_summary": board_summary,
        "verified_rails": rails,
        "blocks": out_blocks,
        "components": components,
        "discrepancies": out_disc,
        "test_knowledge": tk,
        "uncertainties": build_uncertainties(board, out_blocks, components, out_disc),
    }


def _code_limits(limits: list[dict], dc) -> list[dict]:
    """Modelin çalışma sınırlarına koddan bilinen pin gerilimlerini ekler (ray veya çözülmüş DC net).

    ``code_within_limits`` yalnız gerilim birimli ve besleme dışı sınırlarda hesaplanır: besleme aralığı
    çoğu datasheet'te iki ray arasındaki farktır, pin başına karşılaştırma yanıltır."""
    out = []
    for lim in limits:
        lim = dict(lim)
        values = []
        for tag in lim.get("pins", []):
            refdes, _, pin = str(tag).partition(".")
            net = dc.net_of.get((refdes, pin))
            v = dc.known_voltage(net) if net else None
            if v is not None:
                values.append({"pin": tag, "net": net, "voltage": v})
        lim["code_board_value"] = values
        within = None
        unit = fold(str(lim.get("unit") or "")).strip()
        param = fold(str(lim.get("parameter") or ""))
        if values and unit == "v" and not any(w in param for w in ("besleme", "supply")) \
                and (lim.get("min") is not None or lim.get("max") is not None):
            within = all((lim.get("min") is None or v["voltage"] >= lim["min"]) and
                         (lim.get("max") is None or v["voltage"] <= lim["max"]) for v in values)
        lim["code_within_limits"] = within
        out.append(lim)
    return out


def _rail_consumers(rail: str | None, blocks: BlockResult) -> list[str]:
    if not rail:
        return []
    return [b.block_id for b in blocks.blocks if rail in b.supply_rails or rail in b.ground]


def build_uncertainties(board: LoadedBoard, blocks: list[dict], components: list[dict], discs: list[dict]) -> list[dict]:
    """SPEC 8: belirsizlikler tek yerde. Kod üretir; modelin uydurmasına yer bırakmaz."""
    out = []

    def add(kind, refs, text):
        out.append({"kind": kind, "refs": refs, "text": text})

    for c in components:
        if not c["populated"]:
            continue
        if c["category"] == IC and c["datasheet_status"] == "missing":
            add("missing_datasheet", [c["refdes"]], f"{c['refdes']} için datasheet yok; yorum yalnız netlist ve açıklamaya dayanıyor.")
        if c["type"] is None:
            add("unknown_type", [c["refdes"]], f"{c['refdes']} parça türü bilinmiyor.")
        vsrc = str(c["value_source"] or "")
        if vsrc == "mpn" or vsrc.startswith("mpn:"):
            add("value_from_mpn", [c["refdes"]], f"{c['refdes']} değeri ({c['value']}) parça numarasından çıkarıldı, doğrulanmadı.")
        elif vsrc.startswith("llm:"):           # netlist üretiminde modele soruldu (2026-12-28)
            add("value_from_model", [c["refdes"]], f"{c['refdes']} değeri ({c['value']}) netlist üretilirken modele "
                "sorularak bulundu, doğrulanmadı.")
        if c["confidence"] == "low":
            add("low_confidence_component", [c["refdes"]], f"{c['refdes']} yorumu düşük güvenli.")
        for p in c["pins"]:
            if p.get("code_warning"):
                add("pin_text_refdes", [f"{c['refdes']}.{p['pin']}"], f"{c['refdes']}.{p['pin']}: {p['code_warning']}")
    for b in blocks:
        if b.get("repaired"):
            add("repaired_block", [b["block_id"]],
                f"{b['block_id']}: model cevabı kod kontrolünü tam geçemedi, geçersiz kısımlar atıldı: "
                + "; ".join(b["repaired"][:6]))
        if b.get("input_trimmed"):
            add("input_trimmed", [b["block_id"]], f"{b['block_id']}: " + "; ".join(b["input_trimmed"]) + ".")
        if b["status"] != "ok":
            add("failed_block", [b["block_id"]], f"{b['block_id']} bu model tarafından analiz edilemedi: {b.get('error') or 'çalıştırılmadı'}")
    for d in discs:
        if d["model_decision"] in (None, "unresolved"):
            add("unresolved_discrepancy", [d["id"], d["refdes"]],
                f"{d['id']} ({d['refdes']}, {d['kind']}) çözülemedi" + ("." if d["model_decision"] else "; karar yok."))
        elif d["needs_human_check"]:
            add("needs_human_check", [d["id"], d["refdes"]], f"{d['id']} ({d['refdes']}) insan kontrolü istiyor.")
    return out
