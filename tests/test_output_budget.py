"""Blok ayırma çıktı sınırına da bakar (kullanıcı bildirimi 2026-11-03: kart iki büyük bloğa ayrılmış,
her bloğun cevabı 8.192 token sınırında kesiliyordu)."""
from pathlib import Path

from pcb_analyzer.blocks import apply_block_edits, split_blocks
from pcb_analyzer.config import AppConfig, Patterns
from pcb_analyzer.datasheets.loader import DatasheetIndex, parse_datasheet
from pcb_analyzer.discrepancy import find_discrepancies
from pcb_analyzer.loading import build_board
from pcb_analyzer.netlist.loader import parse_netlist
from pcb_analyzer.output_estimate import main_output_tokens, output_budget
from pcb_analyzer.rails import detect_rails, verified_rails
from synthetic import large_board


def prepared(channels=40):
    nl, sheets = large_board(channels)
    index = DatasheetIndex([parse_datasheet(d, Path(n)) for n, d in sheets.items()])
    board = build_board(parse_netlist(nl), index, Patterns())
    cands = detect_rails(board, Patterns(), 3)
    rails = verified_rails(cands, cands)
    return board, rails, find_discrepancies(board, rails, Patterns())


def test_long_answer_does_not_split_the_block_but_the_calls():
    """Kullanıcı isteği 2026-11-03 (bağlam kopmasın): cevabı çıktı sınırına sığmayan blok bölünmez,
    birden çok çağrıda üretilir."""
    board, rails, found = prepared()
    plain = split_blocks(board, rails, 400_000, discrepancies=found)
    assert max(main_output_tokens(board, b.components) for b in plain.blocks) > 5_734   # tek çağrıya sığmaz
    out = int(8192 * 0.7)
    result = split_blocks(board, rails, 400_000, discrepancies=found, output_budget=out)
    assert [b.components for b in result.blocks] == [b.components for b in plain.blocks]
    big = [b for b in result.blocks if b.est_output_tokens > out]
    assert big and all(b.est_calls > 1 and "cevap" in b.call_note for b in big)
    assert any("birden çok çağrıda" in n for n in result.notes)


def test_call_plan_groups_fit_the_output_limit():
    from pcb_analyzer.call_plan import plan_block_calls
    from pcb_analyzer.output_estimate import OUTPUT_SAFETY, component_output_tokens
    board, rails, found = prepared()
    result = split_blocks(board, rails, 400_000, discrepancies=found, output_budget=int(8192 * 0.7))
    block = max(result.blocks, key=lambda b: b.est_output_tokens)
    plan = plan_block_calls(board, block, result.payloads[block.block_id], result.budget, 8192, 3.0, 0)
    assert not plan.single and len(plan.groups) > 1
    main = [r for g in plan.groups for r in g]
    assert len(main) == len(set(main))
    assert set(main) | {r for g in plan.passive_batches for r in g} | set(plan.optional) == set(block.components)
    for g in plan.groups:
        if len(g) > 1:
            assert sum(component_output_tokens(board, r) for r in g) <= 8192 * OUTPUT_SAFETY


def test_measured_factor_means_more_calls_not_more_blocks():
    board, rails, found = prepared()
    out = int(8192 * 0.7)
    normal = split_blocks(board, rails, 400_000, discrepancies=found, output_budget=out)
    longer = split_blocks(board, rails, 400_000, discrepancies=found, output_budget=out, output_factor=2.0)
    assert len(longer.blocks) == len(normal.blocks)
    assert sum(b.est_calls for b in longer.blocks) > sum(b.est_calls for b in normal.blocks)


def test_merge_is_not_rejected_for_a_long_answer():
    board, rails, found = prepared(20)
    out = int(8192 * 0.7)
    result = split_blocks(board, rails, 400_000, discrepancies=found, output_budget=out)
    blocks = result.blocks
    assert len(blocks) >= 2
    edit = {"op": "merge", "anchors": [blocks[0].components[0], blocks[1].components[0]]}
    edited, applied, rejected = apply_block_edits(board, rails, result, [edit], discrepancies=found)
    assert applied and not rejected
    assert edited.output_budget == out
    assert len(edited.blocks) == len(blocks) - 1


def test_output_budget_uses_smallest_enabled_model():
    cfg = AppConfig()
    for m, limit in zip(cfg.models, (16384, 8192, 32768)):
        m.max_output_tokens, m.enabled = limit, True
    assert output_budget(cfg) == int(8192 * 0.7)
    assert output_budget(cfg, ["model1", "model3"]) == int(16384 * 0.7)


def test_production_measures_output_factor(tmp_path):
    from fake_llm import responder
    from mock_llm_server import MockLLMServer
    from test_produce import config_for, make_run
    with MockLLMServer(responder=responder) as srv:
        cfg = config_for(srv.url)
        run = make_run(tmp_path, cfg, ("model1",))
        run.run()
    assert run.output_ratios and all(r > 0 for r in run.output_ratios)
    factor = run.calibrated_output_factor()
    assert factor is not None and 1.0 <= factor <= 4.0
    assert cfg.thresholds.output_token_factor == max(1.0, factor) or cfg.thresholds.output_token_factor == 1.0
