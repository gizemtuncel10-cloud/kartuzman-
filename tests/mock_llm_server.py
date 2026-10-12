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
                 usage: tuple[int, int] = (120, 30)) -> None:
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
