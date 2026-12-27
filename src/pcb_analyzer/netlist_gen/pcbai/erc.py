"""ERC-lite tasarım kuralı kontrolleri — devre analizi Faz 4.

Şüpheli durumları raporlar; **kesin hüküm değil, mühendise işarettir**.
Her bulgu severity taşır: ``warn`` (muhtemel sorun) / ``info`` (bilgi).
Veri eksikse (örn. pin tipleri yoksa) ilgili kontrol sessizce atlanır —
yanlış pozitif üretmek yerine kontrol yapılmaz.

Çıktı ``board.analysis["design_checks"]`` → board JSON ``design_checks``.
"""
from __future__ import annotations

import re

from .circuits import annotate_net_classes
from .classify import is_ic
from .model import Board
from .topology import parse_r


def _r_veya(deger, yoksa: float) -> float:
    """parse_r; okunamazsa ``yoksa``. ``parse_r(...) or yoksa`` 0 Ω'u (geçerli
    seri sonlandırma) 'okunamadı' sanıyordu."""
    r = parse_r(deger)
    return yoksa if r is None else r


# kasıtlı tek pinli / bağlantısız net adları (yüzen sayılmaz)
# parça numarasında sabit çıkış gerilimi: -3.3 / -33 / _1V8 / 3V3 / ...Q3 (TI) / -5.0
_SABIT_CIKIS = re.compile(r"[-_]\d+(\.\d+)?V?$|[-_]\d+V\d+|\dV\d\b|Q[1-9]$|-(ADJ)?(\d\.?\d)$", re.I)
_NC_NAME = re.compile(r"nc\b|n\.c|unconnected|noconn|no_conn|dnp|dnc|\bnf\b",
                      re.I)


def run_checks(board: Board) -> dict:
    """Tüm kontrolleri çalıştırır; bulgu listesini döndürür ve
    ``board.analysis['design_checks']``e yazar."""
    annotate_net_classes(board)
    power = {n for n, net in board.nets.items() if net.net_class == "power"}
    ground = {n for n, net in board.nets.items() if net.net_class == "ground"}
    checks: list[dict] = []

    def add(severity: str, check_id: str, message: str, **refs) -> None:
        checks.append({"id": check_id, "severity": severity,
                       "message": message, "refs": refs})

    def nets_of(comp) -> list[str]:
        seen: list[str] = []
        for p in comp.pins:
            if p.net and p.net not in seen:
                seen.append(p.net)
        return seen

    def comps_on(net_name: str) -> list[str]:
        net = board.net(net_name)
        return sorted({r for r, _p in net.connections}) if net else []

    def dizili_pasif(refdes: str, tur: str):
        """Dizili (populated) ``tur`` tipi parça ya da None. Dizilmeyen (DNP)
        kondansatör decoupling, DNP direnç pull-up/sonlandırma/bölücü sayılmaz:
        kartta yoktur, uyarıyı bastırmamalıdır."""
        comp = board.component(refdes)
        return comp if comp is not None and comp.type == tur and comp.populated else None

    # ---- 1) yüzen net: tek pinli netler
    # Bir entegrenin GPIO pinlerinin çoğuna başvuru etiketi konmuşsa (Arduino
    # adları A2/D8 — benchmark h4 Big Honking Button'da 14 uyarı) kullanılmayan
    # etiketler tasarım hatası değil, belgelemedir → bilgi. Konnektör pinleri
    # (Reform POK_5V vakası) bu istisnaya girmez.
    _gpio = re.compile(r"^(P[A-K]?\d{1,2}([_.]\d{1,2})?|GPIO_?\d+|IO_?\d+|PIO\d*_\d+)$", re.I)
    # yalnız genel port adlı etiketler (A2, D8, GPIO5): RESET/PWR_OK/SDA gibi
    # anlamlı adlar unutulmuş bağlantı olabilir — uyarı kalır
    _port_adi = re.compile(r"^(A|D|IO|GP|GPIO|P[A-K]?)_?\d{1,2}$", re.I)
    etiketli_gpio: dict[str, int] = {}
    gpio_netleri: set[str] = set()
    for name, net in board.nets.items():
        if net.node_count == 1 and "/" not in name.strip("/") and _port_adi.match(name.strip("/")):
            r0, p0 = net.connections[0]
            c0 = board.component(r0)
            pn = next((p.name for p in (c0.pins if c0 else []) if str(p.pin) == str(p0)), None)
            # KiCad MCU sembolleri: 'PB0/ICP1', 'IO12/MTDI' — parçalardan biri GPIO adı
            if c0 is not None and is_ic(c0) and pn and any(_gpio.match(x.strip()) for x in pn.split("/") if x):
                etiketli_gpio[r0] = etiketli_gpio.get(r0, 0) + 1
                gpio_netleri.add(name)
    for name, net in board.nets.items():
        if net.node_count != 1:
            continue
        if _NC_NAME.search(name):
            continue
        refdes, pin = net.connections[0]
        comp = board.component(refdes)
        # Otomatik adlı tek pinli net (Net-(J2-Pad30)) kullanılmayan pindir →
        # bilgi. ADI VERİLMİŞ tek pinli net (POK_5V) tasarımcının bir yere
        # bağlamayı amaçladığı ama bağlamadığı etikettir → uyarı (benchmark:
        # Reform 1'de eksik POWEROK sinyalleri tam böyle görünüyordu).
        yaprak = name.rstrip("/").rsplit("/", 1)[-1]
        otomatik = yaprak.startswith("Net-(") or yaprak.startswith("unconnected-")
        # sayfa yolu taşıyan ad yerel/hiyerarşik etikettir (SoM pinlerinin
        # sayfa içi adları — zararsız); yolsuz ad KÜRESEL etikettir: tek pinde
        # kalması öbür sayfadaki eşinin eksik olduğunu gösterir
        kuresel = "/" not in name.strip("/")
        sev = "warn" if (kuresel and not otomatik and not (comp and comp.type == "TestPoint")) else "info"
        if sev == "warn" and name in gpio_netleri and etiketli_gpio.get(refdes, 0) >= 5:
            sev = "info"        # GPIO başvuru etiketi (bkz. yukarı)
        add(sev, "floating-net",
            f"'{name}' netine yalnız tek pin bağlı ({refdes}.{pin}) — "
            "yüzen bağlantı olabilir", net=name, refdes=refdes, pin=pin)

    # ---- 2) decoupling'siz güç rayı
    rail_caps: dict[str, int] = {n: 0 for n in power}
    for comp in board.components.values():
        if comp.type != "Capacitor" or not comp.populated:
            continue
        ns = nets_of(comp)
        if any(n in ground for n in ns):
            for n in ns:
                if n in rail_caps:
                    rail_caps[n] += 1
    for rail, n_caps in sorted(rail_caps.items()):
        if n_caps:
            continue
        ics = [r for r in comps_on(rail) if is_ic(board.component(r)) and board.component(r).populated]
        if not ics:
            continue   # (dizili) IC beslemeyen rayda decoupling beklenmez
        # Adında gerilim geçen bölücü çıkışı ("1.5VREF"): ray değil, referans
        # düğümü — üzerinde entegre dışında yalnız dirençler var, biri toprağa
        # biri başka raya gidiyor
        pasif = [board.component(r) for r in comps_on(rail) if not is_ic(board.component(r))]
        if pasif and all(c is not None and c.type == "Resistor" for c in pasif):
            uclar = {n for c in pasif for n in nets_of(c) if n != rail}
            if uclar & ground and uclar & (power - {rail}):
                continue
        add("warn", "no-decoupling",
            f"'{rail}' rail’inde hiç decoupling kondansatörü görünmüyor — "
            f"rail’i kullanan IC'ler: {', '.join(ics[:10])}",
            net=rail, ics=ics)

    # ---- 3) çıkış-çıkış çakışması (pin tipleri varsa)
    has_pintypes = any(p.pintype for c in board.components.values()
                       for p in c.pins)
    if has_pintypes:
        for name, net in board.nets.items():
            outs, pwr_outs = [], []
            for refdes, pin in net.connections:
                comp = board.component(refdes)
                if not comp or not comp.populated:
                    continue      # yedek (DNP) sürücü çıkış çakışması yaratmaz
                pt = next((p.pintype for p in comp.pins
                           if str(p.pin) == str(pin)), None)
                if not pt:
                    continue
                ptl = pt.lower()
                if ptl == "output":
                    outs.append(f"{refdes}.{pin}")
                elif ptl == "power_out":
                    pwr_outs.append(f"{refdes}.{pin}")
            if len(outs) >= 2:
                add("warn", "output-conflict",
                    f"'{name}' netinde {len(outs)} push-pull çıkış birden var: "
                    f"{', '.join(outs)} — çakışma olabilir",
                    net=name, pins=outs)
            if len(pwr_outs) >= 2:
                add("info", "multi-power-out",
                    f"'{name}' netinde birden çok güç çıkışı: "
                    f"{', '.join(pwr_outs)} — paralel besleme/ORing olabilir, "
                    "kontrol edin", net=name, pins=pwr_outs)

    # ---- 4) pull-up'sız open-drain hat (I2C)
    for name, net in board.nets.items():
        if net.net_class != "i2c":
            continue
        has_pullup = False
        # pull-up seri sönümleme direncinin (≤ 100 Ω) öbür tarafında da olabilir
        hatlar = [name]
        for refdes in comps_on(name):
            comp = dizili_pasif(refdes, "Resistor")
            if comp and len(nets_of(comp)) == 2:
                rv = parse_r(comp.value)
                o = [n for n in nets_of(comp) if n != name][0]
                if rv is not None and rv <= 100 and o not in power and o not in ground:
                    hatlar.append(o)
        for hat in hatlar:
            for refdes in comps_on(hat):
                comp = dizili_pasif(refdes, "Resistor")
                if comp:
                    others = [n for n in nets_of(comp) if n != hat]
                    if any(n in power for n in others):
                        has_pullup = True
                        break
            if has_pullup:
                break
        if not has_pullup:
            add("warn", "i2c-no-pullup",
                f"'{name}' I2C hattında pull-up direnci görünmüyor — "
                "open-drain hat pull-up'sız çalışmaz", net=name)

    # ---- 5) seri sonlandırmasız clock hattı (bilgi düzeyi)
    for name, net in board.nets.items():
        if net.net_class != "clock":
            continue
        members = comps_on(name)
        ic_count = sum(1 for r in members if is_ic(board.component(r)))
        if ic_count < 2:
            continue   # tek IC'li clock'ta sonlandırma beklentisi düşük
        # kristal bağlıysa osilatör neti — sonlandırma kuralı uygulanmaz
        if any(board.component(r) and board.component(r).type == "Crystal"
               for r in members):
            continue
        has_series_r = any(
            dizili_pasif(r, "Resistor") and _r_veya(board.component(r).value, 1e9) <= 100
            for r in members)
        if not has_series_r:
            add("info", "clk-no-termination",
                f"'{name}' clock hattı {ic_count} IC'ye gidiyor ama seri "
                "sonlandırma direnci görünmüyor (bilgi — kısa hatlarda "
                "gerekmeyebilir)", net=name)

    # ---- 6) IC'lerde bağlantısız görünen pinler
    for comp in board.components.values():
        if not is_ic(comp) or not comp.pins:
            continue
        loose = [str(p.pin) for p in comp.pins if not p.net]
        if loose:
            add("info", "ic-unconnected-pins",
                f"{comp.refdes}: {len(loose)} pin bağlantısız görünüyor "
                f"({', '.join(loose[:12])}"
                + (", …" if len(loose) > 12 else "") + ") — NC olabilir",
                refdes=comp.refdes, pins=loose)

    # ---- 6b) bağlanmamış besleme / giriş pini (KiCad: pin NC işaretli DEĞİL)
    # KiCad netlisti bağlantısız pini 'unconnected-(...)' netine koyar; sembolde
    # NC (X) işareti yoksa tasarımcı pini bilerek boş bırakmamıştır (KiCad ERC
    # 'pin bağlı değil' hatası). Besleme pini → uyarı; giriş pini → uyarı.
    for b in board.analysis.get("baglantisiz_pinler") or []:
        comp = board.component(b["refdes"])
        if comp is None or not is_ic(comp):
            continue
        ad = b.get("ad") or ""
        if b.get("nc_isaretli"):
            # besleme GİRİŞİ pininin NC işaretlenmesi olağan dışıdır: veri
            # sayfalarının çoğu kullanılmasa da bağlanmasını şart koşar
            # (benchmark: ButterStick USB3343 VBAT NC işaretliydi)
            if b.get("tip") == "power_in" and not re.match(r"^(NC|DNC|N\.C\.?)\d*$", ad, re.I):
                add("warn", "nc-power-pin",
                    f"{comp.refdes}.{b['pin']} ({ad or '?'}) besleme pini NC (bağlanmayacak) "
                    "işaretli — veri sayfası boş bırakılmasına izin veriyor mu doğrulayın",
                    refdes=comp.refdes, pin=b["pin"])
            continue
        if re.match(r"^(NC|N\.C\.?|DNC|RSVD|RESERVED|NU)\d*$", ad, re.I):
            continue
        if b.get("tip") == "power_in":
            add("warn", "unconnected-power-pin",
                f"{comp.refdes}.{b['pin']} ({ad or '?'}) besleme pini hiçbir yere bağlı değil "
                "(NC işareti yok) — entegre beslenmeyebilir / veri sayfasında bağlantı şartını "
                "kontrol edin", refdes=comp.refdes, pin=b["pin"])
        elif b.get("tip") == "input":
            add("warn", "floating-input",
                f"{comp.refdes}.{b['pin']} ({ad or '?'}) giriş pini bağlantısız ve NC işaretli "
                "değil — yüzen giriş; iç pull direnci yoksa seviye tanımsız", refdes=comp.refdes,
                pin=b["pin"])

    # ---- 6c) ayarlı regülatörde FB doğrudan çıkış rayına bağlı
    # FB pininde toprağa giden bölücü direnci yoksa ve FB neti çok bağlantılı
    # bir besleme hattıysa (çıkış rayı) çıkış ≈ VREF olur — sabit çıkışlı sürüm
    # değilse kritik hata (benchmark: MNT Reform D-3, LM2841X).
    for comp in board.components.values():
        if not is_ic(comp):
            continue
        fb = [p for p in comp.pins if p.net and re.match(r"^(V?FB|ADJ|FEEDBACK|VSENSE)\d?$",
                                                         (p.name or ""), re.I)]
        if not fb or not any(re.match(r"^(SW|LX|PH|VOUT|OUT)\d?$", (p.name or ""), re.I)
                             for p in comp.pins):
            continue
        for p in fb:
            net = board.net(p.net)
            # yalnız FB'nin doğrudan bir güç RAYINA (çıkış) bağlı olduğu durum;
            # şarj/denetleyici entegrelerinin FB'si ara düğümdür (LTC4020)
            if net is None or p.net in ground or p.net not in power:
                continue
            uyeler = [r for r, _ in net.connections if r != comp.refdes]
            bolucu = any((dizili_pasif(r, "Resistor") is not None
                          and any(n in ground for n in board.component(r).connected_nets()))
                         for r in uyeler)
            if bolucu or len(uyeler) < 3:
                continue
            pn = comp.manufacturer_pn or comp.part_number or comp.value or ""
            if _SABIT_CIKIS.search(pn):
                continue
            add("warn", "fb-direct-output",
                f"{comp.refdes} ({pn}) FB pini doğrudan '{p.net}' hattına bağlı, toprağa bölücü "
                "direnci yok — ayarlı sürümse çıkış ≈ VREF olur (sabit çıkışlı sürüm mü, "
                "doğrulayın)", refdes=comp.refdes, net=p.net)

    # ---- 7) iki ucu aynı nete bağlı 2 pinli parça (kısa devre)
    for comp in board.components.values():
        if comp.pin_count != 2:
            continue
        ns = [p.net for p in comp.pins if p.net]
        if len(ns) == 2 and ns[0] == ns[1]:
            add("warn", "shorted-part",
                f"{comp.refdes} ({comp.type or '?'}): iki ucu da aynı nete "
                f"bağlı ('{ns[0]}') — kısa devre/veri hatası olabilir",
                refdes=comp.refdes, net=ns[0])

    # ---- 8) bağlantı denetimleri: yön çelişkisi, kanal çaprazı, DP AUX bias,
    # PCIe AC kuplaj, bölücü kolu 0 Ω (pcbai/baglanti_denetim.py)
    from .baglanti_denetim import denetle as _baglanti
    for sev, cid, msg, refs in _baglanti(board):
        add(sev, cid, msg, **refs)

    counts = {"warn": sum(1 for c in checks if c["severity"] == "warn"),
              "info": sum(1 for c in checks if c["severity"] == "info")}
    result = {"checks": checks, "counts": counts,
              "pintypes_available": has_pintypes}
    board.analysis["design_checks"] = result
    return result
