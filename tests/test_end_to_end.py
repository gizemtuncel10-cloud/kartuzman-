"""Uçtan uca: dosyadan çıktıya tüm hat, sahte sunucuyla (SPEC 10)."""
import json
from outfiles import merged as merged_path, model_json, named  # noqa: F401
from pathlib import Path

import pytest

from fake_llm import responder
from mock_llm_server import MockLLMServer
from pcb_analyzer import cli
from pcb_analyzer.config import AppConfig, save_config
from pcb_analyzer.pipeline.assemble import validate_board_info
from pcb_analyzer.pipeline.export import clear_run_cache, export_outputs, split_by_block
from synthetic import fpga_board, large_board, small_board

ALL_SUFFIXES = ["merged_analiz.json", "scoring_log.md", "scoring_log.json", "test_plan.xlsx", "test_plan.csv"]


def write_board(folder: Path, builder, *args) -> tuple[Path, Path]:
    netlist, sheets = builder(*args)
    folder.mkdir(parents=True, exist_ok=True)
    nl = folder / "board.json"
    nl.write_text(json.dumps(netlist, ensure_ascii=False), encoding="utf-8")
    ds = folder / "ds"
    ds.mkdir(exist_ok=True)
    for name, data in sheets.items():
        (ds / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return nl, ds


def config_for(url, names=("good", "good", "wrongconn")) -> AppConfig:
    cfg = AppConfig()
    for m, name in zip(cfg.models, names):
        m.api_url, m.model_name, m.max_retries = url, name, 0
    cfg.thresholds.failed_block_retry_wait_s = 0
    cfg.thresholds.make_test_plan = True        # plan dosyalarını da sınayan testler
    cfg.thresholds.local_rail_max = 0         # eski blok yapısını sınayan testler (yerel ray ayrı testte)
    cfg.thresholds.dnp_without_part_number = False   # sentetik kartlarda part_number yok
    return cfg


@pytest.fixture(scope="module")
def small_outputs(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2e")
    nl, ds = write_board(tmp / "in", small_board)
    out = tmp / "out"
    with MockLLMServer(responder=responder) as srv:
        logs = []
        result = cli.run_all(nl, ds, out, config_for(srv.url), ["model1", "model2", "model3"], log=logs.append)
    return out, result, logs


def test_cli_run_all_writes_every_output(small_outputs):
    out, result, logs = small_outputs
    assert all(named(out, s).exists() for s in ALL_SUFFIXES)
    tag = merged_path(out).name[: -len("_merged_analiz.json")]
    assert tag and all(named(out, s).name == f"{tag}_{s}" for s in ALL_SUFFIXES)     # hepsi aynı kart no ile
    files = [model_json(out, m) for m in ("model1", "model2", "model3")] + [merged_path(out)]
    assert all(f.name.startswith(tag + "_") and f.name.endswith("_analiz.json") for f in files)
    for path in files:
        doc = json.loads(path.read_text(encoding="utf-8"))
        assert validate_board_info(doc) == [], path.name
    merged = json.loads(merged_path(out).read_text(encoding="utf-8"))
    assert "model3" not in merged["meta"]["source_model_map"].values()   # yanlış bağlantı yazan kazanamaz
    assert any("UYARI -5V" in line for line in logs)                      # ters besleme uyarısı loglandı
    assert any(line.startswith("Bitti.") for line in logs)


def test_split_by_block(small_outputs):
    out, _, _ = small_outputs
    doc = json.loads(merged_path(out).read_text(encoding="utf-8"))
    parts = split_by_block(doc)
    assert set(parts) == {"B01.json", "B02.json", "B03.json", "index.json"}
    analog = next(v for k, v in parts.items() if k != "index.json" and "U4" in v["block"]["components"])
    assert {d["refdes"] for d in analog["discrepancies"]} == {"U4"}
    assert {c["refdes"] for c in analog["components"]} == set(analog["block"]["components"])
    assert {t["refdes"] for t in analog["test_knowledge"]["test_points"]} == {"TP4", "TP5", "TP7"}
    assert {d["refdes"] for d in analog["test_knowledge"]["dnp_impact"]} == {"R9", "C14"}
    assert all(f["block_id"] == analog["block"]["block_id"] for f in analog["test_knowledge"]["fault_hints"])
    assert parts["index.json"]["files"] == ["B01.json", "B02.json", "B03.json"]
    total = sum(len(v["components"]) for k, v in parts.items() if k != "index.json")
    assert total == sum(1 for c in doc["components"] if c["block_id"])


def test_export_and_clear(small_outputs, tmp_path):
    out, _, _ = small_outputs
    copied = export_outputs(out, tmp_path / "paylas", split=True)
    names = {p.relative_to(tmp_path / "paylas").as_posix() for p in copied}
    assert all(named(tmp_path / "paylas", s).exists() for s in ALL_SUFFIXES) and "merged_blocks/index.json" in names and "bloklar/00_ozet.md" in names
    assert not (tmp_path / "paylas" / ".pcb_run").exists()                # ham cevaplar kopyalanmaz
    with pytest.raises(ValueError):
        export_outputs(out, out)
    assert (out / ".pcb_run").exists()
    assert clear_run_cache(out) > 0 and not (out / ".pcb_run").exists()
    assert clear_run_cache(out) == 0
    assert merged_path(out).exists()


def test_cli_main_entrypoint(tmp_path, monkeypatch, capsys):
    nl, ds = write_board(tmp_path / "in", small_board)
    monkeypatch.setenv("PCB_ANALYZER_CONFIG_DIR", str(tmp_path / "cfg"))
    with MockLLMServer(responder=responder) as srv:
        save_config(config_for(srv.url, ("good", "good", "good")))
        code = cli.main(["--netlist", str(nl), "--datasheets", str(ds), "--out", str(tmp_path / "out"),
                         "--models", "model1,model2", "--writer", "model2"])
    assert code == 0
    merged = json.loads(merged_path(tmp_path / "out").read_text(encoding="utf-8"))
    assert merged["board_summary"]["written_by"] == "model2" and merged["meta"]["scoring_mode"] == "2_models"
    assert not model_json(tmp_path / "out", "model3").exists()
    assert "Bitti." in capsys.readouterr().out
    assert cli.main(["--netlist", str(tmp_path / "yok.json"), "--out", str(tmp_path / "o2"),
                     "--models", "model1,model2"]) == 1
    assert "HATA" in capsys.readouterr().err


def test_medium_board_end_to_end_with_bias_correction(tmp_path):
    nl, ds = write_board(tmp_path / "in", large_board, 60)
    with MockLLMServer(responder=responder) as srv:
        cfg = config_for(srv.url, ("good", "harsh", "good"))
        cfg.thresholds.block_max_ics = 6
        result = cli.run_all(nl, ds, tmp_path / "out", cfg, ["model1", "model2", "model3"], log=lambda *_: None)
    score = result["score"]
    assert len(score.block_results) >= 10
    assert score.bias_correction["applied"]
    assert score.overall_winner != "model2"            # sert hakem kendini kazandıramaz
    merged = result["final"]["merged"]
    assert merged["meta"]["complete"] and result["final"]["schema_errors"] == []
    assert len(merged["components"]) == len(json.loads(nl.read_text(encoding="utf-8"))["components"])


def test_hub_board_end_to_end(tmp_path):
    """FPGA'lı kart: merkez bloğu ve çevre blokları üretimden birleştirmeye ve soru-cevaba kadar çalışır."""
    from pcb_analyzer.chat import BoardKnowledge
    nl, ds = write_board(tmp_path / "in", fpga_board)
    with MockLLMServer(responder=responder) as srv:
        result = cli.run_all(nl, ds, tmp_path / "out", config_for(srv.url, ("good", "good", "good")),
                             ["model1", "model2"], log=lambda *_: None)
    merged = result["final"]["merged"]
    assert merged["meta"]["complete"] and result["final"]["schema_errors"] == []
    hub = next(b for b in merged["blocks"] if "U1" in b["components"])
    assert hub["name"] and "U30" not in hub["components"]
    u1 = BoardKnowledge(merged, result["board"]).component_context("U1", with_datasheet=True)
    assert len(u1["datasheet"]["pins"]) < 484 and "omitted_pins" in u1["datasheet"]


def test_cli_single_model(tmp_path):
    from fake_llm import responder
    from mock_llm_server import MockLLMServer
    from synthetic import small_board
    nl, ds = write_board(tmp_path / "kart", small_board)
    with MockLLMServer(responder=responder) as srv:
        logs = []
        result = cli.run_all(nl, ds, tmp_path / "out", config_for(srv.url), ["model1"], log=logs.append)
    assert result["score"] is None and result["final"] is None
    out = tmp_path / "out"
    assert model_json(out, "model1").exists() and named(out, "test_plan.xlsx").exists()
    assert named(out, "test_plan.csv").exists() and (out / "bloklar").is_dir() and not merged_path(out).exists()
    assert any("tek model: model1" in line for line in logs)


def test_test_plan_can_be_turned_off(tmp_path):
    """Kullanıcı isteği 2026-11-03: test planı oluşturulmasın (varsayılan kapalı)."""
    assert AppConfig().thresholds.make_test_plan is False
    nl, ds = write_board(tmp_path / "kart", small_board)
    out = tmp_path / "out"
    out.mkdir()
    (out / "test_plan.xlsx").write_text("eski", encoding="utf-8")        # önceki sürümden kalan (eski ad)
    with MockLLMServer(responder=responder) as srv:
        cfg = config_for(srv.url)
        cfg.thresholds.make_test_plan = False
        result = cli.run_all(nl, ds, out, cfg, ["model1", "model2"], log=lambda *_: None)
    names = {p.name for p in out.iterdir()}
    assert not any("test_plan" in n for n in names)
    assert result["final"]["merged"]["test_knowledge"]["test_plan"] == []
    model1 = json.loads(model_json(out, "model1").read_text(encoding="utf-8"))
    assert model1["test_knowledge"]["test_plan"] == [] and result["final"]["schema_errors"] == []
