"""Netlist MPN'i ile datasheet eşleştirme (SPEC 4.2).

Sıra:
  1. ``exact``: harf/rakam dışı karakterler atılıp büyük harfle birebir eşleşme.
  2. ``base``: ilk ayraçtan (- / # , boşluk) önceki kök eşleşmesi ("DG449DS-T1-E3" -> "DG449DS").
  3. ``prefix``: biri diğerinin önekiyse. Kısa olan en az 4 karakter olmalı ve ya uzunun %60'ı
     kadar olmalı ya da (en az 6 karakterse) arta kalan ek en fazla 6 karakter olmalı
     ("TPS7A47" ~ "TPS7A4701RGWR" eşleşir, "ADG14" ~ "ADG1419BRMZ" eşleşmez).
     Bu eşleşmeler kesin değildir; arayüzde "kontrol edin" olarak gösterilir.
Aynı seviyede birden fazla aday varsa sonuç ``ambiguous`` işaretlenir.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

from ..text import fold
from .loader import Datasheet

_SEPARATORS = re.compile(r"[-/#,\s]")
_NON_ALNUM = re.compile(r"[^A-Z0-9]")
PREFIX_MIN_LEN = 4
PREFIX_MIN_RATIO = 0.6
PREFIX_LONG_MIN_LEN = 6
PREFIX_MAX_SUFFIX = 6


def normalize_mpn(mpn: str) -> str:
    return _NON_ALNUM.sub("", fold(mpn).upper())


def base_mpn(mpn: str) -> str:
    stripped = mpn.strip()
    return normalize_mpn(_SEPARATORS.split(stripped, maxsplit=1)[0]) if stripped else ""


@dataclass
class MatchResult:
    status: str                         # "found" | "missing"
    datasheet: Datasheet | None = None
    method: str | None = None           # "exact" | "base" | "prefix"
    candidates: list[Datasheet] = field(default_factory=list)

    @property
    def ambiguous(self) -> bool:
        return len(self.candidates) > 1

    @property
    def needs_review(self) -> bool:
        return self.method in ("prefix", "file_suffix") or self.ambiguous


MISSING = MatchResult("missing")


class DatasheetMatcher:
    def __init__(self, datasheets: list[Datasheet]) -> None:
        self.by_norm: dict[str, list[Datasheet]] = defaultdict(list)
        self.by_base: dict[str, list[Datasheet]] = defaultdict(list)
        # Dosya adının başında üretici adı olabilir ("ANALOG_DEVICES_LTC2852MPDD_TRPBF", "DOW_CORNING_RTV_3145_CLEAR"):
        # MPN alanı eşleşmezse dosya adının sondaki parçaları da denenir (kullanıcı sorusu 2026-11-08).
        self.by_suffix: dict[str, list[Datasheet]] = defaultdict(list)
        for ds in datasheets:
            words = [w for w in re.split(r"[_\s]+", ds.file_stem) if w]
            for k in range(1, len(words)):
                key = normalize_mpn("".join(words[k:]))
                if len(key) >= 5 and any(ch.isdigit() for ch in key) and ds not in self.by_suffix[key]:
                    self.by_suffix[key].append(ds)
        for ds in datasheets:
            keys = {normalize_mpn(ds.key_mpn), normalize_mpn(ds.file_stem)}
            for key in keys:
                if key:
                    self.by_norm[key].append(ds)
            for key in {base_mpn(ds.key_mpn), base_mpn(ds.file_stem)}:
                if key:
                    self.by_base[key].append(ds)

    def match(self, mpn: str | None) -> MatchResult:
        if not mpn:
            return MISSING
        norm = normalize_mpn(mpn)
        base = base_mpn(mpn)
        if not norm:
            return MISSING
        if norm in self.by_norm:
            return self._result(self.by_norm[norm], "exact")
        if base in self.by_norm:
            return self._result(self.by_norm[base], "base")
        if base in self.by_base:
            return self._result(self.by_base[base], "base")
        if norm in self.by_suffix:
            return self._result(self.by_suffix[norm], "file_suffix")
        best_len, best = 0, []
        for key, items in self.by_norm.items():
            for short, long_ in ((key, base), (base, key), (key, norm)):
                if len(short) >= PREFIX_MIN_LEN and long_.startswith(short) and (
                    len(short) / len(long_) >= PREFIX_MIN_RATIO
                    or (len(short) >= PREFIX_LONG_MIN_LEN and len(long_) - len(short) <= PREFIX_MAX_SUFFIX)
                ):
                    if len(short) > best_len:
                        best_len, best = len(short), list(items)
                    elif len(short) == best_len:
                        best.extend(d for d in items if d not in best)
                    break
        if best:
            return self._result(best, "prefix")
        return MISSING

    @staticmethod
    def _result(items: list[Datasheet], method: str) -> MatchResult:
        # Aynı MPN'e birden fazla dosya: pin listesi en dolu olan seçilir (pinsiz kopya seçilmesin).
        unique = sorted(dict.fromkeys(items), key=lambda d: (-len(d.pins), d.path.name))
        return MatchResult("found", unique[0], method, unique)
