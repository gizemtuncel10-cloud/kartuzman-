"""Token tahmini ve kalibrasyon (SPEC 6).

Başlangıçta muhafazakâr oran: ~3 karakter = 1 token. API cevabındaki ``usage.prompt_tokens``
geldikçe ``TokenCalibrator`` gerçek oranı öğrenir (yalnızca daha küçük oranı, yani daha
muhafazakâr tahmini hemen kabul eder; büyük oranlara yavaş yaklaşır).
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass

from .config import AppConfig

# Sistem istemi, şema ve talimatlar için her blok bütçesinden ayrılan pay.
PROMPT_RESERVE_TOKENS = 3_000


def to_text(obj) -> str:
    return obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def estimate_tokens(obj, chars_per_token: float) -> int:
    return math.ceil(len(to_text(obj)) / max(chars_per_token, 0.5))


@dataclass
class TokenCalibrator:
    chars_per_token: float
    samples: int = 0
    min_ratio: float = 1.0
    max_ratio: float = 8.0

    def observe(self, chars: int, prompt_tokens: int) -> float:
        """Gönderilen karakter sayısı ve API'nin bildirdiği token sayısı ile oranı günceller."""
        if chars <= 0 or prompt_tokens <= 0:
            return self.chars_per_token
        ratio = min(max(chars / prompt_tokens, self.min_ratio), self.max_ratio)
        self.samples += 1
        if ratio < self.chars_per_token:
            self.chars_per_token = ratio                      # tahmin az kalmasın
        else:
            self.chars_per_token += (ratio - self.chars_per_token) * 0.2
        return self.chars_per_token

    def estimate(self, obj) -> int:
        return estimate_tokens(obj, self.chars_per_token)


def block_budget(config: AppConfig, model_ids: list[str] | None = None) -> tuple[int, str | None]:
    """Blok girdi bütçesi: çalışacak modeller arasındaki en küçük pencere * girdi oranı - istem payı.

    (bütçe, sınırlayan modelin görünen adı) döndürür; etkin model yoksa (0, None).
    """
    models = [m for m in config.models if m.enabled and (model_ids is None or m.model_id in model_ids)]
    if not models:
        return 0, None
    smallest = min(models, key=lambda m: m.context_window * m.input_budget_ratio)
    budget = int(smallest.context_window * smallest.input_budget_ratio) - PROMPT_RESERVE_TOKENS
    return max(budget, 1_000), smallest.display_name
