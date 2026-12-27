"""pcbai — PCB / Şematik Analiz & Offline Asistan Sistemi.

Deterministik çekirdek (parser + graf) + opsiyonel RAG/LLM katmanı.
Tasarım: bağlantı bilgisi her zaman netlist/ODB++'tan (kesin); anlam/açıklama
yerel datasheet + RAG + LLM ile (yardımcı, yoksa sistem yine çalışır).
"""

__version__ = "1.0.0"
