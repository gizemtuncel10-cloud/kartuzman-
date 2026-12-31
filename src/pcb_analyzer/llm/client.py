"""OpenAI uyumlu sohbet istemcisi (SPEC 7).

- Yalnızca kullanıcının ayarlarda girdiği adrese istek atar; başka hiçbir yere veri gitmez.
- Adres biçimleri: ``https://host`` -> ``/v1/chat/completions`` eklenir; ``https://host/v1`` ->
  ``/chat/completions`` eklenir; tam ``.../chat/completions`` adresi olduğu gibi kullanılır.
- SSL: açık / kapalı / özel CA dosyası. Zaman aşımı ayarlı.
- Akışlı cevap (``stream: true``, SSE): varsayılan. Zaman aşımı iki parça arasındaki en uzun
  sessizliktir; model yazmaya devam ettikçe uzun cevaplar kesilmez. Sunucu akışı reddederse (400)
  bu model için kapatılır; akış yerine düz JSON dönen sunucu da desteklenir.
- Yeniden deneme: bağlantı hatası, 429 ve 5xx için üstel bekleme ile; zaman aşımında en fazla bir kez
  (aynı uzun isteği defalarca beklememek için).
- JSON modu: ``response_format: {"type": "json_object"}`` gönderilir; sunucu 400 ile reddederse
  bu model için kapatılır ve istem içi "yalnızca JSON" talimatına güvenilir.
- Hız sınırı: dakikadaki istek sayısı (0 = sınırsız).
- İstem ve cevap içeriği varsayılan olarak loglanmaz (SPEC 2.5).
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

import httpx

from ..config import ModelConfig

log = logging.getLogger(__name__)


class LLMError(RuntimeError):
    """Türkçe, kullanıcıya gösterilebilir hata."""

    def __init__(self, message: str, status: int | None = None, retryable: bool = False,
                 timeout: bool = False, overflow: bool = False) -> None:
        super().__init__(message)
        self.overflow = overflow          # istek modelin bağlam penceresine sığmadı
        self.status = status
        self.retryable = retryable
        self.timeout = timeout


class JSONParseError(ValueError):
    pass


@dataclass
class ChatResult:
    content: str
    finish_reason: str | None
    prompt_tokens: int | None
    completion_tokens: int | None
    model: str | None
    elapsed_s: float
    request_chars: int
    attempts: int = 1
    reasoning: str = ""          # düşünen modellerin ayrı "reasoning_content"/"reasoning" alanı (cevaba katılmaz)

    @property
    def truncated(self) -> bool:
        return self.finish_reason == "length"


def chat_url(api_url: str) -> str:
    url = api_url.strip().rstrip("/")
    if not url:
        raise LLMError("API URL girilmemiş.")
    if url.endswith("/chat/completions"):
        return url
    if url.endswith("/v1"):
        return url + "/chat/completions"
    return url + "/v1/chat/completions"


def ssl_verify(model: ModelConfig):
    if model.ssl_mode == "off":
        return False
    if model.ssl_mode == "custom_ca":
        if not model.ca_file:
            raise LLMError("SSL için özel CA dosyası seçilmemiş.")
        return model.ca_file
    # "Açık": işletim sisteminin sertifika deposu (Windows'ta şirket kök sertifikası genelde orada kayıtlı).
    try:
        import ssl

        import truststore
    except ImportError:
        return True
    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_TRAILING_COMMA = re.compile(r",\s*([}\]])")


def empty_answer_note(result: "ChatResult") -> str:
    """Cevap metni boş geldiğinde nedenini açıklar (düşünen modeller düşünmede çıktı sınırını doldurabilir)."""
    bits = []
    if result.finish_reason:
        bits.append(f"bitiş nedeni: {result.finish_reason}")
    if result.completion_tokens:
        bits.append(f"{result.completion_tokens:,} çıktı token'ı".replace(",", "."))
    if result.reasoning:
        bits.append(f"{len(result.reasoning):,} karakter düşünme metni".replace(",", "."))
    note = "Model cevap metni yazmadı" + (f" ({', '.join(bits)})" if bits else "") + "."
    if result.reasoning or result.finish_reason == "length":
        note += (" Düşünen bir model çıktı sınırını düşünmeye harcamış olabilir: Ayarlar'da bu modelin "
                 "'Maks. çıktı token' değerini artırın (sunucu izin veriyorsa 16.000–32.000).")
    return note


def parse_json_response(text: str) -> dict:
    """Model cevabından JSON nesnesi çıkarır. Onarılanlar: kod çiti, baştaki/sondaki metin, dizgi içindeki
    ham satır sonu/sekme, // ve /* */ yorumları, sondaki virgüller; son çare olarak yarım kalmış nesne
    kapatılır (eksik içerik sonra kod kontrolünde yakalanır)."""
    if not text or not text.strip():
        raise JSONParseError("Cevap boş.")
    s = _FENCE.sub("", text.strip())
    try:
        value = json.loads(s, strict=False)
    except json.JSONDecodeError as first:
        start = s.find("{")
        if start < 0:
            raise JSONParseError("Cevapta JSON nesnesi bulunamadı.") from None
        value = None
        error = first
        end = s.rfind("}")
        for candidate, close in ((s[start:end + 1] if end > start else None, False), (s[start:], True)):
            if candidate is None:
                continue
            try:
                value = json.loads(_repair_json(candidate, close), strict=False)
                break
            except json.JSONDecodeError as exc:
                error = exc
        if value is None:
            value = _close_at_last_complete(s[start:])
        if value is None:
            raise JSONParseError(f"JSON ayrıştırılamadı: {error.msg} (konum {error.pos})") from None
    if not isinstance(value, dict):
        raise JSONParseError("Cevap bir JSON nesnesi değil.")
    return value


_CONTROL_ESCAPES = {"\n": "\\n", "\r": "\\r", "\t": "\\t"}


def _structural_marks(s: str) -> tuple[list[int], bool, int]:
    """Dizgi dışındaki ``,`` ``{`` ``[`` konumları; metin sonunda dizgi içinde mi; açık kalan parantez sayısı."""
    marks: list[int] = []
    depth = 0
    in_str = esc = False
    for i, ch in enumerate(s):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in ",{[":
            marks.append(i)
            if ch != ",":
                depth += 1
        elif ch in "}]":
            depth -= 1
    return marks, in_str, depth


def _close_at_last_complete(s: str, limit: int = 400):
    """Çıktı sınırında kesilen metin (ör. bir anahtarın ortasında: ``{"refde``): son tam öğeye kadar geri
    alınıp kapatılır. Yarım kalan son öğe atılır, hiçbir şey uydurulmaz. Olmazsa None."""
    marks, _, _ = _structural_marks(s)
    for idx in reversed(marks[-limit:]):
        candidate = s[:idx]           # yarım öğe (boş {} dahil) atılır; sondaki virgül onarımda gider
        try:
            value = json.loads(_repair_json(candidate, True), strict=False)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return None


def looks_unfinished(text: str) -> bool:
    """Metin JSON'un ortasında bitiyor mu (açık dizgi veya kapanmamış nesne/dizi)? Sunucu kesilmeyi
    ``finish_reason: "length"`` ile bildirmese de devam turu istenebilsin diye."""
    s = _FENCE.sub("", (text or "").strip())
    start = s.find("{")
    if start < 0:
        return False
    _, in_str, depth = _structural_marks(s[start:])
    return in_str or depth > 0


def _repair_json(s: str, close: bool) -> str:
    """Dizgi dışındaki yorumları ve sondaki virgülleri atar, dizgi içindeki kontrol karakterlerini kaçırır.
    ``close``: metin yarıda kesildiyse açık dizgi/dizi/nesneleri kapatır."""
    out: list[str] = []
    stack: list[str] = []
    in_str = esc = False
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            elif ch < " ":
                out.append(_CONTROL_ESCAPES.get(ch, " "))
                i += 1
                continue
            out.append(ch)
            i += 1
            continue
        if ch == '"':
            in_str = True
        elif ch == "/" and s.startswith("//", i):
            j = s.find("\n", i)
            i = n if j < 0 else j
            continue
        elif ch == "/" and s.startswith("/*", i):
            j = s.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            while out and out[-1] in " \t\r\n":
                out.pop()
            if out and out[-1] == ",":
                out.pop()
            if stack:
                stack.pop()
        out.append(ch)
        i += 1
    if close:
        if in_str:
            if esc:
                out.pop()
            out.append('"')
        text = "".join(out).rstrip()
        text = re.sub(r'(,|:)\s*$', "", text)            # yarım kalan "anahtar": veya virgül
        text = re.sub(r',\s*"[^"]*"\s*$', "", text) if stack and stack[-1] == "}" else text
        return text + "".join(reversed(stack))
    return "".join(out)


@dataclass
class LLMClient:
    model: ModelConfig
    api_key: str | None
    transport: httpx.BaseTransport | None = None        # testler için
    sleep: Callable[[float], None] = time.sleep
    debug: bool = False
    supports_json_mode: bool = True
    supports_stream: bool = True
    supports_stream_usage: bool = True
    _last_request: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def _client(self) -> httpx.Client:
        t = self.model.timeout_s
        return httpx.Client(
            timeout=httpx.Timeout(t, connect=min(t, 30.0)),
            verify=ssl_verify(self.model),
            transport=self.transport,
            trust_env=False,   # sistem proxy ayarları veriyi başka yere yönlendirmesin
        )

    def _throttle(self) -> None:
        rpm = self.model.requests_per_minute
        if rpm <= 0:
            return
        with self._lock:
            wait = self._last_request + 60.0 / rpm - time.monotonic()
            if wait > 0:
                self.sleep(wait)
            self._last_request = time.monotonic()

    def chat(self, messages: list[dict], json_mode: bool = True, max_tokens: int | None = None,
             temperature: float | None = None) -> ChatResult:
        url = chat_url(self.model.api_url)
        body = {
            "model": self.model.model_name,
            "messages": messages,
            "temperature": self.model.temperature if temperature is None else temperature,
            "max_tokens": max_tokens or self.model.max_output_tokens,
        }
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        # Resimli iletide (BRS tabloları) base64 veri sayılmaz; resim başına yaklaşık 4.000 karakter alınır.
        request_chars = sum(len(str(m.get("content", ""))) if not isinstance(m.get("content"), list) else
                            sum(len(part.get("text", "")) if part.get("type") == "text" else 4000
                                for part in m["content"]) for m in messages)
        if self.debug:
            log.debug("LLM istemi (%s): %s", self.model.model_id, json.dumps(messages, ensure_ascii=False)[:20000])

        attempts = 0
        timeouts = 0
        delay = 1.0
        while True:
            attempts += 1
            payload = dict(body)
            if json_mode and self.supports_json_mode:
                payload["response_format"] = {"type": "json_object"}
            streaming = self.model.stream and self.supports_stream
            if streaming:
                payload["stream"] = True
                if self.supports_stream_usage:
                    payload["stream_options"] = {"include_usage": True}
            self._throttle()
            start = time.monotonic()
            try:
                with self._client() as client:
                    with client.stream("POST", url, headers=headers, json=payload) as resp:
                        status = resp.status_code
                        if status >= 400:
                            resp.read()
                            text = resp.text
                            if status == 400 and self._downgrade(payload, text):
                                attempts -= 1
                                continue
                            error = _http_error(status, resp)
                            if status == 400:
                                # Bağlam aşımı çoğu sunucuda yalın 400 döner: kullanıcı neyin büyük olduğunu görsün.
                                est = request_chars // 3
                                error.args = (f"{error.args[0]} — istek yaklaşık {est:,} token (3 karakter = 1 "
                                              f"token tahmini), modelin penceresi {self.model.context_window:,}, "
                                              f"istenen cevap {payload['max_tokens']:,} token".replace(",", "."),)
                            raise error
                        if "text/event-stream" in resp.headers.get("content-type", ""):
                            data = _read_sse(resp)
                        else:
                            resp.read()
                            data = resp.json()
            except httpx.TimeoutException:
                timeouts += 1
                what = "cevap akışı durdu" if streaming else "cevap gelmedi"
                error = LLMError(f"Zaman aşımı: {self.model.timeout_s:g} sn boyunca {what}. Model yoğun olabilir; "
                                 "Ayarlar > Gelişmiş > Zaman aşımı artırılabilir.", retryable=timeouts <= 1,
                                 timeout=True)
            except httpx.TransportError as exc:
                error = LLMError(f"Bağlantı hatası: {exc.__class__.__name__}: {exc}", retryable=True)
            except LLMError as exc:
                error = exc
            except ValueError:
                error = LLMError("Sunucu cevabı JSON değil (OpenAI uyumlu mu?).")
            else:
                return _parse_chat(data, time.monotonic() - start, request_chars, attempts)
            if not error.retryable or attempts > self.model.max_retries:
                if attempts > 1:
                    error.args = (f"{error.args[0]} ({attempts} deneme)",)
                raise error
            self.sleep(delay)
            delay = min(delay * 2, 30.0)

    def _downgrade(self, payload: dict, text: str) -> bool:
        """400 cevabı desteklenmeyen bir seçenekten mi? Öyleyse o seçeneği bu model için kapatır."""
        low = text.lower()
        if "response_format" in payload and "response_format" in low:
            log.info("%s: JSON modu desteklenmiyor, istem içi talimata geçildi.", self.model.model_id)
            self.supports_json_mode = False
            return True
        if "stream_options" in payload and ("stream_options" in low or "include_usage" in low):
            self.supports_stream_usage = False
            return True
        if payload.get("stream") and "stream" in low:
            log.info("%s: akışlı cevap desteklenmiyor, düz isteğe geçildi.", self.model.model_id)
            self.supports_stream = False
            return True
        return False

    def test_connection(self) -> dict:
        """Küçük bir istekle bağlantıyı dener; usage bilgisini döndürür."""
        messages = [
            {"role": "system", "content": "Yalnızca JSON döndür."},
            {"role": "user", "content": 'Bağlantı testi. Yalnızca {"ok": true} döndür.'},
        ]
        result = self.chat(messages, json_mode=True, max_tokens=50)
        try:
            ok = parse_json_response(result.content).get("ok") is True
        except JSONParseError:
            ok = False
        return {
            "ok": True, "json_ok": ok, "json_mode": self.supports_json_mode,
            "model": result.model, "elapsed_s": result.elapsed_s,
            "prompt_tokens": result.prompt_tokens, "completion_tokens": result.completion_tokens,
            "usage_reported": result.prompt_tokens is not None,
            "stream": self.model.stream and self.supports_stream,
        }


_OVERFLOW = re.compile(r"context[ _-]?(window|length|size|limit)|maximum context|too many (input )?tokens|"
                       r"(prompt|input|request)( is| was)? too (long|large)|exceeds? .{0,40}(token|context)",
                       re.IGNORECASE)


def _http_error(status: int, resp: httpx.Response) -> LLMError:
    detail = ""
    try:
        err = resp.json().get("error")
        detail = err.get("message", "") if isinstance(err, dict) else str(err or "")
    except ValueError:
        detail = resp.text[:200]
    detail = f": {detail}" if detail else ""
    if status in (401, 403):
        return LLMError(f"Yetki reddedildi (HTTP {status}). API anahtarını kontrol edin{detail}", status)
    if status == 404:
        return LLMError(f"Adres bulunamadı (HTTP 404). API URL'yi kontrol edin{detail}", status)
    if status == 429:
        return LLMError(f"Hız sınırı aşıldı (HTTP 429){detail}", status, retryable=True)
    if status >= 500:
        return LLMError(f"Sunucu hatası (HTTP {status}){detail}", status, retryable=True)
    return LLMError(f"İstek reddedildi (HTTP {status}){detail}", status,
                    overflow=status == 413 or bool(_OVERFLOW.search(detail)))


def _read_sse(resp: httpx.Response) -> dict:
    """OpenAI akış parçalarını (``data: {...}`` satırları) tek bir chat.completion cevabına birleştirir."""
    parts: list[str] = []
    thoughts: list[str] = []
    finish = model = None
    usage = None
    got_choice = False
    for line in resp.iter_lines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        chunk = line[5:].strip()
        if chunk == "[DONE]":
            break
        try:
            event = json.loads(chunk)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        if isinstance(event.get("error"), (dict, str)):
            err = event["error"]
            raise LLMError(f"Sunucu akış sırasında hata verdi: {err.get('message') if isinstance(err, dict) else err}",
                           retryable=True)
        model = event.get("model") or model
        if isinstance(event.get("usage"), dict):
            usage = event["usage"]
        for choice in event.get("choices") or []:
            got_choice = True
            delta = choice.get("delta") or choice.get("message") or {}
            if isinstance(delta.get("content"), str):
                parts.append(delta["content"])
            for key in ("reasoning_content", "reasoning"):
                if isinstance(delta.get(key), str):
                    thoughts.append(delta[key])
                    break
            finish = choice.get("finish_reason") or finish
    if not got_choice:
        raise LLMError("Akış cevabında 'choices' yok (OpenAI uyumlu değil mi?).")
    message = {"content": "".join(parts)}
    if thoughts:
        message["reasoning_content"] = "".join(thoughts)
    out = {"model": model, "choices": [{"message": message, "finish_reason": finish}]}
    if usage:
        out["usage"] = usage
    return out


def _parse_chat(data: dict, elapsed: float, request_chars: int, attempts: int) -> ChatResult:
    try:
        choice = data["choices"][0]
        content = choice["message"].get("content") or ""
        msg = choice["message"]
        reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
        reasoning = reasoning if isinstance(reasoning, str) else ""
    except (KeyError, IndexError, TypeError, AttributeError):
        raise LLMError("Cevapta 'choices[0].message.content' yok (OpenAI uyumlu değil mi?).") from None
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    return ChatResult(
        content=content,
        finish_reason=choice.get("finish_reason"),
        prompt_tokens=usage.get("prompt_tokens"),
        completion_tokens=usage.get("completion_tokens"),
        model=data.get("model"),
        elapsed_s=elapsed,
        request_chars=request_chars,
        attempts=attempts,
        reasoning=reasoning,
    )
