"""Şematik KAYNAK dosyaları — zip / klasör / tekil dosya önyüzü.

Bir projenin şematiği tek dosya değildir: 16 sayfalık bir şematik 16 ayrı
``.SchDoc`` (Altium) ya da 16 ayrı sayfa dosyasıdır (Mentor DxDesigner).
Kullanıcının 16 dosyayı tek tek seçmesi gerekmesin diye giriş **zip** (ya da
klasör) olarak alınır; bu modül içindeki sayfaları tanır, doğru okuyucuya
dağıtır ve hepsini TEK ``Board``'a birleştirir.

    src = load("proje_sematik.zip")
    src.board       → parçalar + (çıkarılabildiyse) bağlantılar
    src.sheet_stats → sayfa sayfa ne okundu
    src.warnings    → okunamayan/atlanan dosyalar, çıkarım sınırları

Biçim tanıma UZANTIYA DEĞİL İÇERİĞE bakar: kurumlar sayfa dosyalarını
``.1``, ``.sch``, uzantısız ya da ``.SCHDOC`` diye adlandırabiliyor.
"""
from __future__ import annotations

import os
import zipfile
from dataclasses import dataclass, field

from ..model import Board
from . import altium_sch, mentor_sch

# zip içinde asla şematik sayılmayacak dosyalar
_SKIP_EXT = {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".zip", ".7z",
             ".rar", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
             ".exe", ".dll", ".json", ".md", ".log", ".html", ".htm",
             # Mentor DA klasöründeki baskı çıktısı — şematik verisi değil
             ".eps", ".ps"}
_SKIP_DIR = ("__macosx", ".git", "history", "backup", "yedek", "__pycache__")

# tek dosyada okunacak azami boyut (bozuk/dev dosyada takılmamak için)
_MAX_FILE = 64 * 1024 * 1024


@dataclass
class SchematicSource:
    """Ayrıştırılmış şematik kaynağı + ondan çıkarılan devre analizi."""

    board: Board
    paths: list[str] = field(default_factory=list)
    sheet_stats: list = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    analysis: dict = field(default_factory=dict)
    cancelled: bool = False
    formats: set = field(default_factory=set)
    # Bağlantı KESİN mi? ViewDraw sayfası pini nete kimlikle bağlar ("C"
    # kaydı) — orada çıkarım yoktur. Altium'da eşleşme koordinattan kurulur
    # ve yaklaşıktır. Bu ayrım kullanıcıya doğru söylenmelidir.
    exact_conn: bool = False

    @property
    def sheet_count(self) -> int:
        return len(self.sheet_stats)

    @property
    def empty_sheets(self) -> list[dict]:
        """Hiç parça çıkmayan sayfalar — okuyucu o sayfayı anlamamış olabilir."""
        return [s for s in self.sheet_stats if not s.get("parça")]

    def stats(self) -> dict:
        b = self.board
        return {
            "dosya": len(self.paths),
            "sayfa": self.sheet_count,
            "boş_sayfa": len(self.empty_sheets),
            "biçim": ", ".join(sorted(self.formats)) or "—",
            "parça": len(b.components),
            "net": len(b.nets),
            "bağlantı": sum(len(n.connections) for n in b.nets.values()),
        }


# ------------------------------------------------------------- dosya toplama
def _skip(name: str) -> bool:
    low = name.lower().replace("\\", "/")
    if any(part in low.split("/") for part in _SKIP_DIR):
        return True
    if low.endswith("/"):
        return True
    return os.path.splitext(low)[1] in _SKIP_EXT


def collect(paths: list[str]) -> tuple[list[tuple[str, bytes]], list[str]]:
    """Verilen yollardan (zip/klasör/dosya) okunacak dosyaları toplar."""
    files: list[tuple[str, bytes]] = []
    warnings: list[str] = []

    def add_file(path: str) -> None:
        try:
            if os.path.getsize(path) > _MAX_FILE:
                warnings.append(f"{os.path.basename(path)}: çok büyük, atlandı")
                return
            with open(path, "rb") as fh:
                files.append((path, fh.read()))
        except OSError as e:
            warnings.append(f"{os.path.basename(path)}: okunamadı ({e})")

    for path in paths:
        if os.path.isdir(path):
            for root, dirs, names in os.walk(path):
                dirs[:] = [d for d in dirs if d.lower() not in _SKIP_DIR]
                for n in sorted(names):
                    full = os.path.join(root, n)
                    if not _skip(n):
                        add_file(full)
        elif zipfile.is_zipfile(path):
            try:
                with zipfile.ZipFile(path) as zf:
                    for info in sorted(zf.infolist(), key=lambda i: i.filename):
                        if info.is_dir() or _skip(info.filename):
                            continue
                        if info.file_size > _MAX_FILE:
                            warnings.append(
                                f"{info.filename}: çok büyük, atlandı")
                            continue
                        with zf.open(info) as fh:
                            files.append((f"{os.path.basename(path)}:"
                                          f"{info.filename}", fh.read()))
            except (OSError, zipfile.BadZipFile) as e:
                warnings.append(f"{os.path.basename(path)}: zip açılamadı ({e})")
        else:
            add_file(path)
    return files, warnings


def _en_yeni_surumler(files: list[tuple[str, bytes]]
                      ) -> tuple[list[tuple[str, bytes]], list[str]]:
    """Sürümlenmiş sayfaların yalnız EN YENİSİNİ bırakır.

    Mentor Design Architect bir sayfayı her kaydedişte yeni sürüm dosyası
    yazar (``sheet2.ssht_170``, ``sheet2.ssht_171``) ve eskisini silmez. İkisi
    birden okunursa aynı sayfa iki kez sayılır: parça ve net sayısı ikiye
    katlanır, doğrulama sahte fark bildirir. Dönüş: (kalanlar, atlananlar).
    """
    en_yeni: dict[str, tuple[int, int]] = {}      # sayfa adı → (sürüm, sıra)
    for i, (name, _data) in enumerate(files):
        v = mentor_sch.da_sheet_version(name)
        if v is None:
            continue
        sayfa, surum = v
        anahtar = f"{os.path.dirname(name)}|{sayfa}"
        if anahtar not in en_yeni or surum > en_yeni[anahtar][0]:
            en_yeni[anahtar] = (surum, i)

    tutulan = {i for _s, i in en_yeni.values()}
    kalan: list[tuple[str, bytes]] = []
    atlanan: list[str] = []
    for i, (name, data) in enumerate(files):
        if mentor_sch.da_sheet_version(name) and i not in tutulan:
            atlanan.append(os.path.basename(name.split(":")[-1]))
        else:
            kalan.append((name, data))
    return kalan, atlanan


def detect_format(name: str, data: bytes) -> str | None:
    """Dosyanın biçimi: ``altium`` · ``mentor`` · tanınmazsa None."""
    if not data:
        return None
    # UZANTI ÖNCE ELER: Altium projesinin klasöründe aynı kayıt biçimini
    # kullanan ama SAYFA OLMAYAN dosyalar vardır (.SchLib sembol kütüphanesi,
    # .PcbDoc, .PrjPcb, .OutJob …). İçerik imzası bunları da "altium" sayıyor
    # ve kütüphane sembolleri karta hayalet parça olarak giriyordu.
    if name.lower().endswith(altium_sch._SAYFA_OLMAYAN_UZANTI):
        return None
    if altium_sch.is_library(data):
        return None
    if altium_sch.is_altium_sch(data):
        return "altium"
    if altium_sch.looks_like(name):
        return "altium"
    if mentor_sch.is_viewdraw(data) and (mentor_sch.looks_like(name)
                                         or b"REFDES" in data[:200000]):
        return "mentor"
    return None


# --------------------------------------------------------------- yükleme
def load(paths, board_name: str = "schematic", progress=None,
         cancel=None) -> SchematicSource:
    """Zip/klasör/dosya listesinden şematik kaynağını kurar.

    ``progress(dosya, sıra, toplam)`` her sayfadan sonra çağrılır;
    ``cancel()`` True dönerse kalan sayfalar atlanır.
    """
    if isinstance(paths, str):
        paths = [paths]
    files, warnings = collect(list(paths))
    files, eski = _en_yeni_surumler(files)
    if eski:
        warnings.append(
            f"{len(eski)} dosya aynı sayfanın ESKİ sürümü olduğu için atlandı "
            f"(Mentor Design Architect sürümlemesi): {', '.join(eski[:6])}"
            + ("…" if len(eski) > 6 else ""))

    buckets: dict[str, list] = {"altium": [], "mentor": []}
    skipped: list[str] = []
    total = len(files)
    cancelled = False
    for i, (name, data) in enumerate(files, 1):
        if cancel and cancel():
            cancelled = True
            warnings.append(f"İşlem yarıda kesildi ({i - 1}/{total} dosya)")
            break
        kind = detect_format(name, data)
        if kind is None:
            skipped.append(os.path.basename(name.split(":")[-1]))
        else:
            buckets[kind].append((name, data))
        if progress:
            progress(name, i, total)

    if skipped:
        # ATLANANLARIN ADI YAZILIR: "N dosya tanınmadı" demek, hiç sayfa
        # çıkmayan bir zip'te kullanıcıyı çaresiz bırakıyordu — yanlış dosyayı
        # mı zip'ledi, biçim mi tanınmıyor, ayırt edilemiyordu.
        ornek = ", ".join(sorted(set(skipped))[:8])
        warnings.append(
            f"{len(skipped)} dosya şematik sayfası olarak tanınmadı, atlandı: "
            f"{ornek}" + ("…" if len(set(skipped)) > 8 else ""))

    board = Board(name=board_name)
    stats: list = []
    formats: set = set()

    if buckets["altium"]:
        formats.add("Altium")
        try:
            b, st = altium_sch.parse_files(buckets["altium"], board_name)
            _merge(board, b)
            stats += st
        except Exception as e:  # noqa: BLE001 — bir biçim çökse diğeri okunsun
            warnings.append(f"Altium okuma hatası: {type(e).__name__}: {e}")
    if buckets["mentor"]:
        formats.add("Mentor")
        try:
            b, st, w = mentor_sch.parse_files(buckets["mentor"], board_name)
            _merge(board, b)
            stats += st
            warnings += w
        except Exception as e:  # noqa: BLE001
            warnings.append(f"Mentor okuma hatası: {type(e).__name__}: {e}")

    if not files:
        warnings.append("Verilen yolda hiç dosya bulunamadı")
    elif not formats:
        warnings.append(
            "Hiçbir dosya Altium (.SchDoc) ya da Mentor (DxDesigner sayfa) "
            "şematiği olarak tanınmadı — zip'in içinde şematik sayfaları "
            "olduğundan emin olun")

    # Bağlantı yalnız Mentor sayfalarından ve AÇIK "C" kayıtlarından geldiyse
    # kesindir; Altium karıştıysa koordinat eşleşmesi devrededir → yaklaşık.
    exact = bool(buckets["mentor"]) and not buckets["altium"] and \
        mentor_sch.has_explicit_conns(buckets["mentor"])

    board.warnings.extend(w for w in warnings if w not in board.warnings)
    src = SchematicSource(board=board, paths=[str(p) for p in paths],
                          sheet_stats=stats, warnings=warnings,
                          cancelled=cancelled, formats=formats,
                          exact_conn=exact)
    return src


def _merge(into: Board, other: Board) -> None:
    """İkinci board'u ilkine katar (aynı refdes'te dolu alan ezilmez)."""
    for refdes, comp in other.components.items():
        dst = into.get_or_create_component(refdes)
        for attr in ("part_number", "manufacturer_pn", "value", "footprint",
                     "type", "sheet", "manufacturer", "description"):
            if not getattr(dst, attr) and getattr(comp, attr):
                setattr(dst, attr, getattr(comp, attr))
        if not comp.populated:
            dst.populated = False
            dst.dnp_note = dst.dnp_note or comp.dnp_note
        known = {p.pin for p in dst.pins}
        for p in comp.pins:
            if p.pin not in known:
                dst.pins.append(p)
    for name, net in other.nets.items():
        dst = into.get_or_create_net(name)
        for r, p in net.connections:
            dst.add(r, p)
