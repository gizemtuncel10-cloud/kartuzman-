"""Modellere giden istemleri (sistem metni + görev şablonu) koddan birebir alıp docs/MODEL_ISTEMLERI.md yazar.

Gerçek kart verisi kullanılmaz: blok/kart alanlarının yerine "<...>" yer tutucuları konur.
Çalıştırma: python tools/dump_prompts.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from pcb_analyzer.block_review import review_messages  # noqa: E402
from pcb_analyzer.component_types import type_inference_prompt  # noqa: E402
from pcb_analyzer.llm import prompts as P  # noqa: E402
from pcb_analyzer.rail_inference import rail_inference_messages  # noqa: E402

BLOCK = "<blok girdisi: block_id, kind, supply_rails, ground, interfaces, components[{refdes, category, type, mpn, value, description, datasheet, pins[[pin, net, ray mı]]}], datasheets[...], code_analysis{...}, dc_voltages[...], discrepancies[...]>"
RAILS = "<kullanıcının onayladığı raylar: verified_rails>"
DNP = "<bloğa verilen dizilmeyen parçalar: dnp_neighbors>"


def section(title: str, purpose: str, messages: list[dict]) -> str:
    out = [f"## {title}", "", purpose, ""]
    for m in messages:
        out.append(f"**{m['role']}**")
        out.append("")
        content = m["content"]
        try:
            content = json.dumps(json.loads(content), ensure_ascii=False, indent=2)
            out += ["```json", content, "```", ""]
        except (ValueError, TypeError):
            out += ["```text", content, "```", ""]
    return "\n".join(out)


def main() -> None:
    parts = [
        "# Model istemleri",
        "",
        f"Bu belge `tools/dump_prompts.py` ile koddan üretildi (istem sürümü `{P.PROMPT_VERSION}`). Talimatlar İngilizce, "
        "modelden istenen bütün değerler Türkçe. `<...>` olan yerlere çalışırken kodun hazırladığı veri girer; "
        "gerçek kart verisi bu belgede yoktur.",
        "",
        section("1. Blok analizi (üretici, her blok için)",
                "Her model, her blok için aynı girdiyi alır. Cevap kodla kontrol edilir; hatalıysa düzeltme turu "
                "(aşağıda 7), kesilirse devam turu (8) gönderilir.",
                P.block_messages(BLOCK, RAILS, DNP, ["<zorunlu parçalar: entegre, ayrık, konnektör>"],
                                 ["<isteğe bağlı parçalar: test noktaları>"])),
        section("2. Parça grubu (blok büyükse pasifler / parça parça planda her entegre ayrı)",
                "Aynı blok girdisiyle yalnız listelenen parçaların yorumu istenir.",
                P.component_batch_messages(BLOCK, RAILS, ["<bu çağrıda istenen parçalar>"])),
        section("3. Kart özeti (her model kendi bloklarından; birleştirmeden sonra seçilen yazar birleştirilmiş bloklardan)",
                "Ham netlist gitmez; yalnız blok özetleri, raylar, arayüzler ve uyumsuzluk kararları.",
                P.summary_messages("<kart: ad, onaylı raylar, bloklar[{block_id, name, function, summary, signal_flow, "
                                   "interfaces, discrepancy_decisions}]>")),
        section("4. Hakem (çapraz skorlama, kör)",
                "Adaylar 'A'/'B' etiketiyle verilir, model adı gizlidir; hakem kendi cevabını görmez.",
                P.judge_messages(BLOCK, RAILS, DNP, {"A": "<aday A'nın blok cevabı>", "B": "<aday B'nin blok cevabı>"})),
        section("5. Soru-cevap", "Bağlama yalnız sorudaki parça/net/blok/konu verisi girer (kod seçer).",
                P.chat_messages([("<önceki soru>", "<önceki cevap>")], "<kullanıcının sorusu>", "<kodun seçtiği kart verisi>")),
        section("6a. Ray önerisi (isteğe bağlı, 'Yapay zekâya sor')",
                "Ad/net sınıfıyla tanınmayan net'lerin profili gider; cevap kodla doğrulanır, öneriler işaretsiz eklenir.",
                rail_inference_messages(["<net profili: ad, sınıf, bağlantı sayısı, entegre pinleri, diğer parça türleri>"])),
        section("6b. Eksik tür tamamlama (isteğe bağlı)",
                "Yalnız MPN, açıklama ve üretici gider; bağlantı bilgisi gitmez.",
                type_inference_prompt([{"refdes": "<refdes>", "manufacturer_pn": "<MPN>", "description": "<açıklama>"}])),
        section("6c. Blok ayırma kontrolü (isteğe bağlı, blok önizlemede 'Yapay zekâyla kontrol et')",
                "Ham netlist gitmez: blok başına entegreler (MPN, açıklama), konnektörler, pasif sayıları, arayüz "
                "net'leri ve bloklar arası ortak net sayıları. Öneriler kodla doğrulanır, kullanıcı onaylamadan uygulanmaz.",
                review_messages("<blok özeti: token_budget_per_block, blocks[{block_id, name, kind, est_tokens, ics, "
                                "connectors, other_parts, interfaces}], block_pairs_by_shared_nets>")),
        section("7. Düzeltme turu", "Kod kontrolünden geçmeyen cevaptan sonra, aynı konuşmaya eklenir.",
                [P.correction_message(["<kodun bulduğu hata 1>", "<hata 2>"])]),
        section("8. Devam turu", "Cevap çıktı sınırında kesildiyse eklenir.", [P.continuation_message()]),
    ]
    path = ROOT / "docs" / "MODEL_ISTEMLERI.md"
    path.write_text("\n".join(parts) + "\n", encoding="utf-8")
    print(path)


if __name__ == "__main__":
    main()
