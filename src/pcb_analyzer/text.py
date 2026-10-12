"""Metin karşılaştırma yardımcıları (Türkçe karakterlere duyarsız)."""
from __future__ import annotations

import re
import unicodedata

_NON_ALNUM = re.compile(r"[^a-z0-9]")


def fold(text: str) -> str:
    """Aksanları atar, küçük harfe çevirir: 'TEMEL BİLGİLER' -> 'temel bilgiler', 'ş' -> 's'."""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return stripped.lower().replace("ı", "i")


def norm_token(text: str) -> str:
    """Yalnızca harf ve rakam: 'Ferrite-Bead' ve 'FerriteBead' -> 'ferritebead'."""
    return _NON_ALNUM.sub("", fold(text))


def refdes_prefix(refdes: str) -> str:
    """Refdes'in baştaki harf kısmı: 'R315' -> 'R', 'tp4' -> 'TP'."""
    match = re.match(r"[A-Za-z]+", refdes)
    return match.group(0).upper() if match else ""


def natural_key(refdes: str):
    """Doğal sıralama: R2 < R10, U4 < U12."""
    match = re.match(r"([A-Za-z]*)(\d*)(.*)", refdes)
    return (match.group(1).upper(), int(match.group(2)) if match.group(2) else -1, match.group(3))
