"""Tasarım kontrolü PDF raporu (kullanıcı isteği ve kararları, 2026-12-13).

Rapora giren: Hata/Yüksek, Hata/Orta ve Tavsiye/Yüksek soruların hepsi (kullanıcı kararı, 2026-12-14; önce
Hata/Kritik) (soru, sonuç, gerekçe, bulgular) ve bütün "sorular dışı"
uyumsuzluklar türe göre gruplu (kullanıcı isteği, 2026-12-16; her birine kanıt). Her bulgu için kanıt:

* **Netlist**: bulgudaki pinler (``U5.3``) ya da parçalar arası bağlantılar (kart bilgi JSON'undan, kod üretir).
* **Datasheet JSON**: bulguyla en ilgili alanlar (alan yolu + değer).
* **Datasheet PDF**: JSON'la aynı adlı PDF'te (``AMPHENOL_CC2D33S.json`` → ``AMPHENOL_CC2D33S.pdf``) ilgili
  yer, sarı vurguyla kırpılmış görüntü ve sayfa numarası. Önce kod arar: JSON'daki İngilizce parçalar (alıntılar,
  "min … max …" değerleri, pin adı/numarası) PDF metninde birebir aranır, bulguyla ilgisine göre seçilir. Kod
  bulamazsa (ve model verildiyse) model, en ilgili 3 sayfanın metninden kelimesi kelimesine bir alıntı seçer; kod
  alıntının PDF'te birebir geçtiğini doğrular. Bulunamazsa "datasheet PDF'inde yeri bulunamadı" yazar (uydurma yok).
* **Şematik PDF**: refdes'in geçtiği yer (tam sözcük, Ctrl+F gibi), çevresiyle kırpılmış görüntü ve sayfa numarası.

Arama ve görüntü ``pypdfium2`` ile (çevrimdışı), rapor Qt ``QTextDocument`` + ``QPdfWriter`` ile yazılır.
Görüntü/arama işi arka plan iş parçacığında (``build_report``), PDF yazımı ana iş parçacığında (``write_report``).
"""
from __future__ import annotations

import html
import json
from collections import defaultdict
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import design_review as dr
from .datasheets.matching import base_mpn, normalize_mpn
from .payload import _keep as _keep_value
from .lang import T, is_en, settings_lang, use_lang, wrap
from .text import fold, natural_key

PDF_NAME = dr.FILE_STEM + ".pdf"


def pdf_name(result: "dr.ReviewResult | None") -> str:
    """``<kart>_design_control.pdf`` (2026-12-27)."""
    return dr.file_stem(result) + ".pdf"
MAX_REFS_DS = 2              # bulgu başına datasheet'i gösterilen parça
MAX_REFS_SCH = 2             # bulgu başına şematik kesiti
SCH_NEIGH_PAD = 510.0        # şematik bulgusu doğrulanırken netlist komşularının aranacağı uzaklık (PDF birimi; 18 cm)
MAX_SCH_NEIGH = 40           # doğrulamada aranan en fazla komşu (parça + net adı)
MAX_SNIPPETS = 2             # parça başına datasheet kesiti
MAX_NETLIST_LINES = 10
MAX_JSON_LINES = 3
RELEVANCE_CHARS = 900        # ilgi kontrolünde kesit başına modele giden metin
RELEVANCE_BATCH = 8          # ilgi kontrolünde çağrı başına bulgu
MAX_RELEVANCE_CALLS = 40
RELEVANCE_OUT_PER_CAND = 60  # aday başına tahmini cevap token'ı (id + kısa gerekçe)
MAX_MODEL_LOOKUPS = 60       # raporda en fazla model çağrısı (yer bulma)
MODEL_PAGES = 3
MODEL_PAGE_CHARS = 6000
MAX_HITS = 6                 # bundan çok yerde geçen parça ayırt edici değildir
DS_SCALE = 2.0
SCH_SCALE = 3.0
SCH_PAD = 110.0              # şematikte refdes çevresi (PDF birimi, 1/72 inç)
DS_PAD = 40.0
FIG_SCALE = 2.5
FIG_CANDIDATES = 8  # pin adına göre seçim için PDF başına aday şekil sayısı
FIG_MAX_HEIGHT = 620.0       # şekil başlığından uzaklaşarak aranacak en fazla yükseklik

_MAP = {"μ": "µ", "−": "-", "–": "-", "—": "-", " ": " ", " ": " ", " ": " ", "“": '"', "”": '"',
        "’": "'", "‘": "'", "≤": "<=", "≥": ">="}


def _fold_char(ch: str) -> str:
    ch = _MAP.get(ch, ch)
    return unicodedata.normalize("NFKC", ch).lower()


def norm_index(text: str) -> tuple[str, list[int]]:
    """PDF metnini aramaya hazırlar: boşluklar teke iner, simgeler eşitlenir, küçük harf. İkinci değer her
    karakterin özgün metindeki yeri (vurgu kutuları için)."""
    out: list[str] = []
    idx: list[int] = []
    space = True
    for i, ch in enumerate(text):
        if ch.isspace() or ch in "\x02\x03￾":
            if not space:
                out.append(" ")
                idx.append(i)
            space = True
            continue
        for c in _fold_char(ch):
            out.append(c)
            idx.append(i)
        space = False
    return "".join(out), idx


def norm_query(q: str) -> str:
    return re.sub(r"\s+", " ", "".join(_fold_char(c) for c in q)).strip()


@dataclass
class Hit:
    page: int                                   # 0 tabanlı
    boxes: list[tuple[float, float, float, float]]   # (sol, alt, sağ, üst), PDF birimi

    def bbox(self) -> tuple[float, float, float, float]:
        return (min(b[0] for b in self.boxes), min(b[1] for b in self.boxes),
                max(b[2] for b in self.boxes), max(b[3] for b in self.boxes))


# Sayfa üst/alt bilgisi: modelin "birebir geçiyor" diye seçtiği ama kanıt olmayan alıntılar (10 kartlık deneme,
# 2026-12-16: "Rev. I | Page 3 of 20" kanıt olarak raporlandı).
_BOILERPLATE = re.compile(r"(?i)\bpage\s+\d+\s+(of|/)\s+\d+\b|\bsayfa\s+\d+\s*/\s*\d+|^\s*rev\.?\s*[a-z0-9]{1,3}\s*(\||$)|"
                          r"©|\bcopyright\b|\bwww\.|https?://|\ball rights reserved\b|\bdocument (number|feedback)\b")


class PdfIndex:
    """Bir PDF'in sayfa metinleri ve karakter kutuları (Ctrl+F gibi arama)."""

    def __init__(self, path: Path) -> None:
        import pypdfium2 as pdfium
        self.path = Path(path)
        self.pdf = pdfium.PdfDocument(str(path))
        self.pages = []
        self.rotation: list[int] = []
        for page in self.pdf:
            # Döndürülmüş (yatay) sayfa: karakter kutuları dönmemiş sayfa düzlemindedir; sayfa 0°'ye alınır ki kesit
            # bölgeleri ve çizim aynı düzlemde olsun; kesit görüntüsü sonra dik çevrilir (crop_png).
            rot = page.get_rotation() % 360
            if rot:
                page.set_rotation(0)
            self.rotation.append(rot)
            tp = page.get_textpage()
            text = tp.get_text_range()
            norm, idx = norm_index(text)
            self.pages.append((page, tp, text, norm, idx))
        self.crop_texts: dict[bytes, str] = {}      # kesit görüntüsü → kesitteki metin (model ilgi kontrolü)
        self.last_width = 0.0                       # son kesitin gösterilen genişliği (PDF birimi)

    def __len__(self) -> int:
        return len(self.pages)

    def text(self, i: int) -> str:
        return self.pages[i][2]

    def norm(self, i: int) -> str:
        return self.pages[i][3]

    def _boxes(self, i: int, start: int, end: int) -> list[tuple[float, float, float, float]]:
        _page, tp, _t, _n, idx = self.pages[i]
        out = []
        for k in range(idx[start], idx[end - 1] + 1):
            b = tp.get_charbox(k)
            if b[2] > b[0] and b[3] > b[1]:
                out.append(tuple(b))
        return out

    def find(self, query: str, limit: int = 50) -> list[Hit]:
        q = norm_query(query)
        hits: list[Hit] = []
        if not q:
            return hits
        for i, (_p, _tp, _t, norm, _idx) in enumerate(self.pages):
            k = norm.find(q)
            while k >= 0 and len(hits) < limit:
                boxes = self._boxes(i, k, k + len(q))
                if boxes:
                    hits.append(Hit(i, boxes))
                k = norm.find(q, k + 1)
        return hits

    def find_word(self, word: str, limit: int = 50) -> list[Hit]:
        """Tam sözcük (refdes): "U1" "U10"da bulunmaz; çok parçalı sembol eki ("U1A") kabul edilir."""
        q = re.escape(norm_query(word))
        rx = re.compile(rf"(?<![a-z0-9_]){q}(?:[a-h])?(?![a-z0-9_])")
        hits: list[Hit] = []
        for i, (_p, _tp, _t, norm, _idx) in enumerate(self.pages):
            for m in rx.finditer(norm):
                boxes = self._boxes(i, m.start(), m.start() + len(norm_query(word)))
                if boxes:
                    hits.append(Hit(i, boxes))
                if len(hits) >= limit:
                    return hits
        return hits

    def page_size(self, i: int) -> tuple[float, float]:
        return self.pages[i][0].get_size()

    def crop_png(self, page: int, region: tuple[float, float, float, float], highlights: list[Hit],
                 scale: float) -> bytes:
        """``region`` (sol, alt, sağ, üst) PDF biriminde; vurgular sarı yarı saydam."""
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRectF
        from PySide6.QtGui import QColor, QImage, QPainter, QPen
        p = self.pages[page][0]
        w, h = p.get_size()
        left, bottom, right, top = max(region[0], 0), max(region[1], 0), min(region[2], w), min(region[3], h)
        if right - left < 2 or top - bottom < 2:          # sayfa dışına düşen bölge: bütün sayfa (çökmesin)
            left, bottom, right, top = 0.0, 0.0, w, h
        bitmap = p.render(scale=scale, rev_byteorder=True,
                          crop=(left, bottom, w - right, h - top))
        data = bytes(bitmap.buffer)
        fmt = QImage.Format_RGB888 if bitmap.n_channels == 3 else QImage.Format_RGBA8888
        img = QImage(data, bitmap.width, bitmap.height, bitmap.stride, fmt).copy()
        painter = QPainter(img)
        painter.setPen(QPen(QColor(230, 150, 0), max(1.0, scale * 0.6)))
        painter.setBrush(QColor(255, 220, 0, 110))
        for hit in highlights:
            if hit.page != page:
                continue
            l, b, r, t = hit.bbox()
            if r < left or l > right or t < bottom or b > top:
                continue
            painter.drawRect(QRectF((l - left - 1) * scale, (top - t - 1) * scale, (r - l + 2) * scale,
                                    (t - b + 2) * scale))
        painter.end()
        rot = self.rotation[page] if page < len(self.rotation) else 0
        if rot:
            from PySide6.QtGui import QTransform
            img = img.transformed(QTransform().rotate(rot))
        self.last_width = (top - bottom) if rot in (90, 270) else (right - left)
        buf = QByteArray()
        dev = QBuffer(buf)
        dev.open(QIODevice.WriteOnly)
        img.save(dev, "PNG")
        dev.close()
        png = bytes(buf.data())
        self.crop_texts[png] = " ".join(_text_in(self, page, (left, bottom, right, top)).split())[:RELEVANCE_CHARS]
        return png

    def close(self) -> None:
        try:
            self.pdf.close()
        except Exception:  # noqa: BLE001
            pass


# --------------------------------------------------------------------------------------------------------------
# Sözcükler ve ilgi puanı
# --------------------------------------------------------------------------------------------------------------

_STOP = {"ve", "ile", "bir", "icin", "olan", "gibi", "veya", "ama", "the", "and", "for", "with", "this", "that",
         "are", "not", "from", "bu", "da", "de", "olarak", "kadar", "daha", "cok", "her", "pin", "pini", "pinleri",
         "net", "kart", "karta", "kartta", "uzerinden", "datasheet", "netlist", "deger", "degeri", "yok", "var",
         "ise", "olmali", "olmalidir", "edilmis", "edilir", "gore", "olup", "icinde", "parca", "baglanti", "bagli"}


def tokens(text: str) -> set[str]:
    out = set()
    for t in re.findall(r"[a-z]+[0-9]*[a-z0-9]*|[0-9]+(?:[.,][0-9]+)?", fold(str(text or ""))):
        t = t.replace(",", ".")
        if t[0].isdigit():
            t = t.rstrip("0").rstrip(".") if "." in t else t
            if t:
                out.add(t)
        elif (len(t) >= 3 or any(c.isdigit() for c in t)) and t not in _STOP:
            out.add(t)
    return out


def _score(a: set[str], b: set[str]) -> int:
    common = a & b
    return sum(2 if t[0].isdigit() or any(c.isdigit() for c in t) else 1 for t in common)


def _short(text: str, n: int = 400) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


# --------------------------------------------------------------------------------------------------------------
# Datasheet JSON alanları
# --------------------------------------------------------------------------------------------------------------

@dataclass
class Leaf:
    path: str
    value: str
    pin: str | None = None


def _leaves(obj, path: str = "", pin: str | None = None) -> list[Leaf]:
    out: list[Leaf] = []
    if isinstance(obj, dict):
        p = pin
        for k in obj:
            if re.search(r"pin\s*(no|num|numara)|^pin$", fold(str(k)).replace("_", " ")) and isinstance(
                    obj[k], (str, int)):
                p = str(obj[k]).strip()
        for k, v in obj.items():
            out += _leaves(v, f"{path} › {k}" if path else str(k), p)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out += _leaves(v, f"{path}[{i + 1}]", pin)
    elif isinstance(obj, str):
        if obj.strip() and _keep_value(obj):  # "Datasheet'te bulunmuyor" gibi boş değerler kanıt değil
            out.append(Leaf(path, obj.strip(), pin))
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        out.append(Leaf(path, str(obj), pin))
    return out


def component_datasheet(view: dr.BoardView, r: str):
    """Parçanın datasheet JSON'u (ham, kart yüklüyse) ya da analiz dosyasındaki datasheet alanları."""
    board = view.board
    ds = board.datasheet_for(r) if board is not None else None
    if ds is not None and ds.raw:
        return ds.raw, ds
    c = view.comps.get(r) or {}
    if c.get("datasheet_status") != "found":
        return None, None
    raw = {k: c[k] for k in ("mpn", "type", "datasheet_purpose", "datasheet_specs", "datasheet_notes") if c.get(k)}
    pins = []
    for p in c.get("pins") or []:
        entry = {k: p[k] for k in ("pin", "datasheet_name", "datasheet_function", "datasheet_electrical",
                                   "datasheet_connection", "datasheet_details") if p.get(k)}
        if len(entry) > 1:
            pins.append(entry)
    if pins:
        raw["pins"] = pins
    return raw, None


def _datasheet_key(view: dr.BoardView, r: str) -> str | None:
    """Aynı datasheet'i kullanan parçalar için ortak anahtar (aynı parça numarası → aynı kanıt): eşleşen datasheet
    dosyası, yoksa analiz dosyasındaki datasheet alanlarının içeriği (pin net'leri olmadan)."""
    raw, ds = component_datasheet(view, r)
    if raw is None:
        return None
    if ds is not None:
        return "file:" + str(getattr(ds, "path", "") or getattr(ds, "file_stem", "") or id(ds))
    body = {k: v for k, v in raw.items() if k != "mpn"}
    if not body:
        return None
    return "doc:" + json.dumps(body, sort_keys=True, ensure_ascii=False, default=str)


_QUOTED = re.compile(r"[\"“]([^\"”]{10,300})[\"”]")
_SPLIT = re.compile(r"[;\n|]|\.\s|\(|\)|:\s|\s[-–—]\s|→|•")


def fragments(value: str) -> list[str]:
    """Bir JSON değerinden PDF'te aranacak parçalar (uzundan kısaya)."""
    out: list[str] = []
    for m in _QUOTED.finditer(value):
        out.append(m.group(1).strip())
    if len(value) <= 160:
        out.append(value.strip().rstrip("."))
    for part in _SPLIT.split(value):
        part = part.strip(" ,.'\"“”")
        if 10 <= len(part) <= 200:
            out.append(part)
    seen, result = set(), []
    for f in sorted(out, key=len, reverse=True):
        key = norm_query(f)
        words = re.findall(r"[a-z0-9]+", key)
        if key in seen or len(words) < 2 or not re.search(r"[a-z]{2}", key):
            continue
        seen.add(key)
        result.append(f)
    return result[:10]


# --------------------------------------------------------------------------------------------------------------
# PDF dosyası bulma
# --------------------------------------------------------------------------------------------------------------

class PdfFolder:
    """Datasheet PDF klasörü: dosya adı JSON'la aynı; yoksa MPN'den (dosya adının sondaki parçaları dahil)."""

    def __init__(self, folder: str | Path | None) -> None:
        self.folder = Path(folder) if folder else None
        self.by_stem: dict[str, Path] = {}
        self.by_key: dict[str, list[Path]] = {}
        if self.folder is None or not self.folder.is_dir():
            return
        for path in sorted(self.folder.rglob("*")):
            if path.is_file() and path.suffix.lower() == ".pdf":
                self.by_stem.setdefault(path.stem.casefold(), path)
                words = [w for w in re.split(r"[_\s]+", path.stem) if w]
                keys = {normalize_mpn(path.stem), base_mpn(path.stem)}
                keys |= {normalize_mpn("".join(words[k:])) for k in range(1, len(words))}
                for key in keys:
                    if len(key) >= 4:
                        self.by_key.setdefault(key, []).append(path)

    def for_part(self, json_stem: str | None, mpn: str | None) -> Path | None:
        if json_stem and json_stem.casefold() in self.by_stem:
            return self.by_stem[json_stem.casefold()]
        for key in (normalize_mpn(mpn or ""), base_mpn(mpn or "")):
            if key and len(self.by_key.get(key, [])) >= 1:
                return self.by_key[key][0]
        return None


# --------------------------------------------------------------------------------------------------------------
# Rapor verisi
# --------------------------------------------------------------------------------------------------------------

# --------------------------------------------------------------------------------------------------------------
# Bağlantı / uygulama şeması (kullanıcı isteği, 2026-12-14: bağlantıyla ilgili bulguda datasheet'in
# "Typical Connection Diagram" gibi şekli gösterilsin; üreticiden bağımsız çalışsın)
# --------------------------------------------------------------------------------------------------------------

# Numaralı şekil başlığı: "Figure 10.", "Fig 1.", "Fig. 3:", "FIGURE 2-1:", "Figure 8-1.", "Şekil 4." ...
_FIG_NUM = r"(?:figure|fig\.?|şekil)[ \t]*(\d+(?:[-–.]\d+)?[a-z]?)[ \t]*[.:—–-][ \t]*"
_CAPTION = re.compile(rf"(?im)^[ \t]*{_FIG_NUM}(\S[^\r\n]{{2,140}})")
_FIG_SPLIT = re.compile(rf"(?i)\s+(?={_FIG_NUM}\S)")
# öncelik sırasıyla şekil adları
_FIGURE_KINDS = [
    re.compile(r"typical\s+(connection|application|operating\s+circuit|circuit|configuration|hook|schematic|"
               r"wiring)|application(s)?\s+(circuit|diagram|schematic|example)|"
               r"(basic|recommended|reference|simple|standard)\s+(connection|circuit|application|schematic|"
               r"configuration)|\bapplication\b|uygulama\s+devresi|bağlantı\s+şeması|tipik\s+(uygulama|bağlantı)"),
    re.compile(r"block\s+diagram|logic\s+diagram|simplified\s+schematic|functional\s+diagram|equivalent\s+circuit|"
               r"internal\s+(circuit|schematic|diagram)|blok\s+diyagram"),
    re.compile(r"pin\s*(configuration|diagram|assignment|out|connection)s?|connection\s+diagrams?|pin\s+dizilimi"),
]
_FIGURE_SKIP = re.compile(r"test\s+(circuit|setup|load)|measurement|\bvs\.?\b|versus|distribution|response|"
                          r"characteristic|outline|tape|reel|footprint|land\s+pattern|dimension|timing|waveform|"
                          r"histogram|layout|marking|package|evaluation|application\s+note|soldering|reflow|"
                          r"performance(?!\s+line)|thermal|\bnoise\b|spectrum|curve|plot|\besd\b")
# Numarasız bölüm/şekil başlığı ("Typical Applications", "TYPICAL APPLICATION", "Internal Block Diagram");
# yalnız kısa ve tek başına satır, metin içindeki geçişler değil
_HEADING = re.compile(
    r"(?i)^(?:\d+(?:\.\d+)*\.?\s+)?(typical\s+(applications?(\s+(circuit|diagram|schematic)s?)?|operating\s+"
    r"circuits?|connection(\s+diagram)?s?|application\s+circuits?|circuits?)|applications?\s+(circuit|diagram|"
    r"schematic)s?|(basic|simple|recommended)\s+(application|connection|circuit)s?|"
    r"(functional|internal|simplified)?\s*block\s+diagrams?|functional\s+diagrams?|simplified\s+schematics?|"
    r"equivalent\s+circuits?|internal\s+(circuit|schematic|equivalent\s+circuit)s?|"
    r"pin\s*(configurations?|connections?|assignments?|diagrams?|outs?)|connection\s+diagrams?)\s*$")
_HEAD_KIND = (r"typical\s+(applications?(\s+(circuit|diagram|schematic)s?)?|operating\s+circuits?|"
              r"connection(\s+diagram)?s?|application\s+circuits?|circuits?)|applications?\s+(circuit|diagram|"
              r"schematic)s?|(basic|simple|recommended)\s+(\w+\s+)?(application|connection|circuit)s?|"
              r"block\s+diagrams?|functional\s+diagrams?|logic\s+diagrams?|simplified\s+schematics?|"
              r"equivalent\s+circuits?|internal\s+(circuit|schematic|equivalent\s+circuit)s?|"
              r"pin\s*(configurations?|connections?|assignments?|diagrams?|outs?)|connection\s+diagrams?")
# başlığın önünde en fazla üç büyük harfle başlayan sözcük ("Internal", "ADM232L", "Schematic and")
_HEADING2 = re.compile(rf"(?:(?:[A-Z0-9][\w/&()+-]*|and|&)\s+){{0,3}}(?i:{_HEAD_KIND})(?i:\s+examples?|\s*\([^)]*\))?")


def _is_heading(line: str) -> bool:
    """Numarasız kısa başlık satırı mı ("Typical Applications", "■ Block Diagram", "10.2 Typical Application",
    "Schematic and Connection Diagrams")? Cümle, içindekiler satırı ya da madde metni değil."""
    s = re.sub(r"^[\s■●•▪◆►–-]*(?:\d+(?:\.\d+)*\.?\s+)?", "", line).strip()
    if not s or len(s.split()) > 7 or s[-1] in ".,;:" or re.search(r"\.{4,}|…{2,}|\s\d+$", s):
        return False
    if not (s[0].isupper() or s[0].isdigit()):
        return False
    return bool(_HEADING.match(line.strip()) or _HEADING2.fullmatch(s))


_CONNECTION_WORDS = re.compile(
    r"bağla|bagla|bağlı|bagli|\bpin|çekme|cekme|pull|seri|dekuplaj|decoupl|bypass|kondansatör|kondansator|"
    r"direnç|direnc|giriş|giris|çıkış|cikis|ground|\bgnd|besleme|kısa\s*devre|boşta|bosta|yüzer|floating|"
    r"sonland|terminat|ferrit|filtre|bobin|\bnc\b|\bvout|\bvin|\bvdd|\bvcc|\bout\b|\bin\b")
FIG_ATTACH = 40.0              # başlık ile çizim arasında en büyük boşluk


_UNCONNECTED_WORDS = re.compile(
    r"(bosta|bağlantısız|baglantisiz|bağlı değil|bagli degil|bağlanmamış|baglanmamis|açık bırak|acik birak|"
    r"tek pinli net|yuzer|yüzer|floating|unconnected|not connected|left open|no connection)")


def is_unconnected_finding(text: str) -> bool:
    """Bulgu boşta/bağlantısız pin üzerine mi? (kullanıcı isteği, 2026-12-16: bu bulgularda datasheet'ten yalnız
    bağlantı şeması gösterilir; metin kesitleri genelde ilgisiz yerleri buluyordu)."""
    low = (text or "").lower()
    return bool(_UNCONNECTED_WORDS.search(low) or _UNCONNECTED_WORDS.search(fold(low)) or "floating_pin" in low)


def named_pins(view, r: str, text: str) -> list[str]:
    """Metinde datasheet adıyla geçen pinler (RT_CLK, COMP, VSENSE…): pin numaraları, metindeki sırayla.
    Ad büyük/küçük harfe duyarlı ve tam sözcük aranır (Türkçe 'en', 'in' gibi sözcükler pin sayılmasın)."""
    hits = []
    for p, _n in view.pins_of(r):
        name = str(view.ds_name(r, p) or "")
        if len(name) < 2 or name.isdigit() or name == p:
            continue
        m = re.search(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", text or "")
        if m:
            hits.append((m.start(), natural_key(p), p))
    return [p for _i, _k, p in sorted(hits)]


def is_connection_finding(text: str) -> bool:
    """Bulgu bir bağlantıyla (pin, çevre parçası, besleme/çıkış yolu) ilgili mi?"""
    return bool(_CONNECTION_WORDS.search((text or "").lower())) or bool(re.search(r"\b[A-Za-z]+\d+\.\w+", text or ""))


def _figure_rank(title: str, numbered: bool) -> int | None:
    low = title.lower()
    if numbered and (_FIGURE_SKIP.search(low) or re.search(r"\.{4,}|…{2,}|\s\d+\s*$", title)):
        return None                      # grafik, test devresi, içindekiler satırı
    for rank, rx in enumerate(_FIGURE_KINDS):
        if rx.search(low):
            if not numbered and rank == 0 and _FIGURE_SKIP.search(low):
                return None
            return rank
    return None


@dataclass
class FigureCaption:
    rank: int
    page: int                     # 0 tabanlı
    label: str                    # "Figure 10. Typical Connection Diagram" / "Typical Applications"
    box: tuple[float, float, float, float]
    numbered: bool


def _line_box(idx: PdfIndex, page: int, start: int, end: int):
    _p, tp, _t, _n, _idx = idx.pages[page]
    boxes = []
    for k in range(start, end):
        try:
            b = tp.get_charbox(k)
        except Exception:  # noqa: BLE001
            continue
        if b[2] > b[0] and b[3] > b[1]:
            boxes.append(b)
    if not boxes:
        return None
    # metin sırası görsel sıradan farklı olabilir (başka satırdan karakterler): en kalabalık satır alınır
    groups: dict[int, list] = {}
    for b in boxes:
        groups.setdefault(round((b[1] + b[3]) / 2 / 4), []).append(b)
    best = max(groups.values(), key=len)
    mid = sum((b[1] + b[3]) / 2 for b in best) / len(best)
    hgt = max(max(b[3] - b[1] for b in best), 2.0)
    boxes = [b for b in boxes if abs((b[1] + b[3]) / 2 - mid) <= hgt]
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


def figure_captions(idx: PdfIndex) -> list[FigureCaption]:
    """Bağlantı şeması olabilecek şekil başlıkları, öncelik sırasıyla: numaralı şekil başlıkları ("Figure 10.
    Typical Connection Diagram", "FIGURE 6-1: Typical Application Circuit", "Fig 1. Functional diagram") ve
    numarasız kısa başlık satırları ("Typical Applications", "TYPICAL APPLICATION", "Block Diagram")."""
    out: list[FigureCaption] = []
    lines_by_page: dict[int, list] = {}
    for p in range(len(idx)):
        text = idx.text(p)
        pos = 0
        for line in text.splitlines(keepends=True):
            start, raw = pos, line.rstrip("\r\n")
            pos += len(line)
            stripped = raw.strip()
            if not stripped or len(stripped) > 160:
                continue
            lead = len(raw) - len(raw.lstrip())
            if _CAPTION.match(raw):
                # iki sütunlu sayfada yan sütunun başlığı aynı satıra düşebilir: her başlık ayrı
                parts, off = [], lead
                for seg in _FIG_SPLIT.split(stripped):
                    k = raw.find(seg, off)
                    parts.append((seg, k if k >= 0 else off))
                    off = (k if k >= 0 else off) + len(seg)
                for seg, k in parts:
                    m = re.match(rf"(?i){_FIG_NUM}(.+)", seg)
                    if not m:
                        continue
                    box = _line_box(idx, p, start + k, start + k + len(seg))
                    if not box:
                        continue
                    lines_by_page.setdefault(p, []).append(box)
                    title = re.sub(r"\s+", " ", m.group(2)).strip()
                    rank = _figure_rank(title, True)
                    if rank is not None:
                        out.append(FigureCaption(rank, p, f"Figure {m.group(1)}. {title}", box, True))
            elif len(stripped) <= 60 and _is_heading(stripped):
                box = _line_box(idx, p, start + lead, start + lead + len(stripped))
                if not box:
                    continue
                lines_by_page.setdefault(p, []).append(box)
                rank = _figure_rank(stripped, False)
                if rank is not None:
                    out.append(FigureCaption(rank, p, re.sub(r"\s+", " ", stripped), box, False))
    idx.__dict__["_caption_lines"] = lines_by_page
    out.sort(key=lambda c: (c.rank, c.page, not c.numbered))
    return out


def caption_lines(idx: PdfIndex) -> dict[int, list[tuple[float, float, float, float]]]:
    """Sayfa başına bütün şekil başlığı satırlarının kutuları (seçilmeyenler dahil): şeklin sınırı."""
    cache = idx.__dict__.get("_caption_lines")
    if cache is not None:
        return cache
    figure_captions(idx)
    return idx.__dict__.get("_caption_lines", {})


def _page_drawings(idx: PdfIndex, page: int):
    """(çizim/görüntü kutuları, metin kutuları); üst/alt bilgi ve sayfa çerçevesi hariç."""
    import pypdfium2.raw as pdfium_c
    cache = idx.__dict__.setdefault("_draw_cache", {})
    if page in cache:
        return cache[page]
    w, h = idx.page_size(page)
    objs, texts = [], []
    try:
        objects = list(idx.pages[page][0].get_objects(max_depth=3))
    except Exception:  # noqa: BLE001
        objects = []
    # form (XObject) içindeki nesnelerin kutuları formun kendi koordinatlarındadır: formun matrisiyle sayfaya
    # çevrilir; sayfanın büyük kısmını kaplamayan form tek bir çizim sayılır
    stack: list = []                      # (seviye, matris, tek parça mı)
    for o in objects:
        level = getattr(o, "level", 0)
        while stack and stack[-1][0] >= level:
            stack.pop()
        if stack and stack[-1][2]:
            continue
        try:
            l, b, r, t = o.get_bounds()
            if stack:
                a_, b_, c_, d_, e_, f_ = stack[-1][1]
                xs, ys = [], []
                for x, y in ((l, b), (l, t), (r, b), (r, t)):
                    xs.append(a_ * x + c_ * y + e_)
                    ys.append(b_ * x + d_ * y + f_)
                l, b, r, t = min(xs), min(ys), max(xs), max(ys)
            if o.type == pdfium_c.FPDF_PAGEOBJ_FORM:
                whole = (r - l) * (t - b) < 0.6 * w * h
                m = o.get_matrix().get()
                if stack:
                    p_ = stack[-1][1]
                    m = (m[0] * p_[0] + m[1] * p_[2], m[0] * p_[1] + m[1] * p_[3],
                         m[2] * p_[0] + m[3] * p_[2], m[2] * p_[1] + m[3] * p_[3],
                         m[4] * p_[0] + m[5] * p_[2] + p_[4], m[4] * p_[1] + m[5] * p_[3] + p_[5])
                stack.append((level, m, whole))
                if not whole:
                    continue
        except Exception:  # noqa: BLE001
            continue
        if t > h - 36 or b < 40 or (r - l <= 0 and t - b <= 0):
            continue
        if o.type == pdfium_c.FPDF_PAGEOBJ_TEXT:
            texts.append((l, b, r, t))
        elif not (r - l > 0.85 * w and t - b < 4) and not (r - l > 0.85 * w and t - b > 0.7 * h):
            objs.append((l, b, r, t))
    cache[page] = (objs, texts)
    return objs, texts


def _looks_like_text_block(idx: PdfIndex, page: int, region) -> bool:
    """Bölge çizim değil tablo/düz yazı mı (uzun satırlar, içindekiler noktaları)?"""
    try:
        text = idx.pages[page][1].get_text_bounded(*region)
    except Exception:  # noqa: BLE001
        return False
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    if not lines:
        return False
    long = [x for x in lines if len(x.split()) >= 6]
    leaders = [x for x in lines if re.search(r"\.{5,}", x)]
    return len(leaders) >= 2 or (len(long) >= 4 and len(long) >= 0.35 * len(lines))


def figure_region(idx: PdfIndex, page: int, cap: tuple[float, float, float, float], heading: bool = False,
                  barriers: list | None = None):
    """Şekil başlığına ait çizim alanı ((sol, alt, sağ, üst), yön); çizim yoksa None.
    Başlığa en yakın çizim parçasından başlanır, birbirine yakın (yatay 14, dikey 28 pt) çizim/görüntü
    nesneleri birleştirilir; başka bir şekil başlığının ötesine geçilmez. Başlık şeklin altında (ADI, ST, TI)
    ya da üstünde (Microchip, NXP'nin bir kısmı, bölüm başlıkları) olabilir: numarasız başlıkta önce alt taraf,
    numaralı başlıkta yakın olan taraf. Tablo ya da düz yazı çıkan bölge alınmaz."""
    w, h = idx.page_size(page)
    cl, cb, cr, ct = cap
    objs, texts = _page_drawings(idx, page)
    barriers = barriers or []
    sides = ["below"] if heading else ["above", "below"]      # bölüm başlığı şeklin üstündedir
    found = []
    for side in sides:
        if side == "above":
            pool = [o for o in objs if o[1] >= ct - 3 and o[3] <= ct + FIG_MAX_HEIGHT]
            stop = min((bx[1] for bx in barriers if bx[1] > ct + 2 and bx[0] < cr and bx[2] > cl),
                       default=h)
            pool = [o for o in pool if o[3] <= stop + 2]
            gap = lambda o: o[1] - ct          # noqa: E731
        else:
            pool = [o for o in objs if o[3] <= cb + 3 and o[1] >= cb - FIG_MAX_HEIGHT]
            stop = max((bx[3] for bx in barriers if bx[3] < cb - 2 and bx[0] < cr and bx[2] > cl),
                       default=0.0)
            pool = [o for o in pool if o[1] >= stop - 2]
            gap = lambda o: cb - o[3]          # noqa: E731
        # bölüm başlığı ile çizim arasında alt başlık/etiket satırları olabilir
        reach, side_w = (FIG_ATTACH * 1.75, 250) if heading else (FIG_ATTACH, 120)
        seeds = [o for o in pool if gap(o) <= reach and o[0] < cr + side_w and o[2] > cl - side_w]
        if not seeds:
            continue
        # başlığın altına/üstüne denk gelen parça yan sütundaki tablodan önce gelir
        score = lambda o: gap(o) + (0 if o[0] < cr and o[2] > cl else 30)   # noqa: E731
        seed = min(seeds, key=score)
        g0 = gap(seed)
        L, B, R, T = seed
        rest = [o for o in pool if o is not seed]
        changed = True
        while changed:
            changed = False
            keep = []
            for o in rest:
                if o[0] <= R + 14 and o[2] >= L - 14 and o[1] <= T + 28 and o[3] >= B - 28:
                    L, B, R, T = min(L, o[0]), min(B, o[1]), max(R, o[2]), max(T, o[3])
                    changed = True
                else:
                    keep.append(o)
            rest = keep
        if T - B < 30 or R - L < 30:
            continue
        found.append((g0 - (15 if side == sides[0] else 0), side, (L, B, R, T)))
    if not found:
        return None
    found.sort(key=lambda f: f[0])
    for _g, side, (L, B, R, T) in found:
        if side == "above":
            B = min(B, cb)
            T = max(T, B)
        else:
            T = max(T, ct)
        for l, b, r, t in texts:                    # çizimin içindeki ve kenarındaki kısa etiketler
            if r - l < 90 and b >= B - 10 and t <= T + 10 and l >= L - 50 and r <= R + 50:
                L, B, R, T = min(L, l), min(B, b), max(R, r), max(T, t)
        L, R = min(L, cl), max(R, cr)
        region = (max(L - 6, 0), max(B - 6, 0), min(R + 6, w), min(T + 4, h))
        draw = (region[0], max(region[1], ct + 1), region[2], region[3]) if side == "above" else \
            (region[0], region[1], region[2], min(region[3], cb - 1))
        if draw[3] - draw[1] > 10 and _looks_like_text_block(idx, page, draw):
            continue
        return region, side
    return None


# --------------------------------------------------------------------------------------------------------------
# Hesap denklemi (kullanıcı isteği, 2026-12-14: "gerilim bölücü direnci yanlış takılmış; datasheet'te hesaplama
# denklemi var, datasheet'in neresini göstereceksin?")
# --------------------------------------------------------------------------------------------------------------

_CALC_WORDS = re.compile(
    r"değer|deger|hesap|bölücü|bolucu|kazanç|kazanc|formül|formul|denklem|equation|formula|gain|divider|"
    r"oran|ayarla|programla|eşik|esik|threshold|frekans|frequency|akım\s*sınır|current\s*limit|zaman\s*sabit|"
    r"soft.?start|gecikme|zaman\s*sabiti|\brset\b|\brfb\b|\brlim\b")
_EQ_INTRO = re.compile(r"(?i)\b(given\s+by|calculated|calculate|determined\s+by|set\s+by|following\s+equation|"
                       r"equation|formula|computed|programmed\s+by|as\s+follows|expressed\s+as|using\s+the|"
                       r"can\s+be\s+set|is\s+set|select(ed)?\s+using|use\s+eq)")
_EQ_MARK = re.compile(r"(?i)^\s*(equation|eq\.)\s*\(?\d+\)?|\(\s*\d{1,2}\s*\)\s*$")
_EQ_UNITS = {"v", "mv", "uv", "a", "ma", "ua", "na", "w", "mw", "hz", "khz", "mhz", "ghz", "s", "ms", "us", "ns",
             "f", "pf", "nf", "uf", "h", "uh", "nh", "mh", "c", "k", "m", "to", "and", "or", "typ", "max", "min",
             "typical", "for", "at", "with", "ohm", "ohms", "kohm", "db", "ppm", "dc", "ac", "rms", "pp", "vpp"}
EQ_SCALE = 2.5


def is_calculation_finding(text: str) -> bool:
    """Bulgu bir değer/hesap (bölücü direnci, kazanç, eşik, frekans…) üzerine mi?"""
    return bool(_CALC_WORDS.search((text or "").lower()))


def _is_equation(line: str) -> bool:
    """"VOUT = VREF × (1 + R1/R2)" gibi denklem mi? Koşul satırları ("VIN = 12 V, TA = 25°C") değil."""
    s = line.strip()
    if "=" not in s or len(s) > 140 or re.search(r"\.{4,}|…{2,}", s):
        return False
    rhs = s.split("=", 1)[1]
    lhs = re.sub(r"^[•·▪■\-–\s]+", "", s.split("=", 1)[0]).strip()
    if not lhs or len(lhs.split()) > 2 or not re.match(r"[A-Za-zΔ∆△(]", lhs):
        return False
    if re.search(r"\d\s+[-–]?\d+(?:\.\d+)?\s+[-–]?\d", rhs) or s.count("=") > 2 or \
            re.search(r",\s*[A-Za-z]{1,6}\s*=", rhs) or re.search(r"(?:^|\s)\*(?:\s|$)", rhs) or \
            re.search(r"\s[-–]?\d+(?:\.\d+)?\s+[-–]?\d+(?:\.\d+)?\s*$", rhs):
        return False                          # özellik tablosu satırı / test koşulları
    words = [w.lower().replace("µ", "u").replace("μ", "u").replace("ω", "").replace("°", "")
             for w in re.findall(r"[A-Za-zµμΩω°][A-Za-z0-9_µμΩω°]*", rhs)]
    variables = [w for w in words if w and w not in _EQ_UNITS]
    rhs_ops = re.sub(r"\(\s*\d{1,2}\s*\)", " ", rhs)                    # "(1)" denklem/dipnot numarası
    prose = [w for w in re.findall(r"\b[a-z]{3,}\b", rhs) if w not in _EQ_UNITS]
    if len(prose) >= 3:
        return False                          # tanım cümlesi ("VO at 25°C after temperature cycle…")
    operators = re.search(r"[×*/÷]|[A-Za-z0-9)\]]\+[A-Za-z0-9(]|[A-Za-z0-9)\]]\s\+\s[A-Za-z0-9(]|[A-Za-z0-9)]\s+[−–-]\s+[A-Za-z0-9(]|"
                          r"\)\s*[−–-]\s*[A-Za-z(]|\([^)]*[A-Za-z][^)]*\)|\bx\b", rhs_ops)
    return bool(variables) and bool(operators)


def equation_keys(ctx: str, pin_names: list[str]) -> set[str]:
    """Denklemde aranacak adlar: bulgudaki pinlerin datasheet adları ve metindeki VOUT/VFB/RSET gibi adlar."""
    keys = {n.upper() for n in pin_names if n and len(n) <= 8}
    keys |= {m.group(0).upper() for m in re.finditer(r"\b(?:V|R|I|C|F|T)[A-Za-z]{2,6}\b", ctx or "")
             if m.group(0).isupper() or m.group(0)[1:].isupper()}
    for long, short in (("VOUT", "VO"), ("VIN", "VI"), ("IOUT", "IO")):
        if long in keys:
            keys.add(short)
    return {k for k in keys if k not in {"GND", "NC"}}


def _eq_score_keys(line: str, keys: set[str]) -> int:
    up = re.sub(r"[^A-Z0-9 ]", " ", line.upper())
    toks = set(up.split())
    return min(4, 2 * sum(1 for k in keys if k in toks or k.replace("_", "") in toks))


def equation_regions(idx: PdfIndex, keys: set[str], pages: set[int] | None = None, limit: int = 2):
    """Datasheet'te hesap denklemleri: [(puan, sayfa, bölge, denklem kutusu, metin)], puana göre.
    Metin olarak yazılmış denklem satırı ("VOUT = VREF (1 + R1/R2)") ya da "…is given by:" gibi bir giriş
    satırının hemen altındaki çizim/görüntü (resim olarak çizilmiş denklem) aranır; giriş cümlesi, "(1)" /
    "Equation 1" işareti ve bulgudaki pin/sinyal adları puanı artırır."""
    cands = []
    for p in range(len(idx)):
        text = idx.text(p)
        lines, pos = [], 0
        for line in text.splitlines(keepends=True):
            raw = line.rstrip("\r\n")
            lines.append((pos, raw))
            pos += len(line)
        for i, (start, raw) in enumerate(lines):
            s = raw.strip()
            if not s:
                continue
            prev = " ".join(x[1] for x in lines[max(0, i - 3):i])
            nxt = lines[i + 1][1].strip() if i + 1 < len(lines) else ""
            lead = len(raw) - len(raw.lstrip())
            if _is_equation(s):
                score = 3
                if _EQ_MARK.search(s) or _EQ_MARK.search(nxt) or re.match(r"^\(?\d{1,2}\)$", nxt):
                    score += 3
                if _EQ_INTRO.search(prev):
                    score += 3
                kscore = _eq_score_keys(s, keys)
                score += kscore
                lhs = s.split("=", 1)[0].upper()
                if any(k in re.sub(r"[^A-Z0-9_]", " ", lhs).split() for k in keys):
                    score += 2                      # denklem bulgudaki sinyali veriyor (VOUT = …)
                    kscore += 2
                if re.search(r"\bR[A-Z0-9]{1,5}\b", s.upper()):
                    score += 1
                if re.search(r"R\s?\d\s*/\s*\(?\s*R\s?\d|R\s?\d\s*/\s*$", s.upper()):
                    score += 2                      # direnç oranı (bölücü)
                box = _line_box(idx, p, start + lead, start + lead + len(s))
                if box:
                    cands.append((score, p, box, s, kscore))
            elif _EQ_INTRO.search(s) and (s.endswith(":") or re.search(r"(?i)following\s+equation|given\s+by", s)):
                box = _line_box(idx, p, start + lead, start + lead + len(s))
                if not box:
                    continue
                objs, _t = _page_drawings(idx, p)
                below = [o for o in objs if o[3] <= box[1] + 2 and box[1] - o[3] <= 30 and o[3] - o[1] < 80
                         and o[0] < box[2] and o[2] > box[0] - 40]
                if not below:
                    continue
                top = max(o[3] for o in below)
                eq = [o for o in below if top - o[3] <= 12]
                ebox = (min(o[0] for o in eq), min(o[1] for o in eq), max(o[2] for o in eq), max(o[3] for o in eq))
                kscore = _eq_score_keys(prev + " " + s, keys)
                cands.append((4 + kscore, p, ebox, s, kscore))
    if keys:
        # bulgunun sinyal/pin adlarını içermeyen denklem (ör. ısıl hesap) gösterilmez
        cands = [c for c in cands if c[4] > 0]
    out = []
    for score, p, box, s, _k in sorted(cands, key=lambda c: (-c[0], c[1])):
        if score < 6 or any(o[1] == p and abs(o[3][1] - box[1]) < 60 for o in out):
            continue
        if pages and p not in pages and any(c[1] in pages and c[0] >= score - 1 for c in cands):
            continue
        w, h = idx.page_size(p)
        # giriş cümlesi ve sonraki satır kesitte görünsün; denklemin yanındaki çizimler (kesir çizgisi) dahil
        objs, _t = _page_drawings(idx, p)
        l, b, r, t = box
        for o in objs:
            if o[3] >= b - 6 and o[1] <= t + 6 and o[0] <= r + 60 and o[2] >= l - 60 and o[3] - o[1] < 60:
                l, b, r, t = min(l, o[0]), min(b, o[1]), max(r, o[2]), max(t, o[3])
        if r <= w * 0.56:                       # iki sütunlu sayfada yalnız denklemin sütunu
            x0, x1 = 20.0, max(r + 6, w * 0.52)
        elif l >= w * 0.44:
            x0, x1 = min(l - 6, w * 0.48), w - 20.0
        else:
            x0, x1 = 20.0, w - 20.0
        region = (max(min(l - 6, x0), 0), max(b - 46, 0), min(max(r + 6, x1), w), min(t + 60, h))
        out.append((score, p, region, box, s))
        if len(out) >= limit:
            break
    return out


# --------------------------------------------------------------------------------------------------------------
# Sınır tablosu, değer tablosu, uygulama notu (kullanıcı isteği, 2026-12-14: "nasıl hatalar olabilir ve
# datasheet'ten hangi bilgileri gösterebiliriz" → 1, 2 ve 4)
# --------------------------------------------------------------------------------------------------------------

_LIMIT_WORDS = re.compile(
    r"sinir|aralig|araligi|aralik|\bmaks|maksimum|minimum|\bmin\b|\bmax\b|asiyor|asar\b|asil|asilm|mutlak|"
    r"absolute|rating|derating|tolerans|izin\s*veril|dayanim|\bvih\b|\bvil\b|\bvoh\b|\bvol\b|limit|"
    r"calisma\s*kosul|recommended|operating|nominal|yetersiz|fazla|yuksek|dusuk")
_LIMIT_SECTIONS = (
    ("abs", re.compile(r"(?i)absolute\s+maximum(\s+ratings?)?|maximum\s+ratings?|limiting\s+values")),
    ("rec", re.compile(r"(?i)recommended\s+operating(\s+conditions?)?|operating\s+(ratings?|conditions?)")),
    ("elec", re.compile(r"(?i)(dc\s+|ac\s+)?electrical\s+(characteristics|specifications)|specifications|"
                        r"(dc|ac|switching|timing|static|dynamic)\s+characteristics")),
)
# bulgudaki Türkçe sözcük → tablo satırında aranacak İngilizce parametre adı (ağırlık)
_PARAM_WORDS = (
    (r"besleme", (("supply voltage", 3), ("supply", 2), ("vcc", 2), ("vdd", 2), ("vs", 1))),
    (r"giris\s*gerilim|giris\s*seviye", (("input voltage", 3),)),
    (r"cikis\s*gerilim", (("output voltage", 3),)),
    (r"cikis\s*akim|yuk\s*akim", (("output current", 3), ("load current", 3))),
    (r"giris\s*akim|kacak", (("input current", 3), ("leakage", 3))),
    (r"akim", (("current", 1),)),
    (r"calisma\s*sicakl|ortam\s*sicakl", (("operating temperature", 4), ("ambient temperature", 3))),
    (r"sicakl|isil|termal|junction", (("temperature", 3), ("junction", 2), ("thermal", 2))),
    (r"guc\s*kayb|guc\s*harca|dissip", (("power dissipation", 3), ("dissipation", 2))),
    (r"frekans|saat|clock", (("frequency", 3), ("clock", 2))),
    (r"\besd\b", (("esd", 3), ("electrostatic", 3))),
    (r"lojik|mantik|\bvih\b|\bvil\b|yuksek\s*seviye|dusuk\s*seviye|esik", (
        ("input high", 3), ("input low", 3), ("high-level input", 3), ("low-level input", 3),
        ("high level input", 3), ("low level input", 3), ("vih", 3), ("vil", 3), ("threshold", 2), ("logic", 1))),
    (r"\bvoh\b|\bvol\b|cikis\s*seviye", (("output high", 3), ("output low", 3), ("high-level output", 3),
                                         ("low-level output", 3), ("voh", 3), ("vol", 3))),
    (r"referans", (("reference", 2),)),
    (r"gerilim", (("voltage", 1),)),
)
_TABLE_HEAD = re.compile(r"(?i)\b(min(imum)?|max(imum)?|typ(ical)?|parameter|symbol|rating|conditions?|units?|"
                         r"value|limits?)\b")
LIMIT_SCALE = 2.0
TABLE_SCALE = 2.0
APP_SCALE = 2.0


def is_limit_finding(text: str) -> bool:
    """Bulgu bir sınır/aralık (mutlak maks., çalışma aralığı, VIH/VIL, sıcaklık…) üzerine mi?"""
    return bool(_LIMIT_WORDS.search(fold(text or "")))


def _page_lines(idx: PdfIndex, p: int) -> list[tuple[int, int, str]]:
    """Sayfa satırları: (başlangıç, girinti, metin)."""
    cache = idx.__dict__.setdefault("_lines_cache", {})
    if p not in cache:
        out, pos = [], 0
        for line in idx.text(p).splitlines(keepends=True):
            raw = line.rstrip("\r\n")
            if raw.strip():
                out.append((pos, len(raw) - len(raw.lstrip()), raw.strip()))
            pos += len(line)
        cache[p] = out
    return cache[p]


def _lbox(idx: PdfIndex, p: int, line: tuple[int, int, str]):
    start, lead, s = line
    cache = idx.__dict__.setdefault("_lbox_cache", {})
    key = (p, start)
    if key not in cache:
        cache[key] = _line_box(idx, p, start + lead, start + lead + len(s))
    return cache[key]


def _text_in(idx: PdfIndex, p: int, region) -> str:
    try:
        return idx.pages[p][1].get_text_bounded(*region)
    except Exception:  # noqa: BLE001
        return ""


def _column(idx: PdfIndex, p: int, l: float, r: float, bottom: float, top: float) -> tuple[float, float]:
    """Satırın sütunu (x0, x1): iki sütunlu sayfada yalnız o sütun (sütundaki satırların kenarına kadar);
    bölgede sayfa ortasını aşan bir satır (tablo, tam genişlik paragraf) varsa tam genişlik."""
    w, _h = idx.page_size(p)
    boxes = []
    for ln in _page_lines(idx, p):
        b = _lbox(idx, p, ln)
        if b is not None and b[1] >= bottom - 1 and b[3] <= top + 1:
            if b[0] < w * 0.44 and b[2] > w * 0.56:
                return 20.0, w - 20.0
            boxes.append(b)
    if l >= w * 0.44:
        left = min([b[0] for b in boxes if b[0] >= w * 0.44] + [l])
        return max(min(left - 6, w * 0.5), w * 0.44), w - 20.0
    if r <= w * 0.56:
        right = max([b[2] for b in boxes if b[2] <= w * 0.56] + [r])
        return 20.0, min(max(right + 6, w * 0.5), w * 0.56)
    return 20.0, w - 20.0


def _is_toc(s: str) -> bool:
    return bool(re.search(r"\.{4,}|…{2,}|\s\d+\s*$", s))


def _section_heading(s: str, rx) -> bool:
    t = re.sub(r"^[\s■●•▪◆►–-]*(?:\d+(?:\.\d+)*\.?\s+)?", "", s).strip()
    if not t or len(t.split()) > 8 or _is_toc(t) or t[-1] in ".,;" or not (t[0].isupper() or t[0].isdigit()):
        return False
    m = rx.search(t)
    return bool(m) and m.start() <= 12


def limit_param_terms(ctx: str, pin_names: list[str]) -> list[tuple[str, int]]:
    """Sınır tablosunda aranacak terimler: bulgunun pin/sinyal adları ve Türkçe sözcüklerinin İngilizce
    parametre adları."""
    f = fold(ctx or "")
    terms: dict[str, int] = {}
    for rx, words in _PARAM_WORDS:
        if re.search(rx, f):
            for wd, wt in words:
                terms[wd] = max(terms.get(wd, 0), wt)
    for k in equation_keys(ctx, pin_names):
        if len(k) >= 2:
            terms[k.lower()] = max(terms.get(k.lower(), 0), 3)
    for m in re.finditer(r"[A-Za-z][A-Za-z ]{6,40}", ctx or ""):         # İngilizce alıntılar (datasheet iddiası)
        seg = m.group(0).strip().lower()
        for wd in ("supply voltage", "input voltage", "output voltage", "output current", "input current",
                   "junction temperature", "storage temperature", "operating temperature", "power dissipation"):
            if wd in seg:
                terms[wd] = 4
    return sorted(terms.items(), key=lambda x: -x[1])


def _row_score(text: str, terms: list[tuple[str, int]]) -> int:
    low = " " + re.sub(r"[^a-z0-9+\- ]", " ", norm_query(text)) + " "
    score = 0
    for wd, wt in terms:
        if f" {wd} " in low or (len(wd) > 4 and wd in low):
            score += wt
    return score


# Pin açıklama tablosu (kullanıcı bildirimi, 2026-12-18: ADC'nin chip-select ve sleep pinleri bulgusunda
# datasheet'ten ilgisiz bir güç tüketimi cümlesi gösterildi; pin açıklamalarının olduğu satırlar gösterilmeli).
_PIN_TABLE_PAGE = re.compile(r"(?i)pin\s+(function|description|configuration|assignment|definition)s?|"
                             r"terminal\s+functions?|pin\s+functions?|signal\s+descriptions?")
_PIN_HEAD = re.compile(r"(?i)\b(pin|no\.?|number|name|mnemonic|description|function|terminal|type|i/o)\b")
# bulgudaki işlev sözcüğü → datasheet pin adları / görev sözcükleri
_PIN_ROLE_WORDS = (
    (r"chip[\s-]*select|\bcs\b|secim\s*pin", ("CS", "CSB", "NCS", "SS", "CE", "CHIPSELECT"), ("chip select",)),
    (r"sleep|uyku", ("SLEEP", "SLP", "STBY", "STANDBY", "PD", "PWDN", "SHDN"), ("sleep", "power down", "standby")),
    (r"standby|bekleme", ("STBY", "STANDBY", "SLEEP"), ("standby",)),
    (r"shutdown|kapatma|power[\s-]*down", ("SHDN", "SD", "PD", "PWDN"), ("shutdown", "power down")),
    (r"enable|etkinles|\ben\s+pin", ("EN", "ENABLE", "OE", "CE"), ("enable",)),
    (r"reset|resetle", ("RST", "RESET", "MR", "NRST"), ("reset",)),
    (r"output\s*enable", ("OE", "NOE"), ("output enable",)),
)


def _pin_key(name: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", fold(name or "").upper())


def finding_pins(view, r: str, text: str, others: list[str] | tuple = ()) -> list[str]:
    """Bulgunun ilgilendiği pin numaraları: REFDES.PIN / "pin N", datasheet adıyla geçen pinler, işlev sözcükleri
    ("chip-select", "sleep", "enable"…) ve bulgudaki diğer parçalarla ortak (ray dışı) net'teki pinler."""
    pins: list[str] = []

    def add(p):
        if p not in pins:
            pins.append(p)
    for m in re.finditer(rf"\b{re.escape(r)}\.([A-Za-z0-9+\-_]+)", text or ""):
        add(m.group(1))
    for p in named_pins(view, r, text):
        add(p)
    f = fold(text or "")
    all_pins = list(view.pins_of(r))
    for rx, names, words in _PIN_ROLE_WORDS:
        if not re.search(rx, f):
            continue
        keys = {_pin_key(n) for n in names}
        for p, _n in all_pins:
            name = str(view.ds_name(r, p) or "")
            func = fold(str(_pin_field(view, r, p, "datasheet_function") or ""))
            if _pin_key(name).lstrip("N") in keys or _pin_key(name) in keys or any(w in func for w in words):
                add(p)
    nets = {}
    for o in others:
        if o == r:
            continue
        for _p, n in view.pins_of(o):
            if n and n not in view.rails:
                nets[n] = o
    for p, n in all_pins:
        if n in nets:
            add(p)
    return pins


def _pin_field(view, r: str, p: str, key: str):
    for pin in (view.comps.get(r) or {}).get("pins") or []:
        if str(pin.get("pin")) == str(p):
            return pin.get(key)
    return None


def pin_desc_rows(idx: PdfIndex, pins: list[tuple[str, str]], pages: set[int] | None = None, limit: int = 2):
    """Datasheet'in pin açıklama tablosunda bulgudaki pinlerin satırları: [(puan, sayfa, bölge, vurgular, metin)].
    Satırda pin numarası ve adı (ya da satır başında ad) ve açıklama sözcükleri olmalı (pin diyagramındaki
    "12 SLEEP" etiketleri alınmaz). Kesit tablonun başlık satırından son satıra kadar."""
    want = [(str(num), _pin_key(name), name) for num, name in pins if name and len(_pin_key(name)) >= 2]
    if not want:
        return []
    by_page = []
    for p in range(len(idx)):
        lines = _page_lines(idx, p)
        page_bonus = 3 if _PIN_TABLE_PAGE.search(idx.text(p)) or any(
            _PIN_HEAD.match(ln[2]) and len(ln[2].split()) <= 8 and
            len({m.group(1).lower()[:4] for m in _PIN_HEAD.finditer(ln[2])}) >= 2 for ln in lines) else 0
        rows = []
        w2 = idx.page_size(p)[0]
        for j, ln in enumerate(lines):
            toks = ln[2].split()
            if not toks:
                continue
            head = toks[:3]
            head_keys = [_pin_key(t) for t in head]
            for num, key, name in want:
                multi = len(name.split()) > 1 and fold(ln[2][:40]).upper().find(fold(name).upper()) >= 0
                if not (key in head_keys or multi):
                    continue
                k = head_keys.index(key) if key in head_keys else 0
                if k + 1 < len(toks) and toks[k + 1].startswith(("=", "<", ">")):
                    continue                                 # "CE = 1": koşul/zaman satırı, pin satırı değil
                has_num = any(re.fullmatch(rf"{re.escape(num)}[,;:]?", t) for t in head)
                rest = toks[:k] + toks[k + 1:]
                rest = [t for t in rest if not re.fullmatch(rf"{re.escape(num)}[,;:]?", t)]
                words = re.findall(r"\b[A-Za-z][a-z]{2,}\b", " ".join(rest))
                if len(words) < 2:
                    # açıklama alt satırda olabilir ("4 EN I" / "Enable logic input…"); pin diyagramı satırı değil
                    nxt = lines[j + 1][2] if j + 1 < len(lines) else ""
                    if len(rest) > 2 or len(re.findall(r"\b[A-Za-z][a-z]{2,}\b", nxt)) < 3 or re.match(r"\s*\d", nxt):
                        continue
                score = (4 if has_num else 2) + page_bonus + (1 if pages and p in pages else 0)
                if score < 4:
                    continue
                box = _lbox(idx, p, ln)
                if box is None:
                    continue
                # açıklama alt satırlara taşabilir: sonraki satır yeni bir pin satırı değilse eklenir
                bottom = box[1]
                for q in range(j + 1, min(j + 4, len(lines))):
                    t = lines[q][2]
                    qb = _lbox(idx, p, lines[q])
                    if qb is None or bottom - qb[3] > 6 or re.match(r"\s*\d{1,3}\b", t) or \
                            _pin_key(t.split()[0]) in {k for _n, k, _a in want}:
                        break
                    if (qb[2] <= w2 * 0.56) != (box[2] <= w2 * 0.56) or \
                            (qb[0] >= w2 * 0.44) != (box[0] >= w2 * 0.44):
                        break                                # öbür sütunun satırı (iki sütunlu sayfa)
                    bottom = qb[1]
                rows.append((score, (box[0], bottom, box[2], box[3]), ln[2], num))
                break
        if rows:
            best: dict[str, int] = {}
            for r_ in rows:
                best[r_[3]] = max(best.get(r_[3], 0), r_[0])
            by_page.append((sum(best.values()) + len(best) * 2, p, rows))
    by_page.sort(key=lambda x: (-x[0], x[1]))
    out = []
    for score, p, rows in by_page[:limit]:
        lines = _page_lines(idx, p)
        w, h = idx.page_size(p)
        top_row = max(r[1][3] for r in rows)
        low = min(r[1][1] for r in rows)
        x0, x1 = _column(idx, p, min(r[1][0] for r in rows), max(r[1][2] for r in rows), low, top_row + 300)
        if top_row - low > 520:                       # satırlar çok dağınıksa en iyi satırın çevresi
            best = max(rows, key=lambda r: r[0])
            rows = [r for r in rows if abs(r[1][3] - best[1][3]) <= 260]
            top_row = max(r[1][3] for r in rows)
            low = min(r[1][1] for r in rows)
        header = None
        for ln in lines:
            hb = _lbox(idx, p, ln)
            if hb is None or hb[1] < top_row or hb[1] - top_row > 420:
                continue
            if len({m.group(1).lower()[:4] for m in _PIN_HEAD.finditer(ln[2])}) >= 2 and len(ln[2].split()) <= 8:
                if header is None or hb[1] < header[1]:
                    header = hb
        # her satır kendi sütununda vurgulanır (kullanıcı bildirimi, 2026-12-21: iki sütunlu sayfada soldaki ve
        # sağdaki satırların vurgusu bütün sayfa genişliğinde çiziliyordu)
        marks = []
        for r in rows:
            c0, c1 = _column(idx, p, r[1][0], r[1][2], r[1][1], r[1][3])
            marks.append(Hit(p, [(max(c0, x0), r[1][1] - 1, min(c1, x1), r[1][3] + 1)]))
        top = top_row + 16
        if header is not None:
            c0, c1 = _column(idx, p, header[0], header[2], header[1], header[3])
            marks.append(Hit(p, [(max(c0, x0), header[1] - 1, min(c1, x1), header[3] + 1)]))
            top = header[3] + 6 if header[3] - top_row <= 260 else top
        region = (max(x0 - 4, 0), max(low - 10, 0), min(x1 + 4, w), min(top + 10, h))
        text = " | ".join(" ".join(r[2].split())[:120] for r in rows)
        out.append((score, p, region, marks, text))
    return out


def limit_rows(idx: PdfIndex, terms: list[tuple[str, int]], prefer: str | None = None,
               pages: set[int] | None = None, limit: int = 1):
    """Sınır tablolarında (Absolute Maximum Ratings, Recommended Operating Conditions, Electrical
    Characteristics) bulguyla ilgili satır: [(puan, sayfa, bölge, vurgular, bölüm başlığı, satır metni, bölüm)].
    Satır sayı içermeli; kesit tablonun başlık satırından (Min/Max/Typ/Parameter…) satıra kadar alınır. Bölüm
    sonraki sayfaya taşabilir (o sayfanın ilk bölüm başlığına kadar)."""
    if not terms:
        return []
    labels = {"abs": "Absolute Maximum Ratings", "rec": "Recommended Operating Conditions",
              "elec": "Electrical Characteristics"}
    heads_by_page = {}
    for p in range(len(idx)):
        lines = _page_lines(idx, p)
        heads = []
        for i, ln in enumerate(lines):
            for kind, rx in _LIMIT_SECTIONS:
                if _section_heading(ln[2], rx):
                    box = _lbox(idx, p, ln)
                    if box is not None:
                        heads.append((i, kind, ln, box))
                    break
        heads_by_page[p] = heads
    spans = []          # (sayfa, ilk satır, son satır, tür, başlık metni, başlık kutusu ya da None)
    for p, heads in heads_by_page.items():
        lines = _page_lines(idx, p)
        for k, (i, kind, ln, box) in enumerate(heads):
            end = heads[k + 1][0] if k + 1 < len(heads) else len(lines)
            spans.append((p, i + 1, end, kind, ln[2], box))
            if k + 1 == len(heads) and p + 1 < len(idx):
                nxt = heads_by_page.get(p + 1) or []
                spans.append((p + 1, 0, nxt[0][0] if nxt else len(_page_lines(idx, p + 1)), kind, ln[2], None))
    cands = []
    for p, first, end, kind, title, hbox in spans:
        lines = _page_lines(idx, p)
        w, h = idx.page_size(p)
        for j in range(first, min(end, first + 160)):
            ln = lines[j]
            box = _lbox(idx, p, ln)
            if box is None or (hbox is not None and box[3] > hbox[1] + 2):
                continue
            if len({m.group(1).lower()[:3] for m in _TABLE_HEAD.finditer(ln[2])}) >= 2:
                continue                                    # tablonun başlık satırı
            ref_l = hbox[0] if hbox else box[0]
            ref_t = hbox[3] if hbox else min(box[3] + 200, h)
            x0, x1 = _column(idx, p, ref_l, max(hbox[2] if hbox else 0, box[2]), box[1], ref_t)
            strip = (x0, box[1] - 1, x1, box[3] + 1)
            row = _text_in(idx, p, strip)
            nums = re.findall(r"[-+±–−]?\d+(?:[.,]\d+)?", row)
            if not nums or _CAPTION.match(ln[2]) or re.search(r"(?i)unless\s+otherwise|^\s*(\(|note|at\s+t)", ln[2]) or re.match(r"(?i)\s*(figure|fig\.|table)\s*\d", ln[2]) or \
                    re.search(r"\bD\d{3}\b", row) or (len(nums) < 2 and not re.search(r"\d\s*[mµunkM]?(V|A|W|Hz|°C|Ω)\b", row)):
                continue                                    # şekil/tablo başlığı, pin tablosu satırı
            if len(re.findall(r"\b[a-z]{3,}\b", ln[2])) >= 7:
                continue                                    # not/açıklama paragrafı
            # parametre adı tablonun sol kısmındadır (koşullar sütunundaki "VIN = 0 V" sayılmaz)
            xa, xb = x0 + (x1 - x0) * 0.25, x0 + (x1 - x0) * 0.45
            name = _text_in(idx, p, (x0, strip[1], xa, strip[3]))
            below = _text_in(idx, p, (x0, strip[1] - 11, xa, strip[1] - 1))
            if below.strip() and not re.search(r"\d", below):
                name += " " + below                         # çok satırlı hücre ("HIGH-level / input voltage")
            score = _row_score(name, terms) + _row_score(_text_in(idx, p, (xa, strip[1], xb, strip[3])), terms) // 2
            if re.search(r"(?i)rejection|regulation|ripple|noise|drift|coefficient|hysteresis", name):
                score -= 3                                  # "Supply voltage rejection" sınır değil
            if score < 2:
                continue
            score += 2 if kind == prefer else 0
            score += 1 if pages and p in pages else 0
            if score < 4:
                continue
            header = None
            for q in range(j - 1, max(first - 2, -1), -1):
                hb = _lbox(idx, p, lines[q])
                if hb is None or hb[1] < box[3]:
                    continue
                if len({m.group(1).lower()[:3] for m in _TABLE_HEAD.finditer(lines[q][2])}) >= 2:
                    header = hb
                    break
            marks = [Hit(p, [strip])]
            top = header[3] if header else (hbox[3] if hbox else box[3] + 40)
            if top - box[3] > 300:
                top = box[3] + 40
            elif header:
                marks.append(Hit(p, [(x0, header[1] - 1, x1, header[3] + 1)]))
                if hbox is not None and 0 <= hbox[1] - header[3] <= 70:
                    top = hbox[3] - 12                      # bölüm başlığı da görünsün
            region = (max(x0 - 4, 0), max(box[1] - 14, 0), min(x1 + 4, w), min(top + 16, h))
            cands.append((score, p, region, marks, title, " ".join(row.split())[:160], labels[kind]))
    cands.sort(key=lambda c: (-c[0], c[1]))
    out = []
    for c in cands:
        if any(o[1] == c[1] and abs(o[2][1] - c[2][1]) < 30 for o in out):
            continue
        out.append(c)
        if len(out) >= limit:
            break
    return out


def limit_preference(text: str) -> str | None:
    f = fold(text or "")
    if re.search(r"mutlak|absolute|hasar|stress|asiyor|asar\b|asil", f):
        return "abs"
    if re.search(r"calisma|aralig|onerilen|recommended|operating", f):
        return "rec"
    if re.search(r"\bvih\b|\bvil\b|\bvoh\b|\bvol\b|esik|threshold|karakteristik|typ", f):
        return "elec"
    return None


_VALUE_TABLE = re.compile(
    r"(?i)^\s*(?:table|tablo)\s*\d+(?:[-.]\d+)?[.:—–-]?\s+(.{3,140})$")
_VALUE_TABLE_TOPIC = re.compile(
    r"(?i)(resistor|component|capacitor|inductor|divider)s?\s+(values?|selection|settings?|choices?)|values?\s+for|"
    r"for\s+(common|standard|various|typical|selected)|(output\s+voltage|gain|frequency|current\s+limit)\s+"
    r"(settings?|selection|programming|vs\.?\s+r)|(current|voltage|gain|frequency|threshold|limit)\s+"
    r"(settings?|selection|programming)|adjustment\s+range|trim|(selection|setting|design)\s+(guide|table)|"
    r"programming|"
    r"recommended\s+(component|resistor|capacitor|inductor|values?)")
_VALUE_HEADING = re.compile(
    r"(?i)^(?:\d+(?:\.\d+)*\.?\s+)?((standard|recommended|typical|common)\s+)?(resistor|component|capacitor|"
    r"inductor|gain|output\s+voltage|frequency)\s+(values?|selection|settings?)(\s+table)?\s*$")


def _table_region(idx: PdfIndex, p: int, i: int, box):
    """Tablo başlığının (``i``. satır, kutusu ``box``) altındaki tablo: (bölge, metin, sayılı satır sayısı)."""
    lines = _page_lines(idx, p)
    w, h = idx.page_size(p)
    x0, x1 = _column(idx, p, box[0], box[2], max(box[1] - 40, 0), box[3])
    bottom, last = max(box[1] - 260, 36.0), box[1]
    for q in range(i + 1, min(len(lines), i + 80)):      # sonraki tablo/şekil başlığı, bölüm, düz yazı, boşluk
        nb = _lbox(idx, p, lines[q])
        if nb is None or nb[3] > box[1] or nb[2] < x0 or nb[0] > x1:
            continue
        t2 = lines[q][2]
        if nb[3] < last - 40:
            bottom = max(bottom, last - 4)
            break
        if nb[1] < box[1] - 20 and (_VALUE_TABLE.match(t2) or _CAPTION.match(t2) or
                                    len(re.findall(r"[A-Za-z]{3,}", t2)) >= 8):
            bottom = max(bottom, nb[3] + 2)
            break
        last = min(last, nb[1])
    region = (max(x0 - 4, 0), bottom, min(x1 + 4, w), min(box[3] + 6, h))
    body = _text_in(idx, p, (region[0], region[1], region[2], box[1] - 1))
    return region, body, len([x for x in body.splitlines() if re.search(r"\d", x)])


def value_tables(idx: PdfIndex, keys: set[str], pages: set[int] | None = None, limit: int = 1):
    """Hesap bulgusu için datasheet'in hazır değer tablosu ("Table 3. Resistor Values for Common Output
    Voltages"): [(puan, sayfa, bölge, başlık kutusu, başlık)]. Tablo başlığın altında aranır."""
    cands = []
    for p in range(len(idx)):
        lines = _page_lines(idx, p)
        for i, ln in enumerate(lines):
            s = ln[2]
            m = _VALUE_TABLE.match(s)
            if m:
                title = m.group(1)
                if _is_toc(s) or not _VALUE_TABLE_TOPIC.search(title):
                    continue
            elif not _VALUE_HEADING.match(s):
                continue
            box = _lbox(idx, p, ln)
            if box is None:
                continue
            region, body, numeric = _table_region(idx, p, i, box)
            if numeric < 3:
                continue
            score = 3 + _eq_score_keys(s + " " + body, keys)
            if re.search(r"(?i)\bR\s?\d\b|resistor", s + " " + body):
                score += 2
            if pages and p in pages:
                score += 1
            cands.append((score, p, region, box, s))
    cands.sort(key=lambda c: (-c[0], c[1]))
    return [c for c in cands if c[0] >= 5][:limit]


_APP_TOPICS = (
    ("capacitor", r"kondansat|kapasit|dekuplaj|decoupl|bypass|capacitor|\bcap\b|\bmlcc\b",
     r"(input|output|external|bypass|decoupling|bulk|load|filter|bootstrap|compensation|timing|soft.?start|"
     r"reference|supply)\s+capacitors?|capacitors?\s*(selection|requirements?|/\s*stability)|^capacitors?$|"
     r"bypassing|decoupling|power\s+supply\s+(bypassing|decoupling)|(no\s+)?load\s+capacitor|"
     r"capacitor\s+considerations?"),
    ("pullup", r"cekme|pull.?up|pull.?down|acik\s*drenaj|open.?drain|open.?collector",
     r"pull.?up|pull.?down|open.?drain|open.?collector"),
    ("thermal", r"isil|termal|sicaklik|guc\s*kayb|guc\s*harca|derating|sogut|junction|thermal|dissip",
     r"thermal\s+(considerations?|management|design|performance|information|characteristics|data|"
     r"resistance|impedance|protection|shutdown)|power\s+dissipation|heat\s*sink(ing)?|junction\s+temperature|"
     r"^thermal$"),
    ("inductor", r"bobin|indukt|inductor", r"inductor\s+(selection|requirements?|considerations?)|^inductors?$|"
                                         r"(output|input|power)\s+inductors?"),
    ("layout", r"yerlesim|layout|serim|iz\s*genis", r"layout"),
)


def app_topics(text: str) -> list[str]:
    f = fold(text or "")
    return [name for name, rx, _h in _APP_TOPICS if re.search(rx, f)]


def _heading_like(s: str) -> bool:
    if re.match(r"\s*[■●•▪◆►–\-*]", s):
        return False                            # madde
    t = re.sub(r"^\s*(?:\d+(?:\.\d+)*\.?\s+)?", "", s).strip()
    if not t or len(t.split()) > 6 or t[-1] in ".,;:" or _is_toc(t) or re.search(r"[=(),]|\d", t):
        return False
    words = [x for x in re.findall(r"[A-Za-z][\w-]*", t)]
    if not words or not t[0].isupper():
        return False
    small = {"and", "or", "of", "the", "for", "to", "in", "on", "with", "a", "an", "vs"}
    caps = sum(1 for x in words if x[0].isupper() or x.lower() in small)
    return caps == len(words)


def _section_region(idx: PdfIndex, p: int, i: int, box):
    """Bölüm başlığı (``i``. satır) ve altındaki paragraf: (bölge, başlığın hemen altındaki düz yazı satırı
    sayısı). Sonraki başlıkta ya da 200 pt'de durur."""
    lines = _page_lines(idx, p)
    w, h = idx.page_size(p)
    x0, x1 = _column(idx, p, box[0], box[2], max(box[1] - 120, 0), box[3])
    bottom, prose = max(box[1] - 200, 36.0), 0
    for q in range(i + 1, min(len(lines), i + 60)):
        nb = _lbox(idx, p, lines[q])
        if nb is None or nb[3] > box[1] + 1 or nb[2] < x0 or nb[0] > x1:
            continue
        if nb[1] < bottom:
            break
        t2 = lines[q][2]
        if prose and (_heading_like(t2) or _CAPTION.match(t2) or _VALUE_TABLE.match(t2)):
            bottom = nb[3] + 3
            break
        if len(re.findall(r"\b[a-z]{3,}\b", t2)) >= 4 and nb[3] >= box[1] - 45 and \
                not re.search(r"\d\s+[-–]?\d", t2) and not _CAPTION.match(t2):
            prose += 1                          # başlığın hemen altında paragraf (tablo satırı değil)
    return (max(x0 - 4, 0), bottom, min(x1 + 4, w), min(box[3] + 8, h)), prose


def _limit_region(idx: PdfIndex, p: int, box):
    """Model alıntısıyla bulunan sınır tablosu satırı: (bölge, vurgular). Satır sütun boyunca, tablo başlık
    satırı (Min/Max/Typ…) ve bölüm başlığı üstteyse kesite alınır."""
    lines = _page_lines(idx, p)
    w, h = idx.page_size(p)
    x0, x1 = _column(idx, p, box[0], box[2], box[1], min(box[3] + 300, h))
    strip = (x0, box[1] - 1, x1, box[3] + 1)
    marks = [Hit(p, [strip])]
    top = box[3] + 40
    header = None
    for ln in lines:
        hb = _lbox(idx, p, ln)
        if hb is None or hb[1] < box[3] or hb[1] - box[3] > 300 or hb[2] < x0 or hb[0] > x1:
            continue
        if len({m.group(1).lower()[:3] for m in _TABLE_HEAD.finditer(ln[2])}) >= 2 and \
                (header is None or hb[1] < header[1]):
            header = hb
    if header is not None:
        marks.append(Hit(p, [(x0, header[1] - 1, x1, header[3] + 1)]))
        top = header[3] + 16
        for ln in lines:
            hb = _lbox(idx, p, ln)
            if hb is not None and 0 <= hb[1] - header[3] <= 70 and \
                    any(_section_heading(ln[2], rx) for _k, rx in _LIMIT_SECTIONS):
                top = max(top, hb[3] + 4)
    return (max(x0 - 4, 0), max(box[1] - 14, 0), min(x1 + 4, w), min(top, h)), marks


def _line_at(idx: PdfIndex, p: int, hit: Hit) -> int | None:
    """Vurgunun düştüğü satırın sayfadaki sırası."""
    l, b, r, t = hit.bbox()
    best = None
    for i, ln in enumerate(_page_lines(idx, p)):
        bx = _lbox(idx, p, ln)
        if bx is None or bx[3] < b - 1 or bx[1] > t + 1 or bx[2] < l or bx[0] > r:
            continue
        if best is None or abs(bx[1] - b) < best[0]:
            best = (abs(bx[1] - b), i, bx)
    return None if best is None else best[1]


def app_sections(idx: PdfIndex, topics: list[str], keys: set[str], pages: set[int] | None = None, limit: int = 1):
    """Uygulama bilgisi alt bölümü ("Output Capacitor", "Thermal Considerations", "Pull-Up Resistor"):
    [(puan, sayfa, bölge, başlık kutusu, başlık)]. Başlık ve altındaki paragraf (sonraki başlığa ya da 200 pt'ye
    kadar) alınır."""
    rx = [re.compile(r"(?i)" + h) for name, _r, h in _APP_TOPICS if name in topics]
    if not rx:
        return []
    cands = []
    for p in range(len(idx)):
        lines = _page_lines(idx, p)
        for i, ln in enumerate(lines):
            s = ln[2]
            t = re.sub(r"^\s*(?:\d+(?:\.\d+)*\.?\s+)?", "", s).strip()
            if not _heading_like(s) or not any(r.search(t) for r in rx) or _CAPTION.match(s) or \
                    _VALUE_TABLE.match(s):
                continue
            box = _lbox(idx, p, ln)
            if box is None:
                continue
            region, prose = _section_region(idx, p, i, box)
            if prose < 1:
                continue                        # başlık değil (tablo satırı, şekil etiketi)
            body = _text_in(idx, p, region)
            score = 3 + _eq_score_keys(body, keys) + sum(2 for r in rx if r.search(s))
            if re.search(r"(?i)selection|consideration|recommend|requirement|application|guideline", s):
                score += 1
            if pages and p in pages:
                score += 1
            cands.append((score, p, region, box, s))
    cands.sort(key=lambda c: (-c[0], c[1]))
    out = []
    for c in cands:
        if not any(o[1] == c[1] and abs(o[3][1] - c[3][1]) < 40 for o in out):
            out.append(c)
        if len(out) >= limit:
            break
    return out


@dataclass
class Snippet:
    file: str
    page: int                     # 1 tabanlı
    png: bytes
    quote: str = ""
    method: str = "code"          # code | model | figure
    other_pages: list[int] = field(default_factory=list)
    width_pt: float = 0.0         # kesitin PDF genişliği (0: sayfa genişliği)
    quote_tr: str = ""            # alıntının Türkçesi (model çevirisi; kullanıcı isteği, 2026-12-16)
    context: str = ""             # kesitteki PDF metni (model ilgi kontrolü için; rapora yazılmaz)
    why: str = ""                 # modelin bu kesiti neden seçtiği (Türkçe)
    selected: bool = False        # model bulguyu okuyup seçti, kod doğruladı (ilgi kontrolüne yeniden girmez)


@dataclass
class PartDatasheet:
    refdes: str
    mpn: str
    json_lines: list[str] = field(default_factory=list)
    snippets: list[Snippet] = field(default_factory=list)
    note: str = ""                # bulunamadıysa nedeni
    pin_rows: list[Snippet] = field(default_factory=list)    # pin açıklama tablosu satırları
    figures: list[Snippet] = field(default_factory=list)     # bağlantı/uygulama şeması
    figure_note: str = ""
    equations: list[Snippet] = field(default_factory=list)   # hesap denklemi
    equation_note: str = ""
    limits: list[Snippet] = field(default_factory=list)      # sınır tablosu satırı
    limit_note: str = ""
    tables: list[Snippet] = field(default_factory=list)      # hazır değer tablosu
    table_note: str = ""
    app_notes: list[Snippet] = field(default_factory=list)   # uygulama bilgisi alt bölümü
    app_note: str = ""
    # Aynı parça numaralı diğer parçalar (kullanıcı bildirimi, 2026-12-17: U2 ve U3 aynı entegre, aynı bağlantı
    # şeması iki kez basılıyordu): kanıtlar bir kez, başlıkta bütün refdes'ler.
    also: list[str] = field(default_factory=list)


@dataclass
class Evidence:
    refs: list[str]
    netlist: list[str] = field(default_factory=list)
    datasheets: list[PartDatasheet] = field(default_factory=list)
    schematic: list[Snippet] = field(default_factory=list)
    schematic_note: str = ""


@dataclass
class ReportItem:
    kind: str                     # question | issue
    title: str
    status: str = ""
    status_key: str = ""
    lines: list[tuple[str, str]] = field(default_factory=list)      # (etiket, metin)
    findings: list[tuple[str, Evidence | None]] = field(default_factory=list)
    group: str = ""               # uyumsuzlukta tür grubu, soruda kritiklik sınıfı
    anchor: str = ""              # içindekiler bağlantısının hedefi
    short: str = ""               # içindekiler satırı (tek satır açıklama)
    impacts: dict[int, str] = field(default_factory=dict)     # bulgu sırası (0'dan) → kartın işlevine etkisi
    ref_anchor: str = ""          # checklist maddesinde: kanıtlı ayrıntının (fonksiyonu etkileyen bölüm) bağlantısı
    # checklist maddesinde: bulguların sıra numaraları (1'den) ve "Fonksiyonu etkileyen bulgular"da zaten yazıldığı
    # için tekrar yazılmayan bulguların numaraları (kullanıcı isteği, 2026-12-28)
    finding_nos: list[int] = field(default_factory=list)
    shown_above: list[int] = field(default_factory=list)
    ref_id: str = ""              # soru/uyumsuzluk kimliği (Q05, M012, D003); geri bildirim bağlantısında
    # Geri bildirim isteğindeki madde bilgisi (kullanıcı isteği, 2026-12-24): soru/uyumsuzluk metni, sonuç, kısa cevap
    feedback: dict = field(default_factory=dict)


@dataclass
class ReportData:
    title: str
    meta: list[str]
    questions: list[ReportItem]
    issues: list[ReportItem]
    notes: list[str] = field(default_factory=list)
    model_calls: int = 0
    board_name: str = ""
    summary: dict = field(default_factory=dict)       # bütün sonucun sayımları (özet kutuları)
    impacts: list[dict] = field(default_factory=list)  # kartın işlevini etkileyen bulgular (blok adıyla, bağlantıyla)
    lang: str = "tr"                                   # rapor dili (kullanıcı isteği, 2026-12-22; ``lang``)
    checklist: list[ReportItem] = field(default_factory=list)   # bütün soruların cevapları, gruplu (2026-12-22)
    # Geri bildirim (kullanıcı isteği, 2026-12-22): her bulguda "Doğru / Yanlış alarm" bağlantısı; tıklanınca
    # şirket içi sunucuya (ayardaki adres) kimliklerle bir istek gider. Adres boşsa bağlantı yok.
    feedback_url: str = ""
    feedback_params: dict = field(default_factory=dict)    # her bağlantıda: kart, netlist özeti, rapor, kullanıcı…


class _Locator:
    def __init__(self, view: dr.BoardView, ds_folder: PdfFolder, schematic: Path | None, client=None,
                 cancelled=None) -> None:
        self.view = view
        self.ds_folder = ds_folder
        self.schematic_path = schematic
        self.client = client
        self.cancelled = cancelled or (lambda: False)
        self._pdfs: dict[Path, PdfIndex | None] = {}
        self._sch: PdfIndex | None | bool = False
        self.notes: list[str] = []
        self.model_calls = 0
        self._sch_cache: dict[str, list[Hit]] = {}
        self._sch_neigh: dict[str, list[str]] = {}
        self._fig_cache: dict[Path, list] = {}
        self._fig_png: dict[tuple, tuple[bytes, float]] = {}
        self._outline: dict[Path, list] = {}
        self.evidence_calls = 0

    # --- pdf açma -------------------------------------------------------------------------------------------
    def _open(self, path: Path) -> PdfIndex | None:
        if path not in self._pdfs:
            try:
                self._pdfs[path] = PdfIndex(path)
            except Exception as exc:  # noqa: BLE001
                self.notes.append(T(f"{path.name} açılamadı: {exc}", f"{path.name} could not be opened: {exc}"))
                self._pdfs[path] = None
        return self._pdfs[path]

    def schematic(self) -> PdfIndex | None:
        if self._sch is False:
            self._sch = self._open(self.schematic_path) if self.schematic_path else None
        return self._sch

    def close(self) -> None:
        for idx in self._pdfs.values():
            if idx is not None:
                idx.close()

    # --- netlist --------------------------------------------------------------------------------------------
    def netlist_lines(self, text: str, refs: list[str]) -> list[str]:
        v = self.view
        lines: list[str] = []
        seen: set[tuple[str, str]] = set()
        for m in re.finditer(r"([A-Za-z][A-Za-z0-9_]*)\.([A-Za-z0-9+\-_]+)", text or ""):
            r, p = m.group(1), m.group(2)
            if r in v.refdes and v.pin(r, p) and (r, p) not in seen:
                seen.add((r, p))
                lines += v.pins_brief(r, {p})
        refset = set(refs)
        # Pin datasheet adıyla yazıldıysa ("RT_CLK, COMP boşta") o pinler gösterilir (kullanıcı bildirimi,
        # 2026-12-16: tanınmayınca parçalar arası ortak SPI net'leri gösteriliyordu).
        named = {r: named_pins(v, r, text) for r in refs}
        limit = MAX_NETLIST_LINES + (14 if any(named.values()) else 0)
        for r in refs:
            if len(lines) >= limit:
                break
            c = v.comps.get(r) or {}
            what = ", ".join(str(x) for x in (c.get("type"), v.value_short(r) if v.cat(r) == "passive" else c.get("mpn"))
                             if x)
            head = f"{r}" + (f" ({what})" if what else "") + (f" [{c.get('block_id')}]" if c.get("block_id") else "")
            if r not in v.pop:
                head += T(" [DNP, dizili değil]", " [DNP, not populated]")
            pins = v.pins_of(r)
            if named.get(r):
                show = set(named[r]) | {p for (x, p) in seen if x == r}
            elif len(pins) <= 3:
                show = {p for p, _n in pins}
            else:
                show = {p for p, n in pins if n and not v.is_rail(n)
                        and any(x in refset for x, _q in v.all_members.get(n, []) if x != r)}
                show |= {p for (x, p) in seen if x == r}
            body = [s for s in v.pins_brief(r, show) if s not in lines]
            lines.append(head + (":" if body else ""))
            lines += ["  " + s for s in body[:12 if named.get(r) else 6]]
        return lines[:limit]

    # --- datasheet ------------------------------------------------------------------------------------------
    def datasheet(self, r: str, ctx: str, connection: bool = False, calculation: bool = False,
                  limit: bool = False, topics: list[str] | None = None,
                  figure_only: bool = False, others: list[str] | tuple = ()) -> PartDatasheet | None:
        """Datasheet kanıtı: JSON alanları (kod) ve PDF kesitleri (model bulguyu okuyup seçer, kod doğrular;
        ``datasheet_evidence``). ``connection``/``calculation``/``limit``/``topics`` artık kullanılmaz (model
        bulgunun türüne göre tablo satırı, cümle, şekil, denklem ya da pin satırı seçer). ``figure_only``: boşta pin
        bulgusu; JSON alanları gösterilmez."""
        raw, ds = component_datasheet(self.view, r)
        if raw is None:
            return None
        c = self.view.comps.get(r) or {}
        mpn = str(c.get("mpn") or (ds.mpn if ds is not None else "") or "")
        out = PartDatasheet(r, mpn)
        ctx_tok = tokens(ctx)
        pins_hint = {m.group(1) for m in re.finditer(rf"\b{re.escape(r)}\.([A-Za-z0-9+\-_]+)", ctx)}
        pins_hint |= {m.group(1) for m in re.finditer(r"\bpin(?:i|in|e|de)?\s*(\d+)\b", fold(ctx))}
        if not pins_hint:  # metindeki pin adları ("GND") yalnız pin numarası yoksa
            pins_hint = set(named_pins(self.view, r, ctx))
        desc_pins = sorted(pins_hint) + [p for p in finding_pins(self.view, r, ctx, others) if p not in pins_hint]
        leaves = _leaves(raw)
        scored = []
        for leaf in leaves:
            # alan yolundaki bölüm/sıra numaraları ("1. TEMEL BİLGİLER", "[3]") bulgudaki "pin 1" ile eşleşmesin
            path_tok = {t for t in tokens(leaf.path) if not t[0].isdigit()}
            s = _score(path_tok | tokens(leaf.value), ctx_tok)
            if leaf.pin and leaf.pin in pins_hint:
                s += 3
            scored.append((s, leaf))
        scored.sort(key=lambda x: -x[0])
        relevant = [(s, leaf) for s, leaf in scored if s > 0]
        out.json_lines = [] if figure_only else [
            f"{leaf.path}: {_short(leaf.value, 300)}" for _s, leaf in relevant
            if len(leaf.value) >= 6 and fold(leaf.value) != fold(mpn)][:MAX_JSON_LINES]
        if self.client is None:
            # Model yoksa datasheet PDF'inden kesit eklenmez (kullanıcı kararı, 2026-12-18): kesiti bulguyu okuyan
            # model seçer, kod yalnız doğrular.
            out.note = T("Model seçilmedi: datasheet PDF'inden kesit eklenmedi.",
                         "No model selected: no excerpts from the datasheet PDF were added.")
            return out
        path = self.ds_folder.for_part(ds.file_stem if ds is not None else None, mpn)
        if self.ds_folder.folder is None:
            out.note = T("Datasheet PDF klasörü seçilmedi.", "No datasheet PDF folder selected.")
            return out
        if path is None:
            stem = ds.file_stem if ds is not None else mpn
            out.note = T(f"Datasheet PDF'i bulunamadı ({stem}.pdf klasörde yok).",
                         f"Datasheet PDF not found ({stem}.pdf is not in the folder).")
            return out
        idx = self._open(path)
        if idx is None:
            out.note = T(f"{path.name} açılamadı.", f"{path.name} could not be opened.")
            return out
        if self.cancelled():
            return out
        from . import datasheet_evidence as de
        if path not in self._outline:
            self._outline[path] = de.pdf_outline(idx)
        res = de.find_evidence(idx, self.client, ctx, self.view, r, mpn, self._outline[path], self.cancelled,
                               focus_pins=desc_pins)
        self.model_calls += res.calls
        self.evidence_calls += res.calls
        self.notes += res.notes
        target = {"pin_row": (out.pin_rows, "pin_table"), "table_row": (out.limits, "row"),
                  "note": (out.limits, "note"), "sentence": (out.snippets, "model"),
                  "figure": (out.figures, "figure"), "equation": (out.equations, "equation")}
        for f in res.items:
            lst, method = target.get(f.kind, (out.snippets, "model"))
            lst.append(Snippet(idx.path.name, f.page + 1, f.png, f.quote, method, width_pt=f.width_pt,
                               why=f.why, selected=True))
        if not res.items:
            why = (res.error and T(f"model cevabı alınamadı ({res.error})", f"no model answer ({res.error})")
                   or res.none_reason or T("kanıt seçilmedi", "no evidence selected"))
            out.note = T(f"Datasheet PDF'inde ({path.name}) bulguyu destekleyen yer bulunamadı: {why}.",
                         f"No place supporting the finding was found in the datasheet PDF ({path.name}): {why}.")
        return out

    def schematic_hits(self, r: str) -> list[Hit]:
        idx = self.schematic()
        if idx is None:
            return []
        if r not in self._sch_cache:
            self._sch_cache[r] = idx.find_word(r)
        return self._sch_cache[r]

    def schematic_neighbors(self, r: str) -> list[str]:
        """Şematikte ``r``'nin yanında görülmesi beklenen adlar: netlist'te aynı (ray dışı) net'teki parçalar, raylarda
        en az iki net paylaşan parçalar (dekuplaj) ve ray dışı net'lerin anlamlı adları (otomatik "N$12" hariç)."""
        if r in self._sch_neigh:
            return self._sch_neigh[r]
        v = self.view
        nets = [p.get("net") for p in (v.comps.get(r, {}).get("pins") or []) if p.get("net")]
        sig = [n for n in nets if n not in v.rails]
        out: list[str] = []
        for n in sig:
            for o, _pin in v.all_members.get(n, []):
                if o != r and o not in out:
                    out.append(o)
        shared: dict[str, int] = defaultdict(int)          # raylarda: en az iki net paylaşan (dekuplaj kondansatörü)
        for n in set(nets) - set(sig):
            for o in {o for o, _pin in v.all_members.get(n, []) if o != r}:
                shared[o] += 1
        out += sorted((o for o, k in shared.items() if k >= 2 and o not in out), key=natural_key)
        for n in sig:
            name = str(n).rsplit("/", 1)[-1]
            if len(name) >= 3 and not re.match(r"(?i)^(n\$|net\d|unnamed|\$)", name) and name not in out:
                out.append(name)
        self._sch_neigh[r] = out[:MAX_SCH_NEIGH]
        return self._sch_neigh[r]

    def _neighbor_count(self, hit: Hit, neigh: list[str]) -> int:
        l, b, rr, t = hit.bbox()
        cx, cy = (l + rr) / 2, (b + t) / 2
        n = 0
        for o in neigh:
            for x in self.schematic_hits(o):
                if x.page != hit.page:
                    continue
                ol, ob, orr, ot = x.bbox()
                if abs((ol + orr) / 2 - cx) <= SCH_NEIGH_PAD and abs((ob + ot) / 2 - cy) <= SCH_NEIGH_PAD:
                    n += 1
                    break
        return n

    def verified_schematic_hits(self, r: str) -> tuple[list[Hit], dict[int, int], bool]:
        """Şematikte ``r`` yazan yerlerden yalnız yakınında netlist komşusu (bağlı parça ya da net adı) olanlar;
        başka bir yerde düz yazıyla geçen "U2104" gösterilmez. Komşusu hiç bilinmeyen parçada süzme yapılmaz."""
        hits = self.schematic_hits(r)[:50]
        neigh = self.schematic_neighbors(r)
        if not hits or not neigh:
            return hits, {}, False
        counts = {i: self._neighbor_count(h, neigh) for i, h in enumerate(hits)}
        good = [h for i, h in enumerate(hits) if counts[i] > 0]
        return good, {id(h): counts[i] for i, h in enumerate(hits)}, True

    def schematic_snippets(self, refs: list[str]) -> tuple[list[Snippet], str]:
        idx = self.schematic()
        if self.schematic_path is None:
            return [], T("Şematik PDF seçilmedi.", "No schematic PDF selected.")
        if idx is None:
            return [], T("Şematik PDF açılamadı.", "The schematic PDF could not be opened.")
        order = sorted(refs, key=lambda r: (self.view.cat(r) == "passive", refs.index(r)))
        out: list[Snippet] = []
        missing, rejected = [], []
        all_hits: dict[str, list[Hit]] = {}
        counts: dict[int, int] = {}
        for r in refs:
            raw = self.schematic_hits(r)
            good, cnt, _checked = self.verified_schematic_hits(r)
            counts.update(cnt)
            all_hits[r] = good
            if not raw:
                missing.append(r)
            elif not good:
                rejected.append(r)
        covered: set[str] = set()
        for r in order:
            hits = all_hits[r]
            if not hits or r in covered or len(out) >= MAX_REFS_SCH:
                continue
            hit = max(hits[:20], key=lambda x: (self._near(x, all_hits, r), counts.get(id(x), 0), -x.page))
            region = self._sch_region(hit)
            marks = [hit]
            for other, oh in all_hits.items():
                for x in oh:
                    if x.page == hit.page:
                        ol, ob, orr, ot = x.bbox()
                        if ol >= region[0] and orr <= region[2] and ob >= region[1] and ot <= region[3]:
                            marks.append(x)
                            covered.add(other)
            covered.add(r)
            png = idx.crop_png(hit.page, region, marks, SCH_SCALE)
            pages = sorted({x.page + 1 for x in hits if x.page != hit.page})
            out.append(Snippet(idx.path.name, hit.page + 1, png, r, "code", pages))
        notes = []
        if missing:
            notes.append(T(f"Şematikte bulunamadı: {', '.join(missing)}.",
                           f"Not found on the schematic: {', '.join(missing)}."))
        if rejected:
            notes.append(T(f"Şematikte {', '.join(rejected)} yazıyor ama yanında netlist'teki bağlı parçaları ya da "
                           "net'leri yok (sembol değil, metin olabilir); gösterilmedi.",
                           f"{', '.join(rejected)} appears on the schematic but without its connected parts or nets "
                           "from the netlist nearby (may be text, not a symbol); not shown."))
        return out, " ".join(notes)

    @staticmethod
    def _sch_region(hit: Hit) -> tuple[float, float, float, float]:
        l, b, r, t = hit.bbox()
        return (l - SCH_PAD * 1.6, b - SCH_PAD, r + SCH_PAD * 1.6, t + SCH_PAD)

    def _near(self, hit: Hit, all_hits: dict[str, list[Hit]], skip: str) -> int:
        region = self._sch_region(hit)
        n = 0
        for other, oh in all_hits.items():
            if other != skip and any(x.page == hit.page and region[0] <= x.bbox()[0] and x.bbox()[2] <= region[2]
                                     and region[1] <= x.bbox()[1] and x.bbox()[3] <= region[3] for x in oh):
                n += 1
        return n

    # --- kanıt ----------------------------------------------------------------------------------------------
    def evidence(self, text: str, refs: list[str], extra_ctx: str = "", connection: bool | None = None,
                 calculation: bool | None = None, limit: bool | None = None,
                 topics: list[str] | None = None, unconnected: bool | None = None) -> Evidence:
        v = self.view
        found = [r for r in refs if r in v.refdes]
        for r in sorted(dr._mentioned(v, text), key=lambda x: (text.find(x), natural_key(x))):
            if r not in found:
                found.append(r)
        found = found[:6]
        ev = Evidence(found)
        ev.netlist = self.netlist_lines(text, found)
        ctx = (text + " " + extra_ctx).strip()
        conn = is_connection_finding(text) if connection is None else connection
        calc = is_calculation_finding(text) if calculation is None else calculation
        lim = is_limit_finding(text) if limit is None else limit
        tops = app_topics(text) if topics is None else topics
        loose = is_unconnected_finding(text) if unconnected is None else unconnected
        seen_ds: dict[str, PartDatasheet] = {}
        for r in [x for x in found if v.cat(x) not in ("passive", "test_point")][:MAX_REFS_DS]:
            if self.cancelled():
                break
            key = _datasheet_key(v, r)
            if key is not None and key in seen_ds:
                seen_ds[key].also.append(r)
                continue
            part = self.datasheet(r, ctx, conn, calc, lim, tops, figure_only=loose, others=found)
            if part is not None:
                ev.datasheets.append(part)
                if key is not None:
                    seen_ds[key] = part
        if not self.cancelled():
            ev.schematic, ev.schematic_note = self.schematic_snippets(found)
        return ev


TRANSLATE_BATCH = 30
MAX_TRANSLATE_CALLS = 20
SYSTEM_TRANSLATE = """You translate short English excerpts from electronic component datasheets into Turkish for a \
board test engineer. Keep part numbers, pin names, signal names, symbols, numbers and units exactly as written \
(e.g. VDD, RT_CLK, 4.7 µF, Figure 10). Translate faithfully; do not add or explain anything. Answer ONLY with JSON: \
{"translations": [{"id": 1, "tr": "Türkçe metin"}]} with one entry for every given id."""


def _translatable(s: Snippet) -> str:
    """Çevrilecek metin: rapordaki alıntı/başlık (denklem çevrilmez)."""
    if not s.quote or s.method == "equation":
        return ""
    return _short(s.quote, 400)


def translate_quotes(snippets: list[Snippet], client, cancelled=None) -> tuple[int, list[str]]:
    """Datasheet kesitlerinin altındaki İngilizce alıntıları modelle Türkçeye çevirir (kullanıcı isteği,
    2026-12-16). Aynı metin bir kez çevrilir; cevap gelmezse alıntı yalnız İngilizce kalır. (çağrı, notlar)."""
    from .llm.client import JSONParseError, parse_json_response
    texts: dict[str, list[Snippet]] = {}
    for s in snippets:
        t = _translatable(s)
        if t and re.search(r"[A-Za-z]{3,}", t):
            texts.setdefault(t, []).append(s)
    if client is None or not texts:
        return 0, []
    keys = list(texts)
    calls, notes, done = 0, [], 0
    for i in range(0, len(keys), TRANSLATE_BATCH):
        if (cancelled and cancelled()) or calls >= MAX_TRANSLATE_CALLS:
            notes.append(f"{len(keys) - i} alıntı Türkçeye çevrilmedi (durduruldu ya da çağrı sınırı).")
            break
        batch = keys[i:i + TRANSLATE_BATCH]
        payload = {"excerpts": [{"id": k + 1, "en": t} for k, t in enumerate(batch)]}
        try:
            res = client.chat([{"role": "system", "content": SYSTEM_TRANSLATE},
                               {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}], json_mode=True)
            obj = parse_json_response(res.content or "")
        except (JSONParseError, Exception) as exc:      # noqa: BLE001 - çeviri raporu durdurmasın
            calls += 1
            notes.append(f"Alıntı çevirisi alınamadı: {type(exc).__name__}: {exc}")
            continue
        calls += 1
        items = obj.get("translations") if isinstance(obj, dict) else obj
        for it in items if isinstance(items, list) else []:
            if not isinstance(it, dict):
                continue
            try:
                k = int(it.get("id")) - 1
            except (TypeError, ValueError):
                continue
            tr = str(it.get("tr") or "").strip()
            if 0 <= k < len(batch) and tr:
                for s in texts[batch[k]]:
                    s.quote_tr = tr
                done += 1
    if done:
        notes.append(f"Datasheet alıntılarının Türkçesi modelle çevrildi ({done} alıntı, {calls} çağrı); "
                     "raporda yalnız Türkçesi yazılır; özgün metin vurgulu kesitte görülür.")
    return calls, notes


SYSTEM_RELEVANCE = """You check evidence for a PCB design review report. For each finding you get its text (Turkish) \
and candidate excerpts that code picked from the part's datasheet: JSON fields of the datasheet summary and regions \
of the datasheet PDF (a text quote, a figure/table/section caption, an equation or a limit-table row, with the text \
found in that region). Decide for every candidate whether it really supports or explains THIS finding (same pin, \
signal, parameter, circuit or requirement the finding is about). Generic or merely similar-word text (another pin, \
another parameter, ordering info, unrelated table) is NOT relevant. A typical application / connection diagram is \
relevant for a finding about how the part's pins are connected. Answer ONLY with JSON: \
{"checks": [{"id": "3.2", "relevant": true, "reason": "kısa Türkçe gerekçe"}]} with one entry per candidate id. \
Keep each reason under 12 words."""

_KIND_TR = {"json": "datasheet JSON alanı", "code": "PDF metin alıntısı", "model": "PDF metin alıntısı",
            "figure": "şekil (bağlantı/uygulama şeması)", "equation": "hesap denklemi", "table": "değer tablosu",
            "limit": "sınır tablosu satırı", "section": "uygulama notu bölümü",
            "pin_table": "pin açıklama tablosu satırı"}
_PART_LISTS = (("pin_rows", "note", "pin açıklaması"), ("snippets", "note", "yeri"), ("figures", "figure_note", "bağlantı/uygulama şeması"),
               ("equations", "equation_note", "hesap denklemi"), ("tables", "table_note", "değer tablosu"),
               ("limits", "limit_note", "sınır tablosu satırı"), ("app_notes", "app_note", "uygulama notu"))
_PART_LABELS_EN = {"pin açıklaması": "pin description", "yeri": "place", "bağlantı/uygulama şeması":
                   "connection/application diagram", "hesap denklemi": "calculation equation", "değer tablosu":
                   "value table", "sınır tablosu satırı": "limit table row", "uygulama notu": "application note"}


def _finding_contexts(items: list) -> list[tuple[str, PartDatasheet]]:
    out = []
    for it in items:
        for text, ev in it.findings:
            if ev is None:
                continue
            if it.kind == "issue":
                ctx = it.title + " " + " ".join(f"{label}: {t}" for label, t in it.lines)
            else:
                ctx = f"Soru: {it.title}. Bulgu: {text}"
            for part in ev.datasheets:
                out.append((ctx, part))
    return out


def check_relevance(items: list, client, pdfs: list, cancelled=None) -> tuple[int, list[str]]:
    """Kodun seçtiği datasheet kesitlerini (JSON alanları, PDF alıntısı/şekil/denklem/tablo/bölüm) modele bulguyla
    ilgili mi diye sorar; ilgisiz dediklerini rapordan çıkarır (kullanıcı kararı, 2026-12-16: "model ilgisiz dediği
    yerleri hiç eklemesin"). Cevap gelmeyen aday olduğu gibi kalır. (çağrı, notlar)"""
    from .llm.client import JSONParseError, parse_json_response
    if client is None:
        return 0, []
    texts: dict[bytes, str] = {}
    for idx in pdfs:
        if idx is not None:
            texts.update(idx.crop_texts)
    jobs = []
    for ctx, part in _finding_contexts(items):
        cands = []
        for k, line in enumerate(part.json_lines):
            cands.append(("json", k, {"kind": _KIND_TR["json"], "text": _short(line, 500)}))
        for attr, _note, _label in _PART_LISTS:
            for k, sn in enumerate(getattr(part, attr)):
                if sn.selected:          # model bulguyu okuyup seçti, kod doğruladı: yeniden sorulmaz
                    continue
                sn.context = sn.context or texts.get(sn.png, "")
                cands.append((attr, k, {"kind": _KIND_TR.get(sn.method if attr == "snippets" else
                                                             {"pin_rows": "pin_table", "figures": "figure", "equations": "equation",
                                                              "tables": "table", "limits": "limit",
                                                              "app_notes": "section"}[attr], attr),
                                        "page": sn.page, "caption": _short(sn.quote, 300),
                                        "region_text": sn.context}))
        if cands:
            jobs.append((ctx, part, cands))
    if not jobs:
        return 0, []
    calls, dropped, checked, notes = 0, 0, 0, []
    # Token sınırı (kullanıcı isteği, 2026-12-16: "toplu sorması token limitine takılmasın"): bir çağrıya giren bulgular
    # modelin girdi bütçesine (pencere × oran) ve cevabın çıktı sınırına göre seçilir; cevap boş/kesik gelirse grup
    # ikiye bölünüp yeniden sorulur (tek bulguya kadar).
    from .tokens import estimate_tokens
    m = getattr(client, "model", None)
    window = int(getattr(m, "context_window", 0) or 128_000)
    max_out = int(getattr(m, "max_output_tokens", 0) or 8192)
    ratio = float(getattr(m, "input_budget_ratio", 0) or 0.55)
    in_budget = max(2000, int(window * ratio) - estimate_tokens(SYSTEM_RELEVANCE, 3.0) - 500)
    out_budget = max(300, int(max_out * 0.6))

    def entry(f: int, job) -> dict:
        ctx, part, cands = job
        return {"id": str(f + 1), "finding": _short(ctx, 1500), "part": f"{part.refdes} ({part.mpn})",
                "candidates": [dict(c, id=f"{f + 1}.{n + 1}") for n, (_a, _k, c) in enumerate(cands)]}

    groups: list[list] = []
    cur: list = []
    cur_in = cur_out = 0
    for job in jobs:
        tin = estimate_tokens(entry(0, job), 3.0)
        tout = RELEVANCE_OUT_PER_CAND * len(job[2]) + 20
        if cur and (len(cur) >= RELEVANCE_BATCH or cur_in + tin > in_budget or cur_out + tout > out_budget):
            groups.append(cur)
            cur, cur_in, cur_out = [], 0, 0
        cur.append(job)
        cur_in += tin
        cur_out += tout
    if cur:
        groups.append(cur)
    left = sum(len(g) for g in groups)
    while groups:
        batch = groups.pop(0)
        if (cancelled and cancelled()) or calls >= MAX_RELEVANCE_CALLS:
            notes.append(T(f"{left} bulgunun datasheet kesitleri modelle ilgi açısından kontrol edilmedi "
                           "(durduruldu ya da çağrı sınırı).",
                           f"The datasheet excerpts of {left} findings were not checked for relevance by the model "
                           "(stopped or call limit)."))
            break
        payload = {"findings": [entry(f, job) for f, job in enumerate(batch)]}
        calls += 1
        try:
            res = client.chat([{"role": "system", "content": SYSTEM_RELEVANCE},
                               {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}], json_mode=True)
            if not (res.content or "").strip() or getattr(res, "finish_reason", "") == "length":
                raise JSONParseError("cevap boş ya da çıktı sınırında kesildi")
            obj = parse_json_response(res.content or "")
        except Exception as exc:      # noqa: BLE001 - ilgi kontrolü raporu durdurmasın
            if len(batch) > 1:        # daha küçük gruplarla yeniden
                half = len(batch) // 2
                groups[:0] = [batch[:half], batch[half:]]
                continue
            notes.append(T("Datasheet kesitlerinin ilgi kontrolü alınamadı", "Relevance check of the datasheet "
                           "excerpts failed") + f" ({batch[0][1].refdes}): {type(exc).__name__}: {exc}")
            left -= len(batch)
            continue
        left -= len(batch)
        verdict: dict[str, bool] = {}
        items_ = obj.get("checks") if isinstance(obj, dict) else obj
        for it in items_ if isinstance(items_, list) else []:
            if isinstance(it, dict) and isinstance(it.get("relevant"), bool):
                verdict[str(it.get("id") or "").strip()] = it["relevant"]
        for f, (_ctx, part, cands) in enumerate(batch):
            drop: dict[str, set[int]] = {}
            for n, (attr, k, _c) in enumerate(cands):
                v = verdict.get(f"{f + 1}.{n + 1}")
                if v is not None:
                    checked += 1
                if v is False:
                    drop.setdefault(attr, set()).add(k)
            if "json" in drop:
                part.json_lines = [x for k, x in enumerate(part.json_lines) if k not in drop["json"]]
            for attr, note_attr, label in _PART_LISTS:
                if attr not in drop:
                    continue
                before = getattr(part, attr)
                kept = [x for k, x in enumerate(before) if k not in drop[attr]]
                setattr(part, attr, kept)
                dropped += len(before) - len(kept)
                if before and not kept and not getattr(part, note_attr):
                    setattr(part, note_attr, T(f"Datasheet PDF'inde bulguyla ilgili {label} bulunamadı.",
                                               f"No {_PART_LABELS_EN.get(label, label)} related to the finding was "
                                               "found in the datasheet PDF."))
            dropped += len(drop.get("json", ()))
    if checked:
        notes.append(T(f"Datasheet kesitleri bulguyla ilgisi açısından modelle kontrol edildi ({checked} kesit, "
                       f"{calls} çağrı); model ilgisiz dediği {dropped} kesiti rapora eklemedi.",
                       f"The model checked the datasheet excerpts for relevance to the finding ({checked} excerpts, "
                       f"{calls} calls); {dropped} excerpts it judged irrelevant were left out."))
    return calls, notes


def finding_anchor(anchor: str, no: int) -> str:
    """Birden çok bulgusu olan soruda bulgunun kendi hedefi (Q30.2 → "q_Q30_f2"; kullanıcı isteği, 2026-12-30)."""
    return f"{anchor}_f{no}"


def _anchor(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", str(text or "")) or "x"


def _all_snippets(items: list) -> list[Snippet]:
    out = []
    for it in items:
        for _text, ev in it.findings:
            for d in (ev.datasheets if ev is not None else []):
                out += d.pin_rows + d.snippets + d.figures + d.tables + d.limits + d.app_notes
    return out


_STATUS_ORDER = {dr.BAD: 0, dr.PARTIAL: 1, dr.UNKNOWN: 2, dr.PENDING: 3, dr.OK: 4}
_SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}

# Sorular dışı uyumsuzluk grupları (kullanıcı isteği, 2026-12-16: "pin_count_mismatch bir başlık olsun, Pin sayısı
# uyumsuzlukları; altında madde madde"). Bilinmeyen tür kendi adıyla ayrı grup olur.
ISSUE_GROUP_TITLES = {
    "pin_count_mismatch": "Pin sayısı uyumsuzlukları",
    "floating_pin": "Boşta kalan pinler",
    "nc_pin_connected": "NC pininde bağlantı olanlar",
    "unknown_pin": "Datasheet'te olmayan pinler",
    "pin_function_mismatch": "Pin işlevi uyumsuzlukları",
    "type_mismatch": "Parça tipi uyumsuzlukları",
    "supply_polarity": "Besleme polaritesi uyumsuzlukları",
    "supply_pin_not_on_rail": "Raya bağlı olmayan besleme pinleri",
    "ic_without_supply": "Beslemesiz entegreler",
    "supply_out_of_range": "Besleme aralığı dışındakiler",
    "output_voltage_mismatch": "Çıkış gerilimi uyumsuzlukları",
    "regulator_output_mismatch": "Regülatör çıkışı rayla uyuşmayanlar",
    "logic_level": "Lojik seviye uyumsuzlukları",
    "missing_connection": "Eksik bağlantılar",
    "wrong_connection": "Yanlış bağlantılar",
    "wrong_value": "Yanlış değerler",
}


ISSUE_GROUP_TITLES_EN = {
    "pin_count_mismatch": "Pin count mismatches",
    "floating_pin": "Floating pins",
    "nc_pin_connected": "Connected NC pins",
    "unknown_pin": "Pins not in the datasheet",
    "pin_function_mismatch": "Pin function mismatches",
    "type_mismatch": "Part type mismatches",
    "supply_polarity": "Supply polarity mismatches",
    "supply_pin_not_on_rail": "Supply pins not on a rail",
    "ic_without_supply": "ICs without supply",
    "supply_out_of_range": "Supplies out of range",
    "output_voltage_mismatch": "Output voltage mismatches",
    "regulator_output_mismatch": "Regulator outputs not matching the rail",
    "logic_level": "Logic level mismatches",
    "missing_connection": "Missing connections",
    "wrong_connection": "Wrong connections",
    "wrong_value": "Wrong values",
}


def _other_title() -> str:
    return T("Diğer uyumsuzluklar", "Other discrepancies")


def issue_group_key(kind: str | None) -> str:
    k = re.sub(r"[\s\-]+", "_", str(kind or "").strip().lower())
    return k or "diğer"


def issue_group_title(kind: str | None) -> str:
    k = issue_group_key(kind)
    titles = ISSUE_GROUP_TITLES_EN if is_en() else ISSUE_GROUP_TITLES
    if k in titles:
        return titles[k]
    if k in ("diğer", "diger", "other"):
        return _other_title()
    text = str(kind).strip().replace("_", " ")
    return text[:1].upper() + text[1:]


def group_issues(issues: list[dr.Issue]) -> list[tuple[str, list[dr.Issue]]]:
    """Türe göre gruplar: grup içinde önem (yüksek → düşük) ve kimlik sırası; gruplar en yüksek önemine, sonra
    büyüklüğüne ve adına göre. Diğer uyumsuzluklar en sonda."""
    groups: dict[str, list[dr.Issue]] = {}
    for i in issues:
        groups.setdefault(issue_group_title(i.kind), []).append(i)
    for items in groups.values():
        items.sort(key=lambda i: (_SEVERITY_ORDER.get(i.severity, 3), natural_key(i.iid)))
    return sorted(groups.items(), key=lambda kv: (kv[0] == _other_title(),
                                                  min(_SEVERITY_ORDER.get(i.severity, 3) for i in kv[1]),
                                                  -len(kv[1]), kv[0]))


def _class_rank(a) -> int:
    c = dr.answer_class(a)
    return dr.CLASS_ORDER.index(c) if c in dr.CLASS_ORDER else len(dr.CLASS_ORDER)


def _label_rank(a) -> int:
    k = dr.answer_label(a)
    return dr.LABELS.index(k) if k in dr.LABELS else len(dr.LABELS)


def selected(result: dr.ReviewResult) -> tuple[list[dr.Answer], list[dr.Issue]]:
    """Rapora yalnız kartın işlevini etkileyen bulgular girer (kullanıcı isteği, 2026-12-17; önce Hata/Yüksek,
    Hata/Orta, Tavsiye/Yüksek kritiklikli bütün sorular ve bütün uyumsuzluklar): uygun değil / kısmen sorulardan
    işlevi etkileyen bulgusu olanlar (kritiklik sınıfı ne olursa olsun) ve işlevi etkileyen uyumsuzluklar."""
    qs = [a for a in result.answers if a.status in (dr.BAD, dr.PARTIAL) and any(f.affects_function for f in a.findings)]
    qs.sort(key=lambda a: (_label_rank(a), _STATUS_ORDER.get(a.status, 5), natural_key(a.qid)))
    issues = [i for _title, items in group_issues([i for i in result.issues if i.affects_function]) for i in items]
    return qs, issues


def _left_out(result: dr.ReviewResult) -> str | None:
    """Rapora girmeyenlerin sayımı (notlar için)."""
    i_out = sum(1 for i in result.issues if not i.affects_function)
    i_unknown = sum(1 for i in result.issues if i.affects_function is None)
    if not i_out:
        return None
    text = T(f"Sorular dışı uyumsuzluklardan yalnız kartın işlevini etkileyenler yazıldı; {i_out} uyumsuzluk "
             "(tavsiye, marj, belge…) yazılmadı. Hepsi design_control.md / .xlsx dosyalarında ve ekrandadır.",
             f"Of the discrepancies outside the questions only those that affect the board's function are included; "
             f"{i_out} (recommendations, margins, documentation…) are not. All of them are in design_control.md / "
             ".xlsx and on screen.")
    if i_unknown:
        text += T(f" Bunların {i_unknown} tanesinde model işleve etkisi için karar vermedi; onları "
                  "ekranda kontrol edin.",
                  f" For {i_unknown} of them the model did not decide on the functional impact; check "
                  "them on screen.")
    return text


# Aynı bulgunun birden çok soruda tekrarı (kullanıcı isteği, 2026-12-17: Q32.3 ve Q37.2 aynı başlıkla, biraz farklı
# yorumla iki kez yazılıyordu): etki metni aynı olan bulgular tek satır olur, yorum iki sorunun da cevabıdır.
SYSTEM_MERGE_FINDINGS = """You are an electrical/electronic board design review engineer. Each group below is ONE \
problem that was reported as a finding under several design-review questions, with slightly different wording. \
For each group write ONE finding text in Turkish that answers all the given questions at once: keep every part, \
pin, net, value and reason that appears in any of the texts, remove repetition, and add nothing that is not in \
them. Answer ONLY with JSON: {"merged": [{"id": 1, "text": "Türkçe birleşik bulgu"}]} with one entry for every id."""
MERGE_BATCH = 8
MAX_MERGE_CALLS = 10


def _impact_key(x: dict) -> str:
    return re.sub(r"[\W_]+", " ", fold(x.get("impact") or "")).strip()


def merge_duplicate_impacts(impacts: list[dict], result, client=None, cancelled=None) -> tuple[list[dict], list[str]]:
    """Aynı blokta etki metni aynı olan bulguları birleştirir. Birleşik satırda ``ids`` (kimlik, bulgu sırası,
    bağlantı) listesi; metin modelle yazılır (bütün soruların cevabı), model yoksa ya da cevap gelmezse en uzun
    metin alınır. (yeni liste, notlar)."""
    groups: dict[tuple, list[dict]] = {}
    order: list[tuple] = []
    for k, x in enumerate(impacts):
        key = (x.get("block_id"), _impact_key(x)) if _impact_key(x) else ("_", k)
        if key not in groups:
            order.append(key)
        groups.setdefault(key, []).append(x)
    questions = {a.qid: a.question for a in result.answers}
    out, multi = [], []
    for key in order:
        xs = groups[key]
        head = dict(xs[0])
        head["ids"] = [(x["id"], x.get("finding"), x.get("anchor", "")) for x in xs]
        if len(xs) > 1:
            head["text"] = max((x["text"] for x in xs), key=len)
            ranks = [(_STATUS_ORDER.get(x.get("status"), 5), x) for x in xs if x.get("status")]
            if ranks:
                head["status"] = min(ranks, key=lambda r: r[0])[1]["status"]
            head["refs"] = sorted({r for x in xs for r in x.get("refs", [])}, key=natural_key)
            multi.append((head, xs))
        out.append(head)
    notes = []
    if multi:
        notes.append(T(f"Birden çok soruda aynı etkiyle yazılan {sum(len(xs) for _h, xs in multi)} bulgu "
                       f"{len(multi)} satırda birleştirildi.",
                       f"{sum(len(xs) for _h, xs in multi)} findings written with the same impact in several "
                       f"questions were merged into {len(multi)} rows."))
    if client is None or not multi:
        return out, notes
    from .llm.client import JSONParseError, parse_json_response
    calls = 0
    for i in range(0, len(multi), MERGE_BATCH):
        if (cancelled and cancelled()) or calls >= MAX_MERGE_CALLS:
            notes.append(T("Bazı birleşik bulguların metni modelle yazılmadı; en uzun metin kullanıldı.",
                           "Some merged findings were not rewritten by the model; the longest text was used."))
            break
        batch = multi[i:i + MERGE_BATCH]
        payload = {"groups": [{"id": n + 1, "impact": h.get("impact"),
                               "findings": [{"question": questions.get(x["id"], x["id"]), "text": x["text"]}
                                            for x in xs]} for n, (h, xs) in enumerate(batch)]}
        calls += 1
        try:
            res = client.chat([{"role": "system", "content": SYSTEM_MERGE_FINDINGS},
                               {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}], json_mode=True)
            obj = parse_json_response(res.content or "")
        except (JSONParseError, Exception) as exc:      # noqa: BLE001 - birleştirme raporu durdurmasın
            notes.append(T("Birleşik bulgu metni alınamadı", "Merged finding text failed")
                         + f": {type(exc).__name__}: {exc}")
            continue
        items = obj.get("merged") if isinstance(obj, dict) else obj
        for it in items if isinstance(items, list) else []:
            if not isinstance(it, dict):
                continue
            try:
                n = int(it.get("id")) - 1
            except (TypeError, ValueError):
                continue
            text = str(it.get("text") or "").strip()
            if 0 <= n < len(batch) and text:
                batch[n][0]["text"] = text
    return out, notes


SYSTEM_GROUP_FINDINGS = """You are an electrical/electronic board design review engineer. Below are the findings of ONE \
functional block of a board that a design review marked as affecting the board's function; many come from different \
review questions and describe the SAME underlying problem in other words (e.g. "ADC reference buffer outputs are \
floating" under three questions). Group the rows that describe the same underlying problem (same parts/pins and the \
same root cause; different symptoms of one cause belong together; different causes stay apart even when the effect is \
similar). For each group write a Turkish "title": one sentence naming the problem and the affected board function, \
using only what the rows say. For every row of a group write a Turkish "short" (at most 20 words) saying what that \
row adds (its question's angle, its parts/pins), adding nothing new. Every row appears in exactly one group; a row \
with no partner is a group of its own. Answer ONLY with JSON: {"groups": [{"title": "...", "items": [{"row": 1, \
"short": "..."}]}]}."""
GROUP_CHUNK = 40
MAX_GROUP_CALLS = 30


def _worst(rows: list[dict]) -> dict:
    """Satırlardan en kötü sonuç/önem: önce soru sonucu (uygun değil > kısmen), yoksa uyumsuzluk önemi."""
    return min(rows, key=lambda x: (_STATUS_ORDER.get(x.get("status"), 5) if x.get("status") else 6,
                                    _SEVERITY_ORDER.get(x.get("severity"), 3)))


def group_similar_impacts(impacts: list[dict], client=None, cancelled=None) -> tuple[list[dict], list[str]]:
    """Aynı bloktaki, aynı soruna farklı sözlerle değinen bulguları modelle tek maddede toplar (kullanıcı isteği,
    2026-12-18: "çoğu madde aynı anlama geliyor, tek madde altında, sorular yine bağlantılı kısa açıklamalarla").
    Birleşik maddede ``members`` (kimlikler, kısa açıklama, sonuç) ve ortak başlık (``impact``); model yoksa ya da
    cevap geçersizse satırlar olduğu gibi kalır. (yeni liste, notlar)"""
    if client is None:
        return impacts, []
    from .llm.client import JSONParseError, parse_json_response
    by_block: dict = {}
    order: list = []
    for x in impacts:
        key = x.get("block_id") or "_"
        if key not in by_block:
            order.append(key)
        by_block.setdefault(key, []).append(x)
    out: list[dict] = []
    calls, grouped, rows_in, failed = 0, 0, 0, 0
    for key in order:
        rows = by_block[key]
        for start in range(0, len(rows), GROUP_CHUNK):
            chunk = rows[start:start + GROUP_CHUNK]
            if len(chunk) < 2 or (cancelled and cancelled()) or calls >= MAX_GROUP_CALLS:
                out += chunk
                continue
            payload = {"block": chunk[0].get("block_label") or "Kart geneli",
                       "rows": [{"row": n + 1,
                                 "ids": ", ".join(f"{i}" + (f"·{f}" if f else "") for i, f, _a in
                                                  (x.get("ids") or [(x["id"], x.get("finding"), "")])),
                                 "impact": x.get("impact") or "", "finding": (x.get("text") or "")[:500],
                                 "refs": x.get("refs", [])[:12]} for n, x in enumerate(chunk)]}
            calls += 1
            try:
                res = client.chat([{"role": "system", "content": SYSTEM_GROUP_FINDINGS},
                                   {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
                                  json_mode=True)
                obj = parse_json_response(res.content or "")
            except (JSONParseError, Exception):            # noqa: BLE001 - gruplama raporu durdurmasın
                failed += 1
                out += chunk
                continue
            groups = obj.get("groups") if isinstance(obj, dict) else obj
            used: set[int] = set()
            made: list[tuple[int, dict]] = []
            for g in groups if isinstance(groups, list) else []:
                if not isinstance(g, dict):
                    continue
                members = []
                for it in g.get("items") or []:
                    try:
                        n = int(it.get("row")) - 1 if isinstance(it, dict) else int(it) - 1
                    except (TypeError, ValueError):
                        continue
                    if 0 <= n < len(chunk) and n not in used:
                        used.add(n)
                        short = str(it.get("short") or "").strip() if isinstance(it, dict) else ""
                        members.append((n, short))
                if not members:
                    continue
                title = str(g.get("title") or "").strip()
                if len(members) == 1 or not title:
                    for n, _sh in members:
                        made.append((n, chunk[n]))
                    continue
                rows_g = [chunk[n] for n, _sh in members]
                head = dict(_worst(rows_g))
                head["impact"] = title
                head["text"] = ""
                head["ids"] = [t for x in rows_g for t in (x.get("ids") or [(x["id"], x.get("finding"),
                                                                              x.get("anchor", ""))])]
                head["refs"] = sorted({r for x in rows_g for r in x.get("refs", [])}, key=natural_key)
                head["members"] = [{"ids": x.get("ids") or [(x["id"], x.get("finding"), x.get("anchor", ""))],
                                    "short": sh or first_text(x.get("impact") or x.get("text") or "", 140),
                                    "status": x.get("status"), "severity": x.get("severity")}
                                   for (_n, sh), x in zip(members, rows_g)]
                made.append((min(n for n, _sh in members), head))
                grouped += 1
                rows_in += len(rows_g)
            for n, x in enumerate(chunk):                  # modelin atladığı satır kendi maddesi
                if n not in used:
                    made.append((n, x))
            out += [x for _n, x in sorted(made, key=lambda t: t[0])]
    notes = []
    if grouped:
        notes.append(T(f"Kartın işlevini etkileyen bulgulardan aynı soruna değinen {rows_in} satır modelle "
                       f"{grouped} maddede toplandı (sorular maddede bağlantılı kısa açıklamalarla).",
                       f"{rows_in} function-affecting rows about the same problem were grouped by the model into "
                       f"{grouped} items (questions linked in the item with short explanations)."))
    if failed:
        notes.append(T(f"{failed} blokta bulgu gruplaması alınamadı; satırlar ayrı yazıldı.",
                       f"Grouping of findings failed in {failed} blocks; rows were written separately."))
    return out, notes


def first_text(text: str, n: int) -> str:
    t = " ".join(str(text).split())
    return t if len(t) <= n else t[:n - 1].rstrip() + "…"


SYSTEM_TRANSLATE_QUESTIONS = """You translate a PCB design review checklist from Turkish into English for an English \
report. For every item translate the question ("q") and, when present, the verification method ("how"). Keep the \
meaning exact and use standard electronics terminology (pull-up, decoupling capacitor, derating, test point...). Keep \
reference designators, pin and net names, part numbers, values and units exactly as written. Text that is already \
English stays as it is. Answer ONLY with JSON: {"translations": [{"id": 1, "q": "...", "how": "..."}]} with one \
entry per item id."""
QUESTION_BATCH = 20
MAX_QUESTION_CALLS = 10


def translate_questions(answers: list, client, cancelled=None) -> tuple[list, list[str]]:
    """İngilizce PDF raporunda soruları ve doğrulama yöntemini İngilizceye çevirir (kullanıcı isteği, 2026-12-24:
    "rapor dili İngilizce olduğunda raporda sorular da İngilizce yazsın"). Cevapların kopyası döner; sonuç verisi,
    ekran, .md/.xlsx değişmez. Model yoksa ya da cevap gelmezse soru Türkçe kalır. (kopyalar, notlar)"""
    import copy
    from .llm.client import JSONParseError, parse_json_response
    out = [copy.copy(a) for a in answers]
    todo = [a for a in out if (a.question or "").strip()]
    if not todo:
        return out, []
    if client is None:
        return out, ["No model selected: the checklist questions were left in Turkish."]
    calls, done, notes = 0, 0, []
    for i in range(0, len(todo), QUESTION_BATCH):
        if (cancelled and cancelled()) or calls >= MAX_QUESTION_CALLS:
            notes.append(f"{len(todo) - i} questions were not translated (stopped or call limit); shown in Turkish.")
            break
        batch = todo[i:i + QUESTION_BATCH]
        payload = {"items": [dict({"id": k + 1, "q": a.question}, **({"how": a.how_to_check} if a.how_to_check
                                                                     else {})) for k, a in enumerate(batch)]}
        calls += 1
        try:
            res = client.chat([{"role": "system", "content": SYSTEM_TRANSLATE_QUESTIONS},
                               {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}], json_mode=True)
            obj = parse_json_response(res.content or "")
        except (JSONParseError, Exception) as exc:      # noqa: BLE001 - çeviri raporu durdurmasın
            notes.append(f"Question translation failed: {type(exc).__name__}: {exc}")
            continue
        items = obj.get("translations") if isinstance(obj, dict) else obj
        for it in items if isinstance(items, list) else []:
            if not isinstance(it, dict):
                continue
            try:
                k = int(it.get("id")) - 1
            except (TypeError, ValueError):
                continue
            if not 0 <= k < len(batch):
                continue
            q, how = str(it.get("q") or "").strip(), str(it.get("how") or "").strip()
            if q:
                batch[k].question = q
                done += 1
            if how and batch[k].how_to_check:
                batch[k].how_to_check = how
    if done < len(todo) and not any("not translated" in n for n in notes):
        notes.append(f"{len(todo) - done} questions could not be translated; shown in Turkish.")
    if done:
        notes.append(f"The checklist questions were translated from Turkish into English with the model ({done} "
                     f"questions, {calls} calls).")
    return out, notes


SYSTEM_TRANSLATE_NAMES = """You translate the names of functional blocks of an electronic board from Turkish into \
English for an English report (e.g. "Fotodiyot TIA Ön Yükselteç Bloğu" -> "Photodiode TIA Preamplifier Block"). Use \
standard electronics terminology, keep reference designators, part numbers, net names, channel letters and values \
exactly as written; a name that is already English stays as it is. Answer ONLY with JSON: \
{"translations": [{"id": 1, "en": "..."}]} with one entry per id."""
NAME_BATCH = 40


def translate_block_names(doc: dict, client, cancelled=None) -> tuple[dict, list[str]]:
    """İngilizce PDF'te blok adları da İngilizce (kullanıcı bildirimi, 2026-12-24: "B02 · Fotodiyot TIA…" Türkçe
    kalmıştı). Analiz belgesinin blok adları çevrilmiş kopyası döner; analiz dosyası değişmez. (belge, notlar)"""
    blocks = doc.get("blocks") if isinstance(doc, dict) else None
    names = sorted({str(b.get("name")).strip() for b in blocks or [] if isinstance(b, dict) and b.get("name")})
    if not names or client is None:
        return doc, []
    from .llm.client import JSONParseError, parse_json_response
    tr_map: dict[str, str] = {}
    calls, notes = 0, []
    for i in range(0, len(names), NAME_BATCH):
        if cancelled and cancelled():
            break
        batch = names[i:i + NAME_BATCH]
        calls += 1
        try:
            res = client.chat([{"role": "system", "content": SYSTEM_TRANSLATE_NAMES},
                               {"role": "user", "content": json.dumps(
                                   {"names": [{"id": k + 1, "tr": n} for k, n in enumerate(batch)]},
                                   ensure_ascii=False)}], json_mode=True)
            obj = parse_json_response(res.content or "")
        except (JSONParseError, Exception) as exc:      # noqa: BLE001 - çeviri raporu durdurmasın
            notes.append(f"Block name translation failed: {type(exc).__name__}: {exc}")
            continue
        items = obj.get("translations") if isinstance(obj, dict) else obj
        for it in items if isinstance(items, list) else []:
            try:
                k = int(it.get("id")) - 1
            except (AttributeError, TypeError, ValueError):
                continue
            en = str(it.get("en") or "").strip()
            if 0 <= k < len(batch) and en:
                tr_map[batch[k]] = en[:200]
    if not tr_map:
        return doc, notes or ["Block names could not be translated; shown in Turkish."]
    new = dict(doc)
    new["blocks"] = [dict(b, name=tr_map.get(str(b.get("name")).strip(), b.get("name")))
                     if isinstance(b, dict) and b.get("name") else b for b in blocks]
    missing = len(names) - len(tr_map)
    notes.append(f"Block names were translated from Turkish into English with the model ({len(tr_map)} names, "
                 f"{calls} calls)" + (f"; {missing} left in Turkish." if missing else "."))
    return new, notes


def build_report(result: dr.ReviewResult, doc: dict, board=None, settings=None, datasheet_pdf_dir=None,
                 schematic_pdf=None, client=None, report=None, cancelled=None, user_name: str = "") -> ReportData:
    """Rapor verisi (görüntüler dahil); arka plan iş parçacığında çalışabilir. Dil ayardan (``report_language``);
    İngilizcede etiketler İngilizce, datasheet alıntıları çevrilmez (özgün metin)."""
    import copy
    lang = settings_lang(settings)
    q_notes: list[str] = []
    feedback_result = result
    with use_lang(lang):
        if lang == "en":        # sorular da İngilizce (yalnız PDF; kullanıcı isteği, 2026-12-24)
            answers, q_notes = translate_questions(result.answers, client, cancelled)
            doc, name_notes = translate_block_names(doc, client, cancelled)
            q_notes += name_notes   # sarmasız: istemdeki "Turkish" kalmalı
            result = copy.copy(result)
            result.answers = answers
        data = _build_report(result, doc, board, settings, datasheet_pdf_dir, schematic_pdf, wrap(client), report,
                             cancelled)
    data.notes = q_notes + data.notes
    result = feedback_result
    data.lang = lang
    data.feedback_url = (getattr(settings, "feedback_url", "") or "").strip()
    # netlist_hash gitmez (kullanıcı isteği, 2026-12-24); kaç soru sorulduğu ve sonuç dağılımı gider.
    counts = result.counts()
    data.feedback_params = {"board": data.board_name,
                            "report": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"), "user": user_name or "",
                            "model": result.model or "", "lang": lang,
                            "total_questions": len(result.answers),
                            "not_compliant": counts.get(dr.BAD, 0), "partially": counts.get(dr.PARTIAL, 0),
                            "compliant": counts.get(dr.OK, 0), "not_evaluated": counts.get(dr.UNKNOWN, 0),
                            # bulgu sayıları (kullanıcı isteği, 2026-12-25)
                            "total_findings": sum(len(x.findings) for x in result.answers),
                            "total_issues": len(result.issues),
                            "functional_findings": len(result.functional_impacts())}
    return data


FEEDBACK_TEXT_MAX = 500     # adres kesilmesin diye cevap ve bulgu metni sınırı (karakter)


def short_text(text: str, limit: int = FEEDBACK_TEXT_MAX) -> str:
    """Geri bildirim isteği için tek satır, en fazla ``limit`` karakter (fazlası "…" ile kesilir)."""
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


# Aşama ifadeleri raporda yazılmaz (kullanıcı isteği, 2026-12-24: "raporda stage 1 finding gibi şeyler yazmasın"):
# 2. aşamanın (kart geneli) özeti "Kart geneli karar: …" olarak kısalır (kullanıcı isteği: "Whole board decision: Not
# compliant"; aşama ve önceki sonuç yazmaz), notlara eklenen 1. aşama gerekçe /
# bulguları PDF'te atlanır, kalan notlardaki "Kart geneli [Sonuç]" öneki silinir. Veri (.json/.md/.xlsx) değişmez.
_STAGE1_NOTE = re.compile(r"^(1\. aşama( bulgusu)?|Stage 1( finding)?)\b")
_STAGE2_DECISION = re.compile(r"^(?:(Kart geneli) \(2\. aşama\) karar|(Whole board) \(stage 2\) decision): (.*?)"
                              r" \((?:1\. aşama: [^)]*|1\. aşamayla aynı|stage 1: [^)]*|same as stage 1)\)\.")
_STAGE2_PREFIX = re.compile(r"^(Kart geneli \(2\. aşama\):|Whole board \(stage 2\):)\s*")
_STAGE2_NOTE = re.compile(r"^(Kart geneli|Whole board)( \((datasheet grubu|datasheet group) \d+\))? \[[^\]]*\]\s*")


def report_answer(a) -> tuple[str, list[str]]:
    """Raporda yazılacak cevap ve gerekçe notları (aşama ifadeleri olmadan)."""
    summary = _STAGE2_DECISION.sub(lambda m: ("Kart geneli karar: " if m.group(1) else "Whole board decision: ")
                                   + m.group(3) + ".", (a.summary or "").strip())
    summary = _STAGE2_PREFIX.sub(lambda m: "Kart geneli: " if m.group(1).startswith("Kart") else "Whole board: ",
                                 summary)
    notes = [_STAGE2_NOTE.sub("", n) for n in a.model_notes if not _STAGE1_NOTE.match(n)]
    return summary.strip(), [n for n in notes if n.strip()]


def _answer_feedback(a) -> dict:
    summary, notes = report_answer(a)
    return {"question": " ".join((a.question or "").split()), "result": dr.status_label(a.status),
            "answer": short_text(summary or (notes[0] if notes else ""))}


def href_url(url: str) -> str:
    """Bağlantı adresini href içine yazar. Qt `&amp;` gibi HTML varlıklarını href'te
    çözmeden PDF'e yazdığı için (sunucu "amp;verdict" görüyordu) `&` olduğu gibi kalır;
    yalnız özniteliği bozabilecek karakterler yüzde kodlanır."""
    return (url.replace("'", "%27").replace('"', "%22").replace("<", "%3C")
            .replace(">", "%3E").replace(" ", "%20"))


def feedback_link(base: str, params: dict, **extra) -> str:
    """Geri bildirim adresi: ``base`` + sorgu parametreleri (``base`` zaten ``?`` içeriyorsa ``&`` ile)."""
    from urllib.parse import urlencode
    query = urlencode({k: v for k, v in {**params, **extra}.items() if v not in (None, "")})
    return base + ("&" if "?" in base else "?") + query


def _build_report(result: dr.ReviewResult, doc: dict, board, settings, datasheet_pdf_dir, schematic_pdf, client,
                  report, cancelled) -> ReportData:
    view = dr.BoardView(doc, board, settings)
    folder = PdfFolder(datasheet_pdf_dir)
    sch = Path(schematic_pdf) if schematic_pdf else None
    loc = _Locator(view, folder, sch, client, cancelled)
    cancelled = cancelled or (lambda: False)
    qs, issues = selected(result)
    total = sum(1 for a in qs for f in a.findings if f.affects_function) + len(issues)
    done = 0

    def step(msg):
        nonlocal done
        done += 1
        if report:
            report(min(done, total), max(total, 1), msg)

    q_items: list[ReportItem] = []
    try:
        for a in qs:
            item = ReportItem("question", f"{a.qid}. {a.question}", dr.status_label(a.status), a.status,
                              group=dr.label_title(dr.answer_label(a)), anchor=f"q_{_anchor(a.qid)}", short=a.question,
                              ref_id=a.qid, feedback=_answer_feedback(a))
            item.lines.append((T("Kritiklik", "Criticality"), dr.class_label(a.criticality) or "-"))
            summary, notes = report_answer(a)
            if summary:
                item.lines.append((T("Cevap ve gerekçe", "Answer and reasoning"), summary))
            for n in notes:
                item.lines.append((T("Model notu", "Model note"), n))
            if a.how_to_check:
                item.lines.append((T("Nasıl doğrulanır", "How to verify"), a.how_to_check))
            for x in result.brs_lines(a):
                item.lines.append((T("İlgili BRS maddesi", "Related BRS requirement"), x))
            for n, f in enumerate(a.findings, 1):
                if not f.affects_function:          # yalnız işlevi etkileyen bulgular (2026-12-17)
                    continue
                item.finding_nos.append(n)          # özgün bulgu numarası (Q02.2), checklist ile aynı
                item.impacts[len(item.findings)] = f.impact
                where = f"{f.block_id}: " if f.block_id else ""
                ev = None
                if a.status != dr.OK and not cancelled():
                    ev = loc.evidence(f.text, list(f.refs))
                    step(T(f"{a.qid} bulgusu", f"{a.qid} finding"))
                item.findings.append((where + f.text, ev))
            q_items.append(item)
        i_items: list[ReportItem] = []
        for i in issues:
            item = ReportItem("issue", f"{i.iid}. {i.text}", dr.severity_label(i.severity, i.severity or "-"),
                              i.severity or "", group=issue_group_title(i.kind),
                              anchor=f"i{len(i_items)}_{_anchor(i.iid)}", short=i.text, ref_id=i.iid,
                              feedback={"question": " ".join((i.text or "").split()),
                                        "result": dr.severity_label(i.severity, i.severity or "-"),
                                        "answer": short_text(i.reasoning)})
            if i.affects_function:
                item.impacts[0] = i.impact
            # "Tür / Kind" satırı (tür · blok · kaynak) raporda yazılmaz (kullanıcı isteği, 2026-12-24).
            for label, text in ((T("Datasheet diyor", "Datasheet says"), i.datasheet_claim),
                                (T("Netlist'te", "In the netlist"), i.netlist_evidence),
                                (T("Gerekçe", "Reasoning"), i.reasoning)):
                if text:
                    item.lines.append((label, text))
            ev = None
            if not cancelled():
                ctx = " ".join(x for x in (i.text, i.datasheet_claim) if x)
                ev = loc.evidence(ctx + " " + (i.netlist_evidence or ""), list(i.refs), i.reasoning or "",
                                  is_connection_finding(f"{i.kind} {ctx}"),
                                  is_calculation_finding(f"{i.kind} {ctx} {i.netlist_evidence or ''}"),
                                  is_limit_finding(f"{i.kind} {ctx}"), app_topics(f"{i.kind} {ctx}"),
                                  is_unconnected_finding(f"{i.kind} {i.text}"))
                step(f"{i.iid}")
            item.findings.append(("", ev))
            i_items.append(item)
    finally:
        loc.close()
    c_items = checklist_items(result, {a.qid: f"q_{_anchor(a.qid)}" for a in qs})
    none = T("seçilmedi", "not selected")
    meta = [T("Kaynak: ", "Source: ") + (result.source or "-"),
            T("Tasarım kontrolü modeli: ", "Design review model: ") + (result.model or "-"),
            T("Oluşturma: ", "Created: ") + datetime.now().strftime('%Y-%m-%d %H:%M'),
            T("Datasheet PDF klasörü: ", "Datasheet PDF folder: ") + str(folder.folder or none)
            + (f" ({len(folder.by_stem)} PDF)" if folder.folder else ""),
            T("Şematik PDF: ", "Schematic PDF: ") + (sch.name if sch else none)]
    notes = list(loc.notes)
    left = _left_out(result)
    if left:
        notes.insert(0, left)
    if cancelled():
        notes.append(T("Rapor durduruldu: kalan bulguların kanıtları eklenmedi.",
                       "Report stopped: evidence for the remaining findings was not added."))
    else:
        _calls, rel_notes = check_relevance(q_items + i_items, client, list(loc._pdfs.values()), cancelled)
        notes += rel_notes
        if not is_en():     # İngilizce raporda alıntılar özgün metniyle kalır (kullanıcı kararı, 2026-12-22)
            _calls, tr_notes = translate_quotes(_all_snippets(q_items + i_items), client, cancelled)
            notes += tr_notes
    if loc.evidence_calls:
        notes.append(T(f"Datasheet kanıtı için {loc.evidence_calls} model çağrısı yapıldı: model bulguyu okuyup "
                       "datasheet'in içindekilerinden sayfaları, sayfa metninden kanıtı (tablo satırı, cümle, şekil, "
                       "denklem, pin satırı) seçti; kod her seçimin PDF'te birebir geçtiğini doğruladı, geçmeyen "
                       "kesit eklenmedi. Tablo satırının andığı dipnotlar kodla eklendi.",
                       f"{loc.evidence_calls} model calls were made for datasheet evidence: the model read each "
                       "finding, chose pages from the datasheet outline and the evidence (table row, sentence, "
                       "figure, equation, pin row) from the page text; code verified that every selection appears "
                       "verbatim in the PDF and dropped any that did not. Footnotes referenced by table rows were "
                       "added by code."))
    elif client is None:
        notes.append(T("Model seçilmediği için datasheet PDF'lerinden kesit eklenmedi.",
                       "No excerpts from datasheet PDFs were added because no model was selected."))
    anchors = {it.title.split(".")[0]: it.anchor for it in q_items + i_items}
    many = {a.qid for a in qs if len(a.findings) > 1}      # bağlantı doğrudan bulguya gider

    def target(x: dict) -> str:
        anc = anchors.get(x["id"], "")
        return finding_anchor(anc, x["finding"]) if anc and x.get("finding") and x["id"] in many else anc

    impacts = []
    for x in result.functional_impacts():
        b = view.blocks.get(x.get("block_id")) or {}
        impacts.append(dict(x, anchor=target(x),
                            block_label=(f"{x['block_id']} · {b.get('name')}" if b.get("name") else x["block_id"])
                            if x.get("block_id") else T("Kart geneli", "Whole board")))
    impacts, merge_notes = merge_duplicate_impacts(impacts, result, None if cancelled() else client, cancelled)
    notes += merge_notes
    impacts, group_notes = group_similar_impacts(impacts, None if cancelled() else client, cancelled)
    notes += group_notes
    counts = result.counts()
    labelled = dict(result.labelled())
    summary = {"answers": len(result.answers), "counts": counts, "issues": len(result.issues),
               "issues_high": sum(1 for i in result.issues if i.severity == "high"), "impacts": len(impacts),
               "labels": {k: len(labelled.get(k, [])) for k in dr.LABELS}}
    board_name = result.board_name or T("kart", "board")
    return ReportData(T("Tasarım kontrolü raporu: ", "Design review report: ") + board_name, meta, q_items, i_items,
                      notes, loc.model_calls, board_name, summary, impacts, checklist=c_items)


# --------------------------------------------------------------------------------------------------------------
# PDF yazma (Qt, ana iş parçacığı)
# --------------------------------------------------------------------------------------------------------------

_STATUS_COLOR = {dr.BAD: "#c0392b", dr.PARTIAL: "#e67e22", dr.UNKNOWN: "#7f8c8d", dr.OK: "#27ae60",
                 dr.PENDING: "#2e86c1", "high": "#c0392b",
                 "medium": "#e67e22", "low": "#7f8c8d"}
_STATUS_TINT = {dr.BAD: "#fdedec", dr.PARTIAL: "#fef5e7", dr.UNKNOWN: "#f2f3f4", dr.OK: "#eafaf1",
                "high": "#fdedec", "medium": "#fef5e7", "low": "#f2f3f4"}
_CLASS_COLOR = {"Hata/Yüksek": "#c0392b", "Hata/Orta": "#e67e22", "Hata/Düşük": "#b7950b",
                "Tavsiye/Yüksek": "#2e86ab", "Tavsiye/Orta": "#5499c7", "Tavsiye/Düşük": "#85929e"}
_CLASS_COLOR.update({dr._CLASS_WORDS_EN[fold(k.split("/")[0])] + "/" + dr._CLASS_WORDS_EN[fold(k.split("/")[1])]: v
                     for k, v in list(_CLASS_COLOR.items())})
NAVY, ACCENT, LIGHT, LINE, IMPACT = "#1f3a5f", "#2e86ab", "#f4f6f8", "#d5dbe1", "#7b1e3a"   # bordo (2026-12-22: önce mor, sonra antrasit)
FONT = "\"Segoe UI\",Arial,sans-serif"


_LABEL_COLOR = {dr.CRITICAL: "#c0392b", dr.WARNING: "#e67e22", dr.ADVICE: "#2e86ab"}


def checklist_items(result: dr.ReviewResult, detail_anchors: dict[str, str] | None = None) -> list[ReportItem]:
    """Checklist sonuçları (kullanıcı kararı, 2026-12-22): sorulan bütün soruların cevapları; uygun değil / kısmen
    sorular Kritik, Warning, Tavsiye gruplarında, en altta Uygun ve Değerlendirilemedi grupları. Kanıt kesiti yok;
    kanıtlı ayrıntısı "Fonksiyonu etkileyen bulgular"da olan soruya bağlantı verilir (``ref_anchor``)."""
    detail_anchors = detail_anchors or {}
    out: list[ReportItem] = []
    groups = [(dr.label_title(k), k, items) for k, items in result.labelled()]
    groups += [(dr.status_label(st), st, [a for a in result.answers if a.status == st]) for st in (dr.OK, dr.UNKNOWN)]
    for title, key, items in groups:
        for a in items:
            it = ReportItem("check", f"{a.qid}. {a.question}", dr.status_label(a.status), a.status, group=title,
                            anchor=f"c_{_anchor(a.qid)}", short=a.question, ref_anchor=detail_anchors.get(a.qid, ""),
                            ref_id=a.qid, feedback=_answer_feedback(a))
            if a.criticality:
                it.lines.append((T("Kritiklik (Excel)", "Criticality (Excel)"), dr.class_label(a.criticality)))
            summary, notes = report_answer(a)
            # cevap ve gerekçe "Fonksiyonu etkileyen bulgular"daki maddede yazıldı (kullanıcı isteği, 2026-12-28)
            if summary and not it.ref_anchor:
                it.lines.append((T("Cevap", "Answer"), summary))
            if not it.ref_anchor:
                for n in notes:
                    it.lines.append((T("Gerekçe", "Reasoning"), n))
            for x in result.brs_lines(a):
                it.lines.append((T("İlgili BRS maddesi", "Related BRS requirement"), x))
            for n, f in enumerate(a.findings, 1):
                if f.affects_function and it.ref_anchor:
                    it.shown_above.append(n)     # kanıtlarıyla "Fonksiyonu etkileyen bulgular"da yazıldı
                    continue
                if f.affects_function:
                    it.impacts[len(it.findings)] = f.impact
                it.findings.append(((f"{f.block_id}: " if f.block_id else "") + f.text, None))
                it.finding_nos.append(n)
            out.append(it)
    return out


def tr_upper(text: str) -> str:
    """Türkçe büyük harf: i → İ, ı → I (str.upper "i"yi "I" yapar). İngilizce raporda düz büyük harf."""
    if is_en():
        return text.upper()
    return text.replace("i", "İ").replace("ı", "I").upper()


def report_html(data: ReportData, images: dict[str, bytes]) -> str:
    with use_lang(data.lang):
        return _report_html(data, images)


def _report_html(data: ReportData, images: dict[str, bytes]) -> str:
    """Rapor HTML'i (Qt zengin metni). Görsel düzen (kullanıcı isteği, 2026-12-16: "PDF çok renksiz"): kapak bandı,
    özet kutuları, renkli bölüm/grup başlıkları, sonuç ve önem etiketleri, çerçeveli kanıt kutuları; kartın işlevini
    etkileyen bulgular içindekilerden önce."""
    esc = html.escape
    counter = [0]

    def img(png: bytes, width: int) -> str:
        counter[0] += 1
        name = f"img{counter[0]}"
        images[name] = png
        return f"<img src='{name}' width='{width}'>"

    def badge(label: str, color: str, size: str = "7.5pt") -> str:
        return (f"<span style='background-color:{color};color:#ffffff;font-weight:bold;font-size:{size}'>"
                f"&nbsp;{esc(tr_upper(label))}&nbsp;</span>")

    def section(title: str, anchor: str, color: str = NAVY) -> str:
        return (f"<table width='100%' cellpadding='7' cellspacing='0' style='margin-top:14px;margin-bottom:6px'>"
                f"<tr><td bgcolor='{color}'><a name='{anchor}'></a><span style='color:#ffffff;font-size:13pt;"
                f"font-weight:bold'>{esc(title)}</span></td></tr></table>")

    def subsection(title: str, anchor: str, color: str) -> str:
        return (f"<table width='100%' cellpadding='6' cellspacing='0' style='margin-top:16px;margin-bottom:4px'><tr>"
                f"<td bgcolor='{color}' width='8'></td><td style='border-bottom:2px solid {color}'>"
                f"<a name='{anchor}'></a><span style='color:{color};font-size:12pt;font-weight:bold'>{esc(title)}"
                f"</span></td></tr></table>")

    def group_head(title: str, anchor: str, color: str) -> str:
        return (f"<table width='100%' cellpadding='5' cellspacing='0' style='margin-top:10px;margin-bottom:4px'><tr>"
                f"<td width='6' bgcolor='{color}'></td><td bgcolor='{LIGHT}'><a name='{anchor}'></a>"
                f"<span style='color:{color};font-size:11pt;font-weight:bold'>{esc(title)}</span></td></tr></table>")

    def first_line(text: str, n: int = 110) -> str:
        return _short(" ".join(str(text or "").split()), n)

    def note(text: str) -> str:
        return f"<p style='font-size:8pt;color:#a04000;margin-top:2px'>⚠ {esc(text)}</p>"

    def snippet_html(s: Snippet, width: int, label: str) -> str:
        other = (T(" (ayrıca s. ", " (also p. ") + ", ".join(map(str, s.other_pages[:8])) + ")"
                 if s.other_pages else "")
        how = ({"code": "code", "model": "model (verified)", "figure": "from figure caption",
                "equation": "equation search", "limit": "limit table search",
                "table": "from table caption", "section": "from section heading",
                "row": "table row", "note": "footnote cited by the row", "pin_table": "pin table"} if is_en() else
               {"code": "kod", "model": "model (doğrulandı)", "figure": "şekil başlığından",
                "equation": "denklem araması", "limit": "sınır tablosu araması",
                "table": "tablo başlığından", "section": "bölüm başlığından",
                "row": "tablo satırı", "note": "satırın andığı dipnot", "pin_table": "pin tablosu"}).get(s.method,
                                                                                                         s.method)
        if s.selected:
            how += T(" · model seçti, PDF'te doğrulandı", " · selected by the model, verified in the PDF")
        cap = (f"<span style='color:{NAVY};font-weight:bold'>{esc(label)}</span> · {esc(s.file)}, "
               f"<b>{T('sayfa', 'page')} {s.page}</b>{other} · <span style='color:#7f8c8d'>{how}</span>")
        if s.width_pt:
            width = min(width, max(260, int(s.width_pt * 1.9)))
        # Çeviri varsa yalnız Türkçesi (kullanıcı isteği, 2026-12-16: "İngilizce kısmı hiç olmasın"); yoksa İngilizcesi.
        quote = s.quote_tr if s.quote_tr and label.startswith("Datasheet") and not is_en() else s.quote
        if quote and s.method in ("figure", "table", "section", "limit", "row"):
            cap += f"<br><b>{esc(_short(quote, 200))}</b>"
        elif quote and label.startswith("Datasheet"):
            cap += f"<br><i>“{esc(_short(quote, 400 if quote == s.quote_tr else 200))}”</i>"
        if s.why:
            cap += f"<br><span style='color:#555'>{T('Neden', 'Why')}: {esc(_short(s.why, 300))}</span>"
        # başlık görüntünün altında: görüntü sonraki sayfaya geçerse başlık da onunla gider
        return (f"<p style='margin-top:6px;margin-bottom:0'>{img(s.png, width)}</p>"
                f"<p style='font-size:7.5pt;color:#333;margin-top:2px;margin-bottom:6px'>{cap}</p>")

    def box(title: str, body: str, color: str = NAVY) -> str:
        # Yalnız başlık şeridi tablodur; içerik düz akar (tablo hücresi sayfa geçişinde boş gri alan bırakıyordu).
        return (f"<table width='100%' cellpadding='4' cellspacing='0' style='margin-top:8px'><tr>"
                f"<td width='3' bgcolor='{color}'></td><td bgcolor='#e8eef4'><span style='color:{color};"
                f"font-size:8pt;font-weight:bold'>{title}</span></td></tr></table>"
                f"<div style='margin-left:10px'>{body}</div>")

    def netlist_html(lines: list[str]) -> str:
        rows = "".join(f"<tr><td bgcolor='{'#ffffff' if k % 2 else '#f7f9fb'}'><span style='font-family:Consolas,"
                       f"\"Courier New\",monospace;font-size:7.5pt'>{esc(x).replace(' ', '&nbsp;')}</span></td></tr>"
                       for k, x in enumerate(lines))
        return f"<table width='100%' cellpadding='2' cellspacing='0'>{rows}</table>"

    def evidence_html(ev: Evidence) -> str:
        out = []
        # Netlist kanıt bölümü PDF'te gösterilmez (kullanıcı isteği, 2026-12-22); ev.netlist veride kalır.
        for d in ev.datasheets:
            body = []
            if d.json_lines:
                body.append("<p style='font-size:8pt;margin-top:0'><span style='color:#7f8c8d'>Datasheet JSON:</span> "
                            + "<br>".join(esc(x) for x in d.json_lines) + "</p>")
            for s in d.pin_rows:
                body.append(snippet_html(s, 580, T("Datasheet pin açıklaması", "Datasheet pin description")))
            for s in d.snippets:
                body.append(snippet_html(s, 600, "Datasheet PDF"))
            if d.note:
                body.append(note(d.note))
            for s in d.figures:
                body.append(snippet_html(s, 540, T("Datasheet bağlantı şeması", "Datasheet connection diagram")))
            if d.figure_note:
                body.append(note(d.figure_note))
            for s in d.equations:
                body.append(snippet_html(s, 540, T("Datasheet hesap denklemi", "Datasheet equation")))
            if d.equation_note:
                body.append(note(d.equation_note))
            for s in d.tables:
                body.append(snippet_html(s, 540, T("Datasheet değer tablosu", "Datasheet value table")))
            # değer tablosu her datasheet'te yoktur: bulunamaması ayrıca yazılmaz (denklem notu yeterli)
            for s in d.limits:
                body.append(snippet_html(s, 580, {"row": T("Datasheet tablo satırı", "Datasheet table row"),
                                                  "note": T("Datasheet dipnotu", "Datasheet footnote")}
                                         .get(s.method, T("Datasheet sınır tablosu", "Datasheet limit table"))))
            if d.limit_note:
                body.append(note(d.limit_note))
            for s in d.app_notes:
                body.append(snippet_html(s, 540, T("Datasheet uygulama notu", "Datasheet application note")))
            if d.app_note:
                body.append(note(d.app_note))
            out.append(box(f"DATASHEET · {esc(', '.join([d.refdes] + d.also))} ({esc(d.mpn or '-')})", "".join(body) or "-", ACCENT))
        if ev.schematic or ev.schematic_note:
            body = "".join(snippet_html(s, 470, T("Şematik", "Schematic") + f" ({s.quote})") for s in ev.schematic)
            if ev.schematic_note:
                body += note(ev.schematic_note)
            out.append(box(T("ŞEMATİK", "SCHEMATIC"), body, "#5d6d7e"))
        return "".join(out)

    back = ""

    def feedback_html(it: ReportItem, section: str, finding: int | None = None) -> str:
        """"Doğru / Yanlış alarm" bağlantıları (adres ayarlıysa; kullanıcı isteği, 2026-12-22): madde başlığında
        sonuç etiketinin altında (maddenin geneli) ve her "Bulgu N" satırının altında (``finding``, 1'den)."""
        if not data.feedback_url or not it.ref_id:
            return ""
        # Düğme görünümü (kullanıcı bildirimi, 2026-12-22: düz yazı tıklanabilir anlaşılmıyordu): açık zeminli,
        # renkli çerçeveli kutular, altı çizili yazı.
        cells = []
        for verdict, label, color, tint in (("true", T("✓ Doğru", "✓ True"), "#1e8449", "#e9f7ef"),
                                            ("false_alarm", T("✗ Yanlış alarm", "✗ False alarm"), "#b03a2e",
                                             "#fdedec")):
            idx = (it.finding_nos.index(finding) if finding in it.finding_nos else -1) if it.finding_nos \
                else (finding - 1 if finding else -1)
            ftext = short_text(it.findings[idx][0]) if 0 <= idx < len(it.findings) else ""
            url = feedback_link(data.feedback_url, data.feedback_params, id=it.ref_id, section=section,
                                **it.feedback, item_findings=len(it.findings) + len(it.shown_above),
                                finding=finding or "",
                                finding_text=ftext, verdict=verdict)
            cells.append(f"<td bgcolor='{tint}' style='border:1px solid {color};border-color:{color}' "
                         f"align='center'><a href='{href_url(url)}' style='color:{color};font-weight:bold;"
                         f"font-size:7.5pt;text-decoration:underline'>{esc(label)}</a></td>")
        if finding is None:
            return ("<table cellspacing='3' cellpadding='3' border='0' align='right' "
                    "style='margin-top:3px'><tr>" + "".join(cells) + "</tr></table>")
        lead = (f"<td style='color:#7f8c8d;font-size:7.5pt'>&nbsp;&nbsp;&nbsp;"
                f"{esc(T('Bulgu', 'Finding'))} {finding}:</td>")
        return ("<table cellspacing='3' cellpadding='3' border='0' style='margin-top:1px;margin-left:10px'><tr>"
                + lead + "".join(cells) + "</tr></table>")

    def impact_line(text: str) -> str:
        return (f"<p style='margin-top:2px;margin-left:14px'>"
                f"{badge(T('İşlevi etkiler', 'Affects function'), IMPACT, '7pt')} <span style='color:{IMPACT}'><i>"
                f"{esc(text or T('model etkiyi açıklamadı', 'the model did not explain the impact'))}</i></span></p>")

    def item_head(it: ReportItem, color: str, section: str = "") -> str:
        num, _, rest = it.title.partition(". ")
        return (f"<table width='100%' cellpadding='6' cellspacing='0' style='margin-top:12px'><tr>"
                f"<td width='4' bgcolor='{color}'></td>"
                f"<td bgcolor='{LIGHT}'><a name='{it.anchor}'></a><span style='color:{NAVY};font-size:10.5pt;"
                f"font-weight:bold'>{esc(num)}</span>&nbsp;&nbsp;<span style='font-size:9.5pt;font-weight:bold'>"
                f"{esc(rest)}</span></td>"
                f"<td bgcolor='{LIGHT}' align='right' width='150'>{badge(it.status, color)}"
                f"{feedback_html(it, section) if section else ''}</td></tr></table>")

    def label_line(label: str, text: str, indent: int = 0) -> str:
        return (f"<p style='margin-top:4px;margin-left:{indent}px'><span style='color:#7f8c8d;font-size:7.5pt;"
                f"font-weight:bold'>{esc(tr_upper(label))}</span><br>{esc(text)}</p>")

    def lines_html(lines: list[tuple[str, str]], indent: int = 10) -> list[str]:
        """Art arda aynı etiketli satırlar (ör. birden çok gerekçe notu) tek başlık altında, madde madde
        yazılır (kullanıcı isteği, 2026-12-24: her not için ayrı "REASONING" başlığı PDF'i uzatıyordu)."""
        out: list[str] = []
        k = 0
        while k < len(lines):
            label = lines[k][0]
            texts = [lines[k][1]]
            while k + len(texts) < len(lines) and lines[k + len(texts)][0] == label:
                texts.append(lines[k + len(texts)][1])
            if len(texts) == 1:
                out.append(label_line(label, texts[0], indent))
            else:
                out.append(label_line(label, "", indent).replace("<br></p>", "</p>"))
                out.extend(f"<p style='margin-top:2px;margin-left:{indent + 8}px'>• {esc(t)}</p>" for t in texts)
            k += len(texts)
        return out

    def item_html(it: ReportItem) -> str:
        color = _STATUS_COLOR.get(it.status_key, "#333")
        out = [item_head(it, color, "function")]
        out.extend(lines_html(it.lines))
        for k, (text, ev) in enumerate(it.findings):
            no = it.finding_nos[k] if k < len(it.finding_nos) else k + 1
            if text:
                out.append(f"<p style='margin-top:8px;margin-left:10px'><a name='{finding_anchor(it.anchor, no)}'></a>"
                           f"<span style='color:{color};font-weight:bold'>"
                           f"{T('Bulgu', 'Finding')} {no}</span> &nbsp;{esc(text)}</p>")
            if k in it.impacts:
                out.append(impact_line(it.impacts[k]))
            if text:
                out.append(feedback_html(it, "function", no))
            if ev is not None:
                out.append(evidence_html(ev))
        out.append(back)
        return "".join(out)

    def issue_html(it: ReportItem) -> str:
        color = _STATUS_COLOR.get(it.status_key, "#7f8c8d")
        out = [item_head(it, color, "function")]
        if 0 in it.impacts:
            out.append(impact_line(it.impacts[0]))
        out.extend(lines_html(it.lines))
        for _text, ev in it.findings:
            if ev is not None:
                out.append(evidence_html(ev))
        out.append(back)
        return "".join(out)

    def grouped(items: list[ReportItem]) -> list[tuple[str, list[ReportItem]]]:
        out: list[tuple[str, list[ReportItem]]] = []
        for it in items:
            if not out or out[-1][0] != it.group:
                out.append((it.group, []))
            out[-1][1].append(it)
        return out

    def check_html(it: ReportItem) -> str:
        color = _STATUS_COLOR.get(it.status_key, "#333")
        out = [item_head(it, color, "checklist")]
        out.extend(lines_html(it.lines))
        if it.ref_anchor and it.shown_above and len(it.shown_above) + len(it.findings) > 1:
            def link(target: str, text: str) -> str:
                return f"<a href='#{target}' style='color:{IMPACT};font-weight:bold'>{esc(text)}</a>"
            nos = ", ".join(link(finding_anchor(it.ref_anchor, n), f"{it.ref_id}.{n}") for n in it.shown_above)
            head = link(it.ref_anchor, T("Cevap, gerekçe", "Answer, reasoning"))
            out.append(f"<p style='margin-top:6px;margin-left:10px;color:{IMPACT}'>→ {head} {T('ve', 'and')} {nos}: "
                       + esc(T("Fonksiyonu etkileyen bulgular bölümünde kanıtlarıyla yazıldı",
                               "given with evidence under Findings affecting board function")) + "</p>")
        elif it.ref_anchor:
            if it.shown_above:
                nos = ", ".join(f"{it.ref_id}.{n}" for n in it.shown_above)
                text = T(f"→ Cevap, gerekçe ve {nos}: Fonksiyonu etkileyen bulgular bölümünde kanıtlarıyla yazıldı",
                         f"→ Answer, reasoning and {nos}: given with evidence under Findings affecting board function")
            else:
                text = T("→ Cevap, gerekçe ve kanıtlı ayrıntı: Fonksiyonu etkileyen bulgular",
                         "→ Answer, reasoning and details with evidence: Findings affecting board function")
            out.append(f"<p style='margin-top:6px;margin-left:10px'><a href='#{it.ref_anchor}' "
                       f"style='color:{IMPACT};font-weight:bold'>{esc(text)}</a></p>")
        for k, (text, _ev) in enumerate(it.findings):
            no = it.finding_nos[k] if k < len(it.finding_nos) else k + 1
            out.append(f"<p style='margin-top:6px;margin-left:10px'><span style='color:{color};font-weight:bold'>"
                       f"{T('Bulgu', 'Finding')} {no}</span> &nbsp;{esc(text)}</p>")
            if k in it.impacts:
                out.append(impact_line(it.impacts[k]))
            out.append(feedback_html(it, "checklist", no))
        out.append(back)
        return "".join(out)

    group_color = {dr.label_title(k): v for k, v in _LABEL_COLOR.items()}
    group_color.update({dr.status_label(st): _STATUS_COLOR[st] for st in (dr.OK, dr.UNKNOWN)})
    q_groups, i_groups, c_groups = grouped(data.questions), grouped(data.issues), grouped(data.checklist)
    parts: list[str] = []

    # Kapak bandı
    parts.append(f"<table width='100%' cellpadding='14' cellspacing='0'><tr><td bgcolor='{NAVY}'>"
                 f"<span style='color:#9fb7cf;font-size:8pt;font-weight:bold'>KARTAI · {T('TASARIM KONTROLÜ RAPORU', 'DESIGN REVIEW REPORT')}</span><br>"
                 f"<span style='color:#ffffff;font-size:20pt;font-weight:bold'>{esc(data.board_name or data.title)}</span>"
                 f"<br><span style='color:#c9d6e3;font-size:8pt'>" + "<br>".join(esc(m) for m in data.meta)
                 + "</span></td></tr></table>")

    # Özet kutuları
    sm = data.summary or {}
    c = sm.get("counts") or {}
    # Kritik · Warning · Tavsiye · Fonksiyonu etkileyen (kullanıcı kararı, 2026-12-22)
    lab = sm.get("labels") or {}
    cards = []
    if sm.get("answers"):
        cards += [(dr.label_title(k), lab.get(k, 0), _LABEL_COLOR[k], tint)
                  for k, tint in zip(dr.LABELS, ("#fdedec", "#fef5e7", "#ebf5fb"))]
    cards.append((T("Fonksiyonu etkileyen", "Functional impact"), sm.get("impacts", len(data.impacts)),
                  IMPACT, "#f5e9ed"))
    cells = "".join(f"<td bgcolor='{tint}' align='center' width='{100 // len(cards)}%'>"
                    f"<span style='color:{col};font-size:20pt;font-weight:bold'>{n}</span><br>"
                    f"<span style='color:#34495e;font-size:7.5pt;font-weight:bold'>{esc(tr_upper(label))}</span></td>"
                    for label, n, col, tint in cards)
    parts.append(f"<table width='100%' cellpadding='8' cellspacing='6' style='margin-top:8px'><tr>{cells}</tr></table>")
    if sm.get("answers"):
        parts.append("<p style='font-size:7.5pt;color:#7f8c8d'>" + T(
            f"{sm['answers']} soru: {c.get(dr.OK, 0)} uygun, {c.get(dr.UNKNOWN, 0)} değerlendirilemedi · "
            f"{sm.get('issues', 0)} sorular dışı uyumsuzluk. Kritik, Warning ve Tavsiye uygun değil / kısmen çıkan "
            "sorulardır (Excel'de Tavsiye olan sorular Tavsiye; Hata olanları model Kritik ya da Warning diye "
            "ayırdı). Fonksiyonu etkileyen: modelin kartın işlevini etkiler dediği bulgular.",
            f"{sm['answers']} questions: {c.get(dr.OK, 0)} compliant, {c.get(dr.UNKNOWN, 0)} not evaluated · "
            f"{sm.get('issues', 0)} discrepancies outside the questions. Critical, Warning and Recommendation are "
            "questions that are not compliant or partially compliant (questions marked Recommendation in the "
            "Excel list are Recommendation; the model split those marked Error into Critical and Warning). "
            "Functional impact: findings the model says affect the board's function.") + "</p>")

    # Kartın işlevini etkileyen bulgular (kullanıcı isteği, 2026-12-16; model karar verir)
    n_rows = sum(len(x.get("members") or [1]) for x in data.impacts)
    n_label = (T(f"{n_rows} bulgu, {len(data.impacts)} madde", f"{n_rows} findings, {len(data.impacts)} items")
               if n_rows != len(data.impacts) else str(len(data.impacts)))
    f_title = T("Fonksiyonu etkileyen bulgular", "Findings affecting board function")
    parts.append(section(f"{f_title} ({n_label})", "sec_f", IMPACT))
    whole = T("Kart geneli", "Whole board")
    if data.impacts:
        parts.append("<p style='font-size:8pt;color:#555'>" + T(
            "Modelin, kartın çalışmasını durdurabilir ya da bozabilir dediği bulgular (uygun değil / kısmen sorular "
            "ve sorular dışı uyumsuzluklar), bloklara göre. Bu bir model yargısıdır; ayrıntı ve kanıt için kimliğe "
            "tıklayın.",
            "Findings the model says can stop or impair the board's operation (not compliant / partially "
            "compliant questions and other discrepancies), by block. This is a model judgement; click an ID for "
            "details and evidence.") + "</p>")
        by_block: dict[str, list[dict]] = {}
        for x in data.impacts:
            by_block.setdefault(x.get("block_label") or whole, []).append(x)
        for label in sorted(by_block, key=lambda b: (b == whole, natural_key(b))):
            rows = []
            for k, x in enumerate(by_block[label]):
                key = x.get("status") or x.get("severity") or ""
                tag = dr.status_label(key, "") or dr.severity_label(key, "-")
                links = []
                for iid, fno, anc in x.get("ids") or [(x["id"], x.get("finding"), x.get("anchor", ""))]:
                    ident = iid + (f" · {fno}" if fno else "")
                    links.append(f"<a href='#{anc}'>{esc(ident)}</a>" if anc else esc(ident))
                link = "<br>".join(links)
                if x.get("members"):            # aynı soruna değinen bulgular tek maddede (2026-12-18)
                    sub = []
                    for m in x["members"]:
                        mk = m.get("status") or m.get("severity") or ""
                        ml = ", ".join(f"<a href='#{anc}'>{esc(iid + (f' · {fno}' if fno else ''))}</a>" if anc
                                       else esc(iid + (f" · {fno}" if fno else "")) for iid, fno, anc in m["ids"])
                        mtag = dr.status_label(mk, "") or dr.severity_label(mk, "")
                        sub.append(f"• {ml}" + (f" <span style='color:{_STATUS_COLOR.get(mk, '#7f8c8d')}'>"
                                                f"({esc(mtag)})</span>" if mtag else "")
                                   + f" — {esc(m.get('short') or '')}")
                    detail = "<br>".join(sub)
                else:
                    detail = esc(first_line(x['text'], 220))
                rows.append(f"<tr><td bgcolor='{'#ffffff' if k % 2 else '#faf7fc'}' width='70'><b>{link}</b></td>"
                            f"<td bgcolor='{'#ffffff' if k % 2 else '#faf7fc'}'><b>{esc(x.get('impact') or '-')}</b>"
                            f"<br><span style='font-size:7.5pt;color:#555'>{detail}</span></td>"
                            f"<td bgcolor='{'#ffffff' if k % 2 else '#faf7fc'}' width='95' align='right'>"
                            f"{badge(tag, _STATUS_COLOR.get(key, '#7f8c8d'), '7pt')}</td></tr>")
            parts.append(group_head(f"{label} ({len(by_block[label])})", "", IMPACT))
            parts.append(f"<table width='100%' cellpadding='5' cellspacing='0'>{''.join(rows)}</table>")
    else:
        parts.append("<p>" + T("Model kartın işlevini etkileyen bulgu bildirmedi.",
                               "The model reported no finding that affects the board's function.") + "</p>")

    # İçindekiler kaldırıldı (kullanıcı isteği, 2026-12-22): iki ana başlık, "Fonksiyonu etkileyen bulgular" (özet ve
    # kanıtlı ayrıntılar alt başlık olarak) ve "Checklist sonuçları".
    q_title = T("Fonksiyonu etkileyen sorular (kanıtlı)", "Questions affecting board function (with evidence)")
    i_title = T("Fonksiyonu etkileyen sorular dışı uyumsuzluklar (kanıtlı)",
                "Discrepancies outside the questions affecting board function (with evidence)")
    c_title = T("Checklist sonuçları", "Checklist results")

    parts.append(subsection(f"{q_title} ({len(data.questions)})", "sec_q", IMPACT))
    parts.append("<p style='font-size:8pt;color:#555'>" + T(
        "Kanıtlar: datasheet PDF'inde sarı ile vurgulanan yer bulgunun dayandığı metin, şematik kesitinde "
        "vurgulanan refdes'tir. Bağlantı bulgularında datasheet'in bağlantı/uygulama şeması, değer/hesap "
        "bulgularında hesap denklemi ve değer tablosu, sınır bulgularında sınır tablosunun satırı, "
        "kondansatör/çekme direnci/ısıl bulgularında uygulama notu eklenir. \"Kod\" yeri kodun birebir aramasıyla, "
        "\"model\" modelin seçip kodun PDF'te birebir doğruladığı alıntıyla bulunmuştur.",
        "Evidence: the yellow highlight in a datasheet PDF excerpt is the text the finding relies on; in a "
        "schematic excerpt it is the refdes. Datasheet excerpts (table row, sentence, figure, equation, pin row) "
        "were selected by the model and verified verbatim in the PDF by code; quotes are the original datasheet "
        "text.") + "</p>")
    if not data.questions:
        parts.append("<p>" + T("Kartın işlevini etkileyen bulgusu olan soru yok.",
                               "No question has a finding that affects the board's function.") + "</p>")
    for k, (title, items) in enumerate(q_groups):
        parts.append(group_head(f"{title} ({len(items)})", f"gq{k}", group_color.get(title, ACCENT)))
        parts += [item_html(it) for it in items]

    parts.append(subsection(f"{i_title} ({len(data.issues)}, {len(i_groups)} {T('grup', 'groups')})", "sec_i",
                            IMPACT))
    if data.issues:
        parts.append("<p style='font-size:8pt;color:#555'>" + T(
            "Türlerine göre gruplu; grup içinde önce önemi yüksek olanlar. Her maddenin altında netlist, datasheet "
            "ve şematik kanıtı vardır.",
            "Grouped by kind; highest severity first within a group. Each item has netlist, datasheet and "
            "schematic evidence.") + "</p>")
    else:
        parts.append("<p>" + T("Kartın işlevini etkileyen sorular dışı uyumsuzluk yok.",
                               "No discrepancy outside the questions affects the board's function.") + "</p>")
    for k, (title, items) in enumerate(i_groups):
        parts.append(group_head(f"{title} ({len(items)})", f"gi{k}", ACCENT))
        parts += [issue_html(it) for it in items]
    if data.checklist:
        parts.append(section(f"{c_title} ({len(data.checklist)})", "sec_c", IMPACT))   # mor (2026-12-22)
        parts.append("<p style='font-size:8pt;color:#555'>" + T(
            "Sorulan bütün soruların cevapları. Uygun değil / kısmen çıkan sorular Kritik, Warning ve Tavsiye "
            "gruplarındadır: Excel'de Tavsiye olan sorular Tavsiye; Hata olanları model bu karttaki bulgulara göre "
            "Kritik ya da Warning diye ayırdı. En altta Uygun ve Değerlendirilemedi grupları. Kanıt kesitleri "
            "yalnız fonksiyonu etkileyen bulgularda vardır (bağlantı).",
            "Answers to all questions asked. Questions that are not compliant or partially compliant are in the "
            "Critical, Warning and Recommendation groups: questions marked Recommendation in the Excel list are "
            "Recommendation; the model split those marked Error into Critical and Warning from the findings on "
            "this board. Compliant and Not evaluated groups are at the end. Evidence excerpts are only given for "
            "findings that affect board function (link).") + "</p>")
        for k, (title, items) in enumerate(c_groups):
            parts.append(group_head(f"{title} ({len(items)})", f"gc{k}", group_color.get(title, ACCENT)))
            parts += [check_html(it) for it in items]
    if data.notes:
        parts.append(group_head(T("Notlar", "Notes"), "sec_n", "#5d6d7e"))
        parts.append("<ul>" + "".join(f"<li style='margin-bottom:3px'>{esc(n)}</li>" for n in data.notes) + "</ul>")
    return f"<html><body style='font-family:{FONT};font-size:9pt;color:#1c2833'>" + "".join(parts) + "</body></html>"


def write_report(data: ReportData, path: Path) -> Path:
    """PDF'i yazar (QGuiApplication gerekir; yoksa oluşturulur). Sayfalar elle çizilir: her sayfada üst bilgi
    (kart adı) ve alt bilgi ("Sayfa 3 / 40")."""
    images: dict[str, bytes] = {}
    text = report_html(data, images)
    en = data.lang == "en"
    return write_html_pdf(text, images, path, data.title,
                          f"KARTAI · {'Design review' if en else 'Tasarım kontrolü'} · {data.board_name}",
                          "Findings are model judgements; connections come from the netlist."
                          if en else "Bulgular model yargısıdır; bağlantılar netlist'ten gelir.", data.lang)


def write_html_pdf(text: str, images: dict[str, bytes], path: Path, title: str, header: str, footer: str,
                   lang: str = "tr") -> Path:
    """HTML'i A4 PDF'e yazar: her sayfada üst bilgi (``header``, tarih) ve alt bilgi (``footer``, "Sayfa i / N").
    Tasarım kontrolü ve şematik analiz raporu ortak kullanır."""
    from PySide6.QtCore import QMarginsF, QPointF, QRectF, QSizeF, Qt, QUrl
    from PySide6.QtGui import (QAbstractTextDocumentLayout, QColor, QFont, QGuiApplication, QImage, QPageLayout,
                               QPageSize, QPainter, QPdfWriter, QPen, QTextDocument)
    app = QGuiApplication.instance() or QGuiApplication([])     # noqa: F841
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = QTextDocument()
    for name, png in images.items():
        img = QImage()
        img.loadFromData(png, "PNG")
        doc.addResource(QTextDocument.ImageResource, QUrl(name), img)
    doc.setHtml(text)
    writer = QPdfWriter(str(path))
    writer.setPageSize(QPageSize(QPageSize.A4))
    writer.setPageMargins(QMarginsF(12, 10, 12, 10), QPageLayout.Millimeter)
    writer.setResolution(96)
    writer.setTitle(title)
    writer.setCreator("KARTAI")
    rect = writer.pageLayout().paintRectPixels(96)
    width, head, foot = float(rect.width()), 26.0, 24.0
    body = float(rect.height()) - head - foot
    doc.setPageSize(QSizeF(width, body))
    pages = max(1, doc.pageCount())
    painter = QPainter()
    if not painter.begin(writer):
        raise OSError(f"PDF yazılamadı: {path}")
    small = QFont("Segoe UI")
    small.setFamilies(["Segoe UI", "Arial", "sans-serif"])
    small.setPointSizeF(7)
    grey, line = QColor("#7f8c8d"), QColor(LINE)
    try:
        for i in range(pages):
            if i:
                writer.newPage()
            painter.setFont(small)
            painter.setPen(QPen(grey))
            painter.drawText(QRectF(0, 0, width, head - 8), Qt.AlignLeft | Qt.AlignVCenter, header)
            painter.drawText(QRectF(0, 0, width, head - 8), Qt.AlignRight | Qt.AlignVCenter,
                             datetime.now().strftime("%Y-%m-%d"))
            painter.setPen(QPen(line, 1))
            painter.drawLine(QPointF(0, head - 6), QPointF(width, head - 6))
            painter.save()
            painter.translate(0, head - i * body)
            ctx = QAbstractTextDocumentLayout.PaintContext()
            ctx.clip = QRectF(0, i * body, width, body)
            painter.setClipRect(ctx.clip)
            doc.documentLayout().draw(painter, ctx)
            painter.restore()
            y = head + body + 6
            painter.setPen(QPen(line, 1))
            painter.drawLine(QPointF(0, y), QPointF(width, y))
            painter.setPen(QPen(grey))
            painter.drawText(QRectF(0, y + 2, width, foot - 6), Qt.AlignRight | Qt.AlignVCenter,
                             f"{'Page' if lang == 'en' else 'Sayfa'} {i + 1} / {pages}")
            painter.drawText(QRectF(0, y + 2, width, foot - 6), Qt.AlignLeft | Qt.AlignVCenter, footer)
    finally:
        painter.end()
    if not path.exists():
        raise OSError(f"PDF yazılamadı: {path}")
    return path


def simple_pdf(path: Path, pages: list[list[tuple[float, float, str]]],
               size: tuple[float, float] = (595.0, 842.0),
               drawings: list[list[tuple[float, float, float, float]]] | None = None) -> Path:
    """Metni her yerde okunabilen basit PDF (standart Helvetica, Latin-1). (x, y) sol üstten, PDF birimi.
    Testler ve .exe öz-denetimi içindir (Qt'nin yazdığı PDF'te metin katmanı platforma göre değişir)."""
    def esc(t: str) -> str:
        return t.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    w, h = size
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None,
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"]
    kids = []
    for k, items in enumerate(pages):
        stream = "".join(f"BT /F1 8 Tf {x:g} {h - y:g} Td ({esc(t)}) Tj ET\n" for x, y, t in items)
        rects = (drawings[k] if drawings and k < len(drawings) else [])      # (x, y, gen, yük) sol üstten
        stream += "".join(f"{x:g} {h - y - rh:g} {rw:g} {rh:g} re S\n" for x, y, rw, rh in rects)
        data = stream.encode("latin-1")
        objs.append(f"<< /Length {len(data)} >>\nstream\n" + stream + "endstream")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {w:g} {h:g}] /Resources << /Font << /F1 3 0 R >> >> "
                    f"/Contents {len(objs)} 0 R >>")
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{obj}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    Path(path).write_bytes(bytes(out))
    return Path(path)


def make_pdf_report(result: dr.ReviewResult, doc: dict, out_dir: Path, **kw) -> Path:
    """Arayüzsüz kullanım ve testler: verileri hazırlar ve ``design_control.pdf`` yazar."""
    data = build_report(result, doc, **kw)
    return write_report(data, Path(out_dir) / pdf_name(result))
