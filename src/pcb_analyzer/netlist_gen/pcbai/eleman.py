"""Eleman ve düğüm analizi — her pasif/ayrık elemanın elektriksel durumu,
hesabıyla birlikte.

``analyze_elemanlar`` → ``board.analysis['eleman_analizi']``: kart üzerindeki
her direnç, kondansatör, bobin, ferrit, diyot (zener, Schottky, TVS, LED),
BJT, MOSFET, trafo, sigorta ve kristal için türüne özgü analiz:

* **Direnç**: üzerindeki gerilim, akım, güç; kılıf güç sınırına oranı.
* **Kondansatör**: DC çalışma gerilimi, gerilim değeri ve payı, dielektrik
  (X5R/X7R sınıf-II'de DC bias ile kapasite düşer), depolanan yük/enerji,
  seri dirençle RC zaman sabiti ve kesim frekansı.
* **Bobin / ferrit / sigorta**: taşıdığı DC akım (aşağı akış rail yükü),
  DCR düşümü ve kaybı, akım/doyma değerine oranı, ferrit empedansı.
* **Diyot**: iletim/kesim, ileri gerilim, akım, güç, ters gerilim ve VRRM
  payı. **Zener**: Vz, seri dirençten akım ve güç, regülasyon koşulu.
  **TVS**: çalışma gerilimine (VRWM) karşı hat gerilimi. **LED**: akım ve güç.
* **BJT**: çalışma bölgesi, VBE, IB, IC, gereken hFE.
* **MOSFET**: sürme gerilimi VGS, eşik (VGS(th)) ve RDS(on) koşuluna göre
  tam iletim, VDS değerine karşı en yüksek drain gerilimi, kayıp.
* **Trafo**: sargılar (pin grupları), oran (değer metninden).
* **Kristal**: frekans, yük kondansatörlerinden etkin yük kapasitesi.

``dugum_analizi(board, net)``: bir düğümün gerilimi ve hesabı — bağlı her
dalın akımı (KCL tablosu), Thevenin eşdeğeri, bölücü formülü, düğümü okuyan
entegre pinlerinin veri sayfası eşiğine göre payı.

İlke: değerler BOM metninden, IC veritabanı kaydından ve DC çözümden gelir.
Olmayan değer "veri yok" kalır; varsayım (diyot ileri gerilimi modeli, kaçak
kapasite) açıkça yazılır.
"""
from __future__ import annotations

import re

from .classify import is_ic, is_zener
from .model import Board, Component
from .topology import parse_c, parse_r

_TVS = re.compile(r"TVS|ESD|SMBJ|SMAJ|SMCJ|P6KE|1\.5KE|PESD|TPD\d|USBLC|SP0\d|PRTR|ESDA", re.I)
_SCHOTTKY = re.compile(r"schottky|^SS\d|^BAT\d|^MBR|^SB\d|^B[0-9]{3}|^STPS|^RB\d|^PMEG|^SK\d",
                       re.I)
_DIELEKTRIK = re.compile(r"\b(C0G|NP0|COG|X5R|X6S|X7R|X7S|X8R|Y5V|Z5U)\b", re.I)
_TUR_C = re.compile(r"tantal|elektrolit|electrolytic|polimer|polymer|film", re.I)
_V = r"(\d+(?:[.,]\d+)?)\s*V(?![a-zA-Z])"
_SAYI = r"(\d+(?:[.,]\d+)?)"

ASSUMPTIONS = [
    "DC çalışma noktası düğüm analizinden (simulation): entegre pinleri yüksek "
    "empedans, diyot sabit ileri gerilim modeli (Si 0.7 V, Schottky 0.3 V, LED 2.0 V)",
    "eleman değerleri (gerilim/akım/güç sınırları, RDS(on), VGS(th), Vz…) yalnız BOM "
    "metninden ve IC veritabanı kaydından; yoksa 'veri yok'",
    "bobin/ferrit akımı, besledikleri rail'in bilinen statik yükünden (veri sayfası "
    "tüketimi + pasif yollar); anahtarlamalı akım dalgalanması ayrıca belirtilir",
]


def _f(x: float | None, birim: str = "") -> str:
    """SI önekli sayı: 0.0459 mA → 45.9 µA."""
    if x is None:
        return "—"
    if x == 0:
        return f"0 {birim}".strip()
    ax = abs(x)
    for carpan, onek in ((1e9, "G"), (1e6, "M"), (1e3, "k"), (1, ""), (1e-3, "m"),
                         (1e-6, "µ"), (1e-9, "n"), (1e-12, "p")):
        if ax >= carpan * 0.9995:
            return f"{x / carpan:.4g} {onek}{birim}".strip()
    return f"{x:.3g} {birim}".strip()


def _sayi(t: str) -> float:
    return float(t.replace(",", "."))


# ------------------------------------------------------------ veri kaynakları
class _Veri:
    def __init__(self, board: Board):
        self.b = board
        sim = board.analysis.get("simulation") or {}
        self.op = {o["refdes"]: o for o in sim.get("component_op") or []}
        self.v: dict[str, float] = {}
        # simülasyon düğüm gerilimleri (dc_nodes / net_voltages) taban; net_values üstüne yazar
        for anahtar in ("dc_nodes", "net_voltages"):
            kay = sim.get(anahtar)
            if isinstance(kay, dict):
                for n, x in kay.items():
                    val = x.get("voltage") if isinstance(x, dict) else x
                    if isinstance(val, (int, float)):
                        self.v.setdefault(n, float(val))
            elif isinstance(kay, list):
                for x in kay:
                    if isinstance(x, dict) and isinstance(x.get("voltage"), (int, float)) and x.get("net"):
                        self.v.setdefault(x["net"], float(x["voltage"]))
        for n, e in ((board.analysis.get("net_values") or {}).get("by_net") or {}).items():
            if isinstance(e, dict) and e.get("voltage") is not None:
                self.v[n] = float(e["voltage"])
        for r in (board.analysis.get("power_tree") or {}).get("rails", []):
            if r.get("voltage") is not None:
                self.v.setdefault(r["net"], float(r["voltage"]))
        self.ground = {n for n, x in board.nets.items() if x.net_class == "ground"}
        for n in self.ground:
            self.v[n] = 0.0
        self.power = {n for n, x in board.nets.items() if x.net_class == "power"}
        self.pt_edges = (board.analysis.get("power_tree") or {}).get("edges") or []
        self.stages = {s["refdes"]: s for s in
                       (board.analysis.get("transistors") or {}).get("stages", [])}
        self.diss = {d["refdes"]: d for d in
                     (board.analysis.get("net_values") or {}).get("dissipation") or []}
        self._icdb = None
        self._kayit: dict[str, dict] = {}

    def iki_uclu(self, net: str) -> list:
        """Nete bağlı iki uçlu elemanlar (indeksli; büyük kartta O(n²) taramayı önler)."""
        if not hasattr(self, "_iki"):
            self._iki: dict[str, list] = {}
            for c in self.b.components.values():
                ns = c.connected_nets()
                if len(ns) == 2:
                    for x in ns:
                        self._iki.setdefault(x, []).append(c)
        return self._iki.get(net, [])

    def metin(self, comp: Component) -> str:
        """Elemanın kendi değer/açıklama metni (BOM) + IC veritabanı teknik özellikleri."""
        parca = [x for x in (comp.value, comp.extra.get("ham_deger"), comp.description,
                             comp.part_number, comp.manufacturer_pn, comp.footprint) if x]
        rec = self.kayit(comp)
        ts = rec.get("teknik_ozellikler") if isinstance(rec, dict) else None
        if isinstance(ts, dict):
            parca += [f"{k}: {v}" for k, v in ts.items()]
        elif isinstance(ts, list):
            parca += [str(x) for x in ts]
        if rec.get("summary"):
            parca.append(str(rec["summary"]))
        return " | ".join(parca)

    def kayit(self, comp: Component) -> dict:
        if comp.refdes in self._kayit:
            return self._kayit[comp.refdes]
        rec: dict = {}
        for key in (comp.manufacturer_pn, comp.part_number):
            if not key:
                continue
            know = self.b.ic_knowledge.get(key)
            if know:
                rec = know
                break
            if self._icdb is None:
                try:
                    from .knowledge.icdb import ICDatabase
                    self._icdb = ICDatabase()
                except Exception:  # noqa: BLE001
                    self._icdb = False
            r = self._icdb.get(key) if self._icdb else None
            # aile eşleşmesi ('2N7002' → '2N7002K-T1-E3'): yalnız paket eki / tek
            # varyant harfi farkı; kullanılır ama düşük güvenli ve notlu
            if r and r.get("matched_by") in ("birebir", "alias", "aile-eşleşmesi") \
                    and r.get("source") != "llm":
                from .knowledge.icdb import ICDatabase
                rec = ICDatabase.to_info(r)
                rec["teknik_ozellikler"] = r.get("teknik_ozellikler") or rec.get(
                    "teknik_ozellikler")
                if r.get("matched_by") == "aile-eşleşmesi":
                    rec["eslesme_notu"] = r.get("eslesme_notu") or \
                        f"aile eşleşmesi: {key} → {r.get('part_number')}"
                break
        self._kayit[comp.refdes] = rec
        return rec

    def ray_yuku_ma(self, ray: str) -> float | None:
        ic = next((r for r in (self.b.analysis.get("electrical") or {}).get("rail_budget") or []
                   if r.get("net") == ray), None)
        pas = next((r for r in (self.b.analysis.get("net_values") or {}).get("rails") or []
                    if r.get("net") == ray), None)
        i_ic = (ic or {}).get("i_max_total_ma") or (ic or {}).get("i_typ_total_ma")
        i_pas = (pas or {}).get("i_static_ma")
        if i_ic is None and i_pas is None:
            return None
        return (i_ic or 0.0) + (i_pas or 0.0)


def _ara(metin: str, kalip: str) -> float | None:
    m = re.search(kalip, metin, re.I)
    return _sayi(m.group(1)) if m else None


def _iki_uc(comp: Component) -> list[str]:
    return comp.connected_nets()


# ------------------------------------------------------------ türler
def _direnc(d: _Veri, c: Component) -> dict:
    op = d.op.get(c.refdes) or {}
    r = parse_r(c.value)
    e: dict = {"tur": "direnç", "deger_ohm": r}
    if op.get("v_drop") is not None and op.get("i_ma") is not None:
        dv, i = op["v_drop"], op["i_ma"] * 1e-3
        p = op.get("p_mw")
        e.update({"v": dv, "i_a": i, "p_w": (p or 0) * 1e-3})
        e["hesap"] = [f"I = ΔV / R = {_f(dv, 'V')} / {_f(r, 'Ω')} = {_f(i, 'A')}",
                      f"P = I²·R = {_f((p or 0) * 1e-3, 'W')}"]
    elif r is not None and r <= 0.1 and r > 0:
        e["not"] = "şönt: DC çözümde akımı yük akımına bağlı (statik çözümde bilinmiyor)"
    dd = d.diss.get(c.refdes)
    from .netvalues import package_power_mw
    sinir, kilif = package_power_mw(c.footprint)
    if sinir is None:
        m = re.search(r"(\d+)\s*/\s*(\d+)\s*W|(\d+(?:[.,]\d+)?)\s*W\b", d.metin(c))
        if m:
            sinir = (int(m.group(1)) / int(m.group(2)) if m.group(1) else _sayi(m.group(3))) * 1e3
            kilif = "BOM güç değeri"
    if sinir and e.get("p_w") is not None:
        oran = e["p_w"] * 1e3 / sinir
        e["guc_siniri_w"] = sinir * 1e-3
        e["guc_orani"] = round(oran, 4)
        e["hesap"].append(f"güç oranı = {_f(e['p_w'], 'W')} / {_f(sinir * 1e-3, 'W')} ({kilif}) "
                          f"= %{oran * 100:.3g}" + (" — SINIR AŞILIYOR" if oran > 1 else
                                                    " — %70 üstü, pay az" if oran > 0.7 else ""))
    elif dd:
        e["guc_orani"] = dd.get("utilization")
    tol = re.search(r"(\d+(?:[.,]\d+)?)\s*%", d.metin(c))
    if tol:
        e["tolerans_yuzde"] = _sayi(tol.group(1))
    return e


def _kondansator(d: _Veri, c: Component) -> dict:
    cv = parse_c(c.value)
    metin = d.metin(c)
    e: dict = {"tur": "kondansatör", "deger_f": cv}
    ns = _iki_uc(c)
    vs = [d.v.get(n) for n in ns]
    if len(ns) == 2 and None not in vs:
        vdc = abs(vs[0] - vs[1])
        e["v_dc"] = vdc
        if cv:
            e["hesap"] = [f"Q = C·V = {_f(cv, 'F')} · {_f(vdc, 'V')} = {_f(cv * vdc, 'C')}",
                          f"E = ½·C·V² = {_f(0.5 * cv * vdc ** 2, 'J')}"]
    # '_' önde olabilir ('C_1u_16V_0402'); bkz. tasarim_dogrulama._C_V
    vr = _ara(metin.replace("µ", "u"), r"(?<![A-Za-z0-9.])" + _V)
    if vr is not None and vr >= 1:
        e["gerilim_degeri_v"] = vr
        if e.get("v_dc") is not None:
            oran = e["v_dc"] / vr
            e["gerilim_orani"] = round(oran, 3)
            e.setdefault("hesap", []).append(
                f"gerilim payı = {_f(e['v_dc'], 'V')} / {_f(vr, 'V')} = %{oran * 100:.3g}"
                + (" — DEĞER AŞILIYOR" if oran > 1 else " — %50 üstü (seramikte DC bias, "
                   "elektrolitte ömür)" if oran > 0.5 else ""))
    else:
        e["gerilim_degeri_v"] = None
    m = _DIELEKTRIK.search(metin)
    if m:
        die = m.group(1).upper().replace("COG", "C0G")
        e["dielektrik"] = die
        if die in ("X5R", "X6S", "X7R", "X7S", "X8R", "Y5V", "Z5U"):
            e["not"] = (f"{die} sınıf-II seramik: DC gerilim altında etkin kapasite "
                        "düşer (DC bias); değer veri sayfası eğrisinden okunmalı")
    else:
        t = _TUR_C.search(metin)
        if t:
            e["dielektrik"] = t.group(0).lower()
    # RC: rolü RC filtre ise ya da düğümde tek seri direnç varsa
    rol = c.role or ""
    fc = re.search(r"fc≈([\d.]+\s*\w*Hz)", rol)
    if fc:
        e["kesim_frekansi"] = fc.group(1)
    for n in ns:
        if n in d.ground or n in d.power:
            continue
        rler = [x for x in d.iki_uclu(n) if x.type == "Resistor"]
        if len(rler) == 1 and cv:
            rv = parse_r(rler[0].value)
            if rv:
                tau = rv * cv
                e["rc"] = {"direnc": rler[0].refdes, "tau_s": tau,
                           "fc_hz": 1 / (2 * 3.141592653589793 * tau)}
                e.setdefault("hesap", []).append(
                    f"τ = R·C = {_f(rv, 'Ω')} · {_f(cv, 'F')} = {_f(tau, 's')}; "
                    f"fc = 1/(2π·R·C) = {_f(e['rc']['fc_hz'], 'Hz')}")
    return e


def _seri_akim(d: _Veri, c: Component) -> tuple[float | None, str | None]:
    """Rail yolundaki seri elemanın (bobin/ferrit/sigorta) DC akımı."""
    kenar = next((x for x in d.pt_edges if x.get("via") == c.refdes), None)
    if kenar:
        i = d.ray_yuku_ma(kenar.get("to"))
        if i is not None:
            return i * 1e-3, f"{kenar.get('to')} rail'inin bilinen yükü"
    return None, None


def _bobin(d: _Veri, c: Component) -> dict:
    metin = d.metin(c)
    tur = {"Inductor": "bobin", "FerriteBead": "ferrit", "Fuse": "sigorta"}[c.type]
    e: dict = {"tur": tur}
    if c.type == "Inductor":
        lv = re.search(_SAYI + r"\s*(n|u|µ|m)H\b", c.value or "")
        if lv:
            e["deger_h"] = _sayi(lv.group(1)) * {"n": 1e-9, "u": 1e-6, "µ": 1e-6,
                                                  "m": 1e-3}[lv.group(2)]
    if c.type == "FerriteBead":
        z = re.search(_SAYI + r"\s*(?:R|Ω|ohm)\s*@\s*" + _SAYI + r"\s*(k|M|G)?Hz", metin, re.I)
        if z:
            e["empedans"] = {"ohm": _sayi(z.group(1)),
                             "frekans_hz": _sayi(z.group(2)) * {"k": 1e3, "M": 1e6, "G": 1e9,
                                                                None: 1}[z.group(3)]}
    i_a, kaynak = _seri_akim(d, c)
    if i_a is not None:
        e["i_dc_a"] = i_a
        e["akim_kaynagi"] = kaynak
    dcr = _ara(metin, r"DCR[^0-9]{0,12}" + _SAYI + r"\s*(?:m?Ω|mohm)")
    if dcr is not None and re.search(r"DCR[^0-9]{0,12}[\d.,]+\s*m", metin, re.I):
        dcr *= 1e-3
    if dcr is not None:
        e["dcr_ohm"] = dcr
    isat = _ara(metin, r"(?:I_?sat|doyma|saturation)[^0-9]{0,15}" + _SAYI + r"\s*A")
    irat = _ara(metin, r"(?:I_?rms|I_?rated|anma akım\w*|rated current)[^0-9]{0,15}" + _SAYI
                + r"\s*A") or _ara(c.value or "", r"(?<![\d.])" + _SAYI + r"\s*A\b")
    if isat:
        e["doyma_akimi_a"] = isat
    if irat:
        e["anma_akimi_a"] = irat
    h = []
    if i_a is not None:
        if dcr is not None:
            h.append(f"DCR düşümü = I·DCR = {_f(i_a, 'A')} · {_f(dcr, 'Ω')} = {_f(i_a * dcr, 'V')}; "
                     f"kayıp = I²·DCR = {_f(i_a ** 2 * dcr, 'W')}")
        for ad, sinir in (("doyma", isat), ("anma", irat)):
            if sinir:
                h.append(f"{ad} akımı payı = {_f(i_a, 'A')} / {_f(sinir, 'A')} = "
                         f"%{i_a / sinir * 100:.3g}" + (" — SINIR AŞILIYOR" if i_a > sinir else ""))
    if c.type == "Inductor" and (c.role or "").startswith("anahtarlamalı regülatör bobini"):
        h.append("akım dalgalanması ΔI = (VIN − VOUT)·D / (L·fSW), D = VOUT/VIN (buck); "
                 "fSW regülatör veri sayfasından")
    if h:
        e["hesap"] = h
    return e


def _diyot(d: _Veri, c: Component) -> dict:
    op = d.op.get(c.refdes) or {}
    metin = d.metin(c)
    pn = " ".join(x for x in (c.manufacturer_pn, c.part_number, c.value) if x)
    if "LED" in (c.value or "").upper() or c.type == "LED":
        alt = "LED"
    elif is_zener(c):
        alt = "zener"
    elif _TVS.search(metin):
        alt = "TVS"
    elif _SCHOTTKY.search(pn) or re.search(r"schottky", metin, re.I):
        alt = "Schottky"
    else:
        alt = "doğrultucu/sinyal"
    e: dict = {"tur": "diyot", "alt_tur": alt, "durum": op.get("state"),
               "vf_model_v": op.get("vf"), "i_a": (op.get("i_ma") or 0) * 1e-3}
    anot = next((p.net for p in c.pins if (p.name or "").upper() in ("A", "ANODE")), None)
    katot = next((p.net for p in c.pins if (p.name or "").upper() in ("K", "C", "CATHODE")), None)
    h = []
    if e["i_a"] and op.get("vf"):
        e["p_w"] = e["i_a"] * op["vf"]
        h.append(f"P = VF·IF = {_f(op['vf'], 'V')} · {_f(e['i_a'], 'A')} = {_f(e['p_w'], 'W')}")
    if anot and katot and anot in d.v and katot in d.v:
        vr = d.v[katot] - d.v[anot]
        if vr > 0:
            e["ters_gerilim_v"] = vr
            vrrm = _ara(metin, r"V_?(?:RRM|R\b|RWM|BR)[^0-9]{0,15}" + _V)
            if vrrm:
                e["vrrm_v"] = vrrm
                h.append(f"ters gerilim payı = {_f(vr, 'V')} / {_f(vrrm, 'V')} = %{vr / vrrm * 100:.3g}"
                         + (" — SINIR AŞILIYOR" if vr > vrrm else ""))
    if alt == "zener":
        vz = _ara(pn, r"[A-Z]\d*?C?(\d+)V(\d+)") if re.search(r"\d+V\d+", pn) else None
        m = re.search(r"(\d+)V(\d+)", pn)
        vz = float(f"{m.group(1)}.{m.group(2)}") if m else _ara(metin, r"V_?Z[^0-9]{0,10}" + _V) \
            or _ara(c.value or "", _V)
        if vz:
            e["vz_v"] = vz
            k = katot if katot and katot not in d.ground else next(
                (n for n in _iki_uc(c) if n not in d.ground), None)
            seri = [x for x in d.iki_uclu(k) if x.type == "Resistor"] if k else []
            for r in seri:
                besl = next(n for n in r.connected_nets() if n != k)
                vin, rv = d.v.get(besl), parse_r(r.value)
                if vin is None or not rv:
                    continue
                if vin > vz:
                    iz = (vin - vz) / rv
                    e["zener_akimi_a"] = iz
                    e["zener_gucu_w"] = iz * vz
                    h.append(f"Iz ≤ (VIN − VZ)/R = ({_f(vin, 'V')} − {_f(vz, 'V')}) / {_f(rv, 'Ω')} "
                             f"= {_f(iz, 'A')} (yük akımı bunu azaltır); PZ = VZ·IZ = {_f(iz * vz, 'W')}")
                    pz = _ara(metin, r"(?:P_?tot|P_?Z|P_?D)[^0-9]{0,10}" + _SAYI + r"\s*(m?W)")
                    if pz:
                        m2 = re.search(r"(?:P_?tot|P_?Z|P_?D)[^0-9]{0,10}[\d.,]+\s*(m?W)", metin, re.I)
                        pzw = pz * (1e-3 if m2 and m2.group(1).lower() == "mw" else 1)
                        h.append(f"güç payı = {_f(iz * vz, 'W')} / {_f(pzw, 'W')} = "
                                 f"%{iz * vz / pzw * 100:.3g}")
                else:
                    h.append(f"VIN ({_f(vin, 'V')}) ≤ VZ ({_f(vz, 'V')}) → zener iletmez, "
                             "regülasyon/kenetleme yok")
                break
    if alt == "TVS":
        vrwm = _ara(metin, r"V_?RWM[^0-9]{0,10}" + _V) or _ara(metin, r"V_?R\b[^0-9]{0,10}" + _V)
        hat = next((n for n in _iki_uc(c) if n not in d.ground), None)
        if vrwm and hat in d.v:
            e["vrwm_v"] = vrwm
            h.append(f"hat gerilimi {_f(d.v[hat], 'V')} " + ("< VRWM " if d.v[hat] < vrwm else
                     "≥ VRWM ") + f"{_f(vrwm, 'V')}" + ("" if d.v[hat] < vrwm else
                                                          " — normal çalışmada TVS iletir!"))
    if op.get("note"):
        e["not"] = op["note"]
    if h:
        e["hesap"] = h
    return e


def _transistor(d: _Veri, c: Component) -> dict:
    st = d.stages.get(c.refdes) or {}
    metin = d.metin(c)
    fet = st.get("technology") == "fet" or st.get("polarity") in ("nmos", "pmos")
    e: dict = {"tur": "MOSFET" if fet else ("BJT" if st.get("technology") == "bjt" else "transistör"),
               "kutup": st.get("polarity"), "kat": st.get("label"),
               "uclar": {k: v.get("net") for k, v in (st.get("terminals") or {}).items()}}
    op = st.get("operating_point") or {}
    h = []
    term = st.get("terminals") or {}
    load_net = (term.get("load") or {}).get("net")
    com_net = (term.get("com") or {}).get("net")
    yuk = st.get("load") or {}
    vmax = None
    if yuk.get("to") in d.v:
        vmax = abs(d.v[yuk["to"]] - d.v.get(com_net, 0.0))
    elif load_net in d.v:
        vmax = abs(d.v[load_net] - d.v.get(com_net, 0.0))
    if fet:
        vds = _ara(metin, r"V_?DS\w*[^0-9]{0,20}" + _V)
        vth = re.search(r"V_?GS\s*\(?th\)?[^0-9]{0,20}" + _SAYI + r"(?:\s*[–-]\s*" + _SAYI + r")?\s*V",
                        metin, re.I)
        rds = re.search(r"R_?DS\s*\(?on\)?[^0-9]{0,25}" + _SAYI + r"\s*(m?Ω|mohm|ohm)", metin, re.I)
        # kayıttan yapılandırılmış MOSFET sınırları (min/tip/maks ayrı; RDS(on) koşullu)
        from .dsnot import mosfet_parametreleri
        mp = mosfet_parametreleri(d.kayit(c))
        th = mp.get("vgs_th") or {}
        rds_ler = sorted(mp.get("rds_on") or [], key=lambda x: x.get("vgs") or 0)
        if mp.get("vds_maks_v"):
            vds = mp["vds_maks_v"]
        if d.kayit(c).get("eslesme_notu"):
            e["kayit_notu"] = d.kayit(c)["eslesme_notu"]
        if vds:
            e["vds_degeri_v"] = vds
        if th.get("max") is not None or th.get("min") is not None:
            e["vgs_th_v"] = [x for x in (th.get("min"), th.get("max")) if x is not None]
            vth = True
        elif vth:
            e["vgs_th_v"] = [_sayi(vth.group(1))] + ([_sayi(vth.group(2))] if vth.group(2) else [])
        if rds_ler:
            rds = True
        elif rds:
            e["rds_on_ohm"] = _sayi(rds.group(1)) * (1e-3 if rds.group(2).lower().startswith("m")
                                                     else 1)
        # sürme gerilimi: sürücü pininin beslemesi (lojik yüksek)
        vg = None
        drv = st.get("drive_net")
        if str(st.get("config", "")).startswith("half_bridge"):
            e["surme_kaynagi"] = (f"gate sürücü entegresi {st.get('driver') or ''}: VGS, sürücünün "
                                  "gate besleme (GVDD) / bootstrap gerilimiyle belirlenir — veri "
                                  "sayfasındaki gate sürme gerilimine bakın").strip()
            drv = None
        if drv:
            for r, pn in (d.b.net(drv).connections if d.b.net(drv) else []):
                ic = d.b.components.get(r)
                if ic is not None and is_ic(ic):
                    besl = [d.v[p.net] for p in ic.pins if p.net in d.power and p.net in d.v
                            and (p.pintype or "") == "power_in"]
                    if len(set(besl)) > 1:
                        e["surme_kaynagi"] = (f"{r} birden çok beslemeli; çıkış seviyesi pinin "
                                              "G/Ç beslemesine bağlı (veri sayfası)")
                        break
                    if besl:
                        vg = max(besl)
                        e["surme_kaynagi"] = f"{r} besleme {vg:g} V (lojik yüksek)"
                    break
        if vg is not None:
            vgs_on = vg - d.v.get(com_net, 0.0)
            e["vgs_on_v"] = vgs_on
            h.append(f"VGS(on) ≈ V_sürücü − V_source = {_f(vg, 'V')} − "
                     f"{_f(d.v.get(com_net, 0.0), 'V')} = {_f(vgs_on, 'V')}")
            if vth:
                th_max = th.get("max") if th.get("max") is not None else e["vgs_th_v"][-1]
                etiket = "en çok" if th.get("max") is not None or len(e["vgs_th_v"]) > 1 else \
                    "(tek değer — min/maks belirsiz)"
                h.append(f"VGS(th) {etiket} {_f(th_max, 'V')} → " + (
                    "VGS(on) eşiğin üstünde; tam iletim için RDS(on) koşulundaki VGS ile karşılaştırın"
                    if vgs_on > th_max * 1.5 else "VGS(on) eşiğe yakın/altında — MOSFET tam açılmayabilir"))
            if rds_ler:
                gecerli = [x for x in rds_ler if (x.get("vgs") or 99) <= vgs_on + 1e-9]
                if gecerli:
                    sec = gecerli[-1]
                    e["rds_on_ohm"] = sec.get("max") or sec.get("tip")
                    h.append(f"RDS(on) ≤ {_f(e['rds_on_ohm'], 'Ω')} (VGS={_f(sec['vgs'], 'V')} koşulunda; "
                             f"sürme {_f(vgs_on, 'V')} bu koşulu karşılar)")
                else:
                    en_dusuk = rds_ler[0]
                    h.append(f"RDS(on) yalnız VGS={_f(en_dusuk['vgs'], 'V')} ve üstü için verilmiş "
                             f"(≤ {_f(en_dusuk.get('max') or en_dusuk.get('tip'), 'Ω')}); "
                             f"{_f(vgs_on, 'V')} sürmede garanti değil — iletim kaybı hesaplanmadı")
                    e["rds_on_kosulsuz"] = True
        if vmax is not None:
            e["vds_en_cok_v"] = vmax
            if vds:
                h.append(f"VDS payı = {_f(vmax, 'V')} / {_f(vds, 'V')} = %{vmax / vds * 100:.3g}"
                         + (" — SINIR AŞILIYOR" if vmax > vds else " — %80 üstü, endüktif "
                            "yük sıçramasına dikkat" if vmax > 0.8 * vds else ""))
        if op.get("v_gs") is not None:
            e["vgs_statik_v"] = op["v_gs"]
        if op.get("i_load_ma") is not None:
            e["id_a"] = op["i_load_ma"] * 1e-3
            # rds yalnız "veri var" demek: koşullu RDS(on) sürme gerilimiyle
            # karşılanmadıysa (ya da sürme gerilimi bilinmiyorsa) değer YOK —
            # e["rds_on_ohm"] okunursa KeyError tüm MOSFET analizini siliyordu
            if e.get("rds_on_ohm"):
                pd = (op["i_load_ma"] * 1e-3) ** 2 * e["rds_on_ohm"]
                e["iletim_kaybi_w"] = pd
                h.append(f"iletim kaybı = ID²·RDS(on) = {_f(op['i_load_ma'] * 1e-3, 'A')}² · "
                         f"{_f(e['rds_on_ohm'], 'Ω')} = {_f(pd, 'W')}")
        eksik = [ad for ad, v in (("VDS değeri", vds), ("VGS(th)", vth), ("RDS(on)", rds)) if not v]
        if eksik:
            e["veri_yok"] = eksik
            h.append(f"{', '.join(eksik)}: " + ("parça kaydında bu değer yok" if d.kayit(c) else
                                                "IC veritabanında kayıt yok")
                     + " — eşik/iletim/kayıp hesabı için kayda ekleyin")
    else:
        ib = op.get("i_ctrl_ma")
        ic = op.get("i_load_ma") or op.get("i_com_ma")
        if op.get("v_drive") is not None:
            e["v_surme_v"] = op["v_drive"]
        if ib is not None:
            e["ib_a"] = ib * 1e-3
            h.append(f"IB = (V_sürme − VBE) / RB = ({_f(op.get('v_drive'), 'V')} − 0.7 V) / RB "
                     f"= {_f(ib * 1e-3, 'A')} (VBE ≈ 0.7 V varsayım)")
        if ic is not None:
            e["ic_a"] = ic * 1e-3
        if op.get("hfe_required") is not None:
            e["gereken_hfe"] = op["hfe_required"]
            h.append(f"doyum için gereken hFE = IC/IB = {_f(ic * 1e-3, 'A')} / "
                     f"{_f(ib * 1e-3, 'A')} = {op['hfe_required']:g} — transistörün hFE(min) "
                     "değeri bunun en az 2–3 katı olmalı (sert doyum)")
        if op.get("v_com") is not None:
            e["v_emiter_v"] = op["v_com"]
        if op.get("v_load") is not None:
            e["v_kollektor_v"] = op["v_load"]
            bolge = "aktif" if op["v_load"] > (op.get("v_com") or 0) + 0.2 else "doyum"
            e["bolge"] = bolge
            h.append(f"VCE = VC − VE = {_f(op['v_load'], 'V')} − {_f(op.get('v_com') or 0, 'V')} "
                     f"→ {bolge} bölge")
            if ic is not None:
                pc = (op["v_load"] - (op.get("v_com") or 0)) * ic * 1e-3
                e["pc_w"] = pc
                h.append(f"PC = VCE·IC = {_f(pc, 'W')}")
        if (st.get("gain") or {}).get("formula"):
            h.append(f"kazanç: {st['gain']['formula']} = {st['gain'].get('v_per_v')}")
        vce = _ara(metin, r"V_?CEO?[^0-9]{0,15}" + _V)
        if vce and vmax is not None:
            h.append(f"VCE payı = {_f(vmax, 'V')} / {_f(vce, 'V')} = %{vmax / vce * 100:.3g}")
    if st.get("evidence"):
        e["kanit"] = st["evidence"]
    if h:
        e["hesap"] = h
    return e


def _trafo(d: _Veri, c: Component) -> dict:
    e: dict = {"tur": "trafo", "sargilar": []}
    ns = []
    for p in sorted(c.pins, key=lambda p: (len(str(p.pin)), str(p.pin))):
        if p.net:
            ns.append((p.pin, p.name, p.net))
    # ardışık pin çiftleri sargı kabul edilir (pin adı P/S varsa ona göre)
    prim = [x for x in ns if (x[1] or "").upper().startswith(("P", "PRI"))]
    sek = [x for x in ns if (x[1] or "").upper().startswith(("S", "SEC"))]
    if prim or sek:
        e["sargilar"] = [{"ad": "primer", "netler": [x[2] for x in prim]},
                         {"ad": "sekonder", "netler": [x[2] for x in sek]}]
    else:
        e["sargilar"] = [{"ad": f"sargı {i // 2 + 1}", "netler": [x[2] for x in ns[i:i + 2]]}
                         for i in range(0, len(ns), 2)]
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*:\s*(\d+(?:[.,]\d+)?)", d.metin(c))
    if m:
        n1, n2 = _sayi(m.group(1)), _sayi(m.group(2))
        e["oran"] = f"{m.group(1)}:{m.group(2)}"
        e["hesap"] = [f"VS/VP = NS/NP = {n2:g}/{n1:g} = {n2 / n1:.4g}; IS/IP = NP/NS"]
    topr = {n for s in e["sargilar"] for n in s["netler"] if n in d.ground}
    if len(e["sargilar"]) >= 2:
        e["izolasyon"] = ("sargılar ortak toprağa bağlı değil — izole" if not topr
                          else "sargılarda ortak toprak var")
    return e


def _kristal(d: _Veri, c: Component) -> dict:
    metin = d.metin(c)
    e: dict = {"tur": "kristal"}
    f = re.search(_SAYI + r"\s*(k|M)?Hz", metin, re.I)
    if f:
        e["frekans_hz"] = _sayi(f.group(1)) * {"k": 1e3, "M": 1e6, "K": 1e3, None: 1}.get(
            f.group(2), 1)
    yuk = []
    for n in _iki_uc(c):
        if n in d.ground:
            continue
        for x in d.b.components.values():
            if x.type == "Capacitor" and n in x.connected_nets() and \
                    any(m in d.ground for m in x.connected_nets()):
                cv = parse_c(x.value)
                if cv:
                    yuk.append((x.refdes, cv))
    if len(yuk) >= 2:
        c1, c2 = yuk[0][1], yuk[1][1]
        cs = 4e-12
        cl = c1 * c2 / (c1 + c2) + cs
        e["yuk_kondansatorleri"] = [r for r, _v in yuk[:2]]
        e["etkin_yuk_f"] = cl
        h = [f"CL = C1·C2/(C1+C2) + C_kaçak = {_f(c1, 'F')}·{_f(c2, 'F')}/({_f(c1 + c2, 'F')}) "
             f"+ {_f(cs, 'F')} (varsayım) = {_f(cl, 'F')}"]
        spec = _ara(metin, r"C_?L[^0-9]{0,10}" + _SAYI + r"\s*pF")
        if spec:
            spec_f = spec * 1e-12
            e["kristal_cl_f"] = spec_f
            h.append(f"kristal CL = {_f(spec_f, 'F')} → fark %{(cl - spec_f) / spec_f * 100:.3g} "
                     "(büyükse frekans düşer, küçükse yükselir)")
        e["hesap"] = h
    return e


_ANALIZ = {"Resistor": _direnc, "Capacitor": _kondansator, "Inductor": _bobin,
           "FerriteBead": _bobin, "Fuse": _bobin, "Diode": _diyot, "LED": _diyot,
           "Transistor": _transistor, "Transformer": _trafo, "Crystal": _kristal}


def analyze_elemanlar(board: Board) -> dict:
    d = _Veri(board)
    out: dict[str, dict] = {}
    sayac: dict[str, int] = {}
    for ref in sorted(board.components):
        c = board.components[ref]
        fn = _ANALIZ.get(c.type or "")
        if fn is None or not c.connected_nets():
            continue
        try:
            e = fn(d, c)
        except Exception as ex:  # noqa: BLE001 — tek eleman analizi kartı düşürmez
            e = {"tur": c.type, "hata": f"{type(ex).__name__}: {ex}"}
        e = {"deger": c.value, "netler": c.connected_nets(),
             **({"rol": c.role} if c.role else {}),
             **({"dizilmiyor": True} if not c.populated else {}), **e}
        out[ref] = _yuvarla(e)
        sayac[e["tur"]] = sayac.get(e["tur"], 0) + 1
    sonuc = {"elemanlar": out, "ozet": sayac, "varsayimlar": ASSUMPTIONS}
    board.analysis["eleman_analizi"] = sonuc
    return sonuc


def _yuvarla(x):
    if isinstance(x, float):
        return float(f"{x:.5g}")
    if isinstance(x, dict):
        return {k: _yuvarla(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_yuvarla(v) for v in x]
    return x


# ------------------------------------------------------------ düğüm analizi
def dugum_analizi(board: Board, net: str) -> dict:
    """Bir düğümün gerilimi ve hesabı: dallar (KCL), Thevenin, okuyan pinler."""
    from . import dsnot
    d = _Veri(board)
    n = board.net(net)
    if n is None:
        return {"hata": f"{net} kartta yok"}
    v = d.v.get(net)
    out: dict = {"net": net, "sinif": n.net_class, "gerilim_v": v, "dallar": [], "pinler": []}
    rail = next((r for r in (board.analysis.get("power_tree") or {}).get("rails", [])
                 if r["net"] == net), None)
    if rail:
        out["rail"] = {"ureten": rail.get("produced_by"), "kaynak": rail.get("sources"),
                       "gerilim_kaynagi": rail.get("voltage_source"),
                       "bilinen_yuk_ma": d.ray_yuku_ma(net)}
    rail_ic = bool(rail) and (bool(rail.get("sources")) or any(
        board.components.get(u) is not None and is_ic(board.components[u])
        for u in (rail.get("produced_by") or [])))
    # entegre/konnektörün sürmediği, yalnız doğrusal elemanlı (R/C) düğüm:
    # gerilim direnç ağından (Thevenin). Diyot/transistör/bobin varsa DC çözüm
    # (doğrusal olmayan model) esas alınır.
    dogrusal = all((board.components.get(r) is None) or is_ic(board.components[r]) or
                   board.components[r].type in ("Resistor", "Capacitor")
                   for r, _p in n.connections)
    if not rail_ic and dogrusal:
        g0 = gv0 = 0.0
        for r, _pn in n.connections:
            c = board.components.get(r)
            if c is None or c.type != "Resistor" or len(c.connected_nets()) != 2:
                continue
            rv = parse_r(c.value)
            diger = [x for x in c.connected_nets() if x != net][0]
            if rv and diger in d.v:
                g0 += 1 / rv
                gv0 += d.v[diger] / rv
        if g0:
            vth = gv0 / g0
            if v is None or abs(v - vth) > max(0.005, 0.002 * abs(vth)):
                if v is not None:
                    out["not"] = (f"ad/ön çözüm gerilimi {_f(v, 'V')}; direnç ağından hesaplanan "
                                  f"{_f(vth, 'V')} kullanıldı")
                v = vth
                out["gerilim_v"] = _yuvarla(vth)
    g_top = gv_top = 0.0
    tam = True
    for r, pn in n.connections:
        c = board.components.get(r)
        if c is None:
            continue
        p = next((x for x in c.pins if str(x.pin) == str(pn)), None)
        if is_ic(c):
            e = {"pin": f"{r}.{p.name or p.pin}" if p is not None else r,
                 "tip": p.pintype if p is not None else None}
            if p is not None:
                esik = dsnot.esik_gerilimi(p.function, p.electrical, p.connection)
                if esik is not None and v is not None:
                    e["esik_v"] = esik
                    e["pay"] = f"{_f(v - esik, 'V')} (%{(v - esik) / esik * 100:.3g})"
            out["pinler"].append(e)
            continue
        ns = c.connected_nets()
        if len(ns) != 2:
            out["dallar"].append({"eleman": r, "tur": c.type, "not": "çok uçlu eleman"})
            continue
        diger = ns[0] if ns[1] == net else ns[1]
        vd = d.v.get(diger)
        dal: dict = {"eleman": r, "tur": c.type, "deger": c.value, "diger_dugum": diger,
                     "diger_gerilim_v": vd}
        if c.type == "Resistor":
            rv = parse_r(c.value)
            if rv and vd is not None and v is not None:
                i = (vd - v) / rv
                dal["akim_a"] = _yuvarla(i)
                if abs(i) < 1e-12:
                    dal["hesap"] = (f"I = ({_f(vd, 'V')} − {_f(v, 'V')}) / {_f(rv, 'Ω')} = 0 — akım "
                                    "yok (öbür uç aynı gerilimde / yüksek empedans)")
                else:
                    dal["hesap"] = (f"I = ({_f(vd, 'V')} − {_f(v, 'V')}) / {_f(rv, 'Ω')} = "
                                    f"{_f(abs(i), 'A')} ({'düğüme giren' if i > 0 else 'düğümden çıkan'})")
            if rv:
                if vd is not None:
                    g_top += 1 / rv
                    gv_top += vd / rv
                else:
                    tam = False
        elif c.type in ("Capacitor",):
            dal["not"] = "DC'de akım yok"
            if vd is not None and v is not None:
                dal["v_dc"] = _yuvarla(abs(v - vd))
        elif c.type in ("Diode", "LED"):
            op = d.op.get(r) or {}
            dal["durum"] = op.get("state")
            # iletimdeki eleman (zener ters kırılması dahil): akım anottan katoda
            for ds in (board.analysis.get("simulation") or {}).get("diode_states") or []:
                if ds.get("refdes") == r and ds.get("state") == "iletimde" and ds.get("current_ma"):
                    i = ds["current_ma"] * 1e-3
                    dal["akim_a"] = _yuvarla(i if ds.get("cathode") == net else -i)
                    dal["durum"] = "iletimde" + (" (zener kırılması)" if ds.get("kind") == "Zener"
                                                 else "")
                    break
        elif c.type in ("Inductor", "FerriteBead", "Fuse"):
            dal["not"] = "DC'de kısa devre (≈ aynı gerilim)"
        out["dallar"].append(dal)
    if g_top and not rail_ic:
        vth, rth = gv_top / g_top, 1 / g_top
        out["thevenin"] = {"v_th": _yuvarla(vth), "r_th_ohm": _yuvarla(rth),
                           "hesap": f"V_th = Σ(Vk/Rk)/Σ(1/Rk) = {_f(vth, 'V')}; "
                                    f"R_th = 1/Σ(1/Rk) = {_f(rth, 'Ω')}"
                                    + ("" if tam else " (gerilimi bilinmeyen dallar hariç)")
                                    + ("" if dogrusal else " — yalnız direnç dalları; "
                                       "diyot/transistör yükü düğüm gerilimini bunun altına çeker")}
        rler = [x for x in out["dallar"] if x["tur"] == "Resistor" and x.get("diger_gerilim_v")
                is not None]
        if len(rler) == 2:
            ust = max(rler, key=lambda x: x["diger_gerilim_v"])
            alt = min(rler, key=lambda x: x["diger_gerilim_v"])
            ru, ra = parse_r(ust["deger"]), parse_r(alt["deger"])
            if ru and ra:
                vb = alt["diger_gerilim_v"] + (ust["diger_gerilim_v"] - alt["diger_gerilim_v"]) \
                    * ra / (ru + ra)
                out["bolucu"] = (f"V = {_f(ust['diger_gerilim_v'], 'V')} · {_f(ra, 'Ω')} / "
                                 f"({_f(ru, 'Ω')} + {_f(ra, 'Ω')}) = {_f(vb, 'V')}"
                                 + ("" if not alt["diger_gerilim_v"] else " (alt uç toprak değil)"))
        akimlar = [x["akim_a"] for x in out["dallar"] if x.get("akim_a") is not None
                   and x["tur"] in ("Resistor", "Diode", "LED")]
        if akimlar:
            out["kcl"] = f"Σ I = {_f(sum(akimlar), 'A')} (≈ 0 olmalı; entegre pinleri yüksek empedans)"
    return out


def dugum_metni(a: dict) -> list[str]:
    if a.get("hata"):
        return [a["hata"]]
    s = [f"{a['net']} düğümü: " + (f"{_f(a['gerilim_v'], 'V')}" if a.get("gerilim_v") is not None
                                   else "gerilim çözülemedi (sürülen hat ya da bilgi eksik)")]
    if a.get("not"):
        s.append(f"  not: {a['not']}")
    if a.get("rail"):
        r = a["rail"]
        s.append(f"  rail — üreten: {', '.join(r['ureten'] or []) or '—'}"
                 + (f"; gerilim kaynağı: {r['gerilim_kaynagi']}" if r.get("gerilim_kaynagi") else "")
                 + (f"; bilinen yük: {_f((r['bilinen_yuk_ma'] or 0) * 1e-3, 'A')}"
                    if r.get("bilinen_yuk_ma") is not None else ""))
    if a.get("bolucu"):
        s.append(f"  bölücü: {a['bolucu']}")
    if a.get("thevenin"):
        s.append(f"  Thevenin: {a['thevenin']['hesap']}")
    if a["dallar"]:
        s.append("  Dallar:")
        for x in a["dallar"]:
            t = f"    • {x['eleman']} ({x['tur']} {x.get('deger') or ''}) → {x.get('diger_dugum', '')}"
            if x.get("diger_gerilim_v") is not None:
                t += f" [{_f(x['diger_gerilim_v'], 'V')}]"
            if x.get("hesap"):
                t += f": {x['hesap']}"
            elif x.get("durum"):
                t += f": {x['durum']}" + (f", {_f(abs(x['akim_a']), 'A')} "
                                          f"({'düğüme giren' if x['akim_a'] > 0 else 'düğümden çıkan'})"
                                          if x.get("akim_a") else "")
            elif x.get("not"):
                t += f": {x['not']}"
            s.append(t)
    if a.get("kcl"):
        s.append(f"  KCL: {a['kcl']}")
    if a["pinler"]:
        s.append("  Entegre pinleri:")
        for p in a["pinler"]:
            s.append(f"    • {p['pin']}" + (f" [{p['tip']}]" if p.get("tip") else "")
                     + (f" — eşik {_f(p['esik_v'], 'V')}, pay {p['pay']}" if p.get("esik_v") else ""))
    return s


def eleman_metni(ref: str, e: dict | None) -> list[str]:
    if not e:
        return [f"{ref} için eleman analizi yok."]
    s = [f"{ref} — {e.get('tur')}" + (f" ({e['alt_tur']})" if e.get("alt_tur") else "")
         + f", değer {e.get('deger') or '—'}, netler: {', '.join(e.get('netler') or [])}"]
    if e.get("rol"):
        s.append(f"  rol: {e['rol']}")
    atla = {"tur", "alt_tur", "deger", "netler", "rol", "hesap"}
    for k, v in e.items():
        if k in atla or v in (None, [], {}):
            continue
        s.append(f"  {k}: {v}")
    for h in e.get("hesap") or []:
        s.append(f"  ▸ {h}")
    return s
