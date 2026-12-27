"""Fonksiyonel devre bloğu tanıma — devre analizi Faz 6.

``build_circuits`` ile çıkarılan her bloğa deterministik bir ``block_type`` ve
gerekçe (``evidence``) atar; LLM kullanılmaz. Girdi: güç ağacı (regülatörler +
rail’ler), arayüz envanteri (buses) ve komponent tipleri/rolleri. Kalıba uymayan
blok ``generic`` / ``passive_network`` kalır — tahmin uydurulmaz.

Ayrıca ``block_facts`` ile, LLM açıklaması için bloğun **yapılandırılmış
gerçeklerini** üretir (uydurma değil, çıkarılmış veri). Çıktı doğrudan
``board.circuits[i].block_type`` / ``.evidence`` alanlarına yazılır.
"""
from __future__ import annotations

import re

from . import icsignals
from . import opamp as opamp_mod
from . import transistor as transistor_mod
from .classify import is_ic
from .model import Board, Circuit

# Sınıflandırıcının tanıdığı entegre tipleri → blok tipi eşlemesi (öncelik sırası
# _classify_block içinde kurallarla belirlenir).
_DRIVER_TYPES = {"Driver", "LED-Driver"}

# blok detaylarında listelenen sinyal bulgusu sayısı (JSON şişmesin)
_MAX_BLOCK_SIGNALS = 20

# IC veritabanı kategorisinden blok türü (kayıt varsa sınıflandırıcı tipinden
# ÖNCE gelir: TMP100 gibi tipi bilinmeyen 'IC' parçalar burada tanınır)
_KAT_PLD = re.compile(r"\bFPGA\b|\bCPLD\b|programlanabilir mantık|programmable logic", re.I)
_KAT_SENSOR = re.compile(r"sens[oö]r|\bsensor\b|algılayıcı", re.I)
_PLD_TYPES = {"FPGA", "CPLD"}


def ic_sinifi(board: Board, comp) -> str | None:
    """Entegrenin blok sınıfı: 'pld' (FPGA/CPLD) / 'sensor' / None.

    Önce IC veritabanı kategorisi, sonra sınıflandırıcı tipi. Sensör yalnız
    veritabanından gelir (parça no kalıbıyla sensör uydurulmaz)."""
    from .circuits import ic_kategori
    kat = ic_kategori(board, comp)
    if kat:
        if _KAT_PLD.search(kat):
            return "pld"
        if _KAT_SENSOR.search(kat):
            return "sensor"
    if comp.type in _PLD_TYPES:
        return "pld"
    return None


def sensor_turu(board: Board, comp) -> str | None:
    """IC veritabanındaki bileşen tipi, kısa ve küçük harfle ("dijital
    sıcaklık sensörü"); sensör değilse ya da kayıt yoksa None."""
    from .circuits import ic_bilgisi
    info = ic_bilgisi(board, comp)
    tb = info.get("temel_bilgiler") or {}
    for metin in (tb.get("komponent_tipi"), info.get("category")):
        if not isinstance(metin, str) or not _KAT_SENSOR.search(metin):
            continue
        kisa = re.split(r"\s*[(\[—;,]", metin.strip(), maxsplit=1)[0].strip()
        if 3 <= len(kisa) <= 48:
            return " ".join(_kucuk(w) for w in kisa.split())
    return None


def _kucuk(w: str) -> str:
    """Türkçe küçük harf; kısaltmalar (I2C, MEMS, RTD) korunur."""
    if (len(w) > 1 and w.isupper()) or any(ch.isdigit() for ch in w):
        return w
    return w.replace("I", "ı").replace("İ", "i").lower()


def _members(board: Board, circuit: Circuit) -> list:
    return [board.components[r] for r in circuit.members if r in board.components]


def _power_tree(board: Board) -> dict:
    return board.analysis.get("power_tree") or {}


def _reg_refs_in(board: Board, circuit: Circuit) -> set[str]:
    regs = {r["refdes"] for r in _power_tree(board).get("regulators", [])}
    return regs & set(circuit.members)


def _interfaces_of(board: Board, circuit: Circuit) -> list[str]:
    """Bloğun arayüzleri: net adından (buses) + entegre pin künyesinden.

    İkinci kaynak önemlidir: net adı sinyali ele vermiyorsa (``N$117``) arayüz
    envanterine hiç girmez ama netin girdiği entegrenin pini onu söyler
    (``U7.14 = SCL`` → I2C). ``icsignals`` bulgularının net sınıfına
    yazılamayanları (JTAG, kesme…) da buradan bloğa taşınır.
    """
    from .buses import _CLASS_LABEL
    out = []
    for name in circuit.nets:
        net = board.net(name)
        cls = net.net_class if net else None
        # arayüz envanteri net SINIFINDAN okunur: buses.interfaces[].members
        # net adı listesidir ve ilk 24 ile kısalır — blok üyeleriyle (refdes)
        # kesiştirmek yanlış, uzun listelerde de eksik kalırdı
        if cls in _CLASS_LABEL:
            out.append(_CLASS_LABEL[cls])
    for f in icsignals.findings_for_nets(board, circuit.nets):
        out.append(f.get("label"))
    return sorted({t for t in out if t})


def _output_rails(board: Board, reg_refs: set[str]) -> list[str]:
    """Bu regülatörlerin ürettiği rail’leri 'NET vV' biçiminde döndürür."""
    outs = []
    for r in _power_tree(board).get("rails", []):
        if set(r.get("produced_by", [])) & reg_refs:
            v = r.get("voltage")
            outs.append(f"{r['net']} {v:g}V" if v is not None else r["net"])
    return outs


def _classify_block(board: Board, circuit: Circuit) -> tuple[str, str]:
    """(block_type, evidence) döndürür. İlk eşleşen kural kazanır."""
    comps = _members(board, circuit)
    by_type: dict[str, list[str]] = {}
    for c in comps:
        by_type.setdefault(c.type or "?", []).append(c.refdes)
    ics = [c for c in comps if is_ic(c)]

    # 0) işlevsel bloklamanın çekirdek türü (hat / güç girişi / transistör katı)
    from .bloklama import blok_bilgisi
    bb = blok_bilgisi(board, circuit.name)
    if bb and bb["tur"] == "hat":
        return ("interface_bus", "iki entegre arasındaki ortak hattın elemanları: "
                + ", ".join(f"{r} ({n})" for r, n in bb["uyeler"].items()))
    if bb and bb["tur"] == "giris":
        return ("power_input", "güç konnektörü + giriş koruma/filtre: "
                + ", ".join(sorted(bb["uyeler"])))
    if bb and bb["tur"] == "konnektor":
        ifaces = _interfaces_of(board, circuit)
        return ("connector_interface", f"konnektör: {', '.join(bb['cekirdek'])}"
                + (f" ({', '.join(ifaces)})" if ifaces else ""))
    if bb and bb["tur"] == "kat":
        st = next((s for s in (board.analysis.get("transistors") or {}).get("stages", [])
                   if s["refdes"] in bb["cekirdek"]), {})
        tip = {"low_side_switch": "switch", "high_side_switch": "switch",
               "level_shifter": "level_shift"}.get(st.get("config"), "amplifier")
        return tip, f"{st.get('label', 'transistör katı')}: {st.get('evidence') or ''}".strip()

    # 1) Güç regülatörü — güç ağacında regülatör üyesi varsa
    reg_refs = _reg_refs_in(board, circuit)
    if reg_refs:
        sub = "anahtarlamalı (buck/boost, bobinli)" if by_type.get("Inductor") \
            else "lineer (LDO)"
        ev = f"regülatör {', '.join(sorted(reg_refs))} — {sub}"
        outs = _output_rails(board, reg_refs)
        if outs:
            ev += " → " + ", ".join(outs)
        return "voltage_regulator", ev

    # 2) Osilatör / saat — kristal + (genelde) yük kondansatörleri; entegreli
    #    blokta kristal o entegrenin saat kaynağıdır, blok entegreye göre adlanır
    if by_type.get("Crystal") and not ics:
        return "oscillator", f"kristal/saat: {', '.join(by_type['Crystal'])}"

    # 3) Motor/güç sürücüsü
    drv = [c.refdes for c in comps if c.type in _DRIVER_TYPES]
    if drv:
        return "driver", f"sürücü entegresi: {', '.join(sorted(drv))}"

    # 4) Haberleşme alıcı-vericisi (RS-485/CAN/USB-UART…)
    trx = [c.refdes for c in comps if c.type == "Transceiver"]
    if trx:
        ifaces = _interfaces_of(board, circuit)
        tail = f" ({', '.join(ifaces)})" if ifaces else ""
        return "transceiver", f"alıcı-verici: {', '.join(sorted(trx))}{tail}"

    # 5) MCU / işlemci çekirdeği
    mcu = [c.refdes for c in comps if c.type == "MCU"]
    if mcu:
        ifaces = _interfaces_of(board, circuit)
        tail = f" — arayüzler: {', '.join(ifaces)}" if ifaces else ""
        return "mcu_core", f"işlemci: {', '.join(sorted(mcu))}{tail}"

    # 5a) Programlanabilir mantık (FPGA/CPLD) — IC veritabanı kategorisi ya da
    #     tip; yanındaki LED/pasifler bloğun türünü belirlemez
    pld = [c.refdes for c in ics if ic_sinifi(board, c) == "pld"]
    if pld:
        ifaces = _interfaces_of(board, circuit)
        tail = f" — sinyaller: {', '.join(ifaces)}" if ifaces else ""
        return ("programmable_logic",
                f"programlanabilir mantık: {', '.join(sorted(pld))}{tail}")

    # 5b) Gerilim denetleyici / reset
    sup = [c.refdes for c in comps if c.type == "Supervisor"]
    if sup:
        return "supervisor", f"gerilim denetleyici / reset: {', '.join(sorted(sup))}"

    # 6) Bellek
    mem = [c.refdes for c in comps if c.type == "Memory"]
    if mem:
        return "memory", f"bellek: {', '.join(sorted(mem))}"

    # 7) Analog (op-amp) / dönüştürücü
    analog = [c.refdes for c in comps
              if c.type in ("OpAmp", "Comparator", "ADC", "DAC")]
    if analog:
        ev = f"analog entegre: {', '.join(sorted(analog))}"
        # op-amp katı çözüldüyse gerekçe yapılandırmayı da söylesin
        stages = opamp_mod.stages_for_members(board, circuit.members)
        if stages:
            ev += " — " + ", ".join(
                f"{s['name']}: {s['label'].lower()}"
                + (f" (×{s['gain']:g})" if s.get("gain") else "")
                for s in stages[:4])
        return "analog", ev

    # 7b) Sensör — yalnız IC veritabanı kategorisinden (ör. "Dijital
    #     Sıcaklık Sensörü"); tür ve arayüz gerekçeye yazılır
    sen = [c for c in ics if ic_sinifi(board, c) == "sensor"]
    if sen:
        ifaces = _interfaces_of(board, circuit)
        tur = "; ".join(f"{c.refdes} ({sensor_turu(board, c) or 'sensör'}, IC veritabanı)"
                        for c in sorted(sen, key=lambda c: c.refdes))
        return "sensor", f"sensör: {tur}" + (f" — arayüz: {', '.join(ifaces)}" if ifaces else "")

    # 8) Konnektör arayüzü
    conn = [c.refdes for c in comps if c.type == "Connector"]
    if conn:
        ifaces = _interfaces_of(board, circuit)
        tail = f" ({', '.join(ifaces)})" if ifaces else ""
        return "connector_interface", f"konnektör: {', '.join(sorted(conn))}{tail}"

    # 9) Gösterge LED — topoloji rolünden; yalnız entegresiz blokta (entegreli
    #     blokta LED o entegrenin durum göstergesidir, bloğun işlevi değil)
    if not ics and any((c.role or "").startswith("gösterge LED") for c in comps):
        leds = [c.refdes for c in comps if c.type == "Diode"]
        return "led_indicator", f"gösterge LED: {', '.join(sorted(leds))}"

    # 10) Güç filtreleme / bypass yoğunluğu (çoğu üye decoupling/bypass C)
    caps = [c for c in comps if c.type == "Capacitor"]
    if comps and len(caps) >= max(2, len(comps) - 1) and not ics:
        return "power_filtering", f"{len(caps)} kondansatörlü filtre/bypass ağı"

    # 11) İçinde entegre var ama özel kalıba uymuyor → genel entegre bloğu
    if ics:
        ifaces = _interfaces_of(board, circuit)
        tail = f" — sinyaller: {', '.join(ifaces)}" if ifaces else ""
        return ("ic_block",
                f"entegre: {', '.join(sorted(c.refdes for c in ics))}{tail}")

    # 12) Pasif ağ
    return "passive_network", f"{len(comps)} pasif eleman"


# Blok tipi → kısa Türkçe etiket (GUI/insan okuru için)
BLOCK_LABELS = {
    "voltage_regulator": "Güç regülatörü",
    "oscillator": "Osilatör / saat",
    "driver": "Sürücü",
    "transceiver": "Alıcı-verici",
    "mcu_core": "İşlemci çekirdeği",
    "memory": "Bellek",
    "analog": "Analog",
    "connector_interface": "Konnektör arayüzü",
    "led_indicator": "Gösterge LED",
    "programmable_logic": "Programlanabilir mantık (FPGA/CPLD)",
    "sensor": "Sensör",
    "power_filtering": "Güç filtreleme",
    "ic_block": "Entegre bloğu",
    "interface_bus": "Haberleşme / sinyal hattı",
    "supervisor": "Gerilim denetleyici / reset",
    "power_input": "Güç girişi ve koruma",
    "passive_network": "Pasif ağ",
    # simblocks: simülasyona hazır analog katlar (ltsim block_type sözcükleri)
    "amplifier": "Analog yükselteç katı",
    "buffer": "Analog tampon katı",
    "filter": "Aktif süzgeç / entegratör katı",
    "comparator": "Karşılaştırıcı katı",
    "switch": "Transistör anahtar katı",
    "level_shift": "Seviye çevirici katı",
}


def annotate_blocks(board: Board) -> dict:
    """Her devre bloğuna block_type + evidence atar. Özet sayım döndürür."""
    counts: dict[str, int] = {}
    for c in board.circuits:
        block_type, evidence = _classify_block(board, c)
        c.block_type = block_type
        c.evidence = evidence
        # blok gerçeklerini JSON'a da yaz: hangi entegreler, hangi güç rayları,
        # hangi arayüzler, hangi komponent rolleri (devre analizini derinleştirir)
        c.details = block_facts(board, c)
        counts[block_type] = counts.get(block_type, 0) + 1
    summary = {"counts": counts, "total": len(board.circuits)}
    board.analysis["func_blocks"] = summary
    return summary


def block_facts(board: Board, circuit: Circuit) -> dict:
    """LLM/insan için bloğun yapılandırılmış gerçekleri (yalnız çıkarılmış veri)."""
    comps = _members(board, circuit)
    pt = _power_tree(board)
    rails = {r["net"]: r for r in pt.get("rails", [])}
    block_nets = set(circuit.nets)
    power_rails = [
        {"net": n, "voltage": rails[n].get("voltage")}
        for n in sorted(block_nets) if n in rails
    ]
    ics = [
        {"refdes": c.refdes, "type": c.type,
         "part": c.manufacturer_pn or c.part_number, "role": c.role}
        for c in comps if is_ic(c)
    ]
    roles = [{"refdes": c.refdes, "role": c.role} for c in comps if c.role]
    # gözden kaçan sinyaller: net adından anlaşılmayan ama bloğun entegre
    # pinlerinden okunan hatlar (icsignals) — bloğun asıl işini bunlar açık eder
    missed = icsignals.findings_for_nets(board, circuit.nets)
    conflicts = icsignals.conflicts_for_nets(board, circuit.nets)
    unconnected = icsignals.unconnected_for_members(board, circuit.members)
    facts = {
        "name": circuit.name,
        "block_type": circuit.block_type,
        "evidence": circuit.evidence,
        "ics": ics,
        "roles": roles,
        "power_rails": power_rails,
        "interfaces": _interfaces_of(board, circuit),
        "member_count": len(circuit.members),
    }
    if missed:
        facts["missed_signals"] = [
            {k: f[k] for k in ("net", "class", "label", "applied", "source",
                               "evidence") if k in f}
            for f in missed[:_MAX_BLOCK_SIGNALS]
        ]
    if conflicts:
        facts["signal_conflicts"] = [
            {k: c[k] for k in ("net", "net_class", "ic_class", "evidence")
             if k in c} for c in conflicts[:_MAX_BLOCK_SIGNALS]
        ]
    stages = opamp_mod.stages_for_members(board, circuit.members)
    if stages:
        facts["opamp_stages"] = stages[:_MAX_BLOCK_SIGNALS]
    q_stages = transistor_mod.stages_for_members(board, circuit.members)
    if q_stages:
        facts["transistor_stages"] = q_stages[:_MAX_BLOCK_SIGNALS]
    if unconnected:
        facts["unconnected_signal_pins"] = [
            {k: p[k] for k in ("refdes", "pin", "name", "class") if k in p}
            for p in unconnected[:_MAX_BLOCK_SIGNALS]
        ]
    # ---- işlevsel bloklama: her elemanın bu bloğa atanma gerekçesi
    from .bloklama import blok_bilgisi
    bb = blok_bilgisi(board, circuit.name)
    if bb:
        facts["uyelik"] = bb["uyeler"]
        if bb.get("sayfalar"):
            facts["sayfalar"] = bb["sayfalar"]
    # ---- devre analizi (LLM'siz): alt işlevler, bloklar arası ilişki, özet
    alt = alt_bloklar(board, circuit)
    if alt:
        facts["alt_bloklar"] = alt
    ayrik = ayrik_katlar(board, circuit)
    if ayrik:
        facts["ayrik_katlar"] = ayrik
    islev = sorted({a["kategori"] for a in alt} | {k["kategori"] for k in ayrik})
    if islev:
        facts["islevler"] = islev
    bag = blok_baglantilari(board, circuit)
    if bag:
        facts["blok_baglantilari"] = bag
    ozet = islev_ozeti(circuit, alt, ayrik, bag)
    if ozet:
        facts["islev_ozeti"] = ozet
    return facts


# ============================================================ devre analizi
# Bloğun İÇİNİ ve DIŞINI anlatan deterministik çıkarım. LLM kullanılmaz;
# entegre işlevi yalnız IC veritabanından gelen ``function`` alanıdır, rol
# metinleri topoloji/transistör/op-amp analizinden gelir. Bilinmeyen alan boş
# kalır, uydurulmaz. Tek sayfalı kartta bütün kart tek bloktur; alt bloklar
# o zaman da her entegrenin ayrı görevini ve çevresini verir.

KATEGORI = {
    "Regulator": "Güç regülatörü", "MCU": "İşlemci", "CPU": "İşlemci",
    "DSP": "Sinyal işlemci (DSP)", "FPGA": "Programlanabilir mantık (FPGA)",
    "CPLD": "Programlanabilir mantık (CPLD)", "Memory": "Bellek",
    "Driver": "Sürücü", "LED-Driver": "LED sürücü", "Transceiver": "Alıcı-verici",
    "Ethernet": "Ethernet", "RF": "RF", "OpAmp": "Analog (op-amp)",
    "Comparator": "Karşılaştırıcı", "ADC": "Analog-dijital dönüştürücü",
    "DAC": "Dijital-analog dönüştürücü", "Supervisor": "Gerilim denetleyici / reset",
    "RTC": "Gerçek zaman saati", "IO-Expander": "G/Ç genişletici", "Logic": "Mantık",
    "MUX": "Çoklayıcı / analog anahtar",
}
_AYRIK_KAT = {
    "half_bridge_high": "Yarım köprü (güç katı)", "half_bridge_low": "Yarım köprü (güç katı)",
    "low_side_switch": "Transistör anahtarı", "high_side_switch": "Transistör anahtarı",
    "level_shifter": "Seviye çevirici", "emitter_follower": "Transistör tamponu",
    "common_emitter_amp": "Transistör yükselteci",
}
_ORTAK_RAY_DUGUM = 8        # bundan büyük net "ortak" sayılır (çevre sayılmaz)


def _ilk_cumle(metin: str | None) -> str | None:
    """IC veritabanından gelen işlev metni (kırpılmaz, yalnız boşluk düzeltilir)."""
    if not metin:
        return None
    return " ".join(str(metin).split()).rstrip(".") or None


def _ray_bilgisi(board: Board) -> tuple[dict, set[str]]:
    rails = {r["net"]: r for r in _power_tree(board).get("rails", [])}
    ground = {n for n, net in board.nets.items() if net.net_class == "ground"}
    return rails, ground


def _ic_ozel_net(board: Board, net_name: str, ic_ref: str, ground: set[str]) -> bool:
    """Net bu entegrenin "çevresi" mi: toprak değil, başka entegre yok,
    ortak rail kadar kalabalık değil."""
    if net_name in ground:
        return False
    net = board.net(net_name)
    if net is None:
        return False
    baska_ic = any(r != ic_ref and is_ic(board.components[r])
                   for r, _p in net.connections if r in board.components)
    if baska_ic:
        return False
    return net.node_count <= _ORTAK_RAY_DUGUM or net.net_class != "power"


def _iki_uclu_diger(comp, net_name: str) -> str | None:
    ns = comp.connected_nets()
    if len(ns) != 2 or net_name not in ns:
        return None
    return ns[0] if ns[1] == net_name else ns[1]


def alt_bloklar(board: Board, circuit: Circuit) -> list[dict]:
    """Bloktaki her entegre için alt işlev: görev, besleme, ürettiği rail,
    çevre elemanları (rolleriyle) ve öbür entegrelerle sinyal bağlantıları."""
    rails, ground = _ray_bilgisi(board)
    uyeler = set(circuit.members)
    out = []
    for ic in sorted((c for c in _members(board, circuit) if is_ic(c)),
                     key=lambda c: c.refdes):
        e: dict = {"refdes": ic.refdes, "tip": ic.type,
                   "kategori": KATEGORI.get(ic.type or "", "Entegre"),
                   "parca": ic.manufacturer_pn or ic.part_number}
        if e["kategori"] == "Entegre":          # tipi bilinmeyen: IC veritabanı
            st = sensor_turu(board, ic)
            if st:
                e["kategori"] = st[0].upper() + st[1:]
        islev = _ilk_cumle(ic.function)
        if islev:
            e["islev"] = islev
        besleme, gorulen = [], set()
        for p in ic.pins:
            if not p.net or p.net in ground or p.net in gorulen:
                continue
            r = rails.get(p.net)
            if r is not None and ic.refdes not in (r.get("produced_by") or []):
                gorulen.add(p.net)
                besleme.append({"net": p.net, "gerilim": r.get("voltage"),
                                "pin": p.name or p.pin})
        if besleme:
            e["besleme"] = besleme
        uret = [{"net": n, "gerilim": r.get("voltage")} for n, r in sorted(rails.items())
                if ic.refdes in (r.get("produced_by") or [])]
        if uret:
            e["uretir"] = uret
            if e["kategori"] == "Entegre":     # güç ağacı ray ürettiğini gösterdi
                e["kategori"] = "Güç regülatörü"
        # çevre: entegreye özel netlerdeki elemanlar (+ bir seri eleman ötesi)
        cevre: dict[str, str | None] = {}
        ozel = [n for n in ic.connected_nets() if _ic_ozel_net(board, n, ic.refdes, ground)]
        for n in ozel:
            for r, _p in board.net(n).connections:
                c = board.components.get(r)
                if c is None or r == ic.refdes or is_ic(c):
                    continue
                cevre.setdefault(r, c.role)
                diger = _iki_uclu_diger(c, n)
                if diger and _ic_ozel_net(board, diger, ic.refdes, ground) and \
                        (board.net(diger).net_class != "power"):
                    for r2, _p2 in board.net(diger).connections:
                        c2 = board.components.get(r2)
                        if c2 is not None and r2 != ic.refdes and not is_ic(c2):
                            cevre.setdefault(r2, c2.role)
        if cevre:
            e["cevre"] = [{"refdes": r, "rol": cevre[r], "blokta": r in uyeler}
                          for r in sorted(cevre)]
        # öbür entegrelerle sinyal bağlantıları (doğrudan ya da seri eleman üzerinden)
        bag: dict[str, dict] = {}
        for p in ic.pins:
            n = p.net
            if not n or n in ground or n in rails:
                continue
            net = board.net(n)
            if net is None or net.net_class == "power":
                continue
            hedefler = [(r, n, None) for r, _q in net.connections
                        if r != ic.refdes and r in board.components
                        and is_ic(board.components[r])]
            for r, _q in net.connections:
                c = board.components.get(r)
                if c is None or is_ic(c) or c.type not in ("Resistor", "Capacitor",
                                                          "FerriteBead", "Inductor"):
                    continue
                d = _iki_uclu_diger(c, n)
                dn = board.net(d) if d else None
                if not dn or d in ground or d in rails or dn.net_class == "power":
                    continue
                hedefler += [(r2, d, r) for r2, _q in dn.connections
                             if r2 != ic.refdes and r2 in board.components
                             and is_ic(board.components[r2])]
            for hedef, hn, uzerinden in hedefler:
                b = bag.setdefault(hedef, {"ic": hedef, "netler": [], "uzerinden": []})
                if n not in b["netler"]:
                    b["netler"].append(n)
                if uzerinden and uzerinden not in b["uzerinden"]:
                    b["uzerinden"].append(uzerinden)
        if bag:
            e["sinyal_baglantilari"] = []
            for h in sorted(bag):
                b = bag[h]
                b["netler"].sort()
                b["uzerinden"].sort()
                if not b["uzerinden"]:
                    b.pop("uzerinden")
                e["sinyal_baglantilari"].append(b)
        out.append(e)
    return out


def ayrik_katlar(board: Board, circuit: Circuit) -> list[dict]:
    """Bloktaki entegre dışı işlevsel katlar: transistör katları (yarım köprü,
    anahtar…), kristal, koruma diyotları, konnektörler, röle."""
    uyeler = set(circuit.members)
    out: list[dict] = []
    for st in (board.analysis.get("transistors") or {}).get("stages", []):
        if st["refdes"] not in uyeler or st.get("config") not in _AYRIK_KAT:
            continue
        e = {"refdes": st["refdes"], "kategori": _AYRIK_KAT[st["config"]],
             "tur": st.get("label"), "aciklama": st.get("evidence")}
        if st.get("driver"):
            e["surucu"] = st["driver"]
        if st.get("drive_net") and not st.get("driver"):
            e["surucu_net"] = st["drive_net"]
        el = {k: v for k, v in (st.get("elements") or {}).items()}
        if el:
            e["elemanlar"] = el
        out.append(e)
    for c in sorted(_members(board, circuit), key=lambda c: c.refdes):
        rol = c.role or ""
        kat = None
        if c.type == "Crystal":
            kat = "Saat kaynağı (kristal)"
        elif rol.startswith(("ters polarite", "TVS/ESD")):
            kat = "Koruma"
        elif c.type == "Connector":
            kat = "Konnektör"
        elif c.type == "Relay":
            kat = "Röle"
        elif rol.startswith("akım ölçme (şönt)"):
            kat = "Akım ölçme"
        if kat:
            out.append({"refdes": c.refdes, "kategori": kat, "aciklama": c.role})
    return out


def blok_baglantilari(board: Board, circuit: Circuit) -> list[dict]:
    """Bu bloğun öbür bloklarla ortak netleri: hangi rail’den beslenir, hangi
    bloğu besler, hangi sinyallerle konuşur. Analog kat blokları (simblocks)
    sayılmaz: onlar ana blokların alt kümesidir."""
    from .simblocks import SOURCE as _SIM
    rails, ground = _ray_bilgisi(board)
    benim = set(circuit.nets)
    uretici = {n: set(r.get("produced_by") or []) for n, r in rails.items()}
    uyeler = set(circuit.members)
    out = []
    for o in board.circuits:
        if o is circuit or o.source == _SIM:
            continue
        ortak = sorted((benim & set(o.nets)) - ground)
        if not ortak:
            continue
        e: dict = {"blok": o.name}
        besler = [n for n in ortak if uretici.get(n, set()) & uyeler]
        beslenir = [n for n in ortak if uretici.get(n, set()) & set(o.members)]
        diger_ray = [n for n in ortak if n in rails and n not in besler + beslenir]
        sinyal = [n for n in ortak if n not in rails
                  and (board.net(n) is None or board.net(n).net_class != "power")]
        if besler:
            e["besledigi_raylar"] = besler
        if beslenir:
            e["beslendigi_raylar"] = beslenir
        if diger_ray:
            e["ortak_raylar"] = diger_ray
        if sinyal:
            e["sinyaller"] = sinyal
        if len(e) > 1:
            out.append(e)
    return out


def _ray_metni(r: dict) -> str:
    v = r.get("gerilim")
    return f"{r['net']} ({v:g} V)" if isinstance(v, (int, float)) else r["net"]


def islev_ozeti(circuit: Circuit, alt: list[dict], ayrik: list[dict],
                bag: list[dict]) -> list[str]:
    """Bloğun ne yaptığını anlatan satırlar — yalnız çıkarılmış veriden."""
    satir = []
    for a in alt:
        t = f"{a['refdes']}"
        if a.get("parca"):
            t += f" ({a['parca']})"
        t += f" — {a['kategori']}"
        if a.get("islev"):
            t += f": {a['islev']}"
        if a.get("uretir"):
            t += "; üretir: " + ", ".join(_ray_metni(r) for r in a["uretir"])
        if a.get("besleme"):
            t += "; beslenir: " + ", ".join(_ray_metni(r) for r in a["besleme"])
        if a.get("sinyal_baglantilari"):
            t += "; bağlı entegreler: " + ", ".join(
                f"{b['ic']} ({', '.join(b['netler'])})" for b in a["sinyal_baglantilari"])
        satir.append(t)
    for k in ayrik:
        t = f"{k['refdes']} — {k['kategori']}"
        if k.get("tur") and k["tur"] not in k["kategori"]:
            t += f" ({k['tur']})"
        if k.get("aciklama"):
            t += f": {k['aciklama']}"
        if k.get("surucu"):
            t += f"; sürücü {k['surucu']}"
        satir.append(t)
    for b in bag:
        parca = []
        if b.get("beslendigi_raylar"):
            parca.append("buradan beslenir: " + ", ".join(b["beslendigi_raylar"]))
        if b.get("besledigi_raylar"):
            parca.append("bunu besler: " + ", ".join(b["besledigi_raylar"]))
        if b.get("sinyaller"):
            parca.append("ortak sinyaller: " + ", ".join(b["sinyaller"]))
        if parca:
            satir.append(f"↔ {b['blok']}: " + "; ".join(parca))
    return satir


def islevleri_tazele(board: Board) -> None:
    """Entegre işlevleri (IC veritabanından ``function``) analizden SONRA
    dolduğunda blok gerçeklerini tazeler. Doğrulayıcının yeniden hesabı
    işlevleri JSON'dan baştan bilir; tazelenmezse saklanan JSON ile yeniden
    hesap arasında fark çıkar. Analog kat blokları kendi ayrıntılarını
    taşır, onlara dokunulmaz."""
    from .simblocks import SOURCE as _SIM
    for c in board.circuits:
        if c.source != _SIM:
            c.details = block_facts(board, c)


def facts_to_prompt(facts: dict) -> str:
    """block_facts çıktısını LLM'e verilecek kompakt Türkçe bağlama çevirir."""
    lines = [f"Blok adı: {facts['name']}"]
    label = BLOCK_LABELS.get(facts.get("block_type"), facts.get("block_type"))
    if label:
        lines.append(f"Tahmini tip (deterministik): {label} — {facts.get('evidence')}")
    if facts["ics"]:
        ic_txt = "; ".join(
            f"{i['refdes']} ({i['type']}{', ' + i['part'] if i['part'] else ''})"
            + (f" [rol: {i['role']}]" if i['role'] else "")
            for i in facts["ics"])
        lines.append(f"Entegreler: {ic_txt}")
    if facts["power_rails"]:
        parts = []
        for r in facts["power_rails"]:
            v = r["voltage"]
            parts.append(f"{r['net']} {v:g}V" if v is not None else r["net"])
        lines.append("Güç rail’leri: " + ", ".join(parts))
    if facts["interfaces"]:
        lines.append(f"Arayüzler: {', '.join(facts['interfaces'])}")
    if facts["roles"]:
        rl = "; ".join(f"{r['refdes']}: {r['role']}" for r in facts["roles"][:12])
        lines.append(f"Pasif roller: {rl}")
    if facts.get("missed_signals"):
        ms = "; ".join(f"{m['net']} → {m['label']} ({m['evidence']})"
                       for m in facts["missed_signals"][:8])
        lines.append("Adından anlaşılmayan, entegre pininden bulunan "
                     f"sinyaller: {ms}")
    if facts.get("opamp_stages"):
        st = "; ".join(
            f"{s['name']}: {s['label']}"
            + (f", kazanç ×{s['gain']:g}" if s.get("gain") else "")
            + (f", fc {s['cutoff_hz']:g} Hz" if s.get("cutoff_hz") else "")
            + (f" [{s['evidence']}]" if s.get("evidence") else "")
            for s in facts["opamp_stages"][:6])
        lines.append(f"Op-amp katları: {st}")
    if facts.get("transistor_stages"):
        qs = "; ".join(
            f"{q['refdes']}: {q['label']}"
            + (f" [{q['polarity'].upper()}]" if q.get("polarity") else "")
            + (f", kazanç ×{q['gain']:g}" if q.get("gain") else "")
            + (f" [{q['evidence']}]" if q.get("evidence") else "")
            for q in facts["transistor_stages"][:6])
        lines.append(f"Transistör katları: {qs}")
    if facts.get("signal_conflicts"):
        sc = "; ".join(c["evidence"] for c in facts["signal_conflicts"][:5])
        lines.append(f"Sinyal çelişkileri: {sc}")
    if facts.get("unconnected_signal_pins"):
        up = ", ".join(f"{p['refdes']}.{p['pin']}"
                       + (f" ({p['name']})" if p.get("name") else "")
                       for p in facts["unconnected_signal_pins"][:8])
        lines.append(f"Bağlanmamış sinyal uçları: {up}")
    if facts.get("islev_ozeti"):
        lines.append("Devre analizi (deterministik):")
        lines += [f"  - {t}" for t in facts["islev_ozeti"]]
    lines.append(f"Üye sayısı: {facts['member_count']}")
    return "\n".join(lines)
