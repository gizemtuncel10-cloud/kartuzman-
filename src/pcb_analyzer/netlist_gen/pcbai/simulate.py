"""Analitik DC çalışma noktası hesaplayıcı — devre analizi Faz 5+ (ngspice'SIZ).

SPICE yerine saf Python **düğüm analizi** (nodal analysis): değeri bilinen
dirençlerden iletkenlik matrisi kurulur, güç rail’leri (adından gerilimi
çözülenler) ve toprak sabit düğüm alınır, bilinmeyen düğüm gerilimleri
Gauss eliminasyonu (kısmi pivotlama) ile çözülür. Hiçbir ek paket gerekmez.

LTspice'ın DC operating point (.op) analizine karşılık gelir:
- Dirençler: iletkenlik damgası (yüklü bölücüler, R merdivenleri doğru çözülür)
- Diyot/LED: sabit düşüm + seri direnç eşlik modeli (companion model),
  iletim/kesim durumu yinelenerek bulunur (LED≈2.0 V, Si≈0.7 V, Schottky≈0.3 V)
- Kondansatör: DC'de açık devre (üzerindeki DC gerilim raporlanır)
- Bobin/ferrit: DC'de ~kısa devre
- IC pinleri: yüksek empedans; beklenen ölçümler ayrıca kural tabanlı üretilir
  (besleme pinlerinde rail gerilimi, regülatör çıkışı, pull-up'lı hatların
  boştaki seviyesi, kristal pinleri, lojik salınım aralığı)

Çıktı ``board.analysis["simulation"]`` → board JSON ``simulation``:
  dc_nodes / net_voltages / diode_states / component_op / ic_expectations
  / led_currents / pullup_currents / assumptions
"""
from __future__ import annotations

import re

from .circuits import annotate_net_classes
from .classify import is_ic
from .model import Board, Component
from .pintypes import name_looks_like_rail
from .railvolt import voltage_of
from .topology import parse_r

ASSUMPTIONS = [
    "IC pinleri yüksek empedans varsayıldı (yük akımı çekmez)",
    "Yalnız değeri bilinen dirençler hesaba katıldı; kondansatörler DC'de açık devre",
    "Sabit düğümler yalnız gerçek kaynaklardır: konnektör/batarya giriş rayları "
    "(ad gerilimi) ve regülatör çıkışları (geri besleme bölücüsü varsa "
    "VREF·(1 + Rüst/Ralt), yoksa ad / IC sabit çıkış gerilimi); seri diyotla "
    "beslenen ray = üst ray − Vf; yalnız direnç bölücüsüyle üretilen raylar "
    "sıradan düğüm gibi çözüldü (kaynağı power_tree.rails[].voltage_source)",
    "Entegre çıkışının ya da G/Ç pininin sürdüğü hatlar (ve yalnız dirençle "
    "onlara bağlı düğümler) statik çözümde bilinmiyor sayıldı — unknown_nets",
    "Diyot/LED sabit düşüm modeliyle çözüldü: LED≈2.0 V, silisyum≈0.7 V, "
    "Schottky≈0.3 V; iletimde ~5Ω seri direnç",
    "Yönü pin adından (A/K) bilinmeyen diyotlar ön-çözüm potansiyeline göre "
    "yönlendirildi (iletim yönü varsayımı)",
    "Transistöre bağlı düğümler doğrusal çözümde raporlanmaz",
    "Sonuçlar statik DC beklentileridir — aktif sürülen hatlarda anlık durum değişir",
]

# 0R / çok küçük dirençler ideal kısa yerine bu değerle temsil edilir
_MIN_R = 1e-3
_RD_ON = 5.0      # iletimdeki diyotun eşlik modeli seri direnci (Ω)
_G_LEAK = 1e-9    # kesimdeki diyot kaçak iletkenliği (matris tekilleşmesin)
_VF_LED = 2.0
_VF_SI = 0.7
_VF_SCHOTTKY = 0.3

_ANODE_NAMES = {"A", "AN", "ANODE", "ANOD", "ANOT", "+"}
_CATHODE_NAMES = {"K", "C", "CAT", "CATHODE", "KATOT", "KATOD", "-"}
_SCHOTTKY_PAT = re.compile(r"SCHOTTKY|BAT\d|MBR|1N58|^(SS|SB|SK)\d")
_HZ = re.compile(r"(\d+(?:\.\d+)?)\s*(K|M|G)?HZ", re.I)


def _gauss_solve(a: list[list[float]], b: list[float]) -> list[float] | None:
    """Kısmi pivotlamalı Gauss eliminasyonu (saf Python). Tekil ise None."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-12:
            return None
        m[col], m[piv] = m[piv], m[col]
        inv = 1.0 / m[col][col]
        for r in range(col + 1, n):
            f = m[r][col] * inv
            if f == 0.0:
                continue
            for c in range(col, n + 1):
                m[r][c] -= f * m[col][c]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        s = m[r][n] - sum(m[r][c] * x[c] for c in range(r + 1, n))
        x[r] = s / m[r][r]
    return x


# ---------------------------------------------------------------- elemanlar
def _is_led(comp: Component) -> bool:
    return comp.type == "LED" or (comp.type == "Diode" and
                                  "LED" in (comp.value or "").upper())


def _diode_vf(comp: Component) -> float:
    if _is_led(comp):
        return _VF_LED
    txt = " ".join(x for x in (comp.part_number, comp.manufacturer_pn,
                               comp.value) if x).upper()
    if _SCHOTTKY_PAT.search(txt):
        return _VF_SCHOTTKY
    return _VF_SI


def _two_nets(comp: Component) -> list[str]:
    ns: list[str] = []
    for p in comp.pins:
        if p.net and p.net not in ns:
            ns.append(p.net)
    return ns


def _resistor_edges(board: Board) -> list[tuple[str, str, float, str]]:
    """Değeri bilinen 2 uçlu dirençler: (net_a, net_b, ohm, refdes)."""
    edges = []
    for comp in board.components.values():
        if not comp.populated:      # DNP → açık devre
            continue
        if comp.type in ("Inductor", "FerriteBead", "Fuse"):
            # DC'de bobin/ferrit/sigorta ≈ kısa devre (küçük DC direnci): iki
            # ucu aynı düğüm gibi davranır, ferritli sinyal hattı da çözülür
            ns = _two_nets(comp)
            if len(ns) == 2:
                edges.append((ns[0], ns[1], _DCR_OHM, comp.refdes))
            continue
        if comp.type != "Resistor":
            continue
        ns = _two_nets(comp)
        if len(ns) != 2:
            continue
        r = parse_r(comp.value)
        if r is None:
            continue
        edges.append((ns[0], ns[1], max(r, _MIN_R), comp.refdes))
    return edges


# bobin/ferrit/sigortanın DC modeli: tipik DC direnci (DCR)
_DCR_OHM = 0.05


def _diode_elements(board: Board, volt0) -> list[dict]:
    """2 uçlu diyot/LED elemanları; yön pin adından, yoksa ön-çözümden."""
    out = []
    for comp in board.components.values():
        if not comp.populated:      # DNP → açık devre
            continue
        if comp.type not in ("Diode", "LED"):
            continue
        ns = _two_nets(comp)
        if len(ns) != 2:
            continue
        anode = cathode = None
        for p in comp.pins:
            nm = (p.name or "").strip().upper()
            if nm in _ANODE_NAMES:
                anode = p.net
            elif nm in _CATHODE_NAMES:
                cathode = p.net
        oriented_by = "pin-adı"
        if not (anode and cathode and anode != cathode):
            # ön-çözüm potansiyeline göre: yüksek taraf anot (iletim varsayımı)
            va, vb = volt0(ns[0]), volt0(ns[1])
            if va is None and vb is None:
                continue          # tamamen yüzen diyot — çözüme katkısı yok
            if va is None:
                va = -1e9         # bilinmeyen taraf düşük varsayılır
            if vb is None:
                vb = -1e9
            anode, cathode = (ns[0], ns[1]) if va >= vb else (ns[1], ns[0])
            oriented_by = "ön-çözüm"
        out.append({"refdes": comp.refdes, "anode": anode, "cathode": cathode,
                    "vf": _diode_vf(comp),
                    "kind": "LED" if _is_led(comp) else "Diode",
                    "oriented_by": oriented_by})
        # zener: ters yönde Vz'de kırılır → katottan anoda Vz "ileri gerilimli"
        # ikinci eleman (aynı iteratif çözücü kenetlemeyi bulur)
        vz = _zener_vz(comp) if oriented_by == "pin-adı" else None
        if vz:
            out.append({"refdes": comp.refdes, "anode": cathode, "cathode": anode,
                        "vf": vz, "kind": "Zener", "oriented_by": oriented_by,
                        "zener": True})
    return out


def _zener_vz(comp: Component) -> float | None:
    """Zener kırılma gerilimi: parça no/değer '5V1', 'BZX84C5V1', açıklama 'Vz 5.1V'."""
    from .classify import is_zener
    if not is_zener(comp):
        return None
    pn = " ".join(x for x in (comp.manufacturer_pn, comp.part_number, comp.value) if x)
    m = re.search(r"(\d+)V(\d+)", pn)
    if m:
        return float(f"{m.group(1)}.{m.group(2)}")
    m = re.search(r"V_?Z[^0-9]{0,8}(\d+(?:[.,]\d+)?)\s*V", comp.description or "", re.I) or \
        re.search(r"(?<![\d.])(\d+(?:[.,]\d+)?)\s*V(?![a-zA-Z0-9])", comp.value or "")
    return float(m.group(1).replace(",", ".")) if m else None


# ---------------------------------------------------------------- çözücü
def _nodal_solve(fixed: dict[str, float],
                 r_edges: list[tuple[str, str, float, str]],
                 diodes: list[dict], states: list[bool]) -> dict[str, float]:
    """Verilen diyot iletim durumlarıyla tek DC çözümü (ada ada)."""
    adj: dict[str, list[str]] = {}

    def link(a: str, b: str) -> None:
        adj.setdefault(a, []).append(b)
        adj.setdefault(b, []).append(a)

    for a, b, _r, _ref in r_edges:
        link(a, b)
    for d in diodes:
        link(d["anode"], d["cathode"])

    # sabitlerden erişilebilir bilinmeyenler (yüzen ağlar tekillik → dışla)
    seen = {n for n in adj if n in fixed}
    stack = list(seen)
    while stack:
        cur = stack.pop()
        for nxt in adj.get(cur, []):
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    unknown = {n for n in adj if n not in fixed and n in seen}
    if not unknown:
        return {}

    # bağımsız adacıklara ayır — Gauss O(n³), tek dev matris yerine ada ada
    comp_of: dict[str, int] = {}
    comp_id = 0
    for start in sorted(unknown):
        if start in comp_of:
            continue
        stack2 = [start]
        comp_of[start] = comp_id
        while stack2:
            cur = stack2.pop()
            for nxt in adj.get(cur, []):
                if nxt in unknown and nxt not in comp_of:
                    comp_of[nxt] = comp_id
                    stack2.append(nxt)
        comp_id += 1
    groups: dict[int, list[str]] = {}
    for n, cid in comp_of.items():
        groups.setdefault(cid, []).append(n)

    # kenarları/diyotları düğüme göre indeksle: her ada yalnız KENDİ
    # elemanlarını gezer (binlerce küçük adada tüm listeyi taramak O(n²)'ydi)
    e_by: dict[str, list[int]] = {}
    for i, (a, b, _r, _ref) in enumerate(r_edges):
        e_by.setdefault(a, []).append(i)
        e_by.setdefault(b, []).append(i)
    d_by: dict[str, list[int]] = {}
    for i, d in enumerate(diodes):
        d_by.setdefault(d["anode"], []).append(i)
        d_by.setdefault(d["cathode"], []).append(i)

    solved: dict[str, float] = {}
    for nodes in groups.values():
        if len(nodes) > 300:   # anormal büyük doğrusal sistem — atla
            continue
        nodes = sorted(nodes)
        idx = {n: i for i, n in enumerate(nodes)}
        n_u = len(nodes)
        a_mat = [[0.0] * n_u for _ in range(n_u)]
        b_vec = [0.0] * n_u
        e_ids = sorted({i for n in nodes for i in e_by.get(n, ())})
        d_ids = sorted({i for n in nodes for i in d_by.get(n, ())})
        for a, b, r, _ref in (r_edges[i] for i in e_ids):
            ia, ib = idx.get(a), idx.get(b)
            if ia is None and ib is None:
                continue
            g = 1.0 / r
            if ia is not None:
                a_mat[ia][ia] += g
            if ib is not None:
                a_mat[ib][ib] += g
            if ia is not None and ib is not None:
                a_mat[ia][ib] -= g
                a_mat[ib][ia] -= g
            elif ia is not None and b in fixed:
                b_vec[ia] += g * fixed[b]
            elif ib is not None and a in fixed:
                b_vec[ib] += g * fixed[a]
        # diyot eşlik modeli: I = g·(Va − Vk − Vf)  (iletimde g=1/RD_ON,
        # kesimde küçük kaçak g ve Vf=0 — matris tekilleşmesin)
        for d, on in ((diodes[i], states[i]) for i in d_ids):
            an, ka = d["anode"], d["cathode"]
            ia, ik = idx.get(an), idx.get(ka)
            if ia is None and ik is None:
                continue
            g = (1.0 / _RD_ON) if on else _G_LEAK
            vf = d["vf"] if on else 0.0
            if ia is not None:
                a_mat[ia][ia] += g
                b_vec[ia] += g * vf
                if ik is not None:
                    a_mat[ia][ik] -= g
                elif ka in fixed:
                    b_vec[ia] += g * fixed[ka]
            if ik is not None:
                a_mat[ik][ik] += g
                b_vec[ik] -= g * vf
                if ia is not None:
                    a_mat[ik][ia] -= g
                elif an in fixed:
                    b_vec[ik] += g * fixed[an]
        x = _gauss_solve(a_mat, b_vec)
        if x is not None:
            for n in nodes:
                solved[n] = x[idx[n]]
    return solved


def solve_dc(board: Board) -> dict:
    """R + diyot/LED ağındaki bilinmeyen düğüm gerilimlerini çözer.

    Dönüş: {"fixed": {net: V}, "solved": {net: V}, "edges": n,
            "diodes": [{refdes, anode, cathode, vf, state, current_ma, ...}]}
    """
    annotate_net_classes(board)

    # sabit düğümler: toprak = 0 V, gerilimi güç ağacında çözülen raylar
    # (kaynak / regülatör çıkışı / diyot düşümü). Etkin üreticisi olmayan,
    # yalnız direnç bölücüsüyle beslenen "ray" (1.5VREF) SABİTLENMEZ: adındaki
    # nominale çakılırsa bölücüde KCL tutmaz (üst koldan 0.180 mA girer, alt
    # koldan 0.183 mA çıkar) — sıradan düğüm olarak çözülür.
    pt = board.analysis.get("power_tree") or {}
    serbest = _bolucu_raylari(pt)
    fixed: dict[str, float] = {}
    for n, net in board.nets.items():
        if net.net_class == "ground":
            fixed[n] = 0.0
        elif net.net_class == "power" and n not in serbest:
            # ad çözümü tek başına yetmez: adı sayı taşımayan raylar
            # (VCC_IN) güç ağacında veri sayfasından çözülmüş olabilir
            v = voltage_of(board, n)
            if v is not None:
                fixed[n] = v

    r_edges = _resistor_edges(board)

    # 1) ön-çözüm (diyotsuz) — diyot yönlendirmesi için potansiyel tahmini
    pre = _nodal_solve(fixed, r_edges, [], [])

    def volt0(n: str) -> float | None:
        return fixed.get(n, pre.get(n))

    diodes = _diode_elements(board, volt0)

    # Güç yolundaki seri diyot (ters polarite koruması, OR-ing): iki ucu da
    # sabit ray, katot rayı güç ağacında "üst ray − Vf" olarak çözüldü →
    # diyot yükün tamamını taşır, İLETİMDEDİR. Akımı düğüm analizinden değil
    # ray bütçesinden gelir (electrical: aşağı rayın toplam yükü).
    guc_yolu = _guc_yolu_diyotlari(pt)
    for d in diodes:
        if d["refdes"] in guc_yolu and d["anode"] in fixed and d["cathode"] in fixed \
                and not d.get("zener"):
            d["guc_yolu"] = True

    # 2) iletim/kesim yinelemesi: hepsi iletimde varsayılır, durum
    #    kararlılaşana dek çözüm tekrarlanır (sabit düşüm modeli)
    states = [True] * len(diodes)
    solved = pre
    for _ in range(25):
        solved = _nodal_solve(fixed, r_edges, diodes, states)

        def volt(n: str) -> float | None:
            return fixed.get(n, solved.get(n))

        new_states = []
        for d, on in zip(diodes, states):
            va, vk = volt(d["anode"]), volt(d["cathode"])
            if d.get("guc_yolu"):
                new_states.append(True)
            elif va is None or vk is None:
                new_states.append(False)
            elif on:
                new_states.append((va - vk - d["vf"]) / _RD_ON > 1e-9)
            else:
                new_states.append((va - vk) > d["vf"] + 1e-3)
        if new_states == states:
            break
        states = new_states

    def volt(n: str) -> float | None:
        return fixed.get(n, solved.get(n))

    for d, on in zip(diodes, states):
        va, vk = volt(d["anode"]), volt(d["cathode"])
        d["state"] = "iletimde" if on else "kesimde"
        d["current_ma"] = (_round_v((va - vk - d["vf"]) / _RD_ON * 1000.0)
                           if on and va is not None and vk is not None else 0.0)
        d["v_anode"] = _round_v(va) if va is not None else None
        d["v_cathode"] = _round_v(vk) if vk is not None else None
        d["note"] = None
        if d.get("guc_yolu"):
            # akım = aşağı rayın yükü; electrical.rail_budget doldurur
            d["current_ma"] = None
            d["note"] = (f"güç yolu seri diyotu — {d['cathode']} rayının tüm yükünü "
                         "taşır; akım ray bütçesinden")
            continue
        if on and d["current_ma"] is not None and d["current_ma"] > 50:
            d["note"] = ("⚠ seri akım sınırlama direnci görünmüyor — "
                         "hesaplanan akım model üst sınırıdır (gerçek akım "
                         "eleman iç direncine bağlı)")

    # raporlanabilir düğümler: en az bir "gerçek" kenara (R ya da iletimdeki
    # diyot) dokunanlar — yalnız kesimdeki diyot kaçağıyla beslenen düğümün
    # gerilimi anlamsızdır
    real_touch: set[str] = set()
    for a, b, _r, _ref in r_edges:
        real_touch.add(a)
        real_touch.add(b)
    diode_nets: set[str] = set()
    for d, on in zip(diodes, states):
        diode_nets.add(d["anode"])
        diode_nets.add(d["cathode"])
        if on:
            real_touch.add(d["anode"])
            real_touch.add(d["cathode"])
    solved = {n: v for n, v in solved.items() if n in real_touch}

    return {"fixed": fixed, "solved": solved, "edges": len(r_edges),
            "diodes": diodes, "diode_nets": diode_nets}


def _round_v(v: float) -> float:
    return float(f"{v:.4g}")


def _bolucu_raylari(pt: dict) -> set[str]:
    """Güç ağacında gerilimi bölücüden çözülen (etkin üreticisi olmayan) raylar."""
    return {r["net"] for r in pt.get("rails") or []
            if isinstance(r, dict) and str(r.get("voltage_source") or "").startswith("bölücü")}


def _guc_yolu_diyotlari(pt: dict) -> set[str]:
    """Katot rayı güç ağacında "üst ray − Vf" diye çözülen seri diyotlar."""
    dusum = {r["net"] for r in pt.get("rails") or []
             if isinstance(r, dict) and str(r.get("voltage_source") or "").startswith("diyot-düşümü")}
    return {e.get("via") for e in pt.get("edges") or []
            if isinstance(e, dict) and e.get("kind") == "diode" and e.get("to") in dusum}


def seri_diyot_akimi_yaz(board: Board, refdes: str, i_ma: float | None,
                         kaynak: str) -> None:
    """Güç yolu seri diyotunun akımını (ray bütçesinden) simülasyon kayıtlarına
    yazar: ``diode_states`` ve ``component_op`` aynı sayıyı göstersin.
    ``electrical`` çağırır (bütçe simülasyondan SONRA kurulur)."""
    sim = board.analysis.get("simulation") or {}
    for d in sim.get("diode_states") or []:
        if d.get("refdes") == refdes and d.get("current_ma") is None:
            d["current_ma"] = None if i_ma is None else _round_v(i_ma)
            d["note"] = kaynak
    for op in sim.get("component_op") or []:
        if op.get("refdes") == refdes and op.get("i_ma") is None:
            op["i_ma"] = None if i_ma is None else _round_v(i_ma)
            op["note"] = kaynak
            if i_ma is not None and op.get("vf") is not None:
                op["p_mw"] = _round_v(i_ma * float(op["vf"]))


# ------------------------------------------------- sürülen düğümler
# İtme-çekme çıkış pin adları (fault._CIKIS_ADI ile aynı kalıp)
_CIKIS_ADI = re.compile(r"^(V?OUT[A-D\d]?|OUT_?[A-D\d]|[A-D]?OUT|DOUT|SDO|MISO|TXD?\d?)$")
# MCU genel amaçlı G/Ç pini (PA0, PB12): seviyesi yazılıma bağlı
_GPIO_ADI = re.compile(r"^P[A-K]\d{1,2}$")
_ITME_CEKME = {"output", "tri_state", "tristate", "power_out"}
_GC = {"bidirectional", "bidi", "io", "inout"}


def _surulen_dugumler(board: Board, dc: dict) -> dict[str, str]:
    """{net: gerekçe} — statik DC değeri olmayan (sürülen) çözülmüş düğümler.

    * İtme-çekme çıkışın (pin tipi output/tri_state, adı OUT/DOUT/TX…)
      sürdüğü düğüm: gerilimi entegrenin çıkışıdır (op-amp çıkışı, gate
      sürücü çıkışı) — IC pinini yüksek empedans sayan çözüm 0 V bulur.
    * MCU G/Ç pininin (PA1, PB1) düğümü: seviye yazılıma bağlıdır. Yalnız
      düğümün adasında sıfırdan farklı bir raya giden direnç (pull-up) varsa
      boştaki seviye tasarımla belirlidir (I2C, reset, open-drain hatlar) ve
      çözüm korunur; yalnız pull-down varsa sürücü HIGH verince değişir.
    * Bu düğümlere yalnız direnç/diyot/bobinle bağlı (sabit ray üzerinden
      geçmeyen) düğümler de aynı "ada"dadır, gerilimi sürülen uca bağlıdır.
    Açık-drenaj/kolektör çıkış sürmez (pull-up seviyeyi verir).
    """
    fixed = dc.get("fixed") or {}
    solved = dc.get("solved") or {}
    itme: dict[str, str] = {}
    gpio: dict[str, str] = {}
    for comp in board.components.values():
        if not is_ic(comp) or not comp.populated:
            continue
        for p in comp.pins:
            if not p.net or p.net in fixed:
                continue
            tip = (p.pintype or "").lower()
            ad = (p.name or "").strip().upper()
            etiket = f"{comp.refdes}.{p.name or p.pin}"
            if tip in ("open_drain", "open_collector"):
                continue
            if tip in _ITME_CEKME or ((not tip or tip == "unspecified") and _CIKIS_ADI.match(ad)):
                itme.setdefault(p.net, etiket)
            elif tip in _GC or _GPIO_ADI.match(ad):
                gpio.setdefault(p.net, etiket)
    if not itme and not gpio:
        return {}
    # adalar: sabit olmayan düğümler, R/L/FB + diyot kenarlarıyla
    adj: dict[str, set[str]] = {}
    pullup: set[str] = set()
    for a, b, _r, _ref in _resistor_edges(board):
        for x, y in ((a, b), (b, a)):
            if x in fixed:
                continue
            if y in fixed:
                if fixed[y]:
                    pullup.add(x)
                continue
            adj.setdefault(x, set()).add(y)
    for d in dc.get("diodes") or []:
        a, k = d["anode"], d["cathode"]
        if a not in fixed and k not in fixed:
            adj.setdefault(a, set()).add(k)
            adj.setdefault(k, set()).add(a)
    out: dict[str, str] = {}
    gorulen: set[str] = set()
    for bas in sorted(set(itme) | set(gpio)):
        if bas in gorulen:
            continue
        ada, yigin = {bas}, [bas]
        while yigin:
            n = yigin.pop()
            for m in adj.get(n, ()):
                if m not in ada:
                    ada.add(m)
                    yigin.append(m)
        gorulen |= ada
        suren = sorted({itme[n] for n in ada if n in itme})
        if suren:
            neden = f"{', '.join(suren[:3])} çıkışı sürer — statik değer çıkışa bağlı"
        elif not (ada & pullup):
            g = sorted({gpio[n] for n in ada if n in gpio})
            neden = f"{', '.join(g[:3])} G/Ç pini sürer — seviye yazılıma bağlı"
        else:
            continue
        for n in ada:
            if n in solved:
                out[n] = neden
    return out


# ------------------------------------------------- komponent çalışma noktası
def _component_ops(board: Board, netv: dict[str, float],
                   diodes: list[dict]) -> list[dict]:
    """Her pasif için çalışma noktası: uç gerilimleri, düşüm, akım, güç."""
    dmap: dict[str, dict] = {}
    for d in diodes:
        # zener iki elemanla modellenir (ileri + ters kırılma): iletimde olan esas
        if d["refdes"] not in dmap or (d.get("state") == "iletimde" and
                                       dmap[d["refdes"]].get("state") != "iletimde"):
            dmap[d["refdes"]] = d
    ops: list[dict] = []
    for refdes in sorted(board.components):
        comp = board.components[refdes]
        ns = _two_nets(comp)
        if comp.type == "Resistor" and len(ns) == 2:
            va, vb = netv.get(ns[0]), netv.get(ns[1])
            if va is None and vb is None:
                continue
            op = {"refdes": refdes, "type": "R", "value": comp.value,
                  "nets": ns,
                  "v": [None if x is None else _round_v(x) for x in (va, vb)]}
            r = parse_r(comp.value)
            if va is not None and vb is not None and r:
                drop = abs(va - vb)
                op["v_drop"] = _round_v(drop)
                op["i_ma"] = _round_v(drop / r * 1000.0)
                op["p_mw"] = _round_v(drop * drop / r * 1000.0)
            ops.append(op)
        elif comp.type == "Capacitor" and len(ns) == 2:
            va, vb = netv.get(ns[0]), netv.get(ns[1])
            if va is None or vb is None:
                continue
            ops.append({"refdes": refdes, "type": "C", "value": comp.value,
                        "nets": ns, "v": [_round_v(va), _round_v(vb)],
                        "v_dc": _round_v(va - vb)})   # DC'de açık devre: varsayımlarda bir kez yazılı
        elif comp.type == "Inductor" and len(ns) == 2:
            va, vb = netv.get(ns[0]), netv.get(ns[1])
            known = va if va is not None else vb
            if known is None:
                continue
            ops.append({"refdes": refdes, "type": "L", "value": comp.value,
                        "nets": ns, "v": [_round_v(known)] * 2,
                        "note": "DC'de ~kısa devre — iki uç aynı gerilimde"})
        elif refdes in dmap:
            d = dmap[refdes]
            ops.append({"refdes": refdes, "type": d["kind"],
                        "value": comp.value, "nets": [d["anode"], d["cathode"]],
                        "v": [d["v_anode"], d["v_cathode"]],
                        "state": d["state"], "vf": d["vf"],
                        "i_ma": d["current_ma"], "note": d.get("note")})
    return ops


# ------------------------------------------------- IC ölçüm beklentileri
def _pull_map(board: Board) -> dict[str, dict]:
    """Sinyal neti → pull-up/down bilgisi (topoloji analizinden)."""
    topo = board.analysis.get("topology") or {}
    pulls: dict[str, dict] = {}
    for it in topo.get("items", []):
        if it["kind"] not in ("pull-up", "pull-down"):
            continue
        comp = board.component(it["refdes"])
        if not comp:
            continue
        sig = rail = None
        for p in comp.pins:
            if not p.net:
                continue
            net = board.net(p.net)
            if net and net.net_class == "power":
                rail = p.net
            elif net and net.net_class == "ground":
                if it["kind"] == "pull-down":
                    rail = p.net
            else:
                sig = p.net
        if not sig:
            continue
        if it["kind"] == "pull-up" and rail:
            v = voltage_of(board, rail)
            pulls[sig] = {"kind": "pull-up", "rail": rail,
                          "level_v": v, "via": it["refdes"]}
        elif it["kind"] == "pull-down":
            pulls[sig] = {"kind": "pull-down", "rail": rail or "GND",
                          "level_v": 0.0, "via": it["refdes"]}
    return pulls


def _crystal_nets(board: Board) -> dict[str, str]:
    """Kristal pinlerinin bağlı olduğu netler → frekans metni."""
    out: dict[str, str] = {}
    for comp in board.components.values():
        if comp.type != "Crystal":
            continue
        m = _HZ.search(comp.value or comp.part_number or "")
        freq = m.group(0) if m else "?"
        for p in comp.pins:
            if p.net:
                net = board.net(p.net)
                if not net or net.net_class not in ("ground", "power"):
                    out[p.net] = freq
    return out


_MAX_PIN_EXPECT = 250   # FPGA kartlarında JSON şişmesin


def _ic_expectations(board: Board, netv: dict[str, float],
                     v_source: dict[str, str], diodes: list[dict]) -> list[dict]:
    """Her IC için kart açıkken pinlerinde beklenen DC ölçümler."""
    pulls = _pull_map(board)
    xtals = _crystal_nets(board)
    pt = board.analysis.get("power_tree") or {}
    regs = {r["refdes"]: r for r in pt.get("regulators", [])}

    out: list[dict] = []
    for refdes in sorted(board.components):
        comp = board.components[refdes]
        if not is_ic(comp):
            continue
        supplies: dict[str, list[str]] = {}
        power_outs: dict[str, list[str]] = {}
        ground_pins = 0
        expects: list[dict] = []
        other_signals = 0
        for p in comp.pins:
            if not p.net:
                continue
            net = board.net(p.net)
            cls = net.net_class if net else None
            label = str(p.pin) + (f"/{p.name}" if p.name else "")
            tip = (p.pintype or "").lower()
            if cls == "ground":
                ground_pins += 1
            elif cls == "power" and tip == "power_out":
                # entegrenin ÜRETTİĞİ ray (regülatör çıkışı, dahili LDO) —
                # besleme değil
                power_outs.setdefault(p.net, []).append(label)
            elif cls == "power" and not (tip == "input" and not name_looks_like_rail(p.name or "")
                                         and p.net in netv):
                supplies.setdefault(p.net, []).append(label)
            elif p.net in netv:
                expects.append({"pin": p.pin, "name": p.name, "net": p.net,
                                "voltage": _round_v(netv[p.net]),
                                "expect": f"≈ {_round_v(netv[p.net]):g} V",
                                "source": v_source.get(p.net, "düğüm-analizi")})
            elif p.net in pulls:
                pl = pulls[p.net]
                if pl["kind"] == "pull-up" and pl["level_v"] is not None:
                    expects.append({"pin": p.pin, "name": p.name, "net": p.net,
                                    "voltage": _round_v(pl["level_v"]),
                                    "expect": (f"boşta HIGH ≈ {pl['level_v']:g} V "
                                               f"({pl['via']} pull-up → {pl['rail']})"),
                                    "source": "pull-up"})
                elif pl["kind"] == "pull-down":
                    expects.append({"pin": p.pin, "name": p.name, "net": p.net,
                                    "voltage": 0.0,
                                    "expect": (f"boşta LOW ≈ 0 V "
                                               f"({pl['via']} pull-down)"),
                                    "source": "pull-down"})
            elif p.net in xtals:
                expects.append({"pin": p.pin, "name": p.name, "net": p.net,
                                "voltage": None,
                                "expect": (f"osilasyon ({xtals[p.net]}) — DC "
                                           "multimetre ~VDD/2 civarı gösterir, "
                                           "osiloskopla ölçün"),
                                "source": "kristal"})
            else:
                other_signals += 1

        supply_list = []
        for netn, pins in sorted(supplies.items()):
            v = voltage_of(board, netn)
            if v is None and netn in netv:
                v = netv[netn]
            supply_list.append({"net": netn,
                                "voltage": _round_v(v) if v is not None else None,
                                "pins": pins[:20],
                                "pin_count": len(pins)})

        def _v(n):
            v = voltage_of(board, n)
            return _round_v(v) if v is not None else None

        # regülatörse çıkış beklentisi (power_tree'den — en güvenilir bilgi)
        regulator = None
        reg_outs = set(regs[refdes].get("outputs") or []) if refdes in regs else set()
        # regülatör çıkışı zaten "regulator" alanında: tekrar yazılmaz
        outs_list = [{"net": n, "voltage": _v(n), "pins": pins[:20]}
                     for n, pins in sorted(power_outs.items()) if n not in reg_outs]
        if refdes in regs:
            r = regs[refdes]
            outs = [{"net": o, "voltage": _v(o)} for o in r.get("outputs", [])]
            regulator = {"inputs": r.get("inputs", []), "outputs": outs,
                         "method": r.get("method")}

        # lojik salınım: en yüksek pozitif besleme rayı referans alınır
        vdds = [s["voltage"] for s in supply_list
                if s["voltage"] is not None and s["voltage"] > 0]
        logic = None
        if vdds:
            vdd = max(vdds)
            rail = next(s["net"] for s in supply_list if s["voltage"] == vdd)
            logic = {"low": 0.0, "high": vdd, "rail": rail}

        truncated = len(expects) > _MAX_PIN_EXPECT
        out.append({
            "refdes": refdes,
            "part_number": comp.manufacturer_pn or comp.part_number,
            "supplies": supply_list,
            **({"power_outputs": outs_list} if outs_list else {}),
            "ground_pin_count": ground_pins,
            "regulator": regulator,
            "pin_expectations": expects[:_MAX_PIN_EXPECT],
            "pin_expectations_truncated": truncated,
            "other_signal_pins": other_signals,
            "logic_swing": logic,
        })
    return out


# ---------------------------------------------------------------- ana giriş
def run_simulation(board: Board) -> dict:
    """Analitik hesapları çalıştırır; ``board.analysis['simulation']``e yazar."""
    dc = solve_dc(board)

    # transistöre bağlı düğümler doğrusal çözümde yanıltıcı olur → raporlanmaz
    # (diyot/LED artık eşlik modeliyle ÇÖZÜLÜR, dışlanmaz)
    nonlinear_nets: set[str] = set()
    for comp in board.components.values():
        if comp.type == "Transistor":
            for p in comp.pins:
                if p.net:
                    nonlinear_nets.add(p.net)

    diode_nets: set[str] = dc.get("diode_nets", set())
    # entegre çıkışının / G/Ç pininin sürdüğü düğümler: statik çözüm IC
    # pinini yüksek empedans sayar, bu düğümlerin "0 V"u ölçüm değil
    # modelin artığıdır → bilinmiyor (gerekçesiyle) raporlanır
    unknown = _surulen_dugumler(board, dc)
    pt = board.analysis.get("power_tree") or {}
    bolucu = _bolucu_raylari(pt)
    dc_nodes = []
    v_source: dict[str, str] = {}
    for n, v in sorted(dc["solved"].items()):
        if n in nonlinear_nets or n in unknown:
            continue
        method = ("bölücü" if n in bolucu else
                  "diyot-modeli" if n in diode_nets else "düğüm-analizi")
        v_source[n] = method
        dc_nodes.append({"net": n, "voltage": _round_v(v), "method": method})

    # tam gerilim haritası (sabitler + çözülenler) — sorgular için tek kaynak
    net_voltages = []
    netv: dict[str, float] = {}
    ray_kaynak = {r["net"]: r.get("voltage_source") for r in pt.get("rails") or []
                  if isinstance(r, dict)}
    for n, v in sorted(dc["fixed"].items()):
        netcls = board.net(n).net_class if board.net(n) else None
        if netcls == "ground":
            src = "toprak"
        else:
            # gerilimin GERÇEK kaynağı: ad / regülatör geri beslemesi / diyot
            # düşümü / dahili regülatör (güç ağacından); ad ise "ray-adı"
            rk = ray_kaynak.get(n)
            src = "ray-adı" if rk in (None, "net-adı") else rk
        v_source[n] = src
        netv[n] = v
        net_voltages.append({"net": n, "voltage": _round_v(v), "source": src})
    for node in dc_nodes:
        netv[node["net"]] = node["voltage"]
        net_voltages.append({"net": node["net"], "voltage": node["voltage"],
                             "source": node["method"]})

    diodes = dc.get("diodes", [])
    # kesimdeki diyot bir IC pinine giden zincirdeyse durum entegreye bağlıdır
    # (ör. open-drain STAT pinli şarj LED'i) — nota yaz, "sönük" hükmü verme
    ic_nets: dict[str, str] = {}
    for comp in board.components.values():
        if is_ic(comp):
            for p in comp.pins:
                if p.net:
                    ic_nets.setdefault(p.net, comp.refdes)
    r_adj: dict[str, list[str]] = {}
    for a, b, _r, _ref in _resistor_edges(board):
        r_adj.setdefault(a, []).append(b)
        r_adj.setdefault(b, []).append(a)

    def _chain_ic(start: str) -> str | None:
        """Diyot ucundan seri dirençler üzerinden (≤3 sıçrama) IC pini ara."""
        seen, frontier = {start}, [start]
        for _ in range(3):
            nxt: list[str] = []
            for n in frontier:
                net = board.net(n)
                if net and net.net_class in ("power", "ground"):
                    continue
                if n in ic_nets:
                    return ic_nets[n]
                for m in r_adj.get(n, []):
                    if m not in seen:
                        seen.add(m)
                        nxt.append(m)
            frontier = nxt
        return None

    for d in diodes:
        if d["state"] != "kesimde" or d.get("note"):
            continue
        for n in (d["anode"], d["cathode"]):
            net = board.net(n)
            if net and net.net_class in ("power", "ground"):
                continue
            drv = _chain_ic(n)
            if drv:
                d["note"] = (f"hattı {drv} sürüyor — statik çözümde IC pini "
                             "yüksek empedans sayıldı; entegre hattı "
                             "sürdüğünde durum değişir (open-drain ise LOW "
                             "çekince yanar)")
                break
    diode_states = [{k: d.get(k) for k in ("refdes", "kind", "anode",
                                           "cathode", "vf", "state",
                                           "current_ma", "v_anode",
                                           "v_cathode", "oriented_by", "note")}
                    for d in diodes]

    component_op = _component_ops(board, netv, diodes)
    ic_expectations = _ic_expectations(board, netv, v_source, diodes)

    # LED akım kestirimi: ray — R — LED — GND zinciri (Vf≈2.0 V)
    led_currents = []
    topo = board.analysis.get("topology") or {}
    roles = {it["refdes"]: it for it in topo.get("items", [])}
    for refdes, it in roles.items():
        if it["kind"] != "led-direnci":
            continue
        comp = board.component(refdes)
        if not comp:
            continue
        r = parse_r(comp.value)
        ns = [p.net for p in comp.pins if p.net]
        rail_v = None
        for n in set(ns):
            net = board.net(n)
            if net and net.net_class == "power":
                rail_v = voltage_of(board, n)
        # diğer uç bir düğümse çözülen gerilimi kullan
        if rail_v is None:
            for n in set(ns):
                if n in dc["solved"]:
                    rail_v = dc["solved"][n]
        if r and rail_v and rail_v > 2.0:
            i_ma = (rail_v - 2.0) / r * 1000.0
            led_currents.append({
                "resistor": refdes, "current_ma": _round_v(i_ma),
                "note": f"({rail_v:g}V − 2.0V Vf) / {comp.value} varsayımıyla",
            })

    # pull-up batma akımı: hat LOW çekildiğinde I = Vray / R (en kötü durum)
    pullup_currents = []
    for refdes, it in roles.items():
        if it["kind"] not in ("pull-up", "pull-down"):
            continue
        comp = board.component(refdes)
        r = parse_r(comp.value) if comp else None
        if not comp or not r:
            continue
        rail_v = None
        sig = None
        for p in comp.pins:
            if not p.net:
                continue
            net = board.net(p.net)
            if net and net.net_class == "power":
                rail_v = voltage_of(board, p.net)
            elif net and net.net_class != "ground":
                sig = p.net
        if rail_v and sig:
            pullup_currents.append({
                "resistor": refdes, "net": sig,
                "current_ma": _round_v(rail_v / r * 1000.0),
                "note": f"hat LOW iken {rail_v:g}V / {comp.value}",
            })

    result = {
        "method": ("analitik — saf Python düğüm analizi + diyot eşlik modeli "
                   "(ngspice gerekmez)"),
        "dc_nodes": dc_nodes,
        "net_voltages": net_voltages,
        # sürülen / girişe bağlı düğümler: gerilim YOK (null), gerekçesiyle
        "unknown_nets": [{"net": n, "neden": unknown[n]} for n in sorted(unknown)
                         if n not in nonlinear_nets],
        "rail_count": len(dc["fixed"]),
        "resistor_edges": dc["edges"],
        "diode_states": diode_states,
        "component_op": component_op,
        "ic_expectations": ic_expectations,
        "led_currents": led_currents,
        "pullup_currents": pullup_currents,
        "assumptions": ASSUMPTIONS,
    }
    board.analysis["simulation"] = result
    return result
