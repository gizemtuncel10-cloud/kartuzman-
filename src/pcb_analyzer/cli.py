"""Arayüzsüz çalıştırma: tüm hattı komut satırından çalıştırır.

Ray onayı için tespitin varsayılan işaretli satırları kabul edilir (arayüzdeki "Rayları onayla"ya
dokunmadan basmakla aynı). Toplu çalıştırma ve uçtan uca test içindir; ilk gerçek kartta
rayları arayüzden kontrol etmeniz önerilir.

Örnek:
    pcb-analyzer-cli --netlist kart.json --datasheets ds/ --out cikti/ --models model1,model2,model3
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .blocks import split_blocks
from .config import AppConfig, load_config
from .discrepancy import find_discrepancies
from .llm import make_client, usable_models
from .loading import load_board
from .pipeline.finalize import finalize
from .pipeline.judge import ScoringRun
from .pipeline.produce import ProductionRun, write_outputs
from .rails import detect_rails, verified_rails
from .tokens import block_budget


def run_all(netlist: Path, datasheets: Path | None, out_dir: Path, config: AppConfig, model_ids: list[str],
            client_factory=None, log=print, writer: str | None = None) -> dict:
    board = load_board(netlist, datasheets, config.patterns,
                       dnp_without_part_number=config.thresholds.dnp_without_part_number)
    s = board.summary()
    log(f"Yüklendi: {s.component_count} parça, {s.dnp_count} DNP, {s.matched_count} datasheet eşleşti, "
        f"{s.netlist_issue_count} netlist tutarsızlığı.")
    cands = detect_rails(board, config.patterns, config.thresholds.rail_ic_count)
    rails = verified_rails(cands, cands)
    log("Raylar (otomatik kabul): " + ", ".join(r["net"] for r in rails))
    for c in cands:
        if c.warning and c.checked:
            log(f"  UYARI {c.net}: {c.warning}")
    budget, _ = block_budget(config, model_ids)
    found = find_discrepancies(board, rails, config.patterns)
    t = config.thresholds
    from .output_estimate import output_budget
    blocks = split_blocks(board, rails, budget, t.chars_per_token, t.block_max_ics, t.block_min_components,
                          discrepancies=found, hub_min_nets=t.hub_min_nets, hub_min_ics=t.hub_min_ics,
                          output_budget=output_budget(config, model_ids), output_factor=t.output_token_factor,
                          local_rail_max=t.local_rail_max)
    log(f"{len(blocks.blocks)} blok, {len(found)} uyumsuzluk.")
    factory = client_factory or (lambda m: make_client(m, config))
    run = ProductionRun(board, rails, blocks, found, config, model_ids, out_dir, factory)

    def on_event(e):
        if e.get("type") in ("block", "judge", "phase") or (e.get("type") == "log" and e.get("message")):
            log(f"[{e.get('model', '-')}] {e.get('message', '')}")

    results = run.run(on_event)
    outputs = write_outputs(run, results)
    if len(model_ids) == 1:
        # Tek model: çapraz skorlama ve birleştirme yapılmaz; modelin JSON'u ve test planı sonuçtur.
        import json

        from .pipeline.test_plan import write_test_plan
        doc = json.loads(outputs[model_ids[0]]["path"].read_text(encoding="utf-8"))
        plan_paths = write_test_plan(doc, out_dir, config.thresholds.make_test_plan)
        log(f"Bitti (tek model: {model_ids[0]}). Çapraz skorlama ve birleştirme yapılmadı.")
        log(f"Çıktılar: {out_dir} ({', '.join([outputs[model_ids[0]]['path'].name] + [p.name for p in plan_paths])})")
        return {"board": board, "outputs": outputs, "score": None, "final": None}
    score = ScoringRun(run, results).run(on_event)
    final = finalize(run, results, score, [], writer)
    log(f"Bitti. {final['log']['decision_comment']}")
    log(f"Çıktılar: {out_dir}")
    return {"board": board, "outputs": outputs, "score": score, "final": final}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PCB kart analizi (arayüzsüz).")
    parser.add_argument("--netlist", required=True, type=Path)
    parser.add_argument("--datasheets", type=Path)
    parser.add_argument("--out", required=True, type=Path, help="çıktı klasörü")
    parser.add_argument("--models", help="virgülle model kimlikleri (varsayılan: ayarlardaki kullanılabilir modeller)")
    parser.add_argument("--writer", help="kart özetini yazacak model (varsayılan: genel kazanan)")
    args = parser.parse_args(argv)

    config = load_config()
    ids = args.models.split(",") if args.models else [m.model_id for m in usable_models(config)]
    if not 1 <= len(ids) <= 3:
        parser.error("1, 2 veya 3 model gerekli (ayarlardan adres/model adı girin ya da --models verin).")
    try:
        run_all(args.netlist, args.datasheets, args.out, config, ids, writer=args.writer)
    except Exception as exc:  # noqa: BLE001 - komut satırında Türkçe özetle çık
        print(f"HATA: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
