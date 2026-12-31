"""Tasarım kontrolü (7. ekran; kullanıcı isteği ve kararları 2026-12-07).

Kullanıcının tasarım gözden geçirme listesindeki her soru kart bilgi JSON'u (``merged_best.json`` /
``modelN.json``) üzerinden cevaplanır. JSON bağlantıları (pin-net), rayları, blokları, datasheet özelliklerini,
kod çözümlemelerini ve test erişimini taşır; aynı kartın netlist'i yüklüyse netlist sorunları ve ``part_number``
da kullanılır.

Soru türleri:
- ``code``: kod kesin olarak cevaplar (model yok).
- ``hybrid``: kod bulguları ve kanıtı toplar, sonucu ve gerekçeyi model yazar.
- ``model``: kod yalnız kanıtı toplar, model değerlendirir.
- ``none``: netlist'ten cevaplanamaz (Değerlendirilemedi, elle kontrol).

Model çağrıları blok bazındadır (karar 3a): her blok için o bloğa ait kanıtı olan sorular ve kanıt gider; kart
geneli sorular "KART" çağrısında sorulur. Çağrı bütçeyi aşarsa sorular / kanıtlar parçalara bölünür. Bilinmeyen
bilgi uydurulmaz: veri yoksa sonuç "degerlendirilemedi" olur ve nedeni yazılır.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from .circuit import format_ohm, parse_capacitance, parse_resistance
from .text import fold, natural_key, norm_token, refdes_prefix
import functools

from .lang import T, is_en, settings_lang, use_lang, wrap

OK, BAD, PARTIAL, UNKNOWN, PENDING = "uygun", "uygun_degil", "kismen", "degerlendirilemedi", "model_bekliyor"
STATUSES = (OK, BAD, PARTIAL, UNKNOWN)
STATUS_LABELS = {OK: "Uygun", BAD: "Uygun değil", PARTIAL: "Kısmen", UNKNOWN: "Değerlendirilemedi",
                 PENDING: "Model bekliyor"}
# İngilizce rapor (kullanıcı isteği, 2026-12-22)
STATUS_LABELS_EN = {OK: "Compliant", BAD: "Not compliant", PARTIAL: "Partially", UNKNOWN: "Not evaluated",
                    PENDING: "Waiting for model"}
SOURCE_LABELS = {"code": "Kod", "hybrid": "Kod + model", "model": "Model", "none": "Veri yok"}
CARD = "KART"
MAX_FINDINGS = 80
MAX_EVIDENCE = 120

GROUPS = ["İsimlendirme", "ERC ve kütüphane", "Konnektörler", "Güç", "Sinyal ve lojik", "FPGA / MCU / analog",
          "Test erişimi", "Ek sorular"]


@dataclass(frozen=True)
class Question:
    qid: str
    group: str
    text: str
    method: str          # code | hybrid | model | none
    # Excel soru listesinden (kullanıcı kararı, 2026-12-08); yerleşik sorularda boş.
    criticality: str = ""
    how_to_check: str = ""
    good_example: str = ""
    bad_example: str = ""
    brs: bool = False    # "BRS Bağımlı Kurallar" Evet: BRS dosyasıyla değerlendirilir (2026-12-09)


QUESTIONS: list[Question] = [
    Question("Q01", "İsimlendirme", "Sinyal isimleri işlevsel özelliği tanımlıyor, kısa ve doküman genelinde aynı dilde mi?", "model"),
    Question("Q02", "İsimlendirme", "RS-232, RS-422, UART, I2C, SPI gibi hatlar doküman genelinde tutarlı isimlendirilmiş mi?", "hybrid"),
    Question("Q03", "İsimlendirme", "Güç hatları doküman genelinde tutarlı isimlendirilmiş mi?", "code"),
    Question("Q04", "İsimlendirme", "Diferansiyel çiftler _P/_N veya _H/_L son ekleriyle isimlendirilmiş mi?", "code"),
    Question("Q05", "İsimlendirme", "Bileşen isimleri Ek-A'daki ön eklerle (R, C, L, U, J, TP vb.) ve doküman genelinde tutarlı mı?", "code"),
    Question("Q06", "İsimlendirme", "Referanslar devre bloklarına göre mantıksal sırayla mı verilmiş (U01, R0101, C0101; IC olmayan bloklarda TVS0301 gibi)?", "code"),
    Question("Q07", "ERC ve kütüphane", "ERC/netlist raporu temiz mi? Referans tanımlayıcılar tekil mi, bağlantısız pin veya tek pinli net var mı?", "code"),
    Question("Q08", "ERC ve kütüphane", "Tasarımda kullanılan tüm bileşenler merkezi kütüphanede tanımlı mı ve her bileşen için kendi modeli mi kullanılmış?", "code"),
    Question("Q09", "ERC ve kütüphane", "Bağlantı yapılmamış pinler \"NC\" olarak işaretlenmiş mi?", "code"),
    Question("Q10", "ERC ve kütüphane", "Özellikle yeni/değiştirilmiş kütüphane parçalarında sembol pin numaraları ve kutuplu parçaların yönü datasheet ile aynı mı?", "code"),
    Question("Q11", "Konnektörler", "Güç pinleri dönüşlerinin yanında, diferansiyel çiftler yan yana, hızlı sinyaller toprak yanında mı?", "code"),
    Question("Q12", "Konnektörler", "Programlanabilir her eleman (FPGA, MCU, CPLD) için programlama/debug konnektörü var mı?", "code"),
    Question("Q13", "Konnektörler", "Kart dışına çıkan pinlerde ESD/aşırı gerilim koruması var mı?", "code"),
    Question("Q14", "Konnektörler", "Güç ve dönüş pinleri yük akımını konnektörün izin verdiği değerle taşıyor mu?", "model"),
    Question("Q15", "Konnektörler", "Konnektör gövdesi (shell) ve kablo shield'i şasiye nasıl bağlanıyor?", "code"),
    Question("Q16", "Konnektörler", "Konnektörün hız kapasitesi ve kontak empedansı, konektöre çıkan yüksek hızlı hatlar için uygun mu?", "hybrid"),
    Question("Q17", "Güç", "Elektriksel yalıtım varsa yalıtılmış bölümlerin toprakları ayrı ve uygun isimlendirilmiş mi?", "code"),
    Question("Q18", "Güç", "Güç girişinde ters polarite, sigorta veya akım sınırlama var mı?", "code"),
    Question("Q19", "Güç", "Kart dışına çıkarılan güç hatlarına kısa devre koruması konmuş mu?", "code"),
    Question("Q20", "Güç", "Regülatör kapasiteleri toplam yük + derating payını karşılıyor mu?", "model"),
    Question("Q21", "Güç", "FPGA/işlemci için gereken açılış sırası ve rampa süreleri sağlanıyor mu?", "model"),
    Question("Q22", "Güç", "Her entegrenin güç pininde datasheet'e uygun dekuplaj kondansatörü var mı?", "hybrid"),
    Question("Q23", "Güç", "Ayarlanabilir regülatörlerde geri besleme dirençleriyle hesaplanan çıkış, yükün gerilim aralığında mı?", "code"),
    Question("Q24", "Güç", "Regülatörlerin güç kaybı, en yüksek ortam sıcaklığında paket sınırı içinde mi?", "model"),
    Question("Q25", "Güç", "Entegrelere uygulanan besleme gerilimleri, datasheet'te önerilen çalışma aralığında mı?", "code"),
    Question("Q26", "Güç", "Regülatörlere uygulanan giriş gerilimi; sıcaklık, çıkış akımı ve transient dahil tüm çalışma koşullarında datasheet aralığında mı?", "hybrid"),
    Question("Q27", "Güç", "Tüm anahtarlamalı güç çeviricilerinin girişine yeterli giriş filtresi (EMI, ripple, transient) eklenmiş mi?", "hybrid"),
    Question("Q28", "Sinyal ve lojik", "Tüm işaretler için VOH_MIN yeterince yüksek, VIH_MIN yeterince düşük mü?", "model"),
    Question("Q29", "Sinyal ve lojik", "Çıkışların akım sürme ve soğurma yetenekleri yeterli mi?", "model"),
    Question("Q30", "Sinyal ve lojik", "Yüksek hızlı, haberleşme ve video hatlarının (RS-422, SDI, LVDS, CAN) terminasyon gereksinimleri karşılanmış mı?", "code"),
    Question("Q31", "Sinyal ve lojik", "Hızlı sinyallerde buffer, cable driver, seri direnç kullanımı değerlendirilmiş mi?", "model"),
    Question("Q32", "Sinyal ve lojik", "Açık kollektör/açık drenaj hatlarında (I2C, reset, interrupt) pull-up var ve değeri uygun mu?", "code"),
    Question("Q33", "Sinyal ve lojik", "Kullanılmayan CMOS giriş pinlerine pull-up/pull-down direnci takılmış mı?", "code"),
    Question("Q34", "Sinyal ve lojik", "Konfigürasyon/kontrol pinleri güç veya toprak hatlarına direnç üzerinden bağlanmış mı?", "code"),
    Question("Q35", "Sinyal ve lojik", "I2C cihaz adresleri çakışmasız ve BRS'de listelenmiş mi?", "hybrid"),
    Question("Q36", "FPGA / MCU / analog", "FPGA/MCU I/O bank gerilimleri, o bankta kullanılan arayüz standartlarıyla uyumlu mu?", "model"),
    Question("Q37", "FPGA / MCU / analog", "FPGA/MCU pinleri reset ve konfigürasyon sırasında dış devreleri tehlikeli duruma sokmuyor mu?", "model"),
    Question("Q38", "FPGA / MCU / analog", "Diferansiyel veya çok noktalı hatlarda hat boşta ya da kopukken alıcı çıkışı tanımlı mı?", "code"),
    Question("Q39", "FPGA / MCU / analog", "FPGA pin ataması; bank, I/O standardı, clock, transceiver ve güç pinleri açısından uygun mu?", "model"),
    Question("Q40", "FPGA / MCU / analog", "Op-amp'lerin common-mode aralığı, slew rate, offset, bias current ve gürültü değerleri tasarım kriterlerine uygun mu?", "model"),
    Question("Q41", "FPGA / MCU / analog", "Çoklu paketli bileşenlerde kullanılmayan kapı/kanal/pinler uygun şekilde termine edilmiş mi?", "code"),
    Question("Q42", "FPGA / MCU / analog", "Bileşenlerin gerilim, akım ve güç değerleri derating kuralına göre pay bırakıyor mu?", "code"),
    Question("Q43", "Test erişimi", "Her güç rayı ve dönüşü için test noktası var mı?", "code"),
    Question("Q44", "Test erişimi", "Kritik sinyaller (saat, reset, PG, haberleşme) için test noktası var mı?", "code"),
    Question("Q45", "Test erişimi", "Test noktaları anlamlı isim ve referansla etiketlenmiş mi?", "code"),
    Question("Q46", "Test erişimi", "JTAG zinciri sırası, TDI/TDO yönü, TMS/TRST pull'ları ve seviye uyumu doğru mu; BSDL dosyaları mevcut mu?", "code"),
    Question("Q47", "Test erişimi", "Güç raylarının akımı ölçülebiliyor veya ray ayrılabiliyor mu (0 Ω link, düşük değerli şönt, jumper)?", "code"),
    Question("Q48", "Test erişimi", "Test point kullanılan hatlarda, ölçüm sırasında yanlış kısa devre riskini azaltmak için 10 kΩ seri direnç kullanılmış mı?", "code"),
]


def active_questions(settings) -> list[Question]:
    """Ayarlara göre soru listesi: kapatılanlar çıkar, değiştirilen metinler uygulanır, ek sorular eklenir."""
    disabled = {q.strip().upper() for q in getattr(settings, "disabled_questions", []) or []}
    texts = {}
    for line in getattr(settings, "question_texts", []) or []:
        key, sep, text = str(line).partition("=")
        if sep and text.strip():
            texts[key.strip().upper()] = text.strip()
    out = []
    for q in QUESTIONS:
        if q.qid in disabled:
            continue
        text = texts.get(q.qid, q.text)
        out.append(Question(q.qid, q.group, text, q.method))
    for i, text in enumerate(getattr(settings, "custom_questions", []) or [], start=1):
        qid = f"E{i:02d}"
        if text.strip() and qid not in disabled:
            out.append(Question(qid, "Ek sorular", text.strip(), "model"))
    return out


def excel_questions(settings) -> list[Question]:
    """Excel'den yüklenen soru listesi (tek kaynak): numara satır sırasından, işareti kaldırılanlar çıkar."""
    from .question_sheet import question_key
    unchecked = set(getattr(settings, "unchecked_questions", []) or [])
    rows = getattr(settings, "question_list", []) or []
    width = max(2, len(str(len(rows))))
    out = []
    for i, row in enumerate(rows, start=1):
        text = (row.get("question") or "").strip()
        if not text or question_key(text) in unchecked:
            continue
        out.append(Question(f"Q{i:0{width}d}", (row.get("category") or "").strip() or "Diğer", text, "model",
                            row.get("criticality") or "", row.get("how_to_check") or "",
                            row.get("good_example") or "", row.get("bad_example") or "",
                            (row.get("brs") or "") == "Evet"))
    return out


def review_questions(settings) -> list[Question]:
    """Tüm sorular modelle yönteminin soruları: Excel listesi yüklüyse o (arayüz yalnız bunu kullanır), değilse
    kütüphanenin yerleşik listesi (testler ve arayüzsüz kullanım)."""
    if getattr(settings, "question_list", None):
        return excel_questions(settings)
    return active_questions(settings)


@dataclass
class Finding:
    text: str
    refs: list[str] = field(default_factory=list)
    block_id: str | None = None
    source: str = "code"     # code | model
    # Kartın işlevini etkiler mi (kullanıcı isteği, 2026-12-16; model karar verir, None: belirtilmedi)
    affects_function: bool | None = None
    impact: str = ""


@dataclass
class Answer:
    qid: str
    group: str
    question: str
    method: str
    status: str = UNKNOWN
    summary: str = ""
    findings: list[Finding] = field(default_factory=list)
    source: str = "code"
    model_notes: list[str] = field(default_factory=list)
    evidence: list[dict] = field(default_factory=list)       # modele giden kanıt (dosyaya sayısı yazılır)
    criticality: str = ""                                    # Excel listesinden ("Hata/Yüksek"…)
    how_to_check: str = ""
    brs: bool = False                                        # BRS'ye bağımlı soru
    brs_refs: list[str] = field(default_factory=list)        # cevabın dayandığı BRS maddeleri (kimlik, kod doğruladı)
    # Modelin etiketi (kullanıcı kararı, 2026-12-22): uygun değil / kısmen cevapta "kritik" | "warning" | "tavsiye".
    # Gruplama ``answer_label`` ile: Excel türü Tavsiye ise her zaman tavsiye, Hata ise model kritik/warning seçer.
    label: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        d["status_label"] = STATUS_LABELS.get(self.status, self.status)
        d["result_label"] = answer_label(self)
        d["evidence_count"] = len(self.evidence)
        d.pop("evidence")
        return d


@dataclass
class Issue:
    """Sorular dışındaki uyumsuzluk (kullanıcı isteği, 2026-12-07: modelN.json'daki discrepancies gibi). Kaynak:
    ``model`` (tüm sorular modelle yönteminde modelin kendi bulduğu) ya da ``analiz`` (analiz dosyasının
    uyumsuzluk kaydı ve modelin kararı)."""
    iid: str
    kind: str
    text: str
    refs: list[str] = field(default_factory=list)
    block_id: str | None = None
    datasheet_claim: str = ""
    netlist_evidence: str = ""
    reasoning: str = ""
    severity: str | None = None       # low | medium | high
    source: str = "model"
    affects_function: bool | None = None   # kartın işlevini etkiler mi (model kararı; None: belirtilmedi)
    impact: str = ""                       # etkilenen işlev ve nasıl

    def to_dict(self) -> dict:
        return asdict(self)


SEVERITY_LABELS = {"high": "Yüksek", "medium": "Orta", "low": "Düşük", None: "-"}
SEVERITY_LABELS_EN = {"high": "High", "medium": "Medium", "low": "Low", None: "-"}


def status_label(key, default=None) -> str:
    """Sonucun seçili dildeki adı (bkz. ``lang``)."""
    labels = STATUS_LABELS_EN if is_en() else STATUS_LABELS
    return labels.get(key, key if default is None else default)


def severity_label(key, default=None) -> str:
    labels = SEVERITY_LABELS_EN if is_en() else SEVERITY_LABELS
    return labels.get(key, key if default is None else default)


_CLASS_WORDS_EN = {"hata": "Error", "tavsiye": "Recommendation", "yuksek": "High", "orta": "Medium",
                   "dusuk": "Low", "kritik": "High", "sinifsiz": "Unclassified"}


def class_label(text) -> str:
    """Kritiklik ("Hata/Yüksek", "Sınıfsız") seçili dilde: İngilizcede "Error/High"."""
    text = str(text or "")
    if not is_en():
        return text
    return "/".join(_CLASS_WORDS_EN.get(fold(w).strip(), w.strip()) for w in text.split("/"))
ISSUE_GROUP = "Sorular dışı uyumsuzluk"


UNCLASSIFIED = "Sınıfsız"
CLASS_ORDER = [f"{k}/{lv}" for k in ("Hata", "Tavsiye") for lv in ("Yüksek", "Orta", "Düşük")]


# Checklist sonuçlarının grupları (kullanıcı kararı, 2026-12-22): Kritik, Warning, Tavsiye.
CRITICAL, WARNING, ADVICE = "kritik", "warning", "tavsiye"
LABELS = (CRITICAL, WARNING, ADVICE)
LABEL_TITLES = {CRITICAL: ("Kritik", "Critical"), WARNING: ("Warning", "Warning"),
                ADVICE: ("Tavsiye", "Recommendation")}
_LABEL_WORDS = {"kritik": CRITICAL, "critical": CRITICAL, "warning": WARNING, "uyari": WARNING, "warn": WARNING,
                "tavsiye": ADVICE, "recommendation": ADVICE, "advice": ADVICE, "oneri": ADVICE}
_LABEL_RANK = {CRITICAL: 3, WARNING: 2, ADVICE: 1, "": 0}


def parse_label(v) -> str:
    """Modelin yazdığı etiket ("Kritik", "critical", "uyarı"…) → kritik | warning | tavsiye; tanınmazsa ""."""
    return _LABEL_WORDS.get(fold(str(v or "")).strip(), "")


def worst_label(labels) -> str:
    return max(labels, key=lambda x: _LABEL_RANK.get(x, 0), default="")


def label_title(key: str) -> str:
    tr, en = LABEL_TITLES.get(key, (key, key))
    return en if is_en() else tr


def answer_label(a) -> str:
    """Uygun değil / kısmen cevabın grubu (kullanıcı kararı, 2026-12-22, seçenek B): Excel türü "Tavsiye" ise
    tavsiye; "Hata" ise modelin seçtiği kritik/warning (model tavsiye dediyse warning; etiket yoksa — eski
    dosya — Excel düzeyi Yüksek ise kritik, değilse warning); türü boşsa modelin etiketi (yoksa warning).
    Diğer sonuçlarda ""."""
    if a.status not in (BAD, PARTIAL):
        return ""
    from .question_sheet import parse_criticality
    kind, level, _ok = parse_criticality(a.criticality)
    label = parse_label(a.label)
    if kind == "Tavsiye":
        return ADVICE
    if kind == "Hata":
        if label in (CRITICAL, WARNING):
            return label
        if label == ADVICE:
            return WARNING
        return CRITICAL if level == "Yüksek" else WARNING
    return label or WARNING


def answer_class(a) -> str:
    """Sorunun sınıfı ("Hata/Yüksek"…); tür ya da düzey eksikse "Sınıfsız"."""
    from .question_sheet import format_criticality, parse_criticality
    kind, level, _ok = parse_criticality(a.criticality)
    label = format_criticality(kind, level)
    return label if label in CLASS_ORDER else UNCLASSIFIED


@dataclass
class ReviewResult:
    answers: list[Answer]
    board_name: str = ""
    source: str = ""
    model: str | None = None
    notes: list[str] = field(default_factory=list)
    calls: int = 0
    issues: list[Issue] = field(default_factory=list)
    netlist_hash: str = ""     # soru-cevapta analiz dosyasıyla aynı kart mı (2026-12-17)
    brs: dict = field(default_factory=dict)   # kullanılan BRS: dosya, bölümler, maddeler (kimlik → metin)

    def counts(self) -> dict[str, int]:
        c = defaultdict(int)
        for a in self.answers:
            c[a.status] += 1
        return dict(c)

    def labelled(self) -> list[tuple[str, list[Answer]]]:
        """Checklist sonuçları (kullanıcı kararı, 2026-12-22): uygun değil / kısmen sorular Kritik, Warning,
        Tavsiye gruplarında (grup içinde önce uygun değil, sonra kısmen; soru sırası korunur)."""
        groups: dict[str, list[Answer]] = {k: [] for k in LABELS}
        for a in self.answers:
            k = answer_label(a)
            if k:
                groups[k].append(a)
        for items in groups.values():
            items.sort(key=lambda a: a.status != BAD)
        return [(k, items) for k, items in groups.items() if items]

    def classified(self) -> list[tuple[str, list[Answer]]]:
        """Uygun değil / kısmen çıkan sorular kritikliğe göre (kullanıcı isteği, 2026-12-09; düzeyler
        2026-12-14): Hata/Yüksek, Hata/Orta, Hata/Düşük, Tavsiye/Yüksek … ; kritikliği eksik olanlar en sonda "Sınıfsız"."""
        groups: dict[str, list[Answer]] = {label: [] for label in CLASS_ORDER}
        for a in self.answers:
            if a.status in (BAD, PARTIAL):
                label = answer_class(a)
                groups.setdefault(label, []).append(a)
        return [(label, items) for label, items in groups.items() if items]

    def functional_impacts(self) -> list[dict]:
        """Modelin kartın işlevini etkiler dediği bulgular (kullanıcı isteği, 2026-12-16): uygun değil / kısmen
        sorulardaki bulgular ve sorular dışı uyumsuzluklar."""
        out = []
        for a in self.answers:
            if a.status not in (BAD, PARTIAL):
                continue
            for k, f in enumerate(a.findings, 1):
                if f.affects_function:
                    out.append({"id": a.qid, "finding": k, "kind": "question", "block_id": f.block_id,
                                "impact": f.impact, "text": f.text, "refs": list(f.refs), "status": a.status,
                                "criticality": a.criticality})
        for i in self.issues:
            if i.affects_function:
                out.append({"id": i.iid, "finding": None, "kind": "issue", "block_id": i.block_id, "impact": i.impact,
                            "text": i.text, "refs": list(i.refs), "severity": i.severity})
        return out

    def to_dict(self) -> dict:
        return {"board": self.board_name, "netlist_hash": self.netlist_hash, "source": self.source,
                "model": self.model, "model_calls": self.calls,
                "counts": self.counts(), "notes": self.notes,
                "classified": {label: [a.qid for a in items] for label, items in self.classified()},
                "labelled": {k: [a.qid for a in items] for k, items in self.labelled()}, "answers": [a.to_dict() for a in self.answers],
                "other_issues": [i.to_dict() for i in self.issues],
                "functional_impacts": self.functional_impacts(), "brs": self.brs}

    def brs_lines(self, a: "Answer", max_text: int | None = 300) -> list[str]:
        """Cevabın dayandığı BRS maddeleri: "ID – metin" (BRS yüklü değilse ya da madde yoksa boş)."""
        items = (self.brs or {}).get("items") or {}
        out = []
        for rid in a.brs_refs:
            item = items.get(rid) or {}
            # tablo satırları " / " ile ayrılır (tek satıra sıkışmasın); resim tablo işaretlenir
            text = " / ".join(" ".join(x.split()) for x in str(item.get("text") or "").split("\n") if x.strip())
            if item.get("images"):
                text += T(" [görsel tablo/şekil]", " [image table/figure]")
            if max_text and len(text) > max_text:
                text = text[:max_text] + " …"
            out.append(f"{rid} – {text}" if text else rid)
        return out


# --------------------------------------------------------------------------------------------------------------
# Kart görünümü
# --------------------------------------------------------------------------------------------------------------

_SUPPLY_PIN = re.compile(r"^(V(CC|DD|EE|SS|IN|S|BAT|IO|CCO|CCIO|DDIO|CCINT|CCAUX|DDA|DDQ|CC_?\w*|DD_?\w*)\d*|"
                         r"[AD]?V(CC|DD)\w*|V[+-]|PVIN|AVIN|GND\w*|[AD]GND|PGND|VSS\w*|EP)$", re.IGNORECASE)
_NC_NAMES = {"NC", "N.C.", "N/C", "DNC", "NIC"}
_AUTO_NET = re.compile(r"^(N\$\d+|NET-?\(|NET\d+|N\d{3,}|UNNAMED|\$)", re.IGNORECASE)
_PROGRAMMABLE = ("fpga", "cpld", "mcu", "microcontroller", "mikrodenetleyici", "mikroislemci", "microprocessor",
                 "islemci", "processor", "dsp", "soc", "pld", "arm cortex", "stm32", "pic1", "pic3", "atmega")
_JTAG = {"TCK", "TMS", "TDI", "TDO", "TRST", "NTRST", "TRST_N", "TRSTN"}
_DEBUG = _JTAG | {"SWDIO", "SWCLK", "SWO", "PGC", "PGD", "PGEC", "PGED", "MCLR", "NRST", "RESET_N", "ICSPCLK",
                  "ICSPDAT", "PROGRAM_B", "PROG_B", "DONE", "INIT_B", "CCLK", "SPI_CLK", "TCLK", "UPDI", "PDI"}
_SWITCHER_PINS = {"SW", "LX", "PH", "SW1", "SW2", "LX1", "LX2", "BOOT", "BST", "CB"}
_REG_WORDS = ("regulator", "regulat", "ldo", "dc/dc", "dc-dc", "dcdc", "buck", "boost", "converter", "donusturucu",
              "regulatoru", "inverter", "charge pump")
_ISOLATION_WORDS = ("isolat", "izole", "yalitim", "optocoupler", "opto", "galvanic", "iso77", "adum", "isow",
                    "isolated")
_OPEN_DRAIN_WORDS = ("open drain", "open-drain", "acik drenaj", "acik kollektor", "open collector", "open-collector",
                     "od cikis")
_FAILSAFE_WORDS = ("fail-safe", "failsafe", "fail safe", "hata korumali", "acik devre korumali")
_TRANSCEIVER_WORDS = ("rs-485", "rs485", "rs-422", "rs422", "can transceiver", "can bus", "lvds", "transceiver",
                      "line driver", "line receiver", "alici", "surucu")
_CONTROL_PIN = re.compile(r"^(N?EN\w*|ENABLE|SEL\d*|S\d|A\d|ADDR\d*|AD\d|CFG\d*|CONFIG\d*|MODE\d*|M\d|BOOT\d*|WP|"
                          r"N?SHDN|N?SD|N?OE|PS\d|SYNC|FREQ|RT|LE|N?CE|PGM)$", re.IGNORECASE)
_INPUT_TEXT = ("giris", "input", "lojik", "logic", "kontrol", "control", "enable", "secim", "select")
_OUTPUT_TEXT = ("cikis", "output")
_HS_NET = re.compile(r"(LVDS|USB|ETH|MDI|SGMII|PCIE|SATA|HDMI|SDI|MGT|GT[XHYP]|SERDES|DDR|CLK|MIPI|_?D[PM]\d*$)",
                     re.IGNORECASE)
_DIFF_SUFFIX = re.compile(r"^(?P<base>.+?)(?P<sep>[_\-]?)(?P<pol>P|N|H|L|\+|-|POS|NEG|DP|DM|DN)(?P<idx>\d*)$",
                          re.IGNORECASE)
_PAIR = {"P": "N", "N": "P", "H": "L", "L": "H", "+": "-", "-": "+", "POS": "NEG", "NEG": "POS", "DP": "DM",
         "DM": "DP", "DN": "DP"}
_V_RATING = re.compile(r"(?<![\d.])(\d+(?:[.,]\d+)?)\s*V(?:DC)?\b", re.IGNORECASE)
_W_RATING = re.compile(r"(?<![\d.])(\d+/\d+|\d+(?:[.,]\d+)?)\s*(m?)W\b", re.IGNORECASE)


def _net_short(net: str) -> str:
    return net.rstrip("/").rsplit("/", 1)[-1] if net else net


def _clean_pin_name(name) -> str:
    return str(name or "").strip().upper().replace(" ", "")


class BoardView:
    """Kart bilgi JSON'u üzerinden sorgular (dizili parçalar)."""

    def __init__(self, doc: dict, board=None, settings=None) -> None:
        self.doc = doc
        self.settings = settings
        self.comps: dict[str, dict] = {c["refdes"]: c for c in doc.get("components", [])
                                       if isinstance(c, dict) and c.get("refdes")}
        self.refdes = set(self.comps)
        self.pop = {r for r, c in self.comps.items() if c.get("populated", True) is not False}
        self.rails = {r["net"]: r for r in doc.get("verified_rails", []) if isinstance(r, dict) and r.get("net")}
        self.grounds = {n for n, r in self.rails.items() if r.get("type") == "ground"}
        self.members: dict[str, list[tuple[str, str]]] = defaultdict(list)
        self.all_members: dict[str, list[tuple[str, str]]] = defaultdict(list)
        self.unconnected: list[tuple[str, str]] = []
        for r, c in sorted(self.comps.items(), key=lambda kv: natural_key(kv[0])):
            for p in c.get("pins") or []:
                n, pin = p.get("net"), str(p.get("pin"))
                if not n:
                    if r in self.pop:
                        self.unconnected.append((r, pin))
                    continue
                self.all_members[n].append((r, pin))
                if r in self.pop:
                    self.members[n].append((r, pin))
        self.blocks = {b.get("block_id"): b for b in doc.get("blocks", []) if isinstance(b, dict)}
        self.block_of = {r: c.get("block_id") for r, c in self.comps.items()}
        self.tk = doc.get("test_knowledge") or {}
        self.board = board if same_board(doc, board) else None
        # Besleme kondansatörleri (kullanıcı kararı, 2026-12-18): ray → paralel kondansatörler ve şematikte
        # entegrenin yanında çizilenler (``schematic_decoupling.decoupling_map``; şematik seçilmediyse boş).
        self.decoupling: dict[str, dict[str, list[str]]] = {}
        self._rail_caps: dict[str, list[str]] | None = None

    # --- parça bilgisi --------------------------------------------------------------------------------------
    def cat(self, r: str) -> str:
        return (self.comps.get(r) or {}).get("category") or ""

    def tok(self, r: str) -> str:
        return norm_token((self.comps.get(r) or {}).get("type") or "")

    def text(self, r: str) -> str:
        c = self.comps.get(r) or {}
        return fold(" ".join(str(c.get(k) or "") for k in ("type", "description", "mpn", "datasheet_purpose")))

    def kind(self, r: str) -> str:
        t, pre, cat = self.tok(r), refdes_prefix(r), self.cat(r)
        if cat == "ic":
            return "ic"
        if cat == "connector":
            return "connector"
        if cat == "test_point":
            return "tp"
        if "array" in t or "network" in t:
            return "rarray"
        rules = (("tvs", "tvs"), ("zener", "zener"), ("schottky", "diode"), ("diode", "diode"), ("led", "led"),
                 ("ferrite", "ferrite"), ("bead", "ferrite"), ("inductor", "inductor"), ("choke", "inductor"),
                 ("fuse", "fuse"), ("ptc", "fuse"), ("mosfet", "mosfet"), ("transistor", "transistor"),
                 ("bjt", "transistor"), ("jumper", "jumper"), ("capacitor", "capacitor"), ("resistor", "resistor"),
                 ("crystal", "crystal"), ("relay", "relay"), ("varistor", "tvs"))
        for word, k in rules:
            if word in t:
                return k
        by_prefix = {"R": "resistor", "C": "capacitor", "L": "inductor", "IND": "inductor", "FB": "ferrite",
                     "F": "fuse", "TVS": "tvs", "ZD": "zener", "D": "diode", "LED": "led", "Q": "transistor",
                     "TR": "transistor", "JP": "jumper", "Y": "crystal", "K": "connector", "REL": "relay",
                     "RLY": "relay", "RV": "tvs"}
        return by_prefix.get(pre, cat or "other")

    def is_resistor(self, r: str) -> bool:
        return self.kind(r) == "resistor"

    def ohm(self, r: str) -> float | None:
        c = self.comps.get(r) or {}
        return parse_resistance(c.get("value")) if c.get("value") else parse_resistance(c.get("description"))

    def farad(self, r: str) -> float | None:
        c = self.comps.get(r) or {}
        return parse_capacitance(c.get("value")) if c.get("value") else parse_capacitance(c.get("description"))

    def value_text(self, r: str) -> str:
        c = self.comps.get(r) or {}
        return str(c.get("value") or c.get("description") or "değer yok")

    def value_short(self, r: str) -> str | None:
        """Pasif değeri kısa: ``value`` yoksa tanımdan okunur (kullanıcı bildirimi, 2026-12-10: model tanımdaki
        direnç değerlerini görmeyip "direnç değerleri verilmemiş" dedi)."""
        c = self.comps.get(r) or {}
        if c.get("value"):
            return str(c["value"])
        nc = self.board.netlist.components.get(r) if self.board is not None else None
        if nc is not None and nc.value:                  # Girdi ekranındaki değer (aynı kartın netlist'i)
            return str(nc.value)
        k = self.kind(r)
        ohm = self.ohm(r) if k == "resistor" else None
        if ohm is not None:
            text = format_ohm(ohm)
            return text if text.endswith("Ω") else text + "Ω"
        if k == "capacitor" and self.farad(r) is not None:
            return format_farad(self.farad(r))
        return None

    def pin(self, r: str, pin: str) -> dict:
        for p in (self.comps.get(r) or {}).get("pins") or []:
            if str(p.get("pin")) == str(pin):
                return p
        return {}

    def ds_name(self, r: str, pin: str) -> str:
        return _clean_pin_name(self.pin(r, pin).get("datasheet_name"))

    def pin_text(self, r: str, pin: str) -> str:
        p = self.pin(r, pin)
        return fold(" ".join(str(p.get(k) or "") for k in ("datasheet_function", "datasheet_electrical",
                                                           "datasheet_connection", "datasheet_details")))

    def label(self, r: str, pin: str) -> str:
        name = self.ds_name(r, pin)
        return f"{r}.{pin}" + (f" ({name})" if name and name != str(pin) else "")

    def pins_of(self, r: str) -> list[tuple[str, str | None]]:
        return [(str(p.get("pin")), p.get("net")) for p in (self.comps.get(r) or {}).get("pins") or []]

    def nets_of(self, r: str) -> list[str]:
        return [n for _p, n in self.pins_of(r) if n]

    def ics(self) -> list[str]:
        return [r for r in self.sorted(self.pop) if self.cat(r) == "ic"]

    def connectors(self) -> list[str]:
        return [r for r in self.sorted(self.pop) if self.cat(r) == "connector"]

    def test_points(self) -> list[str]:
        return [r for r in self.sorted(self.pop) if self.cat(r) == "test_point"]

    @staticmethod
    def sorted(refs) -> list[str]:
        return sorted(refs, key=natural_key)

    # --- ray / net ------------------------------------------------------------------------------------------
    def rail_type(self, net: str | None) -> str | None:
        return (self.rails.get(net) or {}).get("type") if net else None

    def rail_v(self, net: str | None) -> float | None:
        v = (self.rails.get(net) or {}).get("nominal_voltage") if net else None
        return v if isinstance(v, (int, float)) else None

    def rail_caps(self) -> dict[str, list[str]]:
        if self._rail_caps is None:
            from .schematic_decoupling import rail_capacitors
            self._rail_caps = rail_capacitors(self)
        return self._rail_caps

    def is_rail(self, net: str | None) -> bool:
        return bool(net) and net in self.rails and self.rails[net].get("type") in (
            "positive_supply", "negative_supply", "ground")

    def others(self, net: str, skip: str | None = None) -> list[tuple[str, str]]:
        return [(r, p) for r, p in self.members.get(net, []) if r != skip]

    def two_pin_other(self, r: str, net: str) -> str | None:
        """İki bağlı pinli parçanın öbür ucundaki net (parça dizili değilse None)."""
        if r not in self.pop:
            return None
        nets = [n for _p, n in self.pins_of(r) if n]
        if len(nets) != 2 or net not in nets:
            return None
        return nets[1] if nets[0] == net else nets[0]

    def ic_supply_voltage(self, r: str) -> float | None:
        vs = [self.rail_v(n) for n in self.nets_of(r) if self.rail_type(n) == "positive_supply"]
        vs = [v for v in vs if v is not None]
        return max(vs) if vs else None

    def is_programmable(self, r: str) -> bool:
        if self.cat(r) != "ic":
            return False
        t = self.text(r)
        if any(w in t for w in _PROGRAMMABLE):
            return True
        names = {self.ds_name(r, p) for p, _n in self.pins_of(r)}
        return len(names & {"TCK", "TMS", "TDI", "TDO", "SWDIO", "SWCLK"}) >= 2

    def is_regulator(self, r: str) -> bool:
        c = self.comps.get(r) or {}
        return self.cat(r) == "ic" and (bool(c.get("regulator_analysis")) or any(w in self.text(r) for w in _REG_WORDS))

    def is_switcher(self, r: str) -> bool:
        if not self.is_regulator(r):
            return False
        names = {self.ds_name(r, p) for p, _n in self.pins_of(r)}
        t = self.text(r)
        return bool(names & _SWITCHER_PINS) or any(w in t for w in ("buck", "boost", "switching", "anahtarlamali",
                                                                    "dc/dc", "dc-dc", "dcdc", "step-down", "step-up"))

    def series_reach(self, net: str, kinds: set[str], max_hops: int = 3) -> list[tuple[str, list[str]]]:
        """Net'ten iki pinli ``kinds`` türü parçalar üzerinden ulaşılan net'ler: [(net, yol parçaları)]."""
        out, seen, frontier = [], {net}, [(net, [])]
        for _ in range(max_hops):
            nxt = []
            for cur, path in frontier:
                for r, _p in self.members.get(cur, []):
                    if r in path or self.kind(r) not in kinds:
                        continue
                    other = self.two_pin_other(r, cur)
                    if other and other not in seen:
                        seen.add(other)
                        out.append((other, path + [r]))
                        if not self.is_rail(other):
                            nxt.append((other, path + [r]))
            frontier = nxt
        return out

    def pull_resistors(self, net: str) -> list[tuple[str, str, float | None]]:
        """Net'i doğrudan bir raya bağlayan dirençler: [(refdes, ray, ohm)]."""
        out = []
        for r, _p in self.members.get(net, []):
            if self.is_resistor(r):
                other = self.two_pin_other(r, net)
                if other and self.is_rail(other):
                    out.append((r, other, self.ohm(r)))
        return out

    def critical_patterns(self) -> list[re.Pattern]:
        pats = []
        for frag in getattr(self.settings, "critical_signals", []) or []:
            try:
                pats.append(re.compile(rf"(^|[^A-Z0-9])({frag})", re.IGNORECASE))
            except re.error:
                continue
        return pats

    def is_critical(self, net: str) -> bool:
        name = _net_short(net).upper()
        return any(p.search(name) for p in self.critical_patterns())

    def signal_nets(self) -> list[str]:
        return sorted((n for n in self.members if not self.is_rail(n)), key=natural_key)

    def block_for_net(self, net: str) -> str | None:
        blocks = [self.block_of.get(r) for r, _p in self.members.get(net, []) if self.block_of.get(r)]
        if not blocks:
            return None
        return min(set(blocks), key=lambda b: (-blocks.count(b), natural_key(b)))   # eşitlikte ilk blok

    def brief(self, r: str) -> dict:
        c = self.comps.get(r) or {}
        out = {"refdes": r, "category": c.get("category"), "type": c.get("type"), "mpn": c.get("mpn"),
               "value": c.get("value"), "description": c.get("description")}
        return {k: v for k, v in out.items() if v not in (None, "")}

    def datasheet_brief(self, r: str) -> dict | None:
        c = self.comps.get(r) or {}
        if c.get("datasheet_status") != "found":
            return None
        out = {"refdes": r, "mpn": c.get("mpn"), "type": c.get("type"), "purpose": c.get("datasheet_purpose"),
               "specs": c.get("datasheet_specs")}
        if c.get("operating_limits"):
            out["operating_limits"] = c["operating_limits"]
        notes = c.get("datasheet_notes")
        if isinstance(notes, dict):
            keep = {k: v for k, v in notes.items() if re.search(r"test|mutlak|absolute|abs|thermal|isil", fold(k))}
            if keep:
                out["notes"] = keep
        return {k: v for k, v in out.items() if v not in (None, "", {}, [])}

    def pins_brief(self, r: str, only: set[str] | None = None) -> list[str]:
        out = []
        for p, n in self.pins_of(r):
            if only is not None and p not in only:
                continue
            name = self.ds_name(r, p)
            if n and self.is_rail(n):
                v = self.rail_v(n)
                conn = T("ray ", "rail ") + n + (f" ({v:g} V)" if v is not None else "")
            elif n:
                parts = [f"{x}.{q}" for x, q in self.others(n, r)][:8]
                conn = f"{n}: {', '.join(parts) or T('başka parça yok', 'no other part')}"
            else:
                conn = T("bağlantısız", "unconnected")
            out.append(f"{r}.{p}" + (f" ({name})" if name and name != p else "") + f" -> {conn}")
        return out


# --------------------------------------------------------------------------------------------------------------
# Kod kontrolleri
# --------------------------------------------------------------------------------------------------------------

def _cap(items: list, n: int = MAX_FINDINGS) -> tuple[list, int]:
    return items[:n], max(0, len(items) - n)


class _Checks:
    def __init__(self, view: BoardView, settings) -> None:
        self.v = view
        self.s = settings

    # yardımcı: sonucu kur
    def done(self, a: Answer, status: str, summary: str, findings: list[Finding] | None = None) -> Answer:
        a.status = status
        a.summary = summary
        items, extra = _cap(findings or [])
        a.findings = items
        if extra:
            a.findings.append(Finding(f"… ve {extra} bulgu daha (dosyada ilk {MAX_FINDINGS} gösterildi)."))
        return a

    def f(self, text: str, refs=(), block: str | None = None) -> Finding:
        refs = list(refs)
        if block is None and refs:
            block = self.v.block_of.get(refs[0].split(".")[0])
        return Finding(text, refs, block)

    # ---- İsimlendirme ----
    def Q01(self, a: Answer) -> Answer:
        v = self.v
        nets = v.signal_nets()
        auto = [n for n in nets if _AUTO_NET.match(_net_short(n))]
        named = [n for n in nets if n not in auto]
        a.evidence = [{"block_id": CARD, "total_signal_nets": len(nets), "auto_named_nets": len(auto),
                       "named_signal_nets": [_net_short(n) for n in named][:300]}]
        if auto:
            a.findings = [self.f(f"{len(auto)} sinyal net'i otomatik adlı (ör. {', '.join(_net_short(n) for n in auto[:6])}); "
                                 "işlevi adından anlaşılmıyor.")]
        a.summary = f"{len(named)} adlı, {len(auto)} otomatik adlı sinyal net'i."
        return a

    _PROTOCOLS = {
        "I2C": re.compile(r"(^|[^A-Z])(I2C|IIC|SDA|SCL|SMB)($|[^A-Z])", re.IGNORECASE),
        "SPI": re.compile(r"(^|[^A-Z])(SPI|MOSI|MISO|SCLK|SCK|SDI|SDO|N?CS\d*($|_)|SS\d*($|_))", re.IGNORECASE),
        "UART": re.compile(r"(^|[^A-Z])(UART|TXD?|RXD?|RTS|CTS)($|[^A-Z])", re.IGNORECASE),
        "RS-232": re.compile(r"(232)", re.IGNORECASE),
        "RS-422/485": re.compile(r"(422|485)", re.IGNORECASE),
        "CAN": re.compile(r"(^|[^A-Z])CAN", re.IGNORECASE),
    }

    def Q02(self, a: Answer) -> Answer:
        v = self.v
        groups: dict[str, list[str]] = defaultdict(list)
        for n in v.signal_nets():
            for proto, pat in self._PROTOCOLS.items():
                if pat.search(_net_short(n)):
                    groups[proto].append(_net_short(n))
        if not groups:
            return self.done(a, UNKNOWN, "Ad deseninden haberleşme hattı (I2C, SPI, UART, RS-232, RS-422/485, CAN) bulunamadı.")
        findings = []
        for proto, names in groups.items():
            styles = defaultdict(list)
            for nm in names:
                styles["küçük harf" if nm != nm.upper() else "büyük harf"].append(nm)
                styles["'-' ayırıcı" if "-" in nm else "'_' ayırıcı" if "_" in nm else "ayırıcısız"].append(nm)
            if len(styles.get("küçük harf", [])) and len(styles.get("büyük harf", [])):
                findings.append(self.f(f"{proto}: büyük/küçük harf karışık ({', '.join(styles['küçük harf'][:4])})."))
            if styles.get("'-' ayırıcı") and styles.get("'_' ayırıcı"):
                findings.append(self.f(f"{proto}: '-' ve '_' ayırıcı birlikte ({', '.join(styles[chr(39) + '-' + chr(39) + ' ayırıcı'][:4])})."))
        a.evidence = [{"block_id": CARD, "protocol_nets": {p: sorted(set(n))[:120] for p, n in groups.items()}}]
        a.findings = findings
        a.summary = "; ".join(f"{p}: {len(set(n))} net" for p, n in groups.items())
        return a

    def Q03(self, a: Answer) -> Answer:
        v = self.v
        supplies = [n for n, r in v.rails.items() if r.get("type") in ("positive_supply", "negative_supply")]
        if not supplies:
            return self.done(a, UNKNOWN, "Onaylı besleme rayı yok.")
        def style(name: str) -> str | None:
            s = _net_short(name).upper()
            if re.search(r"\d+[.,]\d+V", s):
                return "3.3V biçimi"
            if re.search(r"^[PN]\d+V\d*", s):
                return "P3V3 biçimi"
            if re.search(r"\d+V\d+", s):
                return "3V3 biçimi"
            if re.search(r"\d+V", s):
                return "5V biçimi"
            return None
        styles = defaultdict(list)
        for n in supplies:
            st = style(n)
            if st:
                styles[st].append(_net_short(n))
        findings = []
        auto = [_net_short(n) for n in v.rails if _AUTO_NET.match(_net_short(n))]
        if auto:
            findings.append(self.f(f"Otomatik adlı ray: {', '.join(auto[:8])} (adı gerilimi ve işlevi belirtmiyor)."))
        supplies = [n for n in supplies if not _AUTO_NET.match(_net_short(n))]
        main = {k: x for k, x in styles.items() if k != "5V biçimi"}
        if len(main) > 1:
            findings.append(self.f("Gerilim yazımı karışık: " + "; ".join(f"{k}: {', '.join(x[:5])}" for k, x in main.items())))
        by_v = defaultdict(list)
        for n in supplies:
            if v.rail_v(n) is not None:
                by_v[v.rail_v(n)].append(_net_short(n))
        for volt, names in sorted(by_v.items()):
            plain = [x for x in names if not re.search(r"(_A|_D|A$|D$|_ISO|ISO|_IO|IO|_PLL|_FILT|_F$|ANA|DIG|AUX|CORE|INT)", x.upper())]
            if len(plain) > 1:
                findings.append(self.f(f"{volt:g} V için birden çok ad: {', '.join(names[:8])} (aynı ray mı, farklı bölüm mü? ad işlevi belirtmeli)."))
        mixed_plus = [n for n in supplies if _net_short(n).startswith("+")]
        if mixed_plus and len(mixed_plus) != len([n for n in supplies if v.rail_type(n) == "positive_supply" and style(n)]):
            findings.append(self.f(f"'+' öneki bazı raylarda var bazılarında yok (ör. {', '.join(_net_short(n) for n in mixed_plus[:4])})."))
        summary = f"{len(supplies)} besleme rayı; biçimler: " + (", ".join(f"{k} ({len(x)})" for k, x in styles.items()) or "gerilimsiz adlar")
        return self.done(a, PARTIAL if findings else OK, summary, findings)

    def Q04(self, a: Answer) -> Answer:
        v = self.v
        names = {_net_short(n).upper(): n for n in v.signal_nets()}
        findings, pairs, std = [], 0, 0
        seen = set()
        for up, net in names.items():
            m = _DIFF_SUFFIX.match(up)
            if not m or up in seen:
                continue
            base, sep, pol, idx = m.group("base"), m.group("sep"), m.group("pol").upper(), m.group("idx")
            partner_pols = [_PAIR[pol]] + (["DN"] if pol == "DP" else [])
            partner = next((f"{base}{sep}{pp}{idx}" for pp in partner_pols if f"{base}{sep}{pp}{idx}" in names), None)
            if not partner:
                continue
            seen |= {up, partner}
            pairs += 1
            if sep == "_" and pol in ("P", "N", "H", "L"):
                std += 1
            else:
                findings.append(self.f(f"Çift {names[up]} / {names[partner]}: standart _P/_N veya _H/_L soneki değil.",
                                       [r for r, _p in v.members.get(net, [])][:2]))
        # Diferansiyel pin çiftine (datasheet adı ±, P/N, H/L) bağlı ama adı çift olmayan net'ler
        for r in v.ics():
            pins = {v.ds_name(r, p): (p, n) for p, n in v.pins_of(r) if n and not v.is_rail(n)}
            for name, (p, n) in pins.items():
                m = re.match(r"^(.*?)(P|\+|H)(\d*)$", name)
                if not m or not m.group(1) or re.search(r"(CAP|FLY|^C\d|^[+-]?IN|BOOT|^V|REF|SENSE|SNS|FB)", m.group(1)):
                    continue
                other = None
                for alt in ({"P": "N", "+": "-", "H": "L"}[m.group(2)],) + (("M",) if m.group(2) == "P" else ()):
                    other = pins.get(f"{m.group(1)}{alt}{m.group(3)}")
                    if other:
                        break
                if not other or re.match(r"^[+-]?IN", m.group(1)):
                    continue
                for net in (n, other[1]):
                    up = _net_short(net).upper()
                    if up not in seen and not re.search(r"_(P|N|H|L)\d*$", up):
                        seen.add(up)
                        findings.append(self.f(f"{net} diferansiyel pine ({r}.{p if net == n else other[0]}) bağlı, "
                                               "adı _P/_N veya _H/_L soneki ile bitmiyor.", [f"{r}.{p if net == n else other[0]}"]))
        if not pairs and not findings:
            return self.done(a, UNKNOWN, "Ad deseni ve datasheet pin adlarından diferansiyel çift bulunamadı.")
        summary = (f"Net adlarında {pairs} çift bulundu, {std} tanesi _P/_N veya _H/_L sonekli; diferansiyel pinlere "
                   "(datasheet adı ±, P/N, H/L) bağlı net'ler de kontrol edildi.")
        return self.done(a, PARTIAL if findings else OK, summary, findings)

    def Q05(self, a: Answer) -> Answer:
        v = self.v
        allowed = {p.strip().upper() for p in getattr(self.s, "refdes_prefixes", []) if p.strip()}
        if not allowed:
            return self.done(a, UNKNOWN, "Ayarlarda Ek-A önek listesi boş.")
        bad = defaultdict(list)
        by_kind = defaultdict(lambda: defaultdict(list))
        for r in v.sorted(v.comps):
            pre = refdes_prefix(r)
            if pre not in allowed:
                bad[pre].append(r)
            k = v.kind(r)
            if k not in ("other", "ic"):
                by_kind[k][pre].append(r)
        findings = [self.f(f"Ek-A listesinde olmayan önek '{pre}': {', '.join(refs[:10])}" + (f" (+{len(refs) - 10})" if len(refs) > 10 else ""),
                           refs[:5]) for pre, refs in sorted(bad.items())]
        for k, pres in by_kind.items():
            if len(pres) > 1:
                desc = "; ".join(f"{p}: {', '.join(x[:4])}" for p, x in pres.items())
                findings.append(self.f(f"Aynı tür ({k}) farklı öneklerle: {desc}", [x for xs in pres.values() for x in xs[:1]]))
        status = BAD if bad else PARTIAL if findings else OK
        return self.done(a, status, f"{len(v.comps)} parça, {len(bad)} uyumsuz önek.", findings)

    def Q06(self, a: Answer) -> Answer:
        v = self.v
        digits = max(1, int(getattr(self.s, "block_number_digits", 2) or 2))
        def key(r: str) -> str | None:
            m = re.search(r"(\d+)$", r)
            return m.group(1)[:digits] if m else None
        findings, checked, good = [], 0, 0
        for bid in sorted(v.blocks, key=natural_key):
            refs = [r for r in v.blocks[bid].get("components") or [] if r in v.comps and v.cat(r) not in ("test_point",)]
            keys = [key(r) for r in refs if key(r)]
            if len(keys) < 3:
                continue
            ics = [r for r in refs if v.cat(r) == "ic"]
            anchor_keys = [key(r) for r in ics if key(r)] or keys
            major = min(set(anchor_keys), key=lambda k: (-keys.count(k), k))
            outliers = [r for r in refs if key(r) and key(r) != major]
            checked += len(refs)
            good += len(refs) - len(outliers)
            share = 1 - len(outliers) / max(len(refs), 1)
            if share < 0.5:
                findings.append(self.f(f"{bid} ({v.blocks[bid].get('name') or ''}): ortak numara grubu yok "
                                       f"(en sık '{major}…', parçaların %{share * 100:.0f}'i).", refs[:3], bid))
            elif outliers:
                findings.append(self.f(f"{bid}: blok numarası '{major}…' iken farklı numaralı parçalar: "
                                       f"{', '.join(v.sorted(outliers)[:12])}" + (f" (+{len(outliers) - 12})" if len(outliers) > 12 else ""),
                                       v.sorted(outliers)[:5], bid))
        if not checked:
            return self.done(a, UNKNOWN, "Numara sırası değerlendirilecek blok yok.")
        summary = (f"Kod bloklarına göre: {checked} parçanın {good} tanesi bloğunun numara grubunda "
                   f"(numaranın ilk {digits} hanesi; ör. U48 → R487, R488).")
        status = OK if not findings else PARTIAL if good / checked >= 0.5 else BAD
        return self.done(a, status, summary, findings)

    # ---- ERC / kütüphane ----
    def Q07(self, a: Answer) -> Answer:
        v = self.v
        findings = []
        if v.board is not None:
            for issue in v.board.netlist.issues:
                if issue.kind in ("dnp_no_part_number",):
                    continue
                findings.append(self.f(f"Netlist: {issue.message}", list(issue.refs)[:5]))
        single = [n for n, mem in v.members.items() if len(mem) == 1 and not v.is_rail(n)]
        for n in sorted(single, key=natural_key):
            r, p = v.members[n][0]
            if v.cat(r) == "test_point":
                continue
            findings.append(self.f(f"Tek pinli net {n}: yalnız {v.label(r, p)}.", [f"{r}.{p}"]))
        for r, p in v.unconnected:
            name = v.ds_name(r, p)
            if name in _NC_NAMES or v.cat(r) in ("connector", "test_point"):
                continue
            findings.append(self.f(f"Bağlantısız pin {v.label(r, p)}.", [f"{r}.{p}"]))
        dup = [r for r in v.comps if r.upper() in {x.upper() for x in v.comps if x != r}]
        for r in dup:
            findings.append(self.f(f"Refdes büyük/küçük harf farkıyla tekrar ediyor: {r}", [r]))
        note = "" if v.board is not None else " (netlist yüklü değil: dönüştürücü uyarıları kontrol edilmedi)"
        summary = (f"{len(single)} tek pinli sinyal net'i, {len(v.unconnected)} bağlantısız pin. ERC raporunun kendisi "
                   f"netlist'te yok; netlist tutarlılığı kontrol edildi{note}.")
        return self.done(a, BAD if findings else OK, summary, findings)

    def Q08(self, a: Answer) -> Answer:
        v = self.v
        missing = [r for r in v.sorted(v.pop) if v.cat(r) != "test_point" and not (v.comps[r].get("mpn"))]
        if v.board is not None:
            missing = [r for r in v.sorted(v.pop) if v.cat(r) != "test_point"
                       and not (v.board.netlist.components.get(r) and v.board.netlist.components[r].part_number)]
        findings = [self.f(f"Parça numarası yok: {', '.join(missing[:20])}" + (f" (+{len(missing) - 20})" if len(missing) > 20 else ""),
                           missing[:5])] if missing else []
        summary = ("Merkezi kütüphane ve parça modeli bilgisi netlist'te yok; yalnız parça numarası olmayan parçalar "
                   "listelendi (kütüphanede tanımsız olabilir).")
        return self.done(a, PARTIAL if missing else UNKNOWN, summary, findings)

    def Q09(self, a: Answer) -> Answer:
        v = self.v
        findings = []
        for r, p in v.unconnected:
            if v.cat(r) != "ic":
                continue
            name = v.ds_name(r, p)
            if name and name not in _NC_NAMES and "nc" not in fold(name).split():
                findings.append(self.f(f"{v.label(r, p)} bağlantısız ama datasheet'te NC değil.", [f"{r}.{p}"]))
        for d in v.doc.get("discrepancies") or []:
            if d.get("kind") == "nc_pin_connected":
                findings.append(self.f(f"{d.get('id')}: NC pinine bağlantı — {d.get('netlist_evidence') or ''}",
                                       d.get("pins") or [d.get("refdes")], d.get("block_id")))
        summary = ("Netlist'te NC işareti alanı yok; bağlantısız pinler datasheet pin adıyla karşılaştırıldı. "
                   f"{len(v.unconnected)} bağlantısız pin.")
        return self.done(a, PARTIAL if findings else OK, summary, findings)

    def Q10(self, a: Answer) -> Answer:
        v = self.v
        kinds = {"supply_polarity", "supply_pin_not_on_rail", "pin_count_mismatch", "unknown_pin", "type_mismatch",
                 "nc_pin_connected"}
        findings = []
        for d in v.doc.get("discrepancies") or []:
            if d.get("kind") in kinds:
                decision = d.get("model_decision") or "karar yok"
                findings.append(self.f(f"{d.get('id')} {d.get('kind')}: {d.get('datasheet_claim') or ''} / "
                                       f"{d.get('netlist_evidence') or ''} (model kararı: {decision})",
                                       d.get("pins") or [d.get("refdes")], d.get("block_id")))
        mism = 0
        for r in v.ics():
            for p in v.comps[r].get("pins") or []:
                if p.get("check_status") == "mismatch":
                    mism += 1
                    findings.append(self.f(f"{r}.{p.get('pin')}: pin kontrolü uyumsuz — {p.get('check_note') or p.get('expected_connection') or ''}",
                                           [f"{r}.{p.get('pin')}"]))
        polar = [r for r in v.sorted(v.pop) if v.kind(r) in ("diode", "zener", "tvs", "led")
                 or (v.kind(r) == "capacitor" and re.search(r"(elec|tantal|polar|alumin)", v.text(r)))]
        no_ds = [r for r in polar if v.comps[r].get("datasheet_status") != "found"]
        summary = (f"{len(findings)} pin/sembol uyumsuzluğu (kod uyumsuzlukları ve modelin pin kontrolleri). "
                   f"{len(polar)} kutuplu parçanın {len(no_ds)} tanesinde datasheet yok; yönleri netlist'ten doğrulanamadı.")
        status = BAD if findings else (PARTIAL if no_ds else OK)
        if no_ds:
            findings.append(self.f(f"Yönü doğrulanamayan kutuplu parçalar (datasheet yok): {', '.join(no_ds[:15])}"
                                   + (f" (+{len(no_ds) - 15})" if len(no_ds) > 15 else ""), no_ds[:5]))
        return self.done(a, status, summary, findings)

    # ---- Konnektörler ----
    def Q11(self, a: Answer) -> Answer:
        v = self.v
        findings, checked = [], 0
        for j in v.connectors():
            pins = [(p, n) for p, n in v.pins_of(j) if n and p.isdigit()]
            if len(pins) < 3:
                continue
            checked += 1
            num = {int(p): n for p, n in pins}
            gnd = {k for k, n in num.items() if n in v.grounds}
            def near_gnd(k):
                return any(k + d in gnd for d in (-2, -1, 1, 2))
            far_power = [f"{j}.{k}" for k, n in sorted(num.items())
                         if v.rail_type(n) in ("positive_supply", "negative_supply") and not near_gnd(k)]
            if far_power and gnd:
                findings.append(self.f(f"{j}: güç pinlerinin yanında dönüş (GND) pini yok: {', '.join(far_power[:8])}", far_power[:4]))
            elif far_power and not gnd:
                findings.append(self.f(f"{j}: güç pini var ama konnektörde GND pini yok.", far_power[:4]))
            byname = {_net_short(n).upper(): k for k, n in num.items()}
            for nm, k in byname.items():
                m = _DIFF_SUFFIX.match(nm)
                if not m or m.group("pol").upper() not in ("P", "H", "+", "DP", "POS"):
                    continue
                partner = f"{m.group('base')}{m.group('sep')}{_PAIR[m.group('pol').upper()]}{m.group('idx')}"
                if partner in byname and abs(byname[partner] - k) > 2:
                    findings.append(self.f(f"{j}: diferansiyel çift {nm}/{partner} yan yana değil (pin {k} ve {byname[partner]}).",
                                           [f"{j}.{k}", f"{j}.{byname[partner]}"]))
                if partner in byname and v.is_critical(nm) and not (near_gnd(k) or near_gnd(byname[partner])):
                    findings.append(self.f(f"{j}: hızlı çift {nm}/{partner} yanında GND pini yok.", [f"{j}.{k}"]))
            for k, n in sorted(num.items()):
                nm = _net_short(n).upper()
                if not v.is_rail(n) and _HS_NET.search(nm) and not near_gnd(k) and not _DIFF_SUFFIX.match(nm):
                    findings.append(self.f(f"{j}.{k} hızlı sinyal {nm} yanında GND pini yok.", [f"{j}.{k}"]))
        if not checked:
            return self.done(a, UNKNOWN, "Pin numarası sayısal olan çok pinli konnektör yok.")
        summary = (f"{checked} konnektörde pin numarası komşuluğuna göre (iki sıralı konnektörde ±2) kontrol edildi; "
                   "şematik sembol yerleşimi netlist'te yok.")
        return self.done(a, PARTIAL if findings else OK, summary, findings)

    def Q12(self, a: Answer) -> Answer:
        v = self.v
        progs = [r for r in v.ics() if v.is_programmable(r)]
        if not progs:
            return self.done(a, OK, "Programlanabilir eleman (FPGA, MCU, CPLD, işlemci) tanınmadı.")
        conn_nets = {n for j in v.connectors() for n in v.nets_of(j)}
        findings, ok = [], 0
        for r in progs:
            dbg = [(p, n, v.ds_name(r, p)) for p, n in v.pins_of(r) if v.ds_name(r, p) in _DEBUG]
            if not dbg:
                findings.append(self.f(f"{r}: programlama/debug pini (TCK/TMS/SWDIO…) datasheet pin adlarında bulunamadı; "
                                       "elle kontrol edin.", [r]))
                continue
            reached = set()
            for p, n, name in dbg:
                if not n:
                    continue
                nets = {n} | {x for x, _path in v.series_reach(n, {"resistor", "ferrite", "inductor", "jumper"}, 2)}
                hit = nets & conn_nets
                if hit:
                    js = {jr for x in hit for jr, _q in v.members.get(x, []) if v.cat(jr) == "connector"}
                    reached |= js
            key = [name for _p, _n, name in dbg if name in ("TCK", "SWCLK", "PGC", "ICSPCLK", "UPDI", "CCLK")]
            if reached:
                ok += 1
                findings_text = f"{r}: debug/programlama pinleri {', '.join(v.sorted(reached))} konnektörüne gidiyor."
                a.findings.append(self.f(findings_text, [r] + v.sorted(reached)[:2]))
            else:
                findings.append(self.f(f"{r}: {', '.join(name for _p, _n, name in dbg[:6])} pinleri hiçbir konnektöre "
                                       "ulaşmıyor (doğrudan ya da seri direnç üzerinden)." + ("" if key else " Saat pini tanınmadı."),
                                       [f"{r}.{p}" for p, _n, _name in dbg[:3]]))
        info = a.findings
        status = OK if not findings else (PARTIAL if ok else BAD)
        return self.done(a, status, f"{len(progs)} programlanabilir eleman, {ok} tanesinin programlama konnektörü var.",
                         findings + info)

    _PROTECT_KINDS = {"tvs", "zener", "diode"}

    def _protected(self, net: str) -> list[str]:
        v = self.v
        prot = []
        nets = [net] + [x for x, path in v.series_reach(net, {"resistor", "ferrite", "inductor"}, 1)]
        for n in nets:
            for r, _p in v.members.get(n, []):
                k = v.kind(r)
                if k in self._PROTECT_KINDS or (k == "ic" and re.search(r"(esd|tvs|protect|koruma|surge)", v.text(r))):
                    prot.append(r)
        return prot

    def Q13(self, a: Answer) -> Answer:
        v = self.v
        findings, total, unprot_total = [], 0, 0
        for j in v.connectors():
            unprot = []
            for p, n in v.pins_of(j):
                if not n or n in v.grounds:
                    continue
                total += 1
                if not self._protected(n):
                    unprot.append(f"{j}.{p} ({_net_short(n)})")
            if unprot:
                unprot_total += len(unprot)
                findings.append(self.f(f"{j}: {len(unprot)} pin korumasız: {', '.join(unprot[:10])}" +
                                       (f" (+{len(unprot) - 10})" if len(unprot) > 10 else ""),
                                       [x.split(" ")[0] for x in unprot[:4]]))
        if not total:
            return self.done(a, UNKNOWN, "Kart dışına çıkan (konnektör) sinyal/besleme pini yok.")
        summary = (f"Konnektörlerde {total} ground dışı pin, {unprot_total} tanesinde TVS/zener/diyot ya da ESD "
                   "entegresi yok (net'te veya bir seri parça ötesinde). Konnektörün kart içi olup olmadığı netlist'te yok.")
        status = OK if not unprot_total else (BAD if unprot_total == total else PARTIAL)
        return self.done(a, status, summary, findings)

    def Q14(self, a: Answer) -> Answer:
        v = self.v
        ev = []
        for j in v.connectors():
            power = defaultdict(list)
            for p, n in v.pins_of(j):
                if n and v.is_rail(n):
                    power[_net_short(n)].append(p)
            if not power:
                continue
            item = {"block_id": v.block_of.get(j) or CARD, "connector": v.brief(j),
                    "power_pins": {k: x for k, x in power.items()}, "datasheet": v.datasheet_brief(j)}
            ev.append(item)
        if not ev:
            return self.done(a, UNKNOWN, "Güç/dönüş pini olan konnektör yok.")
        with_ds = [e for e in ev if e.get("datasheet")]
        if not with_ds:
            names = ", ".join(e["connector"]["refdes"] for e in ev[:12])
            return self.done(a, UNKNOWN, "Konnektörlerin datasheet'i (kontak akımı) ve yük akımları yok; "
                             f"güç pinli konnektörler: {names}. Elle kontrol edin.")
        a.evidence = ev
        a.summary = f"{len(ev)} güç pinli konnektör, {len(with_ds)} tanesinin datasheet'i var."
        return a

    _SHELL = re.compile(r"(SHELL|SHIELD|SHLD|MOUNT|MH\d*|CASE|CHASSIS|GOVDE|EKRAN|^S\d+$|^SH\d*$|^G\d+$)", re.IGNORECASE)

    def Q15(self, a: Answer) -> Answer:
        v = self.v
        findings, found = [], 0
        chassis = {n for n in v.rails if re.search(r"(CHASSIS|SHIELD|SHLD|EARTH|^PE$|SASE|GOVDE)", _net_short(n), re.IGNORECASE)}
        for j in v.connectors():
            shells = [(p, n) for p, n in v.pins_of(j) if self._SHELL.search(v.ds_name(j, p) or "") or self._SHELL.search(p)]
            for p, n in shells:
                found += 1
                if not n:
                    findings.append(self.f(f"{j}.{p} (gövde/shield) bağlantısız.", [f"{j}.{p}"]))
                elif n in chassis:
                    a.findings.append(self.f(f"{j}.{p} doğrudan şasiye ({n}) bağlı.", [f"{j}.{p}"]))
                elif n in v.grounds:
                    findings.append(self.f(f"{j}.{p} doğrudan sinyal toprağına ({n}) bağlı; şasiye değil.", [f"{j}.{p}"]))
                else:
                    via = [f"{r} ({v.kind(r)} {v.value_text(r)})" for r, _q in v.others(n, j)]
                    to_chassis = [x for x, path in v.series_reach(n, {"resistor", "capacitor", "ferrite"}, 1) if x in chassis]
                    text = f"{j}.{p} {n} üzerinden: {', '.join(via[:6]) or 'başka parça yok'}"
                    (a.findings if to_chassis else findings).append(
                        self.f(text + (" → şasi" if to_chassis else " (şasiye ulaşmıyor)"), [f"{j}.{p}"]))
        if not found:
            return self.done(a, UNKNOWN, "Konnektörlerde gövde/shield pini tanınmadı (pin adı SHELL/SHIELD/MH… yok); "
                             "kablo shield bağlantısı netlist'ten belirlenemiyor.")
        status = OK if not findings else PARTIAL
        return self.done(a, status, f"{found} gövde/shield pini incelendi; şasi net'leri: {', '.join(sorted(chassis)) or 'yok'}.",
                         findings + a.findings)

    def Q16(self, a: Answer) -> Answer:
        v = self.v
        ev = []
        for j in v.connectors():
            hs = [f"{j}.{p} {_net_short(n)}" for p, n in v.pins_of(j)
                  if n and not v.is_rail(n) and (_HS_NET.search(_net_short(n)) or _DIFF_SUFFIX.match(_net_short(n).upper()))]
            if hs:
                ev.append({"block_id": v.block_of.get(j) or CARD, "connector": v.brief(j), "high_speed_pins": hs[:40],
                           "datasheet": v.datasheet_brief(j)})
        if not ev:
            return self.done(a, UNKNOWN, "Konnektörlere çıkan yüksek hızlı hat ad deseninden tanınmadı "
                             "(LVDS, USB, ETH, CLK, _P/_N…).")
        a.findings = [self.f(f"{e['connector']['refdes']}: {len(e['high_speed_pins'])} hızlı hat pini" +
                             ("" if e.get("datasheet") else " (konnektör datasheet'i yok)"), [e["connector"]["refdes"]]) for e in ev]
        if not any(e.get("datasheet") for e in ev):
            return self.done(a, UNKNOWN, "Hızlı hat çıkan konnektörlerin datasheet'i (hız, empedans) yok; elle kontrol edin.",
                             a.findings)
        a.evidence = ev
        a.summary = f"{len(ev)} konnektörde hızlı hat var."
        return a

    # ---- Güç ----
    def Q17(self, a: Answer) -> Answer:
        v = self.v
        iso = [r for r in v.sorted(v.pop) if v.cat(r) in ("ic", "discrete") and any(w in v.text(r) for w in _ISOLATION_WORDS)]
        grounds = sorted(v.grounds, key=natural_key)
        findings = []
        if not iso:
            if len(grounds) <= 1:
                return self.done(a, OK, "Yalıtım elemanı (izolatör, optokuplör, izoleli DC/DC) tanınmadı; tek toprak: "
                                 + (", ".join(grounds) or "yok") + ".")
        domains = {}
        for r in iso:
            gs = sorted({n for n in v.nets_of(r) if n in v.grounds}, key=natural_key)
            domains[r] = gs
            if len(gs) < 2:
                findings.append(self.f(f"{r} yalıtım elemanı ama iki ayrı toprağa bağlı değil (topraklar: {', '.join(gs) or 'yok'}).", [r]))
        bridges = []
        for r in v.sorted(v.pop):
            gs = {n for n in v.nets_of(r) if n in v.grounds}
            if len(gs) >= 2 and r not in iso:
                k = v.kind(r)
                if k in ("resistor", "ferrite", "jumper", "inductor") and (v.ohm(r) in (None, 0.0) or k != "resistor"):
                    bridges.append(f"{r} ({v.kind(r)} {v.value_text(r)}: {' ↔ '.join(sorted(gs))})")
        if bridges and iso:
            findings.append(self.f(f"Topraklar arasında doğrudan köprü: {', '.join(bridges[:8])}; yalıtımı kısa devre edebilir.",
                                   [b.split(" ")[0] for b in bridges[:4]]))
        unnamed = [g for g in grounds if not re.search(r"(ISO|_[A-Z0-9]+$|[A-Z]GND|GND[A-Z0-9_]+|CHASSIS|EARTH|PE)",
                                                       _net_short(g).upper()) and len(grounds) > 1]
        if len(unnamed) > 1:
            findings.append(self.f(f"Birden çok toprak var ama adları bölümü belirtmiyor: {', '.join(unnamed)}"))
        info = [self.f(f"{r}: topraklar {', '.join(gs) or 'yok'}", [r]) for r, gs in domains.items()]
        summary = f"Topraklar: {', '.join(grounds) or 'yok'}; yalıtım elemanları: {', '.join(iso) or 'yok'}."
        return self.done(a, PARTIAL if findings else OK, summary, findings + info)

    def _input_rails(self) -> list[tuple[str, str]]:
        """(ray, konnektör pini) — güç ağacında kaynağı giriş konnektörü olan raylar."""
        out = []
        for row in self.v.tk.get("power_tree_code") or []:
            src = str(row.get("source") or "")
            if "konnekt" in fold(str(row.get("source_kind") or "")) or re.match(r"^[A-Z]+\d+\.\w+$", src) and \
                    self.v.cat(src.split(".")[0]) == "connector":
                out.append((row.get("rail"), src))
        return out

    def _path_parts(self, start_nets: set[str], max_hops: int = 4) -> tuple[set[str], set[str]]:
        """Giriş yolunda seri (2 pinli) parçalar ve geçilen net'ler (kondansatör hariç)."""
        v = self.v
        nets, parts, frontier = set(start_nets), set(), list(start_nets)
        for _ in range(max_hops):
            nxt = []
            for cur in frontier:
                for r, _p in v.members.get(cur, []):
                    k = v.kind(r)
                    if k in ("capacitor", "connector", "tp", "ic") or r in parts:
                        continue
                    if k in ("mosfet", "transistor"):
                        others = [n for n in v.nets_of(r) if n not in nets]
                        if any(n not in v.grounds for n in others):
                            parts.add(r)
                            for n in others:
                                if n not in v.grounds and not (v.is_rail(n) and n in nets):
                                    nets.add(n)
                                    nxt.append(n)
                        continue
                    other = v.two_pin_other(r, cur)
                    if other and other not in v.grounds:
                        parts.add(r)
                        if other not in nets:
                            nets.add(other)
                            nxt.append(other)
            frontier = nxt
        return parts, nets

    def Q18(self, a: Answer) -> Answer:
        v = self.v
        inputs = self._input_rails()
        if not inputs:
            # güç ağacı yoksa: konnektöre giden pozitif raylar
            for j in v.connectors():
                for p, n in v.pins_of(j):
                    if v.rail_type(n) == "positive_supply":
                        inputs.append((n, f"{j}.{p}"))
        if not inputs:
            return self.done(a, UNKNOWN, "Güç girişi (konnektörden gelen besleme rayı) bulunamadı.")
        findings, all_ok, seen = [], 0, set()
        for rail, src in inputs:
            if rail in seen:
                continue
            seen.add(rail)
            j_net = v.pin(*src.split(".", 1)).get("net") if "." in src else rail
            start = {x for x in (j_net, rail) if x}
            parts, nets = self._path_parts(start)
            fuse = [r for r in parts if v.kind(r) == "fuse"]
            rev = [r for r in parts if v.kind(r) in ("diode", "mosfet", "transistor")]
            ics = {r for n in nets for r, _p in v.members.get(n, []) if v.cat(r) == "ic"
                   and re.search(r"(efuse|e-fuse|hot.?swap|ideal diode|reverse|current limit|akim sinir|surge|load switch|protect)", v.text(r))}
            tvs = {r for n in nets for r, _p in v.members.get(n, []) if v.kind(r) == "tvs"}
            have = []
            have.append(f"sigorta: {', '.join(v.sorted(fuse)) or 'yok'}")
            have.append(f"ters polarite: {', '.join(v.sorted(rev)) or 'yok'}")
            have.append(f"akım sınırlama/koruma entegresi: {', '.join(v.sorted(ics)) or 'yok'}")
            have.append(f"TVS: {', '.join(v.sorted(tvs)) or 'yok'}")
            text = f"Giriş {rail} ({src}): " + "; ".join(have)
            refs = [src] + v.sorted(set(fuse) | set(rev) | ics)[:4]
            if (fuse or ics) and (rev or ics):
                all_ok += 1
                a.findings.append(self.f(text, refs))
            else:
                findings.append(self.f(text, refs))
        status = OK if not findings else (PARTIAL if all_ok else BAD)
        summary = (f"{len(seen)} güç girişi; {all_ok} tanesinde hem sigorta/akım sınırlama hem ters polarite koruması var "
                   "(giriş yolundaki seri parçalar ve net'teki koruma entegreleri).")
        return self.done(a, status, summary, findings + a.findings)

    def Q19(self, a: Answer) -> Answer:
        v = self.v
        input_rails = {r for r, _s in self._input_rails()}
        findings, checked = [], 0
        for j in v.connectors():
            for p, n in v.pins_of(j):
                if not n:
                    continue
                rail = n if v.rail_type(n) in ("positive_supply", "negative_supply") else None
                via = []
                if not rail:
                    for x, path in v.series_reach(n, {"fuse", "resistor", "ferrite", "inductor"}, 2):
                        if any(v.is_resistor(r) and (v.ohm(r) is None or v.ohm(r) > 10) for r in path):
                            continue          # yüksek değerli direnç: güç hattı değil (bölücü, çekme)
                        if v.rail_type(x) in ("positive_supply", "negative_supply"):
                            rail, via = x, path
                            break
                if not rail or rail in input_rails:
                    continue
                checked += 1
                prot = [r for r in via if v.kind(r) == "fuse" or (v.kind(r) == "resistor" and (v.ohm(r) or 0) > 0)]
                switch_ic = [r for r, _q in v.members.get(n, []) if v.cat(r) == "ic"
                             and re.search(r"(load switch|efuse|current limit|power switch|akim sinir|high.?side)", v.text(r))]
                if prot or switch_ic:
                    a.findings.append(self.f(f"{j}.{p} → {rail}: koruma {', '.join(prot + switch_ic)}", [f"{j}.{p}"] + (prot + switch_ic)[:2]))
                else:
                    findings.append(self.f(f"{j}.{p}: kart üzerinde üretilen {rail} kart dışına korumasız çıkıyor"
                                           + (f" (yol: {', '.join(via)})" if via else " (doğrudan)") + ".", [f"{j}.{p}"]))
        if not checked:
            return self.done(a, OK, "Kartta üretilip konnektörle dışarı çıkan güç hattı bulunamadı.")
        status = OK if not findings else (PARTIAL if a.findings else BAD)
        return self.done(a, status, f"Dışarı çıkan {checked} güç pini; {len(findings)} tanesinde seri sigorta/direnç ya da "
                         "yük anahtarı yok. Regülatörün kendi akım sınırı datasheet'te olabilir (elle kontrol).",
                         findings + a.findings)

    def _regulators(self) -> list[str]:
        return [r for r in self.v.ics() if self.v.is_regulator(r)]

    def _rail_loads(self, rail: str) -> list[str]:
        v = self.v
        return v.sorted({r for r, _p in v.members.get(rail, []) if v.cat(r) in ("ic", "discrete", "connector")})

    def _reg_item(self, r: str) -> dict:
        v = self.v
        c = v.comps[r]
        ra = c.get("regulator_analysis") or {}
        out_rail = ra.get("output_net")
        loads = self._rail_loads(out_rail) if out_rail else []
        loads = [x for x in loads if x != r]
        return {"block_id": v.block_of.get(r) or CARD, "regulator": v.brief(r), "regulator_analysis": ra or None,
                "pins": v.pins_brief(r)[:24], "datasheet": v.datasheet_brief(r),
                "loads_on_output_rail": [{**v.brief(x), "supply_specs": _supply_specs(v, x)} for x in loads[:30]]}

    def Q20(self, a: Answer) -> Answer:
        regs = self._regulators()
        if not regs:
            return self.done(a, UNKNOWN, "Regülatör tanınmadı.")
        a.evidence = [dict(self._reg_item(r), block_id=CARD) for r in regs]
        a.summary = f"{len(regs)} regülatör; yük akımları entegre datasheet'lerinden (varsa) model tarafından toplanır."
        return a

    def Q21(self, a: Answer) -> Answer:
        v = self.v
        progs = [r for r in v.ics() if v.is_programmable(r)]
        if not progs:
            return self.done(a, OK, "FPGA/işlemci tanınmadı; açılış sırası gereksinimi yok.")
        regs = self._regulators()
        ctrl = []
        for r in regs:
            for cp in v.comps[r].get("control_pins") or []:
                ctrl.append({"regulator": r, **{k: cp.get(k) for k in ("pin", "name", "net", "state", "drivers", "via")}})
            pg = [f"{r}.{p} -> {n}: " + ", ".join(f"{x}.{q}" for x, q in v.others(n, r)[:6])
                  for p, n in v.pins_of(r) if n and v.ds_name(r, p) in ("PG", "PGOOD", "POK", "PWRGD", "PGD")]
            if pg:
                ctrl.append({"regulator": r, "power_good": pg})
        a.evidence = [{"block_id": CARD,
                       "processors": [{**v.brief(r), "supply_pins": [x for x in v.pins_brief(r) if " ray " in f" {x.split('->')[-1]} "
                                                                     or "-> ray" in x][:40],
                                       "datasheet": v.datasheet_brief(r)} for r in progs],
                       "power_tree_code": v.tk.get("power_tree_code"), "regulator_controls": ctrl}]
        a.summary = f"{len(progs)} FPGA/işlemci, {len(regs)} regülatör."
        return a

    def Q22(self, a: Answer) -> Answer:
        v = self.v
        findings, ev = [], []
        rail_caps = defaultdict(list)
        for n in v.members:
            for r, _p in v.members[n]:
                if v.kind(r) == "capacitor":
                    o = v.two_pin_other(r, n)
                    if o and (o in v.grounds or v.rail_type(o) in ("positive_supply", "negative_supply")) and o != n:
                        rail_caps[n].append(r)
        rail_pin_count = defaultdict(int)
        for r in v.ics():
            for p, n in v.pins_of(r):
                if n and v.rail_type(n) in ("positive_supply", "negative_supply"):
                    rail_pin_count[n] += 1
        for r in v.ics():
            sup = [(p, n) for p, n in v.pins_of(r) if n and n not in v.grounds and
                   (v.rail_type(n) in ("positive_supply", "negative_supply") or _SUPPLY_PIN.match(v.ds_name(r, p) or ""))]
            sup = [(p, n) for p, n in sup if not (v.ds_name(r, p) or "").upper().startswith(("GND", "VSS", "AGND", "DGND", "PGND"))
                   or v.rail_type(n) != "ground"]
            if not sup:
                continue
            missing, detail = [], []
            for p, n in sup:
                caps = rail_caps.get(n, [])
                vals = [f"{c} {v.value_text(c)}" for c in caps[:6]]
                detail.append(f"{v.label(r, p)} -> {n}: " + (", ".join(vals) if vals else "kondansatör yok")
                              + (f" (rayda {rail_pin_count[n]} entegre besleme pini, {len(caps)} kondansatör)" if v.is_rail(n) else ""))
                if not caps:
                    missing.append(f"{r}.{p}")
            if missing:
                findings.append(self.f(f"{r}: besleme pininde dekuplaj kondansatörü yok: {', '.join(missing)}", missing[:3]))
            supply_recs = [f"{v.label(r, p)}: {v.pin(r, p).get('datasheet_connection')}" for p, _n in sup
                           if v.pin(r, p).get("datasheet_connection")]
            ev.append({"block_id": v.block_of.get(r) or CARD, "ic": v.brief(r), "supply_pins": detail[:16],
                       "datasheet_supply_pin_recommendations": supply_recs[:12],
                       "datasheet_specs": (v.comps[r].get("datasheet_specs") if v.comps[r].get("datasheet_status") == "found" else None)})
        if not ev:
            return self.done(a, UNKNOWN, "Besleme pini tanınan entegre yok.")
        a.evidence = ev
        a.findings = findings
        a.summary = (f"{len(ev)} entegrenin besleme pinleri incelendi, {len(findings)} tanesinde kondansatör yok. "
                     "Paylaşılan raylarda kondansatörün entegreye yakınlığı netlist'ten bilinmez.")
        return a

    def Q23(self, a: Answer) -> Answer:
        v = self.v
        findings, n_adj = [], 0
        for r in self._regulators():
            ra = v.comps[r].get("regulator_analysis") or {}
            if ra.get("basis") != "feedback" and not ra.get("feedback_pin"):
                continue
            n_adj += 1
            exp, rail = ra.get("expected_output"), ra.get("output_net")
            text = f"{r}: {ra.get('expression') or 'hesap yok'} → {exp if exp is not None else '?'} V, ray {rail} {ra.get('rail_voltage')} V"
            if ra.get("match") is False:
                findings.append(self.f(text + f" (%{ra.get('deviation_percent')} sapma).", [r]))
                continue
            if exp is None:
                findings.append(self.f(text + " (çıkış hesaplanamadı).", [r]))
                continue
            for d in v.doc.get("discrepancies") or []:
                if d.get("kind") == "supply_out_of_range" and any(str(x).split(".")[0] in self._rail_loads(rail) for x in d.get("pins") or [d.get("refdes")]):
                    findings.append(self.f(f"{rail} rayındaki {d.get('refdes')} için besleme aralık dışı: {d.get('datasheet_claim')}",
                                           [d.get("refdes")]))
            a.findings.append(self.f(text + " — uygun.", [r]))
        for d in v.doc.get("discrepancies") or []:
            if d.get("kind") == "regulator_output_mismatch" and not any(d.get("refdes") in f.refs for f in findings):
                findings.append(self.f(f"{d.get('id')}: {d.get('netlist_evidence')}", [d.get("refdes")], d.get("block_id")))
        if not n_adj and not findings:
            return self.done(a, UNKNOWN, "Geri besleme bölücülü (ayarlanabilir) regülatör bulunamadı ya da FB pini tanınmadı.")
        status = BAD if findings else OK
        return self.done(a, status, f"{n_adj} ayarlanabilir regülatör; çıkış = Vfb·(1+Rüst/Ralt) kodla hesaplandı.",
                         findings + a.findings)

    def Q24(self, a: Answer) -> Answer:
        regs = self._regulators()
        if not regs:
            return self.done(a, UNKNOWN, "Regülatör tanınmadı.")
        a.evidence = [dict(self._reg_item(r), block_id=CARD,
                           max_ambient_c=getattr(self.s, "max_ambient_c", 85.0)) for r in regs]
        a.summary = f"{len(regs)} regülatör; en yüksek ortam {getattr(self.s, 'max_ambient_c', 85.0):g} °C."
        return a

    def Q25(self, a: Answer) -> Answer:
        v = self.v
        findings = []
        for d in v.doc.get("discrepancies") or []:
            if d.get("kind") in ("supply_out_of_range", "supply_polarity", "ic_without_supply"):
                findings.append(self.f(f"{d.get('id')} {d.get('kind')}: {d.get('datasheet_claim') or ''} / {d.get('netlist_evidence') or ''}",
                                       d.get("pins") or [d.get("refdes")], d.get("block_id")))
        for r in v.ics():
            for lim in v.comps[r].get("operating_limits") or []:
                if not isinstance(lim, dict):
                    continue
                if "besleme" in fold(str(lim.get("parameter") or "")) or "supply" in fold(str(lim.get("parameter") or "")):
                    if lim.get("within_limits") is False or lim.get("code_within_limits") is False:
                        findings.append(self.f(f"{r}: {lim.get('parameter')} {lim.get('min')}–{lim.get('max')} {lim.get('unit') or ''}, "
                                               f"kartta {lim.get('board_value') or lim.get('code_board_value')}", [r]))
        with_ds = [r for r in v.ics() if v.comps[r].get("datasheet_status") == "found"]
        no_ds = [r for r in v.ics() if r not in with_ds]
        summary = (f"{len(with_ds)} datasheet'li entegrenin besleme gerilimi datasheet aralığıyla karşılaştırıldı; "
                   f"{len(no_ds)} entegrenin datasheet'i yok.")
        if no_ds:
            findings_extra = [self.f(f"Datasheet'siz entegreler (kontrol edilemedi): {', '.join(no_ds[:15])}", no_ds[:4])]
        else:
            findings_extra = []
        status = BAD if findings else (PARTIAL if no_ds else OK)
        return self.done(a, status, summary, findings + findings_extra)

    def Q26(self, a: Answer) -> Answer:
        v = self.v
        regs = self._regulators()
        if not regs:
            return self.done(a, UNKNOWN, "Regülatör tanınmadı.")
        findings = []
        for d in v.doc.get("discrepancies") or []:
            if d.get("kind") == "supply_out_of_range" and d.get("refdes") in regs:
                findings.append(self.f(f"{d.get('id')}: {d.get('datasheet_claim')} / {d.get('netlist_evidence')}",
                                       [d.get("refdes")], d.get("block_id")))
        ev = []
        for r in regs:
            item = self._reg_item(r)
            ra = v.comps[r].get("regulator_analysis") or {}
            inp = ra.get("input_net")
            if inp:
                item["input_rail"] = {"net": inp, "voltage": v.rail_v(inp),
                                      "protection_on_input": v.sorted(self._protected(inp))[:6],
                                      "input_caps": [f"{c} {v.value_text(c)}" for c, _p in v.members.get(inp, [])
                                                     if v.kind(c) == "capacitor"][:8]}
            item.pop("loads_on_output_rail", None)
            ev.append(item)
        a.evidence = ev
        a.findings = findings
        a.summary = f"{len(regs)} regülatörün giriş gerilimi; kod aralık dışı {len(findings)} kayıt buldu."
        return a

    def Q27(self, a: Answer) -> Answer:
        v = self.v
        sw = [r for r in self._regulators() if v.is_switcher(r)]
        if not sw:
            return self.done(a, OK, "Anahtarlamalı güç çevirici tanınmadı.")
        ev, findings = [], []
        for r in sw:
            ra = v.comps[r].get("regulator_analysis") or {}
            inp = ra.get("input_net") or next((n for p, n in v.pins_of(r) if v.ds_name(r, p) in ("VIN", "IN", "PVIN")), None)
            if not inp:
                findings.append(self.f(f"{r}: giriş pini tanınmadı.", [r]))
                continue
            caps = [f"{c} {v.value_text(c)}" for c, _p in v.members.get(inp, []) if v.kind(c) == "capacitor"]
            series = [f"{x} ({v.kind(x)} {v.value_text(x)})" for x, _p in v.members.get(inp, [])
                      if v.kind(x) in ("ferrite", "inductor", "fuse", "resistor") and v.two_pin_other(x, inp)]
            tvs = v.sorted(self._protected(inp))
            if not caps:
                findings.append(self.f(f"{r}: giriş ({inp}) üzerinde kondansatör yok.", [r]))
            ev.append({"block_id": v.block_of.get(r) or CARD, "converter": v.brief(r), "input_net": inp,
                       "input_caps": caps[:12], "series_filter_parts": series[:6], "transient_protection": tvs[:6],
                       "datasheet": v.datasheet_brief(r)})
        a.evidence = ev
        a.findings = findings
        a.summary = f"{len(sw)} anahtarlamalı çevirici."
        return a

    # ---- Sinyal ----
    def Q28(self, a: Answer) -> Answer:
        v = self.v
        ev = []
        for n in v.signal_nets():
            ics = [(r, p) for r, p in v.members[n] if v.cat(r) == "ic"]
            volts = {r: v.ic_supply_voltage(r) for r, _p in ics}
            known = {x for x in volts.values() if x is not None}
            if len(ics) >= 2 and len(known) >= 2:
                ev.append({"block_id": v.block_for_net(n) or CARD, "net": n,
                           "ic_pins": [f"{v.label(r, p)} [besleme {volts[r]:g} V]" if volts[r] is not None else v.label(r, p)
                                       for r, p in ics][:8]})
        for d in v.doc.get("discrepancies") or []:
            if d.get("kind") == "logic_level":
                ev.append({"block_id": d.get("block_id") or CARD, "code_discrepancy": {k: d.get(k) for k in
                           ("id", "refdes", "pins", "datasheet_claim", "netlist_evidence", "model_decision")}})
        if not ev:
            return self.done(a, OK, "Farklı besleme gerilimli entegreler arasında doğrudan lojik hat bulunamadı.")
        a.evidence = ev
        a.summary = f"{len(ev)} farklı besleme gerilimli entegre arası hat / lojik seviye kaydı."
        return a

    def Q29(self, a: Answer) -> Answer:
        v = self.v
        ev = []
        for r in v.ics():
            for p, n in v.pins_of(r):
                if not n or v.is_rail(n):
                    continue
                loads = []
                for x, q in v.others(n, r):
                    k = v.kind(x)
                    if k in ("led", "relay", "transistor", "mosfet"):
                        loads.append(f"{x}.{q} ({k})")
                    elif k == "resistor":
                        o = v.two_pin_other(x, n)
                        ohm = v.ohm(x)
                        if o and v.is_rail(o) and ohm is not None and ohm < 1000:
                            loads.append(f"{x} {v.value_text(x)} → {o}")
                        elif o and not v.is_rail(o):
                            far = [f"{y}.{z} ({v.kind(y)})" for y, z in v.others(o, x) if v.kind(y) in ("led", "relay", "transistor", "mosfet")]
                            if far:
                                loads.append(f"{x} {v.value_text(x)} → " + ", ".join(far[:3]))
                if loads:
                    ev.append({"block_id": v.block_of.get(r) or CARD, "driver": v.label(r, p), "loads": loads[:8]})
        if not ev:
            return self.done(a, OK, "Entegre çıkışından LED/röle/transistör ya da düşük değerli dirençle yüklenen hat bulunamadı.")
        a.evidence = ev[:MAX_EVIDENCE * 2]
        a.summary = f"{len(ev)} sürücü pini akım çeken yüke (LED, röle, transistör, <1 kΩ) bağlı."
        return a

    def _bus_pairs(self) -> list[tuple[str, str, str, list[str]]]:
        """Diferansiyel/haberleşme çiftleri: (net1, net2, açıklama, transceiver pinleri)."""
        v = self.v
        out, seen = [], set()
        names = {"A": "B", "Y": "Z", "CANH": "CANL", "D+": "D-", "DO+": "DO-", "RO+": "RO-", "DI+": "DI-",
                 "TX+": "TX-", "RX+": "RX-", "INP": "INN", "OUTP": "OUTN", "DP": "DM"}
        for r in v.ics():
            t = v.text(r)
            if not any(w in t for w in _TRANSCEIVER_WORDS) and not re.search(r"(485|422|can|lvds)", t):
                continue
            pins = {v.ds_name(r, p): (p, n) for p, n in v.pins_of(r) if n}
            for a_name, b_name in names.items():
                if a_name in pins and b_name in pins:
                    n1, n2 = pins[a_name][1], pins[b_name][1]
                    key = tuple(sorted((n1, n2)))
                    if key not in seen and n1 != n2:
                        seen.add(key)
                        out.append((n1, n2, f"{r} {a_name}/{b_name}", [f"{r}.{pins[a_name][0]}", f"{r}.{pins[b_name][0]}"]))
        names_up = {_net_short(n).upper(): n for n in v.signal_nets()}
        for up, n in names_up.items():
            m = _DIFF_SUFFIX.match(up)
            if not m or m.group("pol").upper() not in ("P", "H", "+"):
                continue
            partner = names_up.get(f"{m.group('base')}{m.group('sep')}{_PAIR[m.group('pol').upper()]}{m.group('idx')}")
            if partner and re.search(r"(422|485|CAN|LVDS|SDI|RS)", up):
                key = tuple(sorted((n, partner)))
                if key not in seen:
                    seen.add(key)
                    out.append((n, partner, f"ad: {up}", []))
        return out

    def _termination(self, n1: str, n2: str) -> list[str]:
        v = self.v
        terms = []
        for r, _p in v.members.get(n1, []):
            if v.is_resistor(r) and v.two_pin_other(r, n1) == n2:
                terms.append(f"{r} {v.value_text(r)}")
        # bölünmüş terminasyon: n1-R-x-R-n2 (x'te kondansatör)
        for r, _p in v.members.get(n1, []):
            if not v.is_resistor(r):
                continue
            mid = v.two_pin_other(r, n1)
            if not mid or v.is_rail(mid):
                continue
            for r2, _q in v.members.get(mid, []):
                if r2 != r and v.is_resistor(r2) and v.two_pin_other(r2, mid) == n2:
                    terms.append(f"{r} + {r2} (bölünmüş)")
        return terms

    def Q30(self, a: Answer) -> Answer:
        pairs = self._bus_pairs()
        if not pairs:
            return self.done(a, UNKNOWN, "RS-422/485, CAN, LVDS, SDI hattı (alıcı-verici entegresi ya da ad deseni) tanınmadı.")
        findings, ok = [], 0
        for n1, n2, desc, refs in pairs:
            terms = self._termination(n1, n2)
            if terms:
                ok += 1
                a.findings.append(self.f(f"{desc}: {n1}/{n2} terminasyon {', '.join(terms)}", refs or [t.split(' ')[0] for t in terms]))
            else:
                findings.append(self.f(f"{desc}: {n1}/{n2} arasında terminasyon direnci yok (hattın öbür ucunda olabilir; "
                                       "kartın hattın ucunda olup olmadığını kontrol edin).", refs))
        status = OK if not findings else (PARTIAL if ok else BAD)
        return self.done(a, status, f"{len(pairs)} çift; {ok} tanesinde kartta terminasyon direnci var.", findings + a.findings)

    def Q31(self, a: Answer) -> Answer:
        v = self.v
        ev = []
        for n in v.signal_nets():
            nm = _net_short(n).upper()
            if not (_HS_NET.search(nm) or re.search(r"(CLK|CLOCK|SCK)", nm)):
                continue
            drivers = [v.label(r, p) for r, p in v.members[n] if v.cat(r) in ("ic", "connector", "discrete")]
            series = [f"{r} {v.value_text(r)}" for r, _p in v.members[n] if v.is_resistor(r) and v.two_pin_other(r, n)
                      and not v.is_rail(v.two_pin_other(r, n))]
            ev.append({"block_id": v.block_for_net(n) or CARD, "net": n, "pins": drivers[:8], "series_resistors": series[:4],
                       "goes_to_connector": any(v.cat(r) == "connector" for r, _p in v.members[n])})
        if not ev:
            return self.done(a, UNKNOWN, "Saat ya da yüksek hızlı sinyal ad deseninden tanınmadı.")
        a.evidence = ev
        a.summary = f"{len(ev)} hızlı/saat hattı."
        return a

    def Q32(self, a: Answer) -> Answer:
        v = self.v
        findings, checked = [], 0
        seen = set()
        for r in v.ics():
            for p, n in v.pins_of(r):
                if not n or v.is_rail(n) or n in seen:
                    continue
                name = v.ds_name(r, p)
                text = v.pin_text(r, p)
                i2c = name in ("SDA", "SCL", "SMBDAT", "SMBCLK") or bool(
                    re.search(r"(^|[^A-Z])(SDA|SCL)($|[^A-Z])", _net_short(n).upper()))
                od = any(w in text for w in _OPEN_DRAIN_WORDS) or name in ("INT", "NINT", "IRQ", "ALERT", "NALERT", "PG", "PGOOD",
                                                                          "FAULT", "NFAULT", "FLT", "POK", "PWRGD")
                if not (i2c or od):
                    continue
                seen.add(n)
                checked += 1
                pulls = [(x, rail, ohm) for x, rail, ohm in v.pull_resistors(n) if v.rail_type(rail) == "positive_supply"]
                if not pulls:
                    via = [(x, o) for x, path in v.series_reach(n, {"resistor"}, 1) for o in [x] if v.rail_type(o) == "positive_supply"]
                    if not via:
                        findings.append(self.f(f"{n} ({v.label(r, p)}, {'I2C' if i2c else 'açık drenaj'}): pull-up yok.", [f"{r}.{p}"]))
                    continue
                for x, rail, ohm in pulls:
                    lo, hi = (1_000, 10_000) if i2c else (1_000, 100_000)
                    if ohm is None:
                        findings.append(self.f(f"{n}: pull-up {x} değeri okunamadı ({v.value_text(x)}).", [x]))
                    elif not lo <= ohm <= hi:
                        findings.append(self.f(f"{n}: pull-up {x} {v.value_text(x)} → {rail}, beklenen {lo // 1000}–{hi // 1000} kΩ.", [x]))
                    else:
                        a.findings.append(self.f(f"{n}: pull-up {x} {v.value_text(x)} → {rail}.", [x]))
        if not checked:
            return self.done(a, UNKNOWN, "I2C ya da açık drenaj/kollektör pini (datasheet adı/elektriksel bilgisi) bulunamadı.")
        status = OK if not findings else (BAD if any("yok" in f.text for f in findings) else PARTIAL)
        return self.done(a, status, f"{checked} I2C/açık drenaj hattı; değer aralığı I2C 1–10 kΩ, diğerleri 1–100 kΩ.",
                         findings + a.findings)

    def _is_input(self, r: str, p: str) -> bool:
        v = self.v
        name = v.ds_name(r, p)
        text = v.pin_text(r, p)
        if name in _NC_NAMES or _SUPPLY_PIN.match(name or ""):
            return False
        if any(w in text for w in _OUTPUT_TEXT) and not any(w in text for w in ("giris/cikis", "input/output", "i/o")):
            return False
        return bool(_CONTROL_PIN.match(name or "")) or any(w in text for w in _INPUT_TEXT)

    def Q33(self, a: Answer) -> Answer:
        v = self.v
        findings = []
        for r in v.ics():
            for p, n in v.pins_of(r):
                if not self._is_input(r, p):
                    continue
                if not n or all(v.cat(x) in ("test_point", "connector") for x, _q in v.others(n, r)):
                    where = "bağlantısız" if not n else f"{n} yalnız {', '.join(x for x, _q in v.others(n, r)) or 'kendisine'} bağlı"
                    findings.append(self.f(f"{v.label(r, p)} giriş pini boşta ({where}); pull-up/pull-down yok.", [f"{r}.{p}"]))
        for d in v.doc.get("discrepancies") or []:
            if d.get("kind") == "floating_pin" and not any(set(d.get("pins") or []) & set(f.refs) for f in findings):
                findings.append(self.f(f"{d.get('id')}: {d.get('netlist_evidence')}", d.get("pins") or [d.get("refdes")], d.get("block_id")))
        summary = "Datasheet'e göre giriş/kontrol olan pinler; boşta olanlar (yalnız konnektör/test noktası dahil) listelendi."
        return self.done(a, BAD if findings else OK, summary, findings)

    def Q34(self, a: Answer) -> Answer:
        v = self.v
        findings, checked = [], 0
        for r in v.ics():
            for p, n in v.pins_of(r):
                name = v.ds_name(r, p)
                if not name or not _CONTROL_PIN.match(name):
                    continue
                checked += 1
                if n and v.is_rail(n):
                    findings.append(self.f(f"{v.label(r, p)} doğrudan {n} rayına bağlı (direnç yok).", [f"{r}.{p}"]))
        if not checked:
            return self.done(a, UNKNOWN, "Konfigürasyon/kontrol pini (EN, SEL, ADDR, MODE, CFG, BOOT, WP…) bulunamadı.")
        summary = (f"{checked} konfigürasyon/kontrol pini; {len(findings)} tanesi doğrudan raya bağlı. "
                   "Datasheet doğrudan bağlantıyı önerebilir (ör. adres pini); bulgular gözden geçirilmeli.")
        return self.done(a, PARTIAL if findings else OK, summary, findings)

    def Q35(self, a: Answer) -> Answer:
        v = self.v
        buses = defaultdict(list)
        for r in v.ics():
            for p, n in v.pins_of(r):
                name = v.ds_name(r, p)
                if n and (name in ("SDA", "SMBDAT", "SDA/SDI", "SDI/SDA") or
                          (not name and re.search(r"(^|[^A-Z])SDA", _net_short(n).upper()))):
                    buses[n].append(r)
        if not buses:
            return self.done(a, UNKNOWN, "I2C veri pini (SDA) olan entegre bulunamadı.")
        findings, ev = [], []
        for net, devs in buses.items():
            entries = []
            states = defaultdict(list)
            for r in devs:
                addr = {}
                for p, n in v.pins_of(r):
                    name = v.ds_name(r, p)
                    if re.match(r"^(A\d|ADDR\d*|AD\d|ADR\d*|SA\d)$", name or ""):
                        if not n:
                            addr[name] = "boşta"
                        elif v.is_rail(n):
                            addr[name] = "LOW" if n in v.grounds else "HIGH"
                        else:
                            pulls = v.pull_resistors(n)
                            addr[name] = ("LOW" if pulls[0][1] in v.grounds else "HIGH") if len(pulls) == 1 else f"net {n}"
                mpn = v.comps[r].get("mpn") or "?"
                states[(mpn, tuple(sorted(addr.items())))].append(r)
                entries.append({"refdes": r, "mpn": mpn, "type": v.comps[r].get("type"), "address_pins": addr,
                                "datasheet_specs": v.comps[r].get("datasheet_specs") if v.comps[r].get("datasheet_status") == "found" else None})
            for (mpn, addr), rs in states.items():
                if len(rs) > 1:
                    findings.append(self.f(f"{net}: aynı parça ({mpn}) aynı adres pin durumuyla birden çok kez: {', '.join(rs)} → adres çakışması.", rs))
            ev.append({"block_id": CARD, "bus_sda_net": net, "devices": entries})
        a.evidence = ev
        a.findings = findings + [self.f("BRS'de listelenme netlist'ten kontrol edilemez (BRS belgesi yok).")]
        a.summary = f"{len(buses)} I2C veri yolu, {sum(len(d) for d in buses.values())} cihaz."
        return a

    def _prog_items(self) -> list[dict]:
        v = self.v
        out = []
        for r in v.ics():
            if not v.is_programmable(r):
                continue
            banks = defaultdict(list)
            io_nets = []
            for p, n in v.pins_of(r):
                name = v.ds_name(r, p)
                m = re.match(r"^(VCCO|VCCIO|VDDIO|VDDO|VIO)_?(\w*)$", name or "")
                if m:
                    banks[m.group(2) or "-"].append(f"{p} -> {n} ({v.rail_v(n) if v.rail_v(n) is not None else '?'} V)")
                elif n and not v.is_rail(n):
                    peers = [f"{x}.{q}" + (f" [{v.ic_supply_voltage(x):g} V]" if v.cat(x) == 'ic' and v.ic_supply_voltage(x) is not None else "")
                             for x, q in v.others(n, r)[:4]]
                    io_nets.append(f"{r}.{p} {name or ''} -> {n}: {', '.join(peers)}")
            out.append({"block_id": CARD, "device": v.brief(r), "bank_supplies": dict(banks), "io_pins": io_nets[:200],
                        "datasheet": v.datasheet_brief(r)})
        return out

    def Q36(self, a: Answer) -> Answer:
        items = self._prog_items()
        if not items:
            return self.done(a, OK, "FPGA/MCU tanınmadı.")
        a.evidence = items
        a.summary = f"{len(items)} FPGA/MCU."
        return a

    def Q37(self, a: Answer) -> Answer:
        v = self.v
        ev = []
        for r in v.ics():
            if not v.is_programmable(r):
                continue
            for p, n in v.pins_of(r):
                if not n or v.is_rail(n):
                    continue
                targets = []
                for x, q in v.others(n, r):
                    name = v.ds_name(x, q) if v.cat(x) == "ic" else ""
                    if v.kind(x) in ("mosfet", "transistor", "relay") or (name and _CONTROL_PIN.match(name)):
                        targets.append(v.label(x, q) + f" [{v.kind(x)}]")
                    elif v.is_resistor(x):
                        o = v.two_pin_other(x, n)
                        if o and not v.is_rail(o):
                            targets += [v.label(y, z) + f" [{v.kind(y)}] via {x}" for y, z in v.others(o, x)
                                        if v.kind(y) in ("mosfet", "transistor", "relay") or (v.cat(y) == "ic" and _CONTROL_PIN.match(v.ds_name(y, z) or ""))]
                if targets:
                    pulls = [f"{x} {v.value_text(x)} → {rail}" for x, rail, _o in v.pull_resistors(n)]
                    ev.append({"block_id": v.block_of.get(r) or CARD, "pin": v.label(r, p), "net": n,
                               "controls": targets[:6], "pull_resistors": pulls})
        if not ev:
            return self.done(a, OK, "FPGA/MCU pininden doğrudan sürülen güç anahtarı, röle ya da EN/kontrol pini bulunamadı.")
        a.evidence = ev
        a.summary = f"FPGA/MCU'nun sürdüğü {len(ev)} kontrol hattı (reset/konfigürasyon sırasında pinler yüksek empedanslıdır)."
        return a

    def Q38(self, a: Answer) -> Answer:
        v = self.v
        pairs = self._bus_pairs()
        rx_ics = [r for r in v.ics() if any(w in v.text(r) for w in _TRANSCEIVER_WORDS)]
        if not pairs and not rx_ics:
            return self.done(a, OK, "Diferansiyel/çok noktalı hat alıcısı tanınmadı.")
        findings = []
        for r in rx_ics:
            specs = fold(json.dumps(v.comps[r].get("datasheet_specs") or {}, ensure_ascii=False) + " " +
                         str(v.comps[r].get("datasheet_purpose") or "") + " " + str(v.comps[r].get("description") or ""))
            if any(w in specs for w in _FAILSAFE_WORDS):
                a.findings.append(self.f(f"{r}: datasheet'te alıcı fail-safe özelliği var.", [r]))
                continue
            biased = []
            for n1, n2, desc, refs in pairs:
                if not desc.startswith(r + " "):
                    continue
                p1 = [rail for _x, rail, _o in v.pull_resistors(n1)]
                p2 = [rail for _x, rail, _o in v.pull_resistors(n2)]
                if p1 and p2 and (set(p1) != set(p2)):
                    biased.append(desc)
            if biased:
                a.findings.append(self.f(f"{r}: hat öngerilim (pull-up/pull-down) dirençleri var: {', '.join(biased)}", [r]))
            elif r in {d.split(" ")[0] for _a, _b, d, _r in pairs}:
                findings.append(self.f(f"{r}: datasheet'te fail-safe yok ve hatta öngerilim dirençleri bulunamadı; hat boşta "
                                       "kalınca alıcı çıkışı tanımsız olabilir.", [r]))
        if not findings and not a.findings:
            return self.done(a, UNKNOWN, "Alıcı entegresinin hat pinleri tanınmadı.")
        return self.done(a, BAD if findings else OK, "Alıcı entegreleri ve hat öngerilimi incelendi.", findings + a.findings)

    def Q39(self, a: Answer) -> Answer:
        items = [i for i in self._prog_items() if "fpga" in fold(json.dumps(i["device"], ensure_ascii=False))
                 or any("fpga" in fold(str(x)) for x in (i.get("datasheet") or {}).values())]
        if not items:
            return self.done(a, OK, "FPGA tanınmadı.")
        a.evidence = items
        a.summary = f"{len(items)} FPGA."
        return a

    def Q40(self, a: Answer) -> Answer:
        v = self.v
        ev = []
        for r in v.ics():
            ch = v.comps[r].get("circuit_analysis")
            if not ch:
                continue
            ev.append({"block_id": v.block_of.get(r) or CARD, "opamp": v.brief(r), "channels": ch,
                       "supply_pins": [x for x in v.pins_brief(r) if "-> ray" in x], "datasheet": v.datasheet_brief(r),
                       "dc_operating_points": [d for d in v.tk.get("dc_operating_points") or []
                                               if isinstance(d, dict) and d.get("net") in set(v.nets_of(r))][:12]})
        if not ev:
            return self.done(a, OK, "Op-amp tanınmadı (datasheet pin adlarından kanal bulunamadı).")
        a.evidence = ev
        a.summary = f"{len(ev)} op-amp."
        return a

    def Q41(self, a: Answer) -> Answer:
        v = self.v
        findings, checked = [], 0
        for r in v.ics():
            for ch in v.comps[r].get("circuit_analysis") or []:
                checked += 1
                nets = ch.get("nets") or {}
                out_n = nets.get("out")
                used = out_n and any(x for x, _q in v.others(out_n, r) if v.cat(x) != "test_point"
                                     and x not in (ch.get("elements") or []))
                if used:
                    continue
                inv, ninv = nets.get("inv"), nets.get("ninv")
                floating = [k for k, n in (("-IN", inv), ("+IN", ninv)) if not n or (not v.is_rail(n) and len(v.members.get(n, [])) <= 1)]
                if floating:
                    findings.append(self.f(f"{r} kanal {ch.get('channel') or ''}: kullanılmıyor ve {', '.join(floating)} boşta.", [r]))
                else:
                    a.findings.append(self.f(f"{r} kanal {ch.get('channel') or ''}: kullanılmıyor, girişleri bağlı ({ch.get('configuration')}).", [r]))
        multi = [r for r in v.ics() if re.search(r"(dual|quad|ikili|dortlu|hex|octal|\d\s*kanal|\d-channel)", v.text(r))]
        for r in multi:
            if v.comps[r].get("circuit_analysis"):
                continue
            checked += 1
            floating = [v.label(r, p) for p, n in v.pins_of(r) if self._is_input(r, p)
                        and (not n or (not v.is_rail(n) and len(v.members.get(n, [])) <= 1))]
            if floating:
                findings.append(self.f(f"{r} (çok kanallı): boşta giriş pinleri {', '.join(floating[:8])}.", [r]))
        if not checked:
            return self.done(a, OK, "Çok kanallı parça (op-amp kanalı, dual/quad mantık) tanınmadı.")
        return self.done(a, BAD if findings else OK, f"{checked} kanal/çok kanallı parça incelendi.", findings + a.findings)

    def Q42(self, a: Answer) -> Answer:
        v = self.v
        pct = float(getattr(self.s, "derating_percent", 50.0) or 50.0) / 100.0
        findings, checked, unknown = [], 0, 0
        dc = {d.get("net"): d.get("voltage") for d in v.tk.get("dc_operating_points") or [] if isinstance(d, dict)}
        def volt(n):
            x = v.rail_v(n)
            return x if x is not None else dc.get(n) if isinstance(dc.get(n), (int, float)) else None
        for r in v.sorted(v.pop):
            k = v.kind(r)
            nets = v.nets_of(r)
            if k == "capacitor" and len(nets) == 2:
                va, vb = volt(nets[0]), volt(nets[1])
                if va is None or vb is None:
                    continue
                across = abs(va - vb)
                m = _V_RATING.search(str(v.comps[r].get("description") or "") + " " + str(v.comps[r].get("value") or ""))
                if not m:
                    unknown += 1
                    continue
                rating = float(m.group(1).replace(",", "."))
                checked += 1
                if rating > 0 and across > rating * pct:
                    findings.append(self.f(f"{r}: {across:g} V uygulanıyor, anma {rating:g} V (%{across / rating * 100:.0f}; kural %{pct * 100:.0f}).", [r]))
            elif k == "resistor" and len(nets) == 2:
                va, vb = volt(nets[0]), volt(nets[1])
                ohm = v.ohm(r)
                if va is None or vb is None or not ohm:
                    continue
                m = _W_RATING.search(str(v.comps[r].get("description") or ""))
                if not m:
                    unknown += 1
                    continue
                txt = m.group(1)
                w = (float(txt.split("/")[0]) / float(txt.split("/")[1])) if "/" in txt else float(txt.replace(",", "."))
                w = w / 1000 if m.group(2).lower() == "m" else w
                p = (va - vb) ** 2 / ohm
                checked += 1
                if w > 0 and p > w * pct:
                    findings.append(self.f(f"{r}: {p * 1000:.1f} mW harcıyor, anma {w * 1000:g} mW (kural %{pct * 100:.0f}).", [r]))
        summary = (f"Uçlarındaki gerilim bilinen {checked} kondansatör/direnç anma değeriyle karşılaştırıldı (kural %{pct * 100:.0f}); "
                   f"{unknown} parçanın anma değeri açıklamada yok. Entegre ve akım deratingi netlist'ten bilinmez.")
        if not checked:
            return self.done(a, UNKNOWN, summary, findings)
        return self.done(a, BAD if findings else PARTIAL if unknown else OK, summary, findings)

    # ---- Test ----
    def _tp_access(self, net: str) -> list[str]:
        v = self.v
        direct = [r for r, _p in v.members.get(net, []) if v.cat(r) == "test_point"]
        if direct:
            return direct
        via = []
        for x, path in v.series_reach(net, {"resistor", "ferrite", "inductor", "jumper"}, 1):
            via += [f"{r} ({path[0]} üzerinden)" for r, _p in v.members.get(x, []) if v.cat(r) == "test_point"]
        return via

    def Q43(self, a: Answer) -> Answer:
        v = self.v
        if not v.rails:
            return self.done(a, UNKNOWN, "Onaylı ray yok.")
        findings = []
        for n in sorted(v.rails, key=natural_key):
            tps = self._tp_access(n)
            if tps:
                a.findings.append(self.f(f"{n}: {', '.join(tps[:4])}", [tps[0].split(' ')[0]]))
            else:
                findings.append(self.f(f"{n} ({v.rails[n].get('type')}) için test noktası yok.", []))
        status = OK if not findings else (PARTIAL if a.findings else BAD)
        return self.done(a, status, f"{len(v.rails)} ray, {len(findings)} tanesinde test noktası yok.", findings + a.findings)

    def Q44(self, a: Answer) -> Answer:
        v = self.v
        nets = [n for n in v.signal_nets() if v.is_critical(n)]
        if not nets:
            return self.done(a, UNKNOWN, "Ayarlardaki kritik sinyal desenlerine uyan net yok.")
        findings = []
        for n in nets:
            tps = self._tp_access(n)
            if not tps:
                pins = [v.label(r, p) for r, p in v.members[n] if v.cat(r) == "ic"][:3]
                findings.append(self.f(f"{n}: test noktası yok" + (f" ({', '.join(pins)})" if pins else "") + ".",
                                       [x.split(" ")[0] for x in pins[:2]], v.block_for_net(n)))
        status = OK if not findings else (PARTIAL if len(findings) < len(nets) else BAD)
        return self.done(a, status, f"{len(nets)} kritik sinyal (desen: {', '.join(getattr(self.s, 'critical_signals', [])[:6])}…), "
                         f"{len(findings)} tanesinde test noktası yok.", findings)

    def Q45(self, a: Answer) -> Answer:
        v = self.v
        tps = v.test_points()
        if not tps:
            return self.done(a, UNKNOWN, "Test noktası yok.")
        findings = []
        for r in tps:
            nets = v.nets_of(r)
            if not nets:
                findings.append(self.f(f"{r} bağlantısız.", [r]))
                continue
            n = nets[0]
            target = n
            if _AUTO_NET.match(_net_short(n)):
                others = [x for x, _q in v.others(n, r)]
                if len(others) == 1 and v.is_resistor(others[0]):
                    target = v.two_pin_other(others[0], n) or n
            if _AUTO_NET.match(_net_short(target)):
                findings.append(self.f(f"{r} otomatik adlı net'te ({target}); ölçülen sinyal adından anlaşılmıyor.", [r]))
        tp_pre = {p.upper() for p in ("TP", "T")}
        odd = [r for r in tps if refdes_prefix(r) not in tp_pre]
        if odd:
            findings.append(self.f(f"Test noktası öneki standart değil: {', '.join(odd[:10])}", odd[:4]))
        status = OK if not findings else (PARTIAL if len(findings) < len(tps) else BAD)
        return self.done(a, status, f"{len(tps)} test noktası; etiket metni (silk) netlist'te yok, net adı ve refdes kontrol edildi.",
                         findings)

    def Q46(self, a: Answer) -> Answer:
        v = self.v
        jt = {}
        for r in v.ics():
            pins = {}
            for p, n in v.pins_of(r):
                name = v.ds_name(r, p)
                if name in _JTAG:
                    pins["TRST" if "TRST" in name else name] = (p, n)
            if {"TDI", "TDO"} <= set(pins):
                jt[r] = pins
        if not jt:
            return self.done(a, UNKNOWN, "JTAG pinli (TDI/TDO) entegre bulunamadı.")
        findings = []
        conn_nets = {n: j for j in v.connectors() for n in v.nets_of(j)}
        def reach(n):
            nets = {n} | {x for x, _p in v.series_reach(n, {"resistor", "ferrite"}, 1)} if n else set()
            return nets
        tdi_of = {}
        for r, pins in jt.items():
            for x in reach(pins["TDI"][1]):
                tdi_of.setdefault(x, []).append(r)
        chain_next = {}
        for r, pins in jt.items():
            tdo_nets = reach(pins["TDO"][1])
            nxt = [x for n in tdo_nets for x in tdi_of.get(n, []) if x != r]
            to_conn = [conn_nets[n] for n in tdo_nets if n in conn_nets]
            wrong = [x for n in tdo_nets for x, pp in jt.items() if x != r and pp["TDO"][1] == n]
            if wrong:
                findings.append(self.f(f"{r}.TDO başka bir TDO'ya ({', '.join(wrong)}) bağlı: yön hatalı.", [f"{r}.{pins['TDO'][0]}"]))
            if nxt:
                chain_next[r] = nxt[0]
            elif to_conn:
                chain_next[r] = f"konnektör {to_conn[0]}"
            else:
                findings.append(self.f(f"{r}.TDO ne başka bir TDI'ya ne konnektöre gidiyor.", [f"{r}.{pins['TDO'][0]}"]))
        starts = [r for r, pins in jt.items() if any(n in conn_nets for n in reach(pins["TDI"][1]))]
        chain = []
        for s in starts[:1]:
            cur, guard = s, 0
            while cur in jt and guard < 50:
                chain.append(cur)
                cur = chain_next.get(cur)
                guard += 1
            if cur:
                chain.append(str(cur))
        if not starts:
            findings.append(self.f("Zincirin ilk TDI'si konnektöre ulaşmıyor.", []))
        for r, pins in jt.items():
            if "TMS" in pins and pins["TMS"][1]:
                if not [x for x, rail, _o in v.pull_resistors(pins["TMS"][1]) if v.rail_type(rail) == "positive_supply"]:
                    findings.append(self.f(f"{r}.TMS ({pins['TMS'][1]}) pull-up yok.", [f"{r}.{pins['TMS'][0]}"]))
            if "TRST" in pins and pins["TRST"][1]:
                if not [x for x, rail, _o in v.pull_resistors(pins["TRST"][1]) if rail in v.grounds]:
                    findings.append(self.f(f"{r}.TRST ({pins['TRST'][1]}) pull-down yok.", [f"{r}.{pins['TRST'][0]}"]))
        volts = {r: v.ic_supply_voltage(r) for r in jt}
        if len({x for x in volts.values() if x is not None}) > 1:
            findings.append(self.f("Zincirdeki entegrelerin beslemeleri farklı: " + ", ".join(
                f"{r} {x:g} V" for r, x in volts.items() if x is not None) + "; seviye uyumunu kontrol edin.", list(jt)[:4]))
        findings.append(self.f("BSDL dosyalarının varlığı netlist'ten kontrol edilemez.", []))
        summary = f"JTAG zinciri: {' → '.join(chain) if chain else 'kurulamadı'}."
        real = [f for f in findings if not f.text.startswith("BSDL")]
        return self.done(a, BAD if real else PARTIAL, summary, findings)

    def Q47(self, a: Answer) -> Answer:
        v = self.v
        supplies = [n for n, r in v.rails.items() if r.get("type") in ("positive_supply", "negative_supply")]
        if not supplies:
            return self.done(a, UNKNOWN, "Onaylı besleme rayı yok.")
        findings = []
        for n in sorted(supplies, key=natural_key):
            links = []
            for r, _p in v.members.get(n, []):
                k = v.kind(r)
                o = v.two_pin_other(r, n)
                if not o or o in v.grounds:
                    continue
                ohm = v.ohm(r) if k == "resistor" else None
                if k == "jumper" or (k == "resistor" and ohm is not None and ohm <= 1.0):
                    links.append(f"{r} ({v.value_text(r)})")
            sense = [r for r, _p in v.members.get(n, []) if v.cat(r) == "ic" and re.search(r"(current sense|akim olc|shunt|ina\d)", v.text(r))]
            if links or sense:
                a.findings.append(self.f(f"{n}: {', '.join(links + sense)}", [(links + sense)[0].split(' ')[0]]))
            else:
                findings.append(self.f(f"{n}: 0 Ω link, şönt, jumper ya da akım ölçme entegresi yok.", []))
        status = OK if not findings else (PARTIAL if a.findings else BAD)
        return self.done(a, status, f"{len(supplies)} besleme rayı, {len(findings)} tanesinin akımı ölçülemiyor/ayrılamıyor.",
                         findings + a.findings)

    def Q48(self, a: Answer) -> Answer:
        v = self.v
        tps = v.test_points()
        if not tps:
            return self.done(a, UNKNOWN, "Test noktası yok.")
        target = float(getattr(self.s, "tp_series_ohm", 10_000.0) or 10_000.0)
        findings, ok = [], 0
        for r in tps:
            nets = v.nets_of(r)
            if not nets or nets[0] in v.grounds:
                continue
            n = nets[0]
            others = [x for x, _q in v.others(n, r)]
            if len(others) == 1 and v.is_resistor(others[0]):
                res = others[0]
                ohm = v.ohm(res)
                if ohm is not None and abs(ohm - target) <= target * 0.01:
                    ok += 1
                else:
                    findings.append(self.f(f"{r}: seri direnç {res} {v.value_text(res)} (beklenen {target / 1000:g} kΩ).", [r, res]))
            else:
                where = "rayda" if v.is_rail(n) else "sinyal net'inde"
                findings.append(self.f(f"{r}: doğrudan {where} ({n}); seri {target / 1000:g} kΩ direnç yok.", [r]))
        checked = ok + len(findings)
        if not checked:
            return self.done(a, UNKNOWN, "Ground dışı test noktası yok.")
        status = OK if not findings else (PARTIAL if ok else BAD)
        return self.done(a, status, f"Ground dışı {checked} test noktası; {ok} tanesinde {target / 1000:g} kΩ seri direnç var "
                         "(değer netlist'teki değer/açıklamadan okundu).", findings)

    def custom(self, a: Answer) -> Answer:
        v = self.v
        a.evidence = [{"block_id": CARD, "board_summary": {k: (v.doc.get("board_summary") or {}).get(k) for k in
                                                           ("executive", "power_architecture", "signal_chain", "interfaces")},
                       "blocks": [{"block_id": b, "name": x.get("name"), "function": x.get("function"),
                                   "summary": x.get("summary")} for b, x in v.blocks.items()],
                       "verified_rails": [{"net": n, "type": r.get("type"), "voltage": r.get("nominal_voltage")}
                                          for n, r in v.rails.items()]}]
        a.summary = "Kullanıcının eklediği soru; kart özeti ve bloklarla model değerlendirir."
        return a


def _supply_specs(v: BoardView, r: str) -> dict | None:
    specs = (v.comps.get(r) or {}).get("datasheet_specs")
    if not isinstance(specs, dict):
        return None
    keep = {k: x for k, x in specs.items() if re.search(r"(akim|current|tuketim|consumption|icc|idd|iq|guc|power)", fold(k))}
    return keep or None


def run_code_checks(doc: dict, settings, board=None, questions: list[Question] | None = None) -> list[Answer]:
    view = BoardView(doc, board, settings)
    checks = _Checks(view, settings)
    out = []
    for q in questions or active_questions(settings):
        a = Answer(q.qid, q.group, q.text, q.method, source=q.method)
        fn = getattr(checks, q.qid, None) if q.qid.startswith("Q") else checks.custom
        try:
            a = fn(a) if fn else checks.done(a, UNKNOWN, "Netlist'ten cevaplanamaz; elle kontrol edin.")
        except Exception as exc:     # tek bir kontrolün hatası diğerlerini durdurmasın
            a = checks.done(a, UNKNOWN, f"Kod kontrolü yapılamadı ({type(exc).__name__}: {exc}).")
        if q.method in ("model", "hybrid") and a.evidence:
            a.status = PENDING
        elif q.method in ("model", "hybrid") and not a.summary:
            a.status = UNKNOWN
        if a.status == PENDING or a.evidence:
            a.evidence = a.evidence[:MAX_EVIDENCE * 4]
        out.append(a)
    return out


# --------------------------------------------------------------------------------------------------------------
# Model
# --------------------------------------------------------------------------------------------------------------

SYSTEM_REVIEW = """You are an experienced electrical/electronic board DESIGN REVIEW and TEST DESIGN engineer. You \
answer design-review checklist questions for ONE part of a board (a functional block, or the whole board). \
Connectivity in the evidence comes from the netlist and is exact; datasheet data may contain errors. Use only the \
given evidence and datasheets; never invent part numbers, values, currents or limits. If the evidence is not enough \
to decide, use status "degerlendirilemedi" and say exactly what is missing. Write a DETAILED reasoning for every \
question: which parts, pins, nets and values you checked, what the datasheet requires, what the board has, why the \
result follows, the risk and what should be done. All text values in Turkish; JSON keys \
in English. Answer ONLY with the JSON object of the response template."""


def review_messages(payload: dict) -> list[dict]:
    return [{"role": "system", "content": SYSTEM_REVIEW},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]


RESPONSE_TEMPLATE = {"answers": [{"id": "Q22", "status": "uygun | uygun_degil | kismen | degerlendirilemedi",
                                  "reasoning": "Ayrıntılı Türkçe gerekçe: kontrol edilen parça/pin/net/değer, datasheet'in istediği, kartta olan, sonuç, risk ve öneri",
                                  "findings": [{"text": "Türkçe bulgu", "refs": ["U3", "U3.4"]}]}]}


def _group_key(item: dict) -> str:
    return str(item.get("block_id") or CARD)


def build_requests(view: BoardView, answers: list[Answer], settings, budget_tokens: int,
                   chars_per_token: float = 3.0, max_output_tokens: int = 8192) -> list[dict]:
    """Blok başına (ve KART) istek yükleri. Bütçeyi aşan yük, soru ve kanıt parçalarına bölünür."""
    from .tokens import estimate_tokens
    pending = [a for a in answers if a.status == PENDING]
    by_group: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for a in pending:
        for item in a.evidence:
            by_group[_group_key(item)][a.qid].append({k: x for k, x in item.items() if k != "block_id"})
    qtext = {a.qid: a for a in answers}
    out = []

    def base(group: str) -> dict:
        if group == CARD:
            block = {"scope": "kart", "board": (view.doc.get("meta") or {}).get("board_name"),
                     "blocks": [{"block_id": b, "name": x.get("name")} for b, x in view.blocks.items()]}
        else:
            b = view.blocks.get(group) or {}
            block = {"scope": "blok", "block_id": group, "name": b.get("name"), "function": b.get("function"),
                     "summary": b.get("summary"), "signal_flow": b.get("signal_flow"),
                     "components": [view.brief(r) for r in b.get("components") or [] if view.cat(r) in ("ic", "connector", "discrete")][:60]}
        return {"task": "Answer each design review question for this scope using the evidence.",
                "scope": block,
                "rules": {"derating_percent": getattr(settings, "derating_percent", 50.0),
                          "max_ambient_c": getattr(settings, "max_ambient_c", 85.0),
                          "status_values": list(STATUSES)},
                "verified_rails": [{"net": n, "type": r.get("type"), "voltage": r.get("nominal_voltage")}
                                   for n, r in view.rails.items()],
                "questions": [], "response_template": RESPONSE_TEMPLATE}

    def size(p):
        return estimate_tokens(p, chars_per_token)

    for group in sorted(by_group, key=lambda g: (g == CARD, natural_key(g))):
        cur = base(group)
        for qid, items in by_group[group].items():
            a = qtext[qid]
            entry = {"id": qid, "question": a.question,
                     "code_findings": [f.text for f in a.findings if f.block_id in (None, group) or group == CARD][:30],
                     "evidence": []}
            for item in items:
                entry["evidence"].append(item)
                if size(cur) + size(entry) > budget_tokens and (cur["questions"] or len(entry["evidence"]) > 1):
                    entry["evidence"].pop()
                    if entry["evidence"]:
                        cur["questions"].append(entry)
                        entry = dict(entry, evidence=[])
                    if cur["questions"]:
                        out.append({"group": group, "payload": cur})
                    cur = base(group)
                    entry["evidence"].append(item)
                    if size(cur) + size(entry) > budget_tokens:     # tek kanıt bile sığmıyor: kısalt
                        entry["evidence"][-1] = _shrink(item, budget_tokens, chars_per_token)
            if entry["evidence"]:
                cur["questions"].append(entry)
        if cur["questions"]:
            out.append({"group": group, "payload": cur})
    # Ayrıntılı gerekçe (kullanıcı isteği, 2026-12-07): cevap çıktı sınırına sığsın diye çağrı başına soru sayısı
    # sınırlı (soru başına ~700 token).
    per_call = max(3, int(max_output_tokens * 0.6 / 700))
    split = []
    for req in out:
        qs = req["payload"]["questions"]
        for i in range(0, len(qs), per_call):
            split.append({"group": req["group"], "payload": dict(req["payload"], questions=qs[i:i + per_call])})
    return split


def _shrink(item: dict, budget_tokens: int, chars_per_token: float) -> dict:
    """Bütçeye sığmayan tek kanıtın uzun listelerini ve datasheet'ini kısaltır (veri uydurulmaz, kısaltıldığı yazılır)."""
    out = {}
    for k, x in item.items():
        if k == "datasheet" and isinstance(x, dict):
            out[k] = {kk: x.get(kk) for kk in ("refdes", "mpn", "type", "purpose") if x.get(kk)}
            out["note"] = "datasheet bütçe nedeniyle kısaltıldı"
        elif isinstance(x, list) and len(x) > 40:
            out[k] = x[:40]
            out.setdefault("note", f"{k} listesi ilk 40 öğeyle kısaltıldı")
        else:
            out[k] = x
    return out


def _impact(it: dict) -> tuple[bool | None, str]:
    """``affects_function`` (true/false, "evet"/"hayır") ve ``impact`` metni; belirtilmemişse None."""
    v = it.get("affects_function")
    if isinstance(v, str):
        v = {"true": True, "evet": True, "yes": True, "false": False, "hayir": False, "no": False}.get(
            fold(v).strip())
    if not isinstance(v, bool):
        v = None
    text = str(it.get("impact") or "").strip()
    return v, (text if v else "")


def _is_warning(fd: dict, text: str) -> bool:
    """Bulgu uyarı mı: ``warning`` true/"evet" ya da metin "UYARI" ile başlıyor."""
    v = fd.get("warning")
    if isinstance(v, str):
        v = fold(v).strip() in ("true", "evet", "yes")
    return v is True or fold(text).lstrip().startswith(("uyari", "warning"))


def _parse_answers(obj, asked: set[str], refdes: set[str]) -> tuple[dict[str, dict], list[str]]:
    errors = []
    if isinstance(obj, dict) and "answers" not in obj and len(obj) == 1 and isinstance(next(iter(obj.values())), (dict, list)):
        inner = next(iter(obj.values()))
        obj = inner if isinstance(inner, dict) else {"answers": inner}
    if isinstance(obj, list):
        obj = {"answers": obj}
    items = obj.get("answers") if isinstance(obj, dict) else None
    if not isinstance(items, list):
        return {}, ['the JSON object must have an "answers" array (see response_template)']
    got = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        qid = str(it.get("id") or "").strip().upper()
        if qid not in asked:
            continue
        status = fold(str(it.get("status") or "")).replace(" ", "_").replace("ğ", "g")
        status = {"uygun_degil": BAD, "uygun": OK, "kismen": PARTIAL, "degerlendirilemedi": UNKNOWN,
                  "not_ok": BAD, "ok": OK, "partial": PARTIAL, "unknown": UNKNOWN,
                  "uygulanmaz": NA, "not_applicable": NA, "n/a": NA}.get(status)
        if status is None:
            errors.append(f"{qid}: status must be one of {', '.join(STATUSES)}, {NA}")
            continue
        findings = []
        for fd in it.get("findings") or []:
            if isinstance(fd, str):
                fd = {"text": fd, "refs": []}
            if not isinstance(fd, dict) or not str(fd.get("text") or "").strip():
                continue
            refs = [str(r) for r in (fd.get("refs") or []) if isinstance(r, str)]
            good = [r for r in refs if r.split(".")[0] in refdes]
            text = str(fd["text"]).strip()
            bad = [r for r in refs if r not in good]
            if bad:
                text += T(f" [kod: kartta olmayan refdes atıldı: {', '.join(bad)}]",
                          f" [code: refdes not on the board removed: {', '.join(bad)}]")
            aff, impact = _impact(fd)
            warn = _is_warning(fd, text)
            if warn and not fold(text).startswith(("uyari", "warning")):
                text = T("UYARI: ", "WARNING: ") + text
            findings.append({"text": text, "refs": good, "affects_function": aff, "impact": impact, "warning": warn})
        reasoning = str(it.get("reasoning") or "").strip()
        # Konnektörden gelen girişte eksik pull-up/pull-down uyarıdır (kullanıcı kararı, 2026-12-18): bulguların
        # hepsi uyarıysa "uygun değil" olmaz, "kısmen" olur.
        if status == BAD and findings and all(f["warning"] for f in findings):
            status = PARTIAL
            reasoning += (" " if reasoning else "") + T(
                "[kod: bulguların hepsi konnektörden gelen sinyal uyarısı (karşı kartta olabilir); 'uygun değil' "
                "yerine 'kısmen'.]",
                "[code: all findings are warnings about connector-fed signals (the bias may be on the mating board); "
                "'partially' instead of 'not compliant'.]")
        label = parse_label(it.get("label")) if status in (BAD, PARTIAL) else ""
        got[qid] = {"status": status, "reasoning": reasoning, "findings": findings, "label": label}
    missing = sorted(asked - set(got))
    if missing:
        errors.append(f"answers missing for: {', '.join(missing)}")
    return got, errors


def ask_model(payload: dict, client, refdes: set[str], max_rounds: int = 3,
              system: str | None = None, issues_out: list | None = None,
              flags: dict | None = None, need_out: list | None = None,
              images: list | None = None) -> tuple[dict[str, dict], str | None]:
    """Bir istek: (soru → cevap, sorun notu). Eksik cevaplar düzeltme turunda istenir; turlar bitince alınanlar kalır."""
    from .llm.client import JSONParseError, empty_answer_note, parse_json_response
    from .llm.prompts import correction_message
    asked = {q["id"] for q in payload["questions"]}
    convo = review_messages(payload)
    if system:
        convo[0] = {"role": "system", "content": system}
    if images:              # BRS tabloları/şekilleri: JSON'dan sonra etiketli resimler (OpenAI uyumlu image_url)
        parts = [{"type": "text", "text": convo[1]["content"]}]
        for img in images:
            parts += [{"type": "text", "text": f"{img.label}: {img.caption}"},
                      {"type": "image_url", "image_url": {"url": img.data_url()}}]
        convo[1] = {"role": "user", "content": parts}
    best: dict[str, dict] = {}
    problem = None
    issues: list[dict] = []
    for _ in range(max(1, max_rounds)):
        res = client.chat(convo, json_mode=True)
        text = res.content or ""
        if not text.strip():
            problem = empty_answer_note(res)
            if res.reasoning or res.finish_reason == "length":
                if flags is not None and res.finish_reason == "length":
                    flags["exhausted"] = True       # çıktı sınırı düşünmeye harcandı: daha az soruyla denenebilir
                break
            continue
        try:
            obj = parse_json_response(text)
            if flags is not None:
                flags.setdefault("objs", []).append(obj)
            if asked:
                got, errors = _parse_answers(obj, asked, refdes)
            else:                           # yalnız uyumsuzluk kontrolü: cevapta "other_issues" listesi olmalı
                got = {}
                errors = [] if isinstance(obj, dict) and isinstance(obj.get("other_issues"), list) else \
                    ['the JSON object must have an "other_issues" array (see response_template)']
            found = _parse_issues(obj, refdes)
            if need_out is not None and isinstance(obj, dict) and isinstance(obj.get("need_datasheets"), list):
                need_out[:] = [str(x).strip() for x in obj["need_datasheets"] if isinstance(x, (str, int))]
            if found or not issues:
                issues = found        # son geçerli turun listesi (turlar arası tekrar olmasın)
        except JSONParseError as exc:
            got, errors = {}, [f"invalid JSON: {exc}"]
        best.update(got)
        if not errors:
            if issues_out is not None:
                issues_out.extend(issues)
            return best, None
        problem = "; ".join(errors)
        convo = convo + [{"role": "assistant", "content": text}, correction_message(errors)]
    if issues_out is not None:
        issues_out.extend(issues)
    return best, problem


def _parse_issues(obj, refdes: set[str]) -> list[dict]:
    """``other_issues``: refs'i karttaki parçalara süzer (kartta olmayan atılır ve yazılır); metinsiz kayıt atılır."""
    items = obj.get("other_issues") if isinstance(obj, dict) else None
    out = []
    for it in items if isinstance(items, list) else []:
        if isinstance(it, str):
            it = {"text": it}
        if not isinstance(it, dict):
            continue
        text = str(it.get("text") or it.get("description") or it.get("reasoning") or "").strip()
        if not text:
            continue
        refs = it.get("refs") or []
        refs = [refs] if isinstance(refs, str) else [str(r) for r in refs if isinstance(r, (str, int))]
        good = [r for r in refs if r.split(".")[0] in refdes]
        bad = [r for r in refs if r not in good]
        if bad:
            text += T(f" [kod: kartta olmayan refdes atıldı: {', '.join(bad)}]",
                      f" [code: refdes not on the board removed: {', '.join(bad)}]")
        sev = fold(str(it.get("severity") or "")).strip()
        sev = {"yuksek": "high", "orta": "medium", "dusuk": "low"}.get(sev, sev)
        aff, impact = _impact(it)
        if _is_warning(it, text) and not fold(text).startswith(("uyari", "warning")):
            text = T("UYARI: ", "WARNING: ") + text
        out.append({"kind": str(it.get("kind") or "").strip() or "diğer", "text": text, "refs": good,
                    "affects_function": aff, "impact": impact,
                    "datasheet_claim": str(it.get("datasheet_claim") or "").strip(),
                    "netlist_evidence": str(it.get("netlist_evidence") or "").strip(),
                    "reasoning": str(it.get("reasoning") or "").strip() if it.get("text") else "",
                    "severity": sev if sev in ("low", "medium", "high") else None})
    return out


def _merge_status(statuses: list[str]) -> str:
    s = set(statuses)
    if BAD in s:
        return BAD
    if PARTIAL in s or (OK in s and UNKNOWN in s):
        return PARTIAL
    if s == {OK}:
        return OK
    return UNKNOWN


def run_model_checks(view: BoardView, answers: list[Answer], client, settings, budget_tokens: int,
                     chars_per_token: float = 3.0, max_rounds: int = 3,
                     progress: Callable[[int, int, str], None] | None = None,
                     cancelled: Callable[[], bool] | None = None,
                     max_output_tokens: int = 8192) -> tuple[int, list[str]]:
    """Bekleyen soruları modele sorar, cevapları ``answers`` üzerine yazar. (çağrı sayısı, notlar)."""
    requests = build_requests(view, answers, settings, budget_tokens, chars_per_token, max_output_tokens)
    report = progress or (lambda *_: None)
    by_q: dict[str, list[tuple[str, dict]]] = defaultdict(list)
    notes, calls = [], 0
    for i, req in enumerate(requests):
        if cancelled and cancelled():
            notes.append("Kullanıcı durdurdu; kalan model soruları değerlendirilmedi.")
            break
        group = req["group"]
        qs = ", ".join(q["id"] for q in req["payload"]["questions"])
        report(i, len(requests), f"{group}: {qs}")
        try:
            got, problem = ask_model(req["payload"], client, view.refdes, max_rounds)
        except Exception as exc:          # noqa: BLE001 - bir isteğin hatası diğerlerini durdurmasın
            got, problem = {}, f"{type(exc).__name__}: {exc}"
        calls += 1
        if problem:
            notes.append(f"{group} ({qs}): {problem}")
        for qid, ans in got.items():
            by_q[qid].append((group, ans))
    report(len(requests), len(requests), "Tamamlandı")
    for a in answers:
        if a.status != PENDING:
            continue
        parts = by_q.get(a.qid) or []
        if not parts:
            a.status = UNKNOWN
            a.summary = (a.summary + " " if a.summary else "") + T("Model cevabı alınamadı.", "No model answer.")
            continue
        a.status = _merge_all(parts)[0]
        a.source = a.method
        for group, ans in parts:
            prefix = "" if len(parts) == 1 or group == CARD else f"{group}: "
            if ans["reasoning"]:
                a.model_notes.append(prefix + ans["reasoning"])
            for fd in ans["findings"]:
                block = None if group == CARD else group
                a.findings.append(Finding(fd["text"], fd["refs"], block, "model", fd.get("affects_function"),
                                          fd.get("impact", "")))
    return calls, notes


def same_board(doc: dict, board) -> bool:
    """Yüklü kart, analiz dosyasının netlist'iyle aynı mı (netlist özeti)."""
    h = (doc.get("meta") or {}).get("netlist_hash")
    return board is not None and bool(h) and h == getattr(board.netlist, "sha256", None)


@dataclass
class _NoNetlist:
    """Netlist'siz kaynak: analiz dosyasının netlist özeti; netlist bileşeni ve sorunu yok."""
    sha256: str | None
    components: dict = field(default_factory=dict)
    issues: list = field(default_factory=list)


class DatasheetFolder:
    """Tasarım kontrolü için netlist'siz datasheet klasörü (kullanıcı kararı, 2026-12-17: sayfadan "Netlist aç…"
    kalktı). Datasheet'ler analiz dosyasındaki parçaların MPN'leriyle eşleştirilir (pasifler hariç); ``LoadedBoard``
    yerine geçer (``datasheet_for``, ``matches``, ``netlist.sha256`` = analiz dosyasının netlist özeti)."""

    def __init__(self, doc: dict, folder, progress=None) -> None:
        from .datasheets.loader import scan_datasheets
        from .datasheets.matching import DatasheetMatcher
        report = progress or (lambda *_: None)
        report(0, 2, "Datasheet'ler taranıyor")
        self.folder = str(folder)
        self.datasheets = scan_datasheets(folder)
        self.netlist = _NoNetlist((doc.get("meta") or {}).get("netlist_hash"))
        report(1, 2, "Eşleştiriliyor")
        matcher = DatasheetMatcher(self.datasheets.datasheets)
        self.matches = {}
        for c in doc.get("components") or []:
            if not isinstance(c, dict) or not c.get("refdes") or c.get("category") == "passive":
                continue
            m = matcher.match(c.get("mpn"))
            if m.datasheet is not None:
                self.matches[c["refdes"]] = m
        report(2, 2, "Tamamlandı")

    def datasheet_for(self, refdes: str):
        m = self.matches.get(refdes)
        return m.datasheet if m is not None else None

    @property
    def file_count(self) -> int:
        return len(self.datasheets.datasheets)


def with_board_datasheets(doc: dict, board) -> tuple[dict, list[str]]:
    """Analiz dosyasında datasheet'i olmayan (pasif dışı) parçalara yüklü datasheet klasöründen eşleşen datasheet'i
    ekler (kullanıcı isteği, 2026-12-07: tasarım kontrolüne netlist + datasheet klasörü verilebilsin). Yalnız aynı
    kartın netlist'iyle; analiz dosyası değişmez (kopya döner). Bağlantılar analiz dosyasından gelir."""
    if not same_board(doc, board):
        return doc, []
    from .payload import _prune
    added = []
    out = None
    for i, c in enumerate(doc.get("components") or []):
        if not isinstance(c, dict) or c.get("datasheet_status") == "found" or c.get("category") == "passive":
            continue
        ds = board.datasheet_for(c.get("refdes") or "")
        if ds is None:
            continue
        if out is None:
            import copy
            out = copy.deepcopy(doc)
        oc = out["components"][i]
        oc.update({"datasheet_status": "found", "datasheet_source": "review_datasheet_dir",
                   "datasheet_purpose": ds.purpose, "datasheet_specs": _prune(ds.specs), "datasheet_notes": _prune(ds.notes)})
        if not oc.get("type") and ds.part_type:
            oc["type"] = ds.part_type
        dsp = {p.number: p for p in ds.pins}
        for pin in oc.get("pins") or []:
            d = dsp.get(str(pin.get("pin")))
            if d is not None:
                pin.update({"datasheet_name": d.name, "datasheet_function": d.function,
                            "datasheet_electrical": d.electrical, "datasheet_connection": d.connection,
                            "datasheet_details": d.details})
        added.append(oc["refdes"])
    return (out if out is not None else doc), added


def code_result(doc: dict, settings, board=None, source: str = "") -> ReviewResult:
    """Kod kontrolleri; model isteyen sorular ``model_bekliyor`` durumunda kalır."""
    doc, added = with_board_datasheets(doc, board)
    view = BoardView(doc, board, settings)
    answers = run_code_checks(doc, settings, board)
    result = ReviewResult(answers, (doc.get("meta") or {}).get("board_name") or "", source)
    result.netlist_hash = (doc.get("meta") or {}).get("netlist_hash") or ""
    result.issues = analysis_issues(doc)
    if view.board is None:
        result.notes.append("Aynı kartın netlist'i yüklü değil: netlist dönüştürücü uyarıları ve part_number kullanılmadı.")
    if added:
        result.notes.append(f"Analiz dosyasında datasheet'i olmayan {len(added)} parçaya datasheet klasöründen eşleşen "
                            f"datasheet eklendi: {', '.join(added[:20])}" + (" …" if len(added) > 20 else ""))
    return result


def analysis_issues(doc: dict) -> list[Issue]:
    """Analiz dosyasının uyumsuzluk kayıtları (kod tespiti + modelin kararı) "sorular dışı" listesine."""
    from .discrepancy import KIND_LABELS
    decisions = ({"netlist_trusted": "netlist trusted", "datasheet_trusted": "datasheet trusted",
                  "unresolved": "unresolved"} if is_en() else
                 {"netlist_trusted": "netlist doğru kabul edildi", "datasheet_trusted": "datasheet doğru kabul edildi",
                  "unresolved": "çözülmedi"})
    out = []
    for d in doc.get("discrepancies") or []:
        if not isinstance(d, dict):
            continue
        dec = decisions.get(d.get("model_decision"), d.get("model_decision") or "")
        reasoning = "; ".join(x for x in (T("Karar: ", "Decision: ") + dec if dec else "", d.get("reasoning") or "",
                                          T("insan kontrolü gerekli", "human check needed")
                                          if d.get("needs_human_check") else "") if x)
        kind_label = (str(d.get("kind") or "").replace("_", " ") if is_en()
                      else KIND_LABELS.get(d.get("kind"), d.get("kind") or ""))
        out.append(Issue(str(d.get("id") or ""), d.get("kind") or "",
                         f"{d.get('refdes') or ''}: {kind_label}",
                         list(d.get("pins") or []) or ([d["refdes"]] if d.get("refdes") else []), d.get("block_id"),
                         d.get("datasheet_claim") or "", d.get("netlist_evidence") or "", reasoning,
                         d.get("severity"), "analiz"))
    return out


def mark_unanswered(answers: list[Answer], reason: str) -> None:
    for a in answers:
        if a.status == PENDING:
            a.status = UNKNOWN
            a.summary = (a.summary + " " if a.summary else "") + reason


def run_review(doc: dict, settings, board=None, client=None, budget_tokens: int = 40_000, chars_per_token: float = 3.0,
               max_rounds: int = 3, progress=None, cancelled=None, source: str = "", model_name: str | None = None,
               max_output_tokens: int = 8192) -> ReviewResult:
    result = code_result(doc, settings, board, source)
    result.model = model_name
    if client is None:
        mark_unanswered(result.answers, T("Model seçilmediği için değerlendirilmedi.", "Not evaluated: no model selected."))
        return result
    view = BoardView(with_board_datasheets(doc, board)[0], board, settings)
    calls, notes = run_model_checks(view, result.answers, client, settings, budget_tokens, chars_per_token, max_rounds,
                                    progress, cancelled, max_output_tokens)
    result.calls = calls
    result.notes += notes
    return result



# --------------------------------------------------------------------------------------------------------------
# Analiz dosyası olmadan: netlist + datasheet'ten belge (kullanıcı isteği, 2026-12-07)
# --------------------------------------------------------------------------------------------------------------

def board_document(board, config, rails: list[dict] | None = None, blocks=None, discrepancies=None,
                   budget: int | None = None) -> tuple[dict, list[str]]:
    """Analiz dosyası yokken yüklü netlist (+ datasheet klasörü) ile kart bilgi belgesi: bağlantılar, raylar,
    bloklar, datasheet'ler ve kod çözümlemeleri doldurulur; model yorum alanları (işlev, özet, rol) boş kalır.
    ``rails`` verilmezse ray tespitinin varsayılan işaretli satırları kabul edilir (CLI gibi) ve notta yazılır."""
    from .blocks import analyse_blocks
    from .discrepancy import find_discrepancies
    from .output_estimate import output_budget
    from .pipeline.assemble import assemble_model_json
    from .rails import detect_rails, verified_rails
    from .tokens import block_budget
    notes = []
    t = config.thresholds
    if not rails:
        cands = detect_rails(board, config.patterns, t.rail_ic_count)
        rails = verified_rails(cands, cands)
        notes.append("Raylar ray onay ekranından geçmedi: tespitin varsayılan işaretli rayları kullanıldı ("
                     + ", ".join(r["net"] for r in rails[:20]) + (" …" if len(rails) > 20 else "") + ").")
    else:
        notes.append("Raylar: ray onay ekranında onaylanan liste.")
    if discrepancies is None and blocks is not None:
        discrepancies = find_discrepancies(board, rails, config.patterns)
    if blocks is None:
        if budget is None:
            budget = block_budget(config)[0] or 40_000
        blocks, discrepancies = analyse_blocks(
                              board, rails, config.patterns, budget, chars_per_token=t.chars_per_token,
                              max_ics=t.block_max_ics, min_components=t.block_min_components, hub_min_nets=t.hub_min_nets, hub_min_ics=t.hub_min_ics,
                              output_budget=output_budget(config), output_factor=t.output_token_factor,
                              local_rail_max=t.local_rail_max)
    doc = assemble_model_json(board, rails, blocks, discrepancies, "netlist", "", {}, test_plan=False)
    doc["meta"]["model"] = {"id": None, "name": None, "role": "netlist_only"}
    notes.append(f"Analiz dosyası yok: belge netlist'ten kuruldu ({len(doc['components'])} parça, "
                 f"{len(doc['blocks'])} blok); blokların işlev/özet bilgisi yok.")
    return doc, notes


# --------------------------------------------------------------------------------------------------------------
# Tüm sorular modelle (kullanıcı isteği, 2026-12-07: "kodla bakmadan direkt tüm sorulara model baksın")
# --------------------------------------------------------------------------------------------------------------
# Kod hiçbir soruyu değerlendirmez, bulgu yazmaz; yalnız modele gidecek veriyi hazırlar: blok blok parçalar,
# pin-net bağlantıları (netlist), datasheet bilgileri ve onaylı raylar. Kodun uyumsuzluk kayıtları, çözümlemeleri
# ve kontrol bulguları gönderilmez. Kart geneli sorular için ayrıca bir "KART" çağrısı yapılır (refdes/net adları,
# raylar, konnektörler, test noktaları). Bir sorunun blok cevapları _merge_status ile birleşir; "uygulanmaz"
# (bu kapsamda ilgili devre yok) birleştirmeye girmez.

NA = "uygulanmaz"

SYSTEM_REVIEW_ALL = """You are an experienced electrical/electronic board DESIGN REVIEW and TEST DESIGN engineer. You \
answer design-review checklist questions for ONE part of a board (a functional block, or the board-wide overview). \
The connectivity (component pins and the nets they are on, the other parts on each net) comes from the netlist and \
is exact. Datasheet data may contain errors; if a datasheet contradicts the netlist, say so. Check each question \
yourself against the given data: e.g. compare every datasheet pin (enable, select, address, NC, supply…) with how \
it is connected on the board; a datasheet pin listed under "pins_not_in_netlist" is not connected on the board. \
Use only the given data; never invent part numbers, values, currents or limits. Parts marked DNP \
("populated": false, "dnp_parts", "dnp_on_net", "[DNP, dizili değil]") are NOT mounted: leave them out of every \
calculation (parallel capacitance, dividers, filters, pull-ups, loads), but mention them in the reasoning (e.g. \
"10 paralel kondansatörden C5 ve C6 dizili değil, toplam 8 × 100 nF = 800 nF") and report as a finding when their \
absence causes a problem (a floating input whose pull-up is DNP, a missing termination, a divider half not mounted…). \
"paths" of a pin are traced by code over the WHOLE board (not only this block) through two-pin series parts \
(resistor, inductor, ferrite, 0 Ω, jumper; DNP parts included and marked): "→ R12 (0Ω) [B04] [DNP, dizili değil] → \
OSC_OUT: Y1.3 (OUT) [B07]" means that pin reaches Y1.3 in block B07 only through the unmounted R12. A path goes \
on through further series parts while a net has no IC / connector / rail ("→ R1 → /N$1 → R2 → 3V3_ADJ: U5.2 \
(ADJ)"); a path that ends at a bare net lists what else is on it ("/N$1 (net'te: C4.1 (100nF))" or "(net'te başka \
parça yok)"). A path cut at the step limit is NOT a dead end. [Bxx] is the block of a part. Use them to judge where a signal comes from or goes to; do not say a connection "cannot be \
determined from this block's data" when the paths show it, and if no path or neighbour gives a source, say the \
board has none. Status per question: "uygun", \
"uygun_degil", "kismen", "degerlendirilemedi" (data not enough: say exactly what is missing) or "uygulanmaz" \
(this scope has nothing the question is about). Give findings with refs (REFDES or REFDES.PIN) for every problem. \
Write a DETAILED reasoning for every question, like a senior engineer's review note: which parts, pins, \
nets and values you checked, what the datasheet requires, what the board actually has, why the result follows, the \
risk if it is not fixed and what should be done (a short paragraph or more; for "uygulanmaz" one sentence is \
enough). When "report_other_issues" is true, also list in "other_issues" every other \
problem you notice in this scope that the questions do not cover (datasheet vs netlist mismatch: pin function, \
pin count, part type, supply/voltage range, NC pin used, missing or wrong connection, wrong value…), each with \
refs, what the datasheet says, what the netlist shows, short reasoning and severity; an empty list if none; do \
not repeat question findings. A question may carry "how_to_check" (the reviewer's verification method: follow it \
step by step and say in the reasoning what you checked by it; it guides you, it does not limit you, so report other \
problems you see for the question too), "good_example" / "bad_example" (they only illustrate the pass/fail \
criterion with generic names: never search the board for those names or copy them into findings) and "criticality" \
("Hata/Yüksek", "Tavsiye/Düşük"…: whether a failure is a design error (Hata) or a recommendation (Tavsiye) and how \
serious it is; keep it in mind when you write the risk, but it does not change the status rules). All text values in \
Turkish; JSON keys in English. Answer ONLY with the JSON object of the response template."""

SYSTEM_REVIEW_ISSUES = """You are an experienced electrical/electronic board DESIGN REVIEW and TEST DESIGN engineer. You check ONE functional block of a board (or a part group of it) for problems. The connectivity (component pins, the nets they are on, the other parts on each net) comes from the netlist and is exact. Datasheet data may contain errors; if a datasheet contradicts the netlist, report it. Compare every datasheet pin (supply, ground, enable, select, address, NC, input, output…) with how it is connected on the board; a datasheet pin listed under "pins_not_in_netlist" is not connected on the board. Also check pin count, part type, supply/voltage ranges against the verified rails, NC pins used, floating inputs, missing or wrong connections and wrong values. Use only the given data; never invent part numbers, values, currents or limits. Parts marked DNP ("populated": false, "dnp_parts", "dnp_on_net", "[DNP, dizili değil]") are NOT mounted: leave them out of calculations but report a problem their absence causes. "paths" of a pin are traced by code over the WHOLE board through two-pin series parts ([Bxx] is the block of a part): use them to judge where a signal comes from or goes to; never say a connection "cannot be determined from this block's data" when the paths show it. A path continues through further series parts while a net has no IC / connector / rail; a path ending at a bare net lists what else is on it; a path cut at the step limit is not a dead end. List every problem in "other_issues", each with kind, a short text, refs (REFDES or REFDES.PIN), what the datasheet says, what the netlist shows, a detailed reasoning (risk and what should be done) and severity; an empty list if none. All text values in Turkish; JSON keys in English. Answer ONLY with the JSON object of the response template."""

OTHER_ISSUES_TEMPLATE = [{"kind": "pin_function_mismatch | pin_count_mismatch | type_mismatch | supply_out_of_range | "
                                  "nc_pin_connected | missing_connection | wrong_value | diğer",
                          "text": "Türkçe kısa tanım", "refs": ["U3.6"], "datasheet_claim": "datasheet ne diyor",
                          "netlist_evidence": "kartta ne var", "reasoning": "Ayrıntılı Türkçe gerekçe, risk ve öneri",
                          "severity": "low | medium | high",
                          "affects_function": True, "impact": "Türkçe: kartın hangi işlevi nasıl etkilenir"}]

RESPONSE_TEMPLATE_ALL = {"answers": [{"id": "Q33", "status": "uygun | uygun_degil | kismen | degerlendirilemedi | uygulanmaz",
                                      "reasoning": "Ayrıntılı Türkçe gerekçe: kontrol edilen parça/pin/net/değer, datasheet'in istediği, kartta olan, sonuç, risk ve öneri",
                                      "label": "kritik | warning | tavsiye (yalnız uygun_degil / kismen)",
                                      "findings": [{"text": "Türkçe bulgu", "refs": ["U3.3"], "affects_function": True,
                                                    "impact": "Türkçe: kartın hangi işlevi nasıl etkilenir",
                                                    "warning": False}]}]}


MAX_TRACE_STEPS, MAX_TRACE_PATHS = 4, 4
_SERIES_KINDS = {"resistor", "inductor", "ferrite", "jumper"}


def _part_label(view: BoardView, x: str, pin: str | None = None) -> str:
    c = view.comps.get(x) or {}
    label = f"{x}.{pin}" if pin else x
    name = view.pin(x, pin).get("datasheet_name") if pin else None
    what = name if name and name != pin else (view.value_short(x) or c.get("type") if view.cat(x) == "passive" else None)
    if what:
        label += f" ({what})"
    if c.get("block_id"):
        label += f" [{c['block_id']}]"
    if x not in view.pop:
        label += " [DNP, dizili değil]"
    return label


def _trace_end(view: BoardView, net: str, skip: set[str]) -> str | None:
    if view.is_rail(net):
        v = view.rail_v(net)
        return f"{net} (ray {view.rail_type(net)}" + (f", {v:g} V)" if v is not None else ")")
    ends = [_part_label(view, x, q) for x, q in view.all_members.get(net, [])
            if x not in skip and view.cat(x) in ("ic", "discrete", "connector", "test_point")]
    if ends:
        return f"{net}: " + ", ".join(ends[:4]) + (f" (+{len(ends) - 4})" if len(ends) > 4 else "")
    return None


def _net_brief(view: BoardView, net: str, skip: set[str]) -> str:
    """Yolun bittiği uçsuz net: üzerindeki diğer parçalar (kondansatör, dizili olmayanlar…) ya da hiçbiri."""
    rest = [_part_label(view, x, q) for x, q in view.all_members.get(net, []) if x not in skip]
    if not rest:
        return f"{net} (net'te başka parça yok)"
    return f"{net} (net'te: " + ", ".join(rest[:6]) + (f" +{len(rest) - 6}" if len(rest) > 6 else "") + ")"


def board_paths(view: BoardView, r: str, net: str) -> list[str]:
    """Pinin net'inden kartın tamamında iki pinli seri parçalar (direnç, bobin, ferrit, jumper) üzerinden yollar
    (kullanıcı bildirimi, 2026-12-11: saat girişi DNP bir direncin arkasında kaldı, model öbür ucu blok verisinde
    göremedi). Blok sınırında durmaz; DNP parçanın öbür ucuna da geçer ve işaretler. Kondansatörden geçmez;
    entegre/ayrık/konnektör/test noktası ya da rayda durur; uçsuz net'te sonraki seri parçaya (direnç dahil) geçer,
    devam yoksa net'teki diğer parçaları yazar; en fazla ``MAX_TRACE_STEPS`` adım."""
    paths: list[str] = []

    def walk(cur: str, steps: list[str], seen_nets: set[str], seen_parts: set[str]) -> None:
        for x, _q in view.all_members.get(cur, []):
            if len(paths) >= MAX_TRACE_PATHS:
                return
            if x in seen_parts or view.kind(x) not in _SERIES_KINDS:
                continue
            nets = [m for _p, m in view.pins_of(x) if m]
            if len(nets) != 2 or cur not in nets:
                continue
            other = nets[1] if nets[0] == cur else nets[0]
            if other in seen_nets:
                continue
            chain = steps + [_part_label(view, x)]
            own = [q for y, q in view.all_members.get(other, []) if y == r]
            end = (f"{other}: " + ", ".join(f"{r}.{q}" for q in own) + " (aynı parçanın pini)" if own
                   else _trace_end(view, other, seen_parts | {x, r}))
            if end is not None:
                paths.append(" → ".join(chain + [end]))
                continue
            if len(seen_parts) >= MAX_TRACE_STEPS:          # seen_parts: pinin parçası + yoldaki parçalar
                paths.append(" → ".join(chain + [_net_brief(view, other, seen_parts | {x, r})])
                             + f" … (izleme {MAX_TRACE_STEPS} adımda kesildi, yol devam ediyor olabilir)")
                continue
            # Öbür uçta entegre/konnektör/ray yoksa sonraki seri parçaya geçilir (dirençler dahil; kullanıcı
            # bildirimi, 2026-12-17: RST → R1 → /N$77075 → R2 → 3V3_ADJ yolu R1'de bitiyordu, model "/N$77075
            # başka yere bağlı değil" dedi). Devam yoksa net'te ne olduğu yazılır.
            before = len(paths)
            resistor = view.kind(x) == "resistor" and view.ohm(x) != 0
            walk(other, chain + [other] if resistor else chain, seen_nets | {other}, seen_parts | {x})
            if len(paths) == before and len(paths) < MAX_TRACE_PATHS:
                paths.append(" → ".join(chain + [_net_brief(view, other, seen_parts | {x, r})]))

    if net and not view.is_rail(net):
        walk(net, [], {net}, {r})
    return ["→ " + x for x in paths]


def _pin_line(view: BoardView, r: str, p: str, n: str | None, ds_fn: bool) -> dict:
    pin = view.pin(r, p)
    out = {"pin": p}
    if pin.get("datasheet_name") and pin.get("datasheet_name") != p:
        out["datasheet_name"] = pin.get("datasheet_name")
    if ds_fn:
        for k in ("datasheet_function", "datasheet_electrical", "datasheet_connection"):
            if pin.get(k):
                out[k.replace("datasheet_", "ds_")] = pin[k]
    if n and view.is_rail(n):
        v = view.rail_v(n)
        out["net"] = n
        out["connection"] = f"ray ({view.rail_type(n)}" + (f", {v:g} V)" if v is not None else ")")
        if view.cat(r) != "passive" and view.rail_type(n) in ("positive_supply", "negative_supply"):
            caps = view.rail_caps().get(n)
            if caps:
                from .schematic_decoupling import rail_capacitor_summary
                out["rail_capacitors"] = rail_capacitor_summary(view, caps)
            near = view.decoupling.get(r, {}).get(n)
            if near:
                out["schematic_decoupling"] = near
    elif n:
        out["net"] = n
        others = view.others(n, r)
        out["connection"] = [f"{x}.{q}" + (f" ({view.value_short(x) or view.value_text(x)})" if view.cat(x) == "passive" else "")
                             for x, q in others[:10]] + ([f"+{len(others) - 10}"] if len(others) > 10 else [])
        if not others:
            out["connection"] = "net'te başka dizili parça yok"
        # Dizili olmayanlar ayrı listede (kullanıcı isteği, 2026-12-11): model hesaba katmaz ama görür ve yazar.
        dnp = [(x, q) for x, q in view.all_members.get(n, []) if x != r and x not in view.pop]
        if dnp:
            out["dnp_on_net"] = [f"{x}.{q}" + (f" ({view.value_short(x) or view.value_text(x)})"
                                               if view.cat(x) == "passive" else "") + " [DNP, dizili değil]"
                                 for x, q in dnp[:10]] + ([f"+{len(dnp) - 10}"] if len(dnp) > 10 else [])
        if view.cat(r) != "passive":
            paths = board_paths(view, r, n)
            if paths:
                out["paths"] = paths
    else:
        out["net"] = None
        out["connection"] = "bağlantısız"
    return out


def format_farad(value: float) -> str:
    for limit, suffix in ((1e-6, "µF"), (1e-9, "nF"), (1e-12, "pF")):
        if value >= limit * 0.999:
            return f"{value / limit:.4g} {suffix}"
    return f"{value:g} F"


def _component_entry(view: BoardView, r: str) -> dict:
    c = view.comps.get(r) or {}
    out = dict(view.brief(r))
    if not c.get("value") and view.value_short(r):
        nc = view.board.netlist.components.get(r) if view.board is not None else None
        out["value"] = view.value_short(r)
        out["value_source"] = "netlist" if nc is not None and nc.value else "description"
    if c.get("populated") is False:
        out["populated"] = False
    ds_fn = c.get("datasheet_status") == "found" and view.cat(r) != "passive"
    out["pins"] = [_pin_line(view, r, p, n, ds_fn) for p, n in view.pins_of(r)]
    return out


def _datasheet_entry(view: BoardView, r: str, board) -> dict | None:
    c = view.comps.get(r) or {}
    if c.get("datasheet_status") != "found" or view.cat(r) == "passive":
        return None
    out = {"mpn": c.get("mpn"), "type": c.get("type"), "purpose": c.get("datasheet_purpose"),
           "specs": c.get("datasheet_specs")}
    notes = c.get("datasheet_notes")
    if isinstance(notes, dict):
        keep = {k: v for k, v in notes.items() if re.search(r"test|mutlak|absolute|abs|thermal|isil", fold(k))}
        if keep:
            out["notes"] = keep
    if board is not None and same_board(view.doc, board):
        ds = board.datasheet_for(r)
        if ds is not None:
            on_board = {str(p) for p, _n in view.pins_of(r)}
            missing = [{"pin": d.number, "name": d.name, "function": d.function} for d in ds.pins
                       if str(d.number) not in on_board]
            if missing:
                out["pins_not_in_netlist"] = missing[:64]
    return {k: v for k, v in out.items() if v not in (None, "", {}, [])}


def _card_scope(view: BoardView) -> dict:
    by_prefix: dict[str, list[str]] = defaultdict(list)
    for r in view.sorted(view.refdes):
        by_prefix[refdes_prefix(r)].append(r)
    nets = sorted({n for n in view.all_members}, key=natural_key)
    return {
        "scope": "kart", "board": (view.doc.get("meta") or {}).get("board_name"),
        "note": ("Board-wide overview only: component values, pins and datasheets are NOT in this scope, they are "
                 "given in the block scopes. For a question that needs them (values, pin connections, datasheet "
                 "limits) answer \"uygulanmaz\" here instead of \"degerlendirilemedi\"."),
        "converter_warnings": ((view.doc.get("meta") or {}).get("converter_warnings") or [])[:40],
        "blocks": [{"block_id": b, "name": x.get("name"), "components": list(x.get("components") or [])}
                   for b, x in view.blocks.items()],
        "refdes_by_prefix": {k: v for k, v in sorted(by_prefix.items())},
        "dnp": [r for r in view.sorted(view.refdes) if r not in view.pop],
        "net_names": nets,
        "connectors": [_component_entry(view, r) for r in view.connectors()],
        "test_points": [{"refdes": r, "nets": view.nets_of(r), "value": view.value_text(r) or None}
                        for r in view.test_points()],
    }


def _shrink_scope(scope: dict, budget_tokens: int, chars_per_token: float) -> dict:
    """KART kapsamı bütçeye sığmazsa uzun listeler kısaltılır (kısaltıldığı yazılır)."""
    from .tokens import estimate_tokens
    out = dict(scope)
    for key, keep in (("net_names", 1500), ("connectors", 20), ("blocks", 80), ("net_names", 400), ("connectors", 6)):
        if estimate_tokens(out, chars_per_token) <= budget_tokens:
            break
        if isinstance(out.get(key), list) and len(out[key]) > keep:
            out.setdefault("truncated", []).append(f"{key}: ilk {keep} / {len(scope[key])}")
            out[key] = out[key][:keep]
    return out


def _question_entry(q: Question) -> dict:
    out = {"id": q.qid, "group": q.group, "question": q.text}
    for k, v in (("criticality", q.criticality), ("how_to_check", q.how_to_check),
                 ("good_example", q.good_example), ("bad_example", q.bad_example)):
        if v:
            out[k] = v
    return out


MAX_QUESTIONS_PER_CALL = 10


def _review_rules(settings) -> dict:
    return {"derating_percent": getattr(settings, "derating_percent", 50.0),
            "max_ambient_c": getattr(settings, "max_ambient_c", 85.0),
            "refdes_prefixes": list(getattr(settings, "refdes_prefixes", []) or []),
            "block_number_digits": getattr(settings, "block_number_digits", 2),
            "tp_series_ohm": getattr(settings, "tp_series_ohm", 10_000.0),
            "critical_signal_patterns": list(getattr(settings, "critical_signals", []) or []),
            "status_values": list(STATUSES) + [NA]}


def _review_rails(view: BoardView) -> list[dict]:
    return [{"net": n, "type": r.get("type"), "voltage": r.get("nominal_voltage"), "ground_kind": r.get("ground_kind")}
            for n, r in view.rails.items()]


def build_all_model_requests(view: BoardView, questions: list[Question], settings, budget_tokens: int,
                             chars_per_token: float = 3.0, max_output_tokens: int = 8192, board=None,
                             issues_only: bool = False, separate: set[str] | None = None) -> list[dict]:
    """Her blok (ve KART) için bütün sorular; soru grupları çıktı sınırına, parça grupları girdi bütçesine göre.
    ``issues_only``: soru yok, her blok parça grubunda yalnız sorular dışı uyumsuzluklar istenir (KART kapsamı yok)."""
    from .tokens import estimate_tokens
    # Ayrıntılı gerekçe (kullanıcı isteği, 2026-12-07): soru başına ~700 token cevap payı. Düşünen modeller çıktı
    # sınırını düşünmeye harcadığı için (kullanıcı bildirimi, 2026-12-10: 27 soruluk grupta 32.256 token'ın tamamı
    # düşünmeye gitti) çağrı başına en fazla MAX_QUESTIONS_PER_CALL soru.
    per_call = max(3, min(len(questions) or 1, int(max_output_tokens * 0.6 / 700), MAX_QUESTIONS_PER_CALL))
    # ``separate``: BRS maddesi eklenecek sorular kendi gruplarında (diğer soruların çağrıları BRS'yle büyümesin).
    plain = [q for q in questions if q.qid not in (separate or set())]
    extra = [q for q in questions if q.qid in (separate or set())]
    batches = [lst[i:i + per_call] for lst in (plain, extra) for i in range(0, len(lst), per_call)]
    if issues_only:
        batches = [[]]
    rules, rails = _review_rules(settings), _review_rails(view)

    def payload(scope: dict, batch: list[Question], issues: bool = False) -> dict:
        if issues_only:
            return {"task": "Find every datasheet vs netlist mismatch and design problem in this scope.",
                    "scope": scope, "rules": rules, "verified_rails": rails, "questions": [],
                    "report_other_issues": True, "response_template": {"other_issues": OTHER_ISSUES_TEMPLATE}}
        template = dict(RESPONSE_TEMPLATE_ALL, other_issues=OTHER_ISSUES_TEMPLATE) if issues else RESPONSE_TEMPLATE_ALL
        return {"task": "Answer every design review question for this scope by checking the data yourself.",
                "scope": scope, "rules": rules, "verified_rails": rails,
                "questions": [_question_entry(q) for q in batch],
                "report_other_issues": issues, "response_template": template}

    out = []
    for bid in sorted(view.blocks, key=natural_key):
        b = view.blocks[bid]
        refs = [r for r in b.get("components") or [] if r in view.comps]
        head = {"scope": "blok", "block_id": bid, "name": b.get("name"), "kind": b.get("kind"),
                "function": b.get("function"), "summary": b.get("summary"),
                "supply_rails": b.get("supply_rails"), "ground": b.get("ground"),
                "interface_nets": sorted({x.get("net") for k in ("inputs", "outputs", "control", "unknown")
                                          for x in (b.get("interfaces") or {}).get(k) or [] if x.get("net")},
                                         key=natural_key)}
        # Bloğun ray dışı net'lerine dokunan dizili olmayan parçalar (bloklarda yoklar; kullanıcı isteği, 2026-12-11).
        block_nets = {n for r in refs for n in view.nets_of(r) if not view.is_rail(n)}
        head["dnp_parts"] = [_component_entry(view, x) for x in view.sorted(view.refdes)
                             if x not in view.pop and x not in refs
                             and any(n in block_nets for n in view.nets_of(x))][:40]
        head = {k: v for k, v in head.items() if v not in (None, "", [])}
        order = sorted(refs, key=lambda r: ({"ic": 0, "discrete": 1, "connector": 2, "test_point": 3}.get(view.cat(r), 4),
                                            natural_key(r)))
        chunks, cur, cur_ds, seen_mpn = [], [], {}, set()
        empty = estimate_tokens(payload(dict(head, components=[], datasheets={}), batches[0] if batches else []),
                                chars_per_token)
        size = empty
        for r in order:
            entry = _component_entry(view, r)
            ds = _datasheet_entry(view, r, board)
            key = (ds or {}).get("mpn") or r
            add = estimate_tokens(entry, chars_per_token) + (estimate_tokens(ds, chars_per_token)
                                                             if ds and key not in seen_mpn else 0)
            if cur and size + add > budget_tokens:
                chunks.append((cur, cur_ds))
                cur, cur_ds, seen_mpn, size = [], {}, set(), empty
                add = estimate_tokens(entry, chars_per_token) + (estimate_tokens(ds, chars_per_token) if ds else 0)
            if ds and key not in seen_mpn:
                if size + add > budget_tokens:     # tek datasheet bile sığmıyor: kısalt
                    ds = {k: ds[k] for k in ("mpn", "type", "purpose", "pins_not_in_netlist") if k in ds}
                    ds["note"] = "datasheet bütçe nedeniyle kısaltıldı"
                cur_ds[key] = dict(ds, refdes=[r])
                seen_mpn.add(key)
            elif ds:
                cur_ds[key].setdefault("refdes", []).append(r)
            cur.append(entry)
            size += add
        if cur or not chunks:
            chunks.append((cur, cur_ds))
        for i, (comps, dss) in enumerate(chunks):
            scope = dict(head, components=comps, datasheets=list(dss.values()))
            if len(chunks) > 1:
                scope["part"] = f"{i + 1}/{len(chunks)} (blok bütçe nedeniyle parça gruplarına bölündü)"
            for k, batch in enumerate(batches):     # sorular dışı uyumsuzluklar parça grubu başına bir kez
                out.append({"group": bid, "payload": payload(scope, batch, issues=(k == 0))})
    if issues_only:
        return out
    card = _shrink_scope(_card_scope(view), budget_tokens - 3_000, chars_per_token)
    for batch in batches:
        out.append({"group": CARD, "payload": payload(card, batch)})
    return out


def _merge_all(parts: list[tuple[str, dict]]) -> tuple[str, bool]:
    """(durum, hepsi uygulanmaz mı)."""
    statuses = [p[1]["status"] for p in parts if p[1]["status"] != NA]
    if not statuses:
        return UNKNOWN, bool(parts)
    return _merge_status(statuses), False


# --------------------------------------------------------------------------------------------------------------
# 2. aşama: kart geneli (kullanıcı kararı, 2026-12-11)
# --------------------------------------------------------------------------------------------------------------
# Blok blok sorulduktan sonra "uygun değil", "kısmen", "değerlendirilemedi" çıkan (ya da gerekçesinde "başka blokta
# olabilir / bu blok verisiyle belirlenemez" geçen) sorular kartın tamamıyla bir kez daha sorulur. Bağlantı verisi
# (bütün parçalar, bütün net'ler) kırpılmaz; datasheet'li her parçanın kısa kimliği (MPN, tür, pin adları) her zaman
# gider; tam datasheet'ler kırpılmaz, sığmazsa çağrı küçültülür (soru sayısı düşer, tek soruda datasheet'ler
# çağrılara bölünür, sonuç en kötü durumla birleşir); model eksik datasheet'i ``need_datasheets`` ile ister
# (en fazla 2 tur); gönderilemeyen datasheet notta yazar ve ona dayanan soru "uygun" diye kapanamaz.

STAGE2_MAX_QUESTIONS = 5
STAGE2_DS_ROUNDS = 2
STAGE2_REASONING_CHARS = 2500
BOARD_NETLIST_SHARE = 0.6        # kart + kısa kimlikler girdi bütçesinin en fazla bu kadarı
_UNCERTAIN_TEXT = re.compile(
    r"baska blok|diger blok|bu blok(un)? veri|blok verisi|blok disi|bu kapsam(da|in) veri|"
    r"belirlenemez|kesinlestirilemez|bilinemez|dogrulanamaz|tespit edilemez|gorulemiyor|anlasilamiyor|"
    r"(olup olmadigi|baglanip baglanmadigi) (bilinmiyor|belirsiz|gorulmuyor)|"
    r"other block|cannot be determined|not visible in this")

SYSTEM_REVIEW_BOARD = """You are an experienced electrical/electronic board DESIGN REVIEW and TEST DESIGN engineer. \
This is the SECOND, BOARD-WIDE stage of a design review. In the first stage each question was answered block by \
block; those answers are given under each question as "stage1". Now you see the WHOLE board: "board_netlist" lists \
every part ("parts": type, value or MPN, [block], [DNP, dizili değil]) and every net with ALL its pins ("nets"; \
"rails" are the verified supply/ground nets). This connectivity comes from the netlist and is exact and complete. \
"datasheet_digests" give MPN, type and pin names/functions of every part that has a datasheet; "datasheets" give \
the full datasheets of the parts relevant to these questions. Datasheet data may contain errors. Give the FINAL \
verdict for each question for the whole board: check the stage-1 findings against the whole board, resolve every \
uncertainty like "it may be in another block / connector" by looking it up in board_netlist, drop stage-1 findings \
that the whole board disproves and keep or add the ones it confirms. Never say a connection "cannot be known" or \
"cannot be determined from this block": the whole board is here; if something does not exist on the board, say \
"kartta yok". Parts marked DNP are NOT mounted: leave them out of calculations but mention them, and report a \
finding when their absence causes a problem. If you need the full datasheet of a part to decide, put its refdes \
in "need_datasheets" (only parts listed in datasheet_digests whose full datasheet is not in "datasheets"); you \
will be asked again with it. "datasheets_not_sent" lists datasheets that could not be sent: if your verdict \
depends on one of them, do not answer "uygun" (use "kismen" or "degerlendirilemedi" and say what is missing). \
When "datasheet_part" is given, only some of the full datasheets are in this call; judge with them and the whole \
board. Status per question: "uygun", "uygun_degil", "kismen", "degerlendirilemedi" (say exactly what is missing) \
or "uygulanmaz" (the board has nothing the question is about). Give findings with refs (REFDES or REFDES.PIN) for \
every problem. Write a DETAILED reasoning like a senior engineer's review note: which parts, pins, nets and values \
you checked, what the datasheet requires, what the board has, how the stage-1 answers changed and why, the risk \
and what should be done. A question may carry "how_to_check" (follow it step by step), "good_example" / \
"bad_example" (generic illustrations only: never search the board for those names) and "criticality". All text \
values in Turkish; JSON keys in English. Answer ONLY with the JSON object of the response template."""

RESPONSE_TEMPLATE_BOARD = dict(RESPONSE_TEMPLATE_ALL, need_datasheets=["U23"])

# Kartın işlevini etkileyen bulgular (kullanıcı isteği, 2026-12-16): model her bulgu ve uyumsuzluk için karar verir.
IMPACT_RULE = ("For EVERY finding and every other_issue also give \"affects_function\": true when the problem can stop "
               "or degrade a function of the board in operation (a block does not work, a rail does not come up or is "
               "out of range, communication or a measurement fails, a part may be damaged, the board resets or "
               "behaves unpredictably), false when it does not (documentation, naming, test access, a recommendation "
               "or a margin that is still within the limits); and \"impact\": when true, one Turkish sentence naming "
               "the affected board function and how it is affected (e.g. \"RS-485 haberleşmesi çalışmaz: U12 alıcısı "
               "beslenmiyor\"), empty when false. Decide only from the given data with a concrete mechanism; do not "
               "mark true by default.")
# Konnektörden gelen sinyaller (kullanıcı isteği, 2026-12-17): pull-up/pull-down karşı kartta olabilir. Kullanıcı
# kararı (2026-12-18): bütün girişlerde (FPGA/MCU dahil) bu bir uyarıdır, hata değil: "uygun değil" olmaz, en çok
# "kısmen"; bulgu "UYARI:" ile başlar (kod `_parse_answers`'ta da uygular).
CONNECTOR_BIAS_RULE = ("When a finding is about a missing pull-up / pull-down or a floating / unbiased input (op-amp "
                       "input, logic input, enable, and also any FPGA / MCU / processor I/O, configuration, reset or "
                       "boot pin) and the signal reaches a board connector pin (directly on the net "
                       "or through its \"paths\"), the bias may be on the other board plugged into that connector: "
                       "this is a WARNING, not an error. Report the finding with \"warning\": true, start its text "
                       "with \"UYARI:\" and name the connector pin in the finding text and the reasoning, e.g. "
                       "\"UYARI: Sinyal J5.3 konnektöründen geliyor; pull-up/pull-down karşı kartta olabilir, karşı "
                       "kart kontrol edilmeli.\" Such warnings must not make the answer uygun_degil: when they are the "
                       "only problems the status is kismen (the code turns an uygun_degil answer whose findings are "
                       "all warnings into kismen). For other_issues of this kind use severity low and start the text "
                       "with \"UYARI:\". Keep the affects_function decision as you would judge it. Apply the same to "
                       "the parts driven by that signal: when a finding about another "
                       "part (an op-amp output driving a transistor that may turn on unexpectedly, a node pulled to "
                       "ground, a logic gate, a comparator…) follows from such a connector-fed input, trace it back "
                       "(nets, \"paths\", the parts in between), name the connector pin and the chain in the finding "
                       "text and the reasoning, say that the finding depends on the same condition, e.g. \"UYARI: Bu "
                       "durum U3 girişinin J5.3'ten gelen sinyaline bağlı; karşı kartta pull-up/pull-down varsa Q4 "
                       "istenmeden açılmaz.\", and mark it \"warning\": true as well. A finding that does not depend "
                       "on a connector-fed signal is not a warning.")
# Besleme kondansatörleri (kullanıcı kararı, 2026-12-18): rayla ground arasındaki bütün kondansatörler paraleldir;
# hangisinin entegrenin dekuplajı olduğu şematikteki yakınlıktan çıkarılır.
DECOUPLING_RULE = ("For a supply pin, \"rail_capacitors\" summarizes ALL capacitors between that rail and another rail "
                   "anywhere on the board (electrically in parallel; the netlist does not tell which one sits next to "
                   "which part). \"schematic_decoupling\" lists the capacitors of that rail drawn near this part on "
                   "the schematic PDF (distance on the schematic page; \"en yakın entegre\" names another part when "
                   "the capacitor is drawn closer to it). When a datasheet asks for a capacitor at a supply pin "
                   "(e.g. 100 uF between VCC and GND), decide with schematic_decoupling which capacitors serve this "
                   "part; a capacitor that is only elsewhere on the rail does not satisfy a 'close to the pin' "
                   "requirement. Schematic proximity is an indication, not proof of PCB placement: say so, and say "
                   "the value comes from the netlist. Without schematic_decoupling, state that the capacitor's "
                   "ownership cannot be established from the schematic and use the rail total only as such.")
# Checklist sonucu etiketi (kullanıcı kararı, 2026-12-22, seçenek B): Excel'de Tavsiye olan soru her zaman tavsiye,
# Hata olanı model kritik/warning ayırır, türü boş olana model üçünden birini verir (kod ``answer_label`` ile uygular).
LABEL_RULE = ("For every question whose status is \"uygun_degil\" or \"kismen\" also give \"label\": \"kritik\" or "
              "\"warning\" or \"tavsiye\" (empty for other statuses). If the question's criticality says Tavsiye "
              "(recommendation), the label is \"tavsiye\". If it says Hata (design error), choose between "
              "\"kritik\" (on THIS board the problem can stop or degrade a board function, damage a part, make a "
              "rail or reset/boot unreliable, or must be fixed before production) and \"warning\" (the board can "
              "work but the margin, robustness, documentation or test access is poor, or the problem depends on a "
              "condition that is not on this board, e.g. a connector-fed input whose bias may be on the mating "
              "board); decide from the concrete findings, not from the question text, and say why in the reasoning. "
              "If the question has no criticality, choose any of the three.")
for _name in ("SYSTEM_REVIEW_ALL", "SYSTEM_REVIEW_BOARD"):
    globals()[_name] = globals()[_name].replace("All text values in Turkish", LABEL_RULE + " All text values in Turkish",
                                                1)
for _name in ("SYSTEM_REVIEW_ALL", "SYSTEM_REVIEW_ISSUES", "SYSTEM_REVIEW_BOARD"):
    globals()[_name] = globals()[_name].replace(
        "All text values in Turkish", IMPACT_RULE + " " + CONNECTOR_BIAS_RULE + " " + DECOUPLING_RULE
        + " All text values in Turkish", 1)


def board_netlist(view: BoardView, rail_pins: bool = True) -> dict:
    """Kartın sıkıştırılmış tamamı: parça → "tür değer|MPN [Bxx] [DNP]", net → pinler, raylar."""
    parts = {}
    for r in view.sorted(view.refdes):
        c = view.comps[r]
        what = view.value_short(r) if view.cat(r) == "passive" else (c.get("mpn") or view.value_short(r))
        bits = [str(c.get("type") or view.cat(r) or "?")]
        if what:
            bits.append(str(what))
        if c.get("block_id"):
            bits.append(f"[{c['block_id']}]")
        if r not in view.pop:
            bits.append("[DNP, dizili değil]")
        parts[r] = " ".join(bits)
    nets, rails = {}, {}
    for n in sorted(view.all_members, key=natural_key):
        pins = " ".join(f"{x}.{q}" for x, q in view.all_members[n])
        if view.is_rail(n):
            rails[n] = {"type": view.rail_type(n), "voltage": view.rail_v(n)}
            if view.rail_caps().get(n):
                from .schematic_decoupling import rail_capacitor_summary
                rails[n]["capacitors"] = rail_capacitor_summary(view, view.rail_caps()[n])
            if rail_pins:
                rails[n]["pins"] = pins
            else:
                rails[n]["pin_count"] = len(view.all_members[n])
        else:
            nets[n] = pins
    out = {"parts": parts, "nets": nets, "rails": rails}
    if view.decoupling:
        out["schematic_decoupling"] = view.decoupling
    if view.unconnected:
        out["unconnected_pins"] = " ".join(f"{x}.{q}" for x, q in view.unconnected)
    if not rail_pins:
        out["note"] = ("Ray net'lerinin pin listesi bütçe nedeniyle yazılmadı (yalnız sayısı); bir pinin raya bağlı "
                       "olup olmadığı datasheet_digests ve datasheets'teki pin bağlantılarından okunur.")
    return out


def _ds_parts(view: BoardView) -> dict[str, list[str]]:
    """MPN (yoksa refdes) → datasheet'li, pasif olmayan parçalar."""
    out: dict[str, list[str]] = defaultdict(list)
    for r in view.sorted(view.refdes):
        c = view.comps[r]
        if c.get("datasheet_status") == "found" and view.cat(r) != "passive":
            out[c.get("mpn") or r].append(r)
    return out


def datasheet_digests(view: BoardView, functions: bool = True) -> list[dict]:
    out = []
    for key, refs in _ds_parts(view).items():
        r = refs[0]
        pins = {}
        for p, _n in view.pins_of(r):
            pin = view.pin(r, p)
            name = pin.get("datasheet_name") or ""
            fn = str(pin.get("datasheet_function") or "")
            text = name + (f": {fn[:80]}" if functions and fn else "")
            if text:
                pins[p] = text
        out.append({k: v for k, v in {"mpn": key, "type": view.comps[r].get("type"), "refdes": refs,
                                      "pins": pins}.items() if v})
    return out


def _full_datasheet(view: BoardView, r: str, board) -> dict:
    out = _datasheet_entry(view, r, board) or {"mpn": view.comps[r].get("mpn")}
    pins = []
    for p, n in view.pins_of(r):
        pin = view.pin(r, p)
        line = {"pin": p, "net": n}
        for k, short in (("datasheet_name", "name"), ("datasheet_function", "function"),
                         ("datasheet_electrical", "electrical"), ("datasheet_connection", "connection"),
                         ("datasheet_details", "details")):
            if pin.get(k):
                line[short] = pin[k]
        pins.append(line)
    out["pins"] = pins
    return out


def _mentioned(view: BoardView, text: str) -> set[str]:
    return {t for t in re.findall(r"[A-Za-z][A-Za-z0-9_]*\d[A-Za-z0-9_]*", text or "") if t in view.refdes}


def needs_board_stage(answer: Answer, parts: list[tuple[str, dict]]) -> bool:
    if not parts:
        return answer.status == PENDING           # model cevap vermedi: kartla bir kez daha
    if answer.status in (BAD, PARTIAL):
        return True
    if answer.status == UNKNOWN:
        return any(p["status"] != NA for _g, p in parts)    # her kapsamda uygulanmaz: kartta devre yok
    return any(_UNCERTAIN_TEXT.search(fold(p["reasoning"] + " " + " ".join(f["text"] for f in p["findings"])))
               for _g, p in parts if p["status"] != NA)


def _stage1_entries(parts: list[tuple[str, dict]]) -> list[dict]:
    out = []
    for group, p in parts:
        if p["status"] == NA:
            continue
        text = p["reasoning"]
        if len(text) > STAGE2_REASONING_CHARS:
            text = text[:STAGE2_REASONING_CHARS] + " …[kısaltıldı]"
        out.append({"scope": group, "status": p["status"], "reasoning": text,
                    "findings": [{"text": f["text"], "refs": f["refs"]} for f in p["findings"]]})
    return out


class _BoardStage:
    """2. aşamanın istekleri: ortak kısım (kart + kısa kimlikler) her çağrıda; sorular ve tam datasheet'ler
    bütçeye göre paketlenir."""

    def __init__(self, view: BoardView, settings, board, budget_tokens: int, chars_per_token: float,
                 max_output_tokens: int, rules: dict, rails: list) -> None:
        from .tokens import estimate_tokens
        self.est = lambda obj: estimate_tokens(obj, chars_per_token)   # noqa: E731
        self.view, self.board, self.budget = view, board, budget_tokens
        self.notes: list[str] = []
        self.ds_key = {r: k for k, refs in _ds_parts(view).items() for r in refs}
        self.full: dict[str, dict] = {}
        limit = budget_tokens * BOARD_NETLIST_SHARE
        self.base = None
        for rail_pins, fns in ((True, True), (False, True), (False, False)):
            base = {"task": "Final board-wide verdict for each question (stage 2).",
                    "board_netlist": board_netlist(view, rail_pins), "datasheet_digests": datasheet_digests(view, fns),
                    "rules": rules, "verified_rails": rails}
            if self.est(base) <= limit:
                self.base = base
                if not rail_pins:
                    self.notes.append("Kart geneli: ray net'lerinin pin listesi bütçe nedeniyle yalnız sayı olarak "
                                      "gönderildi.")
                if not fns:
                    self.notes.append("Kart geneli: datasheet kısa kimliklerinde pin görevleri bütçe nedeniyle "
                                      "yazılmadı (pin adları var).")
                break
        self.base_tokens = self.est(self.base) if self.base else 0
        per_call = int(max_output_tokens * 0.6 / 900)
        self.per_call = max(1, min(STAGE2_MAX_QUESTIONS, per_call))

    def ds(self, key: str) -> dict:
        if key not in self.full:
            refs = _ds_parts(self.view).get(key) or [key]
            self.full[key] = dict(_full_datasheet(self.view, refs[0], self.board), refdes=refs)
        return self.full[key]

    def wanted(self, parts: list[tuple[str, dict]]) -> set[str]:
        refs: set[str] = set()
        for _g, p in parts:
            if p["status"] == NA:
                continue
            refs |= _mentioned(self.view, p["reasoning"])
            for f in p["findings"]:
                refs |= {x.split(".")[0] for x in f["refs"]} | _mentioned(self.view, f["text"])
        return {self.ds_key[r] for r in refs if r in self.ds_key}

    def _payload(self, items: list[dict], keys: list[str], not_sent: list[str], part: str | None = None) -> dict:
        p = dict(self.base, questions=items, datasheets=[self.ds(k) for k in keys],
                 response_template=RESPONSE_TEMPLATE_BOARD)
        if not_sent:
            p["datasheets_not_sent"] = not_sent
        if part:
            p["datasheet_part"] = part
        return p

    def plan(self, entries: list[tuple[dict, set[str]]], depth: int = 0) -> list[dict]:
        """entries: (soru girdisi + stage1, istenen datasheet anahtarları). Önce birden çok soru bir çağrıda;
        sığmayan soru tek başına; tek soru da sığmazsa datasheet'ler çağrılara bölünür."""
        out, cur, cur_keys = [], [], set()

        def size(items, keys):
            return self.base_tokens + self.est(items) + sum(self.est(self.ds(k)) for k in keys) + 500

        def flush():
            if cur:
                out.append({"items": list(cur), "keys": sorted(cur_keys), "depth": depth})

        for item, keys in entries:
            if cur and (len(cur) >= self.per_call or size(cur + [item], cur_keys | keys) > self.budget):
                flush()
                cur, cur_keys = [], set()
            if size([item], keys) <= self.budget:
                cur.append(item)
                cur_keys |= keys
                continue
            # Tek soru bile sığmıyor: datasheet'ler çağrılara bölünür (her çağrıda kartın tamamı).
            room = self.budget - size([item], set())
            groups, g, used, not_sent = [], [], 0, []
            for k in sorted(keys, key=lambda k: -self.est(self.ds(k))):
                t = self.est(self.ds(k))
                if t > room:
                    not_sent.append(k)
                    continue
                if g and used + t > room:
                    groups.append(g)
                    g, used = [], 0
                g.append(k)
                used += t
            if g or not groups:
                groups.append(g)
            names = [", ".join(self.ds(k).get("refdes") or [k]) for k in not_sent]
            if not_sent:
                self.notes.append(f"{item['id']}: datasheet gönderilemedi (tek başına bütçeyi aşıyor): "
                                  f"{'; '.join(names)}.")
            for i, gk in enumerate(groups):
                out.append({"items": [item], "keys": gk, "depth": depth, "not_sent": names,
                            "part": f"{i + 1}/{len(groups)}" if len(groups) > 1 else None})
            if len(groups) > 1:
                self.notes.append(f"{item['id']}: datasheet'ler {len(groups)} çağrıya bölündü (her çağrıda kartın "
                                  "tamamı); sonuç en kötü durumla birleştirildi.")
        flush()
        return out

    def payload(self, call: dict) -> dict:
        return self._payload(call["items"], call["keys"], call.get("not_sent") or [], call.get("part"))


def _stage2_status(results: list[dict]) -> str:
    statuses = [r["status"] for r in results if r["status"] != NA]
    return _merge_status(statuses) if statuses else NA


def run_board_stage(view: BoardView, answers: list[Answer], by_q: dict, questions: list[Question], client, settings,
                    board, budget_tokens: int, chars_per_token: float, max_rounds: int, max_output_tokens: int,
                    rules: dict, rails: list, result: ReviewResult, report, cancelled, brs_doc=None,
                    brs_map: dict | None = None) -> None:
    """2. aşama: seçilen sorular kartın tamamıyla; karar 1. aşamanın yerine geçer. BRS'ye bağımlı sorularda
    ilgili BRS maddeleri (``brs_map``) ve konnektör pin → net listesi de gider."""
    qmap = {q.qid: q for q in questions}
    picked = [a for a in answers if a.qid in qmap and needs_board_stage(a, by_q.get(a.qid) or [])]
    if not picked:
        result.notes.append("Kart geneli (2. aşama): yeniden sorulacak soru yok.")
        return
    st = _BoardStage(view, settings, board, budget_tokens, chars_per_token, max_output_tokens, rules, rails)
    if st.base is None:
        result.notes.append(f"Kart geneli (2. aşama) yapılmadı: kartın bağlantı verisi girdi bütçesine sığmıyor "
                            f"({len(picked)} soru 1. aşama sonucuyla kaldı).")
        return
    result.notes.extend(st.notes)
    st.notes = []
    entries = []
    for a in picked:
        parts = by_q.get(a.qid) or []
        item = dict(_question_entry(qmap[a.qid]), stage1=_stage1_entries(parts))
        entries.append((item, st.wanted(parts)))
    queue = st.plan(entries)
    got_by_q: dict[str, list[dict]] = defaultdict(list)
    sent_ok: dict[str, bool] = {}
    done = 0
    while queue:
        if cancelled and cancelled():
            result.notes.append("Kart geneli (2. aşama): kullanıcı durdurdu; kalan sorular 1. aşama sonucuyla kaldı.")
            break
        call = queue.pop(0)
        qs = [it["id"] for it in call["items"]]
        report(done, done + 1 + len(queue), f"Kart geneli: {qs[0]}–{qs[-1]}")
        done += 1
        payload, images = _attach_brs(st.payload(call), brs_doc, brs_map or {}, budget_tokens, st.est,
                                      connectors=_board_connectors(view))
        system = _with_brs_rule(SYSTEM_REVIEW_BOARD) if "brs_context" in payload else SYSTEM_REVIEW_BOARD
        flags, need = {}, []
        try:
            got, problem = ask_model(payload, client, view.refdes, max_rounds, system=system,
                                     flags=flags, need_out=need, images=images)
            got = _with_brs_refs(got, flags, brs_doc)
        except Exception as exc:          # noqa: BLE001
            got, problem = {}, f"{type(exc).__name__}: {exc}"
        result.calls += 1
        if flags.get("exhausted") and not got and len(call["items"]) > 1:
            half = (len(call["items"]) + 1) // 2
            queue[:0] = [dict(call, items=call["items"][:half]), dict(call, items=call["items"][half:])]
            result.notes.append(f"Kart geneli ({qs[0]}–{qs[-1]}): model çıktı sınırını düşünmeye harcadı; sorular "
                                "ikiye bölünüp yeniden soruldu.")
            continue
        # Model eksik datasheet istedi: eklenip yeniden sorulur (en fazla STAGE2_DS_ROUNDS tur).
        asked_keys = set(call["keys"])
        new_keys, no_ds = set(), []
        for r in need:
            r = r.split(".")[0]
            if r in st.ds_key:
                if st.ds_key[r] not in asked_keys:
                    new_keys.add(st.ds_key[r])
            elif r in view.refdes:
                no_ds.append(r)
        if no_ds:
            result.notes.append(f"Kart geneli ({qs[0]}–{qs[-1]}): model datasheet istedi ama kartta datasheet'i yok: "
                                f"{', '.join(sorted(set(no_ds), key=natural_key))}.")
        if new_keys and call["depth"] < STAGE2_DS_ROUNDS and not call.get("part"):
            names = sorted({r for k in new_keys for r in st.ds(k).get("refdes") or [k]}, key=natural_key)
            result.notes.append(f"Kart geneli ({qs[0]}–{qs[-1]}): model datasheet istedi, eklenip yeniden soruldu: "
                                f"{', '.join(names)}.")
            queue[:0] = st.plan([(it, asked_keys | new_keys) for it in call["items"]], call["depth"] + 1)
            result.notes.extend(st.notes)
            st.notes = []
            continue
        if new_keys:
            names = sorted({r for k in new_keys for r in st.ds(k).get("refdes") or [k]}, key=natural_key)
            call = dict(call, not_sent=list(call.get("not_sent") or []) + names)
            result.notes.append(f"Kart geneli ({qs[0]}–{qs[-1]}): istenen datasheet gönderilemedi (tur sınırı): "
                                f"{', '.join(names)}.")
        if problem:
            result.notes.append(f"Kart geneli ({qs[0]}–{qs[-1]}): {problem}")
        for qid, ans in got.items():
            ans = dict(ans, not_sent=list(call.get("not_sent") or []), part=call.get("part"))
            got_by_q[qid].append(ans)
            sent_ok[qid] = True
    changes = []
    for a in picked:
        res = got_by_q.get(a.qid)
        if not res:
            continue
        old = a.status
        new = _stage2_status(res)
        downgraded = []
        if new == OK:
            for x in res:
                used = _mentioned(view, x["reasoning"]) | {f.split(".")[0] for fd in x["findings"] for f in fd["refs"]}
                downgraded += [name for name in x["not_sent"] if set(name.split(", ")) & used]
            if downgraded:
                new = PARTIAL
        a.label = worst_label([x.get("label", "") for x in res if x["status"] in (BAD, PARTIAL)]) or a.label
        if a.brs:
            a.brs_refs = list(dict.fromkeys(r for x in res for r in x.get("brs_refs") or [])) or a.brs_refs
        if new == NA:
            a.status = UNKNOWN
            a.summary = T("Kart geneli (2. aşama): kartta bu soruyla ilgili devre yok (\"uygulanmaz\").",
                          "Whole board (stage 2): the board has no circuit for this question (\"not applicable\").")
        else:
            a.status = new
            label_old = status_label(old) if old != PENDING else T("cevapsız", "no answer")
            a.summary = (T("Kart geneli (2. aşama) karar: ", "Whole board (stage 2) decision: ") + status_label(new)
                         + (T(f" (1. aşama: {label_old}).", f" (stage 1: {label_old}).") if old != new
                            else T(" (1. aşamayla aynı).", " (same as stage 1).")))
        if downgraded:
            a.summary += T(f" Gönderilemeyen datasheet'e ({'; '.join(downgraded)}) dayandığı için \"uygun\" "
                           "yerine \"kısmen\".",
                           f" \"Partially\" instead of \"compliant\": it relies on datasheets that could not be "
                           f"sent ({'; '.join(downgraded)}).")
        stage1_notes = [T("1. aşama — ", "Stage 1 — ") + n for n in a.model_notes]
        stage1_findings = [T("1. aşama bulgusu", "Stage 1 finding") + f" ({fd.block_id or CARD}): {fd.text}"
                           for fd in a.findings]
        a.model_notes, a.findings = [], []
        for x in res:
            prefix = T("Kart geneli", "Whole board") + (T(f" (datasheet grubu {x['part']})", f" (datasheet group "
                                                                                    f"{x['part']})") if x.get("part") else "")
            if x["reasoning"]:
                a.model_notes.append(f"{prefix} [{status_label(x['status'])}] {x['reasoning']}")
            for fd in x["findings"]:
                a.findings.append(Finding(fd["text"], fd["refs"], None, "model", fd.get("affects_function"),
                                          fd.get("impact", "")))
        a.model_notes += stage1_notes + stage1_findings
        if (a.status if new != NA else NA) != old:
            changes.append(f"{a.qid}: {STATUS_LABELS.get(old, 'cevapsız')} → "
                           f"{STATUS_LABELS.get(a.status, a.status) if new != NA else 'uygulanmaz'}")
    result.notes.append(f"Kart geneli (2. aşama): {len(picked)} soru kartın tamamıyla yeniden soruldu, "
                        f"{len(got_by_q)} soruya cevap alındı" + (f"; değişenler: {', '.join(changes)}." if changes
                                                                   else "; sonuç değişmedi."))


BRS_NOT_LOADED = "BRS dosyası yüklenmedi; soru BRS'siz değerlendirildi."
BRS_NO_MATCH = "BRS'de bu soruyla ilgili madde bulunamadı; soru BRS'siz değerlendirildi."

# BRS (kullanıcı kararları, 2026-12-27; önceki ayrı "BRS aşaması" kaldırıldı): "BRS Bağımlı Kurallar: Evet" olan
# soru için önce model BRS'de ilgili olabilecek maddeleri seçer (``match_brs``; kod kimlikleri BRS'de doğrular).
# Soru diğer sorular gibi blok blok + kart geneli sorulur; ilgili maddeler (ve resimleri) o sorunun yanında gider
# (``brs_context``). İlgili madde yoksa ya da BRS yüklenmediyse soru BRS'siz, normal soru gibi değerlendirilir.
SYSTEM_BRS_MATCH = """You help a board design review. "brs_index" lists requirements of the board's requirements specification (BRS): id, section, a short text; items of kind "table" / "figure" are tables or figures (e.g. connector pinouts). For EACH question in "questions" pick the BRS items that could be relevant to it (same subject, connector, interface, signal or rail name, voltage, function, test or verification topic). Be inclusive but do not pick unrelated items; an empty list when nothing is relevant. Use only exact ids from brs_index; never invent ids. Answer ONLY with JSON: {"matches": [{"id": "Q25", "brs_refs": ["BRS-12", "Table-49"], "reason": "Türkçe kısa gerekçe"}]} with one entry for every question."""

BRS_RULE = (" Some questions depend on the board's requirements specification (BRS). \"brs_context\" gives, for such "
            "a question (\"by_question\": question id → BRS ids), the BRS requirements selected as relevant to it "
            "(\"items\": id, section, text, attributes; kind \"table\" / \"figure\" are BRS tables or figures, their "
            "images are attached after this JSON with labels IMG1, IMG2… listed in \"images\"). For those questions "
            "compare the board with what these requirements say (connector pinouts against the nets on the connector "
            "pins, rail voltages, interfaces, signals, parts), name the BRS ids in the reasoning and findings, and put "
            "the ids you actually used in that answer's \"brs_refs\" (an empty list if they turned out irrelevant: "
            "then say so and evaluate without them). When you read a value from an image, say so (\"BRS görselinden "
            "okundu: …\"). A question without BRS items is evaluated normally from the board data; never answer "
            "\"degerlendirilemedi\" only because there is no BRS requirement. Never invent BRS ids or requirements.")



def _with_brs_rule(system: str) -> str:
    return system.replace(" All text values in Turkish", BRS_RULE + " All text values in Turkish", 1)


BRS_IMAGE_TOKENS = 1500           # resim başına tahmini girdi
MAX_BRS_IMAGES = 8                # bir çağrıda en fazla resim
BRS_MATCH_QUESTIONS = 20          # eşleştirme çağrısında en fazla soru


def load_brs(settings):
    """Ayardaki BRS dosyası (yoksa/okunamazsa None ve not)."""
    path = getattr(settings, "brs_file", "") or ""
    if not path:
        return None, []
    if not Path(path).is_file():
        return None, [f"BRS dosyası bulunamadı: {path}"]
    from .brs import parse_brs
    try:
        doc = parse_brs(path)
    except Exception as exc:          # noqa: BLE001 - BRS okunamazsa sorular BRS'siz kalır
        return None, [f"BRS dosyası okunamadı ({Path(path).name}): {type(exc).__name__}: {exc}"]
    if not doc.items:
        return None, doc.notes + ["BRS'de arayüz/fonksiyonel gereksinim bulunamadı; BRS'ye bağımlı sorular "
                                  "BRS'siz değerlendirilecek."]
    return doc, doc.notes


def match_brs(brs_doc, questions: list[Question], client, budget_tokens: int, chars_per_token: float,
              max_rounds: int, result: ReviewResult, cancelled=None) -> dict[str, list[str]]:
    """Model her BRS'ye bağımlı soru için BRS'de ilgili olabilecek maddeleri seçer: soru → BRS kimlikleri."""
    from .llm.client import JSONParseError, parse_json_response
    from .tokens import estimate_tokens
    out: dict[str, list[str]] = {q.qid: [] for q in questions}
    if not questions:
        return out
    index = [i.to_model(False, 240) for i in brs_doc.items]
    for e in index:
        e.pop("images", None)
    room = max(2_000, budget_tokens - 3_000 - BRS_MATCH_QUESTIONS * 250)
    chunks, cur = [], []                     # BRS dizini bütçeye sığmazsa parçalara bölünür, sonuçlar birleşir
    for e in index:
        if cur and estimate_tokens(cur + [e], chars_per_token) > room:
            chunks.append(cur)
            cur = []
        cur.append(e)
    if cur:
        chunks.append(cur)
    answered: set[str] = set()
    for k in range(0, len(questions), BRS_MATCH_QUESTIONS):
        batch = questions[k:k + BRS_MATCH_QUESTIONS]
        for ci, chunk in enumerate(chunks):
            if cancelled and cancelled():
                return out
            task = {"task": "Select the BRS items relevant to each question.",
                    "questions": [{"id": q.qid, "question": q.text, **({"how_to_check": q.how_to_check}
                                                                      if q.how_to_check else {})} for q in batch],
                    "brs_index": chunk}
            if len(chunks) > 1:
                task["brs_part"] = f"{ci + 1}/{len(chunks)}"
            convo = [{"role": "system", "content": SYSTEM_BRS_MATCH},
                     {"role": "user", "content": json.dumps(task, ensure_ascii=False)}]
            for _ in range(max(1, max_rounds)):
                try:
                    res = client.chat(convo, json_mode=True)
                    result.calls += 1
                    obj = parse_json_response(res.content or "")
                except JSONParseError as exc:
                    convo = convo + [{"role": "assistant", "content": res.content or ""},
                                     {"role": "user", "content": f"Invalid JSON ({exc}). Answer ONLY with the JSON."}]
                    continue
                except Exception as exc:      # noqa: BLE001 - eşleştirme olmazsa sorular BRS'siz değerlendirilir
                    result.notes.append(f"BRS eşleştirme hatası ({batch[0].qid}–{batch[-1].qid}): "
                                        f"{type(exc).__name__}: {exc}")
                    break
                items = obj.get("matches") if isinstance(obj, dict) else obj if isinstance(obj, list) else None
                bad = []
                for it in items or []:
                    if not isinstance(it, dict):
                        continue
                    qid = str(it.get("id") or "").strip().upper()
                    if qid not in out:
                        continue
                    answered.add(qid)
                    refs = it.get("brs_refs") or []
                    for r in refs if isinstance(refs, list) else [refs]:
                        item = brs_doc.lookup(str(r))
                        if item is None:
                            bad.append(str(r))
                        elif item.rid not in out[qid]:
                            out[qid].append(item.rid)
                if bad:
                    result.notes.append(f"BRS eşleştirme: BRS'de olmayan kimlikler atıldı: {', '.join(bad[:10])}.")
                break
    for q in questions:
        if q.qid not in answered:
            result.notes.append(f"BRS eşleştirme: {q.qid} için modelden cevap alınamadı; BRS'siz değerlendirilecek.")
    found = [f"{q} → {', '.join(r)}" for q, r in out.items() if r]
    none = [q for q, r in out.items() if not r]
    result.notes.append("BRS eşleştirme (model): " + ("; ".join(found) if found else "hiçbir soruya madde bulunmadı")
                        + (f". İlgili madde bulunmayan (BRS'siz değerlendirildi): {', '.join(none)}." if none else "."))
    return out


def brs_context(brs_doc, brs_map: dict[str, list[str]], qids: list[str], room_tokens: int, est
                ) -> tuple[dict | None, list]:
    """Bir çağrıdaki soruların ilgili BRS maddeleri + resimleri, bütçeye göre (önce öznitelikler, sonra metin
    kısaltılır, sonra resimler azalır)."""
    by_q = {q: brs_map[q] for q in qids if brs_map.get(q)}
    if brs_doc is None or not by_q:
        return None, []
    rids = list(dict.fromkeys(r for refs in by_q.values() for r in refs))
    items = [brs_doc.lookup(r) for r in rids]
    items = [i for i in items if i is not None]
    labels = [lb for i in items for lb in i.images if lb in brs_doc.images]
    images = [brs_doc.images[lb] for lb in labels][:MAX_BRS_IMAGES]
    note = None
    for attrs, max_text in ((True, None), (False, None), (False, 600), (False, 250)):
        sent = {lb.label for lb in images}
        ctx = {"document": brs_doc.title or Path(brs_doc.path).name, "by_question": by_q,
               "items": [dict(i.to_model(attrs, max_text), images=[lb for lb in i.images if lb in sent])
                         if i.images else i.to_model(attrs, max_text) for i in items]}
        if note:
            ctx["note"] = note
        if est(ctx) + len(images) * BRS_IMAGE_TOKENS <= room_tokens:
            return ctx, images
        note = "BRS maddeleri bütçe nedeniyle kısaltıldı"
    while images and est(ctx) + len(images) * BRS_IMAGE_TOKENS > room_tokens:
        images = images[:-1]
    sent = {lb.label for lb in images}
    for it in ctx["items"]:
        if "images" in it:
            it["images"] = [lb for lb in it["images"] if lb in sent]
    return ctx, images


def _brs_refs_from(flags: dict, brs_doc) -> dict[str, tuple[list[str], list[str]]]:
    """Cevaplardaki ``brs_refs``: soru → (BRS'de olan kimlikler, olmayanlar)."""
    out: dict[str, tuple[list[str], list[str]]] = {}
    if brs_doc is None:
        return out
    for obj in flags.get("objs") or []:
        items = obj.get("answers") if isinstance(obj, dict) else obj if isinstance(obj, list) else None
        for it in items or []:
            if not isinstance(it, dict) or not isinstance(it.get("brs_refs"), list):
                continue
            good, bad = [], []
            for r in it["brs_refs"]:
                item = brs_doc.lookup(str(r))
                if item is None:
                    bad.append(str(r))
                elif item.rid not in good:
                    good.append(item.rid)
            out[str(it.get("id") or "").strip().upper()] = (good, bad)
    return out


def _with_brs_refs(got: dict, flags: dict, brs_doc) -> dict:
    """Cevaplara doğrulanmış ``brs_refs`` eklenir; BRS'de olmayan kimlik atılır ve gerekçeye yazılır."""
    refs = _brs_refs_from(flags, brs_doc)
    out = {}
    for qid, ans in got.items():
        good, bad = refs.get(qid, ([], []))
        ans = dict(ans, brs_refs=good)
        if bad:
            ans["reasoning"] = (ans.get("reasoning") or "") + T(
                f" [kod: BRS'de olmayan madde kimliği atıldı: {', '.join(bad)}]",
                f" [code: id not in the BRS removed: {', '.join(bad)}]")
        out[qid] = ans
    return out


def _board_connectors(view: BoardView) -> dict:
    """Konnektör başına pin → net (BRS pinout tablolarıyla karşılaştırma için)."""
    out = {}
    for r in view.sorted(view.refdes):
        if view.cat(r) == "connector":
            pins = {str(p.get("pin")): (p.get("net") or T("bağlantısız", "unconnected"))
                    for p in view.comps[r].get("pins") or []}
            out[r] = dict(sorted(pins.items(), key=lambda kv: natural_key(kv[0])))
    return out


def _attach_brs(payload: dict, brs_doc, brs_map: dict, budget_tokens: int, est, connectors: dict | None = None
                ) -> tuple[dict, list]:
    """İsteğe sorularının ilgili BRS maddelerini ekler: (yeni istek, resimler)."""
    qids = [q["id"] for q in payload.get("questions") or []]
    room = max(1_500, budget_tokens - est(payload))
    ctx, images = brs_context(brs_doc, brs_map, qids, room, est)
    if ctx is None:
        return payload, []
    template = dict(payload.get("response_template") or RESPONSE_TEMPLATE_ALL)
    template["answers"] = [dict((template.get("answers") or RESPONSE_TEMPLATE_ALL["answers"])[0],
                                brs_refs=["BRS-12", "Table-49"])]
    out = dict(payload, brs_context=ctx, response_template=template)
    if connectors:
        out["board_connectors"] = connectors
    return out, images


def _review_language(fn):
    """Kontrol ayardaki dilde çalışır (``lang``): kod metinleri ``T`` ile, model istemleri istemci sarmalayıcısıyla."""
    @functools.wraps(fn)
    def inner(doc, settings, board=None, client=None, *args, **kw):
        with use_lang(settings_lang(settings)):
            return fn(doc, settings, board, wrap(client), *args, **kw)
    return inner


@_review_language
def run_all_model_review(doc: dict, settings, board=None, client=None, budget_tokens: int = 40_000,
                         chars_per_token: float = 3.0, max_rounds: int = 3, max_output_tokens: int = 8192,
                         progress=None, cancelled=None, source: str = "", model_name: str | None = None,
                         notes: list[str] | None = None, whole_board: bool = True) -> ReviewResult:
    """Bütün aktif sorular yalnız modelle cevaplanır (kod değerlendirmesi yok). 1. aşama blok blok; 2. aşamada
    sonucu belirsiz/uygunsuz sorular kartın tamamıyla yeniden sorulur (``run_board_stage``)."""
    doc, added = with_board_datasheets(doc, board)
    view = BoardView(doc, board, settings)
    questions = review_questions(settings)
    answers = [Answer(q.qid, q.group, q.text, "model", status=PENDING, source="model", criticality=q.criticality,
                      how_to_check=q.how_to_check, brs=q.brs) for q in questions]
    # BRS'ye bağımlı sorular (kullanıcı kararı, 2026-12-27): model BRS'de ilgili maddeleri seçer, soru normal akışta
    # bu maddelerle sorulur; ilgili madde yoksa ya da BRS yüklenmediyse BRS'siz değerlendirilir.
    brs_doc, brs_notes = load_brs(settings)
    result = ReviewResult(answers, (doc.get("meta") or {}).get("board_name") or "", source, model_name,
                          list(notes or []) + brs_notes)
    if brs_doc is not None:
        result.brs = brs_doc.summary()
    result.netlist_hash = (doc.get("meta") or {}).get("netlist_hash") or ""
    if client is not None:
        from .schematic_decoupling import decoupling_map
        view.decoupling, dnotes = decoupling_map(view, getattr(settings, "schematic_pdf", "") or None)
        result.notes.extend(dnotes)
    result.notes.append("Yöntem: tüm sorular modelle (kod değerlendirmesi yok; kod yalnız netlist ve datasheet "
                        "verisini blok blok hazırladı).")
    # Analiz dosyasının uyumsuzluk kayıtları da listelenir (kullanıcı isteği, 2026-12-07); netlist'ten kurulan
    # belgede analiz (model kararı) olmadığı için eklenmez.
    if ((doc.get("meta") or {}).get("model") or {}).get("role") != "netlist_only":
        result.issues = analysis_issues(doc)
    if added:
        result.notes.append(f"Datasheet klasöründen {len(added)} parçaya datasheet eklendi: {', '.join(added[:20])}"
                            + (" …" if len(added) > 20 else ""))
    if any(a.brs for a in answers) and brs_doc is None:
        result.notes.append(f"{sum(a.brs for a in answers)} BRS'ye bağımlı soru BRS'siz değerlendirildi (BRS dosyası "
                            "yüklenmedi).")
    if client is None:
        mark_unanswered(answers, T("Model seçilmediği için değerlendirilmedi.", "Not evaluated: no model selected."))
        return result
    from .tokens import estimate_tokens
    est = lambda obj: estimate_tokens(obj, chars_per_token)      # noqa: E731
    report = progress or (lambda *_: None)
    brs_map: dict[str, list[str]] = {}
    brs_questions = [q for q in questions if q.brs]
    if brs_doc is not None and brs_questions:
        report(0, 1, "BRS: ilgili maddeler eşleştiriliyor")
        brs_map = match_brs(brs_doc, brs_questions, client, budget_tokens, chars_per_token, max_rounds, result,
                            cancelled)
    requests = build_all_model_requests(view, questions, settings, budget_tokens, chars_per_token,
                                        max_output_tokens, board, separate={q for q, r in brs_map.items() if r})
    for req in requests:
        req["payload"], req["images"] = _attach_brs(req["payload"], brs_doc, brs_map, budget_tokens, est)
    by_q: dict[str, list[tuple[str, dict]]] = defaultdict(list)
    seen_issues: set = set()
    queue = list(requests)
    done = 0
    while queue:
        req = queue.pop(0)
        if cancelled and cancelled():
            result.notes.append("Kullanıcı durdurdu; kalan çağrılar yapılmadı.")
            break
        group = req["group"]
        asked = req["payload"]["questions"]
        qs = [q["id"] for q in asked]
        report(done, done + 1 + len(queue), f"{group}: {qs[0]}–{qs[-1]}")
        done += 1
        found: list[dict] = []
        flags: dict = {}
        try:
            system = _with_brs_rule(SYSTEM_REVIEW_ALL) if "brs_context" in req["payload"] else SYSTEM_REVIEW_ALL
            got, problem = ask_model(req["payload"], client, view.refdes, max_rounds, system=system,
                                     issues_out=found, flags=flags, images=req.get("images"))
            got = _with_brs_refs(got, flags, brs_doc)
        except Exception as exc:          # noqa: BLE001 - bir isteğin hatası diğerlerini durdurmasın
            got, problem = {}, f"{type(exc).__name__}: {exc}"
        result.calls += 1
        if flags.get("exhausted") and not got and len(asked) > 1:
            # Düşünen model çıktı sınırını düşünmeye harcadı: sorular ikiye bölünüp yeniden sorulur.
            half = (len(asked) + 1) // 2
            first, second = asked[:half], asked[half:]
            base = {k: v for k, v in req["payload"].items() if k not in ("brs_context", "board_connectors")}
            p1 = dict(base, questions=first)
            p2 = dict(base, questions=second, report_other_issues=False, response_template=RESPONSE_TEMPLATE_ALL)
            if "other_issues" not in (base.get("response_template") or {}):
                p1["response_template"] = RESPONSE_TEMPLATE_ALL
            split = []
            for pl in (p1, p2):
                pl, imgs = _attach_brs(pl, brs_doc, brs_map, budget_tokens, est)
                split.append({"group": group, "payload": pl, "images": imgs})
            queue[:0] = split
            result.notes.append(f"{group} ({qs[0]}–{qs[-1]}): model çıktı sınırını düşünmeye harcadı; sorular "
                                f"ikiye bölünüp yeniden soruldu ({first[0]['id']}–{first[-1]['id']}, "
                                f"{second[0]['id']}–{second[-1]['id']}).")
            continue
        if problem:
            result.notes.append(f"{group} ({qs[0]}–{qs[-1]}): {problem}")
        for qid, ans in got.items():
            by_q[qid].append((group, ans))
        for it in found:
            key = (frozenset(it["refs"]), fold(re.split(r" \[(?:kod|code):", it["text"])[0]))
            if key in seen_issues:
                continue
            seen_issues.add(key)
            result.issues.append(Issue(f"M{len(result.issues) + 1:03d}", it["kind"], it["text"], it["refs"],
                                       None if group == CARD else group, it["datasheet_claim"], it["netlist_evidence"],
                                       it["reasoning"], it["severity"], "model", it.get("affects_function"),
                                       it.get("impact", "")))
    for a in answers:
        parts = by_q.get(a.qid) or []
        if not parts:
            continue                       # durdurulduysa/cevap yoksa aşağıda işaretlenir
        a.status, all_na = _merge_all(parts)
        if a.brs:
            a.brs_refs = list(dict.fromkeys(r for _g, p in parts for r in p.get("brs_refs") or []))
        a.label = worst_label([p["label"] for _g, p in parts if p.get("label") and p["status"] in (BAD, PARTIAL)])
        scopes = [g for g, p in parts if p["status"] != NA]
        if is_en():
            a.summary = ("Model: the board has no circuit for this question (\"not applicable\" in every scope)."
                         if all_na else f"Model evaluated {len(parts)} scopes"
                         + (f" (not applicable in {len(parts) - len(scopes)})." if len(scopes) < len(parts) else "."))
        else:
            a.summary = ("Model: kartta bu soruyla ilgili devre yok (her kapsamda \"uygulanmaz\")." if all_na else
                         f"Model {len(parts)} kapsamda değerlendirdi" + (
                             f" ({len(parts) - len(scopes)} kapsamda uygulanmaz)." if len(scopes) < len(parts) else "."))
        for group, ans in parts:
            if ans["status"] == NA:
                continue
            prefix = "" if len(scopes) == 1 else f"{group}: "
            if ans["reasoning"]:
                a.model_notes.append(prefix + f"[{status_label(ans['status'])}] " + ans["reasoning"])
            for fd in ans["findings"]:
                a.findings.append(Finding(fd["text"], fd["refs"], None if group == CARD else group, "model",
                                          fd.get("affects_function"), fd.get("impact", "")))
    if whole_board and not (cancelled and cancelled()):
        stage_report = lambda d, total, msg: report(done + d, done + total, msg)    # noqa: E731
        run_board_stage(view, answers, by_q, questions, client, settings, board, budget_tokens, chars_per_token,
                        max_rounds, max_output_tokens, _review_rules(settings), _review_rails(view), result,
                        stage_report, cancelled, brs_doc=brs_doc, brs_map=brs_map)
    for a in answers:                      # BRS'ye bağımlı sorularda BRS'nin nasıl kullanıldığı özete eklenir
        if not a.brs:
            continue
        if brs_doc is None:
            extra = T(BRS_NOT_LOADED, "BRS file not loaded; evaluated without the BRS.")
        elif not brs_map.get(a.qid):
            extra = T(BRS_NO_MATCH, "No BRS requirement relevant to this question; evaluated without the BRS.")
        else:
            refs = ", ".join(a.brs_refs) or T("yok (model ilgisiz buldu)", "none (the model found them irrelevant)")
            extra = T(f"BRS'de ilgili bulunan maddeler: {', '.join(brs_map[a.qid])}; cevapta dayanılan: {refs}.",
                      f"BRS requirements found relevant: {', '.join(brs_map[a.qid])}; used in the answer: {refs}.")
        a.summary = (a.summary + " " if a.summary else "") + extra
    if not (cancelled and cancelled()):
        report(1, 1, "Uyumsuzlukların işlev etkisi")
        assess_impacts(result, client, max_rounds, cancelled)
    report(1, 1, "Tamamlandı")
    mark_unanswered(answers, T("Model cevabı alınamadı.", "No model answer."))
    return result


@_review_language
def run_issues_review(doc: dict, settings, board=None, client=None, budget_tokens: int = 40_000,
                      chars_per_token: float = 3.0, max_rounds: int = 3, max_output_tokens: int = 8192,
                      progress=None, cancelled=None, source: str = "", model_name: str | None = None,
                      notes: list[str] | None = None) -> ReviewResult:
    """Yüklenen sorular dışında yalnız uyumsuzluklar (kullanıcı isteği, 2026-12-16): her blok (parça grubu) için
    tek çağrıda ``other_issues``; analiz dosyasının uyumsuzluk kayıtları da listelenir. Soru cevabı yoktur."""
    doc, added = with_board_datasheets(doc, board)
    view = BoardView(doc, board, settings)
    result = ReviewResult([], (doc.get("meta") or {}).get("board_name") or "", source, model_name, list(notes or []))
    result.netlist_hash = (doc.get("meta") or {}).get("netlist_hash") or ""
    if client is not None:
        from .schematic_decoupling import decoupling_map
        view.decoupling, dnotes = decoupling_map(view, getattr(settings, "schematic_pdf", "") or None)
        result.notes.extend(dnotes)
    result.notes.append("Yöntem: yalnız uyumsuzluk kontrolü (yüklenen sorular sorulmadı; model her blokta "
                        "datasheet ile netlist'i karşılaştırdı).")
    if ((doc.get("meta") or {}).get("model") or {}).get("role") != "netlist_only":
        result.issues = analysis_issues(doc)
    if added:
        result.notes.append(f"Datasheet klasöründen {len(added)} parçaya datasheet eklendi: {', '.join(added[:20])}"
                            + (" …" if len(added) > 20 else ""))
    if client is None:
        result.notes.append("Model seçilmediği için uyumsuzluk kontrolü yapılmadı.")
        return result
    requests = build_all_model_requests(view, [], settings, budget_tokens, chars_per_token, max_output_tokens, board,
                                        issues_only=True)
    report = progress or (lambda *_: None)
    seen: set = set()
    for k, req in enumerate(requests):
        if cancelled and cancelled():
            result.notes.append("Kullanıcı durdurdu; kalan bloklar kontrol edilmedi.")
            break
        group = req["group"]
        part = req["payload"]["scope"].get("part")
        label = group + (f" ({part.split(' ')[0]})" if part else "")
        report(k, len(requests), f"{label}: uyumsuzluklar")
        found: list[dict] = []
        flags: dict = {}
        try:
            _got, problem = ask_model(req["payload"], client, view.refdes, max_rounds, system=SYSTEM_REVIEW_ISSUES,
                                      issues_out=found, flags=flags)
        except Exception as exc:          # noqa: BLE001 - bir bloğun hatası diğerlerini durdurmasın
            problem = f"{type(exc).__name__}: {exc}"
        result.calls += 1
        if flags.get("exhausted") and not found:
            problem = (problem or "") + " (model çıktı sınırını düşünmeye harcadı: Ayarlar'da \"Maks. çıktı token\" artırılabilir)"
        if problem:
            result.notes.append(f"{label}: {problem}")
        for it in found:
            key = (frozenset(it["refs"]), fold(re.split(r" \[(?:kod|code):", it["text"])[0]))
            if key in seen:
                continue
            seen.add(key)
            result.issues.append(Issue(f"M{sum(i.source == 'model' for i in result.issues) + 1:03d}", it["kind"],
                                       it["text"], it["refs"], group, it["datasheet_claim"], it["netlist_evidence"],
                                       it["reasoning"], it["severity"], "model", it.get("affects_function"),
                                       it.get("impact", "")))
    if not (cancelled and cancelled()):
        report(1, 1, "Uyumsuzlukların işlev etkisi")
        assess_impacts(result, client, max_rounds, cancelled)
    report(1, 1, "Tamamlandı")
    return result


SYSTEM_IMPACT = """You are an experienced electrical/electronic board DESIGN REVIEW and TEST DESIGN engineer. You get \
a list of datasheet-vs-netlist discrepancies of ONE board (id, kind, text, refs, what the datasheet says, what the \
netlist shows, the analysis model's decision and reasoning). For each one decide whether it affects a function of the \
board in operation. """ + IMPACT_RULE + """ Answer for every id. All text values in Turkish; JSON keys in English. \
Answer ONLY with the JSON object of the response template."""

IMPACT_BATCH = 20


def assess_impacts(result: ReviewResult, client, max_rounds: int = 3, cancelled=None) -> int:
    """Kararı olmayan uyumsuzluklar (analiz dosyasının D… kayıtları; modelin belirtmediği M…) için "kartın işlevini
    etkiler mi" kararı (kullanıcı isteği, 2026-12-16). Model çağrısı sayısını döndürür."""
    from .llm.client import JSONParseError, parse_json_response
    from .llm.prompts import correction_message
    todo = [i for i in result.issues if i.affects_function is None]
    calls = 0
    for k in range(0, len(todo), IMPACT_BATCH):
        if cancelled and cancelled():
            result.notes.append("Kullanıcı durdurdu; kalan uyumsuzlukların işlev etkisi değerlendirilmedi.")
            break
        batch = {i.iid: i for i in todo[k:k + IMPACT_BATCH]}
        payload = {"task": "Her uyumsuzluk için kartın işlevini etkiler mi?",
                   "issues": [{"id": i.iid, "kind": i.kind, "text": i.text, "refs": i.refs[:12],
                                      "block": i.block_id, "datasheet_claim": i.datasheet_claim,
                                      "netlist_evidence": i.netlist_evidence, "reasoning": i.reasoning,
                                      "severity": i.severity} for i in batch.values()],
                   "response_template": {"impacts": [{"id": "D012", "affects_function": True,
                                                      "impact": "Türkçe: kartın hangi işlevi nasıl etkilenir"}]}}
        convo = [{"role": "system", "content": SYSTEM_IMPACT},
                 {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]
        left = set(batch)
        for _ in range(max(1, max_rounds)):
            try:
                res = client.chat(convo, json_mode=True)
            except Exception as exc:          # noqa: BLE001 - etki değerlendirmesi raporu durdurmasın
                result.notes.append(f"İşlev etkisi değerlendirilemedi: {type(exc).__name__}: {exc}")
                break
            calls += 1
            text = res.content or ""
            try:
                obj = parse_json_response(text)
            except JSONParseError as exc:
                convo += [{"role": "assistant", "content": text}, correction_message([f"invalid JSON: {exc}"])]
                continue
            items = obj.get("impacts") if isinstance(obj, dict) else obj
            for it in items if isinstance(items, list) else []:
                if not isinstance(it, dict):
                    continue
                iid = str(it.get("id") or "").strip()
                aff, impact = _impact(it)
                if iid in left and aff is not None:
                    batch[iid].affects_function, batch[iid].impact = aff, impact
                    left.discard(iid)
            if not left:
                break
            convo += [{"role": "assistant", "content": text},
                      correction_message([f"affects_function missing or invalid for: {', '.join(sorted(left))}"])]
        if left:
            result.notes.append(f"İşlev etkisi alınamayan uyumsuzluklar: {', '.join(sorted(left))}.")
    if calls:
        result.calls += calls
        n = sum(1 for i in result.issues if i.affects_function)
        result.notes.append(f"Uyumsuzlukların işlev etkisi modelle değerlendirildi ({calls} çağrı): {n} uyumsuzluk "
                            "kartın işlevini etkiliyor.")
    return calls


# --------------------------------------------------------------------------------------------------------------
# Dosyalar
# --------------------------------------------------------------------------------------------------------------

COLUMNS = [("qid", "No"), ("group", "Grup"), ("question", "Soru"), ("criticality", "Kritiklik"), ("brs", "BRS"),
           ("finding_class", "Bulgu sınıfı"), ("result_label", "Etiket"),
           ("status", "Sonuç"),
           ("source", "Kaynak"), ("summary", "Özet"), ("findings", "Bulgular"), ("refs", "İlgili parçalar"),
           ("impact", "Kartın işlevini etkiler"),
           ("model_notes", "Model gerekçesi"), ("how_to_check", "Nasıl doğrulanır"),
           ("brs_refs", "İlgili BRS maddeleri")]
WIDTHS = [6, 18, 60, 14, 7, 14, 12, 16, 12, 50, 80, 30, 50, 60, 60, 60]


def impact_label(aff: bool | None, impact: str = "") -> str:
    return {True: "Evet" + (f": {impact}" if impact else ""), False: "Hayır", None: ""}[aff]


def rows(result: ReviewResult) -> list[dict]:
    out = []
    for a in result.answers:
        refs = []
        for f in a.findings:
            for r in f.refs:
                if r not in refs:
                    refs.append(r)
        out.append({"qid": a.qid, "group": a.group, "question": a.question, "criticality": a.criticality,
                    "brs": "Evet" if a.brs else "Hayır",
                    "finding_class": answer_class(a) if a.status in (BAD, PARTIAL) else "",
                    "result_label": LABEL_TITLES[answer_label(a)][0] if answer_label(a) else "",
                    "how_to_check": a.how_to_check, "status": STATUS_LABELS.get(a.status, a.status), "source": SOURCE_LABELS.get(a.source, a.source),
                    "summary": a.summary,
                    "findings": "\n".join(("[model] " if f.source == "model" else "") + (f"{f.block_id}: " if f.block_id else "") + f.text
                                          for f in a.findings),
                    "refs": ", ".join(refs[:40]), "model_notes": "\n".join(a.model_notes),
                    "brs_refs": "\n".join(result.brs_lines(a, None)),
                    "impact": "\n".join(f"Bulgu {k}: {impact_label(f.affects_function, f.impact)}"
                                        for k, f in enumerate(a.findings, 1) if f.affects_function is not None)})
    for i in result.issues:
        out.append({"qid": i.iid, "group": ISSUE_GROUP, "question": i.kind,
                    "status": f"Önem: {SEVERITY_LABELS.get(i.severity, i.severity)}",
                    "source": "Model" if i.source == "model" else "Analiz", "summary": i.text,
                    "findings": "\n".join(x for x in (f"Datasheet: {i.datasheet_claim}" if i.datasheet_claim else "",
                                                      f"Netlist: {i.netlist_evidence}" if i.netlist_evidence else "") if x),
                    "refs": ", ".join(i.refs[:40]), "model_notes": i.reasoning,
                    "impact": impact_label(i.affects_function, i.impact)})
    return out


def markdown(result: ReviewResult) -> str:
    c = result.counts()
    lines = [f"# Tasarım kontrolü: {result.board_name or 'kart'}", "",
             f"Kaynak: {result.source or '-'} · Model: {result.model or 'yok'} · Model çağrısı: {result.calls}", "",
             "| Sonuç | Sayı |", "|---|---|"]
    labelled = dict(result.labelled())
    for k in LABELS:
        lines.append(f"| {LABEL_TITLES[k][0]} | {len(labelled.get(k, []))} |")
    lines.append(f"| Fonksiyonu etkileyen | {len(result.functional_impacts())} |")
    for s in (BAD, PARTIAL, UNKNOWN, OK):
        lines.append(f"| {STATUS_LABELS[s]} | {c.get(s, 0)} |")
    if not result.answers:                 # yalnız uyumsuzluk kontrolü
        lines = lines[:4] + [f"Yalnız uyumsuzluk kontrolü: soru sorulmadı, {len(result.issues)} uyumsuzluk."]
    if result.notes:
        lines += ["", "## Notlar", ""] + [f"- {n}" for n in result.notes]
    impacts = result.functional_impacts()
    if impacts:
        lines += ["", "## Kartın işlevini etkileyen bulgular", "",
                  "Modelin kartın çalışmasını etkiler dediği bulgular (uygun değil / kısmen sorular ve sorular dışı "
                  "uyumsuzluklar).", ""]
        for x in impacts:
            where = f" ({x['block_id']})" if x.get("block_id") else ""
            num = f" bulgu {x['finding']}" if x.get("finding") else ""
            lines.append(f"- **{x['id']}{num}**{where}: {x['impact'] or '-'} — {x['text']}")
    if result.answers:
        lines += ["", "## Checklist sonuçları", "",
                  "Uygun değil ve kısmen çıkan sorular modelin etiketine göre (Excel'de Tavsiye olan sorular "
                  "Tavsiye; Hata olanları model Kritik ya da Warning diye ayırır), sonra uygun ve "
                  "değerlendirilemeyen sorular.", ""]
        groups = [(LABEL_TITLES[k][0], items) for k, items in result.labelled()]
        groups += [(STATUS_LABELS[st], [a for a in result.answers if a.status == st]) for st in (OK, UNKNOWN)]
        for title, items in groups:
            if not items:
                continue
            lines += [f"### {title} ({len(items)})", ""]
            lines += [f"- {a.qid} [{STATUS_LABELS.get(a.status, a.status)}] {a.question}" for a in items]
            lines.append("")
    group = None
    for a in result.answers:
        if a.group != group:
            group = a.group
            lines += ["", f"## {group}"]
        crit = (f" · Kritiklik: {a.criticality}" if a.criticality else "") + (" · BRS'ye bağımlı" if a.brs else "")
        if answer_label(a):
            crit = f" · Etiket: {LABEL_TITLES[answer_label(a)][0]}" + crit
        lines += ["", f"### {a.qid}. {a.question}", "",
                  f"**Sonuç: {STATUS_LABELS.get(a.status, a.status)}** ({SOURCE_LABELS.get(a.source, a.source)}){crit}", ""]
        if a.how_to_check:
            lines += [f"*Nasıl doğrulanır:* {a.how_to_check}", ""]
        if a.brs_refs:
            lines += ["*İlgili BRS maddeleri:*"] + [f"- {x}" for x in result.brs_lines(a)] + [""]
        if a.summary:
            lines.append(a.summary)
        for n in a.model_notes:
            lines += ["", f"Model: {n}"]
        if a.findings:
            lines.append("")
            for f in a.findings:
                tag = "[model] " if f.source == "model" else ""
                where = f"{f.block_id}: " if f.block_id else ""
                imp = f" *(İşlevi etkiler: {impact_label(f.affects_function, f.impact)})*" if f.affects_function else ""
                lines.append(f"- {tag}{where}{f.text}{imp}")
    if result.issues:
        lines += ["", "## Sorular dışındaki uyumsuzluklar", "",
                  "| No | Kaynak | Blok | Tür | Önem | İşlevi etkiler | Tanım | Datasheet | Netlist | Gerekçe | Parçalar |",
                  "|---|---|---|---|---|---|---|---|---|---|---|"]
        cell = lambda x: str(x or "").replace("|", "/").replace("\n", " ")     # noqa: E731
        for i in result.issues:
            lines.append("| " + " | ".join(cell(x) for x in (
                i.iid, "Model" if i.source == "model" else "Analiz", i.block_id, i.kind,
                SEVERITY_LABELS.get(i.severity, i.severity), impact_label(i.affects_function, i.impact), i.text,
                i.datasheet_claim, i.netlist_evidence, i.reasoning,
                ", ".join(i.refs[:12]))) + " |")
    return "\n".join(lines) + "\n"


FILE_STEM = "design_control"   # kullanıcı isteği, 2026-12-22 (önce tasarim_kontrolu)


def file_stem(result: ReviewResult | None) -> str:
    """``<kart>_design_control`` (kullanıcı isteği, 2026-12-27: dosya adının başında kart no)."""
    from .outnames import board_tag
    return f"{board_tag(result.board_name if result else None)}_{FILE_STEM}"


def write_outputs(result: ReviewResult, out_dir: Path) -> list[Path]:
    from .pipeline.test_plan import write_xlsx
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = file_stem(result)
    paths = [out_dir / f"{stem}.json", out_dir / f"{stem}.md", out_dir / f"{stem}.xlsx"]
    paths[0].write_text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    paths[1].write_text(markdown(result), encoding="utf-8")
    write_xlsx(rows(result), paths[2], sheet_name="Tasarım kontrolü", columns=COLUMNS, widths=WIDTHS)
    return paths
