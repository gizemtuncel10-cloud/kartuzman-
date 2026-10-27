from pathlib import Path

import pytest

from mock_llm_server import MockLLMServer
from pcb_analyzer.component_types import run_type_inference
from pcb_analyzer.config import ModelConfig, Patterns
from pcb_analyzer.datasheets.loader import DatasheetIndex, parse_datasheet
from pcb_analyzer.llm.client import JSONParseError, LLMClient, LLMError, chat_url, parse_json_response
from pcb_analyzer.loading import build_board
from pcb_analyzer.netlist.loader import parse_netlist
from synthetic import small_board


def client_for(server, model_name="good", key=None, **kw):
    cfg = ModelConfig(model_id="model1", api_url=server.url, model_name=model_name, timeout_s=kw.pop("timeout", 5),
                      max_retries=kw.pop("retries", 2), **kw)
    return LLMClient(cfg, key, sleep=lambda s: None)


@pytest.fixture
def server():
    with MockLLMServer(required_key="gizli") as srv:
        yield srv


@pytest.mark.parametrize("url,expected", [
    ("https://ic.sirket/v1", "https://ic.sirket/v1/chat/completions"),
    ("https://ic.sirket/", "https://ic.sirket/v1/chat/completions"),
    ("https://ic.sirket/api/v1/chat/completions", "https://ic.sirket/api/v1/chat/completions"),
])
def test_chat_url(url, expected):
    assert chat_url(url) == expected


def test_chat_url_empty():
    with pytest.raises(LLMError, match="API URL"):
        chat_url("  ")


def test_good_request_and_usage(server):
    client = client_for(server, key="gizli")
    result = client.chat([{"role": "user", "content": "merhaba"}])
    assert parse_json_response(result.content) == {"ok": True}
    assert (result.prompt_tokens, result.completion_tokens) == (120, 30)
    body = server.requests[-1]["body"]
    assert body["response_format"] == {"type": "json_object"}
    assert body["temperature"] == 0.1 and body["max_tokens"] == 8192
    assert server.requests[-1]["headers"]["Authorization"] == "Bearer gizli"


def test_wrong_key_is_not_retried(server):
    client = client_for(server, key="yanlis")
    with pytest.raises(LLMError, match="Yetki reddedildi") as exc:
        client.chat([{"role": "user", "content": "x"}])
    assert exc.value.status == 401
    assert len(server.requests) == 1


@pytest.mark.parametrize("model", ["error_once", "rate_once"])
def test_retry_on_transient_errors(model):
    with MockLLMServer() as srv:
        result = client_for(srv, model).chat([{"role": "user", "content": "x"}])
        assert result.attempts == 2 and len(srv.requests) == 2


def test_timeout_is_retried_then_reported():
    with MockLLMServer(slow_seconds=1.5) as srv:
        client = client_for(srv, "slow", timeout=0.3, retries=1)
        with pytest.raises(LLMError, match="Zaman aşımı.*2 deneme"):
            client.chat([{"role": "user", "content": "x"}])


def test_json_mode_fallback():
    with MockLLMServer() as srv:
        client = client_for(srv, "no_json_mode")
        result = client.chat([{"role": "user", "content": "x"}])
        assert parse_json_response(result.content) == {"ok": True}
        assert client.supports_json_mode is False
        assert "response_format" not in srv.requests[-1]["body"]
        client.chat([{"role": "user", "content": "x"}])          # artık hiç denenmez
        assert len(srv.requests) == 3


def test_truncated_and_missing_usage():
    with MockLLMServer(responder=lambda m, model: {"text": "x" * 200}) as srv:
        result = client_for(srv, "truncated").chat([{"role": "user", "content": "x"}])
        assert result.truncated
        assert set(parse_json_response(result.content)) == {"text"}   # yarım nesne kapatılır; eksik içerik kod kontrolünde yakalanır
        result = client_for(srv, "no_usage").chat([{"role": "user", "content": "x"}])
        assert result.prompt_tokens is None


def test_non_openai_server():
    with MockLLMServer() as srv:
        with pytest.raises(LLMError, match="OpenAI uyumlu"):
            client_for(srv, "not_openai").chat([{"role": "user", "content": "x"}])


def test_connection_refused():
    # Windows kapalı porta ~2 sn yeniden denedikten sonra reddeder; zaman aşımı bundan uzun olmalı.
    cfg = ModelConfig(api_url="http://127.0.0.1:9/v1", model_name="x", timeout_s=10, max_retries=0)
    with pytest.raises(LLMError, match="Bağlantı hatası"):
        LLMClient(cfg, None, sleep=lambda s: None).chat([{"role": "user", "content": "x"}])


def test_custom_ca_requires_file():
    cfg = ModelConfig(api_url="https://x/v1", ssl_mode="custom_ca", ca_file="")
    with pytest.raises(LLMError, match="CA dosyası"):
        LLMClient(cfg, None).chat([{"role": "user", "content": "x"}])


def test_ssl_on_uses_system_store():
    import ssl

    from pcb_analyzer.llm.client import ssl_verify
    assert ssl_verify(ModelConfig(ssl_mode="off")) is False
    assert ssl_verify(ModelConfig(ssl_mode="custom_ca", ca_file="ca.pem")) == "ca.pem"
    ctx = ssl_verify(ModelConfig(ssl_mode="on"))
    assert isinstance(ctx, ssl.SSLContext) and ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname


@pytest.mark.parametrize("text,expected", [
    ('{"a": 1}', {"a": 1}),
    ('```json\n{"a": [1, 2,],}\n```', {"a": [1, 2]}),
    ('Tabii, işte: {"a": "b"} umarım yardımcı olur', {"a": "b"}),
])
def test_parse_json_response(text, expected):
    assert parse_json_response(text) == expected


@pytest.mark.parametrize("text", ["", "merhaba", "[1, 2]", '{"a": '])
def test_parse_json_response_errors(text):
    with pytest.raises(JSONParseError):
        parse_json_response(text)


def test_test_connection_reports_usage():
    with MockLLMServer() as srv:
        info = client_for(srv, "fenced").test_connection()
        assert info["ok"] and info["json_ok"] and info["usage_reported"]
        assert info["model"] == "mock-fenced"


def test_rate_limit_waits_between_requests():
    waits = []
    with MockLLMServer() as srv:
        cfg = ModelConfig(api_url=srv.url, model_name="good", requests_per_minute=60)
        client = LLMClient(cfg, None, sleep=waits.append)
        client.chat([{"role": "user", "content": "x"}])
        client.chat([{"role": "user", "content": "x"}])
    assert len(waits) == 1 and 0 < waits[0] <= 1.0


def test_type_inference_end_to_end():
    import json

    def responder(messages, model):
        parts = json.loads(messages[1]["content"])["parts"]
        types = {"U6": "Memory", "J1": "Connector", "J2": "Connector"}
        return {"types": [{"refdes": p["refdes"], "type": types.get(p["refdes"], "Unknown"),
                           "confidence": "high", "reason": "açıklamadan"} for p in parts]}

    netlist, sheets = small_board()
    index = DatasheetIndex([parse_datasheet(d, Path(n)) for n, d in sheets.items()])
    board = build_board(parse_netlist(netlist), index, Patterns())
    with MockLLMServer(responder=responder) as srv:
        results, errors = run_type_inference(board, client_for(srv), Patterns(), batch_size=2)
        assert len(srv.requests) == 1              # J1/J2 açıklama kuralıyla (HEADER + J), yalnız U6 sorulur
        sent = json.dumps([r["body"] for r in srv.requests])
        assert "SDA" not in sent and "GND" not in sent   # bağlantı bilgisi gitmez
    assert errors == []
    assert {r.refdes for r in results if r.accepted} == {"U6", "J1", "J2"}
    assert board.netlist.components["U6"].type_source == "model"
    assert board.category("J1") == "connector" and board.netlist.components["J1"].type_source == "description"


def test_type_inference_batch_error_does_not_stop_others():
    netlist, sheets = small_board()
    board = build_board(parse_netlist(netlist), DatasheetIndex(), Patterns())
    with MockLLMServer() as srv:      # "bad_json": her grup ayrıştırma hatası
        results, errors = run_type_inference(board, client_for(srv, "bad_json"), Patterns(), batch_size=4)
    assert not [r for r in results if r.accepted and r.source == "model"]
    assert {r.note for r in results if not r.accepted} == {"cevap alınamadı"}
    assert len(errors) == len(srv.requests) >= 1
    assert errors[0].startswith("Grup 1")


# --- akışlı cevap (SSE) ---------------------------------------------------------------------

def test_stream_is_default_and_usage_is_read():
    with MockLLMServer() as srv:
        result = client_for(srv).chat([{"role": "user", "content": "x"}])
        body = srv.requests[-1]["body"]
    assert body["stream"] is True and body["stream_options"] == {"include_usage": True}
    assert parse_json_response(result.content) == {"ok": True}
    assert (result.prompt_tokens, result.completion_tokens) == (120, 30) and result.finish_reason == "stop"


def test_long_stream_does_not_time_out():
    # Toplam süre (~1.5 sn) zaman aşımından (0.5 sn) uzun, ama parçalar arası kısa: kesilmemeli.
    with MockLLMServer(responder=lambda m, model: {"text": "y" * 100}, chunk_delay=0.25) as srv:
        result = client_for(srv, "slow_stream", timeout=0.5, retries=0).chat([{"role": "user", "content": "x"}])
    assert parse_json_response(result.content) == {"text": "y" * 100} and result.elapsed_s > 0.5


def test_stream_fallbacks():
    with MockLLMServer() as srv:
        client = client_for(srv, "no_stream")
        assert parse_json_response(client.chat([{"role": "user", "content": "x"}]).content) == {"ok": True}
        assert client.supports_stream is False and "stream" not in srv.requests[-1]["body"]
        client = client_for(srv, "no_stream_usage")
        result = client.chat([{"role": "user", "content": "x"}])
        assert client.supports_stream_usage is False and client.supports_stream is True
        assert srv.requests[-1]["body"]["stream"] is True and result.prompt_tokens is None
        result = client_for(srv, "stream_ignored").chat([{"role": "user", "content": "x"}])
        assert parse_json_response(result.content) == {"ok": True} and result.prompt_tokens == 120


def test_stream_can_be_turned_off_and_truncation_is_seen():
    with MockLLMServer(responder=lambda m, model: {"text": "x" * 200}) as srv:
        client_for(srv, stream=False).chat([{"role": "user", "content": "x"}])
        assert "stream" not in srv.requests[-1]["body"]
        assert client_for(srv, "truncated").chat([{"role": "user", "content": "x"}]).truncated


def test_timeout_retried_only_once():
    with MockLLMServer(slow_seconds=1.5) as srv:
        client = client_for(srv, "slow", timeout=0.3, retries=5)
        with pytest.raises(LLMError, match="Zaman aşımı.*Ayarlar > Gelişmiş.*2 deneme"):
            client.chat([{"role": "user", "content": "x"}])
        assert len(srv.requests) == 2


def test_old_default_timeout_is_upgraded():
    from pcb_analyzer.config import AppConfig
    cfg = AppConfig.from_dict({"models": [{"model_id": "model1", "timeout_s": 120},
                                          {"model_id": "model2", "timeout_s": 200}]})
    assert [m.timeout_s for m in cfg.models] == [300.0, 200.0, 300.0]
    assert all(m.stream for m in cfg.models)
