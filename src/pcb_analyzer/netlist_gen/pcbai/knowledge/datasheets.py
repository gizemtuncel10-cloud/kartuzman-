"""Yerel datasheet kütüphanesi + parça-numarası → dosya normalize eşleme.

Kütüphane = bir dizin (örn. ./datasheets/) içinde PDF/TXT dosyaları.
Eşleme: parça numarasını normalize et (paket son ekleri, hız sınıfı temizlenir)
ve dosya adlarıyla en iyi örtüşmeyi bul.
"""
from __future__ import annotations

import os
import re

_SUFFIX_NOISE = re.compile(
    r"[-_]?(t6|t7|vgt6|au|tr|reg7|gp|pbf|nopb|qfn|lqfp|tssop|sot\d*|dip\d*|"
    r"e4|g4|n4|/.*)$", re.I)


def normalize_part(part: str) -> str:
    """STM32F407VGT6 → stm32f407 gibi."""
    if not part:
        return ""
    p = part.strip().lower()
    p = re.sub(r"\s+", "", p)
    # paket/sıcaklık/uzantı gürültüsünü kırp ama kök korunsun
    core = re.split(r"[/,]", p)[0]
    # son ekleri tek tek soy
    prev = None
    while prev != core:
        prev = core
        core = _SUFFIX_NOISE.sub("", core)
    return core or p


class DatasheetLibrary:
    def __init__(self, root: str | None = None):
        self.root = root
        self._index: dict[str, str] = {}   # normalize ad -> dosya yolu
        if root and os.path.isdir(root):
            self._scan()

    def _scan(self) -> None:
        for dirpath, _dirs, files in os.walk(self.root):
            for f in files:
                if f.lower().endswith((".pdf", ".txt", ".md")):
                    stem = os.path.splitext(f)[0]
                    yol = os.path.join(dirpath, f)
                    self._index[normalize_part(stem)] = yol
                    # "ALTERA_CORP._EPCQ256SI16N", "ANALOG_DEVICES_(LINEAR_TECH)_
                    # AD7888ARZ": üretici önekli adlar parça numarasıyla da bulunur
                    parcalar = [x for x in re.split(r"[_.]+", stem) if x]
                    for i in range(1, len(parcalar)):
                        k = normalize_part("_".join(parcalar[i:]))
                        if len(k) >= 4:
                            self._index.setdefault(k, yol)

    def find(self, part_number: str | None) -> str | None:
        """Parça için en iyi datasheet dosyasını döner, yoksa None."""
        if not part_number or not self._index:
            return None
        key = normalize_part(part_number)
        if not key:
            return None
        if key in self._index:
            return self._index[key]
        # önek/içerik eşleşmesi (en uzun ortak)
        best, best_len = None, 0
        for idx_key, path in self._index.items():
            if key.startswith(idx_key) or idx_key.startswith(key):
                overlap = min(len(key), len(idx_key))
                if overlap > best_len and overlap >= 4:
                    best, best_len = path, overlap
        return best

    def available(self, part_number: str | None) -> bool:
        return self.find(part_number) is not None

    def read_text(self, part_number: str | None, max_chars: int = 40000) -> str | None:
        path = self.find(part_number)
        if not path:
            return None
        if path.lower().endswith((".txt", ".md")):
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as fh:
                    return fh.read(max_chars)
            except OSError:
                return None
        # PDF → metin (pymupdf varsa)
        try:
            import fitz  # pymupdf
            doc = fitz.open(path)
            parts = []
            for page in doc:
                parts.append(page.get_text())
                if sum(len(x) for x in parts) > max_chars:
                    break
            return "".join(parts)[:max_chars]
        except Exception:
            return None
