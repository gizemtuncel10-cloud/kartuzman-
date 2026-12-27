"""Rail gerilimlerinin çözümü — güç ağacındaki her rail kaç volt?

``power_tree`` rail’in gerilimini şimdiye kadar YALNIZ net adından okuyordu
(``VCC_3V3`` → 3.3). Ad bir sayı taşımıyorsa (``/VCC_IN``, ``/VEE_IN``,
``VDD_ANALOG``) gerilim ``None`` kalıyordu. Bunun bedeli büyüktür:

* kendi DC çözücümüz (``simulate.solve_dc``) o rail’i sabitleyemez,
* dışarıya verdiğimiz ``board_<isim>.json``'u okuyan LTspice üreteci
  (``ltsim``) rail’e kaynak koyamaz — devrede hiç besleme olmaz ve **bütün
  düğümler sıfır çıkar**. LTspice bunu hata saymaz, "başarıyla" biter.

Oysa kartta bilgi vardır: regülatörün çıkış gerilimi parça numarasında ya da
IC veritabanında yazar, entegrenin besleme ucu için veri sayfası bir gerilim
söyler, ferrit/bobin üzerinden geçen rail da girişiyle aynı gerilimdedir.
Bu modül o bilgiyi toplar ve rail’e yazar.

Çözüm sırası (güvenden aza doğru) — her rail için ``voltage_source`` alanına
hangi yolla bulunduğu yazılır, böylece sayının nereden geldiği JSON'a bakınca
görülür:

1. ``net-adı``            — ad açıkça söylüyor (``power.parse_voltage``)
2. ``regülatör-çıkışı``   — rail’i üreten regülatörün ``electrical.v_out``'u
                            (IC veritabanı) ya da parça numarası (AMS1117-3.3)
3. ``entegre-besleme``    — rail’e bağlı entegrelerin veri sayfası besleme
                            gerilimi (``electrical.supply[].v_typ``)
4. ``filtre-üzerinden``   — ferrit/bobin/0 Ω köprünün öbür ucundaki rail
                            (DC düşümü ihmal edilir)

Fiziksel düzeltmeler (addaki nominalin YERİNE geçer; fark %10'u aşarsa ad
korunur ve uyarı yazılır):

* ``regülatör-geri-besleme`` — ayarlı regülatörde VREF·(1 + Rüst/Ralt)
  (VREF pinin veri sayfası metninden; tolerans analiziyle aynı formül)
* ``diyot-düşümü``          — seri diyotla beslenen, yükü olan ray = üst ray − Vf
* ``entegre-dahili-regülatör`` — IC kaydında ``power_out`` pinin "tipik X V"si
* ``bölücü``                — etkin üreticisi olmayan, yalnız direnç bölücüsüyle
  beslenen ray sıradan düğüm olarak çözülür (DC çözücü de onu sabitlemez)

**Uydurma yapılmaz.** Hiçbir kademe bilgi vermezse rail ``None`` kalır ve
kullanıcı gerilimi elle verir (``ltsim --rail VCC_IN=15``). Kademe 3'te
entegreler birbiriyle çelişiyorsa (biri 3.3 V biri 5 V diyorsa) değer
YAZILMAZ, çelişki uyarı olarak rapora düşer: yanlış bir sayı, eksik bir
sayıdan kötüdür.
"""
from __future__ import annotations

import re

from .classify import is_ic, part_key
from .model import Board

#: İki gerilimin "aynı" sayılma sınırı — %2 ya da 50 mV (hangisi büyükse).
#: Veri sayfaları aynı rayı 3.3 / 3.30 / 3.29 yazabilir; bunlar çelişki değil.
_EPS_REL = 0.02
_EPS_ABS = 0.05


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= max(_EPS_ABS, _EPS_REL * max(abs(a), abs(b)))


def _round(v: float) -> float:
    return round(v, 4)


# ------------------------------------------------------------------ kayıtlar
def _record(board: Board, comp, icdb) -> dict | None:
    """Parçanın bilgi kaydı — önce ``board.ic_knowledge``, sonra IC DB.

    ``electrical.py`` ile aynı sıra: entegrede kimlik üretici parça
    numarasıdır, pasifte value da kimliğin parçasıdır.
    """
    key = part_key(comp)
    for cand in (comp.manufacturer_pn, comp.part_number, key):
        if cand and board.ic_knowledge.get(cand):
            return board.ic_knowledge[cand]
    if icdb is not None and key:
        return icdb.get(key)
    return None


def _electrical(board: Board, comp, icdb) -> dict:
    rec = _record(board, comp, icdb)
    elec = (rec or {}).get("electrical")
    return elec if isinstance(elec, dict) else {}


def _open_icdb():
    try:
        from .knowledge.icdb import ICDatabase
        return ICDatabase()
    except Exception:  # noqa: BLE001 — veritabanı yoksa çözüm yine çalışır
        return None


def ic_kaydi(board: Board, comp, icdb) -> dict:
    """Entegrenin bilgi kaydı — tasarım doğrulama, veri kalitesi ve arıza
    bağlamıyla (``fault.Baglam.bilgi``) AYNI arama: anahtar BOM üretici PN'i
    (``ic_db_key``); önce kartın ``ic_knowledge``'ı, yoksa IC veritabanında
    yalnız birebir/alias eşleşme (kılıfa özgü bilgi), LLM oto-kaydı hariç.

    Bölümler aynı aramayı kullanmazsa kapsam sayıları çelişir (biri 7/8,
    öbürü "6 entegrenin verisi yok" der). Dönüş ``ICDatabase.to_info``
    biçimidir; kayıt yoksa boş sözlük.
    """
    from .classify import ic_db_key
    key = ic_db_key(comp, board.have_bom) or ""
    know = board.ic_knowledge.get(key) if key else None
    if not know:
        # kartın kendi bilgi kaydı eski anahtarlarla da yazılmış olabilir
        for cand in (comp.manufacturer_pn, comp.part_number, part_key(comp)):
            if cand and board.ic_knowledge.get(cand):
                know = board.ic_knowledge[cand]
                break
    if know:
        return know
    if not key or icdb is None:
        return {}
    rec = icdb.get(key)
    if not rec or rec.get("matched_by", "birebir") not in ("birebir", "alias") or \
            rec.get("source") == "llm":
        return {}
    from .knowledge.icdb import ICDatabase
    return ICDatabase.to_info(rec)


def kayit_pin_metinleri(comp, pin, info: dict) -> list[str]:
    """Pinin veri sayfası metinleri: karttaki pin alanları + IC kaydındaki
    aynı pin (adına, ad yoksa numarasına göre) — ``fault.pin_metinleri`` ile
    aynı kaynak sırası."""
    out = [x for x in (pin.function, pin.electrical, pin.connection) if x]
    from .knowledge.pinspec import ad_anahtarlari
    ad = set(ad_anahtarlari(pin.name))
    for e in (info or {}).get("pinler") or []:
        if not isinstance(e, dict):
            continue
        if (ad and ad & set(ad_anahtarlari(e.get("ad")))) or \
                (not ad and str(e.get("pin")) == str(pin.pin)):
            for alan in ("gorev", "elektriksel", "baglanti", "notlar"):
                v = e.get(alan)
                if v and str(v) not in out:
                    out.append(str(v))
            break
    return out


# ------------------------------------------------- kademe 2: regülatör çıkışı
def _regulator_vout(board: Board, comp, icdb) -> tuple[float | None, str | None]:
    """Regülatörün çıkış gerilimi: önce IC veritabanı, sonra parça numarası."""
    v = _electrical(board, comp, icdb).get("v_out")
    if isinstance(v, (int, float)):
        return float(v), "ic-db"
    from .power import _pn_output_voltage
    v = _pn_output_voltage(comp)
    if v is not None:
        return float(v), "parça-no"
    return None, None


# ------------------------------------------------- kademe 3: entegre beslemesi
def _supply_voltage(rail_spec: dict) -> tuple[float | None, str]:
    """Veri sayfası besleme kaydından nominal gerilim.

    ``v_typ`` varsa odur. Yoksa ``v_min``/``v_max`` ancak **dar** bir aralıksa
    (ortalamanın %10'u içinde) ortası alınır ve bu ayrıca işaretlenir; geniş
    aralıkta (2.7–5.5 V gibi) rail’in kaç volt olduğu gerçekten bilinmiyordur,
    ortalamasını almak uydurma olurdu.
    """
    v_typ = rail_spec.get("v_typ")
    if isinstance(v_typ, (int, float)):
        return float(v_typ), "v_typ"
    lo, hi = rail_spec.get("v_min"), rail_spec.get("v_max")
    if isinstance(lo, (int, float)) and isinstance(hi, (int, float)):
        lo, hi = float(lo), float(hi)
        if lo == hi:
            return lo, "v_typ"
        mid = (lo + hi) / 2.0
        if mid and abs(hi - lo) <= 0.10 * abs(mid):
            return mid, "aralık-ortası"
    return None, ""


def _supply_nets(comp, rail_spec: dict) -> list[str]:
    """Besleme kaydının bağlı olduğu netler: pin numarasından, yoksa pin adından."""
    from .pintypes import name_looks_like_rail
    want = {str(p) for p in (rail_spec.get("pins") or [])}
    # Kayıttaki numara başka kılıfa ait olabilir: kartta o numaradaki pinin
    # ADI rayı anlatmıyorsa (CLKOUT, SDA …) numara kabul edilmez. Kabul
    # edilseydi besleme gerilimi YANLIŞ RAYA iddia olarak yazılır, ray gerilimi
    # oradan simülasyona ve elektriksel denetime yayılırdı.
    nets = [p.net for p in comp.pins if p.net and str(p.pin) in want
            and (not p.name or name_looks_like_rail(p.name))]
    if nets:
        return sorted(set(nets))
    name = (rail_spec.get("name") or "").strip().upper()
    if not name:
        return []
    return sorted({p.net for p in comp.pins
                   if p.net and (p.name or "").strip().upper() == name})


def _ic_supply_claims(board: Board, power_nets: set[str],
                      icdb) -> dict[str, list[tuple[float, str, str]]]:
    """{rail: [(gerilim, refdes, yöntem)]} — entegrelerin beslemeden beklentisi."""
    claims: dict[str, list[tuple[float, str, str]]] = {}
    for refdes in sorted(board.components):
        comp = board.components[refdes]
        if not is_ic(comp):
            continue
        for rail_spec in _electrical(board, comp, icdb).get("supply") or []:
            if not isinstance(rail_spec, dict):
                continue
            v, how = _supply_voltage(rail_spec)
            if v is None:
                continue
            for net in _supply_nets(comp, rail_spec):
                if net in power_nets:
                    claims.setdefault(net, []).append((v, refdes, how))
    return claims


# --------------------------------------------------- kademe 4: köprü seçimi
#: Bir köprü direncinin "0 Ω" sayıldığı üst sınır. Ölçüm/koruma dirençleri
#: (0R05, 0R1) de bu sınırın altındadır; DC düşümleri mA'lerde milivolttur.
_ZERO_OHM_MAX = 1.0


def _is_zero_drop(board: Board, refdes: str | None) -> bool:
    """Köprü üzerinden gerilim aynen geçer mi?

    Güç ağacı ferriti, bobini ve **her** iki uçlu direnci rail köprüsü sayar;
    gerilim yayılımı için bu fazla geniştir. İki güç rail’i arasındaki 10 k'lık
    bir direnç bir gerilim bölücünün üst koludur — üzerinden gerilim aynen
    geçmez. Ölçüldü: bu ayrım olmadan ``VCC_5V``–10k–``VREF_DIV`` bölücüsünün
    orta ucu 2.5 V yerine 5 V sabitleniyor ve karşılaştırıcının eşik gerilimi
    sessizce yanlış çıkıyordu.

    Bu yüzden yalnız gerçekten düşümsüz elemanlar kabul edilir: ferrit, bobin
    ve değeri ``_ZERO_OHM_MAX`` altındaki direnç. Değeri okunamayan direnç
    kabul EDİLMEZ — bilinmeyen bir direnci sıfır saymak uydurmadır.
    """
    comp = board.component(refdes or "")
    if comp is None:
        return False
    from .classify import refdes_prefix
    if refdes_prefix(comp.refdes) in ("FB", "L") or \
            comp.type in ("Ferrite", "Inductor"):
        return True
    from .topology import parse_r
    r = parse_r(comp.value)
    return r is not None and r <= _ZERO_OHM_MAX


# ------------------------------------------ fiziksel düzeltme: geri besleme
#: Ad ile hesap arasındaki bu oranı aşan fark "aynı ray" sayılmaz: hesap
#: (geri besleme / diyot / bölücü) adın yerine YAZILMAZ, uyarı düşülür.
#: Ad tasarımcının niyetidir; %10'u aşan fark yanlış eşleşmiş bir VREF ya da
#: yanlış okunmuş bir direnç olabilir — yanlış sayı eksik sayıdan kötüdür.
_FIZIK_BANT = 0.10


def _fizik_uyumlu(ad_v: float | None, v: float) -> bool:
    return ad_v is None or abs(ad_v - v) <= _FIZIK_BANT * max(abs(ad_v), abs(v))


def _fmt_r(ohm: float) -> str:
    if ohm >= 1e6:
        return f"{ohm / 1e6:.4g}M"
    if ohm >= 1e3:
        return f"{ohm / 1e3:.4g}k"
    return f"{ohm:.4g}"


def fb_nominal(board: Board, comp, out_rail: str, icdb) -> dict | None:
    """Ayarlı regülatörün çıkışı: VOUT = VREF·(1 + Rüst/Ralt).

    Geri besleme (FB/ADJ) pininin netinde çıkış rayına giden bir direnç (Rüst)
    ve toprağa giden bir direnç (Ralt) aranır; VREF pinin veri sayfası
    metninden (``dsnot.esik_gerilimi``) — tolerans analiziyle aynı kaynak ve
    formül, böylece iki bölüm aynı nominali söyler. Bulunamazsa None.
    """
    from . import dsnot
    from .pinrole import pin_rolu
    from .topology import parse_r
    info = None
    for p in comp.pins:
        if not p.net or pin_rolu(p.name, p.function) != "feedback":
            continue
        net = board.net(p.net)
        if net is None:
            continue
        ust = alt = None
        for ref, _pin in net.connections:
            c = board.component(ref)
            if c is None or c.type != "Resistor" or not c.populated:
                continue
            ns = c.connected_nets()
            if len(ns) != 2 or p.net not in ns:
                continue
            diger = ns[0] if ns[1] == p.net else ns[1]
            r = parse_r(c.value)
            if r is None or r <= 0:
                continue
            dnet = board.net(diger)
            if diger == out_rail and ust is None:
                ust = (c, r)
            elif dnet is not None and dnet.net_class == "ground" and alt is None:
                alt = (c, r)
        if not (ust and alt):
            continue
        if info is None:
            info = ic_kaydi(board, comp, icdb)
        vref = dsnot.esik_gerilimi(*kayit_pin_metinleri(comp, p, info))
        if not vref:
            continue
        v = vref * (1.0 + ust[1] / alt[1])
        return {"v": v, "vref": vref, "pin": p.name or str(p.pin),
                "r_ust": ust[0].refdes, "r_alt": alt[0].refdes,
                "kaynak": (f"regülatör-geri-besleme ({comp.refdes}: {vref:g} V·(1 + "
                           f"{_fmt_r(ust[1])}/{_fmt_r(alt[1])}))")}
    return None


# ------------------------------------- dahili regülatör (power_out) gerilimi
_TIPIK_V = re.compile(r"(?:tipik|typ(?:ical)?\.?)\s*(\d+(?:[.,]\d+)?)\s*V(?![a-zA-Z])"
                      r"|(\d+(?:[.,]\d+)?)\s*V\s*\((?:tipik|typ)\.?\)", re.I)


def internal_rail_voltage(board: Board, comp, net_name: str, icdb) -> tuple[float | None, str]:
    """Entegrenin ``power_out`` pininin ürettiği gerilim — YALNIZ IC kaydı
    açıkça "tipik X V" diyorsa (DRV8301 DVDD: "3 V – 3.6 V (tipik 3.3 V)").
    GVDD gibi tipik değeri yazmayan çıkış bilinmiyor kalır; koruma eşiği ya
    da mutlak maksimum gerilim çıkış gerilimi sayılmaz."""
    info = ic_kaydi(board, comp, icdb)
    if not info:
        return None, ""
    degerler = set()
    pinler = []
    for p in comp.pins:
        if p.net != net_name or (p.pintype or "") != "power_out":
            continue
        pinler.append(p.name or str(p.pin))
        metin = " ".join(kayit_pin_metinleri(comp, p, info))
        for m in _TIPIK_V.finditer(metin):
            degerler.add(float((m.group(1) or m.group(2)).replace(",", ".")))
    if len(degerler) != 1:
        return None, ""
    return degerler.pop(), f"{'/'.join(pinler)} tipik, IC kaydı"


# --------------------------------------------- fiziksel düzeltme: seri diyot
def _diyot_vf(board: Board, refdes: str) -> float | None:
    comp = board.component(refdes)
    if comp is None:
        return None
    from .simulate import _diode_vf
    return _diode_vf(comp)


def _yuklu(board: Board, net_name: str, edges: list[dict], diyot: str) -> bool:
    """Diyotla beslenen rayda yük var mı? (diyot iletimde mi)

    Yük: bu raydan beslenen başka bir ray, raydaki bir entegre pini ya da
    kondansatör/test noktası dışında herhangi bir eleman. Yüksüz rayda diyot
    düşümü yok sayılacak kadar küçüktür (kaçak akım)."""
    if any(e.get("from") == net_name for e in edges):
        return True
    net = board.net(net_name)
    if net is None:
        return False
    for ref, _pin in net.connections:
        if ref == diyot:
            continue
        c = board.component(ref)
        if c is None or not c.populated:
            continue
        if c.type in ("Capacitor", "TestPoint"):
            continue
        return True
    return False


# ------------------------------------------- fiziksel düzeltme: bölücü rayı
def bolucu_raylari(edges: list[dict], rails: list[dict] | None = None) -> set[str]:
    """Etkin üreticisi olmayan, yalnız direnç bölücüsüyle beslenen raylar."""
    gelen: dict[str, set[str]] = {}
    for e in edges:
        gelen.setdefault(e.get("to"), set()).add(e.get("kind"))
    kaynakli = {r["net"] for r in rails or [] if r.get("sources")}
    return {n for n, k in gelen.items() if k == {"divider"} and n not in kaynakli}


def _bolucu_raylari(board: Board, by_net: dict, edges: list[dict], setv) -> None:
    hedef = bolucu_raylari(edges, list(by_net.values()))
    if not hedef:
        return
    from .simulate import _nodal_solve, _resistor_edges
    sabit: dict[str, float] = {}
    for n, net in board.nets.items():
        if net.net_class == "ground":
            sabit[n] = 0.0
        elif n in by_net and n not in hedef and by_net[n].get("voltage") is not None:
            sabit[n] = float(by_net[n]["voltage"])
    r_edges = _resistor_edges(board)
    cozum = _nodal_solve(sabit, r_edges, [], [])
    for n in sorted(hedef):
        v = cozum.get(n)
        if v is None:
            continue
        refs = sorted({ref for a, b, _r, ref in r_edges if n in (a, b)})
        setv(n, v, f"bölücü ({'/'.join(refs[:4])})")


# ------------------------------------------------------------------ ana çözüm
def resolve_rail_voltages(board: Board, rails: list[dict], edges: list[dict],
                          warnings: list[str], icdb=None) -> int:
    """``rails`` içindeki boş ``voltage`` alanlarını yerinde doldurur.

    Adı gerilim söyleyen rail’lere DOKUNULMAZ (``voltage_source`` yalnız
    ``net-adı`` olarak işaretlenir): tasarımcının net adı en açık niyettir.
    Dönüş: yeni doldurulan rail sayısı.
    """
    if icdb is None:
        icdb = _open_icdb()

    by_net = {r["net"]: r for r in rails}
    for r in rails:
        # DİKKAT: ``setdefault`` yetmez — ray sözlüğü ``voltage_source``ı
        # None olarak taşır, setdefault onu değiştirmez ve addan çözülen
        # rayların hepsi kaynaksız kalırdı.
        if r.get("voltage") is not None and not r.get("voltage_source"):
            r["voltage_source"] = "net-adı"
    filled = 0

    def put(net: str, v: float, source: str) -> None:
        nonlocal filled
        rail = by_net.get(net)
        if rail is None or rail.get("voltage") is not None:
            return
        rail["voltage"] = _round(v)
        rail["voltage_source"] = source
        filled += 1

    def setv(net: str, v: float, source: str) -> None:
        """Fiziksel hesapla (geri besleme / diyot / bölücü) DÜZELTME: addan
        okunan nominalin yerine geçer; fark bandı aşıyorsa yazılmaz."""
        nonlocal filled
        rail = by_net.get(net)
        if rail is None:
            return
        ad_v = rail.get("voltage") if rail.get("voltage_source") == "net-adı" else None
        if not _fizik_uyumlu(ad_v, v):
            warnings.append(f"{net}: ad {ad_v:g} V diyor ama {source} {v:.4g} V veriyor "
                            "— ad gerilimi korundu, denetlenmeli")
            return
        if rail.get("voltage") is None:
            filled += 1
        # hesapla bulunan gerilim 4 anlamlı basamak (simülasyonla aynı yazım)
        rail["voltage"] = float(f"{v:.4g}")
        rail["voltage_source"] = source

    # --- kademe 1b: ayarlı regülatör çıkışı geri besleme bölücüsünden
    #     (VREF·(1 + Rüst/Ralt)) — ad "5V" dese de regülatör 5.034 V üretir;
    #     FB düğümünü addan geri hesaplamak (FB = 5.0·Ralt/(Rüst+Ralt)) yanlış
    for edge in edges:
        if edge.get("kind") != "regulator":
            continue
        comp = board.component(edge.get("via") or "")
        if comp is None:
            continue
        fb = fb_nominal(board, comp, edge["to"], icdb)
        if fb is not None:
            setv(edge["to"], fb["v"], fb["kaynak"])

    # --- kademe 2: rayı üreten regülatörün çıkış gerilimi
    for edge in edges:
        if edge.get("kind") != "regulator":
            continue
        comp = board.component(edge.get("via") or "")
        if comp is None:
            continue
        v, how = _regulator_vout(board, comp, icdb)
        if v is None:
            continue
        dst = edge["to"]
        known = (by_net.get(dst) or {}).get("voltage")
        if known is not None:
            # Ad ile veri sayfası çelişiyorsa sessiz kalma: biri yanlış ve
            # hangisinin yanlış olduğunu kart sahibi bilir.
            if not _close(known, v) and not _close(known, -v):
                warnings.append(
                    f"{dst}: rail adı {known:g} V diyor ama {comp.refdes} "
                    f"({how}) {v:g} V veriyor — hangisinin doğru olduğu "
                    "denetlenmeli")
            continue
        # Negatif regülatörde parça numarası çoğu zaman GENLİK verir
        # (LT1964-5 → -5 V). İşareti ancak ray adı negatifliği söylüyorsa
        # çeviririz; söylemiyorsa pozitif kabul edilir.
        from .power import _is_negative_name
        if v > 0 and _is_negative_name(dst):
            v = -v
        put(dst, v, f"regülatör-çıkışı ({comp.refdes}, {how})")

    # --- kademe 3: raya bağlı entegrelerin veri sayfası besleme gerilimi
    power_nets = set(by_net)
    for net, claims in sorted(_ic_supply_claims(board, power_nets, icdb).items()):
        rail = by_net.get(net)
        if rail is None or rail.get("voltage") is not None:
            continue
        first = claims[0][0]
        if not all(_close(first, v) for v, _r, _h in claims):
            detail = ", ".join(f"{r}={v:g} V" for v, r, _h in claims)
            warnings.append(
                f"{net}: rail’e bağlı entegreler farklı besleme gerilimi "
                f"söylüyor ({detail}) — rail gerilimi yazılmadı")
            continue
        refs = ", ".join(sorted({r for _v, r, _h in claims}))
        how = claims[0][2]
        put(net, first, f"entegre-besleme ({refs}, {how})")

    # --- kademe 3b: entegrenin dahili regülatör çıkışı (power_out pini):
    #     gerilim yalnız IC kaydı "tipik X V" diyorsa
    for edge in edges:
        if edge.get("kind") != "internal":
            continue
        comp = board.component(edge.get("via") or "")
        if comp is None:
            continue
        v, how = internal_rail_voltage(board, comp, edge["to"], icdb)
        if v is not None:
            put(edge["to"], v, f"entegre-dahili-regülatör ({comp.refdes} {how})")

    # --- kademe 4: ferrit/bobin/0 Ω köprü üzerinden yayılım (DC düşümü ~0)
    #     Köprü iki yönlü çalışır: bilinen uç hangisiyse öbürünü besler.
    #     Seri diyotla beslenen ray = üst ray − Vf (aşağı uçta yük varsa
    #     diyot iletimdedir). İkisi birbirini besleyebilir → birlikte yinelenir.
    bridges = [(e["from"], e["to"], e["via"]) for e in edges
               if e.get("kind") == "filter" and _is_zero_drop(board, e.get("via"))]
    diyotlu = [e for e in edges if e.get("kind") == "diode"]
    uretilen = {e["to"] for e in edges if e.get("kind") in ("regulator", "internal")}
    diyot_ok: set[str] = set()
    for _ in range(len(bridges) + len(diyotlu) + 1):
        changed = False
        for a, b, via in bridges:
            va = (by_net.get(a) or {}).get("voltage")
            vb = (by_net.get(b) or {}).get("voltage")
            if va is not None and vb is None:
                put(b, va, f"filtre-üzerinden ({via})")
                changed = True
            elif vb is not None and va is None:
                put(a, vb, f"filtre-üzerinden ({via})")
                changed = True
        aday: dict[str, tuple[float, str]] = {}
        for e in diyotlu:
            dst = e["to"]
            if dst in diyot_ok or dst in uretilen or (by_net.get(dst) or {}).get("sources"):
                continue
            src_rail = by_net.get(e["from"]) or {}
            v_up, vf = src_rail.get("voltage"), _diyot_vf(board, e["via"])
            if v_up is None or vf is None or v_up <= 0 or \
                    not _yuklu(board, dst, edges, e["via"]):
                continue
            # OR-ing: birden çok diyot besliyorsa en yüksek anot kazanır
            if dst not in aday or v_up - vf > aday[dst][0]:
                aday[dst] = (v_up - vf, f"diyot-düşümü ({e['via']}: {v_up:g} V − "
                                        f"{vf:g} V Vf, model)")
        for dst, (v, src) in aday.items():
            diyot_ok.add(dst)
            setv(dst, v, src)
            changed = True
        if not changed:
            break

    # --- kademe 5: yalnız direnç bölücüsüyle üretilen raylar (1.5VREF):
    #     etkin üreticisi yok → sıradan düğüm gibi çözülür (bölücü yüklüyse de
    #     doğru), addaki nominal yazılmaz.
    _bolucu_raylari(board, by_net, edges, setv)

    return filled


# ------------------------------------------------------------------ okuyucular
def rail_map(board: Board) -> dict[str, float]:
    """{rail: gerilim} — çözülmüş güç ağacından. Ağaç yoksa boş."""
    tree = board.analysis.get("power_tree") or {}
    out: dict[str, float] = {}
    for r in tree.get("rails") or []:
        if isinstance(r, dict) and isinstance(r.get("voltage"), (int, float)):
            out[r["net"]] = float(r["voltage"])
    return out


def voltage_of(board: Board, net: str | None) -> float | None:
    """Netin rail gerilimi — önce çözülmüş güç ağacı, sonra net adı.

    ``power.parse_voltage``'ın yerine geçer: ad çözümü hâlâ son çare olarak
    durur (güç ağacı henüz kurulmadıysa ya da net rail değilse).
    """
    if not net:
        return None
    v = rail_map(board).get(net)
    if v is not None:
        return v
    from .power import parse_voltage
    return parse_voltage(net)
