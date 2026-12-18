"""Datasheet PDF kanıtı: model bulguyu anlar, PDF haritasından neye bakılacağını seçer (kullanıcı isteği, 2026-12-18:
"modelin bulguyu anlaması, ardından datasheet'te o bulguyla ilgili yeri araması, bulduktan sonra gerçekten
bağlantısı varsa PDF'e eklemesi").

1. adım (bu modül): ``pdf_outline`` PDF'in haritasını çıkarır (sayfa sayfa bölüm başlıkları, şekil ve tablo
başlıkları, pin tablosu sayfaları); ``plan_evidence`` modele bulguyu, parçanın pinlerini ve haritayı verip arama
planı ister ("şu pinlerin açıklaması, şu bölüm, şu şekil"). Plan kodla doğrulanır: haritada olmayan başlık,
parçada olmayan pin atılır. Kod kendi başına sözcük araması yapmaz.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field

from .text import fold

OUTLINE_MAX_CHARS = 14_000      # modele giden haritanın en fazla boyu
OUTLINE_PER_PAGE = 18           # sayfa başına en fazla madde
PLAN_PINS_MAX = 80              # modele listelenen en fazla pin
PLAN_KINDS = ("pin_description", "application_note", "figure", "table", "limit", "equation", "text")
KIND_TR = {"pin_description": "pin açıklaması", "application_note": "uygulama notu", "figure": "şekil",
           "table": "tablo", "limit": "sınır tablosu satırı", "equation": "hesap denklemi", "text": "metin"}


@dataclass
class OutlineEntry:
    ref: str                                         # "o12" (modelin başvurduğu kimlik)
    page: int                                        # 0 tabanlı
    kind: str                                        # heading | figure | table | pin_table
    text: str
    box: tuple[float, float, float, float] | None = None
    line: int = -1                                   # sayfadaki satır sırası (_page_lines)


@dataclass
class PlanItem:
    kind: str
    ref: str | None = None                           # haritadaki madde
    pins: list[str] = field(default_factory=list)    # parça pin numaraları
    terms: list[str] = field(default_factory=list)   # PDF'te aranacak İngilizce ifadeler
    why: str = ""                                    # neden bakılmalı (Türkçe)


@dataclass
class EvidencePlan:
    refdes: str
    understanding: str = ""                          # modelin bulguyu anlayışı (Türkçe)
    items: list[PlanItem] = field(default_factory=list)
    none_reason: str = ""                            # datasheet'te bakılacak yer yoksa nedeni
    notes: list[str] = field(default_factory=list)   # doğrulamada atılanlar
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


SYSTEM_EVIDENCE_PLAN = """You are a senior electronics test-design engineer. A design-review finding about a part
is given, with the part's pins (number, datasheet name, net, function) and an OUTLINE of the part's datasheet PDF
(each row: id, page, kind, text; kinds: heading, figure, table, pin_table). First understand the finding: what
claim must the datasheet support or refute? Then choose the places in the datasheet that a reviewer must see to
judge this finding, ONLY from the outline (use the outline ids exactly). Typical choices:
- pin_description: the pin-description table rows of the pins the finding is about (list their pin numbers in
  "pins"; use the pin_table row of the outline as "ref" if present);
- application_note: a section that tells how to use/connect/terminate/decouple (e.g. "Unused Inputs",
  "Grounding", "Layout", "Applications Information", "Decoupling");
- figure: a typical application / connection diagram or block diagram that shows the relevant connection;
- table / limit / equation: a value table, a limits row (absolute max, recommended operating) or a design
  equation, when the finding is about a value or a limit.
Choose only places that are directly relevant; at most 4 items, most important first. If nothing in the outline
can support or refute the finding, return no items and say why in "none_reason". Also give 1-4 short English
search phrases per item in "terms" (words that should appear in that place, e.g. "unused", "tie to AGND").
Return ONLY JSON: {"understanding": "<Turkish, 1-2 sentences: what the finding claims and what must be checked
in the datasheet>", "items": [{"kind": "pin_description|application_note|figure|table|limit|equation|text",
"ref": "<outline id or null>", "pins": ["<pin number>"], "terms": ["..."], "why": "<Turkish, one sentence>"}],
"none_reason": "<Turkish or null>"}. All text values in Turkish except "terms"."""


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


def validate_plan(obj, outline: list[OutlineEntry], view, refdes: str) -> EvidencePlan:
    """Modelin planını kodla doğrular: haritada olmayan kimlik, parçada olmayan pin, bilinmeyen tür atılır."""
    plan = EvidencePlan(refdes)
    if not isinstance(obj, dict):
        plan.error = "plan nesne değil"
        return plan
    plan.understanding = _clean(str(obj.get("understanding") or ""))
    plan.none_reason = _clean(str(obj.get("none_reason") or "")) if obj.get("none_reason") else ""
    refs = {e.ref: e for e in outline}
    pins = _pin_lookup(view, refdes)
    raw_items = obj.get("items") if isinstance(obj.get("items"), list) else []
    for it in raw_items[:6]:
        if not isinstance(it, dict):
            continue
        kind = str(it.get("kind") or "").strip().lower()
        if kind not in PLAN_KINDS:
            plan.notes.append(f"bilinmeyen tür atıldı: {kind or '(boş)'}")
            continue
        ref = str(it.get("ref") or "").strip() or None
        if ref is not None and ref not in refs:
            plan.notes.append(f"haritada olmayan yer atıldı: {ref}")
            ref = None
        got = []
        for p in it.get("pins") or []:
            num = pins.get(str(p).strip().upper())
            if num is None:
                plan.notes.append(f"{refdes}'te olmayan pin atıldı: {p}")
            elif num not in got:
                got.append(num)
        terms = [_clean(str(t))[:60] for t in (it.get("terms") or []) if _clean(str(t))][:4]
        item = PlanItem(kind, ref, got, terms, _clean(str(it.get("why") or "")))
        if kind == "pin_description" and not got:
            plan.notes.append("pinsiz pin açıklaması atıldı")
            continue
        if kind != "pin_description" and ref is None and not terms:
            plan.notes.append(f"yeri ve arama ifadesi olmayan {KIND_TR[kind]} atıldı")
            continue
        plan.items.append(item)
    plan.items = plan.items[:4]
    return plan


def plan_evidence(client, finding: str, view, refdes: str, mpn: str, outline: list[OutlineEntry],
                  attempts: int = 2) -> EvidencePlan:
    """Modelden bulgu için datasheet arama planı ister (geçersiz cevapta bir düzeltme turu)."""
    from .llm.client import parse_json_response
    rows, cut = outline_payload(outline)
    payload = {"finding": finding, "part": f"{refdes} ({mpn})", "pins": part_pins_payload(view, refdes),
               "outline": rows}
    if cut:
        payload["outline_note"] = "outline truncated (too long)"
    messages = [{"role": "system", "content": SYSTEM_EVIDENCE_PLAN},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]
    plan = EvidencePlan(refdes, error="cevap alınamadı")
    for k in range(attempts):
        try:
            res = client.chat(messages, json_mode=True)
            obj = parse_json_response(res.content or "")
        except Exception as exc:  # noqa: BLE001 - plan alınamazsa kesit eklenmez
            plan = EvidencePlan(refdes, error=f"{type(exc).__name__}: {exc}")
            messages = messages[:2] + [{"role": "user", "content": "Return ONLY the JSON object described."}]
            continue
        plan = validate_plan(obj, outline, view, refdes)
        if plan.items or plan.none_reason or k == attempts - 1:
            return plan
        messages = messages[:2] + [
            {"role": "assistant", "content": res.content or ""},
            {"role": "user", "content": "No valid item. Use only outline ids from the list and pin numbers of the "
                                        "part; or set none_reason. Problems: " + "; ".join(plan.notes[:6])}]
    return plan


def plan_text(plan: EvidencePlan, outline: list[OutlineEntry]) -> str:
    """Planın okunur özeti (günlük/deneme için)."""
    refs = {e.ref: e for e in outline}
    out = [f"{plan.refdes}: {plan.understanding}"]
    for it in plan.items:
        where = refs.get(it.ref)
        loc = f"s.{where.page + 1} «{where.text}»" if where else "(yer yok)"
        pins = f" pin {', '.join(it.pins)}" if it.pins else ""
        out.append(f"  - {KIND_TR[it.kind]}{pins}: {loc}; ara: {', '.join(it.terms) or '-'} — {it.why}")
    if plan.none_reason:
        out.append(f"  (yer yok: {plan.none_reason})")
    for n in plan.notes:
        out.append(f"  ! {n}")
    if plan.error:
        out.append(f"  ! hata: {plan.error}")
    return "\n".join(out)


__all__ = ["OutlineEntry", "PlanItem", "EvidencePlan", "pdf_outline", "outline_payload", "plan_evidence",
           "validate_plan", "plan_text", "SYSTEM_EVIDENCE_PLAN", "fold"]
