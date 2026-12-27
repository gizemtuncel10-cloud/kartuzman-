"""JTAG / boundary-scan analizi: cihaz yeteneği, zincir denetimi, test kapsamı.

``jtag.py`` sinyalleri ve zinciri (TDI → … → TDO), ``xjtag.py`` tarayıcı
pinlerinden erişilen hedefleri çıkarır. Bu modül bunların üzerine üç çıkarım
katmanı kurar:

1. **Cihaz yeteneği.** Her entegrenin pin adlarından TAP pinleri okunur:
   - ``jtag``: TCK, TMS, TDI ve TDO'nun dördü de var;
   - ``swd``: yalnız SWCLK/SWDIO var (debug portu, boundary-scan değil);
   - ``yok``.

   Zincire bağlı mı, kaçıncı sırada, hangi rail’lerden besleniyor bilgisi de
   kaydedilir. IC kaydında "IEEE 1149.1 / boundary-scan / BSDL" geçiyorsa bu
   kanıt olarak yazılır. Yalnız JTAG portu olan bir MCU'nun boundary-scan
   desteği kesin değildir, BSDL ile doğrulanmalıdır.
2. **Zincir denetimi** (``JT.*`` kuralları):
   - JTAG pinleri bağlı olmayan cihaz;
   - TCK, TMS ya da TRST'nin ulaşmadığı zincir cihazı;
   - konnektöre geri dönmeyen zincir;
   - TMS'te pull-up yok, TCK'de pull-down yok, TRST'de pull-down yok.
     Bunlar IEEE 1149.1 ve tasarım-test (DFT) genel önerileridir;
     entegrenin dahili çekmesi varsa kayıttan okunur.
   - TCK yelpazesi (fan-out) ve seri sonlandırma;
   - zincir cihazlarının farklı besleme gerilimleri (seviye uyumu).
3. **Test kapsamı.** Her sinyal neti, seri köprülerle (R/FB/L/JP)
   birleştirilmiş düğüm olarak sınıflanır:
   - ``tam``: en az iki boundary-scan pini var, bağlantı testi yapılır;
   - ``kume``: bir boundary-scan pini ve boundary-scan olmayan entegre
     pinleri var, küme testi için cihaz modeli gerekir;
   - ``kismi``: yalnız bir boundary-scan pini ile pasif ya da konnektör var;
     pull varlığı ve fikstürle test edilir;
   - ``tap``: zincirin kendi hatları, zincir/IDCODE testiyle;
   - ``erisilemez``.

   Ayrıca parça başına boundary-scan ile test edilebilirlik (test edilebilir /
   kısmen / test edilemez) nedeniyle birlikte verilir.

Çıktı ``board.analysis["jtag_analiz"]`` → board JSON ``jtag_analiz``.
Belirsizlik uydurulmaz: dahili çekme ya da BSDL bilgisi yoksa bu söylenir.
"""
from __future__ import annotations

import re

from .classify import is_ic, refdes_prefix
from .jtag import _roles_of
from .model import Board

_TAP = ("tck", "tms", "tdi", "tdo", "trst")
_KOPRU = {"R", "FB", "L", "JP"}
_BS_KANIT = re.compile(r"1149\.1|boundary[\s-]*scan|\bBSDL\b|s[ıi]n[ıi]r\s+tarama", re.I)
_DAHILI_CEKME = re.compile(r"dahili\s+(?:\S+\s+){0,3}?pull[\s-]*(up|down)|internal\s+pull[\s-]*"
                           r"(up|down)|weak\s+pull[\s-]*(up|down)", re.I)

ONEM_SIRA = {"kritik": 0, "yüksek": 1, "orta": 2, "düşük": 3, "bilgi": 4}


def _kopru_mu(comp) -> bool:
    return refdes_prefix(comp.refdes) in _KOPRU and comp.pin_count == 2


def _ray_mi(board: Board, net: str | None) -> bool:
    n = board.net(net) if net else None
    return n is not None and n.net_class in ("power", "ground")


def _gruplar(board: Board) -> tuple[dict[str, str], dict[str, list[str]], dict[str, list]]:
    """Sinyal netlerini seri köprüler üzerinden düğümlere birleştirir.

    Dönüş: (net → grup kökü, grup → netler, grup → köprü refdes'leri)."""
    ebeveyn: dict[str, str] = {}

    def bul(x):
        ebeveyn.setdefault(x, x)
        while ebeveyn[x] != x:
            ebeveyn[x] = ebeveyn[ebeveyn[x]]
            x = ebeveyn[x]
        return x
    kopruler: list[tuple[str, str, str]] = []
    for n in board.nets:
        if not _ray_mi(board, n):
            bul(n)
    for comp in board.components.values():
        if not _kopru_mu(comp):
            continue
        ns = [p.net for p in comp.pins if p.net]
        if len(ns) == 2 and ns[0] != ns[1] and not _ray_mi(board, ns[0]) \
                and not _ray_mi(board, ns[1]):
            ra, rb = bul(ns[0]), bul(ns[1])
            if ra != rb:
                ebeveyn[rb] = ra
            kopruler.append((comp.refdes, ns[0], ns[1]))
    kok = {n: bul(n) for n in list(ebeveyn)}
    netler: dict[str, list[str]] = {}
    for n, k in kok.items():
        netler.setdefault(k, []).append(n)
    kopru_g: dict[str, list] = {}
    for ref, a, _b in kopruler:
        kopru_g.setdefault(kok[a], []).append(ref)
    return kok, netler, kopru_g


def analyze_jtag_analiz(board: Board) -> dict:
    jt = board.analysis.get("jtag") or {}
    if not jt.get("present"):
        result = {"present": False, "cihazlar": [], "denetim": [], "kapsam": {},
                  "ozet": {"jtag": False}}
        board.analysis["jtag_analiz"] = result
        return result
    zincir = [r for r in jt.get("chain") or [] if r in board.components]
    sira = {r: i + 1 for i, r in enumerate(zincir)}
    kok, grup_netleri, grup_kopru = _gruplar(board)

    bsdl = (board.analysis.get("bsdl") or {}).get("cihazlar") or {}

    # ---- 1) cihaz yeteneği
    cihazlar = []
    tap_pin: dict[str, dict[str, object]] = {}
    for ref in sorted(board.components):
        comp = board.components[ref]
        if not is_ic(comp):
            continue
        roller: dict[str, object] = {}
        swd = set()
        for p in comp.pins:
            rs = _roles_of(p.name)
            for r in ("tdi", "tdo", "tck", "tms", "trst"):
                if r in rs and r not in roller:
                    roller[r] = p
            swd |= rs & {"swclk", "swdio"}
        bd = bsdl.get(ref)
        if bd:
            # BSDL TAP pin numaraları kesindir: pin adı olmayan netlistte de
            for rol, t in (bd.get("tap") or {}).items():
                p = next((x for x in comp.pins if str(x.pin).upper() ==
                          str(t.get("pin") or "").upper()), None)
                if p is not None and rol not in roller:
                    roller[rol] = p
        if not roller and not swd:
            continue
        yetenek = ("jtag" if {"tck", "tms", "tdi", "tdo"} <= set(roller) else
                   "swd" if {"swclk", "swdio"} <= swd else "eksik")
        tap_pin[ref] = roller
        baglı = {r: bool(p.net) and not str(p.net).lower().startswith("unconnected")
                 and len((board.net(p.net).connections if board.net(p.net) else [])) > 1
                 for r, p in roller.items()}
        kayit = _kayit_metni(board, comp)
        raylar = sorted({p.net for p in comp.pins if p.net and board.net(p.net) and
                         board.net(p.net).net_class == "power"})
        kanit = []
        if bd:
            kanit.append(f"BSDL: {bd['dosya']} (entity {bd['entity']}, kılıf {bd['paket']}, "
                         f"pin uyuşması %{round(100 * (bd.get('pin_uyusma') or 0))}"
                         + ("; IEEE 1149.1" if bd.get("standart_1149_1") else "") + ")")
        elif _BS_KANIT.search(kayit):
            kanit.append("IC kaydında IEEE 1149.1 / boundary-scan geçiyor")
        elif yetenek == "jtag":
            kanit.append("JTAG portu var; boundary-scan desteği BSDL ile doğrulanmalı "
                         "(kayıtta 1149.1 bilgisi yok)")
        cekme = {}
        for r, p in roller.items():
            m = _DAHILI_CEKME.search(" ".join(x for x in (p.function, p.electrical,
                                                          p.connection) if x))
            if m:
                cekme[r] = "pull-up" if "up" in m.group(0).lower() else "pull-down"
        cihazlar.append({
            "refdes": ref, "tip": comp.type,
            "parca": comp.manufacturer_pn or comp.part_number or comp.value,
            "yetenek": yetenek,
            "tap_pinleri": {r: {"pin": p.pin, "ad": p.name, "net": p.net,
                                "bagli": baglı[r]} for r, p in roller.items()},
            "zincirde": ref in sira, "sira": sira.get(ref),
            "besleme_raylari": raylar,
            **({"dahili_cekme": cekme} if cekme else {}),
            "kanit": kanit,
            "yetenek_kaynagi": "bsdl" if bd else "pin_adi",
            **({"bsdl": {k: bd.get(k) for k in ("dosya", "entity", "paket", "pin_uyusma",
                                               "ir_uzunlugu", "idcode", "komutlar",
                                               "boundary_uzunlugu", "tck_maks_hz",
                                               "pin_yetenek_sayilari")}} if bd else {}),
        })
    cihaz_ix = {c["refdes"]: c for c in cihazlar}

    # ---- 2) TAP sinyal dağıtımı
    dagitim = {}
    for rol in ("tck", "tms", "trst", "tdi", "tdo"):
        netler = set(jt.get("signals", {}).get(rol) or [])
        gruplar = {kok[n] for n in netler if n in kok
                   and not n.lower().startswith("unconnected")}
        tum_netler = sorted({m for g in gruplar for m in grup_netleri.get(g, [])})
        cih = sorted({r for r, roller in tap_pin.items() if rol in roller
                      and roller[rol].net in tum_netler})
        seri = sorted({k for g in gruplar for k in grup_kopru.get(g, [])})
        cekme = []
        for n in tum_netler:
            for ref, _pin in (board.net(n).connections if board.net(n) else []):
                c = board.components.get(ref)
                if c is None or c.type != "Resistor" or c.pin_count != 2:
                    continue
                diger = next((p.net for p in c.pins if p.net and p.net != n), None)
                dn = board.net(diger) if diger else None
                if dn is not None and dn.net_class in ("power", "ground"):
                    cekme.append({"direnc": ref, "deger": c.value, "ray": diger,
                                  "tur": "pull-up" if dn.net_class == "power" else "pull-down"})
        kon = sorted({ref for n in tum_netler for ref, _p in
                      (board.net(n).connections if board.net(n) else [])
                      if refdes_prefix(ref) in ("J", "P", "CN", "X")})
        if tum_netler:
            dagitim[rol] = {"netler": tum_netler, "cihazlar": cih, "seri": seri,
                            "cekme": cekme, "konnektor": kon}

    # ---- 3) denetim
    denetim: list[dict] = []

    def bulgu(kural, onem, metin, parcalar=(), netler=()):
        denetim.append({"kural": kural, "onem": onem, "metin": metin,
                        "parcalar": list(parcalar), "netler": list(netler)})
    for c in cihazlar:
        if c["yetenek"] == "jtag" and not c["zincirde"]:
            bagsiz = [r.upper() for r, t in c["tap_pinleri"].items() if not t["bagli"]]
            bulgu("JT.ZINCIR_DISI", "yüksek",
                  f"{c['refdes']} ({c['parca']}) JTAG portu var ama zincire bağlı değil"
                  + (f" (bağlantısız: {', '.join(bagsiz)})" if bagsiz else "")
                  + " → bu cihaz boundary-scan ile test edilemez/programlanamaz; "
                    "çevresindeki hatlar kapsam dışı kalır", [c["refdes"]])
        if c["zincirde"]:
            for rol in ("tck", "tms"):
                d = dagitim.get(rol)
                if rol in c["tap_pinleri"] and (d is None or c["refdes"] not in d["cihazlar"]):
                    bulgu(f"JT.{rol.upper()}_EKSIK", "kritik",
                          f"{c['refdes']} zincirde ama {rol.upper()} hattı ona ulaşmıyor "
                          f"({c['tap_pinleri'][rol]['net'] or 'bağlantısız'}) → zincir çalışmaz",
                          [c["refdes"]])
            if "trst" in c["tap_pinleri"] and not c["tap_pinleri"]["trst"]["bagli"]:
                bulgu("JT.TRST_BOSTA", "orta",
                      f"{c['refdes']} TRST pini bağlı değil — dahili çekme yoksa TAP "
                      "reset durumu tanımsız", [c["refdes"]])
    if zincir and jt.get("connectors"):
        son = (jt.get("segments") or [{}])[-1].get("to")
        if son not in jt.get("connectors"):
            bulgu("JT.ZINCIR_KOPUK", "kritik",
                  f"zincir son cihazdan ({zincir[-1]}) konnektörün TDO'suna dönmüyor → "
                  "adaptör zinciri okuyamaz", zincir[-1:])
    elif not zincir:
        bulgu("JT.ZINCIR_YOK", "yüksek", "JTAG sinyalleri var ama TDI→TDO zinciri "
              "çıkarılamadı (TDI/TDO pinlerine bağlı entegre yok)")

    def cekme_var(rol, tur):
        d = dagitim.get(rol) or {}
        if any(x["tur"] == tur for x in d.get("cekme", [])):
            return True
        # zincirdeki tüm cihazların bu pininde dahili çekme varsa yeterli
        cih = [cihaz_ix[r] for r in d.get("cihazlar", []) if r in cihaz_ix]
        return bool(cih) and all((x.get("dahili_cekme") or {}).get(rol) == tur for x in cih)
    if "tms" in dagitim and not cekme_var("tms", "pull-up"):
        bulgu("JT.TMS_CEKME", "orta",
              "TMS hattında pull-up yok (ve dahili çekme kaydı yok): adaptör bağlı "
              "değilken TMS yüzer, TAP kararsız durumlara geçebilir. IEEE 1149.1 ve "
              "DFT genel önerisi: TMS'e ≈10 kΩ pull-up", netler=dagitim["tms"]["netler"])
    if "tck" in dagitim and not cekme_var("tck", "pull-down"):
        bulgu("JT.TCK_CEKME", "düşük",
              "TCK hattında pull-down yok: adaptör bağlı değilken gürültü TCK kenarı "
              "üretebilir. DFT genel önerisi: TCK'ye pull-down (ya da sonlandırma)",
              netler=dagitim["tck"]["netler"])
    if "trst" in dagitim:
        d = dagitim["trst"]
        if any(x["tur"] == "pull-up" for x in d["cekme"]):
            bulgu("JT.TRST_CEKME", "orta",
                  "TRST pull-up'lı: normal çalışmada TAP resetten çıkık kalır, TMS/TCK "
                  "gürültüsüne duyarlıdır. Genel öneri: TRST'ye pull-down",
                  netler=d["netler"])
        elif not cekme_var("trst", "pull-down"):
            bulgu("JT.TRST_CEKME", "orta",
                  "TRST hattında pull-down yok: TAP normal çalışmada reset durumunda "
                  "tutulmaz. Genel öneri: TRST'ye pull-down", netler=d["netler"])
    if "tck" in dagitim:
        d = dagitim["tck"]
        if len(d["cihazlar"]) > 4:
            bulgu("JT.TCK_YELPAZE", "orta",
                  f"TCK {len(d['cihazlar'])} cihazı sürüyor — sinyal bütünlüğü için "
                  "tampon (buffer) ya da yıldız dağıtım önerilir", d["cihazlar"], d["netler"])
        if len(d["cihazlar"]) >= 3 and not d["seri"]:
            bulgu("JT.TCK_SONLANDIRMA", "düşük",
                  "TCK hattında seri sonlandırma direnci yok — çok cihazlı zincirde "
                  "yansıma/çift kenar riski", d["cihazlar"], d["netler"])
    gerilim = {}
    from .power import parse_voltage
    for r in zincir:
        vs = sorted({v for n in cihaz_ix.get(r, {}).get("besleme_raylari", [])
                     if (v := parse_voltage(n)) is not None and 1.0 < v <= 5.5})
        if vs:
            gerilim[r] = max(vs)
    if len(set(gerilim.values())) > 1:
        bulgu("JT.GERILIM", "bilgi",
              "zincir cihazlarının en yüksek besleme rail’leri farklı ("
              + ", ".join(f"{r} {v:g} V" for r, v in gerilim.items())
              + ") — JTAG I/O bank gerilimleri uyumlu mu kontrol edin (seviye çevirici)",
              list(gerilim))
    kon_vref = sorted({n for k in jt.get("connectors") or []
                       for p in (board.components[k].pins if k in board.components else [])
                       if p.net and board.net(p.net) and board.net(p.net).net_class == "power"
                       for n in [p.net]})
    # ---- BSDL'e dayalı denetimler
    for ref, bd in bsdl.items():
        comp = board.components.get(ref)
        if comp is None:
            continue
        if (bd.get("pin_uyusma") or 0) < 0.6:
            bulgu("JT.BSDL_KILIF", "orta",
                  f"{ref}: BSDL ({bd['dosya']}, kılıf {bd['paket']}) pin adlarıyla zayıf "
                  f"uyuşuyor (%{round(100 * (bd.get('pin_uyusma') or 0))}) — yanlış kılıf/dosya "
                  "olabilir; sonuçlar bu cihaz için güvenilir değil", [ref])
        if bd.get("komutlar") and "EXTEST" not in bd["komutlar"]:
            bulgu("JT.EXTEST_YOK", "yüksek",
                  f"{ref}: BSDL'de EXTEST komutu yok → bu cihazla bağlantı testi yapılamaz "
                  "(yalnız IDCODE/BYPASS)", [ref])
        for rol, t in (bd.get("tap") or {}).items():
            d = dagitim.get(rol)
            p = next((x for x in comp.pins if str(x.pin).upper() == str(t.get("pin") or "").upper()),
                     None)
            if d is None or p is None:
                continue
            if p.net not in d["netler"] and ref in sira:
                bulgu("JT.BSDL_TAP", "kritik",
                      f"{ref}: BSDL'e göre {rol.upper()} pini {t.get('pin')} ({t.get('port')}); "
                      f"kartta bu pin {p.net or 'bağlantısız'} — {rol.upper()} hattına bağlı "
                      "değil → zincir çalışmaz", [ref], [p.net] if p.net else [])
        for u in bd.get("uyum_desenleri") or []:
            p = next((x for x in comp.pins if str(x.pin).upper() == str(u.get("pin") or "").upper()),
                     None)
            ad = f"{ref} {u['port']} (pin {u.get('pin')})"
            if p is None or not p.net or len((board.net(p.net).connections
                                              if board.net(p.net) else [])) < 2:
                bulgu("JT.UYUM_DESENI", "yüksek",
                      f"{ad}: BSDL test modu için '{u['deger']}' ister; kartta pin bağlantısız → "
                      "seviye tanımsız, boundary-scan güvenilir çalışmayabilir", [ref])
                continue
            seviye = _net_seviyesi(board, p.net)
            if seviye is None:
                bulgu("JT.UYUM_DESENI", "orta",
                      f"{ad}: BSDL test modu için '{u['deger']}' ister; {p.net} sabit/çekmeli "
                      "değil → test sırasında bu seviyede tutulmalı (XJTAG'de sabit tanımı ya "
                      "da fikstür)", [ref], [p.net])
            elif seviye != u["deger"]:
                bulgu("JT.UYUM_DESENI", "kritik",
                      f"{ad}: BSDL test modu için '{u['deger']}' ister ama kartta {p.net} "
                      f"seviyesi '{seviye}' → cihaz boundary-scan moduna girmez, bu cihazla "
                      "test yapılamaz", [ref], [p.net])
    if zincir and all(r in bsdl for r in zincir):
        ir_toplam = sum(bsdl[r].get("ir_uzunlugu") or 0 for r in zincir)
    else:
        ir_toplam = None
    denetim.sort(key=lambda b: ONEM_SIRA.get(b["onem"], 9))

    # ---- 4) test kapsamı
    bs = set(zincir)
    tap_netleri = {n for d in dagitim.values() for n in d["netler"]}
    sinif: dict[str, list[str]] = {"tam": [], "kume": [], "kismi": [], "tap": [],
                                   "erisilemez": []}
    grup_bilgi = {}
    for g, netler in sorted(grup_netleri.items()):
        uclar = [(ref, pin) for n in netler for ref, pin in
                 (board.net(n).connections if board.net(n) else [])]
        if len(uclar) < 2:
            continue
        if any(n in tap_netleri for n in netler):
            sinif["tap"].append(g)
            continue
        # BSDL'i olan cihazda yalnız boundary-scan hücresi olan pin sayılır
        bs_uclar = [(r, p, _pin_yetenegi(bsdl, r, p)) for r, p in uclar if r in bs]
        bs_uclar = [x for x in bs_uclar if x[2] not in ("linkage", "hucresiz", "tap")]
        bs_pin = [f"{r}.{p}" for r, p, _y in bs_uclar]
        surebilen = [x for x in bs_uclar if x[2] in ("cift_yonlu", "cikis", "bilinmiyor")]
        okuyabilen = [x for x in bs_uclar if x[2] in ("cift_yonlu", "giris", "bilinmiyor")]
        tam_mi = any(a[:2] != b[:2] for a in surebilen for b in okuyabilen)
        diger_ic = sorted({r for r, _p in uclar if r not in bs and r in board.components
                           and (is_ic(board.components[r]) or
                                board.components[r].type == "Transistor")})
        if len(bs_pin) >= 2 and tam_mi:
            s = "tam"
        elif len(bs_pin) >= 2:
            s = "kismi"              # iki pin de yalnız giriş ya da yalnız çıkış
        elif len(bs_pin) == 1 and diger_ic:
            s = "kume"
        elif len(bs_pin) == 1:
            s = "kismi"
        else:
            s = "erisilemez"
        sinif[s].append(g)
        grup_bilgi[g] = {"netler": sorted(netler), "bs_pinleri": bs_pin,
                         "diger_entegreler": diger_ic}
    toplam = sum(len(v) for k, v in sinif.items() if k != "tap")
    test_edilir = len(sinif["tam"]) + len(sinif["kume"])
    net_sinif = {n: s for s, gs in sinif.items() for g in gs for n in grup_netleri[g]}

    parcalar = {}
    for ref in sorted(board.components):
        comp = board.components[ref]
        ns = [p.net for p in comp.pins if p.net]
        sin = [n for n in ns if not _ray_mi(board, n)]
        if ref in bs:
            parcalar[ref] = {"durum": "tarayici",
                             "neden": f"zincirde {sira[ref]}. cihaz — IDCODE/zincir testi ve "
                                      "boundary-scan hücreleriyle pinleri sürülür/okunur"}
            continue
        if not sin:
            parcalar[ref] = {"durum": "test_edilemez",
                             "neden": "yalnız güç/toprak rail’lerine bağlı (boundary-scan "
                                      "sürülemez — ICT/fonksiyonel test)"}
            continue
        siniflar = [net_sinif.get(n, "erisilemez") for n in sin]
        if is_ic(comp) or comp.type == "Transistor":
            erisilen = [n for n, s in zip(sin, siniflar) if s in ("tam", "kume", "kismi")]
            if ref in cihaz_ix and cihaz_ix[ref]["yetenek"] == "jtag":
                durum, neden = "test_edilemez", "JTAG portu zincire bağlı değil"
            elif not erisilen:
                durum, neden = "test_edilemez", "hiçbir sinyal pini tarayıcı pinlerine ulaşmıyor"
            elif len(erisilen) == len(sin):
                durum, neden = "test_edilebilir", (f"{len(sin)} sinyal pininin tümü tarayıcılardan "
                                                   "erişilebilir (küme testi, cihaz modeli)")
            else:
                durum, neden = "kismen", (f"{len(erisilen)}/{len(sin)} sinyal pini erişilebilir; "
                                          "erişilemeyenler: " + ", ".join(sorted(
                                              set(sin) - set(erisilen))))
            parcalar[ref] = {"durum": durum, "neden": neden, "erisilen_netler": erisilen}
            continue
        # TAP hattı elemanları ve JTAG konnektörü: zincir testiyle doğrulanır
        if sin and all(n in tap_netleri for n in sin):
            if _kopru_mu(comp) and len(sin) == 2:
                parcalar[ref] = {"durum": "test_edilebilir",
                                 "neden": "JTAG zincir hattında seri eleman: açık kalırsa zincir/"
                                          "IDCODE testi başarısız olur (dolaylı yakalanır)"}
                continue
            if refdes_prefix(ref) in ("J", "P", "CN", "X"):
                parcalar[ref] = {"durum": "test_edilebilir",
                                 "neden": "JTAG konnektörü: zincir/IDCODE testi bağlantısını doğrular"}
                continue
        if refdes_prefix(ref) in ("J", "P", "CN", "X") and \
                any(n in tap_netleri for n in sin):
            parcalar[ref] = {"durum": "kismen",
                             "neden": "JTAG konnektörü (TAP pinleri zincir testiyle doğrulanır; "
                                      "diğer pinler fikstür gerektirir)"}
            continue
        # pasif / ayrık
        if _kopru_mu(comp) and len(sin) == 2:
            yan = [_bs_tarafi(board, comp, n, bs) for n in sin]
            if all(yan):
                parcalar[ref] = {"durum": "test_edilebilir",
                                 "neden": "seri köprünün iki ucunda da tarayıcı pini var — "
                                          "açık devre bağlantı testiyle yakalanır"}
            elif any(yan):
                parcalar[ref] = {"durum": "kismen",
                                 "neden": "seri köprünün bir ucunda tarayıcı pini var; öbür uçta "
                                          "boundary-scan olmayan cihaz/pasif — küme testi gerekir"}
            else:
                parcalar[ref] = {"durum": "test_edilemez",
                                 "neden": "seri köprünün uçlarında tarayıcı pini yok"}
            continue
        ray = [n for n in ns if _ray_mi(board, n)]
        if comp.type == "Resistor" and ray and len(sin) == 1:
            s = net_sinif.get(sin[0], "erisilemez")
            yon = "pull-down" if any((board.net(n).net_class if board.net(n) else "") == "ground"
                                     for n in ray) else "pull-up"
            if s in ("tam", "kume", "kismi"):
                parcalar[ref] = {"durum": "kismen",
                                 "neden": f"{sin[0]} hattının {yon} direnci: tarayıcı pini hattı "
                                          "bırakıp zayıf seviyeyi okuyarak varlığı (açık devre) "
                                          "test edilir; değer ölçülemez"}
            elif s == "tap":
                parcalar[ref] = {"durum": "kismen",
                                 "neden": f"TAP hattının {yon} direnci: zincir testi yalnız hattın "
                                          "çalıştığını gösterir, direncin varlığını doğrulamaz"}
            else:
                parcalar[ref] = {"durum": "test_edilemez",
                                 "neden": f"{sin[0]} hattında tarayıcı pini yok"}
            continue
        if comp.type == "Capacitor":
            parcalar[ref] = {"durum": "test_edilemez",
                             "neden": "kondansatör boundary-scan ile ölçülemez (ICT kapasitans "
                                      "ölçümü gerekir)"}
            continue
        erisilen = [n for n in sin if net_sinif.get(n) in ("tam", "kume", "kismi")]
        parcalar[ref] = ({"durum": "kismen",
                          "neden": "bir ucu tarayıcı pinlerinden sürülebiliyor ("
                                   + ", ".join(erisilen) + ") — işlevi görsel/fonksiyonel "
                                   "doğrulanır (ör. LED yanıyor mu)"}
                         if erisilen else
                         {"durum": "test_edilemez", "neden": "uçlarında tarayıcı pini yok"})
    say = {}
    for v in parcalar.values():
        say[v["durum"]] = say.get(v["durum"], 0) + 1

    result = {
        "present": True,
        "cihazlar": cihazlar,
        "zincir": {"yol": jt.get("path_text") or jt.get("chain_text"), "cihazlar": zincir,
                   **({"ir_toplam": ir_toplam,
                       "idcode": {r: bsdl[r].get("idcode") for r in zincir}}
                      if ir_toplam is not None else {}),
                   "bsdl_olan": sorted(r for r in zincir if r in bsdl),
                   "bsdl_olmayan": sorted(r for r in zincir if r not in bsdl),
                   "uzunluk": len(zincir), "konnektorler": jt.get("connectors") or [],
                   "adaptor_referansi": kon_vref},
        "dagitim": dagitim,
        "denetim": denetim,
        "kapsam": {
            "netler": {k: len(v) for k, v in sinif.items()} | {
                "toplam_sinyal": toplam,
                "test_edilebilir_yuzde": round(100.0 * test_edilir / toplam, 1) if toplam else None},
            "net_siniflari": {k: sorted(n for g in v for n in grup_netleri[g])
                              for k, v in sinif.items()},
            "dugumler": grup_bilgi,
            "parcalar": parcalar,
            "parca_sayilari": dict(sorted(say.items())),
        },
        "ozet": {"jtag": True, "zincir_uzunlugu": len(zincir),
                 "bulgu": len(denetim),
                 "test_edilebilir_net_yuzde": round(100.0 * test_edilir / toplam, 1)
                 if toplam else None,
                 "erisilemez_entegre": sorted(r for r, v in parcalar.items()
                                              if v["durum"] == "test_edilemez"
                                              and is_ic(board.components[r]))},
        "varsayimlar": [
            "boundary-scan cihazı = JTAG zincirindeki cihaz; desteğin kesinliği BSDL "
            "dosyasıyla doğrulanmalı",
            "seri R/FB/L/JP köprüleri hattı bölmez (aynı düğüm sayılır)",
            "pull-up/pull-down direnci önerileri (TMS pull-up, TCK/TRST pull-down) IEEE 1149.1 ve "
            "genel DFT önerileridir; entegrenin dahili çekmesi kayıttan okunur",
        ],
    }
    board.analysis["jtag_analiz"] = result
    return result


def _pin_yetenegi(bsdl: dict, ref: str, pin) -> str:
    """BSDL'den pinin boundary-scan yeteneği; BSDL yoksa 'bilinmiyor'."""
    bd = bsdl.get(ref)
    if not bd:
        return "bilinmiyor"
    return ((bd.get("pinler") or {}).get(str(pin)) or {}).get("yetenek", "hucresiz")


def _net_seviyesi(board: Board, net: str) -> str | None:
    """Netin sabit lojik seviyesi: rail (1/0) ya da tek yönlü pull-up/pull-down direnci."""
    from .power import parse_voltage
    n = board.net(net)
    if n is None:
        return None
    if n.net_class == "ground":
        return "0"
    if n.net_class == "power":
        v = parse_voltage(net)
        return "1" if v is None or v > 0.4 else "0"
    seviyeler = set()
    for ref, _p in n.connections:
        c = board.components.get(ref)
        if c is None or c.type != "Resistor" or c.pin_count != 2:
            continue
        diger = next((p.net for p in c.pins if p.net and p.net != net), None)
        dn = board.net(diger) if diger else None
        if dn is not None and dn.net_class in ("power", "ground"):
            seviyeler.add("1" if dn.net_class == "power" else "0")
    return seviyeler.pop() if len(seviyeler) == 1 else None


def _kayit_metni(board: Board, comp) -> str:
    """IC kaydının (pipeline'ın yazdığı bilgi + pin görevleri) düz metni."""
    from .classify import ic_db_key
    know = board.ic_knowledge.get(ic_db_key(comp, board.have_bom) or "") or {}
    parcalar = [str(know.get(k) or "") for k in ("summary", "how_it_works", "description")]
    parcalar += [str(v) for v in (know.get("teknik_ozellikler") or know.get("key_specs")
                                  or {}).values()]
    parcalar += [p.function or "" for p in comp.pins]
    return " ".join(parcalar)


def _bs_tarafi(board: Board, kopru, net: str, bs: set[str]) -> bool:
    """Köprünün bu ucundaki düğümde (köprünün kendisi hariç, başka köprüler
    üzerinden) tarayıcı pini var mı?"""
    gorulen, yigin = {net}, [net]
    while yigin:
        n = yigin.pop()
        for ref, _pin in (board.net(n).connections if board.net(n) else []):
            if ref in bs:
                return True
            c = board.components.get(ref)
            if c is None or c is kopru or not _kopru_mu(c):
                continue
            for p in c.pins:
                if p.net and p.net not in gorulen and not _ray_mi(board, p.net):
                    gorulen.add(p.net)
                    yigin.append(p.net)
    return False
