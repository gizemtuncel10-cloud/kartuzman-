"""Test planı: kart bilgi JSON'unun ``test_knowledge.test_plan`` bölümü ve Excel/CSV dışa aktarımı.

Satırlar kodla kurulur, sırası açılış sırasıdır:
  1. besleme: güç ağacı sırasıyla onaylı raylar (girişten çıkışa); regülatör hesabı rayı tutmuyorsa notu
  2. kontrol: EN/SEL/IN… pinlerinin varsayılan seviyesi (ray, çekme direnci; datasheet eşikleriyle)
  3. dc_nokta: direnç bölücü / pull-up / pull-down ile çözülen net gerilimleri
  4. model: modellerin yazdığı beklenen ölçümler (metin; tek bir gerilim yazılmışsa sayı olarak da)
Excel/CSV dosyası bu listenin aynısıdır; JSON'daki bilgi dosyaya ek bir şey katmaz.
"""
from __future__ import annotations

import csv
import re
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from ..dc_analysis import DEFAULT_TOLERANCE, BoardAnalysis
from ..rails import GROUND
from ..text import natural_key

COLUMNS = [
    ("id", "Sıra"), ("category", "Kategori"), ("block_id", "Blok"), ("net", "Net"), ("point", "Ölçüm noktası"),
    ("access", "Erişim"), ("measurement", "Ölçüm"), ("expected", "Beklenen"), ("expected_text", "Beklenen (metin)"),
    ("unit", "Birim"), ("min", "Min"), ("max", "Maks"), ("tolerance", "Tolerans"), ("condition", "Koşul"),
    ("source", "Kaynak"), ("refs", "İlgili parçalar"), ("note", "Not"),
]
_PLAN_COLUMNS = COLUMNS
CATEGORY_LABELS = {"besleme": "Besleme", "kontrol": "Kontrol pini", "dc_nokta": "DC çalışma noktası",
                   "model": "Model önerisi"}
ACCESS_LABELS = {"direct": "doğrudan", "via_short": "ferrit/0 Ω üzerinden", "via_resistor": "seri direnç üzerinden",
                 "none": "erişim yok (prob)"}
_ONE_VOLT = re.compile(r"(?<![\d.,])([-+−]?\d+(?:[.,]\d+)?)\s*V\b")


def _point(dc: BoardAnalysis, net: str | None, pin_hint: str | None = None) -> tuple[str | None, str]:
    if not net:
        return pin_hint, "none"
    acc = dc.access(net)
    if acc["points"]:
        return acc["points"][0], acc["access"]
    if pin_hint:
        return f"{pin_hint} pini (prob)", "none"
    ic = next((f"{r}.{p}" for r, p in dc.populated_members(net) if dc.board.category(r) == "ic"), None)
    return (f"{ic} pini (prob)" if ic else None), "none"


def _band(v: float | None, tol: float = DEFAULT_TOLERANCE) -> tuple[float | None, float | None]:
    if v is None:
        return None, None
    d = max(abs(v) * tol, 0.05 if v else 0.05)
    return round(v - d, 3), round(v + d, 3)


def build_test_plan(dc: BoardAnalysis, power_tree: list[dict], block_of: dict[str, str],
                    model_measurements: list[dict]) -> list[dict]:
    rows: list[dict] = []

    def add(**kw):
        row = {k: None for k, _ in COLUMNS}
        row.update(measurement="DC gerilim", unit="V")
        row.update(kw)
        row["refs"] = list(row.get("refs") or [])
        rows.append(row)
        return row

    def block_for(net):
        return next((block_of[r] for r, _ in dc.populated_members(net) if r in block_of), None)

    # 1. besleme
    for item in power_tree:
        net = item["rail"]
        rail = dc.rails.get(net, {})
        if rail.get("type") == GROUND:
            continue
        v = item["rail_voltage"]
        lo, hi = _band(v)
        point, access = _point(dc, net)
        notes = []
        if v is None:
            notes.append("Ray gerilimi onaylanmadı.")
        if item.get("match") is False:
            notes.append(f"{item['source']} hesabına göre {item['expected_voltage']:g} V ({item.get('expression')}); "
                         "onaylı değerle uyuşmuyor.")
        source = item["source"]
        add(category="besleme", block_id=block_for(net), net=net, point=point, access=access, expected=v,
            expected_text=f"{v:g} V" if v is not None else None, min=lo, max=hi,
            tolerance=f"±%{DEFAULT_TOLERANCE * 100:g} (varsayılan)" if v is not None else None,
            condition="Kart beslemeli" + (f"; kaynak: {source} ({item['source_kind']})" if source else ""),
            source="verified_rail", refs=[r for r in (source, item.get("input_rail")) if r],
            note=" ".join(notes) or None)

    # 2. kontrol pinleri. Doğrudan raya bağlı pinler (WP, A0 -> GND) ayrı satır olmaz: o ray 1. bölümde
    # ölçülür. Aynı net'e bağlı birden çok kontrol pini tek satırda toplanır.
    controlled: dict[str, dict] = {}
    for refdes in sorted(dc.controls, key=natural_key):
        for c in dc.controls[refdes]:
            if c["voltage"] is None or c["state"] not in ("HIGH", "LOW", "ara seviye"):
                continue
            if c["net"] in dc.rails:
                continue
            if c["net"] in controlled:
                row = controlled[c["net"]]
                row["refs"].append(c["pin"])
                row["expected_text"] += f", {c['pin']} {c['name'] or ''}".rstrip()
                continue
            th = c["thresholds"]
            if c["state"] == "HIGH" and th["vih"] is not None:
                lo, hi, tol = th["vih"], th["vdd"], f"HIGH ≥ {th['vih']:g} V (datasheet)"
            elif c["state"] == "LOW" and th["vil"] is not None:
                lo, hi, tol = None, th["vil"], f"LOW ≤ {th['vil']:g} V (datasheet)"
            else:
                (lo, hi), tol = _band(c["voltage"]), f"±%{DEFAULT_TOLERANCE * 100:g} (varsayılan)"
            point, access = _point(dc, c["net"], c["pin"])
            controlled[c["net"]] = add(category="kontrol", block_id=block_of.get(refdes), net=c["net"], point=point, access=access,
                expected=c["voltage"], expected_text=f"{c['state']} ({c['voltage']:g} V) — {c['pin']} {c['name'] or ''}".strip(),
                min=lo, max=hi, tolerance=tol, condition=c["condition"] or "Kart beslemeli",
                source={"rail": "rail_tie"}.get(c["basis"], c["basis"]), refs=[c["pin"], *c["via"]],
                note=(f"Dizilmeyen: {', '.join(c['dnp'])}" if c["dnp"] else None))

    # 3. DC çalışma noktaları
    for net in sorted(dc.dc, key=lambda n: (block_for(n) or "~", natural_key(n))):
        res = dc.dc[net]
        if net in dc.rails or net in controlled or res.basis == "short":
            continue
        lo, hi = _band(res.voltage)
        point, access = _point(dc, net)
        add(category="dc_nokta", block_id=block_for(net), net=net, point=point, access=access,
            expected=res.voltage, expected_text=f"{res.voltage:g} V", min=lo, max=hi,
            tolerance=f"±%{DEFAULT_TOLERANCE * 100:g} (direnç toleransı bilinmiyor)",
            condition="; ".join(res.conditions) or "Kart beslemeli", source=res.basis, refs=res.elements,
            note=res.expression)

    # 4. modelin beklenen ölçümleri
    for m in model_measurements:
        net = m.get("net")
        found = _ONE_VOLT.findall(str(m.get("expected") or ""))
        value = float(found[0].replace(",", ".").replace("−", "-")) if len(found) == 1 else None
        point, access = _point(dc, net) if net in dc.members else (None, "none")
        add(category="model", block_id=m.get("block_id"), net=net, point=point, access=access,
            measurement=None, expected=value, expected_text=m.get("expected"),
            unit="V" if value is not None else None, condition=m.get("condition"),
            source="model", note=m.get("basis"))

    for i, row in enumerate(rows, start=1):
        row["id"] = f"T{i:03d}"
    return rows


# --- dosyalar --------------------------------------------------------------------------------
def _cell_text(row: dict, key: str, decimal_comma: bool) -> str:
    v = row.get(key)
    if v is None:
        return ""
    if key == "category":
        return CATEGORY_LABELS.get(v, v)
    if key == "access":
        return ACCESS_LABELS.get(v, v)
    if isinstance(v, list):
        return ", ".join(map(str, v))
    if isinstance(v, float):
        text = f"{v:g}"
        return text.replace(".", ",") if decimal_comma else text
    return str(v)


def write_csv(rows: list[dict], path: Path) -> Path:
    """Excel'in Türkçe ayarlarıyla doğrudan açılır: UTF-8 BOM, ';' ayırıcı, ondalık virgül."""
    path = Path(path)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow([label for _, label in COLUMNS])
        for row in rows:
            w.writerow([_cell_text(row, k, True) for k, _ in COLUMNS])
    return path


def _col(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def write_xlsx(rows: list[dict], path: Path, sheet_name: str = "Test planı", columns=None, widths=None,
               wrap: bool = False) -> Path:
    """Ek kütüphane olmadan en küçük geçerli .xlsx (tek sayfa, kalın ve sabit başlık, sayılar sayı).
    ``columns``/``widths`` verilmezse test planı sütunları kullanılır (tasarım kontrolü kendi sütunlarını verir)."""
    path = Path(path)
    COLUMNS = columns or _PLAN_COLUMNS   # noqa: N806 - aşağıdaki kod bu adı kullanır
    widths = widths or [7, 16, 7, 18, 26, 18, 11, 10, 34, 6, 8, 8, 24, 40, 14, 22, 50]

    def cell(ref, value, style=0):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return f'<c r="{ref}" s="{style}"><v>{value}</v></c>'
        return f'<c r="{ref}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{escape(str(value))}</t></is></c>'

    lines = ['<row r="1">' + "".join(cell(f"{_col(i)}1", label, 1) for i, (_, label) in enumerate(COLUMNS)) + "</row>"]
    for n, row in enumerate(rows, start=2):
        cells = []
        for i, (key, _) in enumerate(COLUMNS):
            v = row.get(key)
            if v is None:
                continue
            value = v if isinstance(v, (int, float)) and not isinstance(v, bool) else _cell_text(row, key, False)
            cells.append(cell(f"{_col(i)}{n}", value, 2 if wrap else 0))
        lines.append(f'<row r="{n}">' + "".join(cells) + "</row>")
    cols = "".join(f'<col min="{i + 1}" max="{i + 1}" width="{w}" customWidth="1"/>' for i, w in enumerate(widths))
    last = f"{_col(len(COLUMNS) - 1)}{max(1, len(rows) + 1)}"
    sheet = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
             '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
             '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" '
             'state="frozen"/></sheetView></sheetViews>'
             f'<cols>{cols}</cols><sheetData>{"".join(lines)}</sheetData>'
             f'<autoFilter ref="A1:{last}"/></worksheet>')
    styles = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
              '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
              '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
              '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
              '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
              '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
              '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
              '<cellXfs count="3"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
              '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
              '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1">'
              '<alignment vertical="top" wrapText="1"/></xf></cellXfs>'
              '</styleSheet>')
    workbook = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                f'<sheets><sheet name="{escape(sheet_name)}" sheetId="1" r:id="rId1"/></sheets>'
                '<definedNames><definedName name="_xlnm._FilterDatabase" localSheetId="0" hidden="1">'
                f"'{escape(sheet_name)}'!$A$1:${_col(len(COLUMNS) - 1)}${max(1, len(rows) + 1)}"
                '</definedName></definedNames></workbook>')
    files = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            '</Types>'),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            '</Relationships>'),
        "xl/workbook.xml": workbook,
        "xl/_rels/workbook.xml.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            '</Relationships>'),
        "xl/worksheets/sheet1.xml": sheet,
        "xl/styles.xml": styles,
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content in files.items():
            z.writestr(name, content)
    return path


def write_test_plan(doc: dict, out_dir: Path, enabled: bool = True) -> list[Path]:
    """Kart bilgi JSON'undaki ``test_knowledge.test_plan`` listesini ``test_plan.xlsx`` ve ``test_plan.csv`` yazar.
    ``enabled`` kapalıysa (ayar: test planı oluşturulmasın) dosya yazılmaz; önceki çalıştırmadan kalanlar silinir."""
    from ..outnames import doc_tag
    out_dir = Path(out_dir)
    tag = doc_tag(doc)
    paths = [out_dir / f"{tag}_test_plan.xlsx", out_dir / f"{tag}_test_plan.csv"]
    if not enabled:
        for path in paths + [out_dir / "test_plan.xlsx", out_dir / "test_plan.csv"]:
            path.unlink(missing_ok=True)
        return []
    rows = doc.get("test_knowledge", {}).get("test_plan", [])
    return [write_xlsx(rows, paths[0]), write_csv(rows, paths[1])]
