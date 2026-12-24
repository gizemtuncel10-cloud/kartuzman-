"""Datasheet PDF kanıtı: model bulguyu anlar, datasheet'te ilgili yeri seçer, kod doğrular ve keser
(kullanıcı isteği, 2026-12-18: "modelin bulguyu anlaması, ardından datasheet'te o bulguyla ilgili yeri araması,
bulduktan sonra gerçekten bağlantısı varsa PDF'e eklemesi"; kurallar kullanıcının onayladığı örneklerden).

Akış (bulgu × parça başına iki model çağrısı):
1. ``pdf_outline``: PDF'in haritası (sayfa sayfa bölüm, şekil, tablo başlıkları, pin tablosu sayfaları).
   Model bulguyu, parçanın pinlerini ve haritayı görür, bakılacak sayfaları seçer (en fazla ``MAX_PAGES``).
2. Model bu sayfaların metnini görür ve kanıtı PDF'teki yazımıyla seçer:
   - ``table_row``: sayısal iddia → tablo satırı (parametre adı + satırdaki değerler). Kesit tablonun başlık
     satırı (MIN/TYP/MAX…) ve satır; satırın andığı dipnotlar ("Notes 4,12", "see Note 1", üst simge) kod
     tarafından eklenir, dipnot tek başına gösterilmez. Değer satırda geçmiyorsa kesit eklenmez.
   - ``sentence``: kural/gereksinim/uygulama cümlesi; kesit paragrafı, cümle vurgulu.
   - ``figure``: uygulama/bağlantı şeması; şekil başlığı ya da şeklin içindeki bir etiket.
   - ``equation``: hesap denklemi satırı.
   - ``pin_row``: pin açıklama tablosundaki pin satırları.
   Kod her seçimin PDF'te o sayfada birebir geçtiğini doğrular; geçmeyenler için model bir kez düzeltir, yine
   geçmezse kesit eklenmez. Model yoksa hiçbir PDF kesiti eklenmez (kullanıcı kararı, 2026-12-18).
"""
from __future__ import annotations

import json
import re
from collections import Counter
import dataclasses
from dataclasses import dataclass, field

from .text import fold
from .lang import T

OUTLINE_MAX_CHARS = 14_000      # modele giden haritanın en fazla boyu
OUTLINE_PER_PAGE = 18           # sayfa başına en fazla madde
PLAN_PINS_MAX = 80              # modele listelenen en fazla pin
MAX_PAGES = 4                   # modelin seçebileceği en fazla sayfa
PAGE_CHARS = 7000               # sayfa metninin modele giden en fazla boyu
MAX_ITEMS = 4                   # bulgu × parça başına en fazla kanıt
SCALE = 2.0
KINDS = ("table_row", "sentence", "figure", "equation", "pin_row")


@dataclass
class OutlineEntry:
    ref: str                                         # "o12"
    page: int                                        # 0 tabanlı
    kind: str                                        # heading | figure | table | pin_table
    text: str
    box: tuple[float, float, float, float] | None = None
    line: int = -1                                   # sayfadaki satır sırası (_page_lines)


@dataclass
class Found:
    kind: str                                        # table_row | note | sentence | figure | equation | pin_row
    page: int                                        # 0 tabanlı
    png: bytes
    quote: str
    why: str = ""
    width_pt: float = 0.0
    region: tuple | None = None                      # kesit bölgesi (birleştirme için)
    marks: list = field(default_factory=list)        # vurgular
    scale: float = 0.0


@dataclass
class EvidenceResult:
    understanding: str = ""
    items: list[Found] = field(default_factory=list)
    none_reason: str = ""
    notes: list[str] = field(default_factory=list)
    calls: int = 0
    error: str = ""


_TABLE_TITLE = re.compile(r"(?i)^\s*(table|tablo)\s+\d+(?:[-–.]\d+)?[a-z]?\s*[.:—–-]?\s*\S")
_ALLCAPS_HEAD = re.compile(r"^(?:\d+(?:\.\d+)*\.?\s+)?[A-Z][A-Z0-9 /&()+,-]{3,60}$")


_PROSE = re.compile(r"\b[a-z]{2,}\b")
_LABEL = re.compile(r"\((LSB|V|mV|A|mA|µA|uA|Hz|kHz|MHz|dB|dBFS|°C|%|ppm|ns|µs|us|ms|W|mW|Ω)\)|\bvs\.?$|"
                    r"^(SYMBOL|PARAMETER|PIN|NAME)\b.*\b(MIN|MAX|TYP|UNITS?|FUNCTION|DESCRIPTION)\b", re.I)


def _is_section_title(s: str, lines: list, i: int) -> bool:
    """Kısa satır gerçek bir bölüm başlığı mı? Altındaki üç satırdan birinde düz yazı (en az 6 küçük harfli
    sözcük) olmalı; şekil etiketleri ("SCK", "BUSY"), grafik eksen adları ("INL ERROR (LSB)") ve tablo başlık
    satırları alınmaz."""
    if _LABEL.search(s) or (len(s.split()) == 1 and len(s) <= 8 and s.isupper()):
        return False
    for ln in lines[i + 1:i + 4]:
        t = ln[2]
        if len(_PROSE.findall(t)) >= 6:
            return True
    return False


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def pdf_outline(idx) -> list[OutlineEntry]:
    """PDF'in haritası: sayfa sayfa bölüm başlıkları, şekil/tablo başlıkları ve pin tablosu sayfaları.
    Her sayfada tekrar eden üst/alt bilgi satırları ve içindekiler satırları alınmaz."""
    from . import pdf_report as pr
    pages = len(idx)
    lines = {p: pr._page_lines(idx, p) for p in range(pages)}
    seen = Counter()
    for p in range(pages):
        seen.update({_clean(ln[2]).lower() for ln in lines[p]})
    repeated = {t for t, n in seen.items() if pages >= 3 and n >= max(3, pages // 2)}
    out: list[OutlineEntry] = []
    for p in range(pages):
        page_items: list[OutlineEntry] = []
        texts = set()
        for i, ln in enumerate(lines[p]):
            s = _clean(ln[2])
            if not s or len(s) > 150 or s.lower() in repeated or pr._is_toc(s):
                continue
            kind = None
            if pr._CAPTION.match(s):
                kind = "figure"
            elif _TABLE_TITLE.match(s):
                kind = "table"
            elif pr._is_heading(s):
                kind = "heading"
            elif (pr._heading_like(s) or _ALLCAPS_HEAD.match(s)) and _is_section_title(s, lines[p], i):
                kind = "heading"
            if kind is None or s.lower() in texts:
                continue
            texts.add(s.lower())
            page_items.append(OutlineEntry("", p, kind, s[:120], pr._lbox(idx, p, ln), i))
        if pr._PIN_TABLE_PAGE.search(idx.text(p)) or any(
                pr._PIN_HEAD.match(ln[2]) and len(ln[2].split()) <= 8 and
                len({m.group(1).lower()[:4] for m in pr._PIN_HEAD.finditer(ln[2])}) >= 2 for ln in lines[p]):
            page_items.insert(0, OutlineEntry("", p, "pin_table", "(pin açıklama tablosu)"))
        if len(page_items) > OUTLINE_PER_PAGE:            # önce şekil/tablo/pin tablosu, sonra başlıklar
            keep = [e for e in page_items if e.kind != "heading"]
            keep += [e for e in page_items if e.kind == "heading"][:max(0, OUTLINE_PER_PAGE - len(keep))]
            page_items = sorted(keep, key=lambda e: e.line)
        out += page_items
    for k, e in enumerate(out):
        e.ref = f"o{k + 1}"
    return out


def outline_payload(outline: list[OutlineEntry], max_chars: int = OUTLINE_MAX_CHARS) -> tuple[list[str], bool]:
    """Modele giden harita satırları ("o12 s.21 [heading] Unused Inputs"); uzunsa sondan kısaltılır."""
    rows, size, cut = [], 0, False
    for e in outline:
        row = f"{e.ref} s.{e.page + 1} [{e.kind}] {e.text}"
        if size + len(row) > max_chars:
            cut = True
            break
        rows.append(row)
        size += len(row) + 1
    return rows, cut


def part_pins_payload(view, refdes: str) -> list[str]:
    """Parçanın pinleri: "12 AIN3 net=/N$45 (Analog input 3)"."""
    rows = []
    comp = (view.comps.get(refdes) or {})
    for pin in comp.get("pins") or []:
        num = str(pin.get("pin") or "")
        name = str(pin.get("datasheet_name") or "")
        net = pin.get("net") or "bağlantısız"
        func = _clean(str(pin.get("datasheet_function") or ""))[:80]
        rows.append(f"{num} {name} net={net}" + (f" ({func})" if func else ""))
    return rows[:PLAN_PINS_MAX]




def _pin_lookup(view, refdes: str) -> dict[str, str]:
    """Pin numarası ya da datasheet adı → pin numarası."""
    out = {}
    for pin in (view.comps.get(refdes) or {}).get("pins") or []:
        num = str(pin.get("pin") or "")
        if not num:
            continue
        out[num.upper()] = num
        name = str(pin.get("datasheet_name") or "").strip()
        if name:
            out.setdefault(name.upper(), num)
    return out


# ---------------------------------------------------------------------------------------------------------------
# Model istemleri
# ---------------------------------------------------------------------------------------------------------------

SYSTEM_PAGES = """You are a senior electronics test-design engineer. A design-review finding (Turkish) about a part
is given, with the part's pins (number, datasheet name, net, function) and an OUTLINE of the part's datasheet PDF
(each row: id, page, kind, text; kinds: heading, figure, table, pin_table). First understand the finding: which
claim must the datasheet support (a numeric limit or value, a connection/usage rule, a recommended external part,
a design equation, a pin function)? Then choose the datasheet PAGES a reviewer must read to find that evidence:
electrical characteristics / absolute maximum / recommended operating tables for numeric claims, application
information, typical application circuits, pin descriptions, design equations. At most 4 pages, most likely first.
If the datasheet cannot contain such evidence, return no pages and say why.
Return ONLY JSON: {"understanding": "<Turkish, 1-2 sentences: what the finding claims and what must be shown from
the datasheet>", "pages": [<page numbers as in the outline>], "none_reason": "<Turkish or null>"}."""

SYSTEM_PICK = """You are a senior electronics test-design engineer preparing evidence for a design-review report.
You get a finding (Turkish) about a part, the part's pins, what must be shown, and the TEXT of some pages of the
part's datasheet PDF (text extraction; table columns may be merged into one line). Pick the places of the datasheet
that directly prove or explain THIS finding (same pin, parameter, circuit or requirement), at most 4, most
important first. Kinds:
- "table_row": a numeric claim (limit, range, typical value). "quote" = the parameter name exactly as written at
  the start of the table row (e.g. "Minimum Input Voltage", "Supply voltage", "RON"); "values" = the numbers of
  that row the finding relies on (e.g. [2.1, 2.5]). Footnotes referenced by the row are added automatically; never
  pick a footnote alone. If the finding relies on several rows (e.g. two parameters, or two parts' limits), pick
  each row.
- "sentence": a rule, requirement or usage statement (e.g. "A 0.1uF bypass capacitor must be connected between
  pin 8 and 5", "An output pull-up resistor can be connected…"). "quote" = one sentence copied exactly (max 250
  characters).
- "figure": a typical application / connection diagram showing the relevant connection or external part. "quote"
  = the figure caption exactly as written, or, if the drawing has no caption, a short label printed inside the
  drawing (e.g. "Control Voltage").
- "equation": a design equation the finding's calculation relies on. "quote" = the equation line exactly as written
  (e.g. "G = 1 + (49.4 k/RG)"). You may also add the sentence that introduces it.
- "pin_row": the pin-description table rows of the pins the finding is about. "pins" = pin numbers or names.
Combine kinds when the finding needs it: for an address/configuration pin (A0, A1, ADDR, SEL…) show the pin
sentence AND the address table or figure that lists the resulting addresses; for a calculation (gain, divider,
frequency) show the spec-table row AND the design equation / design section; for a missing external part show the
application figure AND the sentence that requires it.
Copy quotes EXACTLY from the given page text (same words and symbols); give the page number. Do not pick generic
text, ordering information, package drawings or unrelated parameters. If nothing on these pages really supports the
finding, return no items and say why.
Return ONLY JSON: {"items": [{"kind": "table_row|sentence|figure|equation|pin_row", "page": <n>, "quote": "...",
"values": [..], "pins": [..], "why": "<Turkish, one sentence: how this proves the finding>"}],
"none_reason": "<Turkish or null>"}."""


def _ask(client, system: str, payload: dict, extra: list | None = None):
    from .llm.client import parse_json_response
    messages = [{"role": "system", "content": system},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}] + (extra or [])
    res = client.chat(messages, json_mode=True)
    return res.content or "", parse_json_response(res.content or "")


# ---------------------------------------------------------------------------------------------------------------
# Tablo satırı + dipnotlar (onaylanan örnekler: LT1963A "Minimum Input Voltage (Notes 4,12)", REF01, LM317…)
# ---------------------------------------------------------------------------------------------------------------

_HEAD = re.compile(r"(?i)\b(min(imum)?|typ(ical)?|max(imum)?|units?|parameter|conditions?|symbol|rating|value)\b")
_NUM = re.compile(r"[-−–+±]?\d+(?:[.,]\d+)?")
_STOP = {"the", "of", "and", "a", "to", "for", "in"}


def _words(s: str) -> list[str]:
    s = re.sub(r"([a-z])(\d{1,2})\b", r"\1", fold(s).lower())        # "range3" (üst simge dipnot) → "range"
    return [w for w in re.findall(r"[a-z0-9]+", s) if w not in _STOP]


def _nums(s: str) -> list[float]:
    out = []
    for m in _NUM.finditer(s.replace("−", "-").replace("–", "-")):
        try:
            out.append(abs(float(m.group().replace(",", ".").replace("±", "").replace("+", ""))))
        except ValueError:
            pass
    return out


def has_value(text: str, v: float) -> bool:
    return any(abs(n - abs(v)) <= max(1e-9, abs(v) * 0.005) for n in _nums(text))


@dataclass
class Row:
    page: int
    label: str
    band: tuple
    header: tuple | None
    text: str
    found: list
    notes: list = field(default_factory=list)   # (numara, sayfa, kutu, metin)
    score: float = 0


def _lines(idx, p):
    from . import pdf_report as pr
    out = [(ln, pr._lbox(idx, p, ln)) for ln in pr._page_lines(idx, p)]
    return [(ln, b) for ln, b in out if b is not None]


def _label_hits(idx, p, param):
    """Parametre adının satır başında (parametre sütunu) geçtiği satırlar."""
    want = _words(param)
    out = []
    if not want:
        return out
    for ln, box in _lines(idx, p):
        s = ln[2]
        ws = _words(s)
        if sum(1 for w in want if w in ws[:len(want) + 3]) < len(want):
            continue
        pre = ws[:ws.index(want[0])]
        if len(pre) > 2 or any(t.isdigit() for t in pre):       # grafik ekseni "±20 ±15 ±10 Input bias current"
            continue
        if re.fullmatch(r"[A-Za-z ,/-]+\s*\([^)]{1,8}\)", s.strip()):     # grafik ekseni "Input Bias Current (pA)"
            continue
        if box[2] - box[0] < 15:
            continue
        out.append((ln, box))
    return out


def _band(idx, p, ln, box, values=()):
    """Satırın bandı: parametre sütunundaki komşu etiketlerin orta noktaları arası (etiket satırın ortasında da
    olabilir: LM317, LD1117) + iddiadaki değerlerin geçtiği en yakın satır."""
    from . import pdf_report as pr
    lines = _lines(idx, p)
    cy = (box[1] + box[3]) / 2
    if values and all(has_value(ln[2], v) for v in values):          # satırın kendisi yeterli
        x0c, x1c = pr._column(idx, p, box[0], box[2], box[1] - 1, box[3] + 1)
        return (x0c, box[1] - 1, x1c, box[3] + 1)
    labels = [b2 for l2, b2 in lines if b2 != box and b2[0] < box[2] - 2 and abs(b2[0] - box[0]) <= 40
              and re.match(r"[A-Za-z∆Δ]", l2[2].strip())]
    above = [b2 for b2 in labels if (b2[1] + b2[3]) / 2 > box[3]]
    below = [b2 for b2 in labels if (b2[1] + b2[3]) / 2 < box[1]]
    prev_c = min(min(((b2[1] + b2[3]) / 2 for b2 in above), default=cy + 40), cy + 60)
    next_c = max(max(((b2[1] + b2[3]) / 2 for b2 in below), default=cy - 60), cy - 120)
    hi, lo = (cy + prev_c) / 2, (cy + next_c) / 2
    keep = [box]
    band_lines = [(l2, b2) for l2, b2 in lines if lo < (b2[1] + b2[3]) / 2 < hi and b2[0] >= box[0] - 4 and b2 != box]
    # etiketin üstündeki satırlar yalnız değer taşıyorsa alınır (yoksa önceki parametrenin alt satırıdır)
    up_vals = [(b2[1] + b2[3]) / 2 for l2, b2 in band_lines if (b2[1] + b2[3]) / 2 > box[3]
               and any(has_value(l2[2], v) for v in values)]
    top_lim = max(up_vals, default=box[3])
    keep += [b2 for l2, b2 in band_lines if (b2[1] + b2[3]) / 2 <= top_lim + 0.5]
    if values:
        cands = [b2 for l2, b2 in lines if next_c < (b2[1] + b2[3]) / 2 < prev_c and b2[0] >= box[2] - 2
                 and any(has_value(l2[2], v) for v in values)]
        if cands:
            near = min(cands, key=lambda b2: abs((b2[1] + b2[3]) / 2 - cy))
            ylo, yhi = min(near[1], box[1]), max(near[3], box[3])
            keep += [near] + [b2 for l2, b2 in lines if ylo <= (b2[1] + b2[3]) / 2 <= yhi and b2[0] >= box[0] - 4]

    def has_any():
        return any(has_value(l2[2], v) for l2, b2 in lines if b2 in keep for v in values)
    if values and not has_any():
        up = sorted([(l2, b2) for l2, b2 in lines if b2[1] >= box[3] - 1 and b2[1] - box[3] < 20
                     and b2[0] >= box[2] - 2 and any(has_value(l2[2], v) for v in values)], key=lambda t: t[1][1])
        if up:                                      # değerler etiketin hemen üstünde (OPA2192 "±5 ±20 pA")
            keep.append(up[0][1])
    if values and not has_any():
        below_lines = sorted([(l2, b2) for l2, b2 in lines if b2[3] <= box[1] + 1 and box[1] - b2[3] < 14],
                             key=lambda t: -t[1][3])[:3]           # hemen alttaki alt satırlar ("Sourcing … 10 mA")
        added = []
        for l2, b2 in below_lines:
            added.append(b2)
            if any(has_value(l2[2], v) for v in values):
                keep += added
                break
    bottom, top = min(b[1] for b in keep) - 1, max(b[3] for b in keep) + 1
    x0c, x1c = pr._column(idx, p, box[0], max(b[2] for b in keep), bottom, top)
    return (x0c, bottom, x1c, top)


def _header(idx, p, band):
    best = None
    for ln, b in _lines(idx, p):
        if b[1] <= band[3] or b[1] - band[3] > 420:
            continue
        if len({m.group(1).lower()[:3] for m in _HEAD.finditer(ln[2])}) >= 2 and len(ln[2].split()) <= 14:
            if best is None or b[1] < best[1]:
                best = b
    return best


_REF = re.compile(r"(?i)\(\s*(?:see\s+)?notes?\s*([\d,\sand&]+)\)|\bnotes?\s+(\d+(?:\s*(?:,|and|&)\s*\d+)*)")


def note_refs(label_line: str, band_text: str) -> list[str]:
    """Satırın andığı dipnot numaraları: "(Notes 4,12)", "(see Note 1)", "Notes 1 and 3", üst simge "Range3"."""
    refs = []
    for src in (label_line, band_text):
        for m in _REF.finditer(src):
            for n in re.findall(r"\d+", m.group(1) or m.group(2) or ""):
                if n not in refs:
                    refs.append(n)
    m = re.match(r"^([A-Za-z][A-Za-z ()/,-]*[A-Za-z)])(\d{1,2})\b", label_line.strip())
    if m and (" " in m.group(1) or re.search(r"[a-z]{3}", m.group(1))) and m.group(2) not in refs:
        refs.append(m.group(2))
    return refs


def find_note(idx, num: str, start_page: int):
    """Satırın andığı dipnot: (numara, sayfa, kutu, metin) ya da None. Yalnız satırın sayfası ve sonraki iki
    sayfada aranır: "Note 12: …" her yerde; "1. …", "12.Tested…", "NOTES: 1. …", ayrı satırda üst simge "3" +
    metin ve "1 Refer… 2 Spec…" (aynı satırda birden çok) yalnız NOTES başlığının altında ya da sayfanın alt
    %35'inde."""
    from . import pdf_report as pr
    nxt_rx = re.compile(r"(?i)^(?:notes?\s*:?\s*)?(note\s+\d+|\d{1,2}\s*[.:)]?\s*[A-Z])")
    for p in range(start_page, min(len(idx), start_page + 3)):
        _w, h = idx.page_size(p)
        lines = _lines(idx, p)
        notes_top = max((b[3] for ln, b in lines if re.match(r"(?i)^notes?\s*:?(\s|$)", ln[2].strip())), default=None)
        region_top = max(notes_top + 2, h * 0.35) if notes_top is not None else h * 0.35
        hit = None
        for j, (ln, b) in enumerate(lines):
            t = ln[2].strip()
            if re.match(rf"(?i)^(?:notes?\s*:?\s*)?note\s+{num}\s*[:.]\s*\S", t):
                hit = (j, b, None)
                break
            if b[3] > region_top:
                continue
            if re.match(rf"^(?:(?i:notes?)\s*:?\s*)?{num}\s*[.:)]?\s*[A-Z]", t):
                hit = (j, b, None)
                break
            if t == num:                                  # üst simge numara ayrı satırda, metin yanında
                cy = (b[1] + b[3]) / 2
                side = [(ln2, b2) for ln2, b2 in lines if b2 is not b and 0 <= b2[0] - b[2] < 30
                        and b2[1] - 3 <= cy <= b2[3] + 3]
                if side:
                    hit = (lines.index(side[0]), side[0][1], b)
                    break
            if re.search(rf"\D\s{num}$", t) and j + 1 < len(lines) and notes_top is not None:
                hit = (j + 1, lines[j + 1][1], None)       # AD620: "…RG. 3" + sonraki satır
                break
            if re.search(rf"\s{num}\s+[A-Z]", t) and re.match(r"^\d{1,2}\s+[A-Z]", t):
                hit = (j, b, "inline")                     # "1 Refer… 2 Specification…"
                break
        if hit is None:
            continue
        j, b, extra = hit
        box = list(b)
        if isinstance(extra, tuple):
            box = [min(box[0], extra[0]), min(box[1], extra[1]), box[2], max(box[3], extra[3])]
        prev = b
        for ln2, b2 in lines[j + 1:j + 8]:
            t2 = ln2[2].strip()
            if nxt_rx.match(t2) or re.fullmatch(r"\d{1,2}", t2) or prev[1] - b2[3] > 6 or b2[3] > prev[1] + 2:
                break
            box = [min(box[0], b2[0]), b2[1], max(box[2], b2[2]), box[3]]
            prev = b2
        text = " ".join(pr._text_in(idx, p, tuple(box)).split())
        if extra == "inline":
            src = lines[j][0][2]
            m2 = re.search(rf"(?:^|\s){num}\s+([A-Z].*?)(?=\s\d{{1,2}}\s+[A-Z]|$)", src)
            text = f"{num} " + (m2.group(1) if m2 else src)
            body = (m2.group(1) if m2 else "")[:60]
            hits = [hh for hh in idx.find(body) if hh.page == p] if len(body) >= 12 else []
            if hits:                                       # satırlar metin sırasında birleşmiş: gerçek yeri
                bx = hits[0].boxes
                box = [min(x[0] for x in bx) - 8, min(x[1] for x in bx), max(x[2] for x in bx), max(x[3] for x in bx)]
        elif not re.match(rf"(?i)^(notes?\s*:?\s*)?(note\s+)?{num}\b", text):
            text = f"{num} {text}"
        if len(re.findall(r"[A-Za-z]{2,}", text)) < 3:
            continue
        return (num, p, tuple(box), text)
    return None


def find_rows(idx, param: str, values: list[float], pages=None, limit: int = 1) -> list[Row]:
    """Parametre adı ve değerleriyle tablo satırı; değerler satırda geçmiyorsa satır alınmaz."""
    from . import pdf_report as pr
    rows = []
    for p in (sorted(pages) if pages else range(len(idx))):
        for ln, box in _label_hits(idx, p, param):
            band = _band(idx, p, ln, box, values)
            text = pr._text_in(idx, p, band)
            found = [v for v in values if has_value(text, v)]
            if values and not found:
                continue
            hdr = _header(idx, p, band)
            score = len(found) * 3 + (2 if hdr else 0) - p * 0.01
            if _words(ln[2])[:len(_words(param))] == _words(param):
                score += 1
            rows.append(Row(p, ln[2], band, hdr, " ".join(text.split()), found, [], score))
    for r in rows:                                   # bölüm başlığı (OPA2192 "INPUT BIAS CURRENT") geri planda
        if r.label.strip().isupper() and any(o is not r and o.page == r.page and not o.label.strip().isupper()
                                             and 0 < r.band[3] - o.band[3] < 40 for o in rows):
            r.score -= 5
    rows.sort(key=lambda r: -r.score)
    out: list[Row] = []
    for r in rows:
        if any(o.page == r.page and abs(o.band[3] - r.band[3]) < 3 for o in out):
            continue
        for n in note_refs(r.label, r.text):
            nt = find_note(idx, n, r.page)
            if nt:
                r.notes.append(nt)
        out.append(r)
        if len(out) >= limit:
            break
    return out


def stack_png(pngs: list[bytes], gap: int = 10) -> bytes:
    """Görüntüleri arada kesik çizgiyle alt alta koyar (başlık şeridi + satır; aradaki satırlar atlanır)."""
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
    from PySide6.QtGui import QColor, QImage, QPainter, QPen
    ims = [QImage.fromData(b) for b in pngs]
    w = max(im.width() for im in ims)
    h = sum(im.height() for im in ims) + gap * (len(ims) - 1)
    out = QImage(w, h, QImage.Format_RGB888)
    out.fill(QColor(255, 255, 255))
    painter = QPainter(out)
    pen = QPen(QColor(150, 150, 150))
    pen.setStyle(Qt.DashLine)
    painter.setPen(pen)
    y = 0
    for k, im in enumerate(ims):
        painter.drawImage(0, y, im)
        y += im.height()
        if k < len(ims) - 1:
            painter.drawLine(0, y + gap // 2, w, y + gap // 2)
            y += gap
    painter.end()
    buf = QByteArray()
    dev = QBuffer(buf)
    dev.open(QIODevice.WriteOnly)
    out.save(dev, "PNG")
    dev.close()
    return bytes(buf.data())


def row_images(idx, r: Row) -> list[tuple[int, bytes, float, str]]:
    """Satır kesiti (başlık satırıyla) ve dipnot kesitleri: [(sayfa, png, genişlik, metin)]."""
    from . import pdf_report as pr
    w, h = idx.page_size(r.page)
    x0, x1 = max(r.band[0] - 4, 0), min(r.band[2] + 4, w)
    hl = [pr.Hit(r.page, [r.band])]
    row = idx.crop_png(r.page, (x0, max(r.band[1] - 4, 0), x1, min(r.band[3] + 4, h)), hl, SCALE)
    width = idx.last_width
    if r.header:
        hb = (r.band[0], r.header[1] - 1, r.band[2], r.header[3] + 1)
        if r.header[1] - r.band[3] < 30:                 # bitişik: tek kesit
            row = idx.crop_png(r.page, (x0, max(r.band[1] - 4, 0), x1, min(hb[3] + 4, h)),
                               hl + [pr.Hit(r.page, [hb])], SCALE)
        else:
            head = idx.crop_png(r.page, (x0, max(hb[1] - 3, 0), x1, min(hb[3] + 3, h)), [pr.Hit(r.page, [hb])],
                                SCALE)
            row = stack_png([head, row])
    out = [(r.page, row, width, r.text)]
    for num, p, box, text in r.notes:
        pw, ph = idx.page_size(p)
        reg = (max(box[0] - 4, 0), max(box[1] - 4, 0), min(box[2] + 4, pw), min(box[3] + 4, ph))
        out.append((p, idx.crop_png(p, reg, [pr.Hit(p, [box])], SCALE), idx.last_width, text))
    return out


# ---------------------------------------------------------------------------------------------------------------
# Cümle (paragrafıyla), şekil, denklem
# ---------------------------------------------------------------------------------------------------------------

def _find_on_page(idx, quote: str, page: int):
    """Alıntıyı sayfada bulur; tamamı yoksa ilk 60 ve son 60 karakteri dener."""
    q = " ".join(str(quote).split())
    for cand in (q, q[:60], q[-60:]):
        if len(cand) >= 8:
            hits = [h for h in idx.find(cand) if h.page == page]
            if hits:
                return hits[0]
    return None


def sentence_crop(idx, quote: str, page: int):
    """Cümle ve paragrafı: (bölge, vurgu) ya da None. Vurgu cümlenin tamamıdır (sütun içinde)."""
    from . import pdf_report as pr
    h = _find_on_page(idx, quote, page)
    if h is None:
        return None
    p = page
    norm, q = idx.norm(p), pr.norm_query(quote)
    k = norm.find(q[:60]) if q else -1
    if k >= 0:
        a = max(norm.rfind(". ", 0, k), norm.rfind(": ", 0, k), k - 300)
        a = a + 2 if a >= 0 and norm[a:a + 2] in (". ", ": ") else max(a, 0)
        m = re.search(r"\.(\s|$)", norm[k + len(q):k + len(q) + 300])
        b = min(len(norm), k + len(q) + (m.start() + 1 if m else 0))
        bx = idx._boxes(p, a, b) if b > a else []
        h0 = h.boxes
        c0, c1 = pr._column(idx, p, min(x[0] for x in h0), max(x[2] for x in h0),
                            min(x[1] for x in h0), max(x[3] for x in h0))
        bx = [x for x in bx if x[0] >= c0 - 3 and x[2] <= c1 + 3 and abs(x[1] - h0[0][1]) < 60]
        if bx:
            h = pr.Hit(p, bx)
    hb = h.bbox()
    x0, x1 = pr._column(idx, p, hb[0], hb[2], hb[1], hb[3])
    col = [b for ln, b in _lines(idx, p) if b[0] >= x0 - 3 and b[2] <= x1 + 3]
    top, bot = hb[3], hb[1]
    for _ in range(6):                                   # paragraf başına kadar
        up = [b for b in col if b[1] > top - 1 and b[1] - top < 5]
        if not up:
            break
        top = max(top, min(up, key=lambda b: b[1])[3])
    for _ in range(6):
        dn = [b for b in col if b[3] < bot + 1 and bot - b[3] < 5]
        if not dn:
            break
        bot = min(bot, max(dn, key=lambda b: b[3])[1])
    w, ph = idx.page_size(p)
    return (max(x0 - 4, 0), max(bot - 4, 0), min(x1 + 4, w), min(top + 4, ph)), [h]


def figure_crop(idx, quote: str, page: int):
    """Şekil: başlığı (ya da içindeki etiket) verilen çizimin bölgesi ve vurgular; bulunamazsa None."""
    from . import pdf_report as pr
    h = _find_on_page(idx, quote, page)
    if h is None:
        return None
    hb = h.bbox()
    w, ph = idx.page_size(page)
    caps = [c for c in pr.figure_captions(idx) if c.page == page]
    cap = next((c for c in caps if c.box and abs(c.box[1] - hb[1]) < 4 and c.box[0] - 4 <= hb[0] <= c.box[2]), None)
    if cap is None:
        cap_boxes = [b for b in pr.caption_lines(idx).get(page, []) if abs(b[1] - hb[1]) < 4]
        if cap_boxes:
            cap = type("C", (), {"box": cap_boxes[0], "numbered": True})()
    if cap is not None:
        fr = pr.figure_region(idx, page, cap.box, heading=not getattr(cap, "numbered", True))
        if fr:
            reg = fr[0]
            reg = (min(reg[0], cap.box[0]) - 4, min(reg[1], cap.box[1]) - 4, max(reg[2], cap.box[2]) + 4,
                   max(reg[3], cap.box[3]) + 4)
            return (max(reg[0], 0), max(reg[1], 0), min(reg[2], w), min(reg[3], ph)), [h]
    # başlıksız şekil: etiketin bulunduğu çizim (yakın çizim nesneleri birleştirilir)
    objs, texts = pr._page_drawings(idx, page)
    box = list(hb)
    for _ in range(8):
        grown = False
        for ob in objs:
            ob = tuple(ob[:4])
            if ob[0] < box[2] + 14 and ob[2] > box[0] - 14 and ob[1] < box[3] + 20 and ob[3] > box[1] - 20 \
                    and (ob[2] - ob[0]) < 300 and (ob[3] - ob[1]) < 300:
                nb = [min(box[0], ob[0]), min(box[1], ob[1]), max(box[2], ob[2]), max(box[3], ob[3])]
                if nb != box:
                    box, grown = nb, True
        if not grown:
            break
    if box == list(hb):
        return None
    for tb in texts:
        tb = tuple(tb[:4])
        if box[0] - 20 <= tb[0] and tb[2] <= box[2] + 20 and box[1] - 12 <= tb[1] and tb[3] <= box[3] + 12:
            box = [min(box[0], tb[0]), min(box[1], tb[1]), max(box[2], tb[2]), max(box[3], tb[3])]
    return (max(box[0] - 6, 0), max(box[1] - 6, 0), min(box[2] + 6, w), min(box[3] + 6, ph)), [h]


def equation_crop(idx, quote: str, page: int):
    """Denklem satırı ve hemen çevresi (giriş cümlesi, "where" satırları)."""
    from . import pdf_report as pr
    h = _find_on_page(idx, quote, page)
    if h is None:
        return None
    hb = h.bbox()
    for _s, p, region, box, _t in pr.equation_regions(idx, set(), {page}, limit=6):
        if p == page and region[0] - 2 <= hb[0] <= region[2] + 2 and region[1] - 2 <= hb[1] <= region[3] + 2:
            return region, [h]
    x0, x1 = pr._column(idx, page, hb[0], hb[2], hb[1], hb[3])
    w, ph = idx.page_size(page)
    return (max(x0 - 4, 0), max(hb[1] - 30, 0), min(x1 + 4, w), min(hb[3] + 30, ph)), [h]


# ---------------------------------------------------------------------------------------------------------------
# Ana akış
# ---------------------------------------------------------------------------------------------------------------

def _pin_pairs(view, refdes: str, pins) -> list[tuple[str, str]]:
    look = _pin_lookup(view, refdes)
    out = []
    for p in pins or []:
        num = look.get(str(p).strip().upper())
        if num is not None:
            pair = (num, str(view.ds_name(refdes, num) or p))
            if pair not in out:
                out.append(pair)
    return out


def _realize(idx, item: dict, view, refdes: str) -> tuple[list[Found], str]:
    """Modelin seçtiği kanıtı PDF'te doğrular ve keser: ([Found], hata nedeni)."""
    from . import pdf_report as pr
    kind = str(item.get("kind") or "").strip().lower()
    try:
        page = int(item.get("page")) - 1
    except (TypeError, ValueError):
        return [], T("sayfa numarası yok", "no page number")
    if not 0 <= page < len(idx):
        return [], T(f"sayfa {page + 1} PDF'te yok", f"page {page + 1} is not in the PDF")
    quote = " ".join(str(item.get("quote") or "").split())
    why = " ".join(str(item.get("why") or "").split())
    if kind == "table_row":
        vals = []
        for v in item.get("values") or []:
            try:
                vals.append(float(str(v).replace(",", ".").replace("±", "").replace("−", "-")))
            except ValueError:
                continue
        if not quote or not vals:
            return [], T("tablo satırında parametre adı ya da değer yok", "table row without parameter name or values")
        rows = find_rows(idx, quote, vals, {page})
        if not rows:
            return [], T(f"s.{page + 1}'de «{quote}» satırı {vals} değerleriyle bulunamadı",
                         f"row «{quote}» with values {vals} not found on p.{page + 1}")
        imgs = row_images(idx, rows[0])
        out = [Found("table_row", imgs[0][0], imgs[0][1], rows[0].text, why, imgs[0][2])]
        out += [Found("note", p, png, text, "", wd) for p, png, wd, text in imgs[1:]]
        return out, ""
    if kind == "pin_row":
        pairs = _pin_pairs(view, refdes, item.get("pins"))
        if not pairs:
            return [], T("pin satırında parçanın pini yok", "pin row without a pin of the part")
        rows = pr.pin_desc_rows(idx, pairs, {page})
        if not rows:
            return [], T(f"s.{page + 1}'de pin {', '.join(n for n, _ in pairs)} satırı bulunamadı",
                         f"row of pin {', '.join(n for n, _ in pairs)} not found on p.{page + 1}")
        _sc, p, region, marks, text = rows[0]
        png = idx.crop_png(p, region, marks, SCALE)
        return [Found("pin_row", p, png, text, why, idx.last_width, region, list(marks), SCALE)], ""
    if len(quote) < 3:
        return [], T("alıntı boş", "empty quote")
    fn = {"sentence": sentence_crop, "figure": figure_crop, "equation": equation_crop}.get(kind)
    if fn is None:
        return [], T(f"bilinmeyen tür: {kind or '(boş)'}", f"unknown kind: {kind or '(empty)'}")
    got = fn(idx, quote, page)
    if got is None:
        return [], T(f"s.{page + 1}'de «{quote[:60]}» birebir bulunamadı",
                     f"«{quote[:60]}» not found verbatim on p.{page + 1}")
    region, hl = got
    sc = pr.FIG_SCALE if kind == "figure" else SCALE
    png = idx.crop_png(page, region, hl, sc)
    return [Found(kind, page, png, quote, why, idx.last_width, region, list(hl), sc)], ""


def _overlap(a, b, tol: float = 6.0) -> bool:
    return a[0] - tol < b[2] and b[0] - tol < a[2] and a[1] - tol < b[3] and b[1] - tol < a[3]


def merge_overlapping(idx, items: list[Found]) -> list[Found]:
    """Aynı sayfada kesitleri üst üste binen kanıtlar tek kesitte, bütün vurgularıyla birlikte gösterilir
    (kullanıcı bildirimi, 2026-12-24: SHDN pin satırı ve aynı paragraftaki cümle iki ayrı kesitte, farklı
    yerleri vurgulu basılıyordu)."""
    out: list[Found] = []
    for f in items:
        tgt = next((o for o in out if f.region and o.region and o.page == f.page and _overlap(o.region, f.region)),
                   None)
        if tgt is None:
            out.append(dataclasses.replace(f, marks=list(f.marks)))
            continue
        r = tgt.region
        tgt.region = (min(r[0], f.region[0]), min(r[1], f.region[1]), max(r[2], f.region[2]), max(r[3], f.region[3]))
        tgt.marks = tgt.marks + f.marks
        tgt.scale = max(tgt.scale, f.scale)
        if f.quote and f.quote not in tgt.quote:
            tgt.quote = f"{tgt.quote} | {f.quote}" if tgt.quote else f.quote
        if f.why and f.why not in tgt.why:
            tgt.why = f"{tgt.why} {f.why}".strip()
        tgt.png = idx.crop_png(tgt.page, tgt.region, tgt.marks, tgt.scale)
        tgt.width_pt = idx.last_width
    return out


def find_evidence(idx, client, finding: str, view, refdes: str, mpn: str, outline: list[OutlineEntry] | None = None,
                  cancelled=None, focus_pins=()) -> EvidenceResult:
    """Bulgu × parça için datasheet PDF kanıtı (bkz. modül açıklaması)."""
    cancelled = cancelled or (lambda: False)
    res = EvidenceResult()
    if client is None:
        res.error = T("model yok", "no model")
        return res
    outline = outline if outline is not None else pdf_outline(idx)
    rows, cut = outline_payload(outline)
    base = {"finding": finding, "part": f"{refdes} ({mpn})", "pins": part_pins_payload(view, refdes)}
    if focus_pins:
        base["pins_in_finding"] = [f"{p} {view.ds_name(refdes, p) or ''}".strip() for p in focus_pins][:12]
    payload = dict(base, outline=rows, page_count=len(idx))
    if cut:
        payload["outline_note"] = "outline truncated (too long)"
    try:
        _raw, obj = _ask(client, SYSTEM_PAGES, payload)
    except Exception as exc:  # noqa: BLE001 - kanıt alınamazsa kesit eklenmez
        res.calls += 1
        res.error = f"{type(exc).__name__}: {exc}"
        return res
    res.calls += 1
    obj = obj if isinstance(obj, dict) else {}
    res.understanding = " ".join(str(obj.get("understanding") or "").split())
    pages = []
    for p in obj.get("pages") or []:
        try:
            n = int(p) - 1
        except (TypeError, ValueError):
            continue
        if 0 <= n < len(idx) and n not in pages:
            pages.append(n)
    pages = pages[:MAX_PAGES]
    if not pages:
        res.none_reason = " ".join(str(obj.get("none_reason") or "").split()) or T("model bakılacak sayfa seçmedi", "the model chose no page")
        return res
    if cancelled():
        return res
    payload = dict(base, what_to_show=res.understanding,
                   pages=[{"page": p + 1, "text": idx.text(p)[:PAGE_CHARS]} for p in pages])
    extra: list = []
    for attempt in range(2):
        try:
            raw, obj = _ask(client, SYSTEM_PICK, payload, extra)
        except Exception as exc:  # noqa: BLE001
            res.calls += 1
            res.error = f"{type(exc).__name__}: {exc}"
            return res
        res.calls += 1
        obj = obj if isinstance(obj, dict) else {}
        items = [it for it in (obj.get("items") or []) if isinstance(it, dict)][:MAX_ITEMS]
        if not items:
            res.none_reason = " ".join(str(obj.get("none_reason") or "").split()) or T("model kanıt seçmedi", "the model chose no evidence")
            return res
        failed = []
        for it in items:
            got, err = _realize(idx, it, view, refdes)
            if got:
                for f in got:
                    if not any(o.page == f.page and o.png == f.png for o in res.items):
                        res.items.append(f)
            else:
                failed.append((it, err))
        if not failed or attempt == 1 or cancelled():
            for it, err in failed:
                res.notes.append(f"{refdes}: {err}" + T("; kesit eklenmedi.", "; no excerpt added."))
            res.items = merge_overlapping(idx, res.items)
            return res
        extra = [{"role": "assistant", "content": raw},
                 {"role": "user", "content": "These items could not be found in the PDF exactly as given: "
                  + "; ".join(err for _it, err in failed)
                  + ". Return ONLY the corrected items (copy text exactly from the page text, correct page, "
                    "row values present in that row), or no items."}]
        res.items = [f for f in res.items]
    res.items = merge_overlapping(idx, res.items)
    return res


__all__ = ["OutlineEntry", "Found", "EvidenceResult", "pdf_outline", "outline_payload", "find_evidence",
           "find_rows", "find_note", "merge_overlapping", "note_refs", "sentence_crop", "figure_crop", "equation_crop",
           "SYSTEM_PAGES", "SYSTEM_PICK"]
