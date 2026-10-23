from pathlib import Path

from pcb_analyzer.component_types import (
    TYPE_VOCABULARY, apply_inferred_types, inference_requests, type_inference_prompt,
)
from pcb_analyzer.config import Patterns
from pcb_analyzer.datasheets.loader import DatasheetIndex, parse_datasheet
from pcb_analyzer.loading import build_board
from pcb_analyzer.netlist.classify import CONNECTOR, DISCRETE, IC, PASSIVE
from pcb_analyzer.netlist.loader import parse_netlist
from synthetic import small_board


def board_with(mutate):
    netlist, sheets = small_board()
    mutate(netlist)
    index = DatasheetIndex([parse_datasheet(d, Path(n)) for n, d in sheets.items()])
    return build_board(parse_netlist(netlist), index, Patterns())


def comp(nl, refdes):
    return next(c for c in nl["components"] if c["refdes"] == refdes)


def mutate_unknowns(nl):
    comp(nl, "U3")["type"] = "unknown"                 # datasheet var -> datasheet'ten
    comp(nl, "R5")["type"] = "Unknown"                 # datasheet yok -> modele sorulacak
    comp(nl, "D1")["type"] = ""                        # boş -> modele sorulacak
    comp(nl, "TP7").pop("type")                        # MPN/açıklama yok -> sorulamaz
    nl["components"].append({"refdes": "Y1", "manufacturer_pn": "SYNXTAL16M", "description": "XTAL(16MHZ)",
                             "populated": True, "pins": [{"pin": "1", "net": "N$1"}]})


def test_unknown_type_filled_from_datasheet():
    board = board_with(mutate_unknowns)
    u3 = board.netlist.components["U3"]
    assert (u3.type, u3.type_source, u3.raw_type) == ("Çift op-amp", "datasheet", "unknown")
    u1 = board.netlist.components["U1"]                # tür hiç yoktu
    assert (u1.type, u1.type_source) == ("Lineer regülatör", "datasheet")
    assert board.netlist.components["C1"].type_source == "netlist"
    assert board.category("U3") == IC


def test_untyped_list_and_requests_without_connectivity():
    board = board_with(mutate_unknowns)
    # U6: datasheet yok, tür yok; J1/J2: konnektörlerin türü netlist'te yok
    assert set(board.untyped()) == {"U6", "R5", "D1", "TP7", "Y1", "J1", "J2"}
    assert board.summary().untyped_count == 7
    reqs = {r["refdes"]: r for r in inference_requests(board)}
    assert set(reqs) == {"U6", "R5", "D1", "Y1", "J1", "J2"}         # TP7: MPN ve açıklama yok
    assert reqs["Y1"] == {"refdes": "Y1", "manufacturer_pn": "SYNXTAL16M", "description": "XTAL(16MHZ)"}
    messages = type_inference_prompt(list(reqs.values()))
    text = messages[1]["content"]
    assert "pins" not in text and "net" not in text.replace("Connector", "")
    assert "Op-Amp" in text and "Unknown" in text


def test_apply_inferred_types_validates_and_reclassifies():
    board = board_with(mutate_unknowns)
    assert board.category("R5") == PASSIVE             # önekten
    response = {"types": [
        {"refdes": "R5", "type": "resistor", "confidence": "high", "reason": "MPN direnç serisi"},
        {"refdes": "D1", "type": "TVS Diode", "category": "passive", "confidence": "medium"},  # listede yok: serbest
        {"refdes": "U6", "type": "Memory", "confidence": "high", "reason": "EEPROM açıklaması"},
        {"refdes": "Y1", "type": "Unknown", "confidence": "low"},
        {"refdes": "U99", "type": "ADC"},                                        # istenmedi
        {"refdes": "R5", "type": "Capacitor"},                                   # tekrar
    ]}
    results = {(r.refdes, r.accepted): r for r in apply_inferred_types(board, response, Patterns())}
    assert results[("R5", True)].type == "Resistor"
    assert board.netlist.components["R5"].type_source == "model"
    assert results[("D1", True)].type == "TVS Diode" and results[("D1", True)].category == "passive"
    assert board.category("D1") == PASSIVE
    assert results[("Y1", False)].note == "model emin değil"
    assert results[("U99", False)].note == "istenmeyen veya tekrarlanan parça"
    u6 = board.netlist.components["U6"]
    assert (u6.type, u6.type_source) == ("Memory", "model") and board.category("U6") == IC
    assert board.netlist.components["R5"].type == "Resistor"                 # tekrar eden cevap yok sayıldı
    assert set(board.untyped()) == {"TP7", "Y1", "J1", "J2"}


def test_missing_answers_reported():
    board = board_with(mutate_unknowns)
    results = apply_inferred_types(board, {"types": []}, Patterns())
    assert {r.refdes for r in results if r.note == "cevapta yok"} == {"U6", "R5", "D1", "Y1", "J1", "J2"}
    assert apply_inferred_types(board, "bozuk", Patterns())   # bozuk cevap: hepsi "cevapta yok"


def test_vocabulary_contains_passive_list():
    vocab = {t.lower() for t in TYPE_VOCABULARY}
    for t in ("resistor", "capacitor", "ferritebead", "diode", "testpoint", "connector"):
        assert t in vocab


def test_user_type_names_are_normalized():
    from pcb_analyzer.component_types import normalize_user_type
    assert normalize_user_type("direnç") == "Resistor"
    assert normalize_user_type("Kondansatör") == "Capacitor"
    assert normalize_user_type("kapasitör") == "Capacitor"
    assert normalize_user_type("op amp") == "Op-Amp"
    assert normalize_user_type("ferrite-bead") == "FerriteBead"
    assert normalize_user_type("LDO") == "Regulator"
    assert normalize_user_type("Özel modül") == "Özel modül"          # listede yoksa olduğu gibi
    assert normalize_user_type("  ") is None


def test_suggestions_without_applying():
    board = board_with(mutate_unknowns)
    results = apply_inferred_types(board, {"types": [{"refdes": "D1", "type": "Diode", "confidence": "high"}]},
                                   Patterns(), apply=False)
    assert results[0].accepted and results[0].type == "Diode"
    assert board.netlist.components["D1"].type is None                # yalnız öneri
    from pcb_analyzer.component_types import apply_type
    apply_type(board, "U6", "Resistor", "user", Patterns())
    assert board.netlist.components["U6"].type_source == "user" and board.category("U6") == PASSIVE


def test_prompt_uses_description_as_reference():
    board = board_with(mutate_unknowns)
    system, user = type_inference_prompt(inference_requests(board))
    assert "ÖNCELİKLE 'description'" in system["content"]
    assert '"reference_field": "description"' in user["content"]


def test_free_form_type_uses_model_category():
    board = board_with(mutate_unknowns)
    response = {"types": [
        {"refdes": "U6", "type": "LED", "category": "ic", "confidence": "high"},        # LED ayrık listesinde
        {"refdes": "Y1", "type": "Buzzer", "category": "discrete", "confidence": "high"},
        {"refdes": "J1", "type": "Pin Header 2x5", "category": "connector"},
        {"refdes": "J2", "type": "Thick Film Chip", "category": "bilinmiyor"},          # geçersiz sınıf
        {"refdes": "R5", "type": "Mounting Bracket", "category": "mechanical"},
    ]}
    results = {r.refdes: r for r in apply_inferred_types(board, response, Patterns())}
    assert all(r.accepted for r in results.values() if r.note != "cevapta yok")
    assert results["U6"].type == "LED" and board.category("U6") == DISCRETE
    assert board.category("Y1") == DISCRETE and "yapay zekâ sınıfı" in board.classes["Y1"].reason
    assert board.netlist.components["J1"].type == "Pin Header 2x5" and board.category("J1") == CONNECTOR
    assert board.category("R5") == DISCRETE                                # mekanik: entegre sayılmaz
    assert results["J2"].category is None and board.category("J2") == CONNECTOR   # refdes öneki
    # Kullanıcı türü yazınca modelin sınıfı silinir.
    from pcb_analyzer.component_types import apply_type
    apply_type(board, "Y1", "Crystal", "user", Patterns())
    assert board.netlist.components["Y1"].category_hint is None


def test_prompt_does_not_restrict_types():
    system, user = type_inference_prompt([{"refdes": "D9", "description": "LED RED 0603"}])
    assert "suggested_types" in user["content"] and "allowed_types" not in user["content"]
    assert "DEĞİLDİR" in system["content"] and '"category"' in user["content"]
