import pytest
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
    d1 = results[("D1", True)]
    assert (d1.type, d1.model_type, d1.category) == ("TVS-Diode", "TVS Diode", "passive")   # listedeki ada çevrilir (2026-11-29: TVS ayrı tür)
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
        {"refdes": "Y1", "type": "Piezo Sounder", "category": "discrete", "confidence": "high"},  # listede yok
        {"refdes": "J1", "type": "Pin Header 2x5", "category": "connector"},
        {"refdes": "J2", "type": "Thick Film Chip", "category": "bilinmiyor"},          # geçersiz sınıf
        {"refdes": "R5", "type": "Mounting Bracket", "category": "mechanical"},
    ]}
    results = {r.refdes: r for r in apply_inferred_types(board, response, Patterns())}
    assert all(r.accepted for r in results.values() if r.note != "cevapta yok")
    assert results["U6"].type == "LED" and board.category("U6") == DISCRETE
    assert board.category("Y1") == DISCRETE and "yapay zekâ sınıfı" in board.classes["Y1"].reason
    assert board.netlist.components["J1"].type == "Connector" and board.category("J1") == CONNECTOR
    assert results["J1"].model_type == "Pin Header 2x5"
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


def test_canonical_type_maps_free_text():
    from pcb_analyzer.component_types import canonical_type
    assert canonical_type("Ceramic Capacitor") == "Capacitor"
    assert canonical_type("MLCC") == "Capacitor"
    assert canonical_type("Capacitor, ceramic") == "Capacitor"
    assert canonical_type("LED") == "LED"
    assert canonical_type("LED Driver IC") == "Driver"               # baş sözcük sonda; "IC" genel ad
    assert canonical_type("Mounting Bracket") == "Mounting Bracket"  # karşılığı yok: olduğu gibi


def _comp(refdes, desc):
    from pcb_analyzer.netlist.loader import Component
    return Component(refdes=refdes, description=desc)


def test_description_rule():
    from pcb_analyzer.component_types import description_rule
    r = description_rule(_comp("C12", "CAP CER 100NF 50V X7R 0603"))
    assert (r.type, r.word, r.prefix_agrees) == ("Capacitor", "CAP", True)
    assert description_rule(_comp("R3", "RES 10K 1% 0402")).type == "Resistor"
    assert description_rule(_comp("U9", "LED DRIVER 4CH")) is None          # entegre sözcüğü
    assert description_rule(_comp("U9", "CAP SENSE CONTROLLER")) is None
    assert description_rule(_comp("X1", "CAP RES NETWORK")) is None         # iki tür: belirsiz
    weak = description_rule(_comp("U7", "CAPACITOR 10UF"))
    assert weak.type == "Capacitor" and not weak.prefix_agrees


def test_rule_parts_are_not_sent_to_model_and_fallback_is_used():
    from pcb_analyzer.component_types import run_type_inference

    def mutate(nl):
        mutate_unknowns(nl)
        comp(nl, "R5")["description"] = "RES 49.9R 1% 0603"            # R + RES: kesin, modele gitmez
        comp(nl, "U6")["description"] = "CAPACITOR 10UF 0805"          # önek örtüşmüyor: yalnız yedek
    board = board_with(mutate)

    class Client:
        sent = []

        def chat(self, messages, json_mode=False):
            import json as _json
            from types import SimpleNamespace
            parts = _json.loads(messages[1]["content"])["parts"]
            Client.sent += [p["refdes"] for p in parts]
            return SimpleNamespace(content=_json.dumps({"types": [
                {"refdes": p["refdes"], "type": "Unknown"} for p in parts]}))

    results, errors = run_type_inference(board, Client(), Patterns(), apply=False)
    by = {r.refdes: r for r in results}
    assert "R5" not in Client.sent and "U6" in Client.sent and not errors
    assert (by["R5"].type, by["R5"].source, by["R5"].confidence) == ("Resistor", "description", "high")
    assert "'RES'" in by["R5"].reason and "kod kuralı" in by["R5"].reason
    assert (by["U6"].type, by["U6"].source, by["U6"].confidence) == ("Capacitor", "description", "medium")
    assert "yapay zekâ: model emin değil" in by["U6"].reason
    assert board.netlist.components["R5"].type is None                       # apply=False: yalnız öneri
    run_type_inference(board, Client(), Patterns(), apply=True)
    assert board.netlist.components["R5"].type_source == "description" and board.category("R5") == PASSIVE


def test_netlist_type_conflicting_with_description_is_suggested():
    """Kullanıcı bildirimi 2026-11-08: C22 açıklaması 'CAP,330PF(50V…', netlist türü 'Logic'; öneri yoktu."""
    from pcb_analyzer.component_types import apply_type, type_conflicts

    def mutate(nl):
        c1 = comp(nl, "C1")
        c1["type"], c1["description"] = "Logic", "CAP,330PF(50V,10%,X7R,0603)"
        r1 = comp(nl, "R1")
        r1["type"], r1["description"] = "Res", "RES 10K 1% 0402"          # aynı tür: çelişki değil

    board = board_with(mutate)
    conflicts = type_conflicts(board)
    assert set(conflicts) == {"C1"}
    sug = conflicts["C1"]
    assert (sug.type, sug.source, sug.accepted) == ("Capacitor", "description", True)
    assert "Logic" in sug.reason and "CAP" in sug.reason
    assert board.netlist.components["C1"].type == "Logic"             # kendiliğinden uygulanmaz
    apply_type(board, "C1", sug.type, sug.source, Patterns(), sug.category)
    c1 = board.netlist.components["C1"]
    assert (c1.type, c1.raw_type, board.category("C1")) == ("Capacitor", "Logic", PASSIVE)
    assert type_conflicts(board) == {}


@pytest.mark.parametrize("typ,expected", [
    ("Zener Diode", PASSIVE), ("ZenerDiode", PASSIVE), ("Zener", PASSIVE), ("TVS Diode", PASSIVE),
    ("Schottky Diode", PASSIVE), ("Ceramic Capacitor", PASSIVE), ("NTC Thermistor", DISCRETE),
    ("Potentiometer", DISCRETE), ("Buzzer", DISCRETE), ("Mechanical", DISCRETE),
    ("LED Driver", IC), ("Analog-Switch", IC), ("Power-Switch", IC), ("Op-Amp", IC), ("Logic", IC),
])
def test_compound_type_names_classified_by_words(typ, expected):
    """Kullanıcı bildirimi 2026-11-15: "Zener Diode" türlü D önekli parça entegre sayılıp opamp'ın yanında
    ayrı blok oluyordu (tür yalnız birebir "Diode" ile karşılaştırılıyordu)."""
    from types import SimpleNamespace as N
    from pcb_analyzer.netlist.classify import classify_component
    comp = N(refdes="D7", type=typ, description=None, mpn=None, category_hint=None, populated=True,
             pins=[N(pin="1", net="A"), N(pin="2", net="B")])
    assert classify_component(comp, Patterns(), False).category == expected


def test_zener_schottky_tvs_are_own_types():
    """Kullanıcı isteği (2026-11-29): Zener, Schottky ve TVS diyot ayrı tür; yazılınca "Diode"a çevrilmez,
    pasif sayılır, açıklama kuralı ve önekle önerilir; netlist "Diode" ile açıklamadaki "ZENER" çelişki değildir."""
    from pcb_analyzer.component_types import TYPE_VOCABULARY, canonical_type, description_rule, normalize_user_type
    from pcb_analyzer.netlist.classify import classify_component
    from pcb_analyzer.netlist.loader import Component
    for t in ("Zener-Diode", "Schottky-Diode", "TVS-Diode"):
        assert t in TYPE_VOCABULARY
        assert classify_component(Component(refdes="U9", type=t), Patterns(), False).category == PASSIVE
    assert normalize_user_type("zener diyot") == "Zener-Diode"
    assert normalize_user_type("Zener Diode") == "Zener-Diode" and canonical_type("TVS Diode") == "TVS-Diode"
    assert canonical_type("Schottky Barrier Diode") == "Schottky-Diode"
    assert normalize_user_type("diyot") == "Diode"
    r = description_rule(_comp("D7", "DIODE ZENER 5V1 SOD-323"))
    assert r.type == "Zener-Diode" and r.prefix_agrees
    r = description_rule(_comp("ZD3", "ZENER 3V3"))
    assert r.type == "Zener-Diode" and r.prefix_agrees
    assert description_rule(_comp("D2", "TVS 24V")).type == "TVS-Diode"
    assert description_rule(_comp("D1", "RECTIFIER DIODE")).type == "Diode"


def test_netlist_diode_with_zener_description_is_not_a_conflict():
    from pcb_analyzer.component_types import type_conflicts

    def mutate(nl):
        for c in nl["components"]:
            if c["refdes"].startswith("D"):
                c["type"], c["description"] = "Diode", "DIODE ZENER 5V1"
                return
    board = board_with(mutate)
    assert not any(r.startswith("D") for r in type_conflicts(board))
