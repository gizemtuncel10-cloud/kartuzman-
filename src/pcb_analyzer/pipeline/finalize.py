"""Skorlamadan sonraki son adımlar: birleştirme, kart özeti, ``merged_best.json`` ve skor logu (SPEC 5 Adım 6-8)."""
from __future__ import annotations

import json
from pathlib import Path

from .assemble import validate_board_info
from .judge import ScoringResult
from .merge import build_merged
from .produce import ProductionRun
from .scoring_log import build_scoring_log, write_scoring_log
from .summary import attach_summary, compare_summaries, write_board_summary
from .test_plan import write_test_plan


def finalize(run: ProductionRun, results: dict[str, dict], score: ScoringResult, rail_edits: list,
             writer_id: str | None = None, token=None) -> dict:
    writer = writer_id or score.overall_winner
    if writer not in run.model_ids:
        raise ValueError(f"Özet yazarı '{writer}' bu çalıştırmada yok.")
    doc, issues = build_merged(run, results, score)
    record = write_board_summary(run, doc, writer, token)
    board_summary = attach_summary(doc, record)
    schema_errors = validate_board_info(doc)
    out_dir = Path(run.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    from ..outnames import loaded_tag, merged_name
    tag = loaded_tag(run.board)
    merged_path = out_dir / merged_name(tag)
    merged_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    plan_paths = write_test_plan(doc, out_dir, run.config.thresholds.make_test_plan)

    own = {}
    for m in run.model_ids:
        rec = results.get(m, {}).get("summary") or {}
        own[m] = rec.get("response") if rec.get("status") == "ok" else None
    log = build_scoring_log(run, results, score, rail_edits)
    log["merge"] = {"source_model_map": doc["meta"]["source_model_map"], "consistency_issues": issues,
                    "schema_errors": schema_errors, "complete": doc["meta"]["complete"]}
    log["summary"] = {"written_by": writer, "status": record["status"], "error": record.get("error"),
                      "code_validation": board_summary["code_validation"],
                      "comparison": compare_summaries(record.get("response"), own, doc)}
    paths = write_scoring_log(out_dir, log, tag)
    return {"merged": doc, "merged_path": merged_path, "schema_errors": schema_errors, "issues": issues,
            "summary_record": record, "log": log, "log_paths": paths, "writer": writer,
            "test_plan_paths": plan_paths}
