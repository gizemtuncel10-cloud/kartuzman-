"""Adım 0: netlist + datasheet yükleme, eşleştirme, sınıflandırma ve özet (SPEC 5 Adım 0)."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .config import Patterns
from .datasheets.loader import Datasheet, DatasheetIndex, scan_datasheets
from .datasheets.matching import MISSING, DatasheetMatcher, MatchResult
from .netlist.classify import IC, PASSIVE, Classification, classify_component
from .netlist.loader import TYPE_FROM_DATASHEET, Netlist, load_netlist

Progress = Callable[[int, int, str], None]


@dataclass
class LoadSummary:
    component_count: int
    dnp_count: int
    net_count: int
    pin_count: int
    ic_count: int
    datasheet_files: int
    matched_count: int
    missing_ic_count: int
    review_count: int
    untyped_count: int
    unused_datasheet_count: int
    netlist_issue_count: int
    datasheet_issue_count: int


@dataclass
class LoadedBoard:
    netlist: Netlist
    datasheets: DatasheetIndex
    matches: dict[str, MatchResult]
    classes: dict[str, Classification]
    unused_datasheets: list[Datasheet] = field(default_factory=list)
    type_inference: list = field(default_factory=list)   # component_types.TypeInference kayıtları
    # Analize gidecek ek datasheet bölümleri (Patterns.analysis_note_sections); None: hepsi.
    note_sections: list[str] | None = None

    def category(self, refdes: str) -> str:
        return self.classes[refdes].category

    def datasheet_for(self, refdes: str) -> Datasheet | None:
        return self.matches.get(refdes, MISSING).datasheet

    def categories(self) -> dict[str, str]:
        return {r: c.category for r, c in self.classes.items()}

    def missing_ics(self) -> list[str]:
        # Dizili olmayan (DNP) entegrenin datasheet'i analiz için gerekmez (kullanıcı sorusu 2026-11-08).
        return [r for r, c in self.classes.items()
                if c.category == IC and self.matches[r].status == "missing" and self.netlist.components[r].populated]

    def untyped(self) -> list[str]:
        """Türü ne netlist'te ne datasheet'te olan parçalar (yapay zekâ ile tamamlanacak)."""
        return [r for r, c in self.netlist.components.items() if c.type is None]

    def review_matches(self) -> list[str]:
        return [r for r, m in self.matches.items() if m.status == "found" and m.needs_review]

    def summary(self) -> LoadSummary:
        nl = self.netlist
        return LoadSummary(
            component_count=len(nl.components),
            dnp_count=len(nl.dnp()),
            net_count=len(nl.nets),
            pin_count=nl.pin_count,
            ic_count=sum(1 for c in self.classes.values() if c.category == IC),
            datasheet_files=len(self.datasheets.datasheets),
            matched_count=sum(1 for m in self.matches.values() if m.status == "found"),
            missing_ic_count=len(self.missing_ics()),
            review_count=len(self.review_matches()),
            untyped_count=len(self.untyped()),
            unused_datasheet_count=len(self.unused_datasheets),
            netlist_issue_count=len(nl.issues),
            datasheet_issue_count=len(self.datasheets.issues),
        )


def build_board(netlist: Netlist, index: DatasheetIndex, patterns: Patterns) -> LoadedBoard:
    matcher = DatasheetMatcher(index.datasheets)
    matches: dict[str, MatchResult] = {}
    classes: dict[str, Classification] = {}
    for refdes, comp in netlist.components.items():
        # Türü pasif olan parçalar datasheet aramasına girmez (datasheet klasörü entegreler için).
        pre = classify_component(comp, patterns, has_datasheet=False)
        match = MISSING if pre.category == PASSIVE and comp.type else matcher.match(comp.mpn)
        matches[refdes] = match
        # Netlist'te tür yoksa ("unknown" dahil) datasheet "Tip" alanı kullanılır (SPEC 4.1).
        if comp.type is None and match.datasheet is not None and match.datasheet.part_type:
            comp.type = match.datasheet.part_type
            comp.type_source = TYPE_FROM_DATASHEET
        classes[refdes] = classify_component(comp, patterns, has_datasheet=match.status == "found")
    used = {id(m.datasheet) for m in matches.values() if m.datasheet is not None}
    unused = [ds for ds in index.datasheets if id(ds) not in used]
    return LoadedBoard(netlist, index, matches, classes, unused,
                       note_sections=list(getattr(patterns, "analysis_note_sections", None) or []))


def mark_dnp_without_part_number(netlist: Netlist, patterns: Patterns) -> list[str]:
    """Kullanıcı kararı (2026-11-08): netlist'te `part_number`'ı olmayan parça BOM'da yoktur, yani dizili değildir
    (`populated: true` yazsa da). Test noktaları BOM'da olmayan bakır pedlerdir; dizili sayılmaya devam eder.
    Dizili değil sayılan parçaların listesi döner; her birine `dnp_note` yazılır, tek satırlık bir uyarı eklenir."""
    from .netlist.loader import NetlistIssue
    from .text import norm_token, refdes_prefix
    tp_prefixes = {p.upper() for p in patterns.test_point_prefixes}
    changed = []
    for refdes, comp in netlist.components.items():
        if comp.part_number or not comp.populated:
            continue
        if refdes_prefix(refdes) in tp_prefixes or norm_token(comp.type or "") in ("testpoint", "testpad"):
            continue
        comp.populated = False
        comp.dnp_note = comp.dnp_note or "part_number yok (BOM'da yok): dizili değil sayıldı"
        changed.append(refdes)
    if changed:
        shown = ", ".join(changed[:12]) + (f" … (+{len(changed) - 12})" if len(changed) > 12 else "")
        netlist.issues.append(NetlistIssue(
            "dnp_no_part_number", f"{len(changed)} parça part_number olmadığı için dizili değil sayıldı: {shown}. "
            "(Ayarlar → Eşikler'den kapatılabilir.)", changed))
    return changed


def load_board(
    netlist_path: str | Path,
    datasheet_dir: str | Path | None,
    patterns: Patterns,
    progress: Progress | None = None,
    dnp_without_part_number: bool = False,
) -> LoadedBoard:
    report = progress or (lambda *_: None)
    report(0, 3, "Netlist okunuyor")
    netlist = load_netlist(netlist_path)
    if dnp_without_part_number:
        mark_dnp_without_part_number(netlist, patterns)
    report(1, 3, "Datasheet'ler taranıyor")
    index = scan_datasheets(datasheet_dir) if datasheet_dir else DatasheetIndex()
    report(2, 3, "Eşleştiriliyor")
    board = build_board(netlist, index, patterns)
    report(3, 3, "Tamamlandı")
    return board
