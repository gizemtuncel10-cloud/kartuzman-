"""Birleştirme: ``merged_best.json`` (SPEC 5 Adım 6).

- Her bloğun en yüksek nihai skorlu versiyonu alınır; blok kimlikleri ve arayüzleri kodla sabit
  olduğu için modeller arasında değiştirilebilir.
- Her bloğa ``source_model`` ve ``block_score`` yazılır, ``meta.source_model_map`` dolar.
- Kod tutarlılık kontrolü yapılır; çelişkiler ``consistency_flags`` ve loga yazılır.
"""
from __future__ import annotations

from collections import Counter

from ..text import natural_key
from .assemble import assemble_model_json
from .judge import ScoringResult
from .produce import ProductionRun

MERGED_ID = "merged"


def check_consistency(run: ProductionRun, doc: dict) -> list[dict]:
    issues: list[dict] = []
    nl = run.board.netlist

    def add(kind, block_id, message):
        issues.append({"kind": kind, "block_id": block_id, "message": message})

    # 1. Her dizili parça tam bir blokta.
    counts = Counter(r for b in doc["blocks"] for r in b["components"])
    for refdes, n in counts.items():
        if n > 1:
            add("duplicate_refdes", None, f"{refdes} {n} blokta geçiyor.")
    for comp in nl.populated():
        if comp.refdes not in counts:
            add("unassigned_refdes", None, f"{comp.refdes} hiçbir blokta değil.")

    # 2. Her sinyal net'i (ray dışı) dizili üyeleri üzerinden bir bloğa bağlı.
    block_of = {r: b["block_id"] for b in doc["blocks"] for r in b["components"]}
    owner_blocks: dict[str, set[str]] = {}
    for name, net in nl.nets.items():
        if name in run.rail_nets:
            continue
        members = {block_of[r] for r, _ in net.members if r in block_of}
        populated = [r for r, _ in net.members if nl.components[r].populated]
        if populated and not members:
            add("unattached_net", None, f"'{name}' net'i hiçbir bloğa bağlı değil.")
        owner_blocks[name] = members

    # 3. Blok, başka bir bloğun iç net'i hakkında iddiada bulunmasın.
    for b in doc["blocks"]:
        for claim in b.get("claims") or []:
            for ref in claim.get("refs", []):
                owners = owner_blocks.get(ref)
                if owners and b["block_id"] not in owners:
                    add("foreign_net_claim", b["block_id"],
                        f"{b['block_id']} iddiası, yalnız {', '.join(sorted(owners))} bloğuna ait '{ref}' net'ine atıf yapıyor.")

    # 4. Güç ağacı onaylı raylarla ve kendi içinde tutarlı.
    rails = {r["net"]: r for r in doc["verified_rails"]}
    sources: dict[str, set[str]] = {}
    for item in doc["test_knowledge"]["power_tree"]:
        rail, v = item.get("rail"), item.get("expected_voltage")
        if rail not in rails:
            add("power_tree_unknown_rail", None, f"Güç ağacındaki '{rail}' onaylı bir ray değil.")
            continue
        nominal = rails[rail].get("nominal_voltage")
        if v is not None and nominal is not None and abs(v - nominal) > max(0.05 * abs(nominal), 0.05):
            add("power_tree_voltage", None, f"'{rail}' için {v} V yazılmış, onaylı değer {nominal} V.")
        sources.setdefault(rail, set()).add(item.get("source"))
    for rail, srcs in sources.items():
        if len(srcs) > 1:
            add("power_tree_source", None, f"'{rail}' için farklı kaynaklar yazılmış: {', '.join(sorted(map(str, srcs)))}.")

    # 5. Her uyumsuzluk bir karara bağlanmış.
    for d in doc["discrepancies"]:
        if d["model_decision"] is None:
            add("undecided_discrepancy", d["block_id"], f"{d['id']} için karar yok (blok başarısız olabilir).")
    return issues


def build_merged(run: ProductionRun, results: dict[str, dict], score: ScoringResult) -> tuple[dict, list[dict]]:
    """Blok kazananlarından birleştirilmiş belgeyi kurar (kart özeti henüz yok)."""
    winners = {b["block_id"]: b for b in score.block_results}
    synthetic = {"blocks": {}, "summary": None,
                 "complete": all(winners[b.block_id]["winner"] for b in run.blocks.blocks)}
    for b in run.blocks.blocks:
        w = winners[b.block_id]["winner"]
        if w:
            synthetic["blocks"][b.block_id] = results[w]["blocks"][b.block_id]
        else:
            synthetic["blocks"][b.block_id] = {"status": "failed", "error": "hiçbir model bu bloğu üretemedi"}
    doc = assemble_model_json(run.board, run.rails, run.blocks, run.discrepancies, MERGED_ID, "", synthetic,
                              test_plan=run.config.thresholds.make_test_plan)

    source_map = {}
    for block in doc["blocks"]:
        res = winners[block["block_id"]]
        block["source_model"] = res["winner"]
        block["block_score"] = res["avg_score"]
        block["disputed"] = res["disputed"]
        block["low_confidence"] = res["low_confidence"]
        source_map[block["block_id"]] = res["winner"]
    doc["meta"]["model"] = {"id": MERGED_ID, "name": None, "role": "merged"}
    doc["meta"]["source_model_map"] = source_map
    doc["meta"]["scoring_mode"] = score.mode

    issues = check_consistency(run, doc)
    for block in doc["blocks"]:
        block["consistency_flags"] = [i["message"] for i in issues if i["block_id"] == block["block_id"]]

    unc = doc["uncertainties"]
    for res in score.block_results:
        if res["disputed"]:
            unc.append({"kind": "disputed_block", "refs": [res["block_id"]],
                        "text": f"{res['block_id']}: hakemler ayrıştı; kazanan ({res['winner']}) elle kontrol edilmeli."})
        if res["low_confidence"] and res["winner"]:
            unc.append({"kind": "low_confidence_choice", "refs": [res["block_id"]],
                        "text": f"{res['block_id']} seçimi düşük güvenli (tek hakem veya hakem skoru yok)."})
    for issue in issues:
        unc.append({"kind": f"consistency_{issue['kind']}", "refs": [issue["block_id"]] if issue["block_id"] else [],
                    "text": issue["message"]})
    unc.sort(key=lambda u: (u["kind"], [natural_key(r) for r in u["refs"]]))
    return doc, issues
