"""Şematik analiz PDF raporu (kullanıcı isteği, 2026-12-24: "şematik analiz JSON'u bir de PDF çıktısı versin").

Kaynak analiz dosyasıdır (``merged_best.json`` ya da ``modelN.json``); analiz değişmez, model çağrılmaz. İçerik
(kullanıcı seçimi): kart özeti ve onaylı raylar, bloklar, bloklarının altında entegre / ayrık parça / konnektörler
(rol, beklenen çalışma, önemli özellikler, işlevi ya da kontrolü yazılmış pinler). Pasifler, test noktaları ve dizili
olmayan parçalar yazılmaz. Başlıklar rapor dili ayarına göre (``design_review.report_language``); model metinleri
analiz dosyasındaki gibidir. Yazım ``pdf_report.write_html_pdf`` ile.
"""
from __future__ import annotations

import html
from datetime import datetime
from pathlib import Path

from .lang import T, use_lang
from .netlist.classify import CONNECTOR, DISCRETE, IC

FILE_NAME = "schematic_analysis.pdf"
SHOWN_CATEGORIES = (IC, DISCRETE, CONNECTOR)
MAX_PINS = 40          # parça başına yazılan en çok pin (FPGA gibi büyük parçalarda)

SUMMARY_KEYS = [("executive", "Yönetici özeti", "Executive summary"),
                ("technical", "Teknik açıklama", "Technical description"),
                ("power_architecture", "Güç mimarisi", "Power architecture"),
                ("signal_chain", "Sinyal zinciri", "Signal chain"),
                ("interfaces", "Arayüzler", "Interfaces"),
                ("test_considerations", "Test değerlendirmesi", "Test considerations"),
                ("risks", "Riskler", "Risks")]
RAIL_TYPES = {"positive_supply": ("Pozitif besleme", "Positive supply"),
              "negative_supply": ("Negatif besleme", "Negative supply"),
              "ground": ("Ground", "Ground")}
CATEGORY_TITLES = {IC: ("Entegreler", "Integrated circuits"), DISCRETE: ("Ayrık parçalar", "Discrete parts"),
                   CONNECTOR: ("Konnektörler", "Connectors")}
IFACE_KINDS = [("inputs", "Girişler", "Inputs"), ("outputs", "Çıkışlar", "Outputs"),
               ("control", "Kontrol", "Control"), ("unknown", "Yönü belirsiz", "Direction unknown")]


def _natural(s: str):
    import re
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s or "")]


def _text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        return "; ".join(_text(x) for x in v if _text(x))
    if isinstance(v, dict):
        return "; ".join(f"{k}: {_text(x)}" for k, x in v.items() if _text(x))
    return " ".join(str(v).split())


def analysis_html(doc: dict) -> str:
    """Analiz belgesinin rapor HTML'i (o anki dilde; ``use_lang`` ile çağrılır)."""
    from .pdf_report import ACCENT, FONT, LIGHT, LINE, NAVY, tr_upper
    esc = html.escape
    meta = doc.get("meta") or {}
    comps = doc.get("components") or []
    blocks = doc.get("blocks") or []
    parts: list[str] = []

    def section(title: str) -> str:
        return (f"<table width='100%' cellpadding='7' cellspacing='0' style='margin-top:14px;margin-bottom:6px'>"
                f"<tr><td bgcolor='{NAVY}'><span style='color:#ffffff;font-size:13pt;font-weight:bold'>"
                f"{esc(title)}</span></td></tr></table>")

    def block_head(title: str) -> str:
        return (f"<table width='100%' cellpadding='6' cellspacing='0' style='margin-top:16px;margin-bottom:4px'><tr>"
                f"<td bgcolor='{ACCENT}' width='8'></td><td style='border-bottom:2px solid {ACCENT}'>"
                f"<span style='color:{ACCENT};font-size:12pt;font-weight:bold'>{esc(title)}</span></td></tr></table>")

    def group_head(title: str) -> str:
        return (f"<table width='100%' cellpadding='4' cellspacing='0' style='margin-top:8px;margin-bottom:2px'><tr>"
                f"<td width='5' bgcolor='{NAVY}'></td><td bgcolor='{LIGHT}'><span style='color:{NAVY};"
                f"font-size:10pt;font-weight:bold'>{esc(title)}</span></td></tr></table>")

    def label_line(label: str, text: str, indent: int = 0) -> str:
        return (f"<p style='margin-top:4px;margin-left:{indent}px'><span style='color:#7f8c8d;font-size:7.5pt;"
                f"font-weight:bold'>{esc(tr_upper(label))}</span><br>{esc(text)}</p>")

    def table(headers: list[str], rows: list[list[str]], widths: list[int] | None = None) -> str:
        head = "".join(f"<td bgcolor='{NAVY}'{f' width={w}%' if widths else ''}><span style='color:#ffffff;"
                       f"font-size:7.5pt;font-weight:bold'>{esc(h)}</span></td>"
                       for h, w in zip(headers, widths or [0] * len(headers)))
        body = "".join("<tr>" + "".join(f"<td bgcolor='{'#ffffff' if k % 2 else '#f7f9fb'}' "
                                         f"style='border-bottom:1px solid {LINE}'><span style='font-size:8pt'>"
                                         f"{esc(c)}</span></td>" for c in r) + "</tr>"
                       for k, r in enumerate(rows))
        return f"<table width='100%' cellpadding='3' cellspacing='0'><tr>{head}</tr>{body}</table>"

    # Kapak
    board = meta.get("board_name") or Path(str(meta.get("netlist_file") or "")).stem or T("Kart", "Board")
    model = meta.get("model") or {}
    source = (T("birleştirilmiş (merged_analiz.json)", "merged (merged_analiz.json)") if model.get("role") == "merged"
              else f"{model.get('id') or ''} {model.get('name') or ''}".strip())
    info = [T(f"Analiz: {source}", f"Analysis: {source}"),
            T(f"Oluşturulma: {meta.get('generated_at') or '-'}", f"Generated: {meta.get('generated_at') or '-'}"),
            T(f"Rapor: {datetime.now():%Y-%m-%d %H:%M}", f"Report: {datetime.now():%Y-%m-%d %H:%M}")]
    if meta.get("netlist_file"):
        info.append(f"Netlist: {Path(str(meta['netlist_file'])).name}")
    parts.append(f"<table width='100%' cellpadding='14' cellspacing='0'><tr><td bgcolor='{NAVY}'>"
                 f"<span style='color:#9fb7cf;font-size:8pt;font-weight:bold'>KARTAI · "
                 f"{T('ŞEMATİK ANALİZ RAPORU', 'SCHEMATIC ANALYSIS REPORT')}</span><br>"
                 f"<span style='color:#ffffff;font-size:20pt;font-weight:bold'>{esc(str(board))}</span><br>"
                 f"<span style='color:#c9d6e3;font-size:8pt'>" + "<br>".join(esc(x) for x in info)
                 + "</span></td></tr></table>")
    populated = [c for c in comps if c.get("populated", True)]
    cards = [(T("Parça", "Components"), meta.get("component_count", len(comps))),
             (T("Dizili değil", "Not populated"), meta.get("dnp_count", len(comps) - len(populated))),
             (T("Blok", "Blocks"), len(blocks)),
             (T("Entegre", "ICs"), sum(c.get("category") == IC for c in populated)),
             (T("Datasheet", "Datasheets"), meta.get("datasheet_count", 0)),
             (T("Ray", "Rails"), len(doc.get("verified_rails") or []))]
    cells = "".join(f"<td bgcolor='#ebf5fb' align='center' width='{100 // len(cards)}%'>"
                    f"<span style='color:{NAVY};font-size:18pt;font-weight:bold'>{esc(str(n))}</span><br>"
                    f"<span style='color:#34495e;font-size:7.5pt;font-weight:bold'>{esc(tr_upper(label))}</span></td>"
                    for label, n in cards)
    parts.append(f"<table width='100%' cellpadding='8' cellspacing='6' style='margin-top:8px'><tr>{cells}</tr></table>")
    if not meta.get("complete", True):
        parts.append("<p style='font-size:8pt;color:#a04000'>⚠ " + esc(T(
            "Analiz eksik: bazı bloklar üretilemedi.", "Incomplete analysis: some blocks could not be produced."))
            + "</p>")

    # Kart özeti
    bs = doc.get("board_summary") or {}
    parts.append(section(T("Kart özeti", "Board summary")))
    any_summary = False
    for key, tr, en in SUMMARY_KEYS:
        text = _text(bs.get(key))
        if text:
            any_summary = True
            parts.append(label_line(T(tr, en), text))
    if not any_summary:
        parts.append(f"<p>{esc(T('Analiz dosyasında kart özeti yok.', 'The analysis file has no board summary.'))}</p>")

    # Raylar
    rails = doc.get("verified_rails") or []
    parts.append(section(T("Besleme rayları", "Supply rails")))
    if rails:
        rows = []
        for r in sorted(rails, key=lambda r: (r.get("type") != "positive_supply", r.get("type") != "negative_supply",
                                              _natural(r.get("net", "")))):
            tr, en = RAIL_TYPES.get(r.get("type"), (r.get("type") or "-", r.get("type") or "-"))
            v = r.get("nominal_voltage")
            pins = r.get("ic_pins") or []
            rows.append([r.get("net", ""), T(tr, en) + (f" ({r['ground_kind']})" if r.get("ground_kind") else ""),
                         "-" if v is None else f"{v:g} V", str(r.get("ic_count", len(pins))),
                         ", ".join(pins[:12]) + (f" … (+{len(pins) - 12})" if len(pins) > 12 else "")])
        parts.append(table([T("Net", "Net"), T("Tür", "Type"), T("Gerilim", "Voltage"), T("Entegre", "ICs"),
                            T("Entegre pinleri", "IC pins")], rows, [18, 16, 10, 8, 48]))
    else:
        parts.append(f"<p>{esc(T('Onaylı ray yok.', 'No verified rails.'))}</p>")

    # Bloklar ve parçaları
    by_block: dict[str, list[dict]] = {}
    for c in populated:
        if c.get("category") in SHOWN_CATEGORIES:
            by_block.setdefault(c.get("block_id") or "", []).append(c)
    parts.append(section(T("Bloklar", "Blocks")))
    for b in blocks:
        bid = b.get("block_id", "")
        parts.append(block_head(f"{bid} · {b.get('name') or ''}".strip(" ·")))
        if b.get("status") == "failed":
            parts.append("<p style='color:#a04000'>⚠ " + esc(T("Bu blok üretilemedi.", "This block could not be produced."))
                         + "</p>")
        for key, tr, en in (("function", "İşlev", "Function"), ("summary", "Özet", "Summary"),
                            ("signal_flow", "Sinyal akışı", "Signal flow")):
            if _text(b.get(key)):
                parts.append(label_line(T(tr, en), _text(b.get(key))))
        rails_txt = ", ".join(list(b.get("supply_rails") or []) + list(b.get("ground") or []))
        if rails_txt:
            parts.append(label_line(T("Raylar", "Rails"), rails_txt))
        ifc = b.get("interfaces") or {}
        for key, tr, en in IFACE_KINDS:
            nets = [i.get("net", "") if isinstance(i, dict) else str(i) for i in ifc.get(key) or []]
            if nets:
                parts.append(label_line(T(tr, en), ", ".join(nets[:30]) + (f" … (+{len(nets) - 30})"
                                                                          if len(nets) > 30 else "")))
        members = b.get("components") or []
        if members:
            parts.append(label_line(T(f"Parçalar ({len(members)})", f"Components ({len(members)})"),
                                    ", ".join(sorted(members, key=_natural))))
        shown = by_block.pop(bid, [])
        for cat in SHOWN_CATEGORIES:
            items = sorted((c for c in shown if c.get("category") == cat), key=lambda c: _natural(c["refdes"]))
            if not items:
                continue
            parts.append(group_head(T(*CATEGORY_TITLES[cat])))
            parts += [_component_html(c, label_line) for c in items]
    rest = [c for lst in by_block.values() for c in lst]
    if rest:
        parts.append(block_head(T("Bloksuz parçalar", "Parts without a block")))
        parts += [_component_html(c, label_line) for c in sorted(rest, key=lambda c: _natural(c["refdes"]))]
    return f"<html><body style='font-family:{FONT};font-size:9pt;color:#1c2833'>" + "".join(parts) + "</body></html>"


def _component_html(c: dict, label_line) -> str:
    from .pdf_report import LINE, NAVY
    esc = html.escape
    ident = " · ".join(x for x in (c.get("type"), c.get("mpn"), c.get("value"), c.get("manufacturer")) if x)
    out = [f"<table width='100%' cellpadding='4' cellspacing='0' style='margin-top:8px'><tr>"
           f"<td width='3' bgcolor='{NAVY}'></td><td bgcolor='#e8eef4'><b>{esc(c['refdes'])}</b>"
           + (f" &nbsp;<span style='color:#555;font-size:8pt'>{esc(ident)}</span>" if ident else "")
           + ("" if c.get("datasheet_status") == "found" else
              f" &nbsp;<span style='color:#a04000;font-size:7.5pt'>{esc(T('datasheet yok', 'no datasheet'))}</span>")
           + "</td></tr></table>"]
    for key, tr, en in (("role", "Rol", "Role"), ("expected_operation", "Beklenen çalışma", "Expected operation"),
                        ("key_specs", "Önemli özellikler", "Key specs"), ("default_state", "Varsayılan durum",
                                                                          "Default state")):
        text = _text(c.get(key))
        if text:
            out.append(label_line(T(tr, en), text, 10))
    pins = [p for p in c.get("pins") or []
            if p.get("effective_function") or p.get("check_status") in ("mismatch", "unclear")]
    if pins:
        rows = []
        for p in sorted(pins, key=lambda p: _natural(str(p.get("pin"))))[:MAX_PINS]:
            name = p.get("datasheet_name") or ""
            what = _text(p.get("effective_function"))
            if p.get("check_status") in ("mismatch", "unclear"):
                chk = T("uyumsuz", "mismatch") if p["check_status"] == "mismatch" else T("belirsiz", "unclear")
                what = (what + " · " if what else "") + f"[{chk}] " + _text(p.get("check_note") or p.get("expected_connection"))
            rows.append(f"<tr><td style='border-bottom:1px solid {LINE}' width='16%'><span style='font-size:8pt'>"
                        f"<b>{esc(str(p.get('pin')))}</b> {esc(name)}</span></td>"
                        f"<td style='border-bottom:1px solid {LINE}' width='22%'><span style='font-size:8pt'>"
                        f"{esc(str(p.get('net') or ''))}</span></td>"
                        f"<td style='border-bottom:1px solid {LINE}'><span style='font-size:8pt'>{esc(what)}</span></td></tr>")
        more = len(pins) - MAX_PINS
        out.append("<p style='margin-top:4px;margin-left:10px'><span style='color:#7f8c8d;font-size:7.5pt;"
                   f"font-weight:bold'>{esc(T('ÖNEMLİ PİNLER', 'KEY PINS'))}</span></p>"
                   f"<table width='100%' cellpadding='2' cellspacing='0' style='margin-left:10px'>{''.join(rows)}</table>"
                   + (f"<p style='font-size:7.5pt;color:#7f8c8d;margin-left:10px'>"
                      f"{esc(T(f'… ve {more} pin daha', f'… and {more} more pins'))}</p>" if more > 0 else ""))
    return "".join(out)


def write_analysis_pdf(doc: dict, path: Path, lang: str = "en") -> Path:
    """Şematik analiz PDF'ini yazar (QGuiApplication gerekir; yoksa oluşturulur; ana iş parçacığında çağrılır)."""
    from .pdf_report import write_html_pdf
    with use_lang(lang):
        text = analysis_html(doc)
        meta = doc.get("meta") or {}
        board = meta.get("board_name") or Path(str(meta.get("netlist_file") or "")).stem or ""
        return write_html_pdf(text, {}, Path(path), T("Şematik analiz", "Schematic analysis") + f" · {board}",
                              f"KARTAI · {T('Şematik analiz', 'Schematic analysis')} · {board}",
                              T("Yorumlar model çıktısıdır; bağlantılar netlist'ten gelir.",
                                "Interpretations are model outputs; connections come from the netlist."), lang)


__all__ = ["FILE_NAME", "analysis_html", "write_analysis_pdf"]
