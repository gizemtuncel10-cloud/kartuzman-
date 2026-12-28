"""Uygulama ayarları: model ayarları, eşikler, ray desenleri ve pasif listeleri (SPEC 5, 6, 7, 9).

API anahtarları bu dosyada TUTULMAZ; bkz. ``keystore.py``.
"""
from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

CONFIG_DIR_ENV = "PCB_ANALYZER_CONFIG_DIR"
CONFIG_FILE_NAME = "settings.json"
MODEL_IDS = ("model1", "model2", "model3")

SSL_MODES = ("on", "off", "custom_ca")


@dataclass
class ModelConfig:
    model_id: str = "model1"
    display_name: str = "model1"
    api_url: str = ""
    model_name: str = ""
    # kullanıcı adı (kullanıcı isteği, 2026-12-22): yalnız ileride veri toplamak için saklanır; API'ye gönderilmez
    user_name: str = ""
    timeout_s: float = 300.0         # akışlı cevapta: iki parça arasında en uzun sessizlik
    context_window: int = 128_000
    max_output_tokens: int = 8_192
    input_budget_ratio: float = 0.55
    temperature: float = 0.1
    ssl_mode: str = "on"
    ca_file: str = ""
    enabled: bool = True
    role_producer: bool = True
    role_judge: bool = True
    role_summarizer: bool = False
    max_retries: int = 3
    requests_per_minute: int = 0  # 0 = sınırsız
    stream: bool = True           # cevabı akışlı (SSE) al: uzun cevaplar zaman aşımına düşmez


@dataclass
class ScoreWeights:
    accuracy: float = 30.0          # refdes/pin/net doğruluğu, uydurma yok
    datasheet_usage: float = 15.0   # datasheet'in doğru kullanımı
    discrepancies: float = 20.0     # uyumsuzlukların gerekçeli kararı
    coverage: float = 10.0          # kapsam
    usefulness: float = 15.0        # test mühendisi için kullanışlılık
    schema_validity: float = 10.0   # geçerli JSON/şema uyumu


@dataclass
class Thresholds:
    rail_ic_count: int = 3                 # regex dışı net için entegre eşiği
    block_max_ics: int = 0                 # bir blokta en fazla entegre (0 = sınır yok, yalnız token bütçesi)
    block_min_components: int = 3          # entegresiz ve bundan küçük küme komşuya katılır
    local_rail_max: int = 3                # yerel ray en fazla bu kadar entegre/ayrık parçayı besler (0: kapalı)
    dnp_without_part_number: bool = True   # part_number'ı olmayan parça BOM'da yok: dizili değil (kullanıcı kararı 2026-11-08)
    hub_min_nets: int = 24                 # merkez entegre (FPGA/işlemci): en az bu kadar sinyal net'i…
    hub_min_ics: int = 3                   # …ve en az bu kadar başka entegreye bağlantı
    dispute_score_diff: float = 3.0        # iki hakem farkı bu eşiği aşarsa tartışmalı
    judge_bias_correction: bool = True     # hakemin genel sertliği/cömertliği düzeltilsin (yalnız 3 model)
    bias_min_blocks: int = 4               # bundan az blokta düzeltme uygulanmaz (ortalama kararsız)
    judge_ratio: float = 0.70              # nihai skor = oran*hakem + (1-oran)*kod
    chars_per_token: float = 3.0           # muhafazakâr token tahmini
    output_token_factor: float = 1.0       # model cevabı tahminden bu kadar uzun (üretimde kendiliğinden ölçülür)
    make_test_plan: bool = False           # test planı (JSON test_plan, test_plan.xlsx/csv); kullanıcı isteğiyle kapalı
    max_correction_rounds: int = 3         # şemaya uymayan çıktı için düzeltme turu
    failed_block_retry_passes: int = 2     # model bitince başarısız blokları kendiliğinden yeniden deneme turu
    failed_block_retry_wait_s: float = 20.0  # ilk yeniden deneme turundan önce bekleme (sonrakiler 3 katı)
    debug_logging: bool = False            # ham istem/netlist loglama (varsayılan kapalı)


@dataclass
class Patterns:
    """Ray tespiti ve parça sınıflandırma desenleri.

    Ray desenleri regex parçasıdır; ``compile_rail_pattern`` ile ``^...$`` olarak sabitlenir
    ve sona ``rail_suffix`` eklenir. Hiyerarşi öneki (``/``, ``/BLOK/``) eşleştirmeden önce atılır.
    """

    positive_supply: list[str] = field(default_factory=lambda: [
        r"V(CC|DD)\w*",                  # VCC, VDD, VCCIO, VDDIO, VCCINT, VCC_3V3_IO, VDD_CORE
        r"(AVDD|DVDD|AVCC|DVCC)\w*",
        r"V_?BAT\w*", r"VBUS\w*", r"VIN(_\w+)?", "VPP",
        r"\+?\d+(\.\d+)?V(\d+)?(_\w+)?",  # +5V, 5V, 3.3V, 3V3, 5V0, +1V8_PLL, 24V_IN
        r"P\d+V\d*(_\w+)?",               # P3V3, P5V
        r"V\+",
    ])
    negative_supply: list[str] = field(default_factory=lambda: [
        r"-\d+(\.\d+)?V(\d+)?(_\w+)?",    # -5V, -12V, -15V_A
        r"N\d+V\d*(_\w+)?",               # N5V, N12V
        r"VEE\w*", r"VNEG\w*", r"V-",
    ])
    ground: list[str] = field(default_factory=lambda: [
        r"\w*GND\w*",                    # GND, AGND, DGND, PGND, GNDA, GND_ISO, AGND1, GND_CHASSIS
        r"GROUND\w*", r"A?VSS\w*", r"CHASSIS\w*", r"EARTH\w*", r"0V(_\w+)?", "PE", r"SHIELD\w*", "SHLD",
    ])
    ambiguous: list[str] = field(default_factory=lambda: [r"VREF\w*"])
    # Datasheet'in 1-4 dışındaki bölümlerinden yalnız adı bunlardan birini içerenler analize gider
    # (kullanıcı kararı 2026-11-10: test notları ve mutlak maksimum; diğerleri yalnız JSON'da ve soru-cevapta).
    # Liste boşsa ek bölümlerin hiçbiri analize gitmez. Pin bölümünün ekleri (pin dizilimi…) her zaman gider.
    analysis_note_sections: list[str] = field(default_factory=lambda: [r"test", r"mutlak", r"absolute", r"abs\.?\s*max"])
    # Bu eklerle biten adlar besleme/ground desenine uysa da ray sayılmaz (VCC_EN, VDD_PG, VIN_SENSE).
    signal_exclude: list[str] = field(default_factory=lambda: [
        r".*_(EN|ENA|ENABLE|PG|PGOOD|POK|OK|ON|OFF|SENSE|SNS|FB|CTRL|SEL|DET|MON|MEAS|ADC|FAULT|FLT|ALERT|"
        r"INT|RST|RESET|SW|LX|BOOT|BST|SS|COMP)\d*",
    ])
    rail_suffix: str = r"(_A|_D|_FILT)?"
    passive_types: list[str] = field(default_factory=lambda: [
        # Karşılaştırma büyük/küçük harf ve tire/boşluk farkı gözetmeden yapılır
        # (FerriteBead = Ferrite-Bead).
        "Resistor", "Capacitor", "Inductor", "Ferrite", "FerriteBead",
        "Transformer", "Diode", "TestPoint", "Connector",
    ])
    # IND (bobin), ZD (zener diyot): kullanıcının kartlarındaki önekler (2026-11-15).
    passive_prefixes: list[str] = field(default_factory=lambda: [
        "R", "C", "L", "IND", "FB", "D", "ZD", "TP", "J",
    ])
    # Entegre sayılmayan ayrık parçalar (transistör, kristal, sigorta, röle, LED, direnç dizisi…).
    discrete_types: list[str] = field(default_factory=lambda: [
        "Transistor", "MOSFET", "BJT", "Crystal", "Fuse", "PTC", "Relay", "LED", "ResistorArray",
        "ResistorNetwork", "Switch", "Jumper", "Battery", "MountingHole", "Fiducial", "Varistor", "TVS",
    ])
    # K, KN: kullanıcının kartlarında konnektör (2026-11-15); röle türünden ("Relay") veya RLY önekinden tanınır.
    # TR: kullanıcının kartlarında transistör (2026-12-07).
    discrete_prefixes: list[str] = field(default_factory=lambda: [
        "Q", "TR", "Y", "F", "RLY", "LED", "RN", "RA", "SW", "S", "JP", "BT", "MH", "H", "FID", "FP", "RV",
    ])
    connector_prefixes: list[str] = field(default_factory=lambda: ["J", "P", "CN", "K", "KN"])
    # T101, T11: kullanıcının kartlarında test noktası (2026-11-15). Türü "Transformer" olan T parçası
    # türünden pasif sayılır; yalnız türü olmayan T parçası test noktasıdır.
    test_point_prefixes: list[str] = field(default_factory=lambda: ["TP", "T"])


@dataclass
class DesignReviewSettings:
    """Tasarım kontrolü (7. ekran) ayarları (kullanıcı kararları 2026-12-07)."""
    # Ek-A önek listesi (kullanıcı, 2026-12-07; TR transistör aynı gün eklendi). Büyük/küçük harf duyarsız.
    refdes_prefixes: list[str] = field(default_factory=lambda: [
        "R", "C", "L", "U", "J", "TP", "T", "D", "Q", "TR", "Y", "F", "FB", "TVS", "K", "SW", "ZD", "REL", "KN", "CN",
        "P",
    ])
    # Refdes numarasının ilk N hanesi blok kodu: TR450 → R450, R451 ("45"); U48 → R487, R488 ("48").
    block_number_digits: int = 2
    derating_percent: float = 50.0          # gerilim/güç en fazla anma değerinin bu yüzdesi
    max_ambient_c: float = 85.0             # en yüksek ortam sıcaklığı
    tp_series_ohm: float = 10_000.0         # test noktası hattındaki seri direnç (değerden okunur)
    # Kritik sinyal adları (regex parçası; net adında sözcük başında aranır, büyük/küçük harf duyarsız).
    critical_signals: list[str] = field(default_factory=lambda: [
        r"CLK|CLOCK", r"RST|RESET", r"PG|PGOOD|POWER_?GOOD", r"SDA|SCL", r"UART|TXD?|RXD?", r"CS",
        r"MOSI|MISO|SCK", r"CAN", r"(RS)?[_-]?(232|422|485)",
    ])
    disabled_questions: list[str] = field(default_factory=list)   # kapatılan soru kimlikleri (Q05…)
    question_texts: list[str] = field(default_factory=list)       # "Q05=yeni metin" (değiştirilmiş soru metni)
    custom_questions: list[str] = field(default_factory=list)     # kullanıcının eklediği sorular (modele gider)
    # Soru listesi Excel'den (kullanıcı kararı, 2026-12-08: Excel tek kaynak). Her öğe: category, question,
    # criticality, how_to_check, good_example, bad_example (question_sheet.py). Dosya yolu değil içerik saklanır.
    question_list: list[dict] = field(default_factory=list)
    question_list_file: str = ""            # yüklenen dosyanın yolu (yeniden yükleme ve bilgi için)
    question_list_loaded_at: str = ""
    unchecked_questions: list[str] = field(default_factory=list)  # işareti kaldırılan sorular (question_key)
    # PDF raporu (kullanıcı kararı, 2026-12-13): datasheet PDF klasörü (dosya adları JSON'larla aynı) ve şematik PDF.
    datasheet_pdf_dir: str = ""
    schematic_pdf: str = ""
    brs_file: str = ""          # BRS (DOORS HTML), BRS bağımlı sorular için (2026-12-25)
    # Şematik analiz bitince tasarım kontrolü kendiliğinden başlasın (kullanıcı isteği, 2026-12-28; Çalıştırma ekranı).
    start_after_analysis: bool = False
    # Tasarım kontrolü ve PDF raporunun dili (kullanıcı isteği, 2026-12-22: "pdf İngilizce olsun artık tamamen"):
    # "en" modelin cevapları, PDF etiketleri İngilizce ve datasheet alıntıları özgün; "tr" önceki gibi Türkçe.
    report_language: str = "en"
    # Geri bildirim adresi (kullanıcı isteği, 2026-12-22): PDF'teki her bulgunun "Doğru / Yanlış alarm"
    # bağlantısı bu şirket içi adrese gider (kimlikler sorgu parametresi olarak). Boşsa bağlantı eklenmez.
    feedback_url: str = ""


@dataclass
class AppConfig:
    models: list[ModelConfig] = field(default_factory=lambda: [
        ModelConfig(model_id=mid, display_name=mid, role_summarizer=(mid == "model1"))
        for mid in MODEL_IDS
    ])
    thresholds: Thresholds = field(default_factory=Thresholds)
    weights: ScoreWeights = field(default_factory=ScoreWeights)
    patterns: Patterns = field(default_factory=Patterns)
    design_review: DesignReviewSettings = field(default_factory=DesignReviewSettings)
    last_netlist_path: str = ""
    last_datasheet_dir: str = ""
    output_dir: str = ""
    # Netlist kaynağı (kullanıcı isteği, 2026-12-27): "generate" = kaynak dosyalardan (ODB++, BOM, KiCad, Altium…)
    # üret; "file" = hazır netlist.json seç.
    netlist_source: str = "generate"
    last_source_paths: list[str] = field(default_factory=list)

    def model(self, model_id: str) -> ModelConfig:
        for m in self.models:
            if m.model_id == model_id:
                return m
        raise KeyError(model_id)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "AppConfig":
        cfg = cls()
        models_by_id = {m.get("model_id"): m for m in data.get("models", []) if isinstance(m, dict)}
        cfg.models = [
            _dataclass_from(ModelConfig, models_by_id.get(mid, {}), ModelConfig(model_id=mid, display_name=mid))
            for mid in MODEL_IDS
        ]
        for m in cfg.models:
            if m.timeout_s == _LEGACY_TIMEOUT_S:      # eski varsayılan, kullanıcı değiştirmemiş
                m.timeout_s = ModelConfig.timeout_s
        cfg.thresholds = _dataclass_from(Thresholds, data.get("thresholds", {}), Thresholds())
        if (data.get("thresholds") or {}).get("block_max_ics") == _LEGACY_BLOCK_MAX_ICS:
            cfg.thresholds.block_max_ics = 0          # eski varsayılan 6: kullanıcı isteğiyle sınır kaldırıldı
        cfg.weights = _dataclass_from(ScoreWeights, data.get("weights", {}), ScoreWeights())
        cfg.patterns = _dataclass_from(Patterns, data.get("patterns", {}), Patterns())
        _upgrade_default_patterns(cfg.patterns)
        cfg.design_review = _dataclass_from(DesignReviewSettings, data.get("design_review", {}), DesignReviewSettings())
        fresh_review = DesignReviewSettings()
        if cfg.design_review.refdes_prefixes == _LEGACY_REVIEW_PREFIXES:     # eski varsayılan: TR eklenir
            cfg.design_review.refdes_prefixes = fresh_review.refdes_prefixes
        if cfg.design_review.critical_signals == _LEGACY_CRITICAL_SIGNALS:   # eski varsayılan: RS-232/UART eklenir
            cfg.design_review.critical_signals = fresh_review.critical_signals
        _drop_tp_part_number(cfg.design_review)
        _upgrade_criticality(cfg.design_review)
        for name in ("last_netlist_path", "last_datasheet_dir", "output_dir"):
            if isinstance(data.get(name), str):
                setattr(cfg, name, data[name])
        if data.get("netlist_source") in ("generate", "file"):
            cfg.netlist_source = data["netlist_source"]
        elif data.get("last_netlist_path"):
            cfg.netlist_source = "file"          # eski ayar: hazır netlist seçilmişti, öyle kalsın
        if isinstance(data.get("last_source_paths"), list):
            cfg.last_source_paths = [str(x) for x in data["last_source_paths"] if isinstance(x, str)]
        return cfg


_LEGACY_TIMEOUT_S = 120.0
_LEGACY_BLOCK_MAX_ICS = 6
_LEGACY_REVIEW_PREFIXES = ["R", "C", "L", "U", "J", "TP", "T", "D", "Q", "Y", "F", "FB", "TVS", "K", "SW", "ZD", "REL",
                           "KN", "CN", "P"]
_LEGACY_CRITICAL_SIGNALS = [r"CLK|CLOCK", r"RST|RESET", r"PG|PGOOD|POWER_?GOOD", r"SDA|SCL", r"TX|RX", r"CS",
                            r"MOSI|MISO|SCK", r"CAN", r"422|485"]

# Önceki sürümlerin varsayılan desenleri. Kayıtlı ayardaki liste bunlarla aynıysa kullanıcı
# değiştirmemiş demektir; yeni varsayılan kullanılır (değiştirilmiş listelere dokunulmaz).
_LEGACY_PATTERN_DEFAULTS = {
    "positive_supply": [["VCC", "VDD", "AVDD", "DVDD", "VBAT", "VBUS", "VIN",
                         r"\+?\d+(\.\d+)?V", r"\d+V\d+", r"V\+"]],
    "negative_supply": [[r"-\d+(\.\d+)?V", "VEE", "VNEG", r"V-"]],
    "ground": [["GND", "GROUND", "AGND", "DGND", "PGND", "SGND", "VSS", "AVSS", "CHASSIS", "EARTH", "0V"]],
    "passive_prefixes": [["R", "C", "L", "FB", "D", "TP", "J"]],
    "discrete_prefixes": [["Q", "Y", "F", "K", "LED", "RN", "RA", "SW", "S", "JP", "BT", "MH", "H", "FID", "RV"],
                          ["Q", "Y", "F", "K", "LED", "RN", "RA", "SW", "S", "JP", "BT", "MH", "H", "FID", "FP",
                           "RV"],
                          ["Q", "Y", "F", "RLY", "LED", "RN", "RA", "SW", "S", "JP", "BT", "MH", "H", "FID", "FP",
                           "RV"]],
    "connector_prefixes": [["J", "P", "CN"]],
    "test_point_prefixes": [["TP"]],
}


def _upgrade_default_patterns(patterns: "Patterns") -> None:
    fresh = Patterns()
    for name, olds in _LEGACY_PATTERN_DEFAULTS.items():
        if getattr(patterns, name) in olds:
            setattr(patterns, name, getattr(fresh, name))


_TP_PART_NUMBER_TEXT = (       # eski şablonun TP seri direnç parça numarası (kullanıcı isteğiyle kaldırıldı, 2026-12-10)
    ("ve parça numarasını (tp_series_part_number) ", ""), (" ya da farklı parça numarası", ""),
    (" (10023677-457)", ""), ("(10023677-457) ", ""), ("10023677-457", ""),
)


def _upgrade_criticality(review: "DesignReviewSettings") -> None:
    """Kayıtlı soru listesindeki eski "Kritik" düzeyi "Yüksek" olur (düzeyler 2026-12-14'ten beri Yüksek / Orta /
    Düşük)."""
    from .question_sheet import format_criticality, parse_criticality
    for row in review.question_list:
        raw = str(row.get("criticality") or "")
        if "kritik" in raw.lower().replace("İ", "i"):
            kind, level, _ok = parse_criticality(raw)
            row["criticality"] = format_criticality(kind, level)


def _drop_tp_part_number(review: "DesignReviewSettings") -> None:
    """Kayıtlı soru listesinden eski şablonun TP seri direnç parça numarası çıkarılır (yalnız 10 kΩ sorulur).
    Metni değişen sorunun 'kullanma' işareti korunur."""
    from .question_sheet import question_key
    unchecked = set(review.unchecked_questions)
    for row in review.question_list:
        old_key = question_key(row.get("question", ""))
        for k, v in list(row.items()):
            for a, b in _TP_PART_NUMBER_TEXT:
                v = v.replace(a, b)
            row[k] = " ".join(v.split()) if k == "question" else v
        new_key = question_key(row.get("question", ""))
        if old_key != new_key and old_key in unchecked:
            unchecked.discard(old_key)
            unchecked.add(new_key)
    if unchecked != set(review.unchecked_questions):
        review.unchecked_questions = [k for k in review.unchecked_questions if k in unchecked] + \
            sorted(unchecked - set(review.unchecked_questions))


def _dataclass_from(cls, data: dict, default):
    """Bilinmeyen anahtarları atlayıp tip uyumsuz değerlerde varsayılanı koruyarak doldurur."""
    if not isinstance(data, dict):
        return default
    for f in fields(cls):
        if f.name not in data:
            continue
        value = data[f.name]
        current = getattr(default, f.name)
        if isinstance(current, bool):
            ok = isinstance(value, bool)
        elif isinstance(current, float):
            ok = isinstance(value, (int, float)) and not isinstance(value, bool)
            value = float(value) if ok else value
        elif isinstance(current, int):
            ok = isinstance(value, int) and not isinstance(value, bool)
        elif isinstance(current, list) and f.name == "question_list":
            ok = isinstance(value, list) and all(isinstance(v, dict) and all(isinstance(x, str) for x in v.values())
                                                 for v in value)
        elif isinstance(current, list):
            ok = isinstance(value, list) and all(isinstance(v, str) for v in value)
        else:
            ok = isinstance(value, type(current))
        if ok:
            setattr(default, f.name, value)
    return default


def config_dir() -> Path:
    override = os.environ.get(CONFIG_DIR_ENV)
    if override:
        return Path(override)
    if sys.platform.startswith("win"):
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "pcb_analyzer"


def config_path() -> Path:
    return config_dir() / CONFIG_FILE_NAME


def load_config(path: Path | None = None) -> AppConfig:
    path = path or config_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return AppConfig()
    return AppConfig.from_dict(data if isinstance(data, dict) else {})


def save_config(cfg: AppConfig, path: Path | None = None) -> Path:
    path = path or config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return path


def compile_rail_pattern(fragment: str, suffix: str = "") -> re.Pattern:
    """Ray desenini tam eşleşme için sabitler, büyük/küçük harf duyarsız derler."""
    return re.compile(rf"^(?:{fragment})(?:{suffix})$", re.IGNORECASE)


def validate_patterns(patterns: Patterns) -> list[str]:
    """Geçersiz regex'leri Türkçe hata mesajı olarak döndürür (boş liste = hepsi geçerli)."""
    errors = []
    try:
        re.compile(patterns.rail_suffix)
    except re.error as exc:
        errors.append(f"Sonek deseni geçersiz: {patterns.rail_suffix!r} ({exc})")
        return errors
    groups = {
        "Pozitif besleme": patterns.positive_supply,
        "Negatif besleme": patterns.negative_supply,
        "Ground": patterns.ground,
        "Olası (belirsiz)": patterns.ambiguous,
        "Ray sayılmayacak ad": patterns.signal_exclude,
    }
    for label, items in groups.items():
        for item in items:
            try:
                compile_rail_pattern(item, patterns.rail_suffix)
            except re.error as exc:
                errors.append(f"{label} deseni geçersiz: {item!r} ({exc})")
    return errors
