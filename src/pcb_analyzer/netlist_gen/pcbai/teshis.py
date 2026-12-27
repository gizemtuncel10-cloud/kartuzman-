"""Ölçümden arıza teşhisi — teknisyenin ölçtüğü gerilimlerle olası arızalı
parçaları sıralar.

Arıza analizi (``fault.py``) her senaryo için bir **ölçüm imzası** üretir:
etkilenen her net için sağlam ve arızalı gerilim ve durum (kayıp / değişir /
yüzer / maksimum / kontrolsüz). Bu modül:

1. Her senaryonun ölçülen netlerdeki **beklenen** değerini kurar: imzadaki
   değer; imzada yoksa rail değişikliği (kayıp, kaçan çıkış) DC çözüme
   uygulanarak türetilen değer; o da yoksa kartın sağlam (nominal) değeri.
2. Ölçümle karşılaştırır (tolerans: max(0.15 V, %5)) ve puanlar: açıkladığı
   sapma +1, çelişki −1, beklenene uyan sağlam ölçüm +0.3, yüzer net için
   sapma varsa +0.5.
3. Sapmaları açıklamayan senaryoları eler; en olası arızaları, açıkladığı
   ve çeliştiği ölçümlerle verir.
4. İlk adaylar arasında ayrım yapacak **sonraki ölçümü** önerir (adayların
   beklediği değerlerin en çok ayrıştığı net).

Hiçbir ölçüm nominalden sapmıyorsa "ölçümler beklenen değerlerde" der.
"""
from __future__ import annotations

import re

from .model import Board

_TOL_V, _TOL_ORAN = 0.15, 0.05


def _tol(v: float | None) -> float:
    return max(_TOL_V, _TOL_ORAN * abs(v or 0.0))


def nominal(board: Board, ctx=None) -> dict[str, float]:
    """Kartın sağlam DC gerilimleri: sabit rail'ler + DC çözüm."""
    from . import fault
    ctx = ctx or fault.baglam(board)
    out = {n: float(v) for n, v in ctx.fixed.items() if v is not None}
    for n, e in ((board.analysis.get("net_values") or {}).get("by_net") or {}).items():
        if isinstance(e, dict) and e.get("voltage") is not None:
            out.setdefault(n, float(e["voltage"]))
    return out


def olcum_coz(board: Board, metin: str) -> dict[str, float]:
    """Metinden ölçümler: '3V3=0', '5V_REG: 5.1V', 'SENSE_3V3 459mV', '12V 11,8 V'."""
    ust = {n.upper(): n for n in board.nets}
    out: dict[str, float] = {}
    for m in re.finditer(r"([A-Za-z0-9_.+\-/#$]+)\s*(?:=|:|\s)\s*(-?\d+(?:[.,]\d+)?)\s*(mV|V)?\b",
                         metin):
        ad = ust.get(m.group(1).upper())
        if ad is None:
            continue
        v = float(m.group(2).replace(",", "."))
        if (m.group(3) or "").lower() == "mv":
            v /= 1000.0
        out[ad] = v
    return out


class _Beklenti:
    """Senaryonun ölçülen netlerdeki beklenen değeri (rail değişimi DC'ye yayılır)."""

    def __init__(self, board: Board, ctx, nom: dict, netler: list[str]):
        self.board, self.ctx, self.nom, self.netler = board, ctx, nom, netler
        self._onb: dict[tuple, dict] = {}

    def __call__(self, imza: dict) -> dict[str, tuple]:
        """net → (beklenen değer ya da None, durum, kaynak)."""
        out = {}
        ray_deg = tuple(sorted((n, x["arizali"]) for n, x in imza.items()
                               if n in self.ctx.fixed and x.get("arizali") is not None))
        turev = self._turev(ray_deg) if ray_deg else {}
        for n in self.netler:
            if n in imza:
                x = imza[n]
                out[n] = (x.get("arizali"), x.get("durum"), "imza")
            elif n in turev and turev[n] is not None and self.nom.get(n) is not None and \
                    abs(turev[n] - self.nom[n]) > _tol(self.nom[n]):
                out[n] = (turev[n], "türev", "rail değişiminden DC çözüm")
            else:
                out[n] = (self.nom.get(n), "sağlam", "nominal")
        return out

    def _turev(self, ray_deg: tuple) -> dict:
        if ray_deg not in self._onb:
            fixed = dict(self.ctx.fixed)
            for n, v in ray_deg:
                fixed[n] = v
            hedef = [n for n in self.netler if n not in fixed]
            try:
                self._onb[ray_deg] = self.ctx.coz(self.ctx.r_edges, self.ctx.diodes, fixed,
                                                  hedef) if hedef else {}
            except Exception:  # noqa: BLE001
                self._onb[ray_deg] = {}
            for n, v in ray_deg:
                self._onb[ray_deg][n] = v
        return self._onb[ray_deg]


def _senaryolar(fa: dict):
    for p in fa.get("components") or []:
        for m in p.get("modlar") or []:
            yield p, m


def teshis(board: Board, olcumler: dict[str, float], fa: dict | None = None,
           azami: int = 10, ctx=None) -> dict:
    """Ölçülen gerilimlerle olası arızalar (puan sırasıyla)."""
    from . import fault
    ctx = ctx or fault.baglam(board)
    if fa is None:
        fa = board.analysis.get("fault_analysis") or fault.analyze_faults(board)
        board.analysis.pop("fault_analysis", None)
    nom = nominal(board, ctx)
    netler = sorted(olcumler)
    sapan = [n for n in netler if nom.get(n) is not None and
             abs(olcumler[n] - nom[n]) > _tol(nom[n])]
    out = {"olcumler": olcumler,
           "nominal": {n: nom.get(n) for n in netler},
           "sapan_olcumler": sapan, "adaylar": []}
    if not sapan:
        out["sonuc"] = ("Ölçümler kartın beklenen (sağlam) değerlerinde — bu netlerde DC "
                        "arıza görünmüyor" + ("" if all(n in nom for n in netler) else
                                              "; bazı netlerin nominal değeri bilinmiyor"))
        return out
    bek = _Beklenti(board, ctx, nom, netler)
    adaylar = []
    for p, m in _senaryolar(fa):
        imza = m.get("imza") or {}
        if not imza:
            continue
        beklenen = bek(imza)
        puan, aciklanan, celisen = 0.0, [], []
        for n in netler:
            olc = olcumler[n]
            v, durum, kaynak = beklenen[n]
            if durum == "yüzer":
                if nom.get(n) is not None and abs(olc - nom[n]) > _tol(nom[n]):
                    puan += 0.5
                    aciklanan.append(f"{n}: {olc:g} V (bu arızada yüzer/tanımsız)")
                continue
            if durum in ("kontrolsüz", "maksimum") and v is None:
                ref = nom.get(n)
                if ref is not None and olc > ref * 1.1:
                    puan += 1
                    aciklanan.append(f"{n}: {olc:g} V (bu arızada kontrolsüz yükselir)")
                else:
                    puan -= 1
                    celisen.append(f"{n}: {olc:g} V (bu arızada kontrolsüz yükselmeliydi)")
                continue
            if v is None:
                continue
            uyar = abs(olc - v) <= _tol(v)
            sapma = n in sapan
            if uyar and (sapma or durum != "sağlam"):
                puan += 1
                aciklanan.append(f"{n}: ölçüm {olc:g} V ≈ beklenen {v:g} V ({durum})")
            elif uyar:
                puan += 0.3
            else:
                puan -= 1
                celisen.append(f"{n}: ölçüm {olc:g} V, bu arızada beklenen {v:g} V ({kaynak})")
        if not aciklanan or not any(n.split(":")[0] in sapan for n in aciklanan):
            continue
        adaylar.append({"refdes": p["refdes"], "mod": m["mod"], "etiket": m.get("etiket"),
                        **({"deger": m["deger"]} if m.get("deger") else {}),
                        "puan": round(puan, 2), "onem": m.get("onem"),
                        "aciklanan": aciklanan, "celisen": celisen,
                        "ne_olur": m.get("ozet"), "_bek": beklenen})
    adaylar.sort(key=lambda a: (-a["puan"], len(a["celisen"]), a["refdes"]))
    ilk = adaylar[:azami]
    # sonraki ölçüm önerisi: ilk adayların imzalarında ayrışan, ölçülmemiş net
    if len(ilk) >= 2:
        aday_netler = set()
        for p, m in _senaryolar(fa):
            if any(a["refdes"] == p["refdes"] and a["mod"] == m["mod"] and
                   a.get("deger") == m.get("deger") for a in ilk[:5]):
                aday_netler |= set((m.get("imza") or {}).keys())
        aday_netler -= set(netler)
        if aday_netler:
            bek2 = _Beklenti(board, ctx, nom, sorted(aday_netler))
            en_iyi, fark = None, 0.0
            imzalar = []
            for p, m in _senaryolar(fa):
                for a in ilk[:5]:
                    if a["refdes"] == p["refdes"] and a["mod"] == m["mod"] and \
                            a.get("deger") == m.get("deger"):
                        imzalar.append((a["refdes"], bek2(m.get("imza") or {})))
            for n in sorted(aday_netler):
                degerler = [b[n][0] for _r, b in imzalar if b[n][0] is not None]
                if len(degerler) >= 2 and max(degerler) - min(degerler) > fark:
                    en_iyi, fark = n, max(degerler) - min(degerler)
            if en_iyi:
                out["sonraki_olcum"] = {
                    "net": en_iyi, "nominal": nom.get(en_iyi),
                    "adaylara_gore": {r: b[en_iyi][0] for r, b in imzalar},
                    "neden": f"ilk adaylar bu netde {fark:.3g} V'a kadar farklı değer bekliyor"}
    # gerilim imzası aynı olan adaylar: kısa devre ile açık/arızalı ayrımı
    # enerjisiz direnç ölçümüyle yapılır
    if ilk and "sonraki_olcum" not in out:
        kisa = [a for a in ilk[:6] if a["mod"] in ("kisa", "ds_kisa", "gs_kisa", "gd_kisa",
                                                   "pin_kisa")]
        diger = [a for a in ilk[:6] if a not in kisa]
        if kisa and diger:
            netler_kisa = sorted({n for n in sapan
                                  if any(n in x for a in kisa for x in a["aciklanan"])})
            hat = netler_kisa[0] if netler_kisa else sapan[0]
            out["ayrim_onerisi"] = (
                f"Adayların gerilim imzası aynı. Kartı enerjisiz bırakıp {hat}–GND direncini "
                f"ölçün: ≈0 Ω ise kısa devre adayları ({', '.join(a['refdes'] for a in kisa)}) — "
                "akım sınırlı beslemeyle ısınan parçayı bulun; normal değerdeyse "
                f"{', '.join(a['refdes'] for a in diger)}")
    for a in ilk:
        a.pop("_bek", None)
    out["adaylar"] = ilk
    out["aday_sayisi"] = len(adaylar)
    if not ilk:
        out["sonuc"] = ("Sapan ölçümleri açıklayan tek parça arızası bulunamadı — çoklu arıza, "
                        "dinamik (AC) arıza ya da ölçüm hatası olabilir")
    return out


def teshis_metni(t: dict) -> list[str]:
    s = ["Ölçümler: " + ", ".join(f"{n} = {v:g} V (nominal "
                                   f"{t['nominal'].get(n) if t['nominal'].get(n) is not None else '?'}"
                                   f"{' V' if t['nominal'].get(n) is not None else ''})"
                                   for n, v in t["olcumler"].items())]
    if t.get("sapan_olcumler"):
        s.append("Nominalden sapan: " + ", ".join(t["sapan_olcumler"]))
    if t.get("sonuc"):
        s.append(t["sonuc"])
    for i, a in enumerate(t.get("adaylar") or [], 1):
        s.append(f"{i}. {a['refdes']} — {a['etiket']} [puan {a['puan']:g}, önem {a['onem']}]")
        for x in a["aciklanan"]:
            s.append(f"     ✔ {x}")
        for x in a["celisen"]:
            s.append(f"     ✖ {x}")
    if t.get("ayrim_onerisi"):
        s.append("Ayrım önerisi: " + t["ayrim_onerisi"])
    so = t.get("sonraki_olcum")
    if so:
        s.append(f"Ayrım için sonraki ölçüm: {so['net']} (nominal {so['nominal']}) — "
                 + ", ".join(f"{r}: {v:g} V" if v is not None else f"{r}: ?"
                             for r, v in so["adaylara_gore"].items()))
    return s
