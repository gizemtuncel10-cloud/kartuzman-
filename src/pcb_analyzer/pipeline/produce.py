"""Üretim aşaması (SPEC 5 Adım 4, 9.5).

- Her model × her blok için aynı girdiyle bir çağrı. Modeller paralel, bir modelin blokları sırayla.
- Çıktı kesilirse devam turu (en fazla 2), şema/kod hatasında düzeltme turu (ayar: en fazla N).
- Bloğun çıktısı tek seferde sığmayacaksa pasif parçaların rolleri ayrı gruplar hâlinde istenir.
- Tüm denemeler tükenirse blok o model için "failed" işaretlenir, model diğer bloklarla devam eder.
- Her başarılı cevap hemen diske yazılır; aynı girdiyle tekrar başlatınca yalnız eksikler çalışır.
- Bloklar bitince her model kendi blok özetlerinden kart özeti yazar.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator

from ..blocks import BlockResult
from ..config import AppConfig, ModelConfig
from ..discrepancy import Discrepancy
from ..llm.client import JSONParseError, LLMError, looks_unfinished, parse_json_response
from ..llm.prompts import (
    PROMPT_VERSION, block_messages, component_batch_messages, continuation_message, correction_message,
    summary_messages,
)
from ..loading import LoadedBoard
from ..netlist.classify import CONNECTOR, DISCRETE, IC, PASSIVE, TEST_POINT
from ..payload import TRIM_LEVELS, assign_dnp, block_payload, dnp_entry, trim_payload
from ..output_estimate import (
    OUTPUT_SAFETY, TOKENS_PER_COMPONENT, clamp_factor, main_output_tokens,
)
from ..tokens import TokenCalibrator, estimate_tokens
from .block_schema import (
    SUMMARY_SCHEMA, BlockContext, check_block_response, check_summary, normalize_summary, repair_summary, check_component_batch, repair_block_response,
    repair_component_batch, schema_errors,
)

MAX_CONTINUATIONS = 2

Event = Callable[[dict], None]


BLOCKS_DIR = "bloklar"          # analizde kullanılan bloklar (blok başına okunur Markdown)

# (ad, çıktı bütçesi oranı, her parça ayrı çağrıda mı)
BLOCK_STRATEGIES = [("normal", 1.0, False), ("küçük parçalar", 0.5, False), ("parça parça", 0.25, True)]


class _Either:
    """İptal veya "bitenlerle bitir" isteklerinden biri gelince durur."""

    def __init__(self, *tokens) -> None:
        self.tokens = [t for t in tokens if t is not None]

    @property
    def cancelled(self) -> bool:
        return any(t.cancelled for t in self.tokens)


class CallFailed(RuntimeError):
    def __init__(self, message: str, record: dict) -> None:
        super().__init__(message)
        self.record = record


@dataclass
class ModelStats:
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    estimated_prompt_tokens: int = 0
    blocks_done: int = 0
    blocks_failed: int = 0


# --- kalıcı kayıt ---------------------------------------------------------------------------

def run_fingerprint(board: LoadedBoard, rails: list[dict], blocks: BlockResult,
                    discrepancies: list[Discrepancy], models: list[ModelConfig]) -> str:
    """Tüm çalışmanın özeti (yalnız bilgi amaçlı ve skor loguna yazılır). Kayıtların yeniden kullanımı buna
    bağlı değildir: her model×blok kaydı kendi girdi anahtarıyla doğrulanır (``ProductionRun.block_key``)."""
    data = {
        "prompt": PROMPT_VERSION,
        "netlist": board.netlist.sha256,
        "types": {r: (c.type, c.type_source, c.category_user) for r, c in board.netlist.components.items()},
        "rails": rails,
        "blocks": [[b.block_id, b.components] for b in blocks.blocks],
        "discrepancies": [[d.id, d.refdes, d.kind, d.pins] for d in discrepancies],
        "models": {m.model_id: [m.api_url, m.model_name] for m in models},
    }
    return _digest(data)


def _digest(data) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:16]


# Blok girdisinin parçaları (kayıt neden kullanılamadı açıklaması için).
INPUT_PART_LABELS = {
    "prompt": "istem sürümü", "model": "model adresi/adı", "components": "bloğun parçaları veya türleri",
    "rails": "onaylı raylar", "datasheets": "datasheet'ler", "discrepancies": "uyumsuzluklar",
    "interfaces": "blok arayüzü", "dnp": "DNP parçaları", "analysis": "kod çözümlemesi (DC, devre)",
    "other": "blok bilgisi",
}


def changed_parts(old: dict | None, new: dict) -> list[str]:
    """İki girdi parça özetinin farkı, Türkçe etiketlerle."""
    if not old:
        return ["önceki sürümün kaydı (girdi bilgisi yok)"]
    return [INPUT_PART_LABELS.get(k, k) for k in new if old.get(k) != new[k]] or ["blok girdisi"]


class RunStore:
    """Çıktı klasöründe ``.pcb_run/<netlist özeti>/<model>/<blok>.json``: model×blok cevapları (ham metin dahil).

    Klasör yalnız netlist dosyasına bağlıdır. Her kayıt ``input_key`` (o bloğun modele giden girdisinin
    özeti) taşır; kayıt yalnız anahtar aynıysa kullanılır. Böylece bir rayın gerilimi, bir parçanın türü
    veya bir blok düzenlemesi yalnız etkilediği blokları yeniden çalıştırır; tamamlanan diğerleri korunur.
    """

    def __init__(self, out_dir: Path, key: str) -> None:
        self.base = Path(out_dir) / ".pcb_run"
        self.root = self.base / key
        self.key = key
        self.fingerprint = key

    def _path(self, model_id: str, name: str) -> Path:
        return self.root / model_id / f"{name}.json"

    def load(self, model_id: str, name: str) -> dict | None:
        try:
            return json.loads(self._path(model_id, name).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def save(self, model_id: str, name: str, record: dict) -> None:
        path = self._path(model_id, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)

    def by_input_key(self, model_id: str) -> dict[str, dict]:
        """Modelin başarılı blok kayıtları, girdi anahtarına göre (blok numarası değişse de bulunur)."""
        out = {}
        folder = self.root / model_id
        for path in sorted(folder.glob("*.json")) if folder.exists() else []:
            if path.name.startswith("_"):
                continue
            try:
                rec = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if rec.get("status") == "ok" and rec.get("input_key"):
                out.setdefault(rec["input_key"], rec)
        return out

    def has_any(self) -> bool:
        return self.root.exists() and any(self.root.rglob("*.json"))

    def stale_runs(self) -> list[Path]:
        """Başka netlist'lere veya önceki sürümün (girdi anahtarsız) kayıtlarına ait klasörler."""
        return [p for p in self.base.iterdir() if p.is_dir() and p.name != self.key] if self.base.exists() else []

    def clear(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


# --- tek çağrı: devam + düzeltme turları -------------------------------------------------------

def ask_json(client, messages: list[dict], check: Callable[[dict], list[str]], max_corrections: int,
             calibrator: TokenCalibrator | None = None, max_tokens: int | None = None,
             on_call: Callable[[dict], None] | None = None, token=None,
             repair: Callable[[dict], tuple[dict, list[str]]] | None = None,
             fallbacks: Callable[[], Iterator[tuple[list[dict], str]]] | None = None) -> tuple[dict, dict]:
    """Geçerli JSON gelene kadar devam/düzeltme turları yapar. (nesne, kayıt) döndürür.

    ``repair`` verilirse ve turlar bittiğinde ayrıştırılabilmiş bir cevap varsa, blok düşürülmez:
    geçersiz kısımlar atılarak kabul edilir ve ``record["repaired"]`` notları yazılır.

    Bağlam penceresi aşılırsa (kullanıcı bildirimi, 2026-12-31): düzeltme/devam turlarında eski cevaplar
    istekten çıkarılır; ilk istek sığmıyorsa ``fallbacks`` ile verilen kısaltılmış istekler (istek, not) sırayla
    denenir. Bunlar yalnız sunucu isteği reddedince devreye girer; sığan istekler değişmez."""
    record = {"attempts": 0, "continuations": 0, "corrections": 0, "raw": [], "errors": [],
              "prompt_tokens": 0, "completion_tokens": 0}
    base = list(messages)
    convo = list(messages)
    last_obj, last_errors, last_text = None, [], ""

    def shorter(cont_text: str | None):
        """Aynı turun daha kısa istekleri (istek, bu tur devam turu mu)."""
        if cont_text is not None:
            yield base + [{"role": "assistant", "content": cont_text}, continuation_message()]
        elif last_errors:
            yield base + [{"role": "assistant", "content": last_text}, correction_message(last_errors)]
            yield base + [correction_message(last_errors)]

    for _round in range(max_corrections + 1):
        if token is not None and token.cancelled:
            raise CallFailed("İptal edildi.", record)
        text = ""
        overflowed = False
        call_convo = list(convo)
        for cont in range(MAX_CONTINUATIONS + 1):
            previous = result if cont else None
            try:
                result = client.chat(call_convo, json_mode=True, max_tokens=max_tokens)
            except LLMError as exc:
                if not exc.overflow:
                    raise
                record["overflows"] = record.get("overflows", 0) + 1
                result = None
                for variant in shorter(text if cont else None):
                    if len(variant) >= len(call_convo):
                        continue                  # aynı istek: yeniden sorulmaz
                    result = _chat_or_overflow(client, variant, max_tokens)
                    if result is not None:
                        call_convo = variant
                        if not cont:
                            convo = variant
                        break
                if result is None and not cont and not last_errors and fallbacks is not None:
                    for variant, note in fallbacks():
                        result = _chat_or_overflow(client, variant, max_tokens)
                        if result is not None:
                            base, convo, call_convo = list(variant), list(variant), list(variant)
                            record["input_trimmed"] = note
                            break
                if result is None:
                    if cont:
                        result = previous
                        break                     # yarım metin ayrıştırıcıda son tam öğeye kadar kapatılır
                    if last_errors and repair is not None and last_obj is not None:
                        overflowed = True
                        break
                    exc.record = record           # önceki turların cevapları ve sayaçları kaybolmasın
                    raise
            record["attempts"] += 1
            record["prompt_tokens"] += result.prompt_tokens or 0
            record["completion_tokens"] += result.completion_tokens or 0
            if calibrator is not None and result.prompt_tokens:
                calibrator.observe(result.request_chars, result.prompt_tokens)
            if on_call:
                on_call({"prompt_tokens": result.prompt_tokens, "completion_tokens": result.completion_tokens,
                         "estimated": estimate_tokens(call_convo, calibrator.chars_per_token if calibrator else 3.0)})
            text = _join_continuation(text, result.content) if cont else result.content
            record["raw"].append(result.content)
            trimmed = _trim_repetition(text)
            if trimmed is not None:
                # Model kendini tekrar ediyor (aynı parçayı yazıp bitirmiyor): devam istenmez, tekrar atılır,
                # kalan metin ayrıştırıcıda son tam öğeye kadar kapatılır.
                text = trimmed
                record["loop_trimmed"] = record.get("loop_trimmed", 0) + 1
                break
            if not (result.truncated or _cut_at_limit(client, result, text, max_tokens)):
                break
            record["continuations"] += 1
            call_convo = call_convo + [{"role": "assistant", "content": text}, continuation_message()]
        if overflowed:
            break                                 # düzeltme sorulamıyor: eldeki son cevap onarılır
        try:
            obj = parse_json_response(text)
            last_obj = obj
            errors = check(obj)
        except JSONParseError as exc:
            obj, errors = None, [f"invalid JSON: {exc}"]
            if not text.strip():
                from ..llm.client import empty_answer_note
                errors = [f"invalid JSON: {exc} {empty_answer_note(result)}"]
        except Exception as exc:  # noqa: BLE001 - beklenmedik yapı (ör. liste yerine metin) düzeltme turuna gider
            errors = [f"unexpected structure: {exc.__class__.__name__}: {exc}"]
        if not errors:
            return obj, record
        record["errors"].append(errors)
        record["corrections"] += 1
        last_errors, last_text = errors, text
        convo = convo + [{"role": "assistant", "content": text}, correction_message(errors)]
    if repair is not None and last_obj is not None:
        fixed, notes = repair(last_obj)
        record["repaired"] = notes + [f"son kod kontrolü: {e}" for e in record["errors"][-1][:5]]
        return fixed, record
    raise CallFailed(f"{max_corrections} düzeltme turundan sonra geçerli cevap alınamadı: {record['errors'][-1][0]}",
                     record)


def _chat_or_overflow(client, messages, max_tokens):
    try:
        return client.chat(messages, json_mode=True, max_tokens=max_tokens)
    except LLMError as exc:
        if exc.overflow:
            return None
        raise


_LOOP_WINDOW = 300        # bu uzunluktaki son parça metinde …
_LOOP_REPEATS = 3         # … en az bu kadar geçiyorsa model döngüye girmiş sayılır


def _trim_repetition(text: str) -> str | None:
    """Model aynı metni tekrar tekrar yazıyorsa (kullanıcı bildirimi 2026-11-03: 4.178 token'lık bir bloğun
    cevabı 3 × 8.192 token'ı doldurup bitmedi) ilk tekrarın başına kadar kırpılmış metni, yoksa None döndürür.
    Gerçek bir cevapta aynı 300 karakter üç kez geçmez (pin numaraları, refdes'ler farklıdır)."""
    if len(text) < _LOOP_WINDOW * _LOOP_REPEATS * 2:
        return None
    tail = text[-_LOOP_WINDOW:]
    if text.count(tail) < _LOOP_REPEATS:
        return None
    first = text.find(tail)
    second = text.find(tail, first + 1)
    # Tekrar eden döngünün periyodu: ilk iki geçiş arası. Döngünün ilk turu korunur, sonrası atılır.
    period = second - first
    start = first
    while start - period >= 0 and text[start - period:start] == text[start:start + period]:
        start -= period
    return text[:start + period]


def _cut_at_limit(client, result, text: str, max_tokens: int | None) -> bool:
    """Sunucu ``finish_reason: "length"`` bildirmese de çıktı sınırında kesildi mi? JSON ortada bitiyor ve
    üretilen token sayısı sınıra yakın (bilinmiyorsa yalnız JSON'un yarım kalmasına bakılır).
    Kullanıcı bildirimi 2026-11-03: bloklar ~24.000 karakterde "Expecting ',' delimiter" ile düşüyordu."""
    if not looks_unfinished(text):
        return False
    limit = max_tokens or getattr(getattr(client, "model", None), "max_output_tokens", None)
    used = getattr(result, "completion_tokens", None)
    # Sunucunun gerçek sınırı ayardakinden düşük olabilir: uzun bir cevabın JSON ortasında bitmesi de kesilmedir.
    return used is None or not limit or used >= 0.9 * limit or len(result.content or "") >= 4000


def _join_continuation(text: str, part: str) -> str:
    """Devam turundaki parçayı ekler: kod çitini ve önceki metnin tekrarlanan sonunu atar."""
    part = re.sub(r"^\s*```(?:json)?\s*", "", part)
    for k in range(min(len(text), len(part), 400), 15, -1):
        if text.endswith(part[:k]):
            return text + part[k:]
    return text + part


# --- çalışma -----------------------------------------------------------------------------------

@dataclass
class ProductionRun:
    board: LoadedBoard
    rails: list[dict]
    blocks: BlockResult
    discrepancies: list[Discrepancy]
    config: AppConfig
    model_ids: list[str]
    out_dir: Path
    client_factory: Callable[[ModelConfig], object]
    stats: dict[str, ModelStats] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        if not 1 <= len(self.model_ids) <= 3:
            raise ValueError("1, 2 veya 3 model seçilmeli.")
        self.models = [self.config.model(m) for m in self.model_ids]
        self.rail_nets = {r["net"] for r in self.rails}
        self.fingerprint = run_fingerprint(self.board, self.rails, self.blocks, self.discrepancies, self.models)
        self.store = RunStore(Path(self.out_dir), self.board.netlist.sha256.removeprefix("sha256:")[:16])
        self.dnp_by_block = assign_dnp(self.board, self.blocks.blocks, self.rail_nets)
        self.disc_by_block: dict[str, list[Discrepancy]] = {}
        for d in self.discrepancies:
            if d.block_id:
                self.disc_by_block.setdefault(d.block_id, []).append(d)
        self.stats = {m: ModelStats() for m in self.model_ids}
        # Başarısız blokta cevabı alınmış parçalar: sonraki plan ve turlarda yeniden sorulmaz.
        self._answered: dict[tuple[str, str], dict[str, dict]] = {}
        self.output_ratios: list[float] = []     # gerçek çıktı / tahmin (ana çağrılar)
        nl = self.board.netlist
        self._board_refdes = set(nl.components)
        self._board_nets = set(nl.nets)

    # Bir bloğun girdisi: üç model için birebir aynı.
    def block_input(self, block) -> dict:
        discs = [d.to_dict() for d in self.disc_by_block.get(block.block_id, [])]
        return block_payload(self.board, block, {r["net"]: r for r in self.rails}, discs)

    def block_input_parts(self, model: ModelConfig, block) -> dict[str, str]:
        """Modele giden blok girdisinin parça parça özeti. Hepsi aynıysa kayıtlı cevap yeniden kullanılır."""
        payload = dict(self.block_input(block))
        dnp = [dnp_entry(self.board, r) for r in self.dnp_by_block.get(block.block_id, [])]
        parts = {
            "prompt": _digest(PROMPT_VERSION),
            "model": _digest([model.api_url, model.model_name]),
            "components": _digest(payload.pop("components", None)),
            "rails": _digest(self.rails),
            "datasheets": _digest(payload.pop("datasheets", None)),
            "discrepancies": _digest(payload.pop("discrepancies", None)),
            "interfaces": _digest([payload.pop("interfaces", None), payload.pop("interface_pins", None),
                                   payload.pop("connector_links", None), payload.pop("interface_paths", None)]),
            "dnp": _digest(dnp),
            "analysis": _digest([payload.pop("code_analysis", None), payload.pop("dc_voltages", None)]),
        }
        parts["other"] = _digest(payload)        # blok numarası, türü, raylar
        return parts

    def block_key(self, model: ModelConfig, block) -> tuple[str, dict[str, str]]:
        parts = self.block_input_parts(model, block)
        return _digest(parts), parts

    def _observe_output(self, block, required: list[str], rec: dict) -> None:
        """Modelin ana çağrıda gerçekte yazdığı token sayısını tahminle karşılaştırır (düzeltme turu olmadan
        bitenler; devam turları dahil). Oran blok ayırmadaki çıktı tahminini düzeltmekte kullanılır."""
        if rec.get("corrections") or not required:
            return
        used = rec.get("completion_tokens") or sum(len(r or "") for r in rec.get("raw", [])) / max(
            1.0, self.config.thresholds.chars_per_token)
        cat = self.board.category
        passives = [r for r in required if cat(r) == PASSIVE]
        expected = (main_output_tokens(self.board, required, len(self.disc_by_block.get(block.block_id, [])))
                    + TOKENS_PER_COMPONENT * len(passives))
        if used and expected:
            with self._lock:
                self.output_ratios.append(used / expected)

    def calibrated_output_factor(self) -> float | None:
        """Bu çalıştırmada ölçülen çıktı oranı (en uzun yazılan blok esas alınır); ölçüm yoksa None."""
        if not self.output_ratios:
            return None
        return clamp_factor(max(self.output_ratios) * 1.1)

    def plan_components(self, block, max_output_tokens: int,
                        split_all: bool = False) -> tuple[list[str], list[str], list[list[str]]]:
        """(zorunlu, isteğe bağlı, ayrı gruplarda istenecek parçalar). ``split_all``: ana çağrıda hiç parça
        istenmez; her entegre/konnektör kendi çağrısında, pasifler küçük gruplarda (en küçük cevaplar)."""
        cat = self.board.category
        main = [r for r in block.components if cat(r) in (IC, DISCRETE, CONNECTOR)]
        passives = [r for r in block.components if cat(r) == PASSIVE]
        optional = [r for r in block.components if cat(r) == TEST_POINT]
        if split_all:
            size = max(3, int(max_output_tokens * OUTPUT_SAFETY * 0.85 / TOKENS_PER_COMPONENT))
            return [], [], [[r] for r in main] + [passives[i:i + size] for i in range(0, len(passives), size)]
        n_disc = len(self.disc_by_block.get(block.block_id, []))
        budget = int(max_output_tokens * OUTPUT_SAFETY)
        factor = max(1.0, self.config.thresholds.output_token_factor)
        estimate = (main_output_tokens(self.board, main, n_disc, factor)
                    + int(TOKENS_PER_COMPONENT * factor) * len(passives))
        if estimate <= budget:
            return main + passives, optional, []
        size = max(5, int(budget * 0.85 / (TOKENS_PER_COMPONENT * factor)))
        return main, optional, [passives[i:i + size] for i in range(0, len(passives), size)]

    def _pin_checks_possible(self, refdes: str) -> bool:
        """Datasheet'li entegre ve datasheet ile kart en az bir pin numarasında örtüşüyor (yoksa model
        pinleri karşılaştıramaz; pin değerlendirmesi istenmez)."""
        ds = self.board.datasheet_for(refdes)
        if self.board.category(refdes) != IC or ds is None:
            return False
        return bool({p.number for p in ds.pins} & {p.pin for p in self.board.netlist.components[refdes].pins})

    def context(self, block, required: list[str]) -> BlockContext:
        comps = self.board.netlist.components
        return BlockContext(
            block_id=block.block_id,
            components=set(block.components),
            required_components=set(required),
            pins={r: {p.pin for p in comps[r].pins} for r in block.components},
            discrepancies={d.id: d.pins for d in self.disc_by_block.get(block.block_id, [])},
            dnp_refs=set(self.dnp_by_block.get(block.block_id, [])),
            board_refdes=self._board_refdes,
            board_nets=self._board_nets,
            datasheet_ics={r for r in block.components if self._pin_checks_possible(r)},
            pin_near=self._pin_near(block),
        )

    def _pin_near(self, block) -> dict:
        """Pin açıklamalarındaki refdes kontrolü için: bloktaki entegre/ayrık/konnektörlerin ray dışı pinleri."""
        from ..netlist.classify import PASSIVE
        from ..pin_text_check import direct_parts, pin_neighbourhood
        out = {}
        comps = self.board.netlist.components
        for r in block.components:
            if self.board.category(r) == PASSIVE:
                continue
            for p in comps[r].pins:
                near = pin_neighbourhood(self.board, r, p.pin, self.rail_nets)
                if near:
                    out[f"{r}.{p.pin}"] = (near[0], near[1], direct_parts(self.board, near[0], r))
        return out

    def restrict_models(self, model_ids: list[str]) -> None:
        """Bitenlerle bitir: skorlama ve birleştirme yalnız bu modellerle yapılır (kayıt klasörü aynı kalır)."""
        if len(model_ids) < 2:
            raise ValueError("Skorlama için en az 2 model gerekir.")
        self.model_ids = [m for m in self.model_ids if m in model_ids]
        self.models = [m for m in self.models if m.model_id in model_ids]

    def run(self, on_event: Event | None = None, token=None, stop=None) -> dict[str, dict]:
        """``token``: iptal (her şey durur). ``stop``: bitmemiş modelleri durdur, bitenlerle devam edilecek."""
        emit = on_event or (lambda e: None)
        legacy = [p.name for p in self.store.stale_runs() if len(p.name) == 16]
        if legacy and not self.store.has_any():
            emit({"type": "log", "message": "Çıktı klasöründe başka bir netlist'e ya da programın önceki sürümüne ait "
                                            f"kayıtlar var ({', '.join(legacy[:3])}); bu netlist için kullanılmıyor."})
        if self.store.has_any():
            emit({"type": "log", "message": "Kayıtlı ilerleme bulundu: girdisi değişmeyen bloklar kayıttan alınır, "
                                            "yalnız eksik veya girdisi değişen bloklar çalışır."})
        results: dict[str, dict] = {}
        with ThreadPoolExecutor(max_workers=len(self.models)) as pool:
            futures = {m.model_id: pool.submit(self._run_model, m, emit, _Either(token, stop)) for m in self.models}
            for model_id, fut in futures.items():
                results[model_id] = fut.result()
        factor = self.calibrated_output_factor()
        th = self.config.thresholds
        if factor is not None and factor > th.output_token_factor:
            emit({"type": "log", "message": f"Model cevapları tahminden ~{factor:g} kat uzun; sonraki blok ayırmada "
                                            "bloklar buna göre küçültülür (ayar: çıktı tahmin katsayısı)."})
            th.output_token_factor = factor
        return results

    def _run_model(self, model: ModelConfig, emit: Event, token) -> dict:
        client = self.client_factory(model)
        calibrator = TokenCalibrator(self.config.thresholds.chars_per_token)
        stats = self.stats[model.model_id]
        total = len(self.blocks.blocks)
        block_records: dict[str, dict] = {}
        cached = self.store.by_input_key(model.model_id)

        def on_call(info):
            with self._lock:
                stats.calls += 1
                stats.prompt_tokens += info["prompt_tokens"] or 0
                stats.completion_tokens += info["completion_tokens"] or 0
                stats.estimated_prompt_tokens += info["estimated"]
            emit({"type": "usage", "model": model.model_id, "stats": stats})

        for i, block in enumerate(self.blocks.blocks):
            if token is not None and token.cancelled:
                emit({"type": "log", "model": model.model_id, "message": "Durduruldu."})
                break
            key, parts = self.block_key(model, block)
            saved = cached.get(key)
            if saved is not None and saved.get("block_id") == block.block_id:
                block_records[block.block_id] = saved
                stats.blocks_done += 1
                emit({"type": "block", "model": model.model_id, "block": block.block_id, "done": i + 1,
                      "total": total, "status": "cached", "message": f"{block.block_id}: kayıttan alındı"})
                continue
            old = self.store.load(model.model_id, block.block_id)
            if old and old.get("status") == "ok":
                emit({"type": "log", "model": model.model_id,
                      "message": f"{block.block_id}: girdisi değişti ({', '.join(changed_parts(old.get('input_parts'), parts))}), "
                                 "yeniden üretilecek"})
            emit({"type": "log", "model": model.model_id, "message": f"{block.block_id} başladı"})
            record = self._produce_block(client, model, block, calibrator, on_call, token)
            if token is not None and token.cancelled and record["status"] != "ok":
                break
            record.update(input_key=key, input_parts=parts)
            self.store.save(model.model_id, block.block_id, record)
            block_records[block.block_id] = record
            if record["status"] == "ok":
                stats.blocks_done += 1
                msg = f"{block.block_id}: tamam ({record['attempts']} çağrı"
                msg += f", {record['corrections']} düzeltme" if record["corrections"] else ""
                msg += f", {record['continuations']} devam" if record["continuations"] else ""
                msg += (f", {record['loop_trimmed']} kez tekrar eden cevap kırpıldı" if record.get("loop_trimmed")
                        else "")
                msg += ")"
                if record.get("repaired"):
                    msg += f"; geçersiz kısımlar ayıklandı ({len(record['repaired'])} not, ayrıntı belirsizliklerde)"
            else:
                stats.blocks_failed += 1
                msg = f"{block.block_id}: BAŞARISIZ – {record['error']}"
            emit({"type": "block", "model": model.model_id, "block": block.block_id, "done": i + 1,
                  "total": total, "status": record["status"], "message": msg})

        self._retry_failed_blocks(client, model, block_records, calibrator, on_call, token, emit, stats, total)

        summary = None
        if not (token is not None and token.cancelled):
            info = self._summary_info(block_records)
            digest = _digest([info, model.api_url, model.model_name, PROMPT_VERSION])
            summary = self.store.load(model.model_id, "_summary")
            if not summary or summary.get("status") != "ok" or summary.get("input_hash") != digest:
                summary = self._produce_summary(client, info, calibrator, on_call, token)
                summary["input_hash"] = digest
                self.store.save(model.model_id, "_summary", summary)
            emit({"type": "log", "model": model.model_id,
                  "message": "Kart özeti yazıldı" if summary["status"] == "ok" else f"Kart özeti başarısız: {summary['error']}"})
        cancelled = token is not None and token.cancelled
        emit({"type": "model_done", "model": model.model_id, "cancelled": cancelled})
        return {"blocks": block_records, "summary": summary, "complete": not cancelled and
                len(block_records) == total}

    def _retry_failed_blocks(self, client, model, block_records, calibrator, on_call, token, emit, stats, total):
        """Model bütün blokları bitirdikten sonra başarısız kalanları beklemeli turlarla yeniden dener
        (geçici sunucu yoğunluğu, ağ kesintisi). Ayar hatası (yetki/adres) olanlar denenmez."""
        th = self.config.thresholds
        wait = th.failed_block_retry_wait_s
        for pass_no in range(1, th.failed_block_retry_passes + 1):
            failed = [b for b in self.blocks.blocks if block_records.get(b.block_id, {}).get("status") == "failed"
                      and not block_records[b.block_id].get("fatal")]
            if not failed or (token is not None and token.cancelled):
                return
            emit({"type": "log", "model": model.model_id,
                  "message": f"{len(failed)} başarısız blok {wait:g} sn sonra yeniden denenecek "
                             f"(tur {pass_no}/{th.failed_block_retry_passes})"})
            end = time.monotonic() + wait
            while time.monotonic() < end:
                if token is not None and token.cancelled:
                    return
                time.sleep(min(0.5, max(0.0, end - time.monotonic())))
            for block in failed:
                if token is not None and token.cancelled:
                    return
                record = self._produce_block(client, model, block, calibrator, on_call, token)
                if token is not None and token.cancelled and record["status"] != "ok":
                    return
                record["retry_pass"] = pass_no
                key, parts = self.block_key(model, block)
                record.update(input_key=key, input_parts=parts)
                self.store.save(model.model_id, block.block_id, record)
                block_records[block.block_id] = record
                if record["status"] == "ok":
                    stats.blocks_failed -= 1
                    stats.blocks_done += 1
                    msg = f"{block.block_id}: yeniden denemede tamam"
                else:
                    msg = f"{block.block_id}: yeniden denemede de BAŞARISIZ – {record['error']}"
                emit({"type": "block", "model": model.model_id, "block": block.block_id, "done": stats.blocks_done,
                      "total": total, "status": record["status"], "message": msg})
            wait *= 3

    def _produce_block(self, client, model: ModelConfig, block, calibrator, on_call, token) -> dict:
        """Blok başarısız olmasın diye sırayla daha küçük cevaplar isteyen planlar denenir:
        1) normal, 2) yarım çıktı bütçesi (pasifler ayrı gruplarda), 3) parça parça (her entegre ayrı çağrıda).
        Yetki/adres hatası gibi ayar sorunlarında denenmez (her plan aynı hatayı alır)."""
        total = None
        for label, ratio, split in BLOCK_STRATEGIES:
            budget = max(1024, int(model.max_output_tokens * ratio))
            rec = self._produce_block_once(client, model, block, calibrator, on_call, token, budget, split)
            if total is not None:
                for key in ("attempts", "corrections", "continuations", "prompt_tokens", "completion_tokens"):
                    rec[key] += total[key]
                if total.get("loop_trimmed"):
                    rec["loop_trimmed"] = rec.get("loop_trimmed", 0) + total["loop_trimmed"]
                rec["raw"] = total["raw"] + rec["raw"]
                rec["errors"] = total["errors"] + [[f"önceki plan başarısız ({total['error']}); '{label}' denendi"]] \
                    + rec["errors"]
                rec["strategy"] = label
                rec["split_retry"] = True
            total = rec
            if rec["status"] == "ok":
                self._answered.pop((model.model_id, block.block_id), None)
            if rec["status"] == "ok" or rec.get("fatal") or (token is not None and token.cancelled):
                break
        total.pop("timed_out", None)
        return total

    def _produce_block_once(self, client, model: ModelConfig, block, calibrator, on_call, token,
                            output_budget: int, split_all: bool = False) -> dict:
        """Blok tek çağrıya sığarsa tek çağrı; sığmazsa (``call_plan``) önce parça grupları (her grup kendi
        tam datasheet'leriyle, bloğun tüm bağlantısı her çağrıda), sonra pasifler, en son blok alanları."""
        from ..call_plan import base_payload, payload_with_datasheets, plan_block_calls
        payload = self.block_input(block)
        th = self.config.thresholds
        discs = self.disc_by_block.get(block.block_id, [])
        plan = plan_block_calls(self.board, block, payload, self.blocks.budget, output_budget,
                                th.chars_per_token, len(discs), th.output_token_factor, split_all)
        dnp = [dnp_entry(self.board, r) for r in self.dnp_by_block.get(block.block_id, [])]
        max_corr = th.max_correction_rounds
        record = {"status": "ok", "block_id": block.block_id, "attempts": 0, "corrections": 0,
                  "continuations": 0, "raw": [], "errors": [], "prompt_tokens": 0, "completion_tokens": 0,
                  "response": None, "error": None, "finished_at": None,
                  "calls_planned": plan.calls, "plan_reason": plan.reason or None}

        def merge(rec):
            for key in ("attempts", "corrections", "continuations", "prompt_tokens", "completion_tokens"):
                record[key] += rec[key]
            if rec.get("loop_trimmed"):
                record["loop_trimmed"] = record.get("loop_trimmed", 0) + rec["loop_trimmed"]
            record["raw"].extend(rec["raw"])
            record["errors"].extend(rec["errors"])
            if rec.get("repaired"):
                record.setdefault("repaired", []).extend(rec["repaired"])
            if rec.get("input_trimmed") and rec["input_trimmed"] not in record.get("input_trimmed", []):
                record.setdefault("input_trimmed", []).append(rec["input_trimmed"])

        answered = self._answered.setdefault((model.model_id, block.block_id), {})

        def trimmed(call_payload, build):
            """Sunucu ilk isteği bağlam aşımıyla reddederse denenecek kısaltılmış istekler."""
            def variants():
                for level, note in TRIM_LEVELS:
                    small, rails = trim_payload(call_payload, self.rails, level)
                    yield build(small, rails), note
            return variants

        def ask_components(refs, call_payload):
            ready = [answered[r] for r in refs if r in answered]
            refs = [r for r in refs if r not in answered]
            if not refs:
                return ready
            bctx = self.context(block, refs)
            build = lambda p, rails: component_batch_messages(p, rails, refs)      # noqa: E731
            msgs = build(call_payload, self.rails)
            part, rec = ask_json(client, msgs, lambda o, c=bctx: check_component_batch(o, c), max_corr,
                                 calibrator, None, on_call, token,
                                 repair=lambda o, c=bctx: repair_component_batch(o, c),
                                 fallbacks=trimmed(call_payload, build))
            merge(rec)
            answered.update({c["refdes"]: c for c in part["components"] if c.get("refdes")})
            return ready + part["components"]

        try:
            if plan.single:
                required = [r for r in block.components if r not in plan.optional]
                ctx = self.context(block, required)
                build = lambda p, rails: block_messages(p, rails, dnp, required, plan.optional)  # noqa: E731
                messages = build(payload, self.rails)
                response, rec = ask_json(client, messages, lambda o: check_block_response(o, ctx), max_corr,
                                         calibrator, None, on_call, token,
                                         repair=lambda o: repair_block_response(o, ctx),
                                         fallbacks=trimmed(payload, build))
                merge(rec)
                self._observe_output(block, required, rec)
            else:
                components = []
                for refs in plan.groups:
                    call_payload = payload_with_datasheets(self.board, block, payload, refs, self.blocks.budget,
                                                           th.chars_per_token)
                    components.extend(ask_components(refs, call_payload))
                base = base_payload(self.board, block, payload)
                for refs in plan.passive_batches:
                    components.extend(ask_components(refs, base))
                # Blok alanları en son: parça rolleri bağlam olarak verilir; uyumsuzluklu parçaların
                # datasheet'i bütçe izin verdikçe tam gönderilir.
                main_payload = payload_with_datasheets(self.board, block, payload, [d.refdes for d in discs],
                                                       self.blocks.budget, th.chars_per_token)
                notes = [{k: c.get(k) for k in ("refdes", "role", "expected_operation") if c.get(k)}
                         for c in components]
                ctx = self.context(block, [])
                build = lambda p, rails: block_messages(p, rails, dnp, [], [], component_notes=notes)  # noqa: E731
                messages = build(main_payload, self.rails)
                response, rec = ask_json(client, messages, lambda o: check_block_response(o, ctx), max_corr,
                                         calibrator, None, on_call, token,
                                         repair=lambda o: repair_block_response(o, ctx),
                                         fallbacks=trimmed(main_payload, build))
                merge(rec)
                seen = {c["refdes"] for c in components}
                response["components"] = components + [c for c in response.get("components", [])
                                                       if c.get("refdes") not in seen]
            record["response"] = response
        except CallFailed as exc:
            merge(exc.record)
            record.update(status="failed", error=str(exc))
            record["timed_out"] = isinstance(exc.__cause__, LLMError) and exc.__cause__.timeout
        except LLMError as exc:
            if getattr(exc, "record", None):
                merge(exc.record)
            # Kısaltılmış istek de sığmadıysa aynı istek yinelenmez (her plan aynı hatayı alır).
            record.update(status="failed", error=str(exc), timed_out=exc.timeout,
                          fatal=(exc.overflow and not exc.record["attempts"]) or exc.status in (401, 403, 404) or "API URL" in str(exc))
        record["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        return record

    def _summary_info(self, block_records: dict) -> dict:
        blocks = []
        for b in self.blocks.blocks:
            rec = block_records.get(b.block_id)
            resp = rec.get("response") if rec and rec.get("status") == "ok" else None
            entry = {"block_id": b.block_id, "kind": b.kind, "supply_rails": b.supply_rails, "ground": b.ground,
                     "interfaces": b.interfaces, "ics": b.ics, "status": "ok" if resp else "failed"}
            if resp:
                entry.update({k: resp.get(k) for k in ("name", "function", "summary", "signal_flow")})
                entry["discrepancy_decisions"] = [
                    {k: d.get(k) for k in ("id", "model_decision", "severity")} for d in resp["discrepancy_decisions"]]
            blocks.append(entry)
        return {"name": self.board.netlist.board.get("name"), "verified_rails": self.rails, "blocks": blocks}

    def _produce_summary(self, client, info: dict, calibrator, on_call, token) -> dict:
        record = {"status": "ok", "response": None, "error": None, "raw": []}
        try:
            resp, rec = ask_json(client, summary_messages(info), check_summary,
                                 self.config.thresholds.max_correction_rounds, calibrator, None, on_call, token,
                                 repair=repair_summary)
            record.update(response=normalize_summary(resp), raw=rec["raw"])
            if rec.get("repaired"):
                record["repaired"] = rec["repaired"]
        except CallFailed as exc:
            record.update(status="failed", error=str(exc), raw=exc.record["raw"])
        except LLMError as exc:
            record.update(status="failed", error=str(exc))
        return record


def write_outputs(run: ProductionRun, results: dict[str, dict]) -> dict[str, dict]:
    """Her model için ``<çıktı>/<kart>_<model adı>_analiz.json`` yazar; şema hatalarını döndürür."""
    from .assemble import assemble_model_json, validate_board_info
    from ..outnames import analysis_name, loaded_tag, model_label

    from ..blocks_report import write_blocks_markdown
    out = {}
    Path(run.out_dir).mkdir(parents=True, exist_ok=True)
    write_blocks_markdown(Path(run.out_dir) / BLOCKS_DIR, run.board, run.blocks, run.discrepancies, rails=run.rails)
    for model in run.models:
        result = results.get(model.model_id)
        if result is None:
            continue
        doc = assemble_model_json(run.board, run.rails, run.blocks, run.discrepancies,
                                  model.model_id, model.model_name, result,
                                  test_plan=run.config.thresholds.make_test_plan)
        path = Path(run.out_dir) / analysis_name(loaded_tag(run.board), model_label(model, run.models))
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        out[model.model_id] = {"path": path, "schema_errors": validate_board_info(doc),
                               "complete": result.get("complete", False),
                               "blocks_ok": doc["meta"]["blocks_ok"], "blocks_total": doc["meta"]["blocks_total"]}
    return out
