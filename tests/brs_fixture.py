"""Sentetik DOORS BRS HTML'i (gerçek belge değil)."""
from __future__ import annotations

import base64
from pathlib import Path

# 1x1 PNG
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def row(rid, content, typ, export="Default", extra=("",) * 3, bold=False, anchor="X1"):
    c = f"<b>{content}</b>" if bold else content
    cells = "".join(f"<td>{x}</td>" for x in (export, typ) + tuple(extra))
    return f"<tr><td>{rid or '<br>'}</td><td><a name=\"{anchor}\"> </a>{c}<br></td>{cells}</tr>\n"


def write_brs(folder: Path, first_header="ReqID", typed=True, swap_numbers=False, image="png") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "brs_files").mkdir(exist_ok=True)
    (folder / "OLE001106a5129Attribute-Object_Text-0").write_bytes(PNG)      # DOORS: uzantısız
    (folder / "brs_files" / "kn1.wmf").write_bytes(b"\xd7\xcd\xc6\x9a" + b"\0" * 40)
    t = (lambda x: x) if typed else (lambda x: "")
    n_if, n_fn = ("3", "2") if swap_numbers else ("2", "3")
    rows = [
        row("", "1  <b>INTRODUCTION</b>", t("Heading"), bold=True),
        row("BRS-1", "Bu giriş maddesi alınmamalı.", t("Requirement")),
        row("", f"{n_if}  <b>INTERFACE REQUIREMENTS</b>", t("Heading"), bold=True),
        row("", f"{n_if}.3  <b>Electrical Interface Requirements</b>", t("Heading"), bold=True),
        row("BRS-10", "The board shall receive 28V through J1.", t("Requirement"),
            extra=("Test", "J1 pin 1", "Voltage 28V")),
        row("BRS-11", "J1 shall carry CAN.", t("Requirement"), extra=("NA", "NA", "<small>...</small>")),
        row("Table-49", "J1 Connector Pinout", t("Information"), export="Table Caption"),
        row("", '<DIV align="justify"><img src="OLE001106a5129Attribute-Object_Text-0" alt="OLE Object"> </DIV>', t("Information"), export="Table/Figure", anchor="X50"),
        row("Table-52", "KN1 Connector Pinout", t("Information"), export="Table Caption"),
        row("", "<table><tr><td>Pin</td><td>Signal</td></tr><tr><td>1</td><td>CAN_H</td></tr></table>",
            t("Information"), export="Table/Figure", anchor="X53"),
        row("Table-55", "KN2 Connector Pinout", t("Information"), export="Table Caption"),
        row("", '<img src="brs_files/kn1.wmf">', t("Information"), export="Table/Figure", anchor="X56"),
        row("", "", t("Requirement"), anchor="X57"),
        row("", f"{n_fn}  <b>FUNCTIONAL REQUIREMENTS</b>", t("Heading"), bold=True),
        row("", f"{n_fn}.2  <b>Primary / Secondary Power Block</b>", t("Heading"), bold=True),
        row("BRS-20", "The board shall generate 3V3 and 1V8 from 28V.", t("Requirement")),
        row("", "4  <b>ENVIRONMENTAL REQUIREMENTS</b>", t("Heading"), bold=True),
        row("BRS-30", "Operating temperature shall be -40..85 C.", t("Requirement")),
    ]
    head = "".join(f"<th>{h}</th>" for h in (first_header, "BOARD Board Requirements Specification", "ExportType",
                                             "Feature", "VerMethodLevel", "KeyParam", "Notes"))
    html = ("<html><head><title>/MDRS/Hardware/TEST_BRS</title></head><body><table border><tr>" + head + "</tr>\n"
            + "".join(rows) + "</table></body></html>")
    p = folder / "brs.htm"
    p.write_text(html, encoding="utf-8")
    return p
