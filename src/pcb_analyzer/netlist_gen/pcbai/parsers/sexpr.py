"""Küçük, bağımlılıksız S-expression ayrıştırıcı (KiCad netlist için).

KiCad .net dosyaları Lisp benzeri S-expr'dır:
    (export (version "E") (components (comp (ref "U1") ...)) (nets ...))
Çıktı: iç içe Python listeleri; string'ler düz str, atomlar str.
"""
from __future__ import annotations

import re


#: KiCad'in net/pin adlarında kullandığı kaçışlar (``/VPP{slash}MCLR``).
#: Tanınmayan ``{...}`` olduğu gibi bırakılır — adı bozmaktansa kaçışlı kalsın.
_KICAD_ESCAPES = {
    "slash": "/", "backslash": "\\", "lt": "<", "gt": ">", "colon": ":",
    "dblquote": '"', "quote": "'", "bar": "|", "comma": ",", "space": " ",
    "dollar": "$", "tab": "\t", "return": "\n", "brace": "{",
}
_ESCAPE_RE = re.compile(r"\{(" + "|".join(_KICAD_ESCAPES) + r")\}")


def kicad_unescape(text: str) -> str:
    """KiCad net/pin adı kaçışlarını çözer (``/VPP{slash}MCLR`` → ``/VPP/MCLR``)."""
    return _ESCAPE_RE.sub(lambda m: _KICAD_ESCAPES[m.group(1)], text)


class SExprError(ValueError):
    pass


def parse(text: str):
    """Tek bir top-level S-expr'ı iç içe listeye çevirir."""
    tokens = _tokenize(text)
    pos = 0
    if not tokens:
        raise SExprError("boş girdi")
    value, pos = _read(tokens, 0)
    return value


def _tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in "()":
            tokens.append(c)
            i += 1
        elif c.isspace():
            i += 1
        elif c == '"':
            # tırnaklı string; kaçışları çöz
            i += 1
            buf = []
            while i < n and text[i] != '"':
                if text[i] == "\\" and i + 1 < n:
                    nxt = text[i + 1]
                    buf.append({"n": "\n", "t": "\t", "r": "\r"}.get(nxt, nxt))
                    i += 2
                else:
                    buf.append(text[i])
                    i += 1
            i += 1  # kapanış tırnağı
            tokens.append('"' + "".join(buf))  # öncül tırnak = "bu bir string" işareti
        else:
            # tırnaksız atom
            buf = []
            while i < n and not text[i].isspace() and text[i] not in '()"':
                buf.append(text[i])
                i += 1
            tokens.append("".join(buf))
    return tokens


def _read(tokens: list[str], pos: int):
    tok = tokens[pos]
    if tok == "(":
        lst = []
        pos += 1
        while pos < len(tokens) and tokens[pos] != ")":
            val, pos = _read(tokens, pos)
            lst.append(val)
        if pos >= len(tokens):
            raise SExprError("kapanmamış parantez")
        return lst, pos + 1  # ')' atla
    if tok == ")":
        raise SExprError("beklenmeyen ')'")
    if tok.startswith('"'):
        return tok[1:], pos + 1   # string işaretini kaldır
    return tok, pos + 1


# ---- yardımcılar: (key value...) erişimi ----

def find(node, key: str):
    """Bir listede ilk ``(key ...)`` alt-düğümünü döner, yoksa None."""
    if not isinstance(node, list):
        return None
    for child in node:
        if isinstance(child, list) and child and child[0] == key:
            return child
    return None


def find_all(node, key: str) -> list:
    out = []
    if isinstance(node, list):
        for child in node:
            if isinstance(child, list) and child and child[0] == key:
                out.append(child)
    return out


def value_of(node, key: str, default=None):
    """``(key "val")`` içindeki val'ı döner."""
    sub = find(node, key)
    if sub and len(sub) >= 2:
        return sub[1]
    return default
