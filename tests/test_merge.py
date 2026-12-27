import copy
import json
from outfiles import merged as merged_path, model_json, named  # noqa: F401

import pytest

from fake_llm import responder
from mock_llm_server import MockLLMServer
from pcb_analyzer.pipeline.finalize import finalize
from pcb_analyzer.pipeline.judge import ScoringRun
from pcb_analyzer.pipeline.merge import build_merged, check_consistency
from pcb_analyzer.pipeline.summary import validate_summary
from pcb_analyzer.rails import RailEdit
from test_produce import config_for, make_run, prepare


def full_run(tmp_path, names, models=("model1", "model2", "model3"), writer=None, prepared=None):
    with MockLLMServer(responder=responder) as srv:
        cfg = config_for(srv.url, names=names)
        cfg.thresholds.judge_bias_correction = False
        run = make_run(tmp_path, cfg, models, prepared)
        results = run.run()
        score = ScoringRun(run, results).run()
        out = finalize(run, results, score, [RailEdit("+5V", "nominal_voltage", 5.0, 5.1)], writer)
        n_requests = len(srv.requests)
    return run, results, score, out, n_requests


def test_merged_takes_block_winners(tmp_path):
    run, results, score, out, _ = full_run(tmp_path, ("good", "good", "wrongconn"))
    doc = out["merged"]
    assert out["schema_errors"] == [] and out["issues"] == []
    assert doc["meta"]["model"]["role"] == "merged" and doc["meta"]["complete"]
    assert set(doc["meta"]["source_model_map"].values()) <= {"model1", "model2"}
    for block in doc["blocks"]:
        assert block["source_model"] == score.winner_of(block["block_id"])
        assert block["block_score"] is not None and block["consistency_flags"] == []
    assert all("yanlış bağlantı" not in c["text"] for b in doc["blocks"] for c in b["claims"])
    saved = json.loads(merged_path(tmp_path).read_text(encoding="utf-8"))
    assert saved["meta"]["source_model_map"] == doc["meta"]["source_model_map"]

    summary = doc["board_summary"]
    assert summary["written_by"] == score.overall_winner
    assert summary["executive"].startswith("Kartta 3 blok var")
    assert summary["code_validation"]["passed"] and summary["code_validation"]["unlinked_claims"] == 0

    md = out["log_paths"][1].read_text(encoding="utf-8")
    assert "## Birleştirme (KARTNO_merged_analiz.json)" in md and "Tutarlılık kontrolü: sorun yok." in md
    assert "## Kart özeti" in md and "model3: ortak atıf" in md
    assert out["log"]["merge"]["source_model_map"] == doc["meta"]["source_model_map"]


def test_failed_block_filled_from_other_model(tmp_path):
    _, _, score, out, _ = full_run(tmp_path, ("fail_B02", "good", "good"))
    b02 = next(b for b in out["merged"]["blocks"] if b["block_id"] == "B02")
    assert b02["status"] == "ok" and b02["source_model"] in ("model2", "model3")
    assert out["merged"]["meta"]["complete"]


def test_block_failed_everywhere(tmp_path):
    _, _, score, out, _ = full_run(tmp_path, ("fail_B02", "fail_B02"), ("model1", "model2"))
    doc = out["merged"]
    b02 = next(b for b in doc["blocks"] if b["block_id"] == "B02")
    assert b02["status"] == "failed" and b02["source_model"] is None
    assert not doc["meta"]["complete"]
    kinds = {i["kind"] for i in out["issues"]}
    assert "undecided_discrepancy" in kinds
    assert out["schema_errors"] == []
    assert any(u["kind"] == "failed_block" and u["refs"] == ["B02"] for u in doc["uncertainties"])


def test_writer_override_and_summary_cache(tmp_path):
    with MockLLMServer(responder=responder) as srv:
        cfg = config_for(srv.url)
        run = make_run(tmp_path, cfg)
        results = run.run()
        score = ScoringRun(run, results).run()
        out = finalize(run, results, score, [], "model3")
        assert out["merged"]["board_summary"]["written_by"] == "model3"
        n = len(srv.requests)
        finalize(run, results, score, [], "model3")
        assert len(srv.requests) == n                 # aynı girdi: özet kayıttan
        finalize(run, results, score, [], "model1")
        assert len(srv.requests) == n + 1             # başka yazar: tek yeni çağrı
    with pytest.raises(ValueError):
        finalize(run, results, score, [], "model9")


def test_summary_failure_keeps_merged(tmp_path):
    _, _, _, out, _ = full_run(tmp_path, ("good", "nosum", "good"), writer="model2")
    bs = out["merged"]["board_summary"]
    assert bs["executive"] is None and bs["written_by"] == "model2" and "error" in bs
    assert not bs["code_validation"]["passed"]
    assert out["schema_errors"] == []
    assert "Yazılamadı" in out["log_paths"][1].read_text(encoding="utf-8")
    assert out["log"]["summary"]["comparison"] == ["Birleştirilmiş özet yok; karşılaştırma yapılamadı."]


def test_consistency_checks_detect_problems(tmp_path):
    run, results, score, out, _ = full_run(tmp_path, ("good", "good"), ("model1", "model2"))
    doc = copy.deepcopy(out["merged"])
    doc["blocks"][1]["components"].append(doc["blocks"][0]["components"][0])
    eeprom = next(b for b in doc["blocks"] if "U6" in b["components"])
    eeprom["claims"].append({"text": "x", "basis": "inferred", "refs": ["TIA_OUT"], "confidence": "low"})
    doc["test_knowledge"]["power_tree"] = [
        {"rail": "+5V", "source": "U1", "expected_voltage": 3.3, "tolerance": None},
        {"rail": "+5V", "source": "J1", "expected_voltage": 5.0, "tolerance": None},
        {"rail": "VBAT9", "source": "J1", "expected_voltage": None, "tolerance": None},
    ]
    kinds = [i["kind"] for i in check_consistency(run, doc)]
    for k in ("duplicate_refdes", "foreign_net_claim", "power_tree_voltage", "power_tree_source",
              "power_tree_unknown_rail"):
        assert k in kinds, k


def test_validate_summary_unknown_refs(tmp_path):
    _, _, _, out, _ = full_run(tmp_path, ("good", "good"), ("model1", "model2"))
    doc = out["merged"]
    summary = {k: "genel metin" for k in ("executive", "technical", "power_architecture", "signal_chain",
                                          "interfaces", "test_considerations", "risks")}
    summary["technical"] = "U3 ve U99 ile B02, B77 bloğu; OPA2350 parça numarası"
    cv = validate_summary(summary, doc)
    assert cv["unknown_refdes"] == ["U99"] and cv["unknown_blocks"] == ["B77"]
    assert cv["unlinked_claims"] == 5 and not cv["passed"]
