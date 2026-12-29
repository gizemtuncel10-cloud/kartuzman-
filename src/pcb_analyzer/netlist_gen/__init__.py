"""Kaynak dosyalardan netlist.json üretimi (kullanıcı isteği, 2026-12-27).

``pcbai/`` alt paketi schematic-ai uygulamasından AYNEN alınmıştır (kullanıcı izniyle): ODB++, BOM, KiCad, Altium,
Mentor, EDIF, PADS… okuyucuları ve netlist'teki tür / değer / net sınıfı / pin tipi alanlarını belirleyen analiz
zinciri. Çıktı schematic-ai'nin ``netlist_<kart>.json`` dosyasıyla aynıdır. Entegre bilgisi (LLM / datasheet
zenginleştirmesi) netlist'e girmez.

Dosya schematic-ai'nin yazdığıyla aynıdır (kullanıcı isteği, 2026-12-29); değişen yalnız üretim damgasıdır
(``generator_build``, ``generated_at``, ``integrity``). Değeri boş direnç/kondansatör/bobin/ferrit schematic-ai'deki
gibi yerel IC veritabanından, yoksa seçili modelden (kalıba uymayan cevap reddedilir) doldurulur. Değerin kaynağı
dosyaya yazılmaz; çağıran isterse ``value_sources`` sözlüğüyle alır.
"""
from __future__ import annotations

import os
import re


def generate_netlist(paths: list[str], out_dir: str | None = None, board_name: str | None = None,
                     client=None, report=None, token=None, datasheet_dir: str | None = None,
                     value_sources: dict | None = None
                     ) -> tuple[dict, str | None]:
    """Girdi dosyaları/klasörleri → (netlist sözlüğü, yazılan dosya). ``out_dir`` verilirse
    ``netlist_<kart>.json`` olarak (schematic-ai'deki gibi mühürlü) yazılır. ``client`` (KARTAI model istemcisi)
    verilirse veritabanından çözülemeyen pasif değerleri modele sorulur. ``datasheet_dir``: bu
    bilgisayarda schematic-ai'nin IC kayıtları yoksa pin adları bu klasördeki entegre JSON'larından okunur.
    ``value_sources`` verilirse {refdes: değerin kaynağı} ("mpn:…", "ic-db:…", "llm:…") ile doldurulur.
    Verilen BOM okunamaz ya da kartla eşleşmezse ``BomError`` (eksik netlist yazılmaz)."""
    from .pcbai import circuits
    from .pcbai.knowledge.icdb import EK_DIZIN
    mark = EK_DIZIN.set(str(datasheet_dir) if datasheet_dir else None)
    circuits._ICDB_ONB.clear()            # program açıkken klasör değişirse eski kayıtlar kullanılmasın
    try:
        return _generate(paths, out_dir, board_name, client, report, token, value_sources)
    finally:
        EK_DIZIN.reset(mark)
        circuits._ICDB_ONB.clear()


class BomError(ValueError):
    """BOM verildi ama kullanılamadı: parça no, üretici ve pin adları eksik bir netlist üretilmesin."""


def _check_bom(board) -> None:
    if not board.have_bom:
        return
    for w in board.warnings:
        if w.startswith("BOM hatası") or (w.startswith("BOM '") and "refdes kolonu bulunamadı" in w):
            raise BomError(f"{w}. Netlist üretilmedi (parça no ve pin adları eksik olurdu). Dosyayı kapatıp yeniden "
                           "deneyin ya da .xlsx/.csv olarak kaydedin.")
    with_pins = [c for c in board.components.values() if c.pins]
    if with_pins and not any(c.extra.get("in_bom") for c in with_pins):
        raise BomError("BOM'daki hiçbir refdes karttaki parçalarla eşleşmiyor; BOM başka bir karta ait olabilir. "
                       "Netlist üretilmedi.")


def missing_bom(paths: list[str]) -> bool:
    """Kaynaklar arasında ODB++ var ama BOM yok mu? (schematic-ai bu durumda BOM'u ayrıca sorar.)"""
    from .pcbai.parsers import detect, odbpp
    files = []
    for p in map(str, paths):
        files += [os.path.join(p, f) for f in os.listdir(p)] if os.path.isdir(p) and not odbpp.is_odbpp_dir(p) else [p]
    if any(is_bom(f) for f in files):
        return False
    return any(odbpp.is_odbpp_archive(os.path.basename(f).lower()) if os.path.isfile(f)
               else detect.classify_path(f) == "odbpp_dir" for f in files)


def is_bom(path: str) -> bool:
    from .pcbai.parsers import bom
    return not os.path.isdir(path) and bom.looks_like(str(path))


def _generate(paths, out_dir, board_name, client, report, token, value_sources) -> tuple[dict, str | None]:
    from .pcbai import muhur
    from .pcbai.jsonbuild import build_netlist_json
    from .pcbai.pipeline import analyze, parse_inputs
    board = parse_inputs([str(p) for p in paths], board_name)
    _check_bom(board)
    board = analyze(board)
    fill_values(board, client, report, token)
    doc = build_netlist_json(board)
    if value_sources is not None:
        value_sources.update({r: c.extra["value_source"] for r, c in board.components.items()
                              if c.value and c.extra.get("value_source")})
    path = None
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, f"netlist_{safe_name(board.name)}.json")
        muhur.json_yaz(path, doc)
    return doc, path


def safe_name(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name or "board").strip() or "board"


class _ValueLLM:
    """schematic-ai değer sorgusunun beklediği ``available()`` / ``generate()`` arayüzü, KARTAI istemcisiyle."""

    def __init__(self, client, report=None, token=None):
        self.client, self.report, self.token, self.calls = client, report, token, 0

    def available(self) -> bool:
        return self.client is not None

    def generate(self, prompt: str, system: str = "") -> str:
        if self.token is not None and getattr(self.token, "cancelled", False):
            raise RuntimeError("iptal edildi")
        self.calls += 1
        if self.report:
            self.report(0, 1, f"Pasif değerleri modele soruluyor ({self.calls})")
        res = self.client.chat([{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                               json_mode=False)
        return res.content or ""


def fill_values(board, client=None, report=None, token=None) -> dict:
    """Değeri boş pasifler: yerel IC veritabanı → model (schematic-ai'nin zenginleştirme adımı)."""
    from types import SimpleNamespace
    from .pcbai.knowledge.icdb import ICDatabase
    from .pcbai.pipeline import fill_values_from_knowledge
    return fill_values_from_knowledge(board, SimpleNamespace(icdb=ICDatabase(), llm=_ValueLLM(client, report, token)))
