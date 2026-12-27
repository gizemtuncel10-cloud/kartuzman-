"""Entegre düzeyi tasarım denetimleri (tasarım doğrulamanın parçası).

* **Pin başına dekuplaj**: rail’deki her dekuplaj kondansatörü TEK entegreye
  atanır (bloklama üyeliği → refdes numara grubu → rail’de tek aday); bir
  kondansatör birden çok entegrenin gereksinimini karşılamaz.
* **Netlistte olmayan pinler**: ``signal_review.netlistte_olmayan_pinler``
  entegre × seviye başına TEK bulguya çevrilir (TD.EKSIK_PIN).
* **Zamanlama**: veri sayfası formülü/boşta süresi olan zamanlama pinleri
  için nominal süre (TPS3808 CT: tD = CT(nF)/175 + 0.5 ms).
* **MOSFET sürme**: sürme gerilimi ↔ VGS(th)/RDS(on) koşulu, ID(maks);
  parça kaydı aile eşleşmesiyle de (düşük güven) bulunabilir.
* **Kök neden birleştirme**: aynı nedeni anlatan bulgular tek bulguda.

``tasarim_dogrulama.analyze_tasarim`` çağırır; ortak yardımcılar oradan.
"""
from __future__ import annotations

import re

from .classify import is_ic
from .model import Board, Component, Pin
from .tasarim_dogrulama import (HATA, UYARI, UYUMSUZ, _BESLEME_PIN, _C_DEGER, _CIFT,
                                _SIRA, _TOPRAK_PIN, _cumleler, _deger, _eleman_metni, _fmt,
                                _Kart, _norm, _sinir, _sinir_metni, _sinir_sonucu)
from .topology import parse_r


# ---------------------------------------------------------------- dekuplaj ataması
def _numara_grubu(refdes: str) -> str | None:
    """Sayfa/blok numarası: C3002 → "30", U0101 → "01" (en az 3 hane)."""
    m = re.search(r"(\d{3,})$", refdes or "")
    return m.group(1)[:-2] if m else None


def _besleme_pini_mi(p: Pin) -> bool:
    tip = (p.pintype or "").lower()
    if tip == "power_out" or _TOPRAK_PIN.match(_norm(p.name)):
        return False
    return tip == "power_in" or bool(_BESLEME_PIN.match(_norm(p.name)))


def dekuplaj_atamasi(k: "_Kart") -> tuple[dict, dict]:
    """Rail’deki her dekuplaj kondansatörünü (rail ↔ toprak) TEK bir
    entegreye atar → ``{(refdes, rail): [(C, neden)]}``, atanamayanlar
    ``{rail: [C]}``. Adaylar: rail’e besleme pini bağlı entegreler ve rail’i
    üreten regülatör (çıkış kondansatörü). Sıra: bloklama üyeliği → refdes
    numara grubu → rail’de tek aday."""
    b = k.board
    blok: dict[str, set] = {}
    for bl in (b.analysis.get("bloklama") or {}).get("bloklar") or []:
        if isinstance(bl, dict):
            for ref in bl.get("uyeler") or {}:
                blok.setdefault(ref, set()).add(bl.get("ad"))
    aday: dict[str, list[str]] = {}
    for comp in sorted(b.components.values(), key=lambda c: c.refdes):
        if not is_ic(comp) or not comp.populated:
            continue
        for p in comp.pins:
            if p.net in k.power and p.net not in k.ground and _besleme_pini_mi(p):
                if comp.refdes not in aday.setdefault(p.net, []):
                    aday[p.net].append(comp.refdes)
    for ray, r in k.rails.items():
        for u in r.get("produced_by") or []:
            c = b.components.get(u)
            if c is not None and is_ic(c) and u not in aday.setdefault(ray, []):
                aday[ray].append(u)
    atama: dict[tuple, list] = {}
    serbest: dict[str, list] = {}
    for ray, ics in aday.items():
        caps = sorted((c for c in k.iki_uclu.get(ray, []) if c.type == "Capacitor" and
                       any(n in k.ground for n in c.connected_nets())),
                      key=lambda c: c.refdes)
        for c in caps:
            secilen, neden = [r for r in ics if blok.get(r, set()) & blok.get(c.refdes, set())], \
                "blok"
            if len(secilen) != 1:
                g = _numara_grubu(c.refdes)
                grup = [r for r in (secilen or ics) if g and _numara_grubu(r) == g]
                if len(grup) == 1:
                    secilen, neden = grup, "refdes numarası"
            if len(secilen) != 1 and len(ics) == 1:
                secilen, neden = ics, "rail’de tek entegre"
            if len(secilen) == 1:
                atama.setdefault((secilen[0], ray), []).append((c, neden))
            else:
                serbest.setdefault(ray, []).append(c)
    return atama, serbest


def baska_atanan(k: "_Kart", ray: str, haric: str) -> str:
    parca = [f"{c.refdes}→{r}" for (r, n), cs in sorted(k.dekuplaj.items())
             if n == ray and r != haric for c, _ne in cs]
    parca += [f"{c.refdes} atanamadı" for c in k.dek_serbest.get(ray, [])]
    return ", ".join(parca)


def _c_gereksinimi(k: "_Kart", comp: Component, p: Pin) -> tuple[str | None, dict]:
    """Pinin veri sayfası dekuplaj gereksinimi (cümle, sınır)."""
    kayit = k.pin_kaydi(comp, p)
    for cumle in _cumleler(kayit.get("baglanti") or ""):
        if not _CIFT.search(cumle) and _C_DEGER.search(cumle) and \
                re.search(r"kondansat|capacitor|baypas|bypass|dekuplaj|decoupl", cumle, re.I):
            return cumle, _sinir(cumle, "C")
    return None, {}


def dekuplaj_raporu(k: "_Kart") -> dict:
    """Entegre × rail başına: besleme pinleri, atanmış kondansatörler, toplam
    µF, veri sayfası gereksinimi (yazıyorsa)."""
    satir = []
    ics: dict[tuple, list] = {}
    for comp in sorted(k.board.components.values(), key=lambda c: c.refdes):
        if not is_ic(comp) or not comp.populated:
            continue
        for p in comp.pins:
            if p.net in k.power and p.net not in k.ground and _besleme_pini_mi(p):
                ics.setdefault((comp.refdes, p.net), []).append(p)
    for (ref, ray), pins in sorted(ics.items()):
        comp = k.board.components[ref]
        caps = k.dekuplaj.get((ref, ray), [])
        toplam = sum(_deger(c) or 0 for c, _n in caps)
        gerek = None
        for p in pins:
            cumle, sn = _c_gereksinimi(k, comp, p)
            if sn:
                gerek = sn
                break
        e = {"refdes": ref, "ray": ray,
             "pinler": [f"{p.pin} {p.name}" if p.name else str(p.pin) for p in pins],
             "kondansatorler": [f"{_eleman_metni(c)} [{n}]" for c, n in caps],
             "toplam_uF": round(toplam * 1e6, 4)}
        if gerek:
            e["gereksinim"] = _sinir_metni(gerek, "C").strip("()") + " (veri sayfası)"
            e["sonuc"] = _sinir_sonucu(toplam, gerek, "C", yalniz_alt=True)[0] if caps else UYUMSUZ
        elif not caps:
            e["sonuc"] = "atanmış C yok"
        satir.append(e)
    raylar = []
    for ray in sorted({r for _x, r in ics}):
        caps = [c for c in k.iki_uclu.get(ray, []) if c.type == "Capacitor" and
                any(n in k.ground for n in c.connected_nets())]
        raylar.append({"ray": ray,
                       "besleme_pini": sum(len(v) for (r, n), v in ics.items() if n == ray),
                       "kondansator": len(caps),
                       "toplam_uF": round(sum(_deger(c) or 0 for c in caps) * 1e6, 4),
                       **({"atanamayan": [c.refdes for c in k.dek_serbest[ray]]}
                          if k.dek_serbest.get(ray) else {})})
    return {"entegreler": satir, "raylar": raylar}



# ---------------------------------------------------------------- netlistte olmayan pinler
_SINIF_METNI = {
    "yuzer_giris": "bağlı değilse yüzen giriş",
    "besleme_eksik": "besleme (o bölüm beslenmez)",
    "toprak_eksik": "toprak pini",
    "ic_besleme_cikisi": "dahili regülatör çıkışı — kondansatörü yok",
    "baglanti_gerekli": "veri sayfası harici eleman ister",
}


def eksik_pin_bulgulari(board: Board) -> list[dict]:
    """``signal_review.netlistte_olmayan_pinler`` → entegre × seviye başına
    TEK bulgu (pinler işlevine göre gruplu). Ayrıntı signal_review'da kalır."""
    sr = board.analysis.get("signal_review") or {}
    out = []
    for e in sr.get("netlistte_olmayan_pinler") or []:
        if not isinstance(e, dict):
            continue
        kapsam = (f"netlistte {e.get('netlistte_pin')}/{e.get('veritabaninda_pin')} pin"
                  + ("; kısmi netlist olabilir" if e.get("guven") == "düşük" else ""))
        for sev in (HATA, UYARI):
            pins = [p for p in e.get("pinler") or [] if p.get("seviye") == sev]
            if not pins:
                continue
            grup: dict[str, dict[str, list[str]]] = {}
            for p in pins:
                etiket = p.get("islev") or _SINIF_METNI.get(p.get("sinif"), p.get("sinif"))
                grup.setdefault(etiket, {}).setdefault(str(p.get("ad")), []).append(
                    str(p.get("pin") or ""))
            parca = "; ".join(
                f"{g}: " + ", ".join(ad + (f"({', '.join(n for n in nos if n)})"
                                           if any(nos) else "") for ad, nos in v.items())
                for g, v in grup.items())
            ek = ""
            if "PWM girişi" in grup:
                ek = " — PWM girişleri yoksa kapı sürücü çıkışlarını komut eden sinyal yok"
            out.append({"kural": "TD.EKSIK_PIN", "seviye": sev, "kaynak": "datasheet-pin",
                        "mesaj": f"{e['refdes']} ({e.get('parca')}): netlistte olmayan "
                                 f"{len(pins)} pin — {parca}{ek} [{kapsam}]",
                        "parcalar": [e["refdes"]], "netler": [], "guven": e.get("guven"),
                        "kanit": "IC veritabanı pin listesi ↔ netlist "
                                 "(signal_review.netlistte_olmayan_pinler)"})
    return out


# ---------------------------------------------------------------- zamanlama
def zamanlama_raporu(k: "_Kart") -> list[dict]:
    """Zamanlama pinleri (rol "timing"): veri sayfası formülü ve kartın
    kondansatörüyle nominal süre; pin boştaysa/netlistte yoksa veri
    sayfasının boşta değeri. Yalnız sayısal sonuç üretilebilenler listelenir."""
    from .dsnot import fmt_sure, zamanlama
    from .pinrole import pin_rolu
    out = []
    eksik = {(e.get("refdes"), str(p.get("ad"))): p
             for e in (k.board.analysis.get("signal_review") or {}).get(
                 "netlistte_olmayan_pinler") or [] if isinstance(e, dict)
             for p in e.get("pinler") or []}
    for comp in sorted(k.board.components.values(), key=lambda c: c.refdes):
        if not is_ic(comp) or not comp.populated or not k.kayitli(comp):
            continue
        bilgi = k.bilgi(comp)
        ts = bilgi.get("teknik_ozellikler") if isinstance(bilgi.get("teknik_ozellikler"),
                                                          dict) else None
        adaylar = [(p.name, p, k.pin_kaydi(comp, p)) for p in comp.pins]
        adaylar += [(e.get("ad"), None, {"gorev": e.get("gorev"), "baglanti": e.get("baglanti"),
                                         "elektriksel": e.get("elektriksel")})
                    for e in bilgi.get("pinler") or []
                    if isinstance(e, dict) and (comp.refdes, str(e.get("ad"))) in eksik]
        for ad, p, kayit in adaylar:
            if pin_rolu(ad, kayit.get("gorev")) != "timing":
                continue
            metin = [kayit.get(x) for x in ("gorev", "elektriksel", "baglanti", "notlar")]
            caps = []
            if p is not None and p.net and p.net not in k.ground:
                caps = [y[0] for y in k.elemanlar(p.net, set(k.ground), {"Capacitor"}, 1)]
            cf = sum(_deger(c) or 0 for c in caps) or None
            z = zamanlama(metin, ts, ad, cf)
            e = {"refdes": comp.refdes, "pin": str(p.pin) if p is not None else None, "ad": ad}
            if caps and z.get("nominal_s"):
                e.update({"durum": f"{', '.join(_eleman_metni(c) for c in caps)} ile",
                          "deger_s": round(z["nominal_s"], 6),
                          "metin": f"{fmt_sure(z['nominal_s'])}",
                          "hesap": f"{z['formul']} → C = {_fmt(cf, 'C')}"})
                if z.get("acik_s"):
                    e["c_yoksa"] = fmt_sure(z["acik_s"]) + (
                        f" ({fmt_sure(z['acik_aralik_s'][0])}–{fmt_sure(z['acik_aralik_s'][1])})"
                        if z.get("acik_aralik_s") else "")
            elif not caps and z.get("acik_s") and (p is None or k.dugum(p.net) < 2):
                e.update({"durum": "netlistte yok — boşta" if p is None else "boşta",
                          "deger_s": round(z["acik_s"], 6),
                          "metin": fmt_sure(z["acik_s"]) + (
                              f" ({fmt_sure(z['acik_aralik_s'][0])}–"
                              f"{fmt_sure(z['acik_aralik_s'][1])})"
                              if z.get("acik_aralik_s") else ""),
                          "hesap": f"veri sayfası: {z['acik_cumle']}"})
            else:
                continue
            e["nicelik"] = (z.get("nicelik") or "t") + " (" + (
                str(kayit.get("gorev") or "zamanlama").split(".")[0][:50]) + ")"
            out.append(e)
    return out


# ---------------------------------------------------------------- MOSFET sürme
def mosfet_surme(k: "_Kart") -> tuple[list[dict], list[dict]]:
    """Anahtar MOSFET'lerinde sürme gerilimi ↔ VGS(th) ve RDS(on) koşulu,
    yük akımı ↔ ID(maks). Parça kaydı birebir/alias ya da AİLE eşleşmesiyle
    (2N7002 → 2N7002K-T1-E3; düşük güven) bulunur. Sürme gerilimi eleman
    analizinden (vgs_on_v); bilinmeyen değer bilinmiyor kalır."""
    from .dsnot import mosfet_parametreleri
    el = (k.board.analysis.get("eleman_analizi") or {}).get("elemanlar") or {}
    kayitlar, bulgular = [], []
    if k._icdb is None:
        try:
            from .knowledge.icdb import ICDatabase
            k._icdb = ICDatabase()
        except Exception:  # noqa: BLE001
            k._icdb = False
    for st in (k.board.analysis.get("transistors") or {}).get("stages") or []:
        if not isinstance(st, dict) or st.get("polarity") not in ("nmos", "pmos"):
            continue
        ref = st.get("refdes")
        comp = k.board.components.get(ref)
        if comp is None or not comp.populated:
            continue
        rec = None
        for key in (comp.manufacturer_pn, comp.part_number, comp.value):
            r = k._icdb.get(key) if (k._icdb and key) else None
            if r and r.get("source") != "llm" and \
                    r.get("matched_by") in ("birebir", "alias", "aile-eşleşmesi"):
                rec = r
                break
        if rec is None:
            continue
        mp = mosfet_parametreleri(rec)
        if not mp:
            continue
        e = el.get(ref) or {}
        vgs = e.get("vgs_on_v")
        aile = rec.get("matched_by") == "aile-eşleşmesi"
        kay = {"refdes": ref, "kayit": rec.get("part_number"), "eslesme": rec.get("matched_by"),
               "guven": "düşük" if aile else "yüksek", **mp}
        if vgs is not None:
            kay["vgs_surme_v"] = vgs
        hesap, seviye = [], None
        th = (mp.get("vgs_th") or {}).get("max")
        rds = mp.get("rds_on") or []
        if vgs is not None and th is not None:
            if abs(vgs) < th:
                seviye = HATA
                hesap.append(f"VGS {vgs:g} V < VGS(th) maks. {th:g} V — MOSFET açılmayabilir")
            elif rds and abs(vgs) < rds[0]["vgs"]:
                seviye = UYARI
                hesap.append(f"VGS {vgs:g} V ≥ VGS(th) maks. {th:g} V ama RDS(on) en düşük "
                             f"VGS = {rds[0]['vgs']:g} V'ta tanımlı (maks. "
                             f"{_fmt(rds[0]['max'], 'R') if rds[0].get('max') else '?'}) — "
                             f"{vgs:g} V'ta iletim direnci garanti değil")
            else:
                hesap.append(f"VGS {vgs:g} V ≥ VGS(th) maks. {th:g} V"
                             + (f"; RDS(on) {rds[0]['vgs']:g} V'ta tanımlı" if rds else ""))
        elif vgs is None:
            hesap.append("sürme gerilimi bilinmiyor (sürücü beslemesi çözülemedi)")
        idm = mp.get("id_maks_a")
        ia = e.get("id_a")
        if idm is not None:
            if ia is not None:
                if ia > idm:
                    seviye = HATA
                hesap.append(f"ID {_fmt_a(ia)} / ID(maks) {_fmt_a(idm)}"
                             + (" — AŞILIYOR" if ia > idm else ""))
            else:
                yuk = k.board.components.get((st.get("load") or {}).get("refdes") or "")
                hesap.append((f"{yuk.refdes} bobin akımı bilinmiyor (röle kaydı/bobin direnci yok)"
                              if yuk is not None and yuk.type == "Relay" else "yük akımı bilinmiyor")
                             + f" — ID(maks) {_fmt_a(idm)} ile karşılaştırılamadı")
        vds, vdsm = e.get("vds_en_cok_v"), mp.get("vds_maks_v")
        if vds is not None and vdsm:
            hesap.append(f"VDS {vds:g} V / {vdsm:g} V")
            if vds > vdsm:
                seviye = HATA
        kay["hesap"] = hesap
        kayitlar.append(kay)
        if seviye:
            bulgular.append({
                "kural": "TD.MOSFET_SURME", "seviye": seviye, "kaynak": "datasheet-hesap",
                "mesaj": f"{ref} ({comp.value or ''} → kayıt {rec.get('part_number')}"
                         + (", aile eşleşmesi" if aile else "") + "): " + "; ".join(hesap),
                "parcalar": [ref], "netler": [n for n in (st.get("drive_net"),) if n],
                **({"guven": "düşük"} if aile else {})})
    return kayitlar, bulgular


def _fmt_a(a: float) -> str:
    return f"{a:.3g} A" if abs(a) >= 1 else f"{a * 1e3:.3g} mA"


# ---------------------------------------------------------------- kök neden birleştirme
_KAYNAK_SIRA = {"datasheet-hesap": 0, "datasheet-pin": 1, "kart-kuralı": 2, "tolerans": 3,
                "eleman-analizi": 4, "elektriksel": 5, "sistem": 6, "erc": 7}
_C_KURALI = {"ERC.no-decoupling", "TD.TOPRAK_C"}


def _c_bulgusu(f: dict) -> bool:
    return f.get("kural") in _C_KURALI or (
        f.get("kural") == "TD.ELEMAN" and "arasında C" in (f.get("mesaj") or ""))


def birlestir(bulgular: list[dict], k: "_Kart") -> list[dict]:
    """Aynı kök nedeni anlatan bulguları tek bulguda toplar.

    Bağ kuralı: (a) aynı SİNYAL netinde (rail/toprak değil) ve ortak bir
    parça; (b) aynı rail’de, ortak parça ve ikisi de "kondansatör yok"
    bulgusu (ERC dekuplaj yok + pinin istediği C). Grubun başı: en yüksek
    seviye → hesaplı/veri sayfası kaynağı → en çok parça anan. Öbürleri
    ``ilgili`` altında yalnız kural + mesajla bir kez durur."""
    n = len(bulgular)
    ata = list(range(n))

    def bul(i):
        while ata[i] != i:
            ata[i] = ata[ata[i]]
            i = ata[i]
        return i
    # dirençle (bölücüyle) üretilen "rail" (1.5VREF) bir sinyal düğümüdür
    bolucu = {r for r, x in k.rails.items() if x.get("produced_by") and all(
        (k.board.components.get(u) is not None and k.board.components[u].type == "Resistor"
         and (parse_r(k.board.components[u].value) or 0) > 10) for u in x["produced_by"])}
    sabit = (k.power | k.ground) - bolucu
    for i in range(n):
        a = bulgular[i]
        for j in range(i + 1, n):
            b = bulgular[j]
            if a.get("kural") == "TD.EKSIK_PIN" or b.get("kural") == "TD.EKSIK_PIN":
                continue
            ortak_net = set(a.get("netler") or []) & set(b.get("netler") or [])
            ortak_parca = set(a.get("parcalar") or []) & set(b.get("parcalar") or [])
            if not ortak_net or not ortak_parca:
                continue
            if (ortak_net - sabit) or (_c_bulgusu(a) and _c_bulgusu(b)):
                ata[bul(i)] = bul(j)
    gruplar: dict[int, list[dict]] = {}
    for i in range(n):
        gruplar.setdefault(bul(i), []).append(bulgular[i])
    out = []
    for g in gruplar.values():
        if len(g) == 1:
            out.append(g[0])
            continue
        g = sorted(g, key=lambda f: (_SIRA.get(f["seviye"], 3), _KAYNAK_SIRA.get(f.get("kaynak"), 9),
                                     -len(f.get("parcalar") or [])))
        bas = dict(g[0])
        bas["kurallar"] = list(dict.fromkeys(f["kural"] for f in g))
        bas["ilgili"] = [{"kural": f["kural"], "mesaj": f["mesaj"]} for f in g[1:]]
        bas["parcalar"] = list(dict.fromkeys(r for f in g for r in f.get("parcalar") or []))
        bas["netler"] = list(dict.fromkeys(x for f in g for x in f.get("netler") or []))
        out.append(bas)
    return out
