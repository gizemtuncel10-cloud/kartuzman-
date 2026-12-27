"""Skor logu (SPEC 5 Adım 8): ``scoring_log.json`` (makine) ve ``scoring_log.md`` (Türkçe, okunabilir)."""
from __future__ import annotations

import json
import time
from pathlib import Path

from .judge import CRITERIA, ScoringResult
from .produce import ProductionRun

CRITERIA_LABELS = {
    "accuracy": "Doğruluk (refdes/pin/net, uydurma yok)",
    "datasheet_usage": "Datasheet kullanımı",
    "discrepancies": "Uyumsuzluk kararları",
    "coverage": "Kapsam",
    "usefulness": "Test mühendisine yararı",
    "schema_validity": "Yapı/şema",
}
DECISION_LABELS = {"netlist_trusted": "netlist doğru", "datasheet_trusted": "datasheet doğru",
                   "unresolved": "çözülemedi", None: "karar yok"}


def discrepancy_divergence(run: ProductionRun, results: dict[str, dict]) -> list[dict]:
    """Modellerin aynı uyumsuzluk için farklı karar verdiği yerler."""
    out = []
    for d in run.discrepancies:
        decisions = {}
        for m in run.model_ids:
            rec = results.get(m, {}).get("blocks", {}).get(d.block_id or "")
            resp = rec.get("response") if rec and rec.get("status") == "ok" else None
            dec = next((x for x in (resp or {}).get("discrepancy_decisions", []) if x["id"] == d.id), None)
            decisions[m] = dec["model_decision"] if dec else None
        if len({v for v in decisions.values() if v}) > 1:
            out.append({"id": d.id, "refdes": d.refdes, "kind": d.kind, "decisions": decisions})
    return out


def decision_comment(score: ScoringResult) -> str:
    mv = score.merged_vs_best_single
    disputed = [b["block_id"] for b in score.block_results if b["disputed"]]
    parts = [f"Tüm JSON seviyesinde en yüksek ortalama: {score.overall_winner} ({mv['best_single_score']:.2f})."]
    diff = mv["difference"]
    if diff > 0.05:
        parts.append(f"Blok bazında birleştirilmiş JSON tek model kazananından {diff:.2f} puan yüksek; "
                     "birleştirilmiş JSON önerilir.")
    else:
        parts.append(f"Birleştirilmiş JSON ile tek model kazananı arasında anlamlı fark yok ({diff:+.2f}); "
                     "tek model çıktısı daha tutarlı bir bütün olabilir.")
    if disputed:
        parts.append(f"Tartışmalı bloklar elle gözden geçirilmeli: {', '.join(disputed)}.")
    if score.mode == "2_models":
        parts.append("2 model modunda her adayın tek hakem skoru var; skorlar düşük güvenlidir.")
    bias = score.bias_correction or {}
    if bias.get("applied"):
        big = {j: s for j, s in bias["shift"].items() if abs(s) >= 1.0}
        if big:
            parts.append("Hakem sapması düzeltildi: " + ", ".join(f"{j} {s:+.1f}" for j, s in big.items()) + ".")
    return " ".join(parts)


def build_scoring_log(run: ProductionRun, results: dict[str, dict], score: ScoringResult,
                      rail_edits: list) -> dict:
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "mode": score.mode,
        "models": {m.model_id: m.model_name for m in run.models},
        "settings": {"weights": {k: getattr(run.config.weights, k) for k in CRITERIA},
                     "judge_ratio": run.config.thresholds.judge_ratio,
                     "dispute_threshold": run.config.thresholds.dispute_score_diff},
        "rounds": [{**r.to_dict(), "code_validation_score": score.code_scores[r.block_id][r.candidate]["score"]}
                   for r in score.rounds],
        "code_validation": score.code_scores,
        "block_results": score.block_results,
        "model_averages": score.model_averages,
        "overall_winner": score.overall_winner,
        "merged_vs_best_single": score.merged_vs_best_single,
        "failed_judgements": score.failed_judgements,
        "judge_bias_correction": score.bias_correction,
        "production_failures": [
            {"model": m, "block_id": b, "error": rec.get("error")}
            for m, res in results.items() for b, rec in res.get("blocks", {}).items() if rec.get("status") != "ok"],
        "discrepancy_divergence": discrepancy_divergence(run, results),
        "user_rail_edits": [e.describe() if hasattr(e, "describe") else str(e) for e in rail_edits],
        "decision_comment": decision_comment(score),
    }


def render_markdown(log: dict) -> str:
    L = []
    L.append("# Skor logu")
    L.append(f"Oluşturma: {log['generated_at']} · Mod: {log['mode'].replace('_models', ' model')} · "
             f"Hakem oranı: %{log['settings']['judge_ratio'] * 100:.0f}")
    L.append("")
    L.append("## Karar")
    L.append(log["decision_comment"])
    mv = log["merged_vs_best_single"]
    L.append("")
    L.append(f"- Birleştirilmiş JSON (blok kazananları) skoru: **{mv['merged_score']:.2f}**")
    L.append(f"- Tek model kazananı: **{mv['best_single_model']}** ({mv['best_single_score']:.2f})")
    L.append(f"- Fark: **{mv['difference']:+.2f}**")
    L.append("")
    bias = log.get("judge_bias_correction") or {}
    L.append("## Hakem sapması düzeltmesi")
    if bias.get("applied"):
        L.append(f"Uygulandı. Genel hakem ortalaması {bias['global_mean']:.2f}. Hakem ortalamaları ve kaydırma:")
        for j, mean in bias["judge_means"].items():
            L.append(f"- {j}: ortalama {mean:.2f}, kaydırma {bias['shift'][j]:+.2f}")
    else:
        L.append(f"Uygulanmadı ({bias.get('reason') or '-'}). Skorlar ham hakem puanlarıdır.")
    L.append("")
    L.append("## Model ortalamaları")
    L.append("| Model | Ortalama nihai skor |")
    L.append("|---|---|")
    for m, v in log["model_averages"].items():
        L.append(f"| {m} ({log['models'].get(m, '')}) | {v:.2f} |")
    L.append("")
    L.append("## Blok sonuçları")
    models = list(log["models"])
    L.append("| Blok | " + " | ".join(models) + " | Kazanan | Tartışmalı |")
    L.append("|---|" + "---|" * (len(models) + 2))
    for b in log["block_results"]:
        cells = []
        for m in models:
            c = b["candidates"][m]
            cells.append("başarısız" if c["status"] != "ok" else
                         f"{c['final']:.2f} (hakem {c['judge_avg'] if c['judge_avg'] is not None else '-'}, kod {c['code_score']:.1f})")
        L.append(f"| {b['block_id']} | " + " | ".join(cells) + f" | {b['winner'] or '-'} | "
                 + ("**evet**" if b["disputed"] else "hayır") + " |")
    disputed = [b for b in log["block_results"] if b["disputed"]]
    if disputed:
        L.append("")
        L.append("## Tartışmalı bloklar")
        for b in disputed:
            L.append(f"- {b['block_id']}: hakemler arası fark " +
                     ", ".join(f"{m}: {v:.1f}" for m, v in b["judge_spread"].items()))
    if log["discrepancy_divergence"]:
        L.append("")
        L.append("## Modellerin ayrıştığı uyumsuzluk kararları")
        for d in log["discrepancy_divergence"]:
            L.append(f"- {d['id']} ({d['refdes']}, {d['kind']}): " +
                     ", ".join(f"{m}: {DECISION_LABELS.get(v, v)}" for m, v in d["decisions"].items()))
    L.append("")
    L.append("## Hakem değerlendirmeleri")
    for r in log["rounds"]:
        L.append(f"### {r['block_id']} · hakem {r['judge']} → aday {r['candidate']} (kör etiket {r['label']})")
        raw = r.get("weighted_raw")
        raw_note = f" (ham {raw:.2f})" if raw is not None and abs(raw - r["weighted"]) > 0.005 else ""
        L.append(f"Ağırlıklı hakem skoru **{r['weighted']:.2f}**{raw_note}, kod doğrulama {r['code_validation_score']:.2f}"
                 + (" · düşük güvenli" if r["low_confidence"] else ""))
        for k in CRITERIA:
            L.append(f"- {CRITERIA_LABELS[k]}: {r['scores'][k]:g} — {r['evidence'][k]}")
        if r["comment"]:
            L.append(f"- Yorum: {r['comment']}")
        L.append("")
    if log["failed_judgements"] or log["production_failures"]:
        L.append("## Başarısız çağrılar")
        for f in log["production_failures"]:
            L.append(f"- Üretim: {f['model']} / {f['block_id']}: {f['error']}")
        for f in log["failed_judgements"]:
            L.append(f"- Hakem: {f['judge']} / {f['block_id']} (adaylar: {', '.join(f['candidates'])})")
        L.append("")
    L.append("## Kod doğrulama ayrıntıları")
    for block_id, per_model in log["code_validation"].items():
        for m, cs in per_model.items():
            if cs["problems"]:
                L.append(f"- {block_id} / {m} ({cs['score']:.2f}): " + "; ".join(cs["problems"][:5]))
    L.append("")
    merge = log.get("merge")
    if merge:
        L.append("## Birleştirme (KARTNO_merged_analiz.json)")
        L.append("Blok kaynakları: " + ", ".join(f"{b} ← {m or 'yok'}" for b, m in merge["source_model_map"].items()))
        if merge["consistency_issues"]:
            L.append("Tutarlılık sorunları:")
            L.extend(f"- {i['message']}" for i in merge["consistency_issues"])
        else:
            L.append("Tutarlılık kontrolü: sorun yok.")
        if merge["schema_errors"]:
            L.append("Şema hataları: " + "; ".join(merge["schema_errors"][:5]))
        L.append("")
    summ = log.get("summary")
    if summ:
        L.append("## Kart özeti")
        if summ["status"] == "ok":
            cv = summ["code_validation"]
            L.append(f"Yazan: {summ['written_by']}. Kod doğrulaması: " + ("geçti" if cv["passed"] else "GEÇMEDİ")
                     + (f"; bilinmeyen refdes: {', '.join(cv['unknown_refdes'])}" if cv["unknown_refdes"] else "")
                     + (f"; bilinmeyen blok: {', '.join(cv['unknown_blocks'])}" if cv["unknown_blocks"] else "")
                     + (f"; refdes/bloğa bağlanmamış bölüm: {cv['unlinked_claims']}" if cv["unlinked_claims"] else ""))
        else:
            L.append(f"Yazılamadı ({summ['written_by']}): {summ['error']}")
        L.append("Modellerin kendi özetleriyle karşılaştırma:")
        L.extend(f"- {line}" for line in summ["comparison"])
        L.append("")
    L.append("## Kullanıcının ray değişiklikleri")
    L.extend(f"- {e}" for e in log["user_rail_edits"]) if log["user_rail_edits"] else L.append("- (değişiklik yok)")
    return "\n".join(L) + "\n"


def write_scoring_log(out_dir: Path, log: dict, tag: str | None = None) -> tuple[Path, Path]:
    """``<kart>_scoring_log.json/.md`` (``tag`` = kart no; verilmezse önek yok)."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    pre = f"{tag}_" if tag else ""
    jpath, mpath = out_dir / f"{pre}scoring_log.json", out_dir / f"{pre}scoring_log.md"
    jpath.write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8")
    mpath.write_text(render_markdown(log), encoding="utf-8")
    return jpath, mpath
