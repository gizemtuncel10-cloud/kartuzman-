"""Güç ağacı (power tree) analizi — devre analizi Faz 1.

Tamamen deterministik: net sınıfları + komponent tipleri + pin adları (varsa)
+ ad sezgileri. LLM kullanılmaz; her kenara hangi yöntemle karar verildiği
(``method``) yazılır, yön bulunamazsa uydurmak yerine "belirsiz" işaretlenir.

Çıktı ``board.analysis["power_tree"]`` sözlüğüne konur ve jsonbuild bunu
board JSON'una ``power_tree`` bölümü olarak yazar.
"""
from __future__ import annotations

import re

from .classify import is_ic, refdes_prefix
from . import railvolt
from .circuits import annotate_net_classes
from .model import Board

# ---------------------------------------------------------------- gerilim
# DİKKAT: sıralama önemlidir. "V" harfi ondalık ayracı olan biçim (3V3, -5V5)
# HER ZAMAN düz sonek biçiminden (-5V) ÖNCE denenmelidir; aksi halde "-5V5"
# adı "-5V" olarak okunup 0.5 V'luk sessiz hataya yol açar.
_V_NEG_INFIX = re.compile(r"-(\d+)V(\d+)(?![0-9])")   # -5V5 → -5.5, -1V8 → -1.8
_V_INFIX = re.compile(r"(\d+)V(\d+)(?![0-9])")        # 3V3, 1V8, 1V05
# "P" ondalık ayracı (TI ve birçok kurumun yazımı): +2P5V, -2P5V, VCC_3P3V, 1P8V.
# Sonda V zorunlu (ya da ad yalnız sayıdır): "GPIO1P2" gibi adlar gerilim sanılmaz.
# Bu biçim düz sonekten ÖNCE denenmeli: yoksa "+2P5V" → "5V" okunur.
_V_P_INFIX = re.compile(r"(?<![0-9.])(-?)(\d+)P(\d+)V(?![0-9])|^[+]?(-?)(\d+)P(\d+)$")
_V_SUFFIX = re.compile(r"(\d+(?:\.\d+)?)\s*V(?![A-Z0-9])")  # 3.3V, 5V, 12V
# referans rayları: 1.5VREF, 2V5REF, 1.25V_REF → değer referansın gerilimidir
_V_REF = re.compile(r"(\d+(?:\.\d+)?)\s*V_?REF(?![A-Z0-9])")
_V_PLUS = re.compile(r"\+(\d+(?:\.\d+)?)")            # +5, +12
# sonek biçimi negatif: "-12V"; ardından rakam gelmemeli (o zaman infix'tir)
_V_NEG = re.compile(r"-(\d+(?:\.\d+)?)\s*V(?![0-9])")  # -12V, -5.5V

# girişe işaret eden ray adları (kaynak tarafı)
_INPUT_NAME = re.compile(r"VIN|VBUS|VUSB|VBAT|VAC|VDC|VRAW|VSUPPLY|_IN$", re.I)

# pin adından regülatör giriş/çıkış tespiti
_PIN_IN = re.compile(r"^(V?IN\d*|VI|PVIN\d*|AVIN|VCC_?IN|INPUT)$", re.I)
_PIN_OUT = re.compile(r"^(V?OUT\d*|VO|PVOUT\d*|AVOUT|OUTPUT)$", re.I)

# ağaç metninde kenar türü etiketi (regülatör/diyot kenarında yöntem yazılır)
_KIND_ETIKET = {"filter": "filtre", "divider": "bölücü", "internal": "dahili regülatör"}

# ray-ray köprüsü sayılan pasifler (ferrit/bobin/0R)
_BRIDGE_PREFIX = {"FB", "L", "R"}


# ad içinde açıkça negatiflik bildiren belirteç (NEG12V, VNEG_5V, 5V0_MINUS)
# ve adın BAŞINDA rakamdan hemen önce gelen "N" (N12V, N5V0): kartlarda
# negatif rayın yaygın yazımı. Eskiden kapsam dışıydı ama o zaman işaret
# düşüp N12V +12 V okunuyordu — yanlış sayı, eksik sayıdan kötüdür.
_NEG_NAME = re.compile(r"(?:^|[_\-])(?:NEG|MINUS)|VNEG|VEE|^[/\\]?N(?=\d)")


def _is_negative_name(n: str) -> bool:
    return bool(_NEG_NAME.search(n))


def parse_voltage(net_name: str) -> float | None:
    """Net adından nominal gerilimi çıkar; bilinmiyorsa None (uydurma yok).

    Örnekler: ``3V3`` → 3.3, ``-5V5`` → -5.5, ``-12V`` → -12, ``+5V`` → 5,
    ``VBUS`` → 5. Adda açık gerilim varsa VBUS/VUSB varsayımından ÖNCE gelir
    (``VBUS_3V3`` → 3.3, 5 değil).
    """
    n = net_name.upper()
    # 1) "V" ondalık ayracı, negatif: -5V5, -1V8
    m = _V_NEG_INFIX.search(n)
    if m:
        return -float(f"{m.group(1)}.{m.group(2)}")
    # 2) "V" ondalık ayracı, pozitif: 3V3, 1V05
    m = _V_INFIX.search(n)
    if m:
        v = float(f"{m.group(1)}.{m.group(2)}")
        return -v if _is_negative_name(n) else v
    # 2b) "P" ondalık ayracı: +2P5V → 2.5, -2P5V → -2.5, 3P3V → 3.3
    m = _V_P_INFIX.search(n)
    if m:
        isaret, tam, ond = (m.group(1), m.group(2), m.group(3)) if m.group(2) else \
            (m.group(4), m.group(5), m.group(6))
        v = float(f"{tam}.{ond}")
        return -v if (isaret == "-" or _is_negative_name(n)) else v
    # 3) düz sonek: -12V / 3.3V / 5V
    m = _V_NEG.search(n)
    if m:
        return -float(m.group(1))
    m = _V_SUFFIX.search(n)
    if m:
        v = float(m.group(1))
        return -v if _is_negative_name(n) else v
    m = _V_REF.search(n)
    if m:
        return float(m.group(1))
    m = _V_PLUS.search(n)
    if m:
        return float(m.group(1))
    if "VBUS" in n or "VUSB" in n:
        return 5.0
    return None


def _pn_output_voltage(comp) -> float | None:
    """Parça numarasındaki çıkış gerilimi: AMS1117-3.3, LD1117-1V8, LM7805."""
    for s in (comp.part_number, comp.manufacturer_pn, comp.value):
        if not s:
            continue
        su = s.upper()
        # "V" ondalık ayracı önce denenir: LD1117-1V8, TPS7A33-12V5
        m = re.search(r"[-_](\d+)V(\d+)(?![0-9])", su)
        if m:
            return float(f"{m.group(1)}.{m.group(2)}")
        m = re.search(r"[-_](\d+(?:\.\d+)?)$", su)
        if m:
            v = float(m.group(1))
            # 1117 ailesi vb. LDO'larda iki haneli ek ondalıksızdır: -18 = 1.8 V,
            # -33 = 3.3 V (TLV1117-18, LD1117-33). 12/15 V gibi ekler yalnız bu
            # LDO ailelerinde ondalık sayılır.
            if (re.fullmatch(r"\d\d", m.group(1)) and v in (12, 15, 18, 25, 28, 30, 33)
                    and re.search(r"1117|LD\d|AP21|XC62|MIC52|SPX|LP29|LDL|NCP11", su)):
                return v / 10
            if 0.5 <= v <= 48:
                return v
        m = re.search(r"(?:^|[^0-9])78[LM]?(\d\d)(?![0-9])", su)  # LM7805 → 5V
        if m:
            return float(int(m.group(1)))
        m = re.search(r"(?:^|[^0-9])79[LM]?(\d\d)(?![0-9])", su)  # LM7905 → -5V
        if m:
            return -float(int(m.group(1)))
    return None


# ---------------------------------------------------------------- regülatör yönü
def _regulator_io(comp, power_nets: list[str], board: Board) -> dict:
    """Regülatörün giriş/çıkış rail’lerini belirle. Dönüş:
    {inputs, outputs, method} — yön bulunamazsa ikisi de boş, method 'belirsiz'."""
    # 1) pin adlarından (en güvenilir)
    ins, outs = set(), set()
    for p in comp.pins:
        if not p.net or p.net not in power_nets:
            continue
        nm = (p.name or "").strip()
        if _PIN_IN.match(nm):
            ins.add(p.net)
        elif _PIN_OUT.match(nm):
            outs.add(p.net)
    if ins and outs:
        return {"inputs": sorted(ins), "outputs": sorted(outs), "method": "pin-adı"}

    volts = {n: parse_voltage(n) for n in power_nets}

    # 2) parça numarasındaki çıkış gerilimi (AMS1117-3.3 → 3.3V rayı çıkış)
    pn_v = _pn_output_voltage(comp)
    if pn_v is not None:
        outs = {n for n, v in volts.items() if v is not None and abs(v - pn_v) < 0.05}
        if not outs:
            # negatif regülatörde parça numarası çoğu zaman GENLİK verir
            # (LT1964-5 → -5V rayı): işaretsiz eşleşmeyi yalnız negatif
            # raylarda kabul et.
            outs = {n for n, v in volts.items()
                    if v is not None and v < 0 and abs(abs(v) - abs(pn_v)) < 0.05}
        if outs:
            rest = [n for n in power_nets if n not in outs]
            # giriş: kalanlar içinde ada/gerilime göre en olası olan
            ins = set(_pick_inputs(rest, volts))
            if ins:
                return {"inputs": sorted(ins), "outputs": sorted(outs),
                        "method": "parça-no"}

    # 3) gerilim sırası: GENLİĞİ en büyük bilinen ray giriş, küçükler çıkış
    #    (LDO/buck varsayımı; boost nadir — method alanı belirsizliği söyler).
    #    Genlik kullanılır ki -12V rayı 3V3'ten "küçük" sayılmasın.
    known = {n: v for n, v in volts.items() if v is not None}
    name_ins = [n for n in power_nets if _INPUT_NAME.search(n)]
    if name_ins and len(power_nets) > len(name_ins):
        outs = [n for n in power_nets if n not in name_ins]
        return {"inputs": sorted(name_ins), "outputs": sorted(outs),
                "method": "ad-sezgisi"}
    if len(known) >= 2:
        hi = max(known, key=lambda n: abs(known[n]))
        outs = [n for n in known if n != hi and abs(known[n]) < abs(known[hi])]
        if outs:
            return {"inputs": [hi], "outputs": sorted(outs),
                    "method": "gerilim-sırası"}

    return {"inputs": [], "outputs": [], "method": "belirsiz"}


def _pick_inputs(candidates: list[str], volts: dict) -> list[str]:
    """Aday rail’ler içinden giriş olmaya en uygun olanları seç."""
    if not candidates:
        return []
    named = [n for n in candidates if _INPUT_NAME.search(n)]
    if named:
        return named
    known = [n for n in candidates if volts.get(n) is not None]
    if known:
        return [max(known, key=lambda n: abs(volts[n]))]
    return candidates[:1]


# ---------------------------------------------------------------- bölücü
#: Bu değerin üstündeki köprü direnci "0 Ω/ölçme direnci" değil, bölücü kolu
#: adayıdır (railvolt._ZERO_OHM_MAX ile aynı sınır).
_DIVIDER_R_MIN = 1.0


def _is_divider_leg(board: Board, comp, ground_nets) -> bool:
    """Köprü elemanı değeri bilinen, 1 Ω üstü bir direnç mi?"""
    if comp.type != "Resistor" and refdes_prefix(comp.refdes) != "R":
        return False
    from .topology import parse_r
    r = parse_r(comp.value)
    return r is not None and r > _DIVIDER_R_MIN


def _has_ground_resistor(board: Board, net_name: str, haric: str, ground_nets) -> bool:
    """Netten toprağa giden (``haric`` dışında) dizili bir direnç var mı?"""
    net = board.net(net_name)
    if net is None:
        return False
    for refdes, _pin in net.connections:
        if refdes == haric:
            continue
        comp = board.component(refdes)
        if comp is None or comp.type != "Resistor" or not comp.populated:
            continue
        if any(n in ground_nets for n in comp.connected_nets() if n != net_name):
            return True
    return False


# ---------------------------------------------------------------- ana analiz
def build_power_tree(board: Board) -> dict:
    """Güç ağacını kurar, ``board.analysis['power_tree']``e yazar ve döndürür."""
    annotate_net_classes(board)

    power_nets = [n for n, net in board.nets.items() if net.net_class == "power"]
    ground_nets = [n for n, net in board.nets.items() if net.net_class == "ground"]
    warnings: list[str] = []

    # --- regülatör girişi, adı gerilim söylemeyen bir nette olabilir: 7805'in
    # girişi çoğu kartta koruma diyodunun katodudur (``Net-(D1-K)``) ve ad
    # sezgisi onu "sinyal" sayar. O zaman regülatör tek güç netine değiyor
    # görünür, aday bile olmaz; ürettiği ray gerilimsiz kalır ve kartı okuyan
    # LTspice üreteci devreyi hiç besleyemez. Pin ADLARI giriş ve çıkışı açıkça
    # söylüyor ve çıkış zaten bir güç rayıysa, giriş neti de güç rayıdır.
    for comp in board.components.values():
        if not is_ic(comp) or not comp.populated:
            continue
        ins = [p.net for p in comp.pins if p.net and _PIN_IN.match((p.name or "").strip())]
        outs = [p.net for p in comp.pins if p.net and _PIN_OUT.match((p.name or "").strip())]
        if not ins or not any(n in power_nets for n in outs):
            continue
        for n in ins:
            net = board.nets.get(n)
            if n not in power_nets and net is not None and net.net_class != "ground":
                net.net_class = "power"
                power_nets.append(n)

    # --- regülatör adayları: sınıfı Regulator olanlar + pin adından belli olanlar
    # Dizilmeyen (DNP) parça kartta YOKTUR: seçenek regülatörü, seçenek 0 Ω
    # köprüsü ya da DNP diyot güç ağacına kenar olarak girerse iki ray
    # birbirine bağlı / beslenmiş sanılır, DNP kondansatör decoupling sayılır.
    regs = []
    for comp in board.components.values():
        if not comp.populated:
            continue
        comp_power = [n for n in comp.connected_nets() if n in power_nets]
        if len(comp_power) < 2:
            continue
        if comp.type == "Regulator":
            regs.append((comp, comp_power))
            continue
        # pin adları VIN+VOUT içeriyorsa tipi bilinmese de regülatördür
        has_in = any(_PIN_IN.match((p.name or "")) for p in comp.pins)
        has_out = any(_PIN_OUT.match((p.name or "")) for p in comp.pins)
        if has_in and has_out and is_ic(comp):
            regs.append((comp, comp_power))

    regulators = []
    edges = []   # {"from": net, "to": net, "via": refdes, "kind", "method"}
    for comp, comp_power in regs:
        io = _regulator_io(comp, comp_power, board)
        regulators.append({
            "refdes": comp.refdes,
            "part_number": comp.part_number,
            "manufacturer_pn": comp.manufacturer_pn,
            "inputs": io["inputs"],
            "outputs": io["outputs"],
            "method": io["method"],
        })
        if io["method"] == "belirsiz":
            warnings.append(
                f"{comp.refdes}: regülatör yönü belirlenemedi "
                f"(rail’ler: {', '.join(comp_power)}) — pin adı/parça no yetersiz")
            continue
        for src in io["inputs"]:
            for dst in io["outputs"]:
                edges.append({"from": src, "to": dst, "via": comp.refdes,
                              "kind": "regulator", "method": io["method"]})

    # --- kaynak raylar (konnektör/batarya/sigorta): köprü yönü için de gerekir
    kaynak_raylar = set()
    for comp in board.components.values():
        if not comp.populated:
            continue
        if comp.type in ("Connector", "Battery") or \
                refdes_prefix(comp.refdes) in ("J", "P", "CN", "BT"):
            kaynak_raylar |= {n for n in comp.connected_nets() if n in power_nets}

    # --- seri diyot: iki rail'i bağlayan diyot (ters polarite koruması, OR-ing)
    #     anottaki rail katottakini besler. Zener/TVS/LED hariç.
    from .classify import is_zener
    for comp in board.components.values():
        if comp.type != "Diode" or comp.pin_count != 2 or is_zener(comp) or not comp.populated:
            continue
        if "LED" in (comp.value or "").upper() or \
                re.search(r"TVS|ESD|SMBJ|SMAJ|PESD|TPD", " ".join(
                    x for x in (comp.value, comp.part_number, comp.description) if x), re.I):
            continue
        anot = next((p.net for p in comp.pins if (p.name or "").upper() in ("A", "ANODE")), None)
        katot = next((p.net for p in comp.pins if (p.name or "").upper() in ("K", "C", "CATHODE")),
                     None)
        if anot in power_nets and katot in power_nets and anot != katot:
            edges.append({"from": anot, "to": katot, "via": comp.refdes,
                          "kind": "diode", "method": "seri-diyot"})

    # --- entegrenin DAHİLİ regülatör çıkışları: IC veritabanında ``power_out``
    #     tipli pin (DRV8301 DVDD/GVDD, AVDD …) bir güç rayına bağlıysa o ray
    #     entegrenin ürettiği raydır — kök (bağımsız besleme) DEĞİLDİR. Kaynağı
    #     entegrenin kendi besleme girişidir (power_in pinli ray; birden çoksa
    #     genliği en büyük olan — dahili LDO/şarj pompası ondan beslenir).
    produced_now = {e["to"] for e in edges} | kaynak_raylar
    for comp in board.components.values():
        if not is_ic(comp) or not comp.populated:
            continue
        outs = sorted({p.net for p in comp.pins
                       if p.net in power_nets and (p.pintype or "") == "power_out"
                       and p.net not in produced_now})
        if not outs:
            continue
        ins = sorted({p.net for p in comp.pins
                      if p.net in power_nets and p.net not in outs
                      and (p.pintype or "") == "power_in"})
        if not ins:
            continue
        vin = {n: parse_voltage(n) for n in ins}
        src = max(ins, key=lambda n: (vin[n] is not None, abs(vin[n] or 0)))
        for dst in outs:
            edges.append({"from": src, "to": dst, "via": comp.refdes,
                          "kind": "internal", "method": "pin-tipi (power_out)"})

    # --- köprü pasifler: iki güç rayını bağlayan 2 uçlu FB/L/R. Direnç ve
    #     aşağı uçta toprağa giden başka bir direnç varsa bu bir GERİLİM
    #     BÖLÜCÜDÜR (referans rayı) — süzülmüş ray değil; gerilimi bölücüden
    #     hesaplanır, üst rayla aynı sayılmaz.
    produced = {e["to"] for e in edges} | kaynak_raylar
    for comp in board.components.values():
        if refdes_prefix(comp.refdes) not in _BRIDGE_PREFIX or comp.pin_count > 2 \
                or not comp.populated:
            continue
        nets = [n for n in comp.connected_nets() if n in power_nets]
        if len(nets) != 2:
            continue
        a, b = nets
        # yön: üreticisi/kaynağı olan taraf yukarı akış; yoksa kalabalık taraf
        if a in produced and b not in produced:
            src, dst = a, b
        elif b in produced and a not in produced:
            src, dst = b, a
        else:
            na = board.net(a).node_count if board.net(a) else 0
            nb = board.net(b).node_count if board.net(b) else 0
            src, dst = (a, b) if na >= nb else (b, a)
        kind, method = "filter", "köprü-pasif"
        if _is_divider_leg(board, comp, ground_nets):
            alt_dst = _has_ground_resistor(board, dst, comp.refdes, ground_nets)
            alt_src = _has_ground_resistor(board, src, comp.refdes, ground_nets)
            if alt_src and not alt_dst and src not in produced:
                src, dst = dst, src
                alt_dst = True
            if alt_dst:
                kind, method = "divider", "direnç-bölücü"
        edges.append({"from": src, "to": dst, "via": comp.refdes,
                      "kind": kind, "method": method})
        produced.add(dst)

    # --- kaynaklar: konnektör/batarya/sigortaya değen raylar
    sources: dict[str, list[str]] = {}
    for comp in board.components.values():
        if not comp.populated:
            continue
        if comp.type not in ("Connector", "Battery", "Fuse") and \
                refdes_prefix(comp.refdes) not in ("J", "P", "CN", "BT", "F"):
            continue
        for n in comp.connected_nets():
            if n in power_nets:
                sources.setdefault(n, []).append(comp.refdes)

    # --- ray başına tüketici IC'ler + decoupling sayısı
    producers_of: dict[str, set[str]] = {}
    for e in edges:
        producers_of.setdefault(e["to"], set()).add(e["via"])
        # dahili regülatörlü entegre (DRV8301) giriş rayının TÜKETİCİSİDİR;
        # yalnız ürettiği rayda tüketici sayılmaz
        if e["kind"] != "internal":
            producers_of.setdefault(e["from"], set()).add(e["via"])
    rails = []
    for n in sorted(power_nets):
        net = board.nets[n]
        consumers, decoupling = [], 0
        for refdes in sorted({r for r, _p in net.connections}):
            comp = board.component(refdes)
            if not comp:
                continue
            if refdes in producers_of.get(n, set()):
                continue
            if is_ic(comp) and comp.populated:
                consumers.append(refdes)
            elif comp.type == "Capacitor" and comp.populated and \
                    any(cn in ground_nets for cn in comp.connected_nets()):
                decoupling += 1
        # Rayı BESLEYEN elemanlar: önce ray-ray üreticileri (regülatör,
        # ferrit/bobin köprüsü), sonra rayı karta getiren giriş elemanı
        # (konnektör/batarya/sigorta). İkincisi ayrıca "sources" alanında da
        # durur ama listeye girmesi gerekir: kartı simülasyona çeviren araç
        # "bu rayı kim sürüyor" sorusunu buradan yanıtlıyor ve giriş
        # konnektörü görünmezse ağacın KÖKÜNE kaynak koyamıyor — devrede hiç
        # besleme olmuyor, bütün düğümler sıfır çıkıyordu.
        # Entegrenin DAHİLİ regülatörü (DVDD/GVDD) "üretici" listesine girmez:
        # o liste rayı üreten regülatör/köprü elemanını söyler ve okuyan
        # modüller (bloklama, arıza) oradaki entegreyi regülatör bloğu sayar.
        # Dahili çıkış ayrı alanda (internal_of) durur; kenar ağaçta kalır.
        fed_by = [e["via"] for e in edges if e["to"] == n and e["kind"] != "internal"]
        fed_by += [r for r in sorted(set(sources.get(n, []))) if r not in fed_by]
        dahili = sorted({e["via"] for e in edges if e["to"] == n and e["kind"] == "internal"})
        rails.append({
            "net": n,
            "voltage": parse_voltage(n),
            # gerilimin nereden geldiği (ad / regülatör / entegre / filtre) —
            # resolve_rail_voltages doldurur, boş kalırsa anahtar yazılmaz
            "voltage_source": None,
            "sources": sorted(set(sources.get(n, []))),
            "produced_by": fed_by,
            **({"internal_of": dahili} if dahili else {}),
            "feeds": [e["to"] for e in edges if e["from"] == n and e["kind"] != "internal"],
            "consumers": consumers,
            "decoupling_caps": decoupling,
            "connections": net.node_count,
        })

    # --- adı gerilim söylemeyen rayları (VCC_IN, VEE_IN) veri sayfası /
    #     regülatör çıkışı / filtre yayılımıyla çöz. Ağaç metni ve buradan
    #     sonraki HER ŞEY (DC çözücü, JSON, LTspice üreteci) çözülmüş
    #     gerilimi görsün diye metinden ÖNCE gelir.
    railvolt.resolve_rail_voltages(board, rails, edges, warnings)
    for r in rails:
        if r.get("voltage_source") is None:
            r.pop("voltage_source")

    # --- ağaç metni (GUI + sohbet + soru-cevap için)
    rail_by_net = {r["net"]: r for r in rails}
    children: dict[str, list[dict]] = {}
    for e in edges:
        children.setdefault(e["from"], []).append(e)
    incoming = {e["to"] for e in edges}
    roots = [r["net"] for r in rails if r["net"] not in incoming]
    # kaynağı olanlar başa, sonra gerilimi yüksek olanlar
    roots.sort(key=lambda n: (not rail_by_net[n]["sources"],
                              -abs(rail_by_net[n]["voltage"] or 0)))

    lines = []
    visited: set[str] = set()

    def _fmt_rail(n: str) -> str:
        r = rail_by_net[n]
        v = f" ({r['voltage']:g}V)" if r["voltage"] is not None else ""
        src = f" — kaynak: {', '.join(r['sources'])}" if r["sources"] else ""
        return f"{n}{v}{src}"

    def _walk(n: str, prefix: str) -> None:
        visited.add(n)
        r = rail_by_net.get(n)
        if r:
            extra = []
            if r["consumers"]:
                lst = ", ".join(r["consumers"][:12])
                if len(r["consumers"]) > 12:
                    lst += f" (+{len(r['consumers'])-12})"
                extra.append(f"besledikleri: {lst}")
            if r["decoupling_caps"]:
                extra.append(f"{r['decoupling_caps']} decoupling C")
            if extra:
                lines.append(prefix + "│  " + " · ".join(extra)
                             if children.get(n) else prefix + "   " + " · ".join(extra))
        kids = children.get(n, [])
        for i, e in enumerate(kids):
            last = i == len(kids) - 1
            via = board.component(e["via"])
            pn = via.part_number or via.manufacturer_pn if via else None
            tag = f"{e['via']}" + (f" ({pn})" if pn else "")
            kind = _KIND_ETIKET.get(e["kind"]) or e["method"]
            joint = "└─→ " if last else "├─→ "
            lines.append(prefix + joint + _fmt_rail(e["to"]) + f"  [{tag}, {kind}]")
            if e["to"] not in visited:
                _walk(e["to"], prefix + ("     " if last else "│    "))

    for root in roots:
        lines.append("⚡ " + _fmt_rail(root))
        _walk(root, "")
        lines.append("")
    tree_text = "\n".join(lines).rstrip() or "Güç rail’i bulunamadı."

    # --- ray kademesi (depth): kaynaktan kaç regülatör katmanı sonra geliyor
    # 0 = kök (kaynağa doğrudan değen), n = n regülatör/filtre kademesi ötede.
    depth: dict[str, int] = {r: 0 for r in roots}
    frontier = list(roots)
    while frontier:
        nxt = []
        for n in frontier:
            for e in children.get(n, []):
                d = depth[n] + 1
                if e["to"] not in depth or d < depth[e["to"]]:
                    depth[e["to"]] = d
                    nxt.append(e["to"])
        frontier = nxt
    for r in rails:
        r["depth"] = depth.get(r["net"])
        r["consumer_count"] = len(r["consumers"])

    summary = {
        "rail_count": len(rails),
        "regulator_count": len(regulators),
        "source_nets": sorted({n for n in sources}),
        "max_depth": max(depth.values()) if depth else 0,
        "total_consumers": sum(len(r["consumers"]) for r in rails),
        "rails_without_decoupling": [
            r["net"] for r in rails
            if r["consumers"] and not r["decoupling_caps"]],
    }

    result = {
        "rails": rails,
        "summary": summary,
        "grounds": [{"net": g, "connections": board.nets[g].node_count}
                    for g in sorted(ground_nets)],
        "regulators": regulators,
        "edges": edges,
        "roots": roots,
        "tree_text": tree_text,
        "warnings": warnings,
    }
    board.analysis["power_tree"] = result
    return result
