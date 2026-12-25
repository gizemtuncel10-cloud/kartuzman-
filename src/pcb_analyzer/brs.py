"""BRS (kart gereksinim belgesi) okuma (kullanıcı kararları, 2026-12-25).

DOORS'tan dışa aktarılmış HTML: tek tablo, her satır bir DOORS nesnesi. Sütun adları belgeden belgeye değişir
("ReqID" / "RID" …); bu yüzden adlara değil yere bakılır: **1. sütun kimlik, 2. sütun içerik**. Satır türü sütun adından
değil değerden anlaşılır ("Requirement", "Heading", "Table Caption" …); tür sütunu yoksa numaralı başlık ve kimliği olan
satırlar kullanılır. Yalnız arayüz (2) ve fonksiyonel (3) gereksinim bölümleri alınır; bölüm hem numarasıyla hem de
başlıktaki sözcükle (INTERFACE / FUNCTIONAL) bulunur, ikisi uyuşmazsa sözcük geçerlidir ve notta yazar (çift kontrol).

Tablolar HTML tablosuysa metin olarak, resimse (PNG/JPG/GIF/WEBP; BMP Qt ile PNG'ye çevrilir) modele görsel olarak
gider. Okunamayan resim (WMF/EMF, eksik dosya) notta yazar. Model çağrılmaz; dosya yalnız okunur.
"""
from __future__ import annotations

import base64
import html
import mimetypes
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote

TYPE_VALUES = {"requirement", "heading", "information", "table caption", "figure caption", "table/figure",
               "default", "title", "text", "na", "n/a", "-", "...", "…", "tbd"}
SECTION_KEYS = {"interface": ("INTERFACE", "ARAYUZ"), "functional": ("FUNCTIONAL", "FONKSIYONEL", "ISLEVSEL")}
SECTION_NUMBERS = {"interface": "2", "functional": "3"}
SECTION_TITLES = {"interface": "arayüz gereksinimleri", "functional": "fonksiyonel gereksinimler"}
IMAGE_MIME = {"image/png", "image/jpeg", "image/gif", "image/webp"}
MAX_IMAGE_BYTES = 8 * 1024 * 1024
_CAPTION_ID = re.compile(r"^(table|figure|tablo|şekil|sekil)\b", re.IGNORECASE)
_HEADING = re.compile(r"^(\d+(?:\.\d+)*)\.?\s+(\S.*)$")


def _fold(s: str) -> str:
    return (s or "").translate(str.maketrans("ıİşŞğĞüÜöÖçÇ", "iIsSgGuUoOcC")).upper()


@dataclass
class _Cell:
    text: list[str] = field(default_factory=list)
    imgs: list[str] = field(default_factory=list)
    anchors: list[str] = field(default_factory=list)
    nested: bool = False

    @property
    def value(self) -> str:
        lines = [" ".join(x.split()).strip(" |") for x in "".join(self.text).split("\n")]
        return "\n".join(x for x in lines if x).strip()


class _Parser(HTMLParser):
    """Dış tablonun satır/hücreleri; iç tablolar hücre metnine 'a | b' satırları olarak yazılır."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.depth = 0
        self.rows: list[tuple[list[_Cell], bool]] = []      # (hücreler, başlık satırı mı)
        self.row: list[_Cell] | None = None
        self.header = False
        self.cell: _Cell | None = None
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "title":
            self._in_title = True
        elif tag == "table":
            self.depth += 1
            if self.depth > 1 and self.cell is not None:
                self.cell.nested = True
                self.cell.text.append("\n")
        elif tag == "tr":
            if self.depth == 1:
                self.row, self.header = [], False
            elif self.cell is not None:
                self.cell.text.append("\n")
        elif tag in ("td", "th"):
            if self.depth == 1 and self.row is not None:
                self.cell = _Cell()
                self.row.append(self.cell)
                self.header = self.header or tag == "th"
        elif self.cell is not None:
            if tag == "br" or tag in ("p", "div", "li"):
                self.cell.text.append("\n")
            elif tag == "img" and a.get("src"):
                self.cell.imgs.append(a["src"])
            elif tag == "a" and a.get("name"):
                self.cell.anchors.append(a["name"])

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag == "table":
            if self.depth > 1 and self.cell is not None:
                self.cell.text.append("\n")
            self.depth = max(0, self.depth - 1)
        elif tag in ("td", "th"):
            if self.depth == 1:
                self.cell = None
            elif self.cell is not None:
                self.cell.text.append(" | ")
        elif tag == "tr" and self.depth == 1 and self.row is not None:
            self.rows.append((self.row, self.header))
            self.row = None

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif self.cell is not None:
            self.cell.text.append(data)


@dataclass
class BrsImage:
    label: str                 # IMG1 …
    caption: str
    source: str                # dosya adı / "gömülü"
    mime: str = ""
    data: bytes = b""

    def data_url(self) -> str:
        return f"data:{self.mime};base64,{base64.b64encode(self.data).decode('ascii')}"


@dataclass
class BrsItem:
    rid: str
    kind: str                  # requirement | table | figure
    section: str               # "3.2 Primary / Secondary Power Block"
    part: str                  # interface | functional
    text: str
    attributes: dict = field(default_factory=dict)
    images: list[str] = field(default_factory=list)      # BrsImage etiketleri

    def to_model(self, attributes: bool = True, max_text: int | None = None) -> dict:
        text = self.text if max_text is None or len(self.text) <= max_text else self.text[:max_text] + " …"
        d = {"id": self.rid, "section": self.section, "text": text}
        if self.kind != "requirement":
            d["kind"] = self.kind
        if attributes and self.attributes:
            d["attributes"] = self.attributes
        if self.images:
            d["images"] = self.images
        return d


@dataclass
class BrsDoc:
    path: str
    title: str = ""
    items: list[BrsItem] = field(default_factory=list)
    images: dict[str, BrsImage] = field(default_factory=dict)
    sections: dict[str, str] = field(default_factory=dict)   # interface/functional → "2 INTERFACE REQUIREMENTS"
    notes: list[str] = field(default_factory=list)

    @property
    def requirements(self) -> list[BrsItem]:
        return [i for i in self.items if i.kind == "requirement"]

    def ids(self) -> dict[str, BrsItem]:
        return {_fold(i.rid): i for i in self.items}

    def lookup(self, rid: str) -> BrsItem | None:
        return self.ids().get(_fold(str(rid).strip()))

    def summary(self) -> dict:
        return {"file": Path(self.path).name, "title": self.title, "sections": self.sections,
                "requirements": len(self.requirements), "tables": sum(i.kind != "requirement" for i in self.items),
                "images": len(self.images),
                "items": {i.rid: {"section": i.section, "kind": i.kind, "text": i.text, "images": len(i.images)}
                          for i in self.items}}


def _resolve_image(src: str, base: Path) -> tuple[str, bytes, str, str | None]:
    """(kaynak adı, veri, mime, sorun)."""
    if src.startswith("data:"):
        m = re.match(r"data:([^;,]+)(;base64)?,(.*)", src, re.S)
        if not m:
            return "gömülü", b"", "", "gömülü resim okunamadı"
        raw = base64.b64decode(m.group(3)) if m.group(2) else unquote(m.group(3)).encode("latin-1")
        return "gömülü", raw, sniff_mime(raw) or m.group(1).lower(), None
    rel = unquote(src.split("?")[0].replace("\\", "/"))
    if rel.lower().startswith("file:"):
        rel = re.sub(r"^file:/*", "", rel)
    path = Path(rel) if Path(rel).is_absolute() else base / rel
    if not path.is_file():
        found = _find_image_file(Path(rel).name, base)
        if found is None:
            return rel, b"", "", (f"dosya bulunamadı ({base} ve alt klasörlerinde yok; DOORS dışa aktarımının "
                                  f"resim dosyalarını .htm ile aynı klasöre kopyalayın)")
        path = found
    if path.stat().st_size > MAX_IMAGE_BYTES:
        return path.name, b"", "", "dosya çok büyük"
    data = path.read_bytes()
    mime = sniff_mime(data) or (mimetypes.guess_type(path.name)[0] or "").lower()
    return path.name, data, mime, None


def _find_image_file(name: str, base: Path) -> Path | None:
    """Resim .htm'nin yanında yoksa (kullanıcı bildirimi, 2026-12-25: "dosya bulunamadı"): aynı adı uzantılı
    ("…Object_Text-0.png") ve alt klasörlerde ("<ad>_files", "images"…; en fazla 3 düzey) arar."""
    if not name:
        return None
    low = name.lower()
    try:
        candidates = [p for depth in ("*", "*/*", "*/*/*", "*/*/*/*") for p in base.glob(depth)]
    except OSError:
        return None
    exact = [p for p in candidates if p.is_file() and p.name.lower() == low]
    if exact:
        return exact[0]
    stem = [p for p in candidates if p.is_file() and p.name.lower().startswith(low + ".")
            and p.suffix.lower() not in (".htm", ".html")]
    return stem[0] if stem else None


def sniff_mime(data: bytes) -> str:
    """Biçim dosyanın ilk baytlarından (DOORS OLE resimlerinin adında uzantı yok: "OLE…Object_Text-0")."""
    if data.startswith(b"\x89PNG"):
        return "image/png"
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"BM"):
        return "image/bmp"
    if data.startswith(b"\xd7\xcd\xc6\x9a") or data[:4] in (b"\x01\x00\x09\x00", b"\x02\x00\x09\x00"):
        return "image/wmf"
    if data[40:44] == b" EMF":
        return "image/emf"
    return ""


def _to_png(data: bytes) -> bytes | None:
    """BMP gibi biçimleri Qt ile PNG'ye çevirir (WMF/EMF Qt'de yok: None)."""
    try:
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice
        from PySide6.QtGui import QImage
    except Exception:  # noqa: BLE001
        return None
    img = QImage()
    if not img.loadFromData(data) or img.isNull():
        return None
    buf = QByteArray()
    dev = QBuffer(buf)
    dev.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(dev, "PNG")
    return bytes(buf)


def _pick_sections(tops: list[tuple[str, str]]) -> tuple[dict[str, str], list[str]]:
    """Üst düzey başlıklar (numara, başlık) → bölüm numarası. Çift kontrol: numara + sözcük."""
    chosen, notes = {}, []
    for part, keys in SECTION_KEYS.items():
        num = SECTION_NUMBERS[part]
        by_num = next(((n, t) for n, t in tops if n == num), None)
        by_kw = next(((n, t) for n, t in tops if any(k in _fold(t) for k in keys)), None)
        if by_num and by_kw and by_num[0] == by_kw[0]:
            chosen[part] = num
        elif by_kw:
            chosen[part] = by_kw[0]
            notes.append(f"BRS: {SECTION_TITLES[part]} {num} numaralı bölüm değil, başlığa göre "
                         f"{by_kw[0]} numaralı bölüm alındı ({by_kw[1]}); kontrol edin.")
        elif by_num:
            chosen[part] = num
            notes.append(f"BRS: {num} numaralı bölümün başlığında {'/'.join(keys)} sözcüğü yok ({by_num[1]}); "
                         f"{SECTION_TITLES[part]} olarak yine alındı, kontrol edin.")
        else:
            notes.append(f"BRS: {SECTION_TITLES[part]} bölümü bulunamadı (ne {num} numaralı ne de "
                         f"{'/'.join(keys)} başlıklı bölüm var).")
    return chosen, notes


def parse_brs(path: str | Path) -> BrsDoc:
    path = Path(path)
    raw = path.read_bytes()
    text = None
    for enc in ("utf-8-sig", "cp1254", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    p = _Parser()
    p.feed(text or "")
    p.close()
    doc = BrsDoc(str(path), html.unescape(" ".join(p.title.split())))
    header = next((cells for cells, is_head in p.rows if is_head), None)
    names = [c.value for c in header] if header else []
    rows = [cells for cells, is_head in p.rows if not is_head and len(cells) >= 2]
    if not rows:
        doc.notes.append("BRS: tabloda satır bulunamadı (DOORS HTML dışa aktarımı mı?).")
        return doc

    def values(cells):
        return {c.value.strip().lower() for c in cells[2:]}

    typed = any(values(c) & {"requirement", "heading"} for c in rows)

    def heading(cells):
        first = cells[1].value.split("\n")[0]
        m = _HEADING.match(first)
        if typed:
            return (m.group(1), m.group(2)) if "heading" in values(cells) and m else \
                ("", first) if "heading" in values(cells) else None
        return (m.group(1), m.group(2)) if m and len(first) < 150 and not cells[0].value else None

    tops = []
    for cells in rows:
        h = heading(cells)
        if h and h[0] and "." not in h[0]:
            tops.append((h[0], h[1]))
    chosen, notes = _pick_sections(tops)
    doc.notes += notes
    part_of = {n: part for part, n in chosen.items()}
    for part, n in chosen.items():
        doc.sections[part] = f"{n} " + next(t for k, t in tops if k == n)

    base = path.parent
    section, part, pending_caption = "", None, None
    empty = no_id = 0
    for cells in rows:
        h = heading(cells)
        if h:
            num, title = h
            if num:
                top = num.split(".")[0]
                part = part_of.get(top)
                section = f"{num} {title}"
            pending_caption = None
            continue
        if part is None:
            continue
        rid, cell = cells[0].value, cells[1]
        vals = values(cells)
        content = cell.value
        is_caption = bool(vals & {"table caption", "figure caption"}) or bool(_CAPTION_ID.match(rid))
        is_object = "table/figure" in vals
        if is_caption:
            pending_caption = (rid or (cell.anchors[0] if cell.anchors else ""), content,
                               "figure" if "figure" in (" ".join(vals) + rid).lower() else "table")
            continue
        imgs = []
        for src in cell.imgs:
            label = f"IMG{len(doc.images) + 1}"
            name, data, mime, problem = _resolve_image(src, base)
            if not problem and mime not in IMAGE_MIME:
                png = _to_png(data)
                if png:
                    data, mime = png, "image/png"
                else:
                    kind = {"image/wmf": "WMF", "image/emf": "EMF"}.get(mime) or Path(name).suffix or mime or "bilinmeyen"
                    problem = f"biçim desteklenmiyor ({kind}; PNG/JPG olarak dışa aktarın)"
            if problem:
                doc.notes.append(f"BRS resmi okunamadı ({name}): {problem}.")
                continue
            caption = pending_caption[1] if (is_object and pending_caption) else (rid or section)
            doc.images[label] = BrsImage(label, caption, name, mime, data)
            imgs.append(label)
        if is_object or (pending_caption and not rid and not ("requirement" in vals)):
            cap_id, cap_text, kind = pending_caption or ("", "", "table")
            if content or imgs:
                oid = cap_id or (f"X{cell.anchors[0].lstrip('X')}" if cell.anchors else f"T{len(doc.items) + 1}")
                doc.items.append(BrsItem(oid, kind, section, part, (cap_text + ("\n" + content if content else ""))
                                         .strip(), images=imgs))
            elif cap_text:
                doc.notes.append(f"BRS: '{cap_text}' ({section}) içeriği boş (tablo/resim dışa aktarılmamış).")
            pending_caption = None
            continue
        pending_caption = None
        is_req = "requirement" in vals if typed else bool(rid)
        if not is_req:
            continue
        if not content and not imgs:
            empty += 1
            continue
        if not rid:
            no_id += 1
            rid = cell.anchors[0] if cell.anchors else f"R{len(doc.items) + 1}"
        attrs = {}
        for k, c in enumerate(cells[2:], start=2):
            v = c.value
            if v and v.strip().lower() not in TYPE_VALUES:
                attrs[names[k] if k < len(names) and names[k] else f"sütun {k + 1}"] = v
        doc.items.append(BrsItem(rid, "requirement", section, part, content, attrs, imgs))
    if empty:
        doc.notes.append(f"BRS: {empty} gereksinim satırı boş olduğu için alınmadı.")
    if no_id:
        doc.notes.append(f"BRS: {no_id} gereksinimin 1. sütunu (kimlik) boş; DOORS nesne numarası kimlik yapıldı.")
    doc.notes.insert(0, f"BRS: {Path(path).name}: {len(doc.requirements)} gereksinim, "
                        f"{sum(i.kind != 'requirement' for i in doc.items)} tablo/şekil, {len(doc.images)} resim "
                        f"({', '.join(doc.sections.values()) or 'bölüm yok'}).")
    return doc


__all__ = ["BrsDoc", "BrsImage", "BrsItem", "parse_brs"]
