import json

import pytest

from fake_llm import answer, responder
from mock_llm_server import MockLLMServer
from pcb_analyzer.pipeline.judge import JudgeRound, ScoringRun, check_judge_response, weighted
from pcb_analyzer.pipeline.produce import write_outputs
from pcb_analyzer.pipeline.scoring_log import build_scoring_log, render_markdown, write_scoring_log
from pcb_analyzer.pipeline.validate import code_validation_score
from pcb_analyzer.config import ScoreWeights
from test_produce import config_for, make_run, prepare


def produce_and_score(tmp_path, names, models=("model1", "model2", "model3"), prepared=None, bias=False):
    with MockLLMServer(responder=responder) as srv:
        cfg = config_for(srv.url, names=names)
        cfg.thresholds.judge_bias_correction = bias
        cfg.thresholds.bias_min_blocks = 1
        run = make_run(tmp_path, cfg, models, prepared)
        results = run.run()
        scoring = ScoringRun(run, results)
        score = scoring.run()
        requests = list(srv.requests)
    return run, results, score, requests


# --- kod doğrulama skoru -----------------------------------------------------------------

def test_code_score_perfect_and_penalties():
    board, rails, blocks, found = prepare()
    analog = next(b for b in blocks.blocks if "U4" in b.components)
    ids = [d.id for d in found if d.block_id == analog.block_id]
    from pcb_analyzer.pipeline.produce import ProductionRun
    run = ProductionRun(board, rails, blocks, found, config_for("http://x"), ["model1", "model2"], ".",
                        lambda m: None)
    required, optional, _ = run.plan_components(analog, 8192)
    task = {"block": run.block_input(analog), "required_components": required, "dnp_neighbors": []}
    good = answer([{"role": "user", "content": json.dumps(task)}])
    assert code_validation_score(board, analog, ids, good).score == pytest.approx(10.0)

    bad = json.loads(json.dumps(good))
    bad["claims"].append({"text": "x", "basis": "netlist", "refs": ["U4.6", "GND"], "confidence": "high"})
    bad["claims"].append({"text": "y", "basis": "inferred", "refs": ["U777"], "confidence": "low"})
    bad["discrepancy_decisions"] = bad["discrepancy_decisions"][1:]
    bad["components"] = [c for c in bad["components"] if c["refdes"] != "U3"]
    cs = code_validation_score(board, analog, ids, bad)
    assert cs.score < 8.5
    assert cs.parts["connections_valid"] == 0.0 and cs.parts["component_coverage"] < 1
    assert any("U777" in p for p in cs.problems) and any("U4.6 - GND" in p for p in cs.problems)
    assert code_validation_score(board, analog, ids, None).score == 0.0


def test_judge_response_check_and_weighting():
    resp = {"evaluations": [{"candidate": "A", "comment": "", "scores": {
        k: {"score": 5, "evidence": "e"} for k in ("accuracy", "datasheet_usage", "discrepancies", "coverage",
                                                   "usefulness", "schema_validity")}}]}
    assert check_judge_response(resp, ["A"]) == []
    assert "exactly candidates" in check_judge_response(resp, ["A", "B"])[0]
    resp["evaluations"][0]["scores"]["accuracy"]["score"] = 11
    assert check_judge_response(resp, ["A"])[0].startswith("schema")
    scores = {"accuracy": 10, "datasheet_usage": 0, "discrepancies": 0, "coverage": 0, "usefulness": 0,
              "schema_validity": 0}
    assert weighted(scores, ScoreWeights()) == pytest.approx(3.0)   # 30/100 ağırlık


# --- çapraz skorlama ---------------------------------------------------------------------

def test_three_model_scoring_blind_and_winner(tmp_path):
    run, results, score, requests = produce_and_score(tmp_path, ("good", "good", "wrongconn"))
    judge_reqs = [r for r in requests if '"candidates"' in r["body"]["messages"][1]["content"]]
    assert len(judge_reqs) == 9                                   # 3 hakem × 3 blok
    for r in judge_reqs:
        content = r["body"]["messages"][1]["content"]
        task = json.loads(content)
        assert [c["label"] for c in task["candidates"]] == ["A", "B"]
        assert "model1" not in content and "wrongconn" not in content and "good" not in content
    # Her aday iki hakemden skor aldı, kendi kendini puanlayan yok.
    assert all(r.judge != r.candidate for r in score.rounds) and len(score.rounds) == 18
    # Etiket model sırasına bağlı değil: en az bir aday hem "A" hem "B" olarak gitti.
    # (Sıra parmak izine bağlı; sahte sunucunun portu her çalıştırmada değiştiği için tek modele bakılmaz.)
    assert any({r.label for r in score.rounds if r.candidate == m} == {"A", "B"}
               for m in ("model1", "model2", "model3"))
    for b in score.block_results:
        assert b["winner"] in ("model1", "model2")
        m3 = b["candidates"]["model3"]
        assert m3["code_score"] < b["candidates"]["model1"]["code_score"]
        assert not b["disputed"]
    assert score.overall_winner in ("model1", "model2")
    assert score.model_averages["model3"] < score.model_averages["model1"]


def test_tie_broken_by_code_and_ordering(tmp_path):
    _, _, score, _ = produce_and_score(tmp_path, ("good", "good", "good"))
    for b in score.block_results:
        assert b["tie_broken_by_code"] and b["winner"] == "model1"   # tam eşitlik: model sırası


def test_disputed_block_with_harsh_judge(tmp_path):
    run, results, score, _ = produce_and_score(tmp_path, ("good", "harsh", "good"))
    # model1 ve model3'ü iki hakem puanlar; biri sert (3), biri iyi (8): fark 5 > 3.
    assert all(b["disputed"] for b in score.block_results)
    b = score.block_results[0]
    assert b["judge_spread"]["model1"] == pytest.approx(5.0)


def test_two_model_mode_low_confidence(tmp_path):
    _, _, score, requests = produce_and_score(tmp_path, ("good", "good", "good"), ("model1", "model2"))
    assert score.mode == "2_models" and len(score.rounds) == 6
    assert all(r.low_confidence for r in score.rounds)
    assert all(b["low_confidence"] and not b["disputed"] for b in score.block_results)
    judge_tasks = [json.loads(r["body"]["messages"][1]["content"]) for r in requests
                   if '"candidates"' in r["body"]["messages"][1]["content"]]
    assert all(len(t["candidates"]) == 1 for t in judge_tasks)
    assert {r["body"]["model"] for r in requests} == {"good"}


def test_failed_block_is_not_a_candidate(tmp_path):
    run, results, score, _ = produce_and_score(tmp_path, ("good", "fail_B02", "good"))
    b02 = next(b for b in score.block_results if b["block_id"] == "B02")
    assert b02["candidates"]["model2"]["status"] == "failed"
    assert not [r for r in score.rounds if r.block_id == "B02" and r.candidate == "model2"]
    assert len([r for r in score.rounds if r.block_id == "B02"]) == 4    # model1←2,3 ; model3←1,2
    assert score.model_averages["model2"] < score.model_averages["model1"]


def test_judge_results_are_cached(tmp_path):
    prepared = prepare()
    with MockLLMServer(responder=responder) as srv:
        cfg = config_for(srv.url)
        run = make_run(tmp_path, cfg, prepared=prepared)
        results = run.run()
        ScoringRun(run, results).run()
        n = len(srv.requests)
        run2 = make_run(tmp_path, cfg, prepared=prepared)
        score = ScoringRun(run2, run2.run()).run()
        assert len(srv.requests) == n and len(score.rounds) == 18


def test_scoring_log_files(tmp_path):
    from pcb_analyzer.rails import RailEdit
    run, results, score, _ = produce_and_score(tmp_path, ("good", "harsh", "wrongconn"))
    write_outputs(run, results)
    log = build_scoring_log(run, results, score, [RailEdit("+5V", "nominal_voltage", 5.0, 5.1)])
    for key in ("mode", "rounds", "block_results", "overall_winner", "merged_vs_best_single", "user_rail_edits",
                "decision_comment"):
        assert key in log
    r = log["rounds"][0]
    assert {"block_id", "candidate", "judge", "scores", "code_validation_score", "comment", "evidence",
            "low_confidence"} <= set(r)
    assert log["user_rail_edits"] == ["+5V: gerilim 5.0 -> 5.1"]
    jpath, mpath = write_scoring_log(tmp_path, log)
    md = mpath.read_text(encoding="utf-8")
    assert "## Karar" in md and "## Blok sonuçları" in md and "Tartışmalı" in md
    assert "bağlantı iddiası tutmuyor" in md          # wrongconn için kod doğrulama ayrıntısı
    assert json.loads(jpath.read_text(encoding="utf-8"))["overall_winner"] == log["overall_winner"]
    mv = log["merged_vs_best_single"]
    assert mv["merged_score"] >= mv["best_single_score"]


def test_bias_correction_neutralises_harsh_judge(tmp_path):
    _, _, raw, _ = produce_and_score(tmp_path / "a", ("good", "harsh", "good"))
    assert raw.overall_winner == "model2"                      # düzeltme yokken sert hakem kazanır
    assert raw.bias_correction["reason"] == "ayarlarda kapalı"
    _, _, fixed, _ = produce_and_score(tmp_path / "b", ("good", "harsh", "good"), bias=True)
    assert fixed.bias_correction["applied"]
    assert fixed.bias_correction["shift"]["model2"] > 3          # sert hakem yukarı kaydırıldı
    avgs = fixed.model_averages
    assert avgs["model1"] == pytest.approx(avgs["model2"]) == pytest.approx(avgs["model3"])
    assert fixed.overall_winner == "model1"                    # eşitlikte model sırası
    assert not any(b["disputed"] for b in fixed.block_results)
    r = fixed.rounds[0]
    assert r.weighted_raw is not None and r.weighted != r.weighted_raw


def test_bias_correction_keeps_real_quality_difference(tmp_path):
    _, _, score, _ = produce_and_score(tmp_path, ("good", "good", "wrongconn"), bias=True)
    assert score.bias_correction["applied"]
    assert score.model_averages["model3"] < score.model_averages["model1"]
    assert all(b["winner"] != "model3" for b in score.block_results)


def test_bias_correction_skipped(tmp_path):
    _, _, two, _ = produce_and_score(tmp_path / "a", ("good", "harsh", "good"), ("model1", "model2"), bias=True)
    assert two.bias_correction == {"applied": False, "reason": "2 model modunda uygulanmaz", "judge_means": {},
                                   "global_mean": None, "shift": {}}
