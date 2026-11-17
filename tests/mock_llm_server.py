"""Sahte OpenAI uyumlu sunucu (SPEC 10). Yalnızca 127.0.0.1'de çalışır.

Senaryo, istekteki ``model`` adıyla seçilir:
  good            : ``responder(messages)`` ne döndürürse onu JSON olarak verir (varsayılan {"ok": true})
  bad_json        : JSON olmayan metin
  fenced          : ```json çitli ve sonda virgüllü JSON
  truncated       : finish_reason = "length", yarım JSON
  slow            : ``slow_seconds`` bekler (zaman aşımı testi)
  error_once      : ilk istekte 500, sonra good
  rate_once       : ilk istekte 429, sonra good
  no_json_mode    : response_format gelirse 400 döner
  no_usage        : usage alanı yok
  not_openai      : choices alanı yok
  no_stream       : istekte stream varsa 400 döner (akış desteklemeyen sunucu)
  no_stream_usage : stream_options gelirse 400 döner
  stream_ignored  : stream istense de düz JSON döner
  slow_stream     : akışta her parçadan önce ``chunk_delay`` bekler (toplam süre uzun, parça arası kısa)
  think_overflow  : düşünen model çıktı sınırını düşünmeye harcar: içerik boş, reasoning_content dolu, "length"
  think_only      : cevap yanlışlıkla düşünme alanında (reasoning_content), içerik boş
İstekte ``stream: true`` varsa cevap OpenAI biçiminde SSE parçaları olarak gönderilir.
API anahtarı ``required_key`` ile verilirse yanlış anahtar 401 alır.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable


class MockLLMServer:
    def __init__(self, responder: Callable[[list[dict], str], dict | str] | None = None,
                 required_key: str | None = None, slow_seconds: float = 2.0,
                 usage: tuple[int, int] = (120, 30), chunk_delay: float = 0.0) -> None:
        self.chunk_delay = chunk_delay
        self.responder = responder or (lambda messages, model: {"ok": True})
        self.required_key = required_key
        self.slow_seconds = slow_seconds
        self.usage = usage
        self.requests: list[dict] = []
        self._counts: dict[str, int] = {}
        self._lock = threading.Lock()
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # sessiz
                pass

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
                with server._lock:
                    server.requests.append({"path": self.path, "body": body, "headers": dict(self.headers)})
                    model = body.get("model", "good")
                    server._counts[model] = server._counts.get(model, 0) + 1
                    count = server._counts[model]
                status, payload = server.handle(self.path, body, self.headers, model, count)
                if (status == 200 and body.get("stream") and isinstance(payload, dict) and "choices" in payload
                        and model != "stream_ignored"):
                    server.send_stream(self, payload, body, model)
                    return
                data = payload.encode() if isinstance(payload, str) else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"

    def __enter__(self) -> "MockLLMServer":
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def send_stream(self, handler, payload: dict, body: dict, model: str) -> None:
        choice = payload["choices"][0]
        content = choice["message"]["content"]
        size = max(1, len(content) // 5)
        pieces = [content[i:i + size] for i in range(0, len(content), size)] or [""]
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.end_headers()

        def send(obj):
            handler.wfile.write(f"data: {obj if isinstance(obj, str) else json.dumps(obj)}\n\n".encode())
            handler.wfile.flush()

        try:
            base = {"id": "mock", "object": "chat.completion.chunk", "model": payload["model"]}
            send({**base, "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]})
            if choice["message"].get("reasoning_content"):
                send({**base, "choices": [{"index": 0, "delta": {"reasoning_content": choice["message"]
                                                                  ["reasoning_content"]}, "finish_reason": None}]})
            for piece in pieces:
                if model == "slow_stream":
                    time.sleep(self.chunk_delay)
                send({**base, "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}]})
            send({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": choice["finish_reason"]}]})
            if "usage" in payload and (body.get("stream_options") or {}).get("include_usage"):
                send({**base, "choices": [], "usage": payload["usage"]})
            send("[DONE]")
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _completion(self, content: str, model: str, finish: str = "stop", usage: bool = True) -> dict:
        out = {"id": "mock", "object": "chat.completion", "model": f"mock-{model}",
               "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                            "finish_reason": finish}]}
        if usage:
            out["usage"] = {"prompt_tokens": self.usage[0], "completion_tokens": self.usage[1],
                            "total_tokens": sum(self.usage)}
        return out

    def handle(self, path: str, body: dict, headers, model: str, count: int):
        if not path.endswith("/chat/completions"):
            return 404, {"error": {"message": "not found"}}
        if self.required_key and headers.get("Authorization") != f"Bearer {self.required_key}":
            return 401, {"error": {"message": "invalid api key"}}
        messages = body.get("messages", [])
        if model == "no_stream" and body.get("stream"):
            return 400, {"error": {"message": "stream is not supported"}}
        if model == "no_stream_usage" and "stream_options" in body:
            return 400, {"error": {"message": "unknown field stream_options"}}
        if model == "no_json_mode" and "response_format" in body:
            return 400, {"error": {"message": "response_format is not supported"}}
        if model == "error_once" and count == 1:
            return 500, {"error": {"message": "internal"}}
        if model == "rate_once" and count == 1:
            return 429, {"error": {"message": "slow down"}}
        if model == "slow":
            time.sleep(self.slow_seconds)
        if model == "not_openai":
            return 200, {"result": "merhaba"}
        if model == "bad_json":
            return 200, self._completion("Elbette! İşte cevap: tamam.", model)
        if model == "fenced":
            return 200, self._completion('```json\n{"ok": true, "items": [1, 2,],}\n```', model)
        answer = self.responder(messages, model)
        content = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
        if model in ("think_overflow", "think_only"):
            out = self._completion("", model, finish="length" if model == "think_overflow" else "stop")
            thought = "Blokları inceliyorum. " * 200
            out["choices"][0]["message"]["reasoning_content"] = thought + (content if model == "think_only" else "")
            return 200, out
        if model == "truncated":
            return 200, self._completion(content[: max(1, len(content) // 2)], model, finish="length")
        return 200, self._completion(content, model, usage=model != "no_usage")


if __name__ == "__main__":
    with MockLLMServer() as srv:
        print(f"Sahte sunucu: {srv.url}  (Ctrl+C ile durdur)")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
