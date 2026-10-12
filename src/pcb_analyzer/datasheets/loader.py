"""Datasheet JSON klasörünü tarama (SPEC 4.2).

Datasheet JSON'ları mutlak doğru kabul edilmez; burada yalnızca okunur ve normalize edilir.
Bölüm ve alan adları Türkçe karakter/büyük-küçük harf farkına duyarsız bulunur.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from ..text import fold

NOT_IN_DATASHEET = "datasheet'te bulunmuyor"

SECTION_BASIC = "temel bilgiler"
SECTION_PURPOSE = "ne ise yarar"
SECTION_SPECS = "teknik ozellikler"
SECTION_PINS = "pinler ve pin fonksiyonlari"


@dataclass
class DatasheetPin:
    number: str | None
    name: str | None
    function: str | None = None
    electrical: str | None = None
    connection: str | None = None
    details: str | None = None


@dataclass(eq=False)  # kimlikle karşılaştırılır, küme/sözlük anahtarı olabilir
class Datasheet:
    path: Path
    mpn: str | None            # "Parça numarası (MPN)" alanı
    file_stem: str
    basic: dict = field(default_factory=dict)
    purpose: object = None
    specs: dict = field(default_factory=dict)
    pins: list[DatasheetPin] = field(default_factory=list)
    raw: dict = field(default_factory=dict)

    @property
    def part_type(self) -> str | None:
        """'1. TEMEL BİLGİLER' içindeki 'Tip' alanı (ör. 'SPST analog anahtar')."""
        for key, value in self.basic.items():
            if fold(str(key)).strip() in ("tip", "tipi", "tur", "turu", "type"):
                return _clean(value)
        return None

    @property
    def key_mpn(self) -> str:
        """Eşleştirmede kullanılan MPN: içerikteki alan, yoksa dosya adı."""
        return self.mpn or self.file_stem


@dataclass
class DatasheetIssue:
    kind: str
    message: str
    file: str = ""


@dataclass
class DatasheetIndex:
    datasheets: list[Datasheet] = field(default_factory=list)
    issues: list[DatasheetIssue] = field(default_factory=list)


def _find_key(data: dict, needle: str):
    for key in data:
        if isinstance(key, str) and needle in fold(key):
            return key
    return None


def _get(data: dict, needle: str):
    key = _find_key(data, needle)
    return data.get(key) if key is not None else None


def _clean(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or fold(text) == NOT_IN_DATASHEET:
        return None
    return text


def parse_datasheet(data: dict, path: Path) -> Datasheet:
    basic = _get(data, SECTION_BASIC)
    basic = basic if isinstance(basic, dict) else {}
    specs = _get(data, SECTION_SPECS)
    pins_raw = _get(data, SECTION_PINS)
    pins = []
    for p in pins_raw if isinstance(pins_raw, list) else []:
        if not isinstance(p, dict):
            continue
        pins.append(DatasheetPin(
            number=_clean(_get(p, "pin numarasi")),
            name=_clean(_get(p, "pin adi")),
            function=_clean(_get(p, "gorevi")),
            electrical=_clean(_get(p, "elektriksel karakteristigi")),
            connection=_clean(_get(p, "baglanti sekli")),
            details=_clean(_get(p, "onemli diger")),
        ))
    return Datasheet(
        path=path,
        mpn=_clean(_get(basic, "parca numarasi")),
        file_stem=path.stem,
        basic=basic,
        purpose=_get(data, SECTION_PURPOSE),
        specs=specs if isinstance(specs, dict) else {},
        pins=pins,
        raw=data,
    )


def scan_datasheets(folder: str | Path) -> DatasheetIndex:
    folder = Path(folder)
    index = DatasheetIndex()
    if not folder.is_dir():
        index.issues.append(DatasheetIssue("missing_folder", f"Datasheet klasörü bulunamadı: {folder}"))
        return index
    for path in sorted(folder.rglob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            index.issues.append(DatasheetIssue("unreadable", f"Okunamadı: {exc.__class__.__name__}", path.name))
            continue
        if not isinstance(data, dict):
            index.issues.append(DatasheetIssue("bad_format", "Kök bir nesne değil.", path.name))
            continue
        ds = parse_datasheet(data, path)
        if ds.mpn is None:
            index.issues.append(DatasheetIssue("missing_mpn", "MPN alanı yok, dosya adı kullanıldı.", path.name))
        if not ds.pins:
            index.issues.append(DatasheetIssue("no_pins", "Pin listesi yok veya boş.", path.name))
        index.datasheets.append(ds)
    return index
