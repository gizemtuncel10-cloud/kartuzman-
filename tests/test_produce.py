import json
from pathlib import Path
from outfiles import merged as merged_path, model_json, named  # noqa: F401

import pytest

from fake_llm import FakeResult, ScriptedClient, responder
from mock_llm_server import MockLLMServer
from pcb_analyzer.blocks import split_blocks
from pcb_analyzer.config import AppConfig, Patterns
from pcb_analyzer.datasheets.loader import DatasheetIndex, parse_datasheet
from pcb_analyzer.discrepancy import find_discrepancies
from pcb_analyzer.llm import make_client
from pcb_analyzer.llm.client import LLMError
from pcb_analyzer.loading import build_board
from pcb_analyzer.netlist.loader import parse_netlist
from pcb_analyzer.pipeline.produce import CallFailed, ProductionRun, ask_json, write_outputs
from pcb_analyzer.rails import detect_rails, verified_rails
from synthetic import small_board


def prepare():
    netlist, sheets = small_board()
    index = DatasheetIndex([parse_datasheet(d, Path(n)) for n, d in sheets.items()])
    board = build_board(parse_netlist(netlist), index, Patterns())
    board.netlist.sha256 = "sha256:test"
    cands = detect_rails(board, Patterns(), 3)
    rails = verified_rails(cands, cands)
    found = find_discrepancies(board, rails, Patterns())
    blocks = split_blocks(board, rails, 60_000, discrepancies=found)
    return board, rails, blocks, found


def config_for(url, names=("good", "good", "good"), max_out=8192):
    cfg = AppConfig()
    for m, name in zip(cfg.models, names):
        m.api_url, m.model_name, m.max_output_tokens, m.max_retries = url, name, max_out, 0
    cfg.thresholds.max_correction_rounds = 2
    cfg.thresholds.failed_block_retry_wait_s = 0
    cfg.thresholds.make_test_plan = True        # plan dosyalarını da sınayan testler
    cfg.thresholds.local_rail_max = 0         # eski blok yapısını sınayan testler (yerel ray ayrı testte)
    cfg.thresholds.dnp_without_part_number = False   # sentetik kartlarda part_number yok
    return cfg


def make_run(tmp_path, cfg, models=("model1", "model2", "model3"), prepared=None):
    board, rails, blocks, found = prepared or prepare()
    return ProductionRun(board, rails, blocks, found, cfg, list(models), tmp_path,
                         lambda m: make_client(m, cfg, api_key=None))


# --- ask_json -----------------------------------------------------------------------------

def test_ask_json_continuation_joins_parts():
    client = ScriptedClient([FakeResult('{"a": [1, ', finish="length"), FakeResult('2]}')])
    obj, rec = ask_json(client, [{"role": "user", "content": "x"}], lambda o: [], 2)
    assert obj == {"a": [1, 2]} and rec["continuations"] == 1 and rec["attempts"] == 2
    assert client.calls[1][-1]["content"].startswith("Your output was cut off")
    assert client.calls[1][-2] == {"role": "assistant", "content": '{"a": [1, '}


def test_ask_json_correction_then_success():
    client = ScriptedClient([FakeResult("çöp"), FakeResult('{"a": 0}'), FakeResult('{"a": 1}')])
    obj, rec = ask_json(client, [{"role": "user", "content": "x"}],
                        lambda o: [] if o.get("a") == 1 else ["a must be 1"], 3)
    assert obj == {"a": 1} and rec["corrections"] == 2
    assert "invalid JSON" in rec["errors"][0][0] and rec["errors"][1] == ["a must be 1"]
    assert "a must be 1" in client.calls[2][-1]["content"]


def test_ask_json_gives_up():
    client = ScriptedClient([FakeResult('{"a": 0}')] * 3)
    with pytest.raises(CallFailed) as exc:
        ask_json(client, [{"role": "user", "content": "x"}], lambda o: ["bad"], 2)
    assert exc.value.record["corrections"] == 3 and len(client.calls) == 3


def test_ask_json_network_error_propagates():
    client = ScriptedClient([LLMError("Zaman aşımı", retryable=True)])
    with pytest.raises(LLMError):
        ask_json(client, [{"role": "user", "content": "x"}], lambda o: [], 2)


# --- uçtan uca ----------------------------------------------------------------------------

def test_three_models_end_to_end(tmp_path):
    with MockLLMServer(responder=responder) as srv:
        cfg = config_for(srv.url)
        run = make_run(tmp_path, cfg)
        events = []
        results = run.run(events.append)
        outputs = write_outputs(run, results)
        bodies = [r["body"] for r in srv.requests]
    assert set(outputs) == {"model1", "model2", "model3"}
    for info in outputs.values():
        assert info["schema_errors"] == [] and info["complete"] and info["blocks_ok"] == 3

    doc = json.loads(model_json(tmp_path, "model1").read_text(encoding="utf-8"))
    assert doc["meta"]["model"]["id"] == "model1" and doc["board_summary"]["written_by"] == "model1"
    assert doc["board_summary"]["code_validation"]["passed"]
    u4 = next(c for c in doc["components"] if c["refdes"] == "U4")
    pin6 = next(p for p in u4["pins"] if p["pin"] == "6")
    assert pin6["function_source"] == "model_decision" and pin6["discrepancy_id"] == "D002"
    assert pin6["datasheet_function"] == "NC (bağlantısız)"
    u3 = next(c for c in doc["components"] if c["refdes"] == "U3")
    assert u3["role"] == "rol" and next(p for p in u3["pins"] if p["pin"] == "1")["function_source"] == "datasheet"
    assert all(d["model_decision"] == "netlist_trusted" for d in doc["discrepancies"])
    assert all(h["basis"] == "inferred" for h in doc["test_knowledge"]["fault_hints"])
    assert {t["refdes"] for t in doc["test_knowledge"]["test_points"]} == {f"TP{i}" for i in range(1, 8)}
    assert {d["refdes"] for d in doc["test_knowledge"]["dnp_impact"]} == {"R9", "R11", "C14"}
    kinds = {(u["kind"], u["refs"][0]) for u in doc["uncertainties"]}
    assert ("missing_datasheet", "U6") in kinds and ("value_from_mpn", "R5") in kinds
    assert ("needs_human_check", "D001") in kinds
    r9 = next(c for c in doc["components"] if c["refdes"] == "R9")
    assert r9["populated"] is False and r9["block_id"] is None

    # Aynı blok için üç modele birebir aynı girdi gitti.
    per_block = {}
    for body in bodies:
        task = json.loads(body["messages"][1]["content"])
        if "block" in task and len(body["messages"]) == 2:
            per_block.setdefault(task["block"]["block_id"], set()).add(body["messages"][1]["content"])
    assert len(per_block) == 3 and all(len(v) == 1 for v in per_block.values())
    assert sum(1 for e in events if e["type"] == "block") == 9
    assert run.stats["model1"].calls == 4 and run.stats["model1"].prompt_tokens == 4 * 120


def test_correction_rounds_and_failed_blocks(tmp_path):
    with MockLLMServer(responder=responder) as srv:
        cfg = config_for(srv.url, names=("flaky", "hallucin", "fail_B02"))
        run = make_run(tmp_path, cfg)
        results = run.run()
        outputs = write_outputs(run, results)
    flaky = results["model1"]["blocks"]
    assert flaky["B02"]["status"] == "ok" and flaky["B02"]["corrections"] == 1
    assert "missing decisions" in flaky["B02"]["errors"][0][0]
    # Uydurulan parça düzeltme turlarında da kalırsa blok düşürülmez: uydurma atılır, not düşülür.
    hall = results["model2"]["blocks"]["B01"]
    assert all(r["status"] == "ok" for r in results["model2"]["blocks"].values())
    assert "U999" in hall["errors"][0][0] and hall["corrections"] == 3
    assert any("U999" in n for n in hall["repaired"])
    assert "U999" not in {c["refdes"] for c in hall["response"]["components"]}
    assert results["model3"]["blocks"]["B02"]["status"] == "failed"
    assert results["model3"]["blocks"]["B03"]["status"] == "ok"           # başarısız blok diğerlerini durdurmaz
    doc3 = json.loads(outputs["model3"]["path"].read_text(encoding="utf-8"))
    b02 = next(b for b in doc3["blocks"] if b["block_id"] == "B02")
    assert b02["status"] == "failed" and b02["summary"] is None
    assert ("failed_block", "B02") in {(u["kind"], u["refs"][0]) for u in doc3["uncertainties"]}
    assert outputs["model3"]["schema_errors"] == []
    # Ham cevaplar saklanır.
    saved = run.store.load("model3", "B02")
    assert saved["raw"] and saved["raw"][0] == "bozuk { json"


def test_resume_skips_finished_blocks_and_input_change_restarts(tmp_path):
    prepared = prepare()
    with MockLLMServer(responder=responder) as srv:
        cfg = config_for(srv.url)
        make_run(tmp_path, cfg, prepared=prepared).run()
        first = len(srv.requests)
        events = []
        make_run(tmp_path, cfg, prepared=prepared).run(events.append)
        assert len(srv.requests) == first                       # her şey kayıttan
        assert sum(1 for e in events if e.get("status") == "cached") == 9
        board, rails, blocks, found = prepared
        rails = [dict(r, nominal_voltage=5.1) if r["net"] == "+5V" else r for r in rails]
        events = []
        make_run(tmp_path, cfg, prepared=(board, rails, blocks, found)).run(events.append)
        assert len(srv.requests) == 2 * first                   # girdi değişti: baştan
        assert any("girdisi değişti (onaylı raylar)" in e.get("message", "") for e in events)


def test_resume_reruns_only_blocks_whose_input_changed(tmp_path):
    prepared = prepare()
    board, rails, blocks, found = prepared
    n = len(blocks.blocks)
    with MockLLMServer(responder=responder) as srv:
        cfg = config_for(srv.url)
        make_run(tmp_path, cfg, prepared=prepared).run()
        # Model seçimi değişince ortak modellerin kayıtları korunur.
        events = []
        before = len(srv.requests)
        make_run(tmp_path, cfg, ("model1", "model2"), prepared).run(events.append)
        assert len(srv.requests) == before and sum(e.get("status") == "cached" for e in events) == 2 * n
        # Bir parçanın türü değişince yalnız o parçanın bloğu yeniden üretilir.
        target = blocks.block_of["R7"]
        board.netlist.components["R7"].type = "Resistor-Array"
        events = []
        make_run(tmp_path, cfg, prepared=prepared).run(events.append)
    cached = [e for e in events if e.get("status") == "cached"]
    assert len(cached) == 3 * (n - 1) and all(e["block"] != target for e in cached)
    msgs = [e["message"] for e in events if e.get("type") == "log" and "girdisi değişti" in e.get("message", "")]
    assert len(msgs) == 3 and all(m.startswith(f"{target}: girdisi değişti (bloğun parçaları veya türleri)") for m in msgs)


def test_cancel_stops_and_resume_finishes(tmp_path):
    from pcb_analyzer.ui.workers import CancelToken
    prepared = prepare()
    with MockLLMServer(responder=responder) as srv:
        cfg = config_for(srv.url)
        token = CancelToken()

        def on_event(e):
            # model1'in ilk bloğundan sonra iptal: model1'in en az iki bloğu kesin kalır.
            if e["type"] == "block" and e["model"] == "model1":
                token.cancel()
        results = make_run(tmp_path, cfg, ("model1", "model2"), prepared).run(on_event, token)
        assert not results["model1"]["complete"]
        results = make_run(tmp_path, cfg, ("model1", "model2"), prepared).run()
        assert results["model1"]["complete"] and results["model2"]["complete"]


def test_two_model_mode_never_calls_third(tmp_path):
    with MockLLMServer(responder=responder) as srv:
        cfg = config_for(srv.url, names=("good", "flaky", "hallucin"))
        run = make_run(tmp_path, cfg, ("model1", "model2"))
        write_outputs(run, run.run())
        models = {r["body"]["model"] for r in srv.requests}
    assert models == {"good", "flaky"}
    assert not model_json(tmp_path, "model3").exists()
    make_run(tmp_path, cfg, ("model1",))                  # tek model de seçilebilir
    with pytest.raises(ValueError):
        make_run(tmp_path, cfg, ())


def test_small_output_limit_splits_passives(tmp_path):
    with MockLLMServer(responder=responder) as srv:
        cfg = config_for(srv.url, max_out=2_200)
        run = make_run(tmp_path, cfg, ("model1", "model2"))
        power = run.blocks.blocks[0]
        required, _, batches = run.plan_components(power, 2_200)
        assert batches and all(run.board.category(r) != "passive" for r in required)
        results = run.run()
        outputs = write_outputs(run, results)
        batch_calls = [r for r in srv.requests if "components_to_describe" in r["body"]["messages"][1]["content"]]
    assert batch_calls and outputs["model1"]["schema_errors"] == []
    doc = json.loads(outputs["model1"]["path"].read_text(encoding="utf-8"))
    c1 = next(c for c in doc["components"] if c["refdes"] == "C1")
    assert c1["role"] == "pasif"


def test_timed_out_block_is_retried_with_smaller_answers(tmp_path):
    """Zaman aşımına düşen blok, çıktı bütçesi yarıya indirilerek (pasifler ayrı gruplarda) bir kez yeniden denenir."""
    with MockLLMServer(responder=responder) as srv:
        cfg = config_for(srv.url)
        state = {"failed": False}

        def factory(m):
            real = make_client(m, cfg, api_key=None)
            original = real.chat

            def chat(messages, **kw):
                if m.model_id == "model1" and not state["failed"]:
                    state["failed"] = True
                    raise LLMError("Zaman aşımı: 300 sn boyunca cevap akışı durdu.", timeout=True)
                return original(messages, **kw)
            real.chat = chat
            return real

        board, rails, blocks, found = prepare()
        run = ProductionRun(board, rails, blocks, found, cfg, ["model1", "model2"], tmp_path, factory)
        results = run.run()
    first = results["model1"]["blocks"][blocks.blocks[0].block_id]
    assert first["status"] == "ok" and first["split_retry"] is True
    assert "Zaman aşımı" in first["errors"][0][0] and first["strategy"] == "küçük parçalar"
    assert all(r["status"] == "ok" for r in results["model1"]["blocks"].values())


def test_raw_newlines_and_underscore_refdes_do_not_fail(tmp_path):
    """Gerçek kartta görülen hatalar: JSON dizgisinde ham satır sonu ve 'CHASSIS_R1' gibi alt çizgili refdes."""
    from pcb_analyzer.pipeline.block_schema import BlockContext, check_block_response
    from pcb_analyzer.llm.client import parse_json_response
    obj = parse_json_response('{"a": "satır 1\nsatır 2\tsekme"}')
    assert obj["a"] == "satır 1\nsatır 2\tsekme"
    ctx = BlockContext(block_id="B01", components={"CHASSIS_R1"}, required_components={"CHASSIS_R1"},
                       pins={"CHASSIS_R1": {"1", "2"}}, discrepancies={}, dnp_refs=set(),
                       board_refdes={"CHASSIS_R1"}, board_nets={"CHASSIS"})
    resp = {"block_id": "B01", "name": "x", "function": "x", "summary": "x", "signal_flow": "",
            "claims": [{"text": "t", "basis": "netlist", "refs": ["CHASSIS_R1.1", "CHASSIS"], "confidence": "high"}],
            "components": [{"refdes": "CHASSIS_R1", "role": "r", "expected_operation": "e", "confidence": "high",
                            "operating_limits": [{"parameter": "Güç", "pins": ["CHASSIS_R1.1"], "min": None,
                                                  "max": 0.1, "unit": "W", "source": "datasheet"}]}],
            "pin_functions": [], "discrepancy_decisions": [], "test_knowledge": {}}
    assert check_block_response(resp, ctx) == []


def test_finish_with_completed_models(tmp_path):
    """Bitenlerle bitir: iki model bitince üçüncüsü durdurulur, skorlama ve birleştirme bitenlerle yapılır."""
    from pcb_analyzer.pipeline.finalize import finalize
    from pcb_analyzer.pipeline.judge import ScoringRun
    from pcb_analyzer.ui.workers import CancelToken
    with MockLLMServer(responder=responder, slow_seconds=0.4) as srv:
        cfg = config_for(srv.url, names=("good", "good", "slow"))
        cfg.models[2].timeout_s = 10
        run = make_run(tmp_path, cfg)
        stop = CancelToken()
        done = []

        def on_event(e):
            if e["type"] == "model_done" and not e["cancelled"]:
                done.append(e["model"])
                if len(done) == 2:
                    stop.cancel()

        results = run.run(on_event, None, stop)
        assert set(done) == {"model1", "model2"}
        assert results["model1"]["complete"] and results["model2"]["complete"]
        assert not results["model3"]["complete"]
        run.restrict_models(["model1", "model2"])
        results = {m: results[m] for m in run.model_ids}
        score = ScoringRun(run, results).run()
        final = finalize(run, results, score, [])
    assert score.mode == "2_models" and final["merged"]["meta"]["scoring_mode"] == "2_models"
    with pytest.raises(ValueError):
        run.restrict_models(["model1"])


def _run_with(tmp_path, srv, chat_wrapper, names=("good", "good")):
    cfg = config_for(srv.url, names=names + ("good",) * (3 - len(names)))

    def factory(m):
        real = make_client(m, cfg, api_key=None)
        original = real.chat
        real.chat = lambda messages, **kw: chat_wrapper(m.model_id, original, messages, **kw)
        return real

    board, rails, blocks, found = prepare()
    run = ProductionRun(board, rails, blocks, found, cfg, ["model1", "model2"], tmp_path, factory)
    return run, run.run()


def test_block_falls_back_to_one_part_per_call(tmp_path):
    """Büyük cevaplar sürekli bozuk gelirse blok parça parça (her entegre ayrı çağrıda) analiz edilir."""
    def chat(mid, original, messages, **kw):
        task = json.loads(messages[1]["content"])
        if mid == "model1" and task.get("required_components"):
            return FakeResult("bozuk { json")                     # bileşenli ana çağrı hep bozuk
        return original(messages, **kw)

    with MockLLMServer(responder=responder) as srv:
        run, results = _run_with(tmp_path, srv, chat)
    recs = results["model1"]["blocks"]
    assert all(r["status"] == "ok" for r in recs.values())
    # Yarım bütçeli plan bloğu birden çok çağrıya bölebilir (bileşenler ayrı çağrılarda); o da olmazsa parça parça.
    assert {r.get("strategy") for r in recs.values()} <= {"küçük parçalar", "parça parça"}


def test_failed_blocks_are_retried_after_the_model_finishes(tmp_path):
    """Geçici sunucu hatası: üç plan da düşse bile model bitince başarısız blok yeniden denenir."""
    state = {"left": 3}

    def chat(mid, original, messages, **kw):
        if mid == "model1" and state["left"] > 0:
            state["left"] -= 1
            raise LLMError("Sunucu hatası (HTTP 503)", 503, retryable=True)
        return original(messages, **kw)

    with MockLLMServer(responder=responder) as srv:
        run, results = _run_with(tmp_path, srv, chat)
    recs = results["model1"]["blocks"]
    first = recs[run.blocks.blocks[0].block_id]
    assert all(r["status"] == "ok" for r in recs.values())
    assert first["retry_pass"] == 1 and run.stats["model1"].blocks_failed == 0


def test_configuration_errors_are_not_retried(tmp_path):
    calls = {"n": 0}

    def chat(mid, original, messages, **kw):
        if mid == "model1":
            calls["n"] += 1
            raise LLMError("Yetki reddedildi (HTTP 401).", 401)
        return original(messages, **kw)

    with MockLLMServer(responder=responder) as srv:
        run, results = _run_with(tmp_path, srv, chat)
    recs = results["model1"]["blocks"]
    assert all(r["status"] == "failed" and r["fatal"] for r in recs.values())
    assert calls["n"] == len(recs) + 1          # blok başına tek deneme (+ kart özeti); planlar/turlar boşa denenmez


# --- çıktı sınırında kesilen cevap (kullanıcı bildirimi 2026-11-03) ------------------------------

class _LimitClient(ScriptedClient):
    class model:                      # istemcinin model ayarı gibi: çıktı sınırı 8192 token
        max_output_tokens = 8192


def test_cut_at_limit_without_length_finish_reason_gets_continuation():
    """Sunucu kesilen cevabı 'stop' ile bildirse de (sınıra yakın token + yarım JSON) devam turu istenir."""
    client = _LimitClient([FakeResult('{"a": [1, 2], "refde', finish="stop", completion=8150),
                           FakeResult('s": "R1"}', finish="stop", completion=10)])
    obj, rec = ask_json(client, [{"role": "user", "content": "x"}], lambda o: [], 2)
    assert obj == {"a": [1, 2], "refdes": "R1"} and rec["continuations"] == 1 and rec["corrections"] == 0


def test_unfinished_json_far_from_limit_is_not_a_continuation():
    client = _LimitClient([FakeResult('{"a": [1, 2], "b', finish="stop", completion=40),
                           FakeResult('{"a": 1}', finish="stop", completion=10)])
    obj, rec = ask_json(client, [{"role": "user", "content": "x"}], lambda o: [], 2)
    assert rec["continuations"] == 0 and obj == {"a": [1, 2]}    # yarım kalan son anahtar atıldı


def test_truncated_inside_key_is_closed_at_last_complete_item():
    from pcb_analyzer.llm.client import parse_json_response
    text = '{"block_id": "B01", "components": [{"refdes": "R1", "role": "çekme"}, {"refde'
    assert parse_json_response(text) == {"block_id": "B01", "components": [{"refdes": "R1", "role": "çekme"}]}
    text = '{"claims": [{"text": "U1 \\"EN\\" pini", "refs": ["U1"]}, {"text": "x", "re'
    assert parse_json_response(text)["claims"] == [{"text": 'U1 "EN" pini', "refs": ["U1"]}, {"text": "x"}]


# --- kendini tekrar eden model (kullanıcı bildirimi 2026-11-03) ----------------------------------

def test_repeating_output_is_trimmed_without_continuation():
    """4.178 token'lık bloğun cevabı 3 × 8.192 token'ı doldurup bitmedi: model aynı öğeyi tekrar ediyordu."""
    item = '{"pin": "3", "expected_connection": "giriş", "check_status": "ok", "check_note": "aynı not"}, '
    head = '{"block_id": "B01", "name": "Güç", "pin_checks": [{"pin": "1", "check_status": "ok"}, '
    looping = head + item * 400                              # sınırda kesildi, hâlâ tekrar ediyor
    client = _LimitClient([FakeResult(looping[:24000], finish="stop", completion=8192)])
    obj, rec = ask_json(client, [{"role": "user", "content": "x"}], lambda o: [], 2)
    assert rec["continuations"] == 0 and rec["loop_trimmed"] == 1 and rec["attempts"] == 1
    assert obj["block_id"] == "B01"
    assert 2 <= len(obj["pin_checks"]) <= 3                 # tekrar atıldı, ilk öğeler korundu


def test_normal_long_output_is_not_mistaken_for_a_loop():
    from pcb_analyzer.pipeline.produce import _trim_repetition
    items = ", ".join(f'{{"refdes": "R{i}", "role": "çekme direnci {i}", "net": "N${1000 + i}"}}' for i in range(400))
    assert _trim_repetition('{"components": [' + items) is None


def test_multi_call_block_keeps_whole_connectivity(tmp_path):
    """Tek çağrıya sığmayan blok bölünmez: parça çağrıları + son blok çağrısı; her çağrıda bloğun tüm
    bileşen listesi bulunur (kullanıcı isteği 2026-11-03)."""
    seen = []

    def chat(mid, original, messages, **kw):
        seen.append(json.loads(messages[1]["content"]))
        return original(messages, **kw)

    with MockLLMServer(responder=responder) as srv:
        cfg = config_for(srv.url)
        for m in cfg.models:
            m.max_output_tokens = 1500          # bloklar tek çağrıya sığmasın

        def factory(m):
            real = make_client(m, cfg, api_key=None)
            original = real.chat
            real.chat = lambda messages, **kw: chat(m.model_id, original, messages, **kw)
            return real

        board, rails, blocks, found = prepare()
        run = ProductionRun(board, rails, blocks, found, cfg, ["model1"], tmp_path, factory)
        results = run.run()
    recs = results["model1"]["blocks"]
    assert all(r["status"] == "ok" for r in recs.values())
    assert any(r.get("calls_planned", 1) > 1 for r in recs.values())
    members = {b.block_id: set(b.components) for b in run.blocks.blocks}
    batches = [t for t in seen if "components_to_describe" in t]
    assert batches
    for task in batches:
        assert {c["refdes"] for c in task["block"]["components"]} == members[task["block"]["block_id"]]
    finals = [t for t in seen if "component_notes" in t]
    assert finals and all(t["required_components"] == [] for t in finals)
    for block in run.blocks.blocks:
        got = {c["refdes"] for c in recs[block.block_id]["response"]["components"]}
        assert {r for r in block.components if board.category(r) != "test_point"} <= got


def test_summary_accepts_lists_wrappers_and_empty_sections():
    """Kullanıcı bildirimi 2026-11-05: iki kartta "Kart özeti başarısız: 3 düzeltme turundan sonra geçerli cevap
    alınamadı". Model bölümleri liste/nesne yazar, sarmalar ya da boş bırakırsa özet düşürülmez."""
    from pcb_analyzer.pipeline.block_schema import check_summary, normalize_summary, repair_summary
    raw = {"board_summary": {"Executive": "Kart -5 V üretir.", "technical": ["U1 regülatör.", "U2 evirici."],
                             "power_architecture": [{"rail": "+5V", "source": "U1"}], "signal_chain": "",
                             "interfaces": None, "test_considerations": "TP1 ölçülür.", "risks": ""}}
    assert check_summary(raw) == []
    norm = normalize_summary(raw)
    assert norm["executive"] == "Kart -5 V üretir."
    assert norm["technical"] == "U1 regülatör.\nU2 evirici."
    assert norm["power_architecture"] == "rail: +5V; source: U1"
    assert norm["signal_chain"] is None and norm["risks"] is None
    assert check_summary({"technical": "x"}) and check_summary([1])
    fixed, notes = repair_summary({"executive": "a"})
    assert fixed["executive"] == "a" and any("technical" in n for n in notes)


def test_summary_with_bad_sections_does_not_fail(tmp_path):
    def chat(mid, original, messages, **kw):
        task = json.loads(messages[1]["content"])
        if "Write the board summary" in task.get("task", ""):
            return FakeResult(json.dumps({"executive": "Özet.", "technical": [{"blok": "B01", "not": "güç"}],
                                          "power_architecture": [], "signal_chain": "", "interfaces": "",
                                          "test_considerations": "", "risks": ""}, ensure_ascii=False))
        return original(messages, **kw)

    with MockLLMServer(responder=responder) as srv:
        run, results = _run_with(tmp_path, srv, chat)
    summary = results["model1"]["summary"]
    assert summary["status"] == "ok"
    assert summary["response"]["technical"] == "blok: B01; not: güç"
    assert summary["response"]["risks"] is None
