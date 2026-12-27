"""Çok sayfalı Excel yazıcı — openpyxl varsa biçimli, yoksa standart kütüphaneyle
en küçük geçerli xlsx (satır içi metin, kaydırma stili).

    yaz(yol, [Sayfa("Kontrol Listesi", satirlar, genislik=[8, 30, …],
                    renk_sutunu=3, renkler={"Uygun": "C6EFCE"})])
"""
from __future__ import annotations

import zipfile
from dataclasses import dataclass, field
from xml.sax.saxutils import escape


@dataclass
class Sayfa:
    ad: str
    satirlar: list[list]
    genislik: list[int] = field(default_factory=list)
    renk_sutunu: int | None = None
    renkler: dict[str, str] = field(default_factory=dict)
    sabitle: str | None = "B2"


def yaz(yol: str, sayfalar: list[Sayfa]) -> str:
    try:
        import openpyxl  # noqa: F401
    except ImportError:
        _duz(yol, sayfalar)
        return yol
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    wb = Workbook()
    wb.remove(wb.active)
    for sf in sayfalar:
        ws = wb.create_sheet(sf.ad[:31])
        for r in sf.satirlar:
            ws.append(["" if v is None else v for v in r])
        for i, w in enumerate(sf.genislik):
            ws.column_dimensions[get_column_letter(i + 1)].width = w
        if ws.max_row:
            for c in ws[1]:
                c.font = Font(bold=True)
                c.fill = PatternFill("solid", fgColor="DDEBF7")
        for row in ws.iter_rows(min_row=2):
            for c in row:
                c.alignment = Alignment(wrap_text=True, vertical="top")
            if sf.renk_sutunu is not None and sf.renk_sutunu < len(row):
                renk = sf.renkler.get(str(row[sf.renk_sutunu].value))
                if renk:
                    row[sf.renk_sutunu].fill = PatternFill("solid", fgColor=renk)
        if sf.sabitle and ws.max_row > 1:
            ws.freeze_panes = sf.sabitle
        if ws.max_row > 1:
            ws.auto_filter.ref = ws.dimensions
    wb.save(yol)
    return yol


def _kol(i: int) -> str:
    s, i = "", i + 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _duz(yol: str, sayfalar: list[Sayfa]) -> None:
    ct = ['<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="xml" ContentType="application/xml"/>'
          '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
          '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>']
    wb = ['<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
          'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>']
    rels = ['<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">']
    dosyalar = {}
    for i, sf in enumerate(sayfalar, 1):
        ct.append(f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
                  'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>')
        wb.append(f'<sheet name="{escape(sf.ad[:31])}" sheetId="{i}" r:id="rId{i}"/>')
        rels.append(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
                    f'Target="worksheets/sheet{i}.xml"/>')
        x = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
             '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>']
        for ri, r in enumerate(sf.satirlar, 1):
            x.append(f'<row r="{ri}">')
            for ci, v in enumerate(r):
                t = escape("" if v is None else str(v))
                x.append(f'<c r="{_kol(ci)}{ri}" t="inlineStr" s="1"><is><t xml:space="preserve">{t}</t></is></c>')
            x.append("</row>")
        x.append("</sheetData></worksheet>")
        dosyalar[f"xl/worksheets/sheet{i}.xml"] = "".join(x)
    n = len(sayfalar)
    rels.append(f'<Relationship Id="rId{n + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
                'Target="styles.xml"/></Relationships>')
    ct.append("</Types>")
    wb.append("</sheets></workbook>")
    with zipfile.ZipFile(yol, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "".join(ct))
        z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
                   'Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/workbook.xml", "".join(wb))
        z.writestr("xl/_rels/workbook.xml.rels", "".join(rels))
        z.writestr("xl/styles.xml", '<?xml version="1.0" encoding="UTF-8"?><styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                   '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
                   '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
                   '<borders count="1"><border/></borders><cellStyleXfs count="1"><xf/></cellStyleXfs>'
                   '<cellXfs count="2"><xf/><xf applyAlignment="1"><alignment wrapText="1" vertical="top"/></xf></cellXfs></styleSheet>')
        for ad, icerik in dosyalar.items():
            z.writestr(ad, icerik)


def oku(yol: str) -> list[list[str]]:
    """İlk sayfanın satırları (CSV de kabul eder)."""
    from .ariza_olcum import _csv_satirlar, _xlsx_satirlar
    return _xlsx_satirlar(yol) if yol.lower().endswith((".xlsx", ".xlsm")) else _csv_satirlar(yol)


def kararlar_oku(yol: str, kimlik_sutunu=("kimlik", "madde kimliği", "id"),
                 karar_sutunu=("mühendis kararı", "karar"), not_sutunu=("mühendis notu", "karar notu", "not")) -> dict:
    """Mühendisin doldurduğu Excel/CSV'den kararlar: {kimlik: {"karar", "not"}}.
    Karar sütunu boş satırlar alınmaz."""
    rows = oku(yol)
    if not rows:
        return {}
    bas = [str(x).strip().lower() for x in rows[0]]

    def sutun(adlar):
        for a in adlar:
            for i, b in enumerate(bas):
                if b == a:
                    return i
        for a in adlar:
            for i, b in enumerate(bas):
                if a in b:
                    return i
        return None
    ik, ka, no = sutun(kimlik_sutunu), sutun(karar_sutunu), sutun(not_sutunu)
    if ik is None or ka is None:
        return {}
    out = {}
    for r in rows[1:]:
        k = str(r[ik]).strip() if ik < len(r) else ""
        karar = str(r[ka]).strip() if ka < len(r) else ""
        if k and karar:
            out[k] = {"karar": karar, "not": (str(r[no]).strip() if no is not None and no < len(r) else "")}
    return out
