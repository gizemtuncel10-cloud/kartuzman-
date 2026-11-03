"""Çapraz skorlama (SPEC 5 Adım 5).

- 3 model: her hakem diğer iki modelin bloğunu tek çağrıda, kör ve rastgele sırayla puanlar.
- 2 model: iki model birbirini puanlar; her adayın tek hakem skoru olur, "düşük güvenli" işaretlenir.
- Kendi çıktısını kimse puanlamaz. Başarısız blok aday olamaz.
- Nihai blok skoru = oran × hakem ortalaması + (1 − oran) × kod doğrulama skoru.
  Beraberlikte kod skoru, o da eşitse model sırası belirler.
- Aynı adaya iki hakemin ağırlıklı skor farkı eşiği aşarsa blok "tartışmalı".
- Hakem cevapları da üretim gibi diske yazılır ve devam ettirilebilir.
"""
from __future__ import annotations

import hashlib
import json
import random
import statistics
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from jsonschema import Draft7Validator

from ..config import ScoreWeights
from ..llm.client import LLMError
from ..llm.prompts import JUDGE_CRITERIA, judge_messages
from ..payload import dnp_entry
from ..tokens import TokenCalibrator
from .produce import CallFailed, ProductionRun, ask_json
from .validate import code_validation_score

CRITERIA = list(JUDGE_CRITERIA)
LABELS = ["A", "B"]

_SCORE = {"type": "object", "required": ["score", "evidence"],
          "properties": {"score": {"type": "number", "minimum": 0, "maximum": 10},
                         "evidence": {"type": "string", "minLength": 1}}}
JUDGE_SCHEMA = {
    "type": "object", "required": ["evaluations"],
    "properties": {"evaluations": {"type": "array", "minItems": 1, "items": {
        "type": "object", "required": ["candidate", "scores", "comment"],
        "properties": {"candidate": {"type": "string"},
                       "scores": {"type": "object", "required": CRITERIA,
                                  "properties": {k: _SCORE for k in CRITERIA}},
                       "comment": {"type": "string"}}}}},
}
_VALIDATOR = Draft7Validator(JUDGE_SCHEMA)


def check_judge_response(resp: dict, labels: list[str]) -> list[str]:
    errors = [f"schema: {'/'.join(map(str, e.absolute_path)) or '(root)'}: {e.message[:200]}"
              for e in _VALIDATOR.iter_errors(resp)][:20]
    if errors:
        return errors
    got = [e["candidate"] for e in resp["evaluations"]]
    if sorted(got) != sorted(labels):
        errors.append(f"evaluations must cover exactly candidates {labels}, got {got}")
    return errors


def weighted(scores: dict[str, float], weights: ScoreWeights) -> float:
    w = {k: getattr(weights, k) for k in CRITERIA}
    total = sum(w.values()) or 1.0
    return sum(scores[k] * w[k] for k in CRITERIA) / total


@dataclass
class JudgeRound:
    block_id: str
    judge: str
    candidate: str
    label: str
    scores: dict[str, float]
    evidence: dict[str, str]
    weighted: float
    comment: str
    low_confidence: bool
    weighted_raw: float | None = None   # hakem sapması düzeltmesinden önceki ağırlıklı skor

    def to_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class ScoringResult:
    mode: str
    rounds: list[JudgeRound]
    code_scores: dict[str, dict[str, dict]]          # blok -> model -> CodeScore.to_dict()
    block_results: list[dict]
    model_averages: dict[str, float]
    overall_winner: str | None
    merged_vs_best_single: dict
    failed_judgements: list[dict] = field(default_factory=list)
    bias_correction: dict = field(default_factory=dict)

    def winner_of(self, block_id: str) -> str | None:
        return next((b["winner"] for b in self.block_results if b["block_id"] == block_id), None)


class ScoringRun:
    def __init__(self, production: ProductionRun, results: dict[str, dict]) -> None:
        self.p = production
        self.results = results
        cfg = production.config
        self.weights = cfg.weights
        self.ratio = cfg.thresholds.judge_ratio
        self.dispute = cfg.thresholds.dispute_score_diff
        self.model_ids = list(production.model_ids)
        self.mode = f"{len(self.model_ids)}_models"
        judges = [m for m in production.models if m.role_judge]
        self.judges = judges or list(production.models)
        self._lock = threading.Lock()

    def _fit_judge_input(self, block, payload: dict, candidates: dict) -> tuple[dict, dict]:
        """Çok çağrıda üretilen büyük bloklarda hakem girdisi de bütçeye sığdırılır: önce datasheet'ler kısa
        özete iner (uyumsuzluklu parçalarınki tam kalır), yine sığmazsa adayların pin kontrollerinden yalnız
        ``ok`` olmayanlar gösterilir. Bağlantı özeti ve blok alanları hep tamdır."""
        from ..call_plan import payload_with_datasheets
        from ..tokens import estimate_tokens
        budget = self.p.blocks.budget
        cpt = self.p.config.thresholds.chars_per_token
        if not budget or estimate_tokens([payload, candidates], cpt) <= budget:
            return payload, candidates
        discs = [d.refdes for d in self.p.disc_by_block.get(block.block_id, [])]
        payload = payload_with_datasheets(self.p.board, block, payload, discs, budget, cpt)
        if estimate_tokens([payload, candidates], cpt) <= budget:
            return payload, candidates
        slim = {}
        for label, cand in candidates.items():
            if not isinstance(cand, dict):
                slim[label] = cand
                continue
            comps = []
            for c in cand.get("components") or []:
                c = dict(c)
                checks = c.get("pin_checks") or []
                bad = [x for x in checks if isinstance(x, dict) and x.get("status") != "ok"]
                if checks:
                    c["pin_checks"] = bad
                    c["pin_checks_ok_count"] = len(checks) - len(bad)
                comps.append(c)
            slim[label] = {**cand, "components": comps}
        return payload, slim

    def response(self, model_id: str, block_id: str) -> dict | None:
        rec = self.results.get(model_id, {}).get("blocks", {}).get(block_id)
        return rec.get("response") if rec and rec.get("status") == "ok" else None

    def assignments(self) -> list[tuple[str, str, list[str]]]:
        """(hakem, blok, adaylar) listesi."""
        out = []
        for judge in self.judges:
            for block in self.p.blocks.blocks:
                cands = [m for m in self.model_ids if m != judge.model_id and self.response(m, block.block_id)]
                if cands:
                    out.append((judge.model_id, block.block_id, cands))
        return out

    def _order(self, judge: str, block_id: str, cands: list[str]) -> list[str]:
        seed = int(hashlib.sha256(f"{self.p.store.key}|{judge}|{block_id}".encode()).hexdigest()[:8], 16)
        order = list(cands)
        random.Random(seed).shuffle(order)
        return order

    def run(self, on_event=None, token=None) -> ScoringResult:
        emit = on_event or (lambda e: None)
        plan = self.assignments()
        per_judge: dict[str, list] = {}
        for item in plan:
            per_judge.setdefault(item[0], []).append(item)
        rounds: list[JudgeRound] = []
        failed: list[dict] = []
        with ThreadPoolExecutor(max_workers=max(1, len(per_judge))) as pool:
            futures = [pool.submit(self._run_judge, j, items, emit, token) for j, items in per_judge.items()]
            for fut in futures:
                r, f = fut.result()
                rounds.extend(r)
                failed.extend(f)
        return self.compute(rounds, failed)

    def _run_judge(self, judge_id: str, items, emit, token):
        model = self.p.config.model(judge_id)
        client = self.p.client_factory(model)
        calibrator = TokenCalibrator(self.p.config.thresholds.chars_per_token)
        stats = self.p.stats.get(judge_id)
        rounds, failed = [], []

        def on_call(info):
            if stats is not None:
                with self._lock:
                    stats.calls += 1
                    stats.prompt_tokens += info["prompt_tokens"] or 0
                    stats.completion_tokens += info["completion_tokens"] or 0
                    stats.estimated_prompt_tokens += info["estimated"]
                emit({"type": "usage", "model": judge_id, "stats": stats})

        for i, (judge, block_id, cands) in enumerate(items):
            if token is not None and token.cancelled:
                break
            order = self._order(judge, block_id, cands)
            labels = LABELS[:len(order)]
            label_of = dict(zip(order, labels))
            name = f"_judge_{block_id}"
            candidates = {label_of[m]: self.response(m, block_id) for m in order}
            # Adayların içeriği değiştiyse (ör. başarısız blok yeniden üretildi) eski puan kullanılmaz.
            digest = hashlib.sha256(json.dumps(candidates, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            saved = self.p.store.load(judge_id, name)
            if saved and saved.get("status") == "ok" and saved.get("candidates_hash") == digest:
                resp = saved["response"]
                status = "cached"
            else:
                block = next(b for b in self.p.blocks.blocks if b.block_id == block_id)
                payload = self.p.block_input(block)
                dnp = [dnp_entry(self.p.board, r) for r in self.p.dnp_by_block.get(block_id, [])]
                payload, shown = self._fit_judge_input(block, payload, candidates)
                messages = judge_messages(payload, self.p.rails, dnp, shown)
                record = {"status": "ok", "order": order, "labels": label_of, "candidates_hash": digest,
                          "response": None, "error": None, "raw": []}
                try:
                    resp, rec = ask_json(client, messages, lambda o: check_judge_response(o, labels),
                                         self.p.config.thresholds.max_correction_rounds, calibrator, None,
                                         on_call, token)
                    record.update(response=resp, raw=rec["raw"])
                    status = "ok"
                except (CallFailed, LLMError) as exc:
                    record.update(status="failed", error=str(exc),
                                  raw=getattr(exc, "record", {}).get("raw", []))
                    resp, status = None, "failed"
                self.p.store.save(judge_id, name, record)
            if resp is None:
                failed.append({"judge": judge_id, "block_id": block_id, "candidates": order})
                emit({"type": "judge", "model": judge_id, "block": block_id, "done": i + 1, "total": len(items),
                      "status": "failed", "message": f"hakem {block_id}: BAŞARISIZ"})
                continue
            low = len(self.model_ids) == 2
            for ev in resp["evaluations"]:
                cand = order[labels.index(ev["candidate"])]
                scores = {k: float(ev["scores"][k]["score"]) for k in CRITERIA}
                rounds.append(JudgeRound(block_id, judge_id, cand, ev["candidate"], scores,
                                         {k: ev["scores"][k]["evidence"] for k in CRITERIA},
                                         weighted(scores, self.weights), ev.get("comment", ""), low))
            emit({"type": "judge", "model": judge_id, "block": block_id, "done": i + 1, "total": len(items),
                  "status": status, "message": f"hakem {block_id}: " +
                  ", ".join(f"{m}={next(r.weighted for r in rounds if r.block_id == block_id and r.candidate == m and r.judge == judge_id):.1f}"
                            for m in order)})
        return rounds, failed

    def correct_bias(self, rounds: list[JudgeRound]) -> dict:
        """Her hakemin ortalamasını tüm hakemlerin ortalamasına kaydırır.

        Sert bir hakem rakiplerini toplu olarak düşürüp kendi modelini kazandıramasın diye.
        Hakemin kendi içindeki sıralaması değişmez. 2 model modunda uygulanmaz: orada her hakem tek
        bir rakibi puanlar ve düzeltme modeller arasındaki farkı tamamen silerdi.
        """
        t = self.p.config.thresholds
        for r in rounds:
            if r.weighted_raw is None:
                r.weighted_raw = r.weighted
            r.weighted = r.weighted_raw
        info = {"applied": False, "reason": None, "judge_means": {}, "global_mean": None, "shift": {}}
        if not t.judge_bias_correction:
            info["reason"] = "ayarlarda kapalı"
        elif len(self.model_ids) != 3:
            info["reason"] = "2 model modunda uygulanmaz"
        elif len(self.p.blocks.blocks) < t.bias_min_blocks:
            info["reason"] = f"blok sayısı {len(self.p.blocks.blocks)} < {t.bias_min_blocks}"
        elif not rounds:
            info["reason"] = "hakem puanı yok"
        if info["reason"]:
            return info
        by_judge: dict[str, list[float]] = {}
        for r in rounds:
            by_judge.setdefault(r.judge, []).append(r.weighted_raw)
        means = {j: statistics.mean(v) for j, v in by_judge.items()}
        overall = statistics.mean(r.weighted_raw for r in rounds)
        for r in rounds:
            r.weighted = min(10.0, max(0.0, r.weighted_raw - (means[r.judge] - overall)))
        info.update(applied=True, judge_means={j: round(v, 2) for j, v in means.items()},
                    global_mean=round(overall, 2), shift={j: round(overall - v, 2) for j, v in means.items()})
        return info

    def compute(self, rounds: list[JudgeRound], failed: list[dict]) -> ScoringResult:
        bias = self.correct_bias(rounds)
        code_scores: dict[str, dict[str, dict]] = {}
        block_results = []
        finals: dict[str, list[float]] = {m: [] for m in self.model_ids}
        for idx, block in enumerate(self.p.blocks.blocks):
            disc_ids = [d.id for d in self.p.disc_by_block.get(block.block_id, [])]
            code_scores[block.block_id] = {}
            cands = {}
            for m in self.model_ids:
                resp = self.response(m, block.block_id)
                cs = code_validation_score(self.p.board, block, disc_ids, resp)
                code_scores[block.block_id][m] = cs.to_dict()
                if resp is None:
                    finals[m].append(0.0)
                    cands[m] = {"status": "failed", "judge_scores": {}, "judge_avg": None,
                                "code_score": 0.0, "final": None}
                    continue
                js = {r.judge: r.weighted for r in rounds if r.block_id == block.block_id and r.candidate == m}
                judge_avg = statistics.mean(js.values()) if js else None
                final = (self.ratio * judge_avg + (1 - self.ratio) * cs.score) if judge_avg is not None else cs.score
                finals[m].append(final)
                cands[m] = {"status": "ok", "judge_scores": {j: round(v, 2) for j, v in js.items()},
                            "judge_avg": round(judge_avg, 2) if judge_avg is not None else None,
                            "code_score": round(cs.score, 2), "final": round(final, 2),
                            "low_confidence": len(js) < 2}
            ok = [m for m in self.model_ids if cands[m]["status"] == "ok"]
            winner = max(ok, key=lambda m: (cands[m]["final"], cands[m]["code_score"], -self.model_ids.index(m))) \
                if ok else None
            disputed, spreads = False, {}
            for m in ok:
                vals = list(cands[m]["judge_scores"].values())
                if len(vals) >= 2:
                    spreads[m] = round(max(vals) - min(vals), 2)
                    disputed = disputed or spreads[m] > self.dispute
            tie = winner is not None and sum(1 for m in ok if cands[m]["final"] == cands[winner]["final"]) > 1
            block_results.append({
                "block_id": block.block_id, "winner": winner,
                "avg_score": cands[winner]["final"] if winner else None,
                "disputed": disputed, "judge_spread": spreads, "tie_broken_by_code": tie,
                "low_confidence": len(self.model_ids) == 2 or (winner is not None and cands[winner]["low_confidence"]),
                "candidates": cands,
            })
        averages = {m: round(statistics.mean(v), 2) if v else 0.0 for m, v in finals.items()}
        overall = max(self.model_ids, key=lambda m: (averages[m], -self.model_ids.index(m))) if self.model_ids else None
        winners = [b["avg_score"] for b in block_results if b["avg_score"] is not None]
        merged = round(statistics.mean(winners), 2) if winners else 0.0
        return ScoringResult(
            mode=self.mode, rounds=rounds, code_scores=code_scores, block_results=block_results,
            model_averages=averages, overall_winner=overall,
            merged_vs_best_single={"merged_score": merged, "best_single_model": overall,
                                   "best_single_score": averages.get(overall, 0.0),
                                   "difference": round(merged - averages.get(overall, 0.0), 2)},
            failed_judgements=failed,
            bias_correction=bias,
        )
