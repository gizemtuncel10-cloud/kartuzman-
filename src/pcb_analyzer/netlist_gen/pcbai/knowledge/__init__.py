"""Offline bilgi katmanı: datasheet kütüphanesi + RAG + yerel LLM.

Tasarım ilkesi: bu katman YARDIMCIDIR. Datasheet yoksa, RAG kapalıysa veya
LLM erişilemiyorsa sistem hata vermez — bağlantı/JSON üretimi tam çalışmaya
devam eder; yalnızca açıklama alanları boş/uyarılı kalır.
"""
