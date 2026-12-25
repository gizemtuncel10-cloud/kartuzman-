"""Tasarım kontrolü ve PDF raporunun dili (kullanıcı isteği, 2026-12-22: "pdf İngilizce olsun artık tamamen";
"kontrol baştan İngilizce", alıntıların çevrilmesi ayarla).

Dil o iş parçacığında/işte ``use_lang`` ile seçilir (``contextvars``): kütüphane varsayılanı Türkçe ("tr"),
arayüz ayardaki değeri (`design_review.report_language`, varsayılan "en") verir.

- ``T(tr, en)``: koddan yazılan metnin seçili dildeki hali.
- ``localize_prompt``: İngilizcede sistem istemlerindeki "values in Turkish" talimatını ve Türkçe örnek cevapları
  İngilizceye çevirir (veri işaretleri — "[DNP, dizili değil]" gibi — modelin gördüğü veride olduğu için kalır).
- ``LangClient``: istemciyi sarar, her çağrının sistem istemini ``localize_prompt`` ile çevirir.
"""
from __future__ import annotations

import contextlib
import contextvars
import re

_LANG: contextvars.ContextVar[str] = contextvars.ContextVar("kartai_report_lang", default="tr")

LANGUAGES = {"en": "English", "tr": "Türkçe"}


def norm_lang(lang) -> str:
    return "en" if str(lang or "").strip().lower() in ("en", "english", "ingilizce", "i̇ngilizce") else "tr"


def current() -> str:
    return _LANG.get()


def is_en() -> bool:
    return _LANG.get() == "en"


def T(tr: str, en: str) -> str:
    return en if _LANG.get() == "en" else tr


@contextlib.contextmanager
def use_lang(lang):
    token = _LANG.set(norm_lang(lang))
    try:
        yield
    finally:
        _LANG.reset(token)


def settings_lang(settings) -> str:
    """Ayardan dil; ayar yoksa (kütüphane, testler) o anki dil."""
    v = getattr(settings, "report_language", None) if settings is not None else None
    return norm_lang(v) if v else current()


# Türkçe örnek cevaplar → İngilizce (istemde örnek olarak veriliyor; İngilizce modda model Türkçeye kaymasın).
_EXAMPLES = [
    ("RS-485 haberleşmesi çalışmaz: U12 alıcısı beslenmiyor", "RS-485 communication fails: receiver U12 is not powered"),
    ("Sinyal J5.3 konnektöründen geliyor; pull-up/pull-down karşı kartta olabilir, karşı kart kontrol edilmeli.",
     "The signal comes from connector pin J5.3; the pull-up/pull-down may be on the mating board, check the mating "
     "board."),
    ("Bu durum U3 girişinin J5.3'ten gelen sinyaline bağlı; karşı kartta pull-up/pull-down varsa Q4 istenmeden "
     "açılmaz.", "This depends on the U3 input driven from J5.3; if the mating board has a pull-up/pull-down, Q4 "
     "does not turn on unexpectedly."),
    ("10 paralel kondansatörden C5 ve C6 dizili değil, toplam 8 × 100 nF = 800 nF",
     "of 10 parallel capacitors C5 and C6 are not populated, total 8 × 100 nF = 800 nF"),
    ("Türkçe birleşik bulgu", "merged finding in English"),
    ("kısa Türkçe gerekçe", "short reason in English"),
    # kullanıcı iletisindeki cevap şablonları (response_template)
    ("Ayrıntılı Türkçe gerekçe: kontrol edilen parça/pin/net/değer, datasheet'in istediği, kartta olan, sonuç, risk "
     "ve öneri", "Detailed reasoning in English: checked part/pin/net/value, what the datasheet requires, what the "
     "board has, result, risk and recommendation"),
    ("Ayrıntılı Türkçe gerekçe, risk ve öneri", "Detailed reasoning in English, risk and recommendation"),
    ("Türkçe: kartın hangi işlevi nasıl etkilenir", "English: which board function is affected and how"),
    ("Türkçe kısa tanım", "short description in English"),
    ("Türkçe bulgu", "finding in English"),
    ("datasheet ne diyor", "what the datasheet says"),
    ("kartta ne var", "what the board has"),
    ("Her uyumsuzluk için kartın işlevini etkiler mi?", "For every discrepancy: does it affect the board's function?"),
]


def localize_examples(text: str) -> str:
    """Yalnız örnek/şablon metinleri (kullanıcı iletisi için; veri olduğu gibi kalır)."""
    for tr, en in _EXAMPLES:
        text = text.replace(tr, en)
    return text


def localize_prompt(text: str, lang: str | None = None) -> str:
    if norm_lang(lang or current()) != "en" or not isinstance(text, str):
        return text
    text = localize_examples(text)
    text = text.replace("UYARI:", "WARNING:").replace("\"UYARI\"", "\"WARNING\"")
    text = re.sub(r"\ba Turkish\b", "an English", text)
    text = re.sub(r"\bA Turkish\b", "An English", text)
    return text.replace("Turkish", "English")


class LangClient:
    """İstemciyi sarar: sistem istemleri seçili dile göre (İngilizcede) çevrilir; diğer her şey aynen geçer."""

    def __init__(self, client, lang: str) -> None:
        self._client = client
        self._lang = norm_lang(lang)

    def chat(self, messages, *args, **kw):
        if self._lang == "en":
            messages = [dict(m, content=localize_prompt(m.get("content"), "en")) if m.get("role") == "system" else
                        dict(m, content=localize_examples(m["content"]))
                        if m.get("role") == "user" and isinstance(m.get("content"), str) else
                        dict(m, content=[dict(part, text=localize_examples(part["text"]))
                                         if part.get("type") == "text" else part for part in m["content"]])
                        if m.get("role") == "user" and isinstance(m.get("content"), list) else m
                        for m in messages]
        return self._client.chat(messages, *args, **kw)

    def __getattr__(self, name):
        return getattr(self._client, name)


def wrap(client, lang: str | None = None):
    lang = norm_lang(lang or current())
    if client is None or lang != "en" or isinstance(client, LangClient):
        return client
    return LangClient(client, lang)
