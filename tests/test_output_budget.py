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


def test_blocks_are_split_so_answers_fit_the_output_limit():
    board, rails, found = prepared()
    plain = split_blocks(board, rails, 400_000, discrepancies=found)
    assert max(main_output_tokens(board, b.components) for b in plain.blocks) > 5_734   # tek blok, sığmaz
    out = int(8192 * 0.7)
    result = split_blocks(board, rails, 400_000, discrepancies=found, output_budget=out)
    assert len(result.blocks) > len(plain.blocks)
    multi = [b for b in result.blocks if len(b.components) > 1]
    assert all(b.est_output_tokens <= out for b in multi)
    assert any("çıktı sınırına göre" in n for n in result.notes)
    assert sorted(r for b in result.blocks for r in b.components) == sorted(r for b in plain.blocks for r in b.components)


def test_measured_factor_makes_blocks_smaller():
    board, rails, found = prepared()
    out = int(8192 * 0.7)
    normal = split_blocks(board, rails, 400_000, discrepancies=found, output_budget=out)
    longer = split_blocks(board, rails, 400_000, discrepancies=found, output_budget=out, output_factor=2.0)
    assert len(longer.blocks) > len(normal.blocks)
    assert all(b.est_output_tokens <= out for b in longer.blocks if len(b.components) > 1)


def test_edit_that_overflows_output_is_rejected():
    board, rails, found = prepared(20)
    out = int(8192 * 0.7)
    result = split_blocks(board, rails, 400_000, discrepancies=found, output_budget=out)
    functional = [b for b in result.blocks if b.kind == "functional"]
    assert len(functional) >= 2
    edit = {"op": "merge", "anchors": [functional[0].components[0], functional[1].components[0]]}
    big = sum(main_output_tokens(board, b.components) for b in functional[:2])
    edited, applied, rejected = apply_block_edits(board, rails, result, [edit], discrepancies=found)
    if big > out:
        assert rejected and not applied and "bütçe" in rejected[0][1]
    assert edited.output_budget == out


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
