"""Datasheet JSON klasörünü tarama (SPEC 4.2).

Datasheet JSON'ları mutlak doğru kabul edilmez; burada yalnızca okunur ve normalize edilir.
Bölüm ve alan adları Türkçe karakter/büyük-küçük harf farkına duyarsız bulunur.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..text import fold, key_fold, norm_token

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
    unknown_pin_keys: list[str] = field(default_factory=list)   # tanınmayan pin alanı adları
    notes: dict = field(default_factory=dict)   # 1-4 dışındaki bölümler (test notları…) ve pin bölümü ekleri

    @property
    def part_type(self) -> str | None:
        """'1. TEMEL BİLGİLER' içindeki 'Tip' alanı (ör. 'SPST analog anahtar')."""
        for key, value in self.basic.items():
            words = key_fold(key).split()
            if words and words[-1] in ("tip", "tipi", "tur", "turu", "type") \
                    and not {"paket", "package", "montaj", "kilif"} & set(words):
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
        if isinstance(key, str) and needle in key_fold(key):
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


# Pin kaydı alanlarının tanınması: anahtar adı Türkçe/İngilizce farklı yazılabilir
# ("Görevi", "Pin görevi", "Fonksiyon", "Elektriksel karakteristik", "Bağlantı"...). Sıra önemlidir:
# "Önemli diğer elektriksel ayrıntılar" önce "details" olarak tanınmalı.
_PIN_FIELD_WORDS: list[tuple[str, tuple[str, ...]]] = [
    ("details", ("diger", "ayrinti", "detay", "other", "detail", "not", "note", "onem")),
    ("number", ("numara", "number", "pin no", "no.", "pin #", "pin_no", "pinno", "ball")),
    ("name", ("adi", "ad ", "isim", "name", "sinyal", "signal", "etiket", "label")),
    ("electrical", ("elektrik", "electrical", "karakteristik", "characteristic", "seviye", "level")),
    ("connection", ("baglanti", "baglan", "connection", "connect", "kullanim", "usage", "oneri")),
    ("function", ("gorev", "fonksiyon", "function", "islev", "aciklama", "description", "tanim",
                  "amac", "purpose")),
]
_PIN_FIELD_EXACT = {"pin": "number", "no": "number", "#": "number", "ad": "name", "tip": "electrical",
                    "type": "electrical"}


# Pin kaydında bulunabilen ama pin bilgisi olmayan alanlar (kullanıcı datasheet'i 2026-11-08: "Paket": "DCB6").
_PIN_IGNORED = {"paket", "package", "kilif"}


def pin_field(key: str) -> str | None:
    """Pin kaydındaki bir anahtarın hangi alana karşılık geldiği (yoksa ``None``; ``"ignore"``: bilinen ama
    kullanılmayan alan)."""
    k = key_fold(key)
    if k in _PIN_IGNORED:
        return "ignore"
    if k in _PIN_FIELD_EXACT:
        return _PIN_FIELD_EXACT[k]
    padded = k + " "
    for field_name, words in _PIN_FIELD_WORDS:
        if any(w in padded for w in words):
            return field_name
    return None


def _text(value) -> str | None:
    """Alan değerini metne çevirir; iç içe nesne/liste düz metne açılır."""
    if isinstance(value, dict):
        parts = [f"{k}: {t}" for k, v in value.items() if (t := _text(v))]
        return "; ".join(parts) or None
    if isinstance(value, list):
        parts = [t for v in value if (t := _text(v))]
        return "; ".join(parts) or None
    return _clean(value)


_PIN_PREFIX = re.compile(r"^(?:pin|pn|p)\s*[#:.]?\s*", re.IGNORECASE)
_PIN_LIST_SPLIT = re.compile(r"\s*[,;/]\s*|\s+ve\s+|\s+and\s+", re.IGNORECASE)
_PIN_RANGE = re.compile(r"^(\d+)\s*[-–]\s*(\d+)$")
MAX_PIN_RANGE = 64


def _one_pin(text: str) -> str:
    text = _PIN_PREFIX.sub("", text.strip()).strip().rstrip(".")
    # "11 (Exposed Pad)" -> "11": açıklama parantezi pin numarası değildir.
    bare = re.sub(r"\s*\(.*\)\s*$", "", text).strip()
    if bare:
        text = bare
    return str(int(text)) if text.isdigit() else text      # "01" -> "1"; "A1" olduğu gibi


def pin_numbers(value) -> list[str]:
    """Datasheet pin numarası alanı -> netlist pin numaraları.
    "1" / 1 / "Pin 1" / "01" -> ["1"]; "4, 8" ve "4/8" -> ["4", "8"]; "4-6" -> ["4", "5", "6"]."""
    if isinstance(value, list):
        return [n for v in value for n in pin_numbers(v)]
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = _clean(value)
    if text is None:
        return []
    out: list[str] = []
    for part in _PIN_LIST_SPLIT.split(text):
        if not part:
            continue
        rng = _PIN_RANGE.match(_PIN_PREFIX.sub("", part.strip()))
        if rng and 0 < int(rng.group(2)) - int(rng.group(1)) <= MAX_PIN_RANGE:
            out.extend(str(i) for i in range(int(rng.group(1)), int(rng.group(2)) + 1))
        else:
            one = _one_pin(part)
            if one:
                out.append(one)
    return list(dict.fromkeys(out))


def _pin_name(name: str | None) -> str | None:
    """Pin adındaki tipografik tire/boşluk düzeltilir: "–INB" -> "-INB", "+ INA" -> "+INA"."""
    if not name:
        return name
    name = name.replace("–", "-").replace("−", "-").replace("—", "-")
    return re.sub(r"^([+-])\s+", r"\1", name)


def _mpn_token(text: str | None) -> str | None:
    """MPN alanına açıklama da yazılmışsa yalnız parça numarası alınır:
    "LTC2852MPDD#TRPBF. Md başlığında…" -> "LTC2852MPDD#TRPBF", "LT6700MPDCB-1#TRMPBF (LT6700-1 …)" ->
    "LT6700MPDCB-1#TRMPBF". Boşluklu MPN ("RTV 3145 CLEAR") olduğu gibi kalır."""
    if not text:
        return text
    cut = re.split(r"\.\s|\s\(|;|,\s", text, maxsplit=1)[0].strip().rstrip(".,;:")
    if len(cut) > 40:                      # hâlâ cümleyse ilk sözcük
        cut = cut.split()[0].rstrip(".,;:")
    return cut or text


def parse_datasheet(data: dict, path: Path) -> Datasheet:
    basic = _get(data, SECTION_BASIC)
    basic = basic if isinstance(basic, dict) else {}
    specs = _get(data, SECTION_SPECS)
    pins_raw = _get(data, SECTION_PINS)
    notes: dict = {}
    if isinstance(pins_raw, dict):
        # Pin bölümü nesne olabilir: {"pin_dizilimi": "...", "pinler": [...], "pin_calisma_ozeti": {...}}
        list_key = next((k for k, v in pins_raw.items()
                         if isinstance(v, list) and any(isinstance(x, dict) for x in v)), None)
        extras = {k: v for k, v in pins_raw.items() if k != list_key}
        if extras:
            notes["pin_notes"] = extras
        pins_raw = pins_raw.get(list_key) if list_key is not None else None
    main_keys = {_find_key(data, s) for s in (SECTION_BASIC, SECTION_PURPOSE, SECTION_SPECS, SECTION_PINS)}
    for key, value in data.items():
        if key not in main_keys and "kaynak" not in key_fold(key):
            notes[key] = value
    pins = []
    unknown: set[str] = set()
    for p in pins_raw if isinstance(pins_raw, list) else []:
        if not isinstance(p, dict):
            continue
        fields: dict[str, object] = {}
        for key, value in p.items():
            name = pin_field(key)
            if name == "ignore":
                continue
            if name is None:
                unknown.add(str(key))
            elif name not in fields:
                fields[name] = value
            else:   # aynı alana ikinci anahtar: metin birleştirilir
                fields[name] = [fields[name], value]
        numbers = pin_numbers(fields.get("number")) or [None]
        for number in numbers:
            pins.append(DatasheetPin(
                number=number,
                name=_pin_name(_text(fields.get("name"))),
                function=_text(fields.get("function")),
                electrical=_text(fields.get("electrical")),
                connection=_text(fields.get("connection")),
                details=_text(fields.get("details")),
            ))
    return Datasheet(
        path=path,
        mpn=_mpn_token(_clean(_get(basic, "parca numarasi") or _get(basic, "mpn"))),
        file_stem=path.stem,
        basic=basic,
        purpose=_get(data, SECTION_PURPOSE),
        specs=specs if isinstance(specs, dict) else {},
        pins=pins,
        raw=data,
        unknown_pin_keys=sorted(unknown),
        notes=notes,
    )


def scan_datasheets(folder: str | Path) -> DatasheetIndex:
    folder = Path(folder)
    index = DatasheetIndex()
    if not folder.is_dir():
        index.issues.append(DatasheetIssue("missing_folder", f"Datasheet klasörü bulunamadı: {folder}"))
        return index
    for path in sorted(folder.rglob("*.json")):
        try:
            data = _read_json(path, index)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            index.issues.append(DatasheetIssue("unreadable", f"Okunamadı: {exc.__class__.__name__}", path.name))
            continue
        # Tek nesnelik liste ([{...}]) veya nesne listesi: her nesne ayrı datasheet.
        items = data if isinstance(data, list) else [data]
        if not items or not all(isinstance(d, dict) for d in items):
            index.issues.append(DatasheetIssue("bad_format", "Kök bir nesne (veya nesne listesi) değil.", path.name))
            continue
        for data in items:
            ds = parse_datasheet(data, path)
            if ds.mpn is None:
                index.issues.append(DatasheetIssue("missing_mpn", "MPN alanı yok, dosya adı kullanıldı.", path.name))
            if not ds.pins:
                index.issues.append(DatasheetIssue("no_pins", "Pin listesi yok veya boş.", path.name))
            if ds.pins and ds.unknown_pin_keys:
                index.issues.append(DatasheetIssue(
                    "unknown_pin_fields", "Pin alanları tanınmadı, okunmadı: "
                    + ", ".join(f"'{k}'" for k in ds.unknown_pin_keys[:8]), path.name))
            if ds.pins and not any(p.function or p.electrical or p.connection or p.details for p in ds.pins):
                index.issues.append(DatasheetIssue(
                    "empty_pin_fields", "Hiçbir pinde görev/elektriksel/bağlantı bilgisi yok "
                    "(alan adları: " + ", ".join(f"'{k}'" for k in _pin_keys(data)[:8]) + ").", path.name))
            index.datasheets.append(ds)
    by_mpn: dict[str, list[Datasheet]] = {}
    for ds in index.datasheets:
        by_mpn.setdefault(norm_token(ds.key_mpn), []).append(ds)
    for items in by_mpn.values():
        if len(items) > 1:
            names = ", ".join(sorted({d.path.name for d in items}))
            index.issues.append(DatasheetIssue(
                "duplicate_mpn", f"{items[0].key_mpn} için {len(items)} datasheet var ({names}); "
                "pin listesi en dolu olan kullanılır.", items[0].path.name))
    return index


def _pin_keys(data: dict) -> list[str]:
    pins = _get(data, SECTION_PINS)
    keys: dict[str, None] = {}
    for p in pins if isinstance(pins, list) else []:
        if isinstance(p, dict):
            keys.update(dict.fromkeys(map(str, p)))
    return list(keys)


def _read_json(path: Path, index: DatasheetIndex):
    """UTF-8 (BOM'lu da olur); olmazsa Windows Türkçe kodlaması (cp1254) denenir."""
    raw = path.read_bytes()
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except UnicodeDecodeError:
        data = json.loads(raw.decode("cp1254"))
        index.issues.append(DatasheetIssue("encoding", "UTF-8 değil, Windows Türkçe (cp1254) olarak okundu.",
                                           path.name))
        return data
