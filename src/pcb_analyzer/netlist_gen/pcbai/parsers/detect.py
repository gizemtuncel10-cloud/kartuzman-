"""Girdi formatı otomatik tanıma (uzantı + içerik imzası)."""
from __future__ import annotations

import os

import re

from . import edif, kicad_pcb, kicad_sch, netlist_generic, netlist_kicad, odbpp

# hiçbir koşulda netlist sayılmayacak uzantılar (kendi çıktılarımız + belgeler)
_NEVER_NETLIST = {".json", ".md", ".log", ".html", ".htm", ".xml", ".yaml",
                  ".yml", ".docx", ".xlsm", ".zip", ".png", ".jpg", ".jpeg",
                  ".svg", ".db", ".sqlite"}
# uygulamanın ürettiği dosya adları (uzantı ne olursa olsun)
_OUTPUT_NAME = re.compile(
    r"^(board_|ics_|netlist_|sematik_devre_analizi|sematik_doldurma|dogrulama|rapor_)"
    r"|(\.dolduruldu\.)|(_rapor\.)", re.I)


def classify_file(path: str) -> str:
    """Tek dosyanın türünü döner: kicad_netlist / kicad_sch / generic_netlist /
    bom / odbpp_archive / schematic / datasheet / unknown."""
    name = os.path.basename(path).lower()
    ext = os.path.splitext(name)[1]

    if ext in (".csv", ".xlsx", ".xls", ".bom"):
        return "bom"
    if ext == ".prjpcb":
        return "altium_proje"
    if ext == ".pcbdoc":
        return "altium_pcb"
    if odbpp.is_odbpp_archive(name):
        return "odbpp_archive"
    # Şematik KAYNAK dosyaları: Altium .SchDoc, Mentor DxDesigner sayfası
    # ya da bunları içeren zip. Tanıma uzantıya değil İÇERİĞE bakar.
    if _is_schematic(path, name, ext):
        return "schematic"

    # Bizim ÜRETTİĞİMİZ çıktılar ve yapılandırılmış belgeler netlist adayı
    # değildir: aynı klasörde durduklarında (çok olur) kaynak yeniden
    # ayrıştırılırken içerikleri net adı olarak okunuyordu.
    if ext in _NEVER_NETLIST or _OUTPUT_NAME.match(name):
        return "unknown"
    if ext in (".net", ".netlist", ".txt", ".asc", ".tel", ".cmp", ".eco", "") or ext:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                head = fh.read(8192)
        except OSError:
            return "unknown"
        if kicad_pcb.looks_like(head):
            return "kicad_pcb"
        if kicad_sch.looks_like(head):
            return "kicad_sch"
        if edif.looks_like(head):
            return "edif"
        if netlist_kicad.looks_like(head):
            return "kicad_netlist"
        if netlist_generic.looks_like(head):
            return "generic_netlist"
    return "unknown"


def classify_path(path: str) -> str:
    """Dosya veya dizin türü."""
    if os.path.isdir(path):
        return "odbpp_dir" if odbpp.is_odbpp_dir(path) else "directory"
    return classify_file(path)


def _is_schematic(path: str, name: str, ext: str) -> bool:
    """Dosya Altium/Mentor şematik kaynağı (ya da onları içeren zip) mı?"""
    from . import altium_sch, mentor_sch, schsource
    if altium_sch.looks_like(name):
        return True
    if ext == ".zip":
        try:
            files, _ = schsource.collect([path])
        except Exception:      # noqa: BLE001
            return False
        return any(schsource.detect_format(n, d) for n, d in files[:60])
    try:
        with open(path, "rb") as fh:
            head = fh.read(200000)
    except OSError:
        return False
    if altium_sch.is_altium_sch(head):
        return True
    return mentor_sch.looks_like(name) and mentor_sch.is_viewdraw(head)
