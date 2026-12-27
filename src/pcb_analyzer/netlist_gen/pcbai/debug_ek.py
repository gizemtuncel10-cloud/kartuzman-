"""Debug JSON ek bölümleri: belirti indeksi, ölçüm tablosu (golden values),
açılış kontrol listesi, aşırı akım / kısa devre senaryoları.

* ``belirti_indeksi``: arıza senaryolarının etkilerinden belirti → olası
  arızalar (önem sırasıyla) ve ilk ölçüm önerisi. Belirtiler: "3V3 yok",
  "5V_REG yüksek", "U0101 beslemesiz", "K5001 enerjilenmiyor",
  "I2C haberleşmesi durur", "SENSE_3V3 değişir/yüzer".
* ``olcum_tablosu``: her net için beklenen DC gerilim (regüleli rail'de
  tolerans analizinden, diğerlerinde ±%5), ölçüm yeri (test noktası, pasif
  pad, entegre pini); rail'ler ve test noktalı netler için enerjisizken
  GND'ye beklenen direnç (direnç ağından; entegre iç yolları hariç).
* ``acilis_listesi``: enerjisiz kısa devre kontrolü → akım sınırlı ilk
  besleme → güç ağacı sırasıyla rail ölçümleri → reset/PG → saat.
* ``asiri_akim``: her rail toprağa kısa olursa kaynak, akım sınırı, yol
  üzerindeki seri elemanlar ve önce zorlanacak/yanacak eleman.
"""
from __future__ import annotations

import re

from .classify import is_ic
from .model import Board

_ONEM = {"kritik": 0, "yüksek": 1, "orta": 2, "düşük": 3}


def _ohm(r: float) -> str:
    if r >= 1e6:
        return f"{r / 1e6:.4g} MΩ"
    if r >= 1e3:
        return f"{r / 1e3:.4g} kΩ"
    return f"{r:.4g} Ω"


# ------------------------------------------------------------ belirti indeksi
def belirti_indeksi(board: Board, parcalar: list[dict]) -> dict:
    ind: dict[str, dict] = {}

    def ekle(belirti, tur, p, s, ilk=None):
        e = ind.setdefault(belirti, {"belirti": belirti, "tur": tur, "adaylar": [],
                                     **({"ilk_olcum": ilk} if ilk else {})})
        anahtar = (p["refdes"], s["anahtar"])
        if anahtar not in {(a["refdes"], a["senaryo"]) for a in e["adaylar"]}:
            e["adaylar"].append({"refdes": p["refdes"], "senaryo": s["anahtar"],
                                 "etiket": s["etiket"], "onem": s["onem"]})
    pt = board.analysis.get("power_tree") or {}
    kaynak = {}
    for e in pt.get("edges") or []:
        kaynak.setdefault(e["to"], []).append(f"{e['from']} ({e['via']})")
    for p in parcalar:
        for s in p["senaryolar"]:
            for net, x in (s.get("olcum_imzasi") or {}).items():
                d = x.get("durum")
                a, b = x.get("saglam"), x.get("arizali")
                if d == "kayıp":
                    ilk = (f"önce {net} kaynağını ölçün: " + ", ".join(kaynak[net])) \
                        if net in kaynak else f"{net} rail'ini ve girişini ölçün"
                    ekle(f"{net} yok", "rail", p, s, ilk)
                elif d in ("maksimum", "kontrolsüz") or (d == "değişir" and a is not None and
                                                         b is not None and b > a):
                    ekle(f"{net} yüksek", "gerilim", p, s, f"{net} ve regülatörün FB/ADJ pinini ölçün")
                elif d == "değişir" and a is not None and b is not None and b < a:
                    ekle(f"{net} düşük", "gerilim", p, s, f"{net} ve bağlı bölücüyü ölçün")
                elif d == "yüzer":
                    ekle(f"{net} yüzer / tanımsız", "sinyal", p, s,
                         f"{net} üzerindeki pull-up/pull-down ve sürücü pinini kontrol edin")
            for e in s.get("etkiler") or []:
                t = e.get("tur", "")
                metin = e.get("metin", "")
                if t == "beslemesiz":
                    for ic in e.get("parcalar") or []:
                        ekle(f"{ic} beslemesiz / çalışmıyor", "entegre", p, s,
                             f"{ic} besleme pinlerini ölçün")
                if t in ("role", "kat_surme"):
                    for r in e.get("parcalar") or []:
                        c = board.components.get(r)
                        if c is not None and c.type in ("Relay", "Inductor", "Motor"):
                            ekle(f"{r} enerjilenmiyor / çekmiyor", "yük", p, s,
                                 f"{r} bobin uçlarındaki gerilimi ve sürücü transistörünü ölçün")
                    if "enerjilenmez" in metin:
                        m = re.search(r"yük (\w+)", metin)
                        if m:
                            ekle(f"{m.group(1)} enerjilenmiyor / çekmiyor", "yük", p, s,
                                 f"{m.group(1)} uçlarını ve sürücü gate/base'ini ölçün")
                m = re.search(r"\b(I2C|SPI|UART|CAN|USB|Ethernet|JTAG)\b[^.;]*?(?:haberleşme|"
                              r"iletişim)\w*\s+(?:kesilir|durur)", metin)
                if m or ("haberleşme" in metin and ("durur" in metin or "kesilir" in metin)):
                    ad = (m.group(1) if m else next((x for x in ("I2C", "SPI", "UART", "CAN", "USB")
                                                     if x in metin), "haberleşme"))
                    ekle(f"{ad} haberleşmesi çalışmıyor", "arayüz", p, s,
                         f"{ad} hatlarında pull-up ve seri elemanları, karşı cihaz beslemesini ölçün")
                if re.search(r"reset\w*\s*(?:te|de)?\s*kal|sürekli KAPALI|resette", metin):
                    ekle("kart resette kalıyor / açılmıyor", "reset", p, s,
                         "reset hattını (NRST, /RESET) ve denetleyici SENSE gerilimini ölçün")
                if "osilatör" in metin or ("kristal" in metin and "salınmaz" in metin):
                    ekle("saat yok / işlemci çalışmıyor", "saat", p, s,
                         "kristal uçlarında salınımı osiloskopla ölçün")
    for e in ind.values():
        e["adaylar"].sort(key=lambda a: (_ONEM.get(a["onem"], 9), a["refdes"]))
    return dict(sorted(ind.items()))


# ------------------------------------------------------------ ölçüm tablosu
def _olcum_yeri(board: Board, net: str) -> str | None:
    n = board.net(net)
    if n is None:
        return None
    tp = [r for r, _p in n.connections if (board.components.get(r) and
                                           board.components[r].type == "TestPoint")]
    if tp:
        return f"test noktası {tp[0]}"
    pas = [(r, p) for r, p in n.connections if board.components.get(r) and
           board.components[r].type in ("Resistor", "Capacitor") and
           len(board.components[r].connected_nets()) == 2]
    if pas:
        return f"{pas[0][0]} pin {pas[0][1]} (pasif pad)"
    ic = [(r, p) for r, p in n.connections if board.components.get(r) and
          is_ic(board.components[r])]
    if ic:
        c = board.components[ic[0][0]]
        pp = next((x for x in c.pins if str(x.pin) == str(ic[0][1])), None)
        return f"{ic[0][0]} pin {ic[0][1]}" + (f" ({pp.name})" if pp is not None and pp.name else "")
    return None


def _enerjisiz_direnc(ctx, net: str, gnd: str) -> float | None:
    """Enerjisizken net–GND direnci: net 1 V, GND 0 V; giren akımdan R = 1/I."""
    if net == gnd:
        return 0.0
    edges = ctx.r_edges
    fixed = {net: 1.0, gnd: 0.0}
    for g in ctx.ground:
        fixed[g] = 0.0
    komsu = sorted({(b if a == net else a) for a, b, _r, _ref in edges if net in (a, b)}
                   - set(fixed))
    try:
        # yalnız netin direnç adası çözülür (tüm kart değil)
        cozum = ctx.coz(edges, (), fixed, komsu, adj=ctx.komsuluk(edges)) if komsu else {}
    except Exception:  # noqa: BLE001
        return None
    i = 0.0
    for a, b, r, _ref in edges:
        if a == net or b == net:
            diger = b if a == net else a
            vd = fixed.get(diger, cozum.get(diger))
            if vd is None:
                continue
            i += (1.0 - vd) / r
    if i <= 1e-12:
        return float("inf")
    return 1.0 / i


def olcum_tablosu(board: Board, ctx, nominal: dict[str, float]) -> dict:
    tol = {e.get("rail"): (e["min"], e["max"]) for e in
           (board.analysis.get("tolerans") or {}).get("kayitlar") or []
           if e.get("tur") == "regülatör çıkışı"}
    gnd = sorted(ctx.ground)[0] if ctx.ground else None
    out = {}
    for net in sorted(board.nets):
        if net in ctx.ground:
            continue
        v = nominal.get(net)
        yer = _olcum_yeri(board, net)
        if v is None and not yer:
            continue
        e: dict = {"enerjili_v": v}
        if v is not None:
            lo, hi = tol.get(net) or (v - max(0.05, 0.05 * abs(v)), v + max(0.05, 0.05 * abs(v)))
            e["min_v"], e["max_v"] = round(lo, 4), round(hi, 4)
            e["aralik_kaynagi"] = "tolerans analizi" if net in tol else "±%5 (genel)"
        if yer:
            e["olcum_yeri"] = yer
        tp = any(board.components.get(r) and board.components[r].type == "TestPoint"
                 for r, _p in board.net(net).connections)
        if gnd and (net in ctx.fixed or net in ctx.power or tp):
            r = _enerjisiz_direnc(ctx, net, gnd)
            if r is not None:
                e["enerjisiz_gnd_direnci_ohm"] = None if r == float("inf") else round(r, 3)
                e["enerjisiz_not"] = ("açık (direnç yolu yok)" if r == float("inf") else
                                      "yalnız pasif direnç ağı; entegre iç yolları ve "
                                      "kondansatör şarjı ölçümü düşürür")
        out[net] = e
    return out


# ------------------------------------------------------------ açılış listesi
def acilis_listesi(board: Board, ctx, tablo: dict) -> list[dict]:
    pt = board.analysis.get("power_tree") or {}
    adim = []
    raylar = [r for r in pt.get("rails") or []]
    kisa = []
    for r in raylar:
        e = tablo.get(r["net"]) or {}
        rr = e.get("enerjisiz_gnd_direnci_ohm")
        kisa.append(f"{r['net']}–GND: beklenen ≈ "
                    + (_ohm(rr) + " (yalnız pasif ağ; entegrelerle daha düşük okunabilir)"
                       if isinstance(rr, (int, float)) else "yüksek (direnç yolu yok)")
                    + " — ≈0 Ω ise kısa devre, besleme vermeyin")
    if kisa:
        adim.append({"adim": "1. Enerjisiz kısa devre kontrolü (ohmmetre)", "kontroller": kisa})
    giris = [r for r in raylar if r.get("sources")]
    yuk = {x.get("net"): (x.get("i_max_total_ma") or x.get("i_typ_total_ma"))
           for x in (board.analysis.get("electrical") or {}).get("rail_budget") or []}
    kont = []
    for r in giris:
        i = yuk.get(r["net"])
        kont.append(f"{r['net']} girişini ({', '.join(r['sources'])}) {r.get('voltage')} V ile "
                    "akım sınırlı (ör. beklenen akımın ~1.5 katı) laboratuvar beslemesinden verin"
                    + (f"; bilinen statik yük ≈ {i:g} mA" if i else "; statik akımı not edin")
                    + " — sınırda kalıyorsa kısa devre arayın (termal kamera / dokunma)")
    if kont:
        adim.append({"adim": "2. Akım sınırlı ilk besleme", "kontroller": kont})
    sirali = sorted(raylar, key=lambda r: (r.get("depth") if r.get("depth") is not None else 99,
                                           r["net"]))
    kont = []
    for r in sirali:
        e = tablo.get(r["net"]) or {}
        if e.get("enerjili_v") is None:
            continue
        kont.append(f"{r['net']}: {e.get('min_v')}–{e.get('max_v')} V "
                    f"(nominal {e['enerjili_v']} V) — {e.get('olcum_yeri') or 'rail üzerinde'}"
                    + (f"; üreten {', '.join(r.get('produced_by') or [])}" if r.get("produced_by") else ""))
    if kont:
        adim.append({"adim": "3. Rail'ler güç ağacı sırasıyla (kaynaktan yüke)", "kontroller": kont})
    kont = []
    for net, n in sorted(board.nets.items()):
        if n.net_class != "reset":
            continue
        surucu = []
        for r, pn in n.connections:
            c = board.components.get(r)
            p = next((x for x in c.pins if str(x.pin) == str(pn)), None) if c else None
            if c is not None and is_ic(c) and p is not None and (p.pintype or "") in (
                    "open_collector", "open_drain", "output"):
                surucu.append(f"{r}.{p.name or p.pin}")
        if not surucu:
            continue                      # sürücüsü olmayan net (ör. zamanlama pini) reset hattı değil
        v = (tablo.get(net) or {}).get("enerjili_v")
        kont.append(f"{net}: çalışırken yüksek" + (f" (≈ {v} V)" if v is not None else "")
                    + f" olmalı; süren {', '.join(surucu)}")
    if kont:
        adim.append({"adim": "4. Reset / power-good hatları", "kontroller": kont})
    kont = []
    for c in board.components.values():
        if c.type == "Crystal":
            kont.append(f"{c.refdes} ({c.value}): uçlarında salınım (osiloskop, ×10 prob) — "
                        + (c.role or ""))
    if kont:
        adim.append({"adim": "5. Saat kaynakları", "kontroller": kont})
    return adim


# ------------------------------------------------------------ aşırı akım
def _akim_degeri(metin: str, anahtar: str) -> float | None:
    """Anahtar kelimeye yakın akım değerlerinin EN BÜYÜĞÜ (A)."""
    en = None
    for m in re.finditer(r"(?:" + anahtar + r")[^.;]{0,40}?(\d+(?:[.,]\d+)?)\s*(m?A)\b", metin, re.I):
        v = float(m.group(1).replace(",", "."))
        v = v / 1000 if m.group(2).lower() == "ma" else v
        en = v if en is None or v > en else en
    return en


def asiri_akim(board: Board, ctx) -> list[dict]:
    pt = board.analysis.get("power_tree") or {}
    edges = pt.get("edges") or []
    out = []
    for r in pt.get("rails") or []:
        net = r["net"]
        e: dict = {"rail": net, "kaynak": r.get("produced_by") or r.get("sources") or []}
        # kaynağın akım sınırı (regülatör veri sayfası)
        sinir = None
        for u in r.get("produced_by") or []:
            c = board.components.get(u)
            if c is None or not is_ic(c):
                continue
            metin = " ".join(str(v) for v in ctx.ozellikler(c).values()) + " " + \
                " ".join(" ".join(ctx.pin_metinleri(c, p)) for p in c.pins if p.net == net)
            sinir = _akim_degeri(metin, r"akım sınır\w*|current limit") or \
                _akim_degeri(metin, r"azami|çıkış akım\w*|output current")
            if sinir:
                e["kaynak_akim_siniri_a"] = sinir
                vin = None
                for x in edges:
                    if x.get("via") == u and x.get("to") == net:
                        vin = ctx.fixed.get(x.get("from"))
                if vin:
                    e["kisa_devrede_kaynak_kaybi_w"] = round(vin * sinir, 3)
                    e["not"] = (f"{u} kısa devrede ≈ {vin:g} V × {sinir:g} A = {vin * sinir:.3g} W "
                                "harcar → termal sınırlama/kapanma (veri sayfası koruması varsa)")
        # yol üzerindeki seri elemanlar ve değerleri
        yol = []
        for x in edges:
            if x.get("to") != net or x.get("kind") == "regulator":
                continue
            c = board.components.get(x.get("via"))
            if c is None:
                continue
            metin = " ".join(y for y in (c.value, c.description, c.part_number) if y)
            anma = _akim_degeri(metin, r"") if c.type in ("Fuse", "FerriteBead", "Inductor") else None
            yol.append({"eleman": c.refdes, "tur": c.type, "deger": c.value,
                        **({"anma_akimi_a": anma} if anma else {})})
        if yol:
            e["seri_elemanlar"] = yol
        ilk = None
        sigorta = [y for y in yol if y["tur"] == "Fuse"]
        if sigorta:
            ilk = f"{sigorta[0]['eleman']} sigortası atar (koruma tasarlandığı gibi çalışır)"
        else:
            zayif = [y for y in yol if y.get("anma_akimi_a") and
                     (sinir is None or y["anma_akimi_a"] < sinir)]
            if zayif:
                ilk = (f"{zayif[0]['eleman']} ({zayif[0]['tur']}, anma {zayif[0]['anma_akimi_a']:g} A) "
                       "kaynak akım sınırından düşük — önce bu eleman zorlanır/yanar")
            elif sinir:
                ilk = "kaynak akım sınırına girer; rail çöker, kaynak ısınır (termal kapanma)"
            elif yol:
                # türetilmiş rail: kısa devre akımı seri elemandan geçer
                y = yol[0]
                c = board.components.get(y["eleman"])
                kay = next((x.get("from") for x in edges if x.get("via") == y["eleman"]), None)
                vk = ctx.fixed.get(kay)
                from .topology import parse_r
                rv = parse_r(c.value) if c is not None and c.type == "Resistor" else None
                if rv and rv > 1 and vk:
                    i = vk / rv
                    ilk = (f"akım {y['eleman']} ({c.value}) ile sınırlı: I = {vk:g} V / {c.value} = "
                           f"{i * 1e3:.3g} mA, P = {vk * i * 1e3:.3g} mW — kaynak etkilenmez, "
                           "yalnız bu düğüm çöker")
                else:
                    ilk = (f"kısa devre akımı {y['eleman']} ({y['tur']} {y.get('deger') or ''}) "
                           f"üzerinden {kay or 'üst rail'} kaynağından akar; anma akımı kayıtta "
                           "yok — üst kaynağın akım sınırı kadar akımı taşıyamazsa yanar")
            elif r.get("sources"):
                ilk = ("kart dışı kaynak: koruma (sigorta/akım sınırı) kartta görünmüyor — "
                       "kaynağın akım sınırı ve kablo kesiti belirler; yol üzerindeki diyot/ferrit "
                       "yanabilir")
        if ilk:
            e["ilk_zorlanan"] = ilk
        if len(e) > 2:
            out.append(e)
    return out
