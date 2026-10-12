import json
from pathlib import Path

from tools.inspect_netlist import inspect_datasheets, inspect_netlist, main, mask_value

FIXTURES = Path(__file__).parent / "fixtures"
NETLIST = FIXTURES / "synthetic_netlist_tiny.json"

# Ham değerlerin hiçbiri özete sızmamalı.
RAW_VALUES = ["U1", "R7", "SYNSW42", "SENTETIK", "SECRETNAME", "SYN0001", "10k", "N$00017", "+5V"]


def test_mask_value_keeps_shape_only():
    assert mask_value("/N$13935") == '"/X$99999"'
    assert mask_value("DG449DS-T1-E3") == '"XX999XX-X9-X9"'
    assert mask_value(12.5) == "<sayı>"
    assert mask_value(True) == "true"
    assert mask_value(None) == "null"
    assert "karakter" in mask_value("a" * 100)


def test_netlist_report_shows_structure_not_values():
    report = inspect_netlist(NETLIST)
    for path in (
        "$.components[].refdes",
        "$.components[].pins[].net",
        "$.components[].pins[].pintype",
        "$.nets[].connections[].refdes",
        "$.components[].value",
    ):
        assert path in report
    assert "$.board.stats.pins" in report
    assert "$.warnings[]" in report
    assert "liste uzunluğu: toplam 3" in report      # components
    assert "liste uzunluğu: toplam 7" in report      # tüm pin listeleri
    assert "değerler" not in report                  # --show-values verilmedikçe değer listesi yok
    for raw in RAW_VALUES:
        assert raw not in report, raw


def test_show_values_lists_category_fields_but_never_secret_ones():
    report = inspect_netlist(NETLIST, {"type", "class", "pintype", "refdes", "net"})
    assert "'Resistor'×1" in report and "'Transformer'×1" in report
    assert "'ground'×1" in report and "'signal'×2" in report
    assert "'power_in'×2" in report
    for raw in ("U1", "R7", "SECRETNAME", "N$00017"):
        assert raw not in report, raw


def test_large_dict_keys_are_collapsed(tmp_path):
    data = {"by_refdes": {f"SECRET{i}": {"net": f"NETNAME{i}"} for i in range(80)}}
    path = tmp_path / "keyed.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    report = inspect_netlist(path)
    assert "$.by_refdes{*}.net" in report
    assert "anahtar adları gizlendi" in report
    assert "SECRET" not in report
    assert "NETNAME" not in report


def test_datasheet_report():
    report = inspect_datasheets(FIXTURES / "datasheets_tiny")
    assert "JSON dosya sayısı: 1" in report
    assert "$.4. PINLER VE PIN FONKSİYONLARI[].Pin adı" in report
    assert "SYNSW42" not in report
    assert "SENTETIK" not in report


def test_cli_writes_output_file(tmp_path, capsys):
    out = tmp_path / "ozet.txt"
    assert main([str(NETLIST), "--datasheets", str(FIXTURES / "datasheets_tiny"), "-o", str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    assert "NETLIST YAPI ÖZETİ" in text and "DATASHEET KLASÖRÜ" in text
    assert "SECRETNAME" not in capsys.readouterr().out
