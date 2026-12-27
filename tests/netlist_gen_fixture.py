"""Netlist üretimi için sentetik kaynak dosyaları: ODB++ (klasör ya da .tgz) + BOM (.xlsx / .csv)."""
from __future__ import annotations

import tarfile
from pathlib import Path

NETS = ["GND", "P3V3", "VIN_12V", "MCU_RST_N", "LED_DRV", "/N$77"]
# refdes, ODB++ paket adı, [(pin, net index)]
PARTS = [
    ("U1", "SOIC8_LIB", [("1", 3), ("4", 0), ("8", 1), ("5", 4)]),
    ("U2", "SOT223_LIB", [("1", 0), ("2", 1), ("3", 2)]),
    ("R1", "RES0402", [("1", 1), ("2", 3)]),
    ("R2", "RES0402", [("1", 4), ("2", 5)]),
    ("D1", "LED0603", [("1", 5), ("2", 0)]),
    ("C1", "CAP0603", [("1", 1), ("2", 0)]),
    ("C2", "CAP0603", [("1", 2), ("2", 0)]),
    ("J1", "HDR2", [("1", 2), ("2", 0)]),
    ("TP1", "TP_PAD", [("1", 3)]),
]
BOM = [
    ["Refdes", "Malzeme Kodu", "Üretici Parça No", "Üretici", "Değer", "Tanım"],
    ["U1", "MLZ-0001", "SYNMCU8", "Synth", "", "8-bit MCU SOIC8"],
    ["U2", "MLZ-0002", "SYNLDO33", "Synth", "", "LDO 3.3V 1A"],
    ["R1", "MLZ-0003", "RC0402FR-0710KL", "Yageo", "10k", "RES 10K 1% 0402"],
    ["R2", "MLZ-0004", "RC0402FR-07330RL", "Yageo", "330", "RES 330R 1% 0402"],
    ["D1", "MLZ-0005", "SYNLED-G", "Synth", "", "LED GREEN 0603"],
    ["C1", "MLZ-0006", "GRM155R71C104KA88D", "Murata", "100nF", "CAP 100NF 16V 0402"],
    ["J1", "MLZ-0007", "SYNHDR2", "Synth", "", "HEADER 2P"],
]   # C2 BOM'da yok: dizili değil sayılır (part_number yok)


def write_odbpp(root: Path) -> Path:
    step = root / "steps" / "pcb"
    (step / "eda").mkdir(parents=True)
    (step / "layers" / "comp_+_top").mkdir(parents=True)
    (root / "matrix").mkdir()
    (root / "matrix" / "matrix").write_text("STEP { NAME=pcb }\n")
    (step / "eda" / "data").write_text("HDR ODB++\n" + "".join(f"NET {n} ;;\n" for n in NETS))
    lines = ["UNITS = MM"]
    for i, (ref, pkg, pins) in enumerate(PARTS):
        lines += [f"# CMP {i}", f"CMP {i} {i}.0 1.0 0 N {ref} {pkg} ;"]
        lines += [f"TOP {k} {i}.{k} 1.0 0 N {net} 0 {pin}" for k, (pin, net) in enumerate(pins)]
    (step / "layers" / "comp_+_top" / "components").write_text("\n".join(lines) + "\n")
    return root


def write_sources(tmp: Path, name: str = "SYNKART") -> tuple[Path, Path]:
    """(ODB++ .tgz, BOM .xlsx)."""
    from openpyxl import Workbook
    odb = write_odbpp(tmp / "odb_src")
    tgz = tmp / f"{name}.tgz"
    with tarfile.open(tgz, "w:gz") as t:
        t.add(odb, arcname=name)
    wb = Workbook()
    for row in BOM:
        wb.active.append(row)
    xlsx = tmp / f"{name}_bom_filled.xlsx"
    wb.save(xlsx)
    return tgz, xlsx
