"""Kodla DC çözümleme, regülatör çıkışı, kontrol pinleri, test erişimi ve test planı (sentetik)."""
import csv
from outfiles import merged as merged_path, model_json, named  # noqa: F401
import json
import zipfile
from pathlib import Path

from fake_llm import responder
from mock_llm_server import MockLLMServer
from pcb_analyzer.config import Patterns
from pcb_analyzer.datasheets.loader import DatasheetIndex, parse_datasheet
from pcb_analyzer.dc_analysis import analysis_for
from pcb_analyzer.discrepancy import find_discrepancies
from pcb_analyzer.loading import build_board
from pcb_analyzer.netlist.loader import parse_netlist
from pcb_analyzer.pipeline.assemble import _code_limits
from pcb_analyzer.pipeline.produce import write_outputs
from pcb_analyzer.pipeline.test_plan import write_csv, write_xlsx
from pcb_analyzer.rails import detect_rails, verified_rails
from synthetic import _ds
from test_circuit import rails_of
from test_produce import config_for, make_run
from test_rails import make_board
from test_robustness import BoardBuilder


def small():
    board = make_board()
    return board, analysis_for(board, rails_of(board))


def test_divider_and_pull_resistors_are_solved():
    _, dc = small()
    vref = dc.dc["VREF"]
    assert vref.voltage == 2.5 and vref.basis == "divider" and vref.confidence == "high"
    assert vref.elements == ["R3", "R4"] and vref.fixed == ["+5V_A", "GND"]
    assert vref.expression == "bölücü: R3 10k → +5V_A (5 V), R4 10k → GND (0 V)"
    ctrl = dc.dc["CTRL_A"]               # R7 ile GND'ye çekili, R8 üzerinden konnektöre gider
    assert ctrl.voltage == 0.0 and ctrl.basis == "pull" and ctrl.confidence == "medium"
    assert ctrl.conditions == ["J1.5 konnektörü boşta (dış bağlantı yok)"]
    # Tahmin yok: sürülen, datasheet'siz veya yüzen net'ler çözülmez.
    assert "op-amp" not in dc.unsolved["SIG_OUT"] and "U3.7 (OUTB)" in dc.unsolved["SIG_OUT"]
    assert "datasheet'i yok" in dc.unsolved["SDA"]
    assert "yüzer" in dc.unsolved["CTRL_B"]          # pull-up R9 dizilmiyor


def test_control_pin_default_state():
    _, dc = small()
    (ctrl,) = dc.controls["U4"]                      # U4.6 datasheet'te NC: kontrol sayılmaz
    assert ctrl["pin"] == "U4.5" and ctrl["state"] == "LOW" and ctrl["voltage"] == 0.0
    assert ctrl["thresholds"] == {"vih": 2.4, "vil": 0.8, "vdd": 5.0}
    assert ctrl["drivers"] == [] and "J1.5" in ctrl["condition"]


def test_power_tree_from_regulators_and_filters():
    _, dc = small()
    tree = [(t["rail"], t["source"], t["input_rail"], t["voltage_basis"], t["match"]) for t in dc.power_tree()]
    assert tree == [("+12V_IN", "J1.1", None, "verified_rail", None),
                    ("+5V", "U1", "+12V_IN", "datasheet_fixed", True),
                    ("+5V_A", "FB1", "+5V", "short", None),
                    ("-5V", "U2", "+5V", None, None),
                    ("3V3", "U5", "+5V", "datasheet_fixed", True)]


def test_test_access_and_coverage():
    board, dc = small()
    acc = dc.test_access({"U3": "B02", "U4": "B02"}, {"U4.6"})
    nets = {n["net"]: n for n in acc["nets"]}
    assert nets["TIA_OUT"]["access"] == "direct" and nets["TIA_OUT"]["points"] == ["TP4"]
    assert nets["+5V_A"]["access"] == "via_short" and nets["+5V_A"]["points"] == ["TP1 (FB1 üzerinden)"]
    out_b = nets["SIG_OUT_BUF"]
    assert out_b["access"] == "via_resistor" and out_b["points"][0] == "TP5 (R6 49.9R üzerinden)"
    assert out_b["critical"] and "akım" in out_b["note"]
    assert nets["VREF"]["access"] == "none" and nets["VREF"]["critical_reason"] == "net adı"
    assert nets["CTRL_B"]["critical_reason"] == "U4.6 uyumsuzluk pini"
    assert "GND" not in nets
    b02 = acc["blocks"][0]
    assert b02["block_id"] == "B02" and b02["nets"] == b02["direct"] + b02["indirect"] + b02["none"]
    assert acc["summary"]["critical_inaccessible"] >= 1


REG_SHEET = _ds("SYNADJ", "Ayarlı LDO regülatör", "Ayarlanabilir çıkışlı regülatör.",
                {"Giriş gerilimi": "2.5V - 6V", "Geri besleme gerilimi (VFB)": "0.8V",
                 "Lojik HIGH (EN)": "1.2V", "Lojik LOW (EN)": "0.4V"},
                [("1", "IN", "Giriş"), ("2", "GND", "Toprak"), ("3", "EN", "Etkinleştirme girişi"),
                 ("4", "FB", "Geri besleme"), ("5", "OUT", "Çıkış")])


def reg_board(r_top: str):
    b = BoardBuilder("ADJ", {"+5V", "3V3"})
    b.add("U1", None, "SYNADJ", {1: "+5V", 2: "GND", 3: "EN_LDO", 4: "FB", 5: "3V3"})
    b.res("+5V", "EN_LDO", "100k")
    b.res("3V3", "FB", r_top)
    b.res("FB", "GND", "10k")
    b.cap("3V3")
    b.add("J1", None, "SYNHDR", {1: "+5V", 2: "GND"})
    netlist, sheets = b.build({"SYNADJ.json": REG_SHEET})
    index = DatasheetIndex([parse_datasheet(d, Path(n)) for n, d in sheets.items()])
    board = build_board(parse_netlist(netlist), index, Patterns())
    cands = detect_rails(board, Patterns(), 3)
    return board, verified_rails(cands, cands)


def test_regulator_feedback_divider_matches_rail():
    board, rails = reg_board("31.6k")
    dc = analysis_for(board, {r["net"]: r for r in rails})
    reg = dc.regulators["U1"]
    assert reg["basis"] == "feedback_divider" and reg["expected_output"] == 3.328 and reg["match"] is True
    assert reg["expression"] == "Vfb · (1 + R2/R3) = 0.8 · (1 + 31.6k/10k)"
    assert dc.dc["FB"].voltage == 0.7933              # 3.3 V rayından bölücü: Vfb (0.8 V) ile tutarlı
    (en,) = dc.controls["U1"]
    assert en["pin"] == "U1.3" and en["state"] == "HIGH" and en["voltage"] == 5.0 and en["via"] == ["R1"]
    assert not [d for d in find_discrepancies(board, rails, Patterns()) if d.kind == "regulator_output_mismatch"]


def test_regulator_feedback_mismatch_is_a_discrepancy():
    board, rails = reg_board("52.3k")
    found = [d for d in find_discrepancies(board, rails, Patterns()) if d.kind == "regulator_output_mismatch"]
    assert len(found) == 1 and found[0].pins == ["U1.5", "U1.4"]
    assert "4.984 V" in found[0].datasheet_claim and "3V3" in found[0].netlist_evidence


def test_code_checks_operating_limits():
    _, dc = small()
    limits = [{"parameter": "Giriş ortak mod aralığı", "pins": ["U3.3"], "min": -5.0, "max": 3.5, "unit": "V"},
              {"parameter": "Besleme gerilimi", "pins": ["U3.8", "U3.4"], "min": 5.0, "max": 12.0, "unit": "V"},
              {"parameter": "Giriş", "pins": ["U3.3"], "min": 3.0, "max": None, "unit": "V"}]
    a, supply, low = _code_limits(limits, dc)
    assert a["code_board_value"] == [{"pin": "U3.3", "net": "VREF", "voltage": 2.5}] and a["code_within_limits"] is True
    assert len(supply["code_board_value"]) == 2 and supply["code_within_limits"] is None   # besleme farkı, pin başına değil
    assert low["code_within_limits"] is False


def test_test_plan_in_json_and_files(tmp_path):
    with MockLLMServer(responder=responder) as srv:
        run = make_run(tmp_path, config_for(srv.url), models=("model1", "model2"))
        outputs = write_outputs(run, run.run())
        task = next(json.loads(r["body"]["messages"][1]["content"]) for r in srv.requests
                    if "dc_voltages" in json.loads(r["body"]["messages"][1]["content"]).get("block", {}))
    assert outputs["model1"]["schema_errors"] == []
    assert {d["net"] for d in task["block"]["dc_voltages"]} & {"VREF", "CTRL_A"}
    doc = json.loads(model_json(tmp_path, "model1").read_text(encoding="utf-8"))
    tk = doc["test_knowledge"]
    plan = tk["test_plan"]
    assert [r["id"] for r in plan[:2]] == ["T001", "T002"]
    first = plan[0]
    assert first["category"] == "besleme" and first["net"] == "+12V_IN" and first["point"] == "J1.1"
    assert (first["min"], first["max"]) == (11.4, 12.6)
    vref = next(r for r in plan if r["net"] == "VREF")
    assert vref["category"] == "dc_nokta" and vref["expected"] == 2.5 and vref["access"] == "none"
    assert vref["point"].endswith("pini (prob)")
    ctrl = next(r for r in plan if r["category"] == "kontrol")
    assert ctrl["net"] == "CTRL_A" and ctrl["max"] == 0.8 and ctrl["point"] == "TP7"
    assert "CTRL_A" not in {r["net"] for r in plan if r["category"] == "dc_nokta"}   # kontrol satırı yeterli
    assert any(r["category"] == "model" for r in plan)
    assert next(t for t in tk["test_points"] if t["refdes"] == "TP7")["expected_voltage"] == 0.0
    assert [t["source"] for t in tk["power_tree_code"]][:2] == ["J1.1", "U1"]
    assert any(i["source"] == "code" and i["net"] == "VREF" for i in tk["inaccessible_critical_nets"])
    u4 = next(c for c in doc["components"] if c["refdes"] == "U4")
    assert u4["control_pins"][0]["state"] == "LOW" and u4["regulator_analysis"] is None
    assert next(c for c in doc["components"] if c["refdes"] == "U1")["regulator_analysis"]["match"] is True

    xlsx, csv_path = write_xlsx(plan, tmp_path / "p.xlsx"), write_csv(plan, tmp_path / "p.csv")
    with zipfile.ZipFile(xlsx) as z:
        sheet = z.read("xl/worksheets/sheet1.xml").decode("utf-8")
        assert {"[Content_Types].xml", "xl/workbook.xml", "xl/styles.xml"} <= set(z.namelist())
    assert "Ölçüm noktası" in sheet and "<v>2.5</v>" in sheet and "VREF" in sheet
    rows = list(csv.reader(csv_path.open(encoding="utf-8-sig"), delimiter=";"))
    assert rows[0][0] == "Sıra" and len(rows) == len(plan) + 1
    vref_row = next(r for r in rows if r[3] == "VREF")
    assert vref_row[7] == "2,5" and vref_row[1] == "DC çalışma noktası"
