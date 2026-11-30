"""Blok düzenleme (elle / yapay zekâ önerisi) ve yapay zekâ kontrolünün doğrulanması (sentetik)."""
import json

from mock_llm_server import MockLLMServer
from pcb_analyzer.block_review import parse_review, review_messages, review_summary, run_block_review
from pcb_analyzer.blocks import anchor_of, apply_block_edits, split_blocks
from pcb_analyzer.config import ModelConfig
from pcb_analyzer.llm.client import LLMClient
from test_blocks import assert_partition, board_and_rails
from synthetic import small_board


def small():
    board, rails = board_and_rails(small_board)
    return board, rails, split_blocks(board, rails, 60_000)


def bid_of(result, refdes):
    return result.block_of[refdes]


def test_merge_move_rename_keep_every_part_once():
    board, rails, result = small()
    b_u3, b_u1 = bid_of(result, "U3"), bid_of(result, "U1")
    assert b_u3 != b_u1
    edits = [{"op": "merge", "anchors": [anchor_of(result, b_u3), anchor_of(result, bid_of(result, "J2"))]},
             {"op": "move", "refdes": "C1", "to": "U3"},
             {"op": "move", "refdes": "R7", "to": None, "new_name": "Kontrol girişi"},
             {"op": "rename", "anchor": "U3", "name": "TIA ölçüm kanalı"}]
    new, applied, rejected = apply_block_edits(board, rails, result, edits)
    assert len(applied) == 4 and not rejected
    assert_partition(board, new)
    blk = {r: b for b in new.blocks for r in b.components}
    assert blk["U3"] is blk["J2"] is blk["C1"] and blk["U3"].name == "TIA ölçüm kanalı"
    assert blk["R7"].name == "Kontrol girişi" and blk["R7"].components == ["R7"]
    assert any("Düzenleme" in n for n in new.notes)
    assert {i["net"] for k in blk["R7"].interfaces.values() for i in k}     # yeni blok arayüzleri hesaplandı


def test_invalid_and_over_budget_edits_are_rejected():
    board, rails, result = small()
    tight = split_blocks(board, rails, 60_000)
    tight.budget = 500
    edits = [{"op": "move", "refdes": "X99", "to": "U3"},
             {"op": "merge", "anchors": ["U3", "U3"]},
             {"op": "rename", "anchor": "U3", "name": " "},
             {"op": "merge", "anchors": ["U3", "U1"]}]
    new, applied, rejected = apply_block_edits(board, rails, tight, edits)
    assert applied == [] and len(rejected) == 4
    reasons = [why for _, why in rejected]
    assert "X99 hiçbir blokta yok" in reasons[0] and "en az iki" in reasons[1] and "ad boş" in reasons[2]
    assert "bütçeyi aşar" in reasons[3]
    assert [b.components for b in new.blocks] == [b.components for b in tight.blocks]


def test_edits_survive_renumbering():
    """Düzenleme çapa refdes'le tutulur: blok kimlikleri değişse de aynı sonucu verir."""
    board, rails, result = small()
    edits = [{"op": "move", "refdes": "R8", "to": "U1"}]
    first, _, _ = apply_block_edits(board, rails, result, edits)
    again, applied, _ = apply_block_edits(board, rails, split_blocks(board, rails, 60_000), edits)
    assert applied and [b.components for b in again.blocks] == [b.components for b in first.blocks]


def test_review_summary_and_parse():
    board, rails, result = small()
    summary = review_summary(board, result)
    text = json.dumps(summary, ensure_ascii=False)
    assert "pins" not in text and summary["token_budget_per_block"] == 60_000
    assert any(i["refdes"] == "U3" for b in summary["blocks"] for i in b["ics"])
    messages = review_messages(summary)
    assert "BROKEN CONTEXT" in messages[0]["content"]
    ids = [b.block_id for b in result.blocks]
    response = {"broken_context": [{"blocks": ids[:2], "nets": ["VREF", "YOK"], "note": "VREF bölünmüş"}],
                "suggestions": [
                    {"op": "merge", "blocks": ids[:2], "reason": "aynı kanal", "confidence": "high"},
                    {"op": "move", "refdes": "R7", "to": "new", "new_name": "Giriş"},
                    {"op": "rename", "block": ids[0], "name": "Güç"},
                    {"op": "move", "refdes": "U999", "to": ids[0]},
                    {"op": "merge", "blocks": ["B99", ids[0]]},
                    {"op": "split", "blocks": ids[:1]}]}
    review = parse_review(response, board, result)
    assert review.broken_context == [{"blocks": ids[:2], "nets": ["VREF"], "note": "VREF bölünmüş"}]
    valid = [s for s in review.suggestions if s.valid]
    assert len(valid) == 3 and valid[0].edit["anchors"] == [anchor_of(result, ids[0]), anchor_of(result, ids[1])]
    assert valid[0].edit["source"] == "model" and valid[1].edit == {"op": "move", "refdes": "R7", "to": None,
                                                                     "new_name": "Giriş", "source": "model"}
    notes = [s.note for s in review.suggestions if not s.valid]
    assert "kartta/blokta yok: U999" in notes and "geçersiz blok: B99" in notes and "bilinmeyen işlem: split" in notes


def test_review_runs_against_model():
    board, rails, result = small()
    ids = [b.block_id for b in result.blocks]

    def responder(messages, model):
        return {"broken_context": [], "suggestions": [{"op": "rename", "block": ids[1], "name": "Ölçüm"}]}

    with MockLLMServer(responder=responder) as srv:
        client = LLMClient(ModelConfig(api_url=srv.url, model_name="good", max_retries=0), None, sleep=lambda s: None)
        review = run_block_review(board, result, client)
        sent = srv.requests[-1]["body"]["messages"][1]["content"]
    assert review.suggestions[0].valid and "board_split" in sent and "connections" not in sent


def test_blocks_markdown(tmp_path):
    from pcb_analyzer.blocks_report import write_blocks_markdown
    from pcb_analyzer.config import Patterns
    from pcb_analyzer.discrepancy import find_discrepancies
    board, rails, _ = small()
    found = find_discrepancies(board, rails, Patterns())
    result = split_blocks(board, rails, 60_000, discrepancies=found)
    edited, applied, _ = apply_block_edits(board, rails, result, [{"op": "rename", "anchor": "U3",
                                                                    "name": "TIA ölçüm kanalı", "source": "user"}],
                                           discrepancies=found)
    paths = write_blocks_markdown(tmp_path / "bl", board, edited, found, applied, rails)
    names = [p.name for p in paths]
    assert names[0] == "00_ozet.md" and len(names) == len(edited.blocks) + 1
    index = paths[0].read_text(encoding="utf-8")
    assert index.startswith("# Blok ayırma: SYNBOARD-SMALL")
    assert "| Blok | Ad | Tür |" in index and "TIA ölçüm kanalı" in index
    assert "Ad: U3 bloğu → \"TIA ölçüm kanalı\" (kullanıcı)" in index
    tia_file = next(p for p in paths if "TIA" in p.name)
    assert tia_file.name.endswith("_TIA_ölçüm_kanalı.md")
    text = tia_file.read_text(encoding="utf-8")
    assert text.startswith("# B") and "[Tüm bloklar](00_ozet.md)" in text
    assert "## Parçalar" in text and "| U3 | Entegre |" in text
    assert "## Uyumsuzluklar" in text and "Besleme polaritesi" in text
    # Yeniden kaydetmede eski blok dosyaları silinir, başka dosyalara dokunulmaz.
    (tmp_path / "bl" / "B99_eski.md").write_text("x", encoding="utf-8")
    (tmp_path / "bl" / "notlarim.md").write_text("x", encoding="utf-8")
    write_blocks_markdown(tmp_path / "bl", board, result, found, rails=rails)
    left = {p.name for p in (tmp_path / "bl").iterdir()}
    assert "B99_eski.md" not in left and "notlarim.md" in left
    # Arayüzü olan kartta: yön, diğer bloklar ve blok dışındaki pinler.
    from synthetic import fpga_board
    fb, fr = board_and_rails(fpga_board)
    text = "".join(p.read_text(encoding="utf-8")
                   for p in write_blocks_markdown(tmp_path / "f", fb, split_blocks(fb, fr, 60_000), rails=fr))
    assert "## Arayüz" in text and "| Blok dışındaki pinler |" in text and "U1." in text
    assert "U1 ↔ J1 hatları" in text


def test_review_reasoning_models_and_alternate_keys():
    """Kullanıcı bildirimi (2026-11-17): bağlantı testi geçen iki model blok kontrolünde "JSONParseError: Cevap
    boş" verdi. Düşünen model çıktı sınırını düşünmeye harcarsa neden açıklanır; cevap düşünme alanına
    yazılmışsa oradan alınır; farklı anahtar adları tanınır, bozuk cevapta düzeltme turu yapılır."""
    import pytest
    from pcb_analyzer.llm.client import LLMError
    board, rails, result = small()
    ids = [b.block_id for b in result.blocks]
    calls = []

    def responder(messages, model):
        calls.append(model)
        if model == "alt" and len(calls) == 1:
            return "Önerilerim şunlar, kısa bir açıklama."             # JSON değil: düzeltme turu
        if model == "alt":
            return {"Öneriler": [{"op": "rename", "block": ids[0], "name": "Güç"}]}
        return {"suggestions": [{"op": "rename", "block": ids[1], "name": "Ölçüm"}], "broken_context": []}

    with MockLLMServer(responder=responder) as srv:
        def client(name):
            return LLMClient(ModelConfig(api_url=srv.url, model_name=name, max_retries=0), None,
                             sleep=lambda s: None)
        with pytest.raises(LLMError) as exc:
            run_block_review(board, result, client("think_overflow"))
        msg = str(exc.value)
        assert "cevap metni yazmadı" in msg and "length" in msg and "Maks. çıktı token" in msg
        review = run_block_review(board, result, client("think_only"))
        assert review.suggestions[0].valid and "Ölçüm" in review.suggestions[0].text
        calls.clear()
        review = run_block_review(board, result, client("alt"))
        assert review.suggestions[0].valid and len(calls) == 2


def test_move_suggestion_with_several_parts():
    """Kullanıcı bildirimi (2026-11-30): model bir taşıma önerisinde birden çok parça yazdı ("TR180, TR181, …");
    metin tek refdes sanılıp bütün öneriler "kartta/blokta yok" diye geçersiz sayılıyordu."""
    board, rails, result = small()
    ids = [b.block_id for b in result.blocks]
    target = bid_of(result, "U3")
    others = [r for r in sorted(result.block_of) if result.block_of[r] != target][:3]
    assert len(others) == 3
    response = {"suggestions": [
        {"op": "move", "refdes": ", ".join(others + ["X999"]), "to": target, "confidence": "high"},
        {"op": "move", "refdes": others, "to": "new", "new_name": "Yeni grup"},
        {"op": "move", "refdes": "X1, X2", "to": target}]}
    review = parse_review(response, board, result)
    s1, s2, s3 = review.suggestions
    assert s1.valid and s1.edit["refdes"] == others and "X999" in s1.note
    assert s2.valid and s2.edit["to"] is None and s2.edit["refdes"] == others
    assert not s3.valid and "X1, X2" in s3.note
    new, applied, rejected = apply_block_edits(board, rails, result, [s1.edit])
    assert applied and not rejected
    assert_partition(board, new)
    blk = {r: b for b in new.blocks for r in b.components}
    assert all(blk[r] is blk["U3"] for r in others)
    new2, applied2, _ = apply_block_edits(board, rails, result, [s2.edit])
    blk2 = {r: b for b in new2.blocks for r in b.components}
    assert applied2 and blk2[others[0]].name == "Yeni grup" and set(others) <= set(blk2[others[0]].components)
