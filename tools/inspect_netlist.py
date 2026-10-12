#!/usr/bin/env python3
"""Gerçek netlist / datasheet JSON dosyalarının YAPISINI özetler (SPEC bölüm 2.2).

Yalnızca şunlar yazdırılır:
  - anahtar yolları (ör. ``components[].pins[].net``),
  - eleman sayıları, alan tipleri, farklı değer sayısı,
  - alan başına en fazla 2 MASKELENMİŞ örnek (harf -> x/X, rakam -> 9).

Ham değerler varsayılan olarak hiçbir zaman yazdırılmaz. ``--show-values`` ile adı verilen
kategori alanlarının (ör. ``type``, ``class``) değer listesi isteğe bağlı olarak gösterilebilir;
refdes, net adı, parça numarası gibi alanlar için bu seçenek kullanılmamalıdır. Çok fazla anahtarı olan sözlükler (ör. refdes ile
anahtarlanmış yapı) ``{*}`` olarak daraltılır ki anahtar adları veri sızdırmasın.

Kullanım:
    python tools/inspect_netlist.py netlist.json
    python tools/inspect_netlist.py netlist.json --datasheets datasheet_klasoru/
    python tools/inspect_netlist.py --datasheets datasheet_klasoru/
    python tools/inspect_netlist.py netlist.json --show-values type,class,pintype,value_source
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

MAX_SAMPLES = 2
# Bu sayıdan fazla anahtarı olan sözlük "veri sözlüğü" kabul edilir ve anahtarları daraltılır.
DICT_COLLAPSE_THRESHOLD = 50
DISTINCT_CAP = 100_000
SHOW_VALUES_CAP = 60
# Bu adlar --show-values ile istense bile gösterilmez (gizli veri).
NEVER_SHOW = {"refdes", "net", "name", "part_number", "manufacturer_pn", "description", "pin"}
MASK_MAX_LEN = 40


def mask_value(value: object) -> str:
    """Bir değerin şeklini koruyup içeriğini gizler."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return "<sayı>"
    text = str(value)
    out = []
    for ch in text[:MASK_MAX_LEN]:
        if ch.isdigit():
            out.append("9")
        elif ch.isalpha():
            out.append("X" if ch.isupper() else "x")
        else:
            out.append(ch)
    if len(text) > MASK_MAX_LEN:
        out.append(f"…(+{len(text) - MASK_MAX_LEN} karakter)")
    return '"' + "".join(out) + '"'


def _type_name(value: object) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "str"
    if isinstance(value, list):
        return "list"
    if isinstance(value, dict):
        return "dict"
    return type(value).__name__


@dataclass
class PathStats:
    occurrences: int = 0
    types: Counter = field(default_factory=Counter)
    distinct: set = field(default_factory=set)
    distinct_overflow: bool = False
    samples: list = field(default_factory=list)
    list_lengths: list = field(default_factory=list)
    dict_key_counts: list = field(default_factory=list)
    collapsed: bool = False
    values: Counter | None = None

    def add_scalar(self, value: object) -> None:
        if not self.distinct_overflow:
            digest = hashlib.blake2b(repr(value).encode("utf-8"), digest_size=8).digest()
            self.distinct.add(digest)
            if len(self.distinct) > DISTINCT_CAP:
                self.distinct_overflow = True
                self.distinct.clear()
        if self.values is not None:
            if value in self.values or len(self.values) < SHOW_VALUES_CAP:
                self.values[value] += 1
        masked = mask_value(value)
        if len(self.samples) < MAX_SAMPLES and masked not in self.samples:
            self.samples.append(masked)


class StructureCollector:
    def __init__(self, show_values: set[str] | None = None) -> None:
        self.paths: dict[str, PathStats] = {}
        self.show_values = (show_values or set()) - NEVER_SHOW

    def _stats(self, path: str) -> PathStats:
        stats = self.paths.get(path)
        if stats is None:
            stats = self.paths[path] = PathStats()
            field_name = path.rsplit(".", 1)[-1].removesuffix("[]")
            if field_name in self.show_values:
                stats.values = Counter()
        return stats

    def walk(self, value: object, path: str = "$") -> None:
        stats = self._stats(path)
        stats.occurrences += 1
        stats.types[_type_name(value)] += 1
        if isinstance(value, dict):
            stats.dict_key_counts.append(len(value))
            if len(value) > DICT_COLLAPSE_THRESHOLD:
                stats.collapsed = True
                key_stats = self._stats(path + ".<anahtar>")
                for key, child in value.items():
                    key_stats.occurrences += 1
                    key_stats.types["str"] += 1
                    key_stats.add_scalar(key)
                    self.walk(child, path + "{*}")
            else:
                for key, child in value.items():
                    self.walk(child, f"{path}.{key}")
        elif isinstance(value, list):
            stats.list_lengths.append(len(value))
            for child in value:
                self.walk(child, path + "[]")
        else:
            stats.add_scalar(value)

    def report_lines(self) -> list[str]:
        lines = []
        for path in sorted(self.paths):
            st = self.paths[path]
            types = ", ".join(f"{t}×{n}" for t, n in st.types.most_common())
            parts = [f"{path}", f"  tip: {types}"]
            if st.list_lengths:
                lens = st.list_lengths
                parts.append(
                    f"  liste uzunluğu: toplam {sum(lens)}, min {min(lens)}, max {max(lens)}"
                )
            if st.dict_key_counts:
                keys = st.dict_key_counts
                parts.append(f"  anahtar sayısı: min {min(keys)}, max {max(keys)}")
            if st.collapsed:
                parts.append("  NOT: çok anahtarlı sözlük, anahtar adları gizlendi ({*})")
            if st.samples:
                distinct = f">{DISTINCT_CAP}" if st.distinct_overflow else str(len(st.distinct))
                parts.append(f"  farklı değer: {distinct}")
                parts.append(f"  maskeli örnek: {', '.join(st.samples)}")
            if st.values:
                shown = ", ".join(f"{v!r}×{n}" for v, n in st.values.most_common())
                more = f" (ilk {SHOW_VALUES_CAP} farklı değer)" if len(st.values) >= SHOW_VALUES_CAP else ""
                parts.append(f"  değerler{more}: {shown}")
            lines.append("\n".join(parts))
        return lines


def _load_json(path: Path) -> object:
    with path.open("r", encoding="utf-8-sig") as fh:
        return json.load(fh)


def inspect_netlist(path: Path, show_values: set[str] | None = None) -> str:
    data = _load_json(path)
    collector = StructureCollector(show_values)
    collector.walk(data)
    header = [
        "=== NETLIST YAPI ÖZETİ ===",
        f"dosya boyutu: {path.stat().st_size} bayt",
        f"kök tipi: {_type_name(data)}",
        "",
    ]
    return "\n".join(header) + "\n\n".join(collector.report_lines()) + "\n"


def inspect_datasheets(folder: Path) -> str:
    files = sorted(p for p in folder.rglob("*") if p.is_file())
    json_files = [p for p in files if p.suffix.lower() == ".json"]
    other = Counter(p.suffix.lower() or "<uzantısız>" for p in files if p not in json_files)
    collector = StructureCollector()
    failed = 0
    name_samples: list[str] = []
    for p in json_files:
        try:
            data = _load_json(p)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            failed += 1
            continue
        collector.walk(data)
        masked = mask_value(p.stem)
        if len(name_samples) < MAX_SAMPLES and masked not in name_samples:
            name_samples.append(masked)
    header = [
        "=== DATASHEET KLASÖRÜ YAPI ÖZETİ ===",
        f"JSON dosya sayısı: {len(json_files)}",
        f"okunamayan JSON: {failed}",
        f"diğer dosyalar: {dict(other) if other else 'yok'}",
        f"maskeli dosya adı örneği: {', '.join(name_samples) if name_samples else '-'}",
        "(yollardaki $ = tek bir datasheet dosyasının kökü; sayılar tüm dosyaların toplamıdır)",
        "",
    ]
    return "\n".join(header) + "\n\n".join(collector.report_lines()) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Netlist/datasheet JSON yapısını ham veriyi göstermeden özetler."
    )
    parser.add_argument("netlist", nargs="?", type=Path, help="netlist.json yolu")
    parser.add_argument("--datasheets", type=Path, help="datasheet JSON klasörü")
    parser.add_argument("-o", "--output", type=Path, help="özeti dosyaya yaz")
    parser.add_argument(
        "--show-values",
        default="",
        help="değer listesi gösterilecek kategori alanları, virgülle (ör. type,class,pintype). "
             "refdes/net/parça no gibi alanlar her durumda gizli kalır.",
    )
    args = parser.parse_args(argv)

    if args.netlist is None and args.datasheets is None:
        parser.error("netlist dosyası veya --datasheets klasörü verilmeli")

    sections = []
    if args.netlist is not None:
        show = {f.strip() for f in args.show_values.split(",") if f.strip()}
        sections.append(inspect_netlist(args.netlist, show))
    if args.datasheets is not None:
        if not args.datasheets.is_dir():
            parser.error(f"klasör bulunamadı: {args.datasheets}")
        sections.append(inspect_datasheets(args.datasheets))
    text = "\n".join(sections)

    if args.output:
        args.output.write_text(text, encoding="utf-8")
        print(f"Özet yazıldı: {args.output}")
    else:
        # Windows konsolunda kodlanamayan karakterler çökme yerine '?' olsun.
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(errors="replace")
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
