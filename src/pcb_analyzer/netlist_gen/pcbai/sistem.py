"""Sistem analizi — board JSON ``sistem_analizi`` bölümü.

* ``termal``: güç harcayan elemanlar (LDO kaybı (VIN−VOUT)·I, MOSFET iletim
  kaybı, dirençler, zener) ve veri sayfası θJA ile jonksiyon sıcaklığı
  TJ = TA + P·θJA (TA = 25 °C ve 85 °C), veri sayfası TJ(max) payı.
* ``guc_siralamasi``: rail kademeleri, regülatör etkinleştirme kaynağı
  (girişe bağlı / başka rail'in PG'si / işlemci pini / RC gecikme), PG ve
  reset zincirleri (hangi rail izlenip hangi entegre resetleniyor).
* ``seviye_haritasi``: her sinyal netinin lojik gerilim alanı ve alanlar
  arası geçişler (netin DC gerilimi entegre alanını aşıyorsa — bölmeyen
  bölücü, yüksek raya pull-up — geçiştir, ``dc_v`` ile).
* ``saat_agaci``: kristal/osilatör kaynakları, frekans, tüketen pinler,
  saat sınıfı netlerin süren/okuyan uçları.
* ``yapilandirma_pinleri``: BOOT/MODE/CFG/STRAP/SEL ve adres pinlerinin
  seviyesi (rail / GND / pull / boşta); I2C adresi çözüldüyse yalnız kartta
  seçili adres (``i2c_adresi``), çözülemediyse veri sayfası adres listesi.
* ``konnektorler``: konnektör pin → net, sınıf, yön (karttan çıkış /
  karta giriş / güç), gerilim, koruma (TVS/zener/ters polarite/sigorta),
  filtre (ferrit/RC) ve seri direnç ayrı, karşı entegre pinleri.
* ``bom_kontrol``: E-serisi dışı değerler, aynı değerin farklı kılıfları,
  DNP listesi, gerilim değeri yazılmamış kondansatörler, üretici PN'i
  olmayan entegreler.
"""
from __future__ import annotations

import math
import re

from .classify import is_ic
from .model import Board
from .topology import parse_c, parse_r

_E24 = [1.0, 1.1, 1.2, 1.3, 1.5, 1.6, 1.8, 2.0, 2.2, 2.4, 2.7, 3.0, 3.3, 3.6, 3.9, 4.3, 4.7,
        5.1, 5.6, 6.2, 6.8, 7.5, 8.2, 9.1]
_E96 = [round(10 ** (i / 96), 2) for i in range(96)]
_E12 = [1.0, 1.2, 1.5, 1.8, 2.2, 2.7, 3.3, 3.9, 4.7, 5.6, 6.8, 8.2]


def _seride(v: float, seri: list[float], tol: float = 0.011) -> bool:
    if v <= 0:
        return True
    m = v / 10 ** math.floor(math.log10(v))
    return any(abs(m - s) / s <= tol for s in seri + [10.0])


def _metin_kayit(f, c) -> str:
    return " ".join(str(v) for v in f.ozellikler(c).values()) + " " + \
        " ".join(str(x) for x in (c.description, c.value) if x)


def _termal(board: Board, f) -> list[dict]:
    out = []
    ea = (board.analysis.get("eleman_analizi") or {}).get("elemanlar") or {}
    budget = {r.get("net"): r for r in (board.analysis.get("electrical") or {}).get("rail_budget") or []}
    pas = {r.get("net"): r for r in (board.analysis.get("net_values") or {}).get("rails") or []}

    def yuk_a(ray):
        """Rail toplam yükü (A): ray bütçesi (entegreler + aşağı akış
        regülatörlerinin çıkış yükü + Iq, electrical.rail_budget) + rayın pasif
        yolları (net_values.rails). Verisi olmayan tüketici varsa alt sınırdır."""
        i = (budget.get(ray) or {}).get("i_typ_total_ma")
        ip = (pas.get(ray) or {}).get("i_static_ma")
        if i is None and not ip:
            return None
        return ((i or 0.0) + (ip or 0.0)) * 1e-3

    # giriş payı (dropout) alanları — hesap tolerans.regulator_payi'de, burada
    # yalnız termal kaydına eklenir (vin/vout zaten kayıtta)
    from .tolerans import regulator_payi
    pay = {x["eleman"]: x for x in regulator_payi(board)}

    def theta(metin):
        m = re.search(r"(?:θ|R\s*θ|Rth|R_?th)\s*_?JA[^0-9]{0,15}(\d+(?:[.,]\d+)?)\s*°?\s*C\s*/\s*W", metin, re.I)
        return float(m.group(1).replace(",", ".")) if m else None

    def tjmax(metin):
        m = re.search(r"(?:jonksiyon|junction|T_?J)[^.;]{0,60}?(?:–|-|to|ile)\s*\+?(\d{3})\s*°?\s*C", metin, re.I) \
            or re.search(r"(?:–|-|to|ile)\s*\+?(\d{3})\s*°?\s*C[^.;]{0,30}(?:jonksiyon|junction)", metin, re.I)
        return float(m.group(1)) if m else None
    # LDO regülatörler
    for e in f.pt_edges:
        if e.get("kind") != "regulator":
            continue
        c = board.components.get(e.get("via"))
        vin, vout = f.fixed.get(e.get("from")), f.fixed.get(e.get("to"))
        i = yuk_a(e.get("to"))
        if c is None or vin is None or vout is None:
            continue
        metin = _metin_kayit(f, c)
        anahtarlamali = bool(re.search(r"buck|boost|anahtarlamalı|switching|dc-dc", metin, re.I))
        x: dict = {"eleman": c.refdes, "tur": "anahtarlamalı regülatör" if anahtarlamali else "lineer regülatör",
                   "vin": vin, "vout": vout, "i_yuk_a": round(i, 6) if i is not None else None}
        if (budget.get(e.get("to")) or {}).get("veri_yok"):
            x["yuk_eksik"] = budget[e["to"]]["veri_yok"]      # i_yuk_a alt sınır
        for alan in ("vin_min_v", "dropout_v", "dropout_max_v", "headroom_v", "margin_v"):
            if alan in (pay.get(c.refdes) or {}):
                x[alan] = pay[c.refdes][alan]
        if i and not anahtarlamali:
            p = (vin - vout) * i
            x["p_w"] = round(p, 4)
            x["hesap"] = f"P = (VIN − VOUT)·I = ({vin:g} − {vout:g}) V · {i * 1e3:.4g} mA = {p * 1e3:.4g} mW"
        elif anahtarlamali:
            x["not"] = "anahtarlamalı: kayıp ≈ POUT·(1/η − 1); verim veri sayfası eğrisinden"
        th, tj = theta(metin), tjmax(metin)
        if th:
            x["theta_ja"] = th
        if tj:
            x["tj_max"] = tj
        if x.get("p_w") is not None and th:
            for ta in (25, 85):
                tjv = ta + x["p_w"] * th
                x[f"tj_{ta}C"] = round(tjv, 1)
            x["hesap"] += (f"; TJ = TA + P·θJA = 25 + {x['p_w']:.3g}·{th:g} = {x['tj_25C']} °C "
                           f"(TA=85 °C'de {x['tj_85C']} °C)")
            if tj:
                x["hesap"] += f"; TJ(max) {tj:g} °C → pay {tj - x['tj_85C']:.3g} °C @85 °C"
                if x["tj_85C"] > tj:
                    x["uyari"] = f"TA=85 °C'de TJ ({x['tj_85C']} °C) TJ(max) {tj:g} °C'yi aşar"
        elif x.get("p_w") is not None:
            x["not"] = "θJA veri sayfası kaydında yok — sıcaklık hesaplanamadı"
        out.append(x)
    for ref, e in ea.items():
        p = e.get("iletim_kaybi_w") or e.get("p_w") or e.get("zener_gucu_w")
        if not p or p < 0.01:
            continue
        x = {"eleman": ref, "tur": e.get("tur"), "p_w": round(p, 4)}
        if e.get("guc_orani") is not None:
            x["guc_orani"] = e["guc_orani"]
        c = board.components.get(ref)
        if c is not None:
            th = theta(_metin_kayit(f, c))
            if th:
                x["theta_ja"] = th
                x["tj_85C"] = round(85 + p * th, 1)
        out.append(x)
    return sorted(out, key=lambda x: -(x.get("p_w") or 0))


def _guc_siralamasi(board: Board, f) -> dict:
    pt = board.analysis.get("power_tree") or {}
    kademe: dict[int, list] = {}
    for r in pt.get("rails") or []:
        kademe.setdefault(r.get("depth") if r.get("depth") is not None else 99, []).append(r["net"])
    etk = []
    for reg in f.regulators:
        c = board.components.get(reg.get("refdes"))
        if c is None:
            continue
        for p in c.pins:
            if f.rol(c, p) != "enable" or not p.net:
                continue
            n = p.net
            kaynak = None
            if n in f.fixed:
                kaynak = f"{n} rail'ine doğrudan bağlı — giriş gelince açılır"
            else:
                for cc, q in f.ic_pinleri(n, haric=c.refdes):
                    rol = f.rol(cc, q)
                    if rol in ("power_good", "reset", "fault_out") or re.match(r"^(PG|PGOOD|POK|PWRGD)",
                                                                               (q.name or "").upper()):
                        kaynak = f"{cc.refdes}.{q.name} (power-good / reset) — sıralı açılış"
                        break
                    kaynak = f"{cc.refdes}.{q.name or q.pin} (entegre pini, yazılım/kontrol)"
                if kaynak is None:
                    caps = [x.refdes for x, _q in f.on_net.get(n, []) if x.type == "Capacitor"]
                    pull = [x.refdes for x, _q in f.on_net.get(n, []) if x.type == "Resistor"]
                    if caps and pull:
                        kaynak = f"RC gecikme ({', '.join(pull)} + {', '.join(caps)})"
                    elif pull:
                        kaynak = f"pull ({', '.join(pull)})"
                    else:
                        kaynak = "bağlantı belirlenemedi"
            etk.append({"regulator": c.refdes, "pin": p.name, "net": n, "kaynak": kaynak,
                        "uretir": reg.get("outputs")})
    reset = []
    for c in board.components.values():
        if c.type != "Supervisor":
            continue
        izlenen = None
        cikis = []
        for p in c.pins:
            rol = f.rol(c, p)
            if rol == "uvlo" and p.net:
                for x, _q in f.on_net.get(p.net, []):
                    if x.type == "Resistor":
                        for n in x.connected_nets():
                            if n in f.fixed and f.fixed[n]:
                                izlenen = n
            if rol in ("reset", "power_good") and p.net:
                hedef = [f"{cc.refdes}.{q.name or q.pin}" for cc, q in f.ic_pinleri(p.net, haric=c.refdes)]
                cikis.append({"pin": p.name, "net": p.net, "hedef": hedef})
        reset.append({"denetleyici": c.refdes, "izlenen": izlenen, "cikislar": cikis})
    return {"kademeler": {str(k): v for k, v in sorted(kademe.items())}, "etkinlestirme": etk,
            "reset_zinciri": reset}


def _ic_alani(board, f, c) -> float | None:
    vs = set()
    if any((p.pintype or "") == "power_out" for p in c.pins) and c.type != "Regulator":
        return None
    for p in c.pins:
        if p.net and p.net not in f.ground and f.rol(c, p) == "supply" and p.net in f.fixed:
            vs.add(round(f.fixed[p.net], 2))
    return vs.pop() if len(vs) == 1 else None


# net DC gerilimi entegre gerilim alanını bu kadar aşarsa alan geçişi sayılır
# (CMOS girişlerinde mutlak maks. tipik VDD + 0.3 V)
_ALAN_PAYI_V = 0.3


def _seviye_haritasi(board: Board, f) -> dict:
    alan_ic = {r: _ic_alani(board, f, c) for r, c in board.components.items() if is_ic(c)}
    alanlar: dict[str, list] = {}
    gecis = []
    for net, n in sorted(board.nets.items()):
        if net in f.ground or net in f.power or net in f.fixed:
            continue
        vs = {}
        for r, _p in n.connections:
            v = alan_ic.get(r)
            if v is not None:
                vs.setdefault(v, []).append(r)
        pull = [x for x, _q in f.on_net.get(net, []) if x.type == "Resistor" and
                any(m in f.fixed and f.fixed[m] for m in x.connected_nets() if m != net)]
        if pull and not vs:
            for x in pull:
                m = [m for m in x.connected_nets() if m != net][0]
                vs.setdefault(round(f.fixed[m], 2), []).append(f"{x.refdes} (pull)")
        # Netin DC gerilimi entegre alanının üstündeyse (bölmeyen bölücü,
        # yüksek raya pull-up) net o alanda DEĞİLDİR: alan geçişidir. Entegre
        # beslemesinden alan atamak yalnız gerilim alanı aşılmıyorsa doğru.
        dc = f.base_v.get(net)
        if vs and isinstance(dc, (int, float)) and dc > max(vs) + _ALAN_PAYI_V:
            ust = max(vs)
            kaynak = sorted({f"{x.refdes} → {m}" for x, _q in f.on_net.get(net, [])
                             if x.type == "Resistor" for m in x.connected_nets()
                             if m != net and m in f.fixed and f.fixed[m] > ust + _ALAN_PAYI_V})
            vs.setdefault(round(dc, 2), []).extend(kaynak or ["DC çözüm"])
        if not vs:
            continue
        if len(vs) == 1:
            alanlar.setdefault(f"{next(iter(vs)):g} V", []).append(net)
        else:
            e = {"net": net, "alanlar": {f"{v:g} V": sorted(set(r)) for v, r in vs.items()}}
            if isinstance(dc, (int, float)) and dc > min(vs) + _ALAN_PAYI_V:
                e["dc_v"] = round(dc, 3)
            gecis.append(e)
    return {"alanlar": alanlar, "gecisler": gecis}


def _saat_agaci(board: Board, f) -> list[dict]:
    out = []
    for c in sorted(board.components.values(), key=lambda x: x.refdes):
        if c.type != "Crystal" and not re.search(r"oscillat|osilatör|OSC\b", " ".join(
                x for x in (c.description, c.value, c.function) if x) or "", re.I):
            continue
        fr = re.search(r"(\d+(?:[.,]\d+)?)\s*(k|M)?Hz", " ".join(x for x in (c.value, c.description) if x) or "",
                       re.I)
        hz = float(fr.group(1).replace(",", ".")) * {"k": 1e3, "M": 1e6, None: 1}[
            fr.group(2) if fr and fr.group(2) in ("k", "M") else None] if fr else None
        tuketen = []
        for n in c.connected_nets():
            if n in f.ground:
                continue
            tuketen += [f"{cc.refdes}.{q.name or q.pin}" for cc, q in f.ic_pinleri(n, haric=c.refdes)]
        out.append({"kaynak": c.refdes, "tur": "kristal" if c.type == "Crystal" else "osilatör",
                    "frekans_hz": hz, "tuketen_pinler": sorted(set(tuketen)),
                    **({"rol": c.role} if c.role else {})})
    for net, n in sorted(board.nets.items()):
        if n.net_class != "clock" or any(net in c.connected_nets() for c in board.components.values()
                                         if c.type == "Crystal"):
            continue
        sur, oku = [], []
        for cc, q in f.ic_pinleri(net):
            (sur if (q.pintype or "") in ("output", "power_out") else oku).append(f"{cc.refdes}.{q.name or q.pin}")
        out.append({"kaynak": net, "tur": "saat hattı", "suren": sur, "okuyan": oku})
    return out


_STRAP = re.compile(r"^(BOOT\d?|MODE\d?|CFG\d?|CONF\w*|STRAP\w*|SEL\d?|MS\d?|PROG\w*|TEST|"
                    r"A\d|ADD\d?|ADDR\d?|ADR\d?|SA\d)$", re.I)


def _yapilandirma(board: Board, f) -> list[dict]:
    out = []
    i2c_adresleri = {sl["refdes"]: sl["adres"]
                     for bus in (board.analysis.get("buses") or {}).get("i2c") or []
                     for sl in bus.get("slaves") or [] if sl.get("adres")}
    for c in sorted(board.components.values(), key=lambda x: x.refdes):
        if not is_ic(c):
            continue
        pinler = []
        for p in c.pins:
            ad = re.sub(r"\s+", "", str(p.name or "")).upper().lstrip("/~!")
            if not _STRAP.match(ad):
                continue
            if not p.net or (board.net(p.net) and board.net(p.net).node_count < 2):
                sv = "boşta"
            elif p.net in f.ground:
                sv = "LOW (GND)"
            elif p.net in f.fixed and f.fixed[p.net]:
                sv = f"HIGH ({p.net})"
            else:
                sv = None
                for x, _q in f.on_net.get(p.net, []):
                    if x.type == "Resistor":
                        m = [m for m in x.connected_nets() if m != p.net]
                        if m and m[0] in f.ground:
                            sv = f"LOW (pull-down {x.refdes} {x.value})"
                        elif m and m[0] in f.fixed:
                            sv = f"HIGH (pull-up {x.refdes} {x.value} → {m[0]})"
                sv = sv or f"sinyal ({p.net})"
            pinler.append({"pin": p.name, "net": p.net, "seviye": sv})
        if pinler:
            e = {"entegre": c.refdes, "parca": c.manufacturer_pn or c.part_number,
                 "pinler": pinler}
            # I2C adresi: veri sayfası adres tablosu + pin seviyeleri (buses.i2c)
            # çözüldüyse yalnız kartta seçilen adres yazılır
            cozulen = i2c_adresleri.get(c.refdes)
            if cozulen:
                e["i2c_adresi"] = cozulen
            else:
                metin = _metin_kayit(f, c)
                adr = sorted(set(re.findall(r"0x[0-9A-Fa-f]{2}\b|\b1[01]{6}\b", metin)))
                if adr:
                    e["veri_sayfasi_adresleri"] = adr
            out.append(e)
    return out


_KORUMA_ROL = ("TVS/ESD", "zener", "ters polarite", "sigorta", "varistör", "PTC")
_FILTRE_ROL = ("ferrit", "RC filtre", "seri filtre bobini")
_SERI_ROL = ("seri sonlandırma",)


def _konnektorler(board: Board, f) -> list[dict]:
    out = []
    for c in sorted(board.components.values(), key=lambda x: x.refdes):
        if c.type != "Connector":
            continue
        pinler = []
        for p in sorted(c.pins, key=lambda p: (len(str(p.pin)), str(p.pin))):
            n = p.net
            if not n:
                pinler.append({"pin": p.pin, "net": None, "yon": "boşta"})
                continue
            net = board.net(n)
            e: dict = {"pin": p.pin, "net": n, "sinif": net.net_class if net else None}
            if n in f.ground:
                e["yon"] = "toprak"
            elif n in f.power or n in f.fixed:
                e["yon"] = "güç"
                e["gerilim"] = f.fixed.get(n)
            else:
                sur = [f"{cc.refdes}.{q.name or q.pin}" for cc, q in f.ic_pinleri(n)
                       if (q.pintype or "") in ("output", "open_collector", "open_drain", "power_out")]
                oku = [f"{cc.refdes}.{q.name or q.pin}" for cc, q in f.ic_pinleri(n)
                       if (q.pintype or "") not in ("output", "open_collector", "open_drain", "power_out")]
                e["yon"] = "karttan çıkış" if sur and not oku else "karta giriş" if oku and not sur \
                    else "çift yönlü" if sur else "pasif / belirsiz"
                if sur or oku:
                    e["entegre_pinleri"] = sur + oku
            # koruma (kenetleme / ters polarite / sigorta), süzme (ferrit, RC)
            # ve seri direnç AYRI: ferrit EMI süzer, pini korumaz
            if n not in f.ground:
                for anahtar, bas in (("koruma", _KORUMA_ROL), ("filtre", _FILTRE_ROL),
                                     ("seri_direnc", _SERI_ROL)):
                    refs = [x.refdes for x, _q in f.on_net.get(n, [])
                            if x.refdes != c.refdes and (x.role or "").startswith(bas)
                            and not (bas is _KORUMA_ROL and (x.role or "").startswith("zener")
                                     and "kenetler" not in (x.role or ""))]
                    if refs:
                        e[anahtar] = sorted(set(refs))
            pinler.append(e)
        out.append({"konnektor": c.refdes, "deger": c.value, "pinler": pinler})
    return out


def _bom_kontrol(board: Board) -> dict:
    e_disi, kilif, dnp, c_gerilim, pn_yok = [], {}, [], [], []
    for c in sorted(board.components.values(), key=lambda x: x.refdes):
        if not c.populated:
            dnp.append(c.refdes)
        if c.type == "Resistor":
            v = parse_r(c.value)
            if v and v > 0.1 and not _seride(v, _E96, 0.006) and not _seride(v, _E24):
                e_disi.append({"refdes": c.refdes, "deger": c.value, "seri": "E24/E96 dışı"})
        elif c.type == "Capacitor":
            v = parse_c(c.value)
            if v and not _seride(v * 1e12, _E12 + _E24, 0.02):
                e_disi.append({"refdes": c.refdes, "deger": c.value, "seri": "E12/E24 dışı"})
            if not re.search(r"(?<![\w.])\d+(?:[.,]\d+)?\s*V(?![a-zA-Z])", " ".join(
                    x for x in (c.value, c.description) if x)):
                c_gerilim.append(c.refdes)
        if c.type in ("Resistor", "Capacitor") and c.value and c.footprint:
            kilif.setdefault((c.type, c.value), set()).add(c.footprint)
        if is_ic(c) and not c.manufacturer_pn:
            pn_yok.append(c.refdes)
    return {"e_serisi_disi": e_disi,
            "ayni_deger_farkli_kilif": [{"tur": t, "deger": v, "kiliflar": sorted(k)}
                                        for (t, v), k in sorted(kilif.items()) if len(k) > 1],
            "dnp": dnp, "gerilim_degeri_yok_kondansator": c_gerilim,
            "uretici_pn_yok_entegre": pn_yok}


def analyze_sistem(board: Board) -> dict:
    from . import fault
    f = fault.baglam(board)
    sonuc = {}
    for ad, fn in (("termal", lambda: _termal(board, f)),
                   ("guc_siralamasi", lambda: _guc_siralamasi(board, f)),
                   ("seviye_haritasi", lambda: _seviye_haritasi(board, f)),
                   ("saat_agaci", lambda: _saat_agaci(board, f)),
                   ("yapilandirma_pinleri", lambda: _yapilandirma(board, f)),
                   ("konnektorler", lambda: _konnektorler(board, f)),
                   ("bom_kontrol", lambda: _bom_kontrol(board))):
        try:
            sonuc[ad] = fn()
        except Exception as e:  # noqa: BLE001 — tek alt bölüm hatası analizi düşürmez
            sonuc[ad] = {"hata": f"{type(e).__name__}: {e}"}
    board.analysis["sistem_analizi"] = sonuc
    return sonuc


def sistem_metni(s: dict | None, bolum: str | None = None) -> list[str]:
    if not s:
        return ["Sistem analizi yok."]
    out = []
    if bolum in (None, "termal") and isinstance(s.get("termal"), list):
        out.append("■ Termal (güç harcayan elemanlar)")
        for x in s["termal"]:
            out.append(f"   {x['eleman']} ({x['tur']}): P = {x.get('p_w', '—')} W"
                       + (f", θJA {x['theta_ja']} °C/W, TJ@85°C {x.get('tj_85C')} °C" if x.get("theta_ja") else "")
                       + (f" — {x['hesap']}" if x.get("hesap") else "") + (f" — {x['not']}" if x.get("not") else ""))
    gs = s.get("guc_siralamasi")
    if bolum in (None, "guc") and isinstance(gs, dict):
        out.append("■ Güç sıralaması")
        for k, v in gs.get("kademeler", {}).items():
            out.append(f"   kademe {k}: {', '.join(v)}")
        for e in gs.get("etkinlestirme") or []:
            out.append(f"   {e['regulator']}.{e['pin']} ({', '.join(e.get('uretir') or [])}): {e['kaynak']}")
        for r in gs.get("reset_zinciri") or []:
            out.append(f"   {r['denetleyici']} izler: {r['izlenen'] or '?'} → "
                       + "; ".join(f"{c['pin']} → {', '.join(c['hedef']) or '—'}" for c in r["cikislar"]))
    sh = s.get("seviye_haritasi")
    if bolum in (None, "seviye") and isinstance(sh, dict):
        out.append("■ Lojik seviye haritası")
        for a, netler in sh.get("alanlar", {}).items():
            out.append(f"   {a}: {', '.join(netler)}")
        for g in sh.get("gecisler") or []:
            out.append(f"   ⚠ geçiş {g['net']}: " + "; ".join(f"{a}: {', '.join(r)}" for a, r in g["alanlar"].items()))
    if bolum in (None, "saat") and isinstance(s.get("saat_agaci"), list):
        out.append("■ Saat ağacı")
        for x in s["saat_agaci"]:
            out.append(f"   {x['kaynak']} ({x['tur']}" + (f", {x['frekans_hz'] / 1e6:g} MHz" if x.get("frekans_hz") else "")
                       + "): " + ", ".join(x.get("tuketen_pinler") or x.get("okuyan") or []))
    if bolum in (None, "yapilandirma") and isinstance(s.get("yapilandirma_pinleri"), list):
        out.append("■ Yapılandırma / adres pinleri")
        for x in s["yapilandirma_pinleri"]:
            out.append(f"   {x['entegre']} ({x.get('parca') or ''}): " + ", ".join(
                f"{p['pin']}={p['seviye']}" for p in x["pinler"])
                + (f" — veri sayfası adresleri: {', '.join(x['veri_sayfasi_adresleri'])}"
                   if x.get("veri_sayfasi_adresleri") else ""))
    if bolum in (None, "konnektor") and isinstance(s.get("konnektorler"), list):
        out.append("■ Konnektör pinout")
        for k in s["konnektorler"]:
            out.append(f"   {k['konnektor']} ({k.get('deger') or ''}):")
            for p in k["pinler"]:
                out.append(f"     pin {p['pin']}: {p.get('net') or '—'} [{p.get('yon')}]"
                           + (f" {p['gerilim']} V" if p.get("gerilim") is not None else "")
                           + (f" → {', '.join(p['entegre_pinleri'])}" if p.get("entegre_pinleri") else "")
                           + (f"; koruma {', '.join(p['koruma'])}" if p.get("koruma") else ""))
    bk = s.get("bom_kontrol")
    if bolum in (None, "bom") and isinstance(bk, dict):
        out.append("■ BOM tutarlılığı")
        for x in bk.get("e_serisi_disi") or []:
            out.append(f"   ⚠ {x['refdes']} {x['deger']}: {x['seri']} (yanlış yazım ya da özel değer?)")
        for x in bk.get("ayni_deger_farkli_kilif") or []:
            out.append(f"   ⓘ {x['tur']} {x['deger']}: farklı kılıflar {', '.join(x['kiliflar'])}")
        if bk.get("dnp"):
            out.append(f"   DNP: {', '.join(bk['dnp'])}")
        if bk.get("gerilim_degeri_yok_kondansator"):
            out.append(f"   gerilim değeri yazılmamış kondansatörler ({len(bk['gerilim_degeri_yok_kondansator'])}): "
                       + ", ".join(bk["gerilim_degeri_yok_kondansator"]))
        if bk.get("uretici_pn_yok_entegre"):
            out.append(f"   üretici PN'i olmayan entegreler: {', '.join(bk['uretici_pn_yok_entegre'])}")
    return out
