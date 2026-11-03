"""Bir bloğun model cevabının tahmini çıktı boyu (token).

Blok ayırma yalnız girdi bütçesine değil, en küçük modelin çıktı sınırına da bakar: cevabı çıktıya
sığmayacak blok bölünür (kullanıcı bildirimi 2026-11-03: kart iki büyük bloğa ayrılmış, her bloğun
cevabı 8.192 token sınırında kesiliyordu). Ana çağrıda entegre, ayrık parça ve konnektörlerin yorumu
yazılır; pasifler gerekirse ayrı çağrılara gider, bu yüzden tahmine girmez.

Tahmin ``factor`` ile ölçeklenir: üretimde modelin gerçekte yazdığı token sayısı tahminle karşılaştırılır
ve model tahminden uzun yazıyorsa ayarlardaki ``output_token_factor`` büyütülür.
"""
from __future__ import annotations

from .loading import LoadedBoard
from .netlist.classify import CONNECTOR, DISCRETE, IC

TOKENS_PER_COMPONENT = 120          # bir bileşen yorumunun tahmini çıktı boyu
BASE_OUTPUT_TOKENS = 1_500          # blok alanları + test bilgisi
TOKENS_PER_DISCREPANCY = 200
TOKENS_PER_PIN_CHECK = 45           # datasheet'li entegrede pin başına değerlendirme
TOKENS_PER_IC_LIMITS = 250          # çalışma sınırları (giriş/besleme aralıkları)
MAX_PIN_CHECKS = 32                 # büyük entegrelerde değerlendirilen en fazla pin
OUTPUT_SAFETY = 0.7                 # çıktı limitinin bu oranı aşılmasın
MAX_FACTOR = 4.0


def component_output_tokens(board: LoadedBoard, refdes: str) -> int:
    """Datasheet'li entegrede pin değerlendirmesi ve çalışma sınırları da yazılır."""
    if board.category(refdes) != IC or board.datasheet_for(refdes) is None:
        return TOKENS_PER_COMPONENT
    pins = sum(1 for p in board.netlist.components[refdes].pins if p.net)
    return TOKENS_PER_COMPONENT + TOKENS_PER_IC_LIMITS + TOKENS_PER_PIN_CHECK * min(pins, MAX_PIN_CHECKS)


def main_call_refs(board: LoadedBoard, refs) -> list[str]:
    return [r for r in refs if board.category(r) in (IC, DISCRETE, CONNECTOR)]


def main_output_tokens(board: LoadedBoard, refs, n_discrepancies: int = 0, factor: float = 1.0) -> int:
    """Bloğun ana çağrısının (entegre/ayrık/konnektör yorumları, blok alanları, kararlar) tahmini çıktısı."""
    raw = (BASE_OUTPUT_TOKENS + sum(component_output_tokens(board, r) for r in main_call_refs(board, refs))
           + TOKENS_PER_DISCREPANCY * n_discrepancies)
    return int(raw * max(1.0, factor))


def output_budget(config, model_ids=None) -> int:
    """Çalışacak modeller arasındaki en küçük çıktı sınırının güvenli payı (0: etkin model yok)."""
    models = [m for m in config.models if m.enabled and (model_ids is None or m.model_id in model_ids)]
    if not models:
        return 0
    return int(min(m.max_output_tokens for m in models) * OUTPUT_SAFETY)


def clamp_factor(value: float) -> float:
    return round(min(MAX_FACTOR, max(1.0, value)), 2)
