"""Tolerans ve en kötü durum (worst-case) analizi.

Nominal hesap tasarımın "tipik" halini verir; seri üretimde dirençlerin,
kondansatörlerin ve entegre referans/eşik gerilimlerinin toleransları
sonucu bir aralığa yayar. Bu modül o aralığı hesaplar ve kritik sınırlarla
karşılaştırır:

* **Regülatör çıkışı** (FB/ADJ bölücüsü): VOUT = VREF·(1 + Rüst/Ralt)
  [+ IADJ·Rüst]. VREF min/max veri sayfası metninden, direnç toleransı
  BOM'dan. Çıkış aralığı rail tüketicilerinin veri sayfası besleme
  aralığıyla karşılaştırılır.
* **Eşik bölücüleri** (SENSE/UVLO/EN): tetikleme = VTH·(Rüst + Ralt)/Ralt.
  İzlenen rail'in kendi toleransıyla iki kontrol: rail normal toleransında
  yanlış tetikleme var mı; tüketicilerin en düşük besleme geriliminden önce
  tetikleme garanti mi.
* **Referans bölücüleri**: çıkış aralığı pinin önerilen çalışma aralığıyla.
* **Op-amp kazancı**: G = 1 + Rf/Rg (ya da −Rf/Rg) min/max.
* **RC süzgeç**: fc = 1/(2πRC) min/max.

Toleranslar BOM metninden ("1%", "10%") ve veri sayfası metninden
("1.192 – 1.228 V", "±1.5%") okunur. Yoksa yaygın bir değer **varsayım**
olarak kullanılır ve kaynak alanında açıkça yazılır.
"""
from __future__ import annotations

import re

from .model import Board
from .topology import parse_c, parse_r

_R_TOL_VARSAYIM = 0.01
_C_TOL_VARSAYIM = 0.10
_RAY_TOL_VARSAYIM = 0.02


def _f(v: float | None, b: str = "V") -> str:
    if v is None:
        return "—"
    av = abs(v)
    if b in ("Hz", "Ω") and av >= 1e6:
        return f"{v / 1e6:.4g} M{b}"
    if b in ("Hz", "Ω") and av >= 1e3:
        return f"{v / 1e3:.4g} k{b}"
    if b == "V" and av < 1:
        return f"{v * 1e3:.4g} mV"
    return f"{v:.4g} {b}"


def _tol_metin(metin: str) -> float | None:
    m = re.search(r"(?<![\d.])(\d+(?:[.,]\d+)?)\s*%", metin or "")
    return float(m.group(1).replace(",", ".")) / 100 if m else None


def _r_tol(c) -> tuple[float, str]:
    t = _tol_metin(" ".join(x for x in (c.value, c.description, c.part_number) if x))
    return (t, "BOM") if t else (_R_TOL_VARSAYIM, "varsayım ±%1 (BOM'da tolerans yok)")


def _c_tol(c) -> tuple[float, str]:
    t = _tol_metin(" ".join(x for x in (c.value, c.description, c.part_number) if x))
    return (t, "BOM") if t else (_C_TOL_VARSAYIM, "varsayım ±%10 (BOM'da tolerans yok)")


def esik_araligi(metinler: list[str], tip: float) -> tuple[float, float, str] | None:
    """Veri sayfası metninden eşik/referans min–max: 'a – b V' aralıklarının
    tipik değeri kapsayan EN GENİŞİ (tüm sıcaklık/koşul), yoksa '±x%'."""
    en = None
    for t in metinler:
        for m in re.finditer(r"(\d+[.,]\d+)\s*V?\s*(?:–|-|ile|to)\s*(\d+[.,]\d+)\s*V", t or ""):
            a, b = float(m.group(1).replace(",", ".")), float(m.group(2).replace(",", "."))
            if a <= tip <= b and (b - a) / tip < 0.3:
                if en is None or (b - a) > (en[1] - en[0]):
                    en = (a, b, "veri sayfası min–max")
    if en:
        return en
    for t in metinler:
        if re.search(r"eşik|esik|referans|reference|VREF|VIT|VTH|doğruluk|accuracy", t or "", re.I):
            m = re.search(r"±\s*(\d+(?:[.,]\d+)?)\s*%", t)
            if m:
                p = float(m.group(1).replace(",", ".")) / 100
                return tip * (1 - p), tip * (1 + p), "veri sayfası ±%"
    return None


class _Ctx:
    def __init__(self, board: Board):
        from . import fault
        self.b = board
        self.f = fault.baglam(board)

    def bolucu(self, net: str):
        """(Rüst, üst rail, Ralt) — net doğrudan rail'e ve toprağa dirençle bağlıysa."""
        ust = alt = None
        for c, _p in self.f.on_net.get(net, []):
            if c.type != "Resistor" or len(c.connected_nets()) != 2 or not c.populated:
                continue
            diger = [n for n in c.connected_nets() if n != net][0]
            if diger in self.f.ground:
                alt = alt or c
            elif diger in self.f.fixed and self.f.fixed[diger]:
                ust = ust or (c, diger)
        if ust and alt:
            return ust[0], ust[1], alt
        return None

    def tuketici_araligi(self, ray: str):
        from .kontrol import gerilim_araligi
        lo = hi = None
        klo = khi = None
        for c, p in self.f.ic_pinleri(ray):
            if self.f.rol(c, p) != "supply":
                continue
            vmin, vmax, _a = gerilim_araligi(" ".join(self.f.pin_metinleri(c, p)))
            if vmin is not None and (lo is None or vmin > lo):
                lo, klo = vmin, f"{c.refdes}.{p.name or p.pin}"
            if vmax is not None and (hi is None or vmax < hi):
                hi, khi = vmax, f"{c.refdes}.{p.name or p.pin}"
        return lo, klo, hi, khi

    def ray_toleransi(self, ray: str, hesaplanan: dict) -> tuple[float, float, str] | None:
        v0 = self.f.fixed.get(ray)
        if v0 is None:
            return None
        if ray in hesaplanan:
            return hesaplanan[ray][0], hesaplanan[ray][1], "FB bölücüsünün en kötü durum hesabı"
        for r in self.f.regulators:
            if ray not in (r.get("outputs") or []):
                continue
            reg = self.b.components.get(r.get("refdes"))
            if reg is None:
                continue
            metinler = [str(v) for v in self.f.ozellikler(reg).values()]
            for p in reg.pins:
                if p.net == ray:
                    metinler += self.f.pin_metinleri(reg, p)
            ar = esik_araligi(metinler, v0)
            if ar:
                return ar[0], ar[1], f"{reg.refdes} {ar[2]}"
            for t in metinler:
                if re.search(r"doğruluk|accuracy|tolerans|output voltage", t, re.I):
                    p = _tol_metin(t)
                    if p:
                        return v0 * (1 - p), v0 * (1 + p), f"{reg.refdes} veri sayfası ±%"
        return (v0 * (1 - _RAY_TOL_VARSAYIM), v0 * (1 + _RAY_TOL_VARSAYIM),
                "varsayım ±%2 (regülatör çıkış toleransı veri sayfasında yok)")


#: Lineer regülatörde (VIN_min − VOUT − dropout) bu değerin altındaysa giriş
#: payı "düşük" sayılır: yük geçişinde / kablo düşümünde regülasyon kaybı.
_DROPOUT_PAY_V = 0.3
_ANAHTARLAMALI = re.compile(r"buck|boost|anahtarlamalı|switching|dc-dc", re.I)


def regulator_payi(board: Board, kayitlar: list[dict] | None = None) -> list[dict]:
    """Lineer regülatörlerin giriş payı (dropout denetimi) — TEK hesap yeri.

    ``sistem_analizi.termal`` alanları (vin_min_v, dropout_v, headroom_v,
    margin_v) ve tolerans bulgusu bu sonuçtan üretilir:

    * ``headroom_v`` = VIN(nominal) − VOUT
    * ``margin_v``   = VIN_min − VOUT − dropout (en kötü: IC kaydındaki en
      büyük düşüm; VIN_min yoksa nominal giriş) — < 0 ise regülatör
      düşüme girer, çıkış regüle edilemez.
    VIN_min: giriş rayı bir FB bölücülü regülatör çıkışıysa onun en kötü
    alt değeri (tolerans kaydı), sabit çıkışlı regülatörse çıkış toleransı
    (veri sayfası ya da kaynakta yazılı varsayım), seri diyotla
    besleniyorsa üst rayın VIN_min'i − Vf; konnektör girişinde bilinmez
    (null). Dropout yalnız IC kaydından; yoksa ``margin_v`` hesaplanmaz.
    """
    from .electrical import dropout
    k = _Ctx(board)
    f = k.f
    if kayitlar is None:
        kayitlar = (board.analysis.get("tolerans") or {}).get("kayitlar") or []
    fb_min = {e.get("rail"): e.get("min") for e in kayitlar
              if e.get("tur") == "regülatör çıkışı" and e.get("min") is not None}
    hesaplanan = {e.get("rail"): (e.get("min"), e.get("max")) for e in kayitlar
                  if e.get("tur") == "regülatör çıkışı"}

    def vin_min(ray: str, derinlik: int = 0) -> tuple[float | None, str | None]:
        if ray in fb_min:
            return fb_min[ray], "FB bölücüsü en kötü durum"
        if derinlik > 4:
            return None, None
        for e in f.pt_edges:
            if e.get("to") != ray:
                continue
            if e.get("kind") == "regulator":
                ar = k.ray_toleransi(ray, hesaplanan)
                return (ar[0], ar[2]) if ar else (None, None)
            if e.get("kind") == "diode":
                ust, kay = vin_min(e.get("from"), derinlik + 1)
                v_ust, v_alt = f.fixed.get(e.get("from")), f.fixed.get(ray)
                if ust is not None and v_ust is not None and v_alt is not None:
                    return ust - (v_ust - v_alt), f"{kay} − {e.get('via')} Vf"
        return None, None

    out = []
    for e in f.pt_edges:
        if e.get("kind") != "regulator":
            continue
        c = board.components.get(e.get("via"))
        vin, vout = f.fixed.get(e.get("from")), f.fixed.get(e.get("to"))
        if c is None or vin is None or vout is None or abs(vin) <= abs(vout):
            continue
        info = f.bilgi(c)
        metin = " ".join(str(v) for v in f.ozellikler(c).values())
        if _ANAHTARLAMALI.search(metin):
            continue
        x: dict = {"eleman": c.refdes, "vin_v": round(vin, 4), "vout_v": round(vout, 4),
                   "headroom_v": round(abs(vin) - abs(vout), 4)}
        vmin, kay = vin_min(e.get("from"))
        if vmin is not None:
            x["vin_min_v"] = round(vmin, 4)
            x["vin_min_kaynak"] = kay
        d = dropout(info)
        if d:
            x.update(d)
            dmax = d.get("dropout_max_v", d["dropout_v"])
            x["margin_v"] = round(abs(vmin if vmin is not None else vin) - abs(vout) - dmax, 4)
        out.append(x)
    return out


def analyze_tolerans(board: Board) -> dict:
    from .kontrol import gerilim_araligi
    k = _Ctx(board)
    f = k.f
    kayitlar, bulgular, hesaplanan = [], [], {}

    def ekle_bulgu(seviye, mesaj, parcalar, netler):
        bulgular.append({"seviye": seviye, "mesaj": mesaj, "parcalar": parcalar, "netler": netler})

    # 1) regülatör FB bölücüleri (önce: eşik kontrolleri bu aralıkları kullanır)
    sirali = []
    for ref in sorted(board.components):
        c = board.components[ref]
        if not f.ic_mi.get(ref):
            continue
        for p in c.pins:
            rol = f.rol(c, p)
            if rol in ("feedback", "uvlo", "enable", "reference") and p.net:
                sirali.append((0 if rol == "feedback" else 1, c, p, rol))
    sirali.sort(key=lambda x: (x[0], x[1].refdes, str(x[2].pin)))
    for _s, c, p, rol in sirali:
        bol = k.bolucu(p.net)
        if bol is None:
            continue
        rt, ray, rb = bol
        vrt, vrb = parse_r(rt.value), parse_r(rb.value)
        if not vrt or not vrb:
            continue
        tt, tkt = _r_tol(rt)
        tb, tkb = _r_tol(rb)
        metinler = f.pin_metinleri(c, p) + [str(v) for v in f.ozellikler(c).values()]
        etiket = f"{c.refdes}.{p.name or p.pin}"
        if rol == "feedback":
            vref = f.esik(c, p)
            if not vref:
                continue
            ar = esik_araligi(metinler, vref) or (vref, vref, "veri sayfasında tolerans yok")
            iadj = None
            for t in metinler:
                m = re.search(r"bias akım\w*[^.;]*?maks\.?\s*(\d+(?:[.,]\d+)?)\s*(µA|uA|nA)", t, re.I)
                if m:
                    iadj = float(m.group(1).replace(",", ".")) * (1e-9 if m.group(2) == "nA" else 1e-6)
                    break
            # çıkış rail'i: üst direncin öbür ucu (FB bölücüsünde üst rail = çıkış)
            out = ray
            nom = vref * (1 + vrt / vrb)
            vmin = ar[0] * (1 + vrt * (1 - tt) / (vrb * (1 + tb)))
            vmax = ar[1] * (1 + vrt * (1 + tt) / (vrb * (1 - tb))) + (iadj or 0) * vrt * (1 + tt)
            hesaplanan[out] = (vmin, vmax)
            e = {"tur": "regülatör çıkışı", "entegre": c.refdes, "pin": p.name, "rail": out,
                 "elemanlar": {"r_ust": rt.refdes, "r_alt": rb.refdes},
                 "nominal": round(nom, 4), "min": round(vmin, 4), "max": round(vmax, 4),
                 "formul": f"VOUT = VREF·(1 + Rüst/Ralt){' + IADJ·Rüst' if iadj else ''}",
                 "hesap": (f"min = {ar[0]:g}·(1 + {_f(vrt * (1 - tt), 'Ω')}/{_f(vrb * (1 + tb), 'Ω')})"
                           f" = {_f(vmin)}; max = {ar[1]:g}·(1 + {_f(vrt * (1 + tt), 'Ω')}/"
                           f"{_f(vrb * (1 - tb), 'Ω')})" + (f" + {iadj * 1e6:g} µA·{_f(vrt, 'Ω')}"
                                                            if iadj else "") + f" = {_f(vmax)}"),
                 "kaynaklar": {"vref": f"{ar[0]:g}–{ar[1]:g} V ({ar[2]})", "r_ust": tkt, "r_alt": tkb,
                               **({"iadj": f"maks {iadj * 1e6:g} µA (veri sayfası)"} if iadj else {})}}
            lo, klo, hi, khi = k.tuketici_araligi(out)
            kontrol = []
            if lo is not None:
                ok = vmin >= lo
                kontrol.append(f"en düşük çıkış {_f(vmin)} {'≥' if ok else '<'} {klo} alt sınırı {lo:g} V")
                if not ok:
                    ekle_bulgu("hata", f"{etiket}: {out} en kötü durumda {_f(vmin)}, {klo} "
                               f"besleme alt sınırı {lo:g} V'un altına inebilir", [c.refdes, rt.refdes,
                                                                                  rb.refdes], [out])
            if hi is not None:
                ok = vmax <= hi
                kontrol.append(f"en yüksek çıkış {_f(vmax)} {'≤' if ok else '>'} {khi} üst sınırı {hi:g} V")
                if not ok:
                    ekle_bulgu("hata", f"{etiket}: {out} en kötü durumda {_f(vmax)}, {khi} "
                               f"besleme üst sınırı {hi:g} V'u aşabilir", [c.refdes, rt.refdes,
                                                                           rb.refdes], [out])
            e["kontrol"] = kontrol
            kayitlar.append(e)
        elif rol in ("uvlo", "enable"):
            vth = f.esik(c, p)
            if not vth:
                continue
            ar = esik_araligi(metinler, vth) or (vth, vth, "veri sayfasında eşik toleransı yok")
            oran_min = (vrb * (1 - tb)) / (vrt * (1 + tt) + vrb * (1 - tb))
            oran_max = (vrb * (1 + tb)) / (vrt * (1 - tt) + vrb * (1 + tb))
            nom = vth * (vrt + vrb) / vrb
            tmin, tmax = ar[0] / oran_max, ar[1] / oran_min
            e = {"tur": "eşik", "entegre": c.refdes, "pin": p.name, "izlenen": ray,
                 "elemanlar": {"r_ust": rt.refdes, "r_alt": rb.refdes},
                 "nominal": round(nom, 4), "min": round(tmin, 4), "max": round(tmax, 4),
                 "formul": "V_tetik = VTH·(Rüst + Ralt)/Ralt",
                 "hesap": f"min = {ar[0]:g} V / {oran_max:.4g} = {_f(tmin)}; max = {ar[1]:g} V / "
                          f"{oran_min:.4g} = {_f(tmax)}",
                 "kaynaklar": {"vth": f"{ar[0]:g}–{ar[1]:g} V ({ar[2]})", "r_ust": tkt, "r_alt": tkb}}
            rt_ar = k.ray_toleransi(ray, hesaplanan)
            kontrol = []
            if rt_ar:
                rmin, rmax, rk = rt_ar
                e["izlenen_aralik"] = {"min": round(rmin, 4), "max": round(rmax, 4), "kaynak": rk}
                if rmin <= tmax:
                    kontrol.append(f"{ray} en düşük {_f(rmin)} ≤ en yüksek tetikleme {_f(tmax)} — "
                                   "normal toleransta yanlış tetikleme riski")
                    ekle_bulgu("hata", f"{etiket}: {ray} normal toleransında ({_f(rmin)}–{_f(rmax)}) "
                               f"eşik ({_f(tmin)}–{_f(tmax)}) aşılabilir → yanlış reset/UVLO",
                               [c.refdes, rt.refdes, rb.refdes], [ray])
                else:
                    kontrol.append(f"{ray} en düşük {_f(rmin)} > en yüksek tetikleme {_f(tmax)} — "
                                   f"pay {_f(rmin - tmax)}")
            lo, klo, _hi, _khi = k.tuketici_araligi(ray)
            if lo is not None:
                if tmin < lo:
                    kontrol.append(f"en düşük tetikleme {_f(tmin)} < {klo} alt sınırı {lo:g} V — "
                                   "tüketici kesilmeden önce algılama garanti değil")
                    ekle_bulgu("uyarı", f"{etiket}: tetikleme en kötü durumda {_f(tmin)}; {klo} "
                               f"{lo:g} V'ta çalışmayı bırakabilir — izleme geç kalır",
                               [c.refdes, rt.refdes, rb.refdes], [ray])
                else:
                    kontrol.append(f"en düşük tetikleme {_f(tmin)} ≥ {klo} alt sınırı {lo:g} V")
            e["kontrol"] = kontrol
            kayitlar.append(e)
        elif rol == "reference":
            vray = f.fixed.get(ray)
            if not vray:
                continue
            rt_ar = k.ray_toleransi(ray, hesaplanan) or (vray, vray, "")
            oran_min = (vrb * (1 - tb)) / (vrt * (1 + tt) + vrb * (1 - tb))
            oran_max = (vrb * (1 + tb)) / (vrt * (1 - tt) + vrb * (1 + tb))
            vmin, vmax = rt_ar[0] * oran_min, rt_ar[1] * oran_max
            nom = vray * vrb / (vrt + vrb)
            e = {"tur": "referans bölücüsü", "entegre": c.refdes, "pin": p.name, "kaynak_rail": ray,
                 "elemanlar": {"r_ust": rt.refdes, "r_alt": rb.refdes},
                 "nominal": round(nom, 4), "min": round(vmin, 4), "max": round(vmax, 4),
                 "formul": "V = Vrail·Ralt/(Rüst + Ralt)",
                 "kaynaklar": {"rail": rt_ar[2], "r_ust": tkt, "r_alt": tkb}}
            vlo, vhi, _a = gerilim_araligi(" ".join(f.pin_metinleri(c, p)))
            m = re.search(r"önerilen\D{0,20}(\d+(?:[.,]\d+)?)\s*(?:–|-)\s*(\d+(?:[.,]\d+)?)\s*V",
                          " ".join(metinler), re.I)
            if m:
                vlo, vhi = float(m.group(1).replace(",", ".")), float(m.group(2).replace(",", "."))
            if vlo is not None and vhi is not None:
                ok = vlo <= vmin and vmax <= vhi
                e["kontrol"] = [f"{_f(vmin)}–{_f(vmax)} {'içinde' if ok else 'DIŞINDA'}: önerilen "
                                f"{vlo:g}–{vhi:g} V"]
                if not ok:
                    ekle_bulgu("uyarı", f"{etiket}: referans {_f(vmin)}–{_f(vmax)}, önerilen "
                               f"{vlo:g}–{vhi:g} V dışında", [c.refdes, rt.refdes, rb.refdes], [p.net])
            kayitlar.append(e)

    # 1b) lineer regülatör giriş payı (dropout): bulgu burada, alanlar
    #     sistem_analizi.termal'de (aynı hesap: regulator_payi)
    for x in regulator_payi(board, kayitlar):
        m = x.get("margin_v")
        if m is None or m >= _DROPOUT_PAY_V:
            continue
        vin_s = (f"VIN_min {_f(x['vin_min_v'])} ({x['vin_min_kaynak']})" if "vin_min_v" in x
                 else f"VIN {_f(x['vin_v'])}")
        dmax = x.get("dropout_max_v", x["dropout_v"])
        if m < 0:
            ekle_bulgu("hata", f"{x['eleman']}: {vin_s} − VOUT {_f(x['vout_v'])} < dropout "
                       f"{_f(dmax)} (pay {_f(m)}) — regülatör düşüme girer, çıkış regüle "
                       "edilemez", [x["eleman"]], [])
        else:
            ekle_bulgu("uyarı", f"{x['eleman']}: giriş payı düşük — {vin_s} − VOUT "
                       f"{_f(x['vout_v'])} − dropout {_f(dmax)} = {_f(m)} "
                       f"(< {_DROPOUT_PAY_V:g} V)", [x["eleman"]], [])

    # 2) op-amp kazancı
    for dev in (board.analysis.get("opamps") or {}).get("devices") or []:
        for ch in dev.get("channels") or []:
            el = ch.get("elements") or {}
            rf = (el.get("rf") or [None])[0]
            rg = (el.get("rg") or [None])[0]
            if not rf or not rg:
                continue
            crf, crg = board.components.get(rf.split(" ")[0]), board.components.get(rg.split(" ")[0])
            if crf is None or crg is None:
                continue
            vf, vg = parse_r(crf.value), parse_r(crg.value)
            if not vf or not vg:
                continue
            tf, tkf = _r_tol(crf)
            tg, tkg = _r_tol(crg)
            evir = "inverting" in str(ch.get("config")) or (ch.get("gain") or {}).get("v_per_v", 1) < 0
            if evir:
                nom, gmin, gmax = -vf / vg, -vf * (1 - tf) / (vg * (1 + tg)), -vf * (1 + tf) / (vg * (1 - tg))
                formul = "G = −Rf/Rg"
            else:
                nom = 1 + vf / vg
                gmin, gmax = 1 + vf * (1 - tf) / (vg * (1 + tg)), 1 + vf * (1 + tf) / (vg * (1 - tg))
                formul = "G = 1 + Rf/Rg"
            kayitlar.append({"tur": "op-amp kazancı", "entegre": dev.get("refdes"),
                             "kat": ch.get("label"), "elemanlar": {"rf": crf.refdes, "rg": crg.refdes},
                             "nominal": round(nom, 4), "min": round(min(gmin, gmax), 4),
                             "max": round(max(gmin, gmax), 4), "formul": formul,
                             "hesap": f"G aralığı {min(gmin, gmax):.4g} – {max(gmin, gmax):.4g} "
                                      f"(nominal {nom:.4g}, ±%{abs(gmax - nom) / abs(nom) * 100:.2g})",
                             "kaynaklar": {"rf": tkf, "rg": tkg}})

    # 3) RC süzgeçler
    for c in sorted(board.components.values(), key=lambda x: x.refdes):
        if not (c.role or "").startswith("RC filtre seri direnci"):
            continue
        vr = parse_r(c.value)
        ns = c.connected_nets()
        cap = next((x for n in ns for x, _p in f.on_net.get(n, [])
                    if x.type == "Capacitor" and (x.role or "").startswith("RC filtre kondansatörü")),
                   None)
        if cap is None or not vr:
            continue
        cv = parse_c(cap.value)
        if not cv:
            continue
        tr, tkr = _r_tol(c)
        tc, tkc = _c_tol(cap)
        import math
        nom = 1 / (2 * math.pi * vr * cv)
        fmin = 1 / (2 * math.pi * vr * (1 + tr) * cv * (1 + tc))
        fmax = 1 / (2 * math.pi * vr * (1 - tr) * cv * (1 - tc))
        kayitlar.append({"tur": "RC kesim frekansı", "elemanlar": {"r": c.refdes, "c": cap.refdes},
                         "nominal": round(nom, 3), "min": round(fmin, 3), "max": round(fmax, 3),
                         "formul": "fc = 1/(2π·R·C)",
                         "hesap": f"fc {_f(fmin, 'Hz')} – {_f(fmax, 'Hz')} (nominal {_f(nom, 'Hz')})",
                         "kaynaklar": {"r": tkr, "c": tkc}})

    sonuc = {"kayitlar": kayitlar, "bulgular": bulgular,
             "ozet": {"kayit": len(kayitlar), "bulgu": len(bulgular)},
             "varsayimlar": [f"BOM'da tolerans yazmayan dirençler ±%{_R_TOL_VARSAYIM * 100:g}, "
                             f"kondansatörler ±%{_C_TOL_VARSAYIM * 100:g}; regülatör çıkış toleransı "
                             f"veri sayfasında yoksa ±%{_RAY_TOL_VARSAYIM * 100:g} (kaynak alanında yazar)",
                             "en kötü durum: toleranslar aynı anda en elverişsiz yönde (aritmetik)"]}
    board.analysis["tolerans"] = sonuc
    return sonuc


def tolerans_metni(t: dict | None) -> list[str]:
    if not t:
        return ["Tolerans analizi yok."]
    s = [f"Tolerans / en kötü durum: {t['ozet']['kayit']} hesap, {t['ozet']['bulgu']} bulgu"]
    for e in t["kayitlar"]:
        bas = f"• {e['tur']}" + (f" — {e['entegre']}.{e['pin']}" if e.get("pin") else
                                 f" — {e['entegre']}" if e.get("entegre") else
                                 " — " + "/".join(e.get("elemanlar", {}).values()))
        bas += f": nominal {e['nominal']:g}, aralık {e['min']:g} – {e['max']:g} ({e['formul']})"
        s.append(bas)
        if e.get("hesap"):
            s.append(f"    {e['hesap']}")
        for kk in e.get("kontrol") or []:
            s.append(f"    ▸ {kk}")
        s.append("    kaynak: " + "; ".join(f"{a}: {b}" for a, b in e.get("kaynaklar", {}).items()))
    for b in t["bulgular"]:
        s.append(f"[{b['seviye'].upper()}] {b['mesaj']}")
    return s
