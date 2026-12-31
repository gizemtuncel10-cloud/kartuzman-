"""Bağlam penceresi aşımı (kullanıcı bildirimi, 2026-12-31): B193–B195, B07 ve B03 'Request exceeds the model's
context window' ile düşüyordu. Kısaltma yalnız istek sığmayınca devreye girer."""
import json
from pathlib import Path

import pytest

from fake_llm import FakeResult, ScriptedClient, responder
from pcb_analyzer.blocks import split_blocks
from pcb_analyzer.config import Patterns
from pcb_analyzer.datasheets.loader import DatasheetIndex, parse_datasheet
from pcb_analyzer.llm.client import LLMError, _http_error
from pcb_analyzer.loading import build_board
from pcb_analyzer.netlist.loader import parse_netlist
from pcb_analyzer.pipeline.assemble import assemble_model_json
from pcb_analyzer.pipeline.produce import ProductionRun, ask_json
from pcb_analyzer.rails import detect_rails, verified_rails
from synthetic import fpga_board
from test_produce import config_for, prepare

OVER = "İstek reddedildi (HTTP 400): Request exceeds the model's context window"


class WindowClient:
    """Bir sınırdan uzun isteği gerçek sunucu gibi reddeder."""

    def __init__(self, limit, reply):
        self.limit, self.reply, self.sent, self.rejected = limit, reply, [], 0

    def chat(self, messages, json_mode=True, max_tokens=None):
        size = sum(len(m["content"]) for m in messages)
        if size > self.limit:
            self.rejected += 1
            raise LLMError(OVER, 400, overflow=True)
        self.sent.append(messages)
        out = self.reply(messages, len(self.sent))
        return out if isinstance(out, FakeResult) else FakeResult(out)


def test_overflow_is_recognised():
    import httpx
    err = lambda s, m: _http_error(s, httpx.Response(s, json={"error": {"message": m}}))   # noqa: E731
    assert err(400, "Request exceeds the model's context window").overflow
    assert err(400, "This model's maximum context length is 8192 tokens").overflow
    assert not err(400, "invalid temperature").overflow and not err(500, "context window").overflow


def test_corrections_drop_old_answers_only_when_they_do_not_fit():
    base = [{"role": "user", "content": "x" * 1000}]
    check = lambda o: [] if o.get("ok") else ["eksik"]                                     # noqa: E731
    reply = lambda m, n: '{"ok": true}' if n == 4 else json.dumps({"a": f"{n}" * 600})      # noqa: E731
    big = WindowClient(10 ** 9, reply)
    assert ask_json(big, base, check, 3)[0] == {"ok": True}
    assert [len(m) for m in big.sent] == [1, 3, 5, 7]                 # sığarken önceki davranış aynen
    small = WindowClient(2200, reply)
    obj, rec = ask_json(small, base, check, 3)
    assert obj == {"ok": True} and rec["overflows"] == 2
    assert [len(m) for m in small.sent] == [1, 3, 3, 3]
    assert "3" * 600 in small.sent[3][1]["content"]                   # en son cevap kalır


def test_overflow_in_corrections_falls_back_to_last_answer():
    base = [{"role": "user", "content": "x" * 1000}]
    client = WindowClient(1001, lambda m, n: '{"a": 1}')
    obj, rec = ask_json(client, base, lambda o: ["eksik"], 3, repair=lambda o: (o, ["onarıldı"]))
    assert obj == {"a": 1} and rec["repaired"][0] == "onarıldı"
    with pytest.raises(LLMError):
        ask_json(WindowClient(10, lambda m, n: "{}"), base, lambda o: [], 3)


def test_overflow_in_continuation_keeps_partial_text():
    base = [{"role": "user", "content": "x" * 1000}]
    client = WindowClient(1010, lambda m, n: FakeResult('{"a": [1, 2', finish="length"))
    obj, _ = ask_json(client, base, lambda o: [], 0)
    assert obj == {"a": [1, 2]}


def test_other_errors_still_propagate():
    client = ScriptedClient([LLMError("bozuk istek", 400)])
    with pytest.raises(LLMError):
        ask_json(client, [{"role": "user", "content": "x"}], lambda o: [], 2, fallbacks=lambda: iter(()))


def _run(tmp_path, client, prepared):
    cfg = config_for("http://x", ("good",))
    return ProductionRun(*prepared, cfg, ["model1"], tmp_path, lambda m: client)


def _reply(messages, _n):
    out = responder(messages, "good")
    return out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)


def test_huge_datasheet_is_shortened_and_reported(tmp_path):
    board, rails, blocks, found = prepare()
    ref = next(r for r in board.netlist.components if board.category(r) == "ic" and board.datasheet_for(r))
    ds = board.datasheet_for(ref)
    ds.specs = dict(ds.specs or {}, uzun="x" * 200_000)
    blocks = split_blocks(board, rails, 60_000, discrepancies=found)
    client = WindowClient(150_000, _reply)
    run = _run(tmp_path, client, (board, rails, blocks, found))
    results = run.run(lambda e: None)
    recs = results["model1"]["blocks"]
    assert all(r["status"] == "ok" for r in recs.values()) and client.rejected
    trimmed = [b for b, r in recs.items() if r.get("input_trimmed")]
    assert trimmed
    doc = assemble_model_json(board, rails, blocks, found, "model1", "good", results["model1"])
    assert any(u["kind"] == "input_trimmed" for u in doc["uncertainties"])


def test_answered_parts_are_not_asked_again(tmp_path):
    board, rails, blocks, found = prepare()
    asked, fail = [], [True]

    def reply(messages, n):
        task = json.loads(messages[1]["content"])
        if "components_to_describe" in task and len(messages) > 2:
            pass                                          # düzeltme turu: aynı çağrının devamı
        elif "components_to_describe" in task:
            asked.extend(task["components_to_describe"])
        elif task.get("block") and fail[0]:
            raise LLMError("geçici", 500)
        return _reply(messages, n)
    run = _run(tmp_path, WindowClient(10 ** 9, reply), (board, rails, blocks, found))
    run.config.thresholds.failed_block_retry_passes = 0
    block = max(blocks.blocks, key=lambda b: len(b.components))
    model = run.models[0]
    from pcb_analyzer.tokens import TokenCalibrator
    args = (run.client_factory(model), model, block, TokenCalibrator(3.0), lambda i: None, None)
    assert run._produce_block(*args)["status"] == "failed"
    first = list(asked)
    assert first and len(first) == len(set(first))
    fail[0] = False
    rec = run._produce_block_once(*args, 2048, True)
    assert rec["status"] == "ok" and asked == first
    assert {c["refdes"] for c in rec["response"]["components"]} >= set(first)


def shared_net_board(shared="ORTAK"):
    nl, sheets = fpga_board()
    nets = {n["name"]: n for n in nl["nets"]}
    for k in range(1, 6):
        pins = [{"pin": str(i), "net": shared if i <= 160 else f"BP_{i}"} for i in range(1, 181)]
        nl["components"].append({"refdes": f"J9{k}", "type": "Connector", "populated": True, "pins": pins})
        for p in pins:
            nets.setdefault(p["net"], {"name": p["net"], "class": "signal", "connections": []})["connections"].append(
                {"refdes": f"J9{k}", "pin": p["pin"]})
    nl["nets"] = list(nets.values())
    index = DatasheetIndex([parse_datasheet(d, Path(n)) for n, d in sheets.items()])
    board = build_board(parse_netlist(nl), index, Patterns())
    cands = detect_rails(board, Patterns(), 3)
    return board, verified_rails(cands, cands)


def test_net_with_hundreds_of_connector_pins_does_not_explode_the_board():
    board, rails = shared_net_board()
    result = split_blocks(board, rails, 112_200)
    assert not result.over_budget() and len(result.blocks) < 12 and result.link_limit
    assert any("karşı uç yazıldı" in n for n in result.notes)
    roomy = split_blocks(board, rails, 10 ** 7)          # bütçe yetiyorsa liste kısaltılmaz
    assert not roomy.link_limit
    assert any(len(x["to"]) > 100 for p in roomy.payloads.values() for x in p.get("connector_links", []))


def test_keep_awake_is_released_after_errors(monkeypatch):
    from pcb_analyzer.ui import awake
    calls = []
    monkeypatch.setattr(awake, "_set_state", calls.append)
    with pytest.raises(ValueError), awake.keep_awake():
        raise ValueError
    assert calls == [0x80000001, 0x80000000]


def test_none_pins_become_unconnected_only_when_the_board_overflows():
    from pcb_analyzer.blocks import analyse_blocks
    board, rails = shared_net_board("$NONE$")
    result, found = analyse_blocks(board, rails, Patterns(), 112_200)
    assert "$NONE$" not in board.netlist.nets and not result.over_budget()
    assert not result.link_limit                                   # gerçek hatların listesi kısaltılmaz
    links = [x for p in result.payloads.values() for x in p.get("connector_links", [])]
    assert {x["net"] for x in links if x["net"].startswith("BP_")} == {f"BP_{i}" for i in range(161, 181)}
    assert all(len(x["to"]) <= 4 for x in links if x["net"].startswith("BP_"))
    assert "$NONE$" not in json.dumps(result.payloads)
    placed = [r for b in result.blocks for r in b.components]
    assert len(placed) == len(set(placed)) and {f"J9{k}" for k in range(1, 6)} <= set(placed)
    assert any("bağlantısız sayıldı" in n for n in result.notes)
    again, _ = analyse_blocks(board, rails, Patterns(), 112_200)   # yeniden hesaplama aynı sonucu verir
    assert again.payloads == result.payloads and again.notes == result.notes

    roomy, rails = shared_net_board("$NONE$")
    kept, _ = analyse_blocks(roomy, rails, Patterns(), 10 ** 7)     # sığan kartta davranış değişmez
    assert "$NONE$" in roomy.netlist.nets and not any("bağlantısız sayıldı" in n for n in kept.notes)
