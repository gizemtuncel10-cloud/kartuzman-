"""Topoloji tanıma (devre kalıpları) — devre analizi Faz 2.

Graf üzerinde yerel kalıp eşleme; tamamen deterministik, kural tabanlı.
Her pasife bir ``role`` atanır ("R12: SDA pull-up, 4.7k → 3V3"). Kalıba
uymayan komponent boş bırakılır — tahmin yazılmaz.

Talep sırası (bir komponent tek rol alır, ilk eşleşen kazanır):
kristal+yük C → decoupling C → gerilim bölücü → LED zinciri → RC filtre →
pull-up/pull-down → seri sonlandırma → bleeder → seviye çevirici (Q) →
kalan sinyal-toprak C'leri (genel filtre/bypass).
"""
from __future__ import annotations

import functools
import math
import re

from .circuits import annotate_net_classes
from .classify import is_ic, is_zener, refdes_prefix
from .model import Board, Component
from .power import parse_voltage

# ---------------------------------------------------------------- değerler
_R_COMPACT = re.compile(r"^(\d+)([RKM])(\d+)$")          # 4K7, 0R1
_R_PLAIN = re.compile(r"^(\d+(?:\.\d+)?)([RKM]?)$")      # 4.7K, 33R, 100
_C_COMPACT = re.compile(r"^(\d+)([PNU])(\d+)F?$")        # 4N7, 2U2
_C_PLAIN = re.compile(r"^(\d+(?:\.\d+)?)(P|N|U|M)?F?$")  # 100N, 10UF, 22PF
# zener gerilimi değer/açıklamada: "15V", "4.7 V", "3V3"
_ZENER_V = re.compile(r"(?<![\d.])(\d+(?:[.,]\d+)?)\s*V(?![A-Z0-9])|(?<![\d.])(\d+)V(\d+)",
                      re.I)
_HZ = re.compile(r"(\d+(?:\.\d+)?)\s*(K|M|G)?HZ", re.I)

# transistör uç adları (pin adından): kontrol / ortak / yük
_UC_ADI = {"G": "g", "GATE": "g", "B": "g", "BASE": "g",
           "S": "s", "SOURCE": "s", "E": "s", "EMITTER": "s",
           "D": "d", "DRAIN": "d", "C": "d", "COLLECTOR": "d"}
# entegre pin adına göre kondansatör görevi (pin adı veri sayfasındaki addır)
_C_PIN_GOREV = (
    (re.compile(r"^(BST|BOOT|CBOOT|BOOST|CB|BTST)(_?[A-Z0-9]*)$"), "bootstrap",
     "bootstrap kondansatörü"),
    (re.compile(r"^(CT|CDLY|CD|TIMER|DELAY|DLY|TD)$"), "zamanlama",
     "zamanlama kondansatörü"),
    (re.compile(r"^(SS|TR|SS_?TR|SOFTSTART|SS/TR)$"), "soft-start",
     "soft-start kondansatörü"),
    (re.compile(r"^(COMP|VC|ITH)$"), "kompanzasyon",
     "kompanzasyon kondansatörü (regülasyon döngüsü)"),
    (re.compile(r"^(NR|BYP|BYPASS|REFCAP|VCAP|NR/SS|NR_SS)$"), "ref-filtre",
     "referans/gürültü filtresi kondansatörü"),
)
_CP_PIN = re.compile(r"^(CP[12HLNP]?|C[12]?[+-]|CPH|CPL|FLY[12+-]?|C1P|C1N)$")
_TVS_PN = re.compile(r"TVS|ESD|SMBJ|SMAJ|SMCJ|P6KE|1\.5KE|PESD|TPD\d|USBLC|SP0\d|"
                     r"PRTR|ESDA|CDSOT|SMF\d|SD\d{2}", re.I)
_SONT_MAX = 0.1          # Ω — bu değere kadar direnç akım ölçme şöntü sayılır


@functools.lru_cache(maxsize=4096)
def _pin_adi_norm(ad) -> str:
    return re.sub(r"\s+", "", str(ad or "")).upper().lstrip("/~!")

_R_MULT = {"": 1.0, "R": 1.0, "K": 1e3, "M": 1e6}
_C_MULT = {"P": 1e-12, "N": 1e-9, "U": 1e-6, "M": 1e-3, None: 1.0, "": 1.0}


def _parse_r_token(t: str) -> float | None:
    m = _R_COMPACT.match(t)
    if m:
        return (float(m.group(1)) + float("0." + m.group(3))) * _R_MULT[m.group(2)]
    m = _R_PLAIN.match(t)
    if m:
        return float(m.group(1)) * _R_MULT[m.group(2)]
    return None


def _norm_r(s: str) -> str:
    return (s.strip().upper().replace(",", ".").replace(" ", "")
            .replace("Ω", "R").replace("OHMS", "R").replace("OHM", "R"))


# miliohm: KÜÇÜK "m" (SI öneki) — '1m', '1mR', '1 mΩ', '10mOhm', '2m5'.
# Büyük "M" megaohm'dur ('1M'); büyük harfe çevirmeden ÖNCE ayırt edilmeli,
# yoksa 1 mΩ şönt 1 MΩ okunur (devre çözümünde açık devre gibi davranır).
_R_MILI = re.compile(r"^(\d+(?:[.,]\d+)?)\s*m(?i:R|Ω|ohms?)?$|^(\d+)m(\d+)$")


def _mili_ohm(seg: str) -> float | None:
    m = _R_MILI.match(seg.strip())
    if not m:
        return None
    if m.group(1) is not None:
        return float(m.group(1).replace(",", ".")) * 1e-3
    return float(f"{m.group(2)}.{m.group(3)}") * 1e-3


def parse_r(value: str | None) -> float | None:
    """Direnç değeri → ohm. '4.7k', '4k7', '33R', '0R', '1M', '100', '1m' (mΩ).

    Gerçek kartlarda değer kılıf/tolerans ekiyle gelir: '1.5K/0402',
    '270OHM/0402', '100K/5%' — ayraçla bölünen parçalar da denenir.
    Yanlış pozitif önlemi: parçada birim harfi (R/K/M/OHM/Ω) aranır,
    böylece '0402' kılıf kodu direnç değeri sanılmaz.
    """
    if not value:
        return None
    v = _mili_ohm(value)
    if v is not None:
        return v
    v = _parse_r_token(_norm_r(value))
    if v is not None:
        return v
    # virgül ondalık ayracı olabilir ('1,5K') — bölme karakteri sayılmaz
    for seg in re.split(r"[/\s;]+", value.strip()):
        seg = seg.strip(",.")
        v = _mili_ohm(seg)
        if v is not None:
            return v
        if not re.search(r"[RKM]|OHM|Ω", seg, re.I):
            continue
        v = _parse_r_token(_norm_r(seg))
        if v is not None:
            return v
    return None


def _parse_c_token(t: str) -> float | None:
    m = _C_COMPACT.match(t)
    if m:
        return (float(m.group(1)) + float("0." + m.group(3))) * _C_MULT[m.group(2)]
    m = _C_PLAIN.match(t)
    if m:
        return float(m.group(1)) * _C_MULT[m.group(2) or ""]
    return None


def _norm_c(s: str) -> str:
    # µ'yu upper()'dan ÖNCE değiştir: 'µ'.upper() Yunan büyük Mu olur
    return (s.strip().replace("µ", "u").replace("μ", "u")
            .upper().replace(",", ".").replace(" ", "").replace("MICRO", "U"))


def parse_c(value: str | None) -> float | None:
    """Kondansatör değeri → farad. '100nF', '4u7', '22pF', '10uF'.

    '100nF/0402', '22uF/16V/0805' gibi kılıf/gerilim ekli yazımlar da
    çözülür — parçada birim harfi (p/n/u/F) şartıyla ('0402' ya da '16V'
    kapasite sanılmaz).
    """
    if not value:
        return None
    v = _parse_c_token(_norm_c(value))
    if v is not None:
        return v
    for seg in re.split(r"[/\s;]+", value.strip()):
        seg = seg.strip(",.")
        if not re.search(r"[PNUF]|µ|μ", seg, re.I):
            continue
        v = _parse_c_token(_norm_c(seg))
        if v is not None:
            return v
    return None


def _fmt_r(ohms: float | None, raw: str | None) -> str:
    if ohms is None:
        return raw or "?"
    if ohms >= 1e6:
        return f"{ohms/1e6:g}M"
    if ohms >= 1e3:
        return f"{ohms/1e3:g}k"
    return f"{ohms:g}Ω"


def _fmt_freq(hz: float) -> str:
    if hz >= 1e6:
        return f"{hz/1e6:.3g} MHz"
    if hz >= 1e3:
        return f"{hz/1e3:.3g} kHz"
    return f"{hz:.3g} Hz"


# Topolojinin GENEL tahminleri. Daha spesifik bir bağlam (op-amp geri
# beslemesi, transistör kollektör yükü) çözüldüğünde bu roller güncellenir;
# decoupling / kristal yükü / LED direnci gibi KESİN roller korunur.
GENERIC_ROLE_PREFIXES = ("gerilim bölücü", "geri besleme bölücüsü", "bleeder",
                         "filtre/bypass", "genel filtre")
_GENERIC_INFIX = (" pull-up → ", " pull-down → ")


def is_generic_role(role: str | None) -> bool:
    """Rol, daha spesifik bir analizle değiştirilebilecek genel bir tahmin mi?"""
    if not role:
        return True
    return (role.startswith(GENERIC_ROLE_PREFIXES)
            or any(x in role for x in _GENERIC_INFIX))


# ---------------------------------------------------------------- analiz
def annotate_roles(board: Board) -> dict:
    """Kalıpları tanır, ``comp.role`` doldurur, özet sözlüğü döndürür ve
    ``board.analysis['topology']``e yazar."""
    annotate_net_classes(board)
    power = {n for n, net in board.nets.items() if net.net_class == "power"}
    ground = {n for n, net in board.nets.items() if net.net_class == "ground"}

    # net -> [(refdes, pin)] zaten Net.connections'ta var
    def comps_on(net_name: str) -> list[str]:
        net = board.net(net_name)
        return sorted({r for r, _p in net.connections}) if net else []

    def nets_of(comp: Component) -> list[str]:
        seen: list[str] = []
        for p in comp.pins:
            if p.net and p.net not in seen:
                seen.append(p.net)
        return seen

    def other_net(comp: Component, net: str) -> str | None:
        ns = [n for n in nets_of(comp) if n != net]
        return ns[0] if len(ns) == 1 else None

    roles: dict[str, tuple[str, str]] = {}   # refdes -> (kind, açıklama)

    def claim(refdes: str, kind: str, text: str) -> None:
        roles.setdefault(refdes, (kind, text))

    resistors = [c for c in board.components.values()
                 if c.type == "Resistor" and len(nets_of(c)) == 2]
    caps = [c for c in board.components.values()
            if c.type == "Capacitor" and nets_of(c)]
    # sinyal↔sinyal iki uçlu R'ler (bölücü/filtre/sonlandırma adayları)
    sig_r = [c for c in resistors
             if all(n not in power and n not in ground for n in nets_of(c))]

    # ---- 1) kristal + yük kondansatörleri
    for comp in board.components.values():
        if comp.type != "Crystal":
            continue
        xnets = [n for n in nets_of(comp) if n not in ground]
        m = _HZ.search(comp.value or comp.part_number or "")
        freq = f" {m.group(0)}" if m else ""
        osc_ics = sorted({r for n in xnets for r in comps_on(n)
                          if r != comp.refdes and is_ic(board.component(r))})
        ic_txt = f" — {', '.join(osc_ics)} osilatörü" if osc_ics else ""
        claim(comp.refdes, "kristal", f"kristal{freq}{ic_txt}")
        for n in xnets:
            for r in comps_on(n):
                c2 = board.component(r)
                if c2 and c2.type == "Capacitor" and \
                        any(cn in ground for cn in nets_of(c2)):
                    claim(r, "kristal-yük",
                          f"kristal yük kondansatörü ({comp.refdes}, {n})")

    # ---- 1b) güç katı ve entegre pinine bağlı özel kalıplar (genel
    #          kalıplardan ÖNCE: şönt bölücü, gate direnci sonlandırma,
    #          bootstrap/charge pump kondansatörü filtre sanılmasın)
    pins_on: dict[str, list] = {}
    for comp in board.components.values():
        for p in comp.pins:
            if p.net:
                pins_on.setdefault(p.net, []).append((comp, p))

    _ic_pin_onbellek: dict[str, list] = {}

    def ic_pinleri(net_name: str) -> list:
        hit = _ic_pin_onbellek.get(net_name)
        if hit is None:
            hit = [(c, p) for c, p in pins_on.get(net_name, []) if is_ic(c)]
            _ic_pin_onbellek[net_name] = hit
        return hit

    def pin_adi(p) -> str:
        return _pin_adi_norm(p.name)

    def iki_uclu(c) -> tuple | None:
        ns = nets_of(c)
        return tuple(ns) if len(ns) == 2 else None

    cift_indeks: dict[tuple, list] = {}
    for c in board.components.values():
        ns = nets_of(c)
        if len(ns) == 2:
            cift_indeks.setdefault((c.type, frozenset(ns)), []).append(c)

    def arasinda(a: str, b: str, tip: str) -> list:
        return list(cift_indeks.get((tip, frozenset((a, b))), []))

    def surucu_pini(net_name: str) -> str:
        ics = ic_pinleri(net_name)
        return ", ".join(f"{c.refdes} {p.name or p.pin}" for c, p in ics)

    # şönt: çok küçük değerli direnç (0 Ω köprüler hariç)
    for r in resistors:
        rv = parse_r(r.value)
        if rv is None or not 0 < rv <= _SONT_MAX:
            continue
        a, b = nets_of(r)
        if a in ground:
            a, b = b, a
        olcen = sorted({f"{c.refdes} {p.name}" for n in (a, b) for c, p in ic_pinleri(n)
                        if re.search(r"^(SP|SN|CS|ISEN|ISNS|SENSE|IS|ISP|ISN|SNS|CSP|CSN)",
                                     pin_adi(p))})
        claim(r.refdes, "şönt",
              f"akım ölçme (şönt) direnci ({_fmt_r(rv, r.value)}) — {a} → {b}"
              + (f"; ölçen: {', '.join(olcen)}" if olcen else ""))

    # transistör uçları (pin adından)
    uclar: dict[str, dict] = {}
    for q in board.components.values():
        if q.type != "Transistor":
            continue
        u = {}
        for p in q.pins:
            k = _UC_ADI.get(re.sub(r"[_\-]?\d+$", "", pin_adi(p)))
            if k and p.net and k not in u:
                u[k] = p.net
        if len(u) == 3:
            uclar[q.refdes] = u
    for ust_ref, u in sorted(uclar.items()):
        for alt_ref, v in sorted(uclar.items()):
            faz = u["s"]
            if ust_ref == alt_ref or v["d"] != faz or faz in power or faz in ground:
                continue
            claim(ust_ref, "yarım-köprü",
                  f"yarım köprü high-side anahtarı — faz {faz}, besleme {u['d']} ({alt_ref} ile)")
            claim(alt_ref, "yarım-köprü",
                  f"yarım köprü low-side anahtarı — faz {faz}, kaynak {v['s']} ({ust_ref} ile)")
    for q_ref, u in sorted(uclar.items()):
        q = board.component(q_ref)
        fet = any(pin_adi(p) in ("G", "GATE") for p in q.pins)
        kont = "gate" if fet else "base"
        for r in arasinda(u["g"], u["s"], "Resistor"):
            claim(r.refdes, "gs-direnci",
                  f"{q_ref} {kont}–{'source' if fet else 'emiter'} direnci "
                  f"({_fmt_r(parse_r(r.value), r.value)}) — kapalıyken {kont} ucunu boşaltır")
        for r in (board.component(x) for x in comps_on(u["g"])):
            if r is None or r.type != "Resistor" or len(nets_of(r)) != 2:
                continue
            ns = nets_of(r)
            diger = ns[0] if ns[1] == u["g"] else ns[1]
            if diger in (u["s"], u["d"]) or diger in power or diger in ground:
                continue
            sp = surucu_pini(diger)
            claim(r.refdes, "gate-direnci",
                  f"{q_ref} {kont} direnci ({_fmt_r(parse_r(r.value), r.value)}) — "
                  f"{diger} → {u['g']}" + (f"; sürücü: {sp}" if sp else ""))
            for d in arasinda(u["g"], diger, "Diode"):
                claim(d.refdes, "kapatma-diyotu",
                      f"{q_ref} hızlı kapatma diyotu — {kont} direnci {r.refdes}'e ters paralel")

    # entegre pinine bağlı kondansatörler: bootstrap, charge pump, zamanlama…
    for c in caps:
        ns = iki_uclu(c)
        if not ns:
            continue
        pinler = [(n, ic, p) for n in ns for ic, p in ic_pinleri(n)]
        cp = [(n, ic, p) for n, ic, p in pinler if _CP_PIN.match(pin_adi(p))]
        if len(cp) == 2 and cp[0][1] is cp[1][1] and cp[0][0] != cp[1][0]:
            claim(c.refdes, "charge-pump",
                  f"charge pump (flying) kondansatörü — {cp[0][1].refdes} "
                  f"{cp[0][2].name}–{cp[1][2].name}" + (f" ({c.value})" if c.value else ""))
            continue
        for n, ic, p in pinler:
            for kalip, tur, metin in _C_PIN_GOREV:
                if not kalip.match(pin_adi(p)):
                    continue
                diger = ns[0] if ns[1] == n else ns[1]
                if tur != "bootstrap" and diger not in ground:
                    continue
                claim(c.refdes, tur,
                      f"{metin} — {ic.refdes} {p.name} ↔ {diger}"
                      + (f" ({c.value})" if c.value else ""))
                break

    # ---- 2) decoupling: C güç↔toprak
    for c in caps:
        ns = nets_of(c)
        rails = [n for n in ns if n in power]
        if rails and any(n in ground for n in ns):
            claim(c.refdes, "decoupling",
                  f"decoupling/bypass kondansatörü — {', '.join(rails)}"
                  + (f" ({c.value})" if c.value else ""))

    # ---- 3) gerilim bölücü: top → R1 → mid → R2 → GND, mid bir pine gidiyor
    # Orta düğüm adında gerilim geçebilir ("1.5VREF") ve net sınıfı "power"
    # olur; üzerinde yalnız R/C ve entegre girişleri varsa (regülatör,
    # konnektör, bobin, diyot yoksa) bu bir bölücü çıkışıdır, ray değil.
    def serbest_ray(net_name: str, net) -> bool:
        if net_name not in power or net.node_count > 5:
            return False
        for c, p in pins_on.get(net_name, []):
            if c.type in ("Resistor", "Capacitor"):
                continue
            if is_ic(c) and c.type != "Regulator" and \
                    (p.pintype or "") not in ("power_out", "output"):
                continue
            return False
        return True

    r_by_net: dict[str, list] = {}
    for c in resistors:
        for n in nets_of(c):
            r_by_net.setdefault(n, []).append(c)
    for net_name, net in board.nets.items():
        if net.node_count > 4 and not serbest_ray(net_name, net):
            continue
        if net.net_class != "signal" and not serbest_ray(net_name, net):
            continue
        rs = [c for c in r_by_net.get(net_name, ()) if c.refdes not in roles]
        for r_top in rs:
            top = other_net(r_top, net_name)
            if top is None or top in ground:
                continue
            for r_bot in rs:
                if r_bot.refdes == r_top.refdes:
                    continue
                bot = other_net(r_bot, net_name)
                if bot is None or bot not in ground:
                    continue
                v1, v2 = parse_r(r_top.value), parse_r(r_bot.value)
                ratio = ""
                if v1 and v2:
                    ratio = f", oran={v2/(v1+v2):.3g}"
                    vt = parse_voltage(top) if top in power else None
                    if vt:
                        ratio += f" → ~{vt*v2/(v1+v2):.3g}V"
                # FB/ADJ pinine mi gidiyor?
                fb = any((p.name or "").upper() in ("FB", "ADJ", "FB1", "FB2")
                         for rr, pp in net.connections
                         for p in (board.component(rr).pins if board.component(rr) else [])
                         if str(p.pin) == str(pp)) or "FB" in net_name.upper()
                kind = "geri besleme bölücüsü" if fb else "gerilim bölücü"
                claim(r_top.refdes, "bölücü",
                      f"{kind} üst direnci ({_fmt_r(v1, r_top.value)}) — "
                      f"{top} → {net_name}{ratio}")
                claim(r_bot.refdes, "bölücü",
                      f"{kind} alt direnci ({_fmt_r(v2, r_bot.value)}) — "
                      f"{net_name} → {bot}{ratio}")

    # ---- 4) LED zinciri: LED + seri akım sınırlama direnci
    for comp in board.components.values():
        if comp.type != "LED" and not (comp.type == "Diode" and
                                       "LED" in (comp.value or "").upper()):
            continue
        ns = nets_of(comp)
        claim(comp.refdes, "led", "gösterge LED — " + ", ".join(ns))
        for n in ns:
            if n in power or n in ground:
                continue
            for r in comps_on(n):
                c2 = board.component(r)
                if c2 and c2.type == "Resistor" and c2.refdes not in roles:
                    claim(r, "led-direnci",
                          f"LED akım sınırlama direnci ({comp.refdes}"
                          + (f", {c2.value}" if c2.value else "") + ")")

    # ---- 4b) zener diyot: gerilim kenetleme / referans (ZD öneki ya da zener
    #          parça numarası/açıklaması)
    for comp in board.components.values():
        if comp.type != "Diode" or not is_zener(comp):
            continue
        ns = nets_of(comp)
        vz = _ZENER_V.search(" ".join(x for x in (comp.value, comp.description)
                                      if x))
        etiket = ""
        if vz:
            v = vz.group(1) or f"{vz.group(2)}.{vz.group(3)}"
            etiket = f" {v.replace(',', '.')} V"
        if any(n in ground for n in ns):
            hat = [n for n in ns if n not in ground]
            claim(comp.refdes, "zener",
                  f"zener diyot{etiket} — {', '.join(hat) or '?'} hattını "
                  "kenetler (aşırı gerilim koruması / referans)")
        else:
            claim(comp.refdes, "zener",
                  f"zener diyot{etiket} — {', '.join(ns)} arasında")

    # ---- 4c) diyot kalıpları, ferrit/bobin, röle, konnektör
    endüktif = [c for c in board.components.values()
                if c.type in ("Relay", "Inductor", "Transformer", "Motor") and iki_uclu(c)]
    for d in board.components.values():
        if d.type != "Diode" or d.refdes in roles:
            continue
        ns = iki_uclu(d)
        if not ns:
            continue
        a, b = ns
        yuk = next((k for k in endüktif if set(nets_of(k)) == {a, b}), None)
        if yuk is None:
            # röle bobini pinleri ikiden fazla olabilir: bobin uçları diyotun netleri
            yuk = next((k for k in board.components.values() if k.type == "Relay"
                        and {a, b} <= set(nets_of(k))), None)
        if yuk is not None:
            claim(d.refdes, "flyback",
                  f"flyback diyotu — {yuk.refdes} bobini ({a} ↔ {b}); "
                  "anahtar kapanınca bobin gerilimini kenetler")
            continue
        parca = " ".join(x for x in (d.value, d.part_number, d.manufacturer_pn,
                                     d.description) if x)
        if _TVS_PN.search(parca) and (a in ground or b in ground):
            hat = b if a in ground else a
            claim(d.refdes, "tvs", f"TVS/ESD koruma diyotu — {hat} hattını toprağa kenetler")
            continue
        # ters polarite (seri) koruma: bir ucu yalnız konnektöre, öbürü raya
        for giris, cikis in ((a, b), (b, a)):
            ondeki = [r for r in comps_on(giris) if r != d.refdes]
            if ondeki and all((board.component(r).type or "") in ("Connector", "Fuse",
                                                                  "Capacitor", "Diode")
                              for r in ondeki) and \
                    any(board.component(r).type == "Connector" for r in ondeki) and \
                    cikis in power and cikis not in ground:
                claim(d.refdes, "ters-polarite",
                      f"ters polarite koruma diyotu (seri) — {giris} → {cikis}; "
                      "ters bağlantıda akım geçirmez")
                break
        if d.refdes in roles:
            continue
        # buck serbest dönüş: toprak ↔ bobin + SW pinli düğüm
        if a in ground or b in ground:
            sw = b if a in ground else a
            if any((board.component(r).type in ("Inductor",)) for r in comps_on(sw)) and \
                    any(re.match(r"^(SW|LX|PH|SW\d)$", pin_adi(p)) for _c, p in ic_pinleri(sw)):
                claim(d.refdes, "serbest-donus",
                      f"freewheeling (catch) diyotu — anahtarlama düğümü {sw}")
    for l in board.components.values():
        if l.type not in ("FerriteBead", "Inductor") or l.refdes in roles:
            continue
        ns = iki_uclu(l)
        if not ns or any(n in ground for n in ns):
            continue
        a, b = ns
        sw = [(n, c, p) for n in ns for c, p in ic_pinleri(n)
              if re.match(r"^(SW|LX|PH|SW\d|L\d?)$", pin_adi(p))]
        if l.type == "Inductor" and sw:
            n, c, p = sw[0]
            diger = b if n == a else a
            claim(l.refdes, "güç-bobini",
                  f"anahtarlamalı regülatör bobini — {c.refdes} {p.name} ({n}) → {diger}")
        elif l.type == "FerriteBead":
            claim(l.refdes, "ferrit", f"ferrit filtre — {a} ↔ {b} (yüksek frekans gürültüsünü süzer)")
        else:
            claim(l.refdes, "seri-bobin", f"seri filtre bobini — {a} ↔ {b}")
    for k in board.components.values():
        if k.type != "Relay" or k.refdes in roles:
            continue
        ns = nets_of(k)
        surenler = sorted({q for n in ns for q, u in uclar.items()
                           if u["d"] == n and n not in power and n not in ground})
        claim(k.refdes, "röle", f"röle — bobin uçları {', '.join(ns)}"
              + (f"; {', '.join(surenler)} ile sürülür" if surenler else ""))
    for j in board.components.values():
        if j.type != "Connector" or j.refdes in roles:
            continue
        ns = nets_of(j)
        if not ns:
            continue
        g = [n for n in ns if n in power]
        t = [n for n in ns if n in ground]
        sg = [n for n in ns if n not in power and n not in ground]
        parcalar = []
        if g:
            parcalar.append("güç: " + ", ".join(g))
        if t:
            parcalar.append("toprak: " + ", ".join(t))
        if sg:
            parcalar.append(f"{len(sg)} sinyal: " + ", ".join(sg))
        tur = "güç girişi konnektörü" if g and not sg else \
            "sinyal konnektörü" if sg and not g else "konnektör"
        claim(j.refdes, "konnektör", f"{tur} — " + "; ".join(parcalar))

    # ---- 5) RC filtre / 6) seri sonlandırma: sinyal↔sinyal R
    for r in sig_r:
        if r.refdes in roles:
            continue
        a, b = nets_of(r)
        rv = parse_r(r.value)
        # uçlardan birinde toprağa giden (talep edilmemiş) C var mı? → RC filtre
        fc_cap = None
        for side in (b, a):
            for cr in comps_on(side):
                c2 = board.component(cr)
                if c2 and c2.type == "Capacitor" and c2.refdes not in roles and \
                        any(cn in ground for cn in nets_of(c2)):
                    fc_cap = (c2, side)
                    break
            if fc_cap:
                break
        if fc_cap:
            c2, side = fc_cap
            cv = parse_c(c2.value)
            fc = (f", fc≈{_fmt_freq(1/(2*math.pi*rv*cv))}"
                  if rv and cv else "")
            claim(r.refdes, "rc-filtre",
                  f"RC filtre seri direnci ({_fmt_r(rv, r.value)}) — "
                  f"{a} → {b}{fc}")
            claim(c2.refdes, "rc-filtre",
                  f"RC filtre kondansatörü ({c2.value or '?'}) — {side} → GND{fc}")
            continue
        if rv is not None and rv <= 100:
            claim(r.refdes, "seri-sonlandırma",
                  f"seri sonlandırma direnci ({_fmt_r(rv, r.value)}) — {a} ↔ {b}")

    # ---- 7) pull-up / pull-down
    for r in resistors:
        if r.refdes in roles:
            continue
        a, b = nets_of(r)
        rv = parse_r(r.value)
        for sig, rail in ((a, b), (b, a)):
            if sig not in power and sig not in ground and rail in power:
                claim(r.refdes, "pull-up",
                      f"{sig} pull-up → {rail} ({_fmt_r(rv, r.value)})")
            elif sig not in power and sig not in ground and rail in ground:
                claim(r.refdes, "pull-down",
                      f"{sig} pull-down → {rail} ({_fmt_r(rv, r.value)})")

    # ---- 8) bleeder: R doğrudan güç↔toprak
    for r in resistors:
        if r.refdes in roles:
            continue
        a, b = nets_of(r)
        if (a in power and b in ground) or (b in power and a in ground):
            rail = a if a in power else b
            claim(r.refdes, "bleeder",
                  f"bleeder/deşarj direnci — {rail} → GND ({_fmt_r(parse_r(r.value), r.value)})")

    # ---- 9) seviye çevirici: Q'nun iki neti FARKLI raylara pull-up'lı
    pullup_rail: dict[str, str] = {}
    for ref, (kind, _t) in roles.items():
        if kind != "pull-up":
            continue
        c = board.component(ref)
        ns = nets_of(c)
        sig = next((n for n in ns if n not in power), None)
        rail = next((n for n in ns if n in power), None)
        if sig and rail:
            pullup_rail[sig] = rail
    for comp in board.components.values():
        if comp.type != "Transistor" or comp.refdes in roles:
            continue
        rails = {pullup_rail[n] for n in nets_of(comp) if n in pullup_rail}
        if len(rails) >= 2:
            claim(comp.refdes, "seviye-çevirici",
                  "seviye çevirici (level shifter) — " + " ↔ ".join(sorted(rails)))

    # ---- 10) kalan sinyal↔toprak C'leri: genel filtre/bypass
    for c in caps:
        if c.refdes in roles:
            continue
        ns = nets_of(c)
        sig = [n for n in ns if n not in power and n not in ground]
        if sig and any(n in ground for n in ns):
            claim(c.refdes, "filtre-c",
                  f"filtre/bypass kondansatörü — {', '.join(sig)}"
                  + (f" ({c.value})" if c.value else ""))

    # ---- sonuç: komponentlere yaz + özet
    counts: dict[str, int] = {}
    items = []
    for refdes in sorted(roles):
        kind, text = roles[refdes]
        comp = board.component(refdes)
        if comp and not comp.role:
            comp.role = text
        counts[kind] = counts.get(kind, 0) + 1
        items.append({"refdes": refdes, "kind": kind, "role": text})

    result = {"counts": counts, "items": items}
    board.analysis["topology"] = result
    return result
