"""Net sınıflandırma + (eski) sayfa/net adı tabanlı devre gruplama.

NOT: pipeline artık blokları İŞLEVE göre kurar (``pcbai/bloklama.py``).
``build_circuits`` yalnız geriye dönük uyumluluk ve testler için durur;
net sınıflandırma (``classify_net`` / ``annotate_net_classes``) kullanılmaya
devam eder.

Sıra:
1. sheetpath/sayfa (BİRİNCİL — tasarımcının kendi ayrıştırması)
2. net-adı sezgisi (VCC/GND/USB/SPI/CLK ...)
3. IC-merkezli (ana IC etrafındaki pasifleri o bloğa ata)
4. (yedek) bağlantıya göre kümeleme — burada basit bileşen analizi
"""
from __future__ import annotations

import re

from .classify import is_ic, refdes_prefix
from .model import Board, Circuit

# --- güç/toprak sınıflaması kademeli ---
# 1) toprak: gnd herhangi bir yerde geçebilir (AGND, PGND, DGND1, PWR_GND…)
_GROUND_PAT = re.compile(r"(gnd|ground|earth|vss)", re.I)
# 2) güçlü güç kelimeleri: her zaman ray
# (vee: op-amp/analog kartlarda negatif besleme rayının standart adı)
_STRONG_POWER = re.compile(
    r"(vcc|vdd|vbat|vin|vout|vbus|vsys|vee|power|pwr|vref)", re.I)
# 2b) Güç DURUM/KONTROL sinyalleri — adında pwr/power geçse de RAY DEĞİLDİR:
#     power-good (PWR_GD/PWRGD/PGOOD), enable (PWR_EN), hata (PWR_FAULT),
#     sıralama (PWR_SEQ) ... Bunlar denetleyiciye giden lojik sinyallerdir;
#     ray sayılırlarsa güç ağacında hayalet ray oluşur.
_POWER_STATUS = re.compile(
    r"(pwr|power|v(?:cc|dd|out|in|sys|bat|ee|bus))?[_\-]?"
    r"(p?good|pgood|pg|gd|fault|flt|alert|alrt|err|ok|en|enable|seq|"
    r"sense|mon|monitor|rst|reset|inh|inhibit|shdn|shutdown)"
    r"(?![a-z0-9])", re.I)
# gerilim adlı rayın KONTROL sinyali: 5V_EN, 3V3_PG, 1V8_PGOOD, EN_5V, PG_3V3
# (benchmark: Jetson taban kartında '5V_EN' UVLO bölücüsü 5 V'luk ray sanıldı)
_V_KONTROL = re.compile(
    r"^(\+?\d+V\d*|\d+\.\d+V|V\d+)[_\-]?(EN|ENABLE|PG|PGOOD|PWRGD|GOOD|OK|FLT|FAULT|RST|RESET|SHDN|INH)$|"
    # alt çizgisiz biçim de (EN1V8, PG3V3 — benchmark h3_hr_platform)
    r"^(EN|ENABLE|PG|PGOOD|PWRGD)[_\-]?(\+?\d+V\d*|\d+\.\d+V)$", re.I)
# aktif-düşük işaretli ad (!RX_AMP_PWR, ~PWR_EN): ray asla aktif-düşük olmaz,
# bu bir lojik (kontrol) sinyalidir
_AKTIF_DUSUK = re.compile(r"^[!~]")
# yalnız şu öneklerden biri varsa durum sinyali sayılır (yalın 'EN'/'OK' değil)
_POWER_STATUS_PREFIX = re.compile(r"(pwr|power|v(cc|dd|out|in|sys|bat|ee|bus)|p)", re.I)
# 3) gerilim belirteci (3V3, 1.8V, +12, V33): hat-sinyali anahtar kelimesi
#    YOKSA ray sayılır. Böylece SDA_3V3 / UART_TX_1V8 sinyal kalır ama
#    PCIE_3V3 / RGMII_1V8 / HDMI_5V ray olur.
_VOLT_TOKEN = re.compile(r"\d+V\d+|\d+(?:\.\d+)?V(?![A-Z0-9])|\+\d+(?:\.\d+)?|\bV\d+\b", re.I)
_LINE_KEYWORD = re.compile(
    r"sda|scl|mosi|miso|sck|\bcs\b|\bss\b|rx|tx|\bdq|dp\b|\bdm\b|d\+|d-|"
    r"clk|tmds|mdio|mdc|hpd|cec|dsi|csi|per[np]\d|pet[np]\d|data|sig|"
    # geri besleme düğümü (FB_5V, VOUT_FB, ADJ_3V3): adında gerilim geçse de
    # ray DEĞİL — regülatörün FB girişidir (≈VREF). Ray sayılırsa DC çözümde
    # sabitlenir, bölücü ve regülasyon analizi kör kalır.
    # SENSE_3V3 / 3V3_SENSE: rayı izleyen bölücünün orta düğümü (denetleyici
    # girişi) — ray değil
    r"(?:^|_)fb(?:_|\d|$)|feedback|(?:^|_)adj(?:_|$)|vsense|(?:^|_)sense(?:_|$)|"
    # regülatörün YARDIMCI düğümleri (1V8_BST, 5V_LX, 1V0_FSEL, 1V0_SS/TR…):
    # rayın adını taşır ama ray değildir; ray sayılınca her birine sahte
    # 'no-decoupling' çıkıyordu (benchmark h3_lp_labels). '_SW' BİLEREK yok:
    # 3V3_SW çoğu kartta anahtarlanmış RAYDIR.
    # 'boot'/'tr' YOK: 3V3_BOOT bir güç alanı adı olabilir; SS/TR'nin yaprağı
    # 'TR' zaten gerilim taşımaz.
    r"(?:^|_)(?:lx|bst|btst|phase|fsel|mode|ss|comp|ilim|sync|rt|freq)(?:_|\d|$)|"
    # JTAG/SWD hatları (TDI_3V3, JTAG_TDI_1V8) ve analog mux seçimi (AMUX_S0_3V3).
    # S0_3V3 / 3V3_IO1 / 1V2_D0 gibi ACPI ve IO bankası rayları ada göre ayırt
    # edilemez: annotate_net_classes topolojiye bakar (Antigravity incelemesi)
    r"(?:^|_)(?:tdi|tdo|tck|tms|trst|jtag|swclk|swdio|swo|amux)(?:_|\d|$)", re.I)
# Yardımcı düğüm SONEKİ güçlü güç kelimesini de ezer: VOUT_FB, VCC_BST, VIN_LX
# adında 'vout/vcc/vin' geçse de rayın kendisi değil, regülatörün FB/BST/LX
# düğümüdür.
_YARDIMCI_SONEK = re.compile(
    r"_(fb|feedback|adj|v?sense|lx|bst|btst|phase|fsel|ss|comp|ilim|mode)\d*$", re.I)
# '_sel', '_rt', '_trk' BİLEREK yok: 3V3_SEL (jumper'la seçilen ray), VCC_TRK
# (izleyen LDO çıkışı), 3V3_RT gerçek raylardır (Antigravity incelemesi)

# net adı → sınıf (arabirimler; güç/toprak yukarıdaki kademelerde)
_NET_CLASS_PATTERNS: list[tuple[re.Pattern, str]] = [
    # yüksek hızlı arabirimler clock'tan ÖNCE: HDMI_CLK_P / PCIE_REFCLK gibi
    # adlar genel clk kalıbına düşmesin
    (re.compile(r"(pci|per[np]\d|pet[np]\d|perst|prsnt)", re.I), "pcie"),
    (re.compile(r"(hdmi|tmds|hpd|cec)", re.I), "hdmi"),
    (re.compile(r"(sata)", re.I), "sata"),
    (re.compile(r"(lvds)", re.I), "lvds"),
    (re.compile(r"(mipi|dsi\d?[_\-]|csi\d?[_\-])", re.I), "mipi"),
    (re.compile(r"(ddr|\bdqs?\d)", re.I), "ddr"),
    (re.compile(r"(clk|clock|xtal|osc|mclk|sclk)", re.I), "clock"),
    (re.compile(r"(usb|d\+|d\-|dp|dm)", re.I), "usb"),
    (re.compile(r"(spi|mosi|miso|sck|ss\b|cs\b)", re.I), "spi"),
    (re.compile(r"(i2c|sda|scl|sdc)", re.I), "i2c"),
    # ethernet, uart'tan ÖNCE: RGMII_TXD0 gibi adlar uart'ın txd kalıbına
    # düşmesin (tx[dp]/rx[dp] zaten uart'ın rxd?/txd? kalıbının gölgesindeydi)
    (re.compile(r"(eth|mdio|mdc|rgmii|rmii)", re.I), "ethernet"),
    (re.compile(r"(uart|usart|rxd?|txd?|rs232|rs422|rs485)", re.I), "uart"),
    (re.compile(r"(can_?[hl]|canh|canl)", re.I), "can"),
    (re.compile(r"(rf|ant|rfio|lna|pa_)", re.I), "rf"),
    (re.compile(r"(reset|nrst|por)", re.I), "reset"),
]

# net sınıfı → fonksiyonel blok adı (Türkçe)
_CLASS_TO_BLOCK = {
    "power": "Güç",
    "ground": "Güç",
    "clock": "Saat / Osilatör",
    "pcie": "PCI / PCIe",
    "hdmi": "HDMI",
    "sata": "SATA",
    "lvds": "LVDS",
    "mipi": "MIPI (DSI/CSI)",
    "ddr": "DDR Bellek",
    "usb": "USB",
    "spi": "SPI Haberleşme",
    "i2c": "I2C Haberleşme",
    "uart": "UART / Seri",
    "can": "CAN Haberleşme",
    "ethernet": "Ethernet",
    "rf": "RF",
    "reset": "Reset",
}


def _is_power_status(name: str) -> bool:
    """PWR_GD / PWRGD / PGOOD / PWR_EN / VDD_FAULT gibi güç DURUM sinyali mi?

    Yalın 'EN'/'OK' gibi tek kelimeler yanlış pozitif üretmesin diye önek
    (pwr/power/vcc/vdd/... ya da 'p') şartı aranır.
    """
    m = _POWER_STATUS.search(name)
    if not m:
        return False
    head = name[:m.start()] + (m.group(1) or "")
    return bool(_POWER_STATUS_PREFIX.search(head or m.group(0)))


_OTOMATIK_AD = re.compile(r"^/?(?:.*/)?(Net-\(|unconnected-\()", re.I)


def classify_net(name: str) -> str:
    # KiCad hiyerarşik adı sayfa yolunu taşır ("/Reform 2 Power/LPC_SCK0a"):
    # sayfa adındaki "Power" sinyali ray yapmasın — yalnız son parça sınıflanır
    if "/" in name.strip("/"):
        yaprak = name.rstrip("/").rsplit("/", 1)[-1]
        if yaprak:
            name = yaprak
    if _OTOMATIK_AD.match(name):
        # KiCad'in otomatik adı parçanın refdes'ini taşır: 'Net-(1V8_A1-Pad2)'
        # (refdes'i '1V8_A1' olan LED) ray değil
        return "signal"
    if _GROUND_PAT.search(name):
        return "ground"
    if _is_power_status(name) or _V_KONTROL.search(name):
        return "power_status"
    if _AKTIF_DUSUK.match(name):
        ham = name.lstrip("!~").strip("{}")
        # !I2C_SDA_3V3 / ~{SPI_CS_1V8}: hat sinyali — arabirim sınıfına düşer
        arabirim = _LINE_KEYWORD.search(ham) or any(pat.search(ham) for pat, _c in _NET_CLASS_PATTERNS)
        if _STRONG_POWER.search(ham) or (_VOLT_TOKEN.search(ham) and not arabirim):
            return "power_status"
        for pat, cls in _NET_CLASS_PATTERNS:          # aktif-düşük hat: ray olamaz
            if pat.search(ham):
                return cls
        name = ham
    yardimci = bool(_YARDIMCI_SONEK.search(name))
    if _STRONG_POWER.search(name) and not yardimci:
        return "power"
    if _VOLT_TOKEN.search(name) and not _LINE_KEYWORD.search(name) and not yardimci:
        return "power"         # 5V_BOOT / 3V3_FB / 1V8_LX: rayın yardımcı düğümü, ray değil
    # yardımcı sonek (1V8_SS, VCC_SS, UART_3V3_MODE) arabirim kalıbında aranmaz:
    # '_SS' soft-start'tır, SPI slave-select değil; SPI_3V3_SS yine 'spi' olur
    govde = _YARDIMCI_SONEK.sub("", name) if yardimci else name
    for pat, cls in _NET_CLASS_PATTERNS:
        if pat.search(govde):
            return cls
    return "signal"


_BESLEME_PIN = re.compile(r"^(V|AV|DV|PV)(CC|DD|IN|IO|BAT|BUS|S|SUP|REF|OUT|L|H)|^VDD|^VCC|^VIN|^VOUT|^VBUS"
                         r"|^(PWR|SUPPLY|OUT|SW|LX)$", re.I)
_SINYAL_PIN = re.compile(r"^(P[A-K]?\d{1,2}|GPIO_?\d+|IO_?\d+|PIO\d*_\d+|[AD]\d{1,2}|S\d|SEL\d?|EN|"
                         r"OE|DIR|CS|SCL|SDA|TX\w*|RX\w*|MOSI|MISO|SCK|CLK|DATA\d*|D\d{1,2}|A\d{1,2})$", re.I)


def _ray_degil(board: Board, net) -> bool:
    """Ada göre 'power' olan (yalnız gerilim eki, güçlü güç kelimesi yok) net
    hiçbir besleme pinine, kondansatöre, bobine dokunmuyor ve en az iki
    entegre/konnektör sinyal pinini bağlıyor → seviye ekli sinyaldir
    (AMUX_S0_3V3, D0_3V3, SEL_1V8). Gerçek raylar (S0_3V3, 3V3_IO1) besleme
    pinine ya da dekuplaja dokunur ve 'power' kalır."""
    if _STRONG_POWER.search(_yaprak_ad(net.name)):
        return False
    sinyal = 0
    for r, pno in net.connections:
        c = board.component(r)
        if c is None:
            continue
        if c.type in ("Capacitor", "Inductor", "Ferrite", "Regulator", "Diode", "LED"):
            return False
        pin = next((p for p in c.pins if str(p.pin) == str(pno)), None)
        ad = ((pin.name if pin else "") or "").strip()
        tip = (pin.pintype if pin else "") or ""
        if tip.startswith("power") or (ad and _BESLEME_PIN.search(ad)):
            return False
        if c.type != "Resistor" and any(_SINYAL_PIN.match(x) for x in ad.split("/") if x):
            sinyal += 1
    return sinyal >= 2


def _yaprak_ad(ad: str) -> str:
    return ad.rstrip("/").rsplit("/", 1)[-1]


def annotate_net_classes(board: Board) -> None:
    for net in board.nets.values():
        if not net.net_class:
            net.net_class = classify_net(net.name)
            if net.net_class == "power" and _ray_degil(board, net):
                net.net_class = "signal"


def _by_sheet(board: Board) -> list[Circuit]:
    groups: dict[str, Circuit] = {}
    for comp in board.components.values():
        if not comp.sheet:
            continue
        c = groups.get(comp.sheet)
        if c is None:
            c = Circuit(name=comp.sheet, source="sheet",
                        summary=f"'{comp.sheet}' şematik sayfasındaki blok")
            groups[comp.sheet] = c
        c.members.append(comp.refdes)
        for net in comp.connected_nets():
            if net not in c.nets:
                c.nets.append(net)
    return list(groups.values())


def _by_net_class(board: Board) -> list[Circuit]:
    """sheet yoksa: net sınıfından blok çıkarımı."""
    block_members: dict[str, set[str]] = {}
    block_nets: dict[str, set[str]] = {}
    for net in board.nets.values():
        cls = net.net_class or classify_net(net.name)
        block = _CLASS_TO_BLOCK.get(cls)
        if not block:
            continue
        block_members.setdefault(block, set())
        block_nets.setdefault(block, set()).add(net.name)
        for refdes, _pin in net.connections:
            block_members[block].add(refdes)

    circuits = []
    for block, members in block_members.items():
        circuits.append(Circuit(
            name=block,
            members=sorted(members),
            nets=sorted(block_nets.get(block, set())),
            source="net-heuristic",
            summary=f"{block} ile ilişkili net adlarından çıkarılan blok",
        ))
    return circuits


def _ic_centric(board: Board) -> list[Circuit]:
    """Her ana IC + doğrudan bağlı pasifleri tek blok say (yedek/zenginleştirme)."""
    circuits = []
    ic_refs = [r for r, c in board.components.items() if is_ic(c)]
    for ic in ic_refs:
        comp = board.components[ic]
        nets = set(comp.connected_nets())
        members = {ic}
        for net_name in nets:
            net = board.net(net_name)
            if not net or net.node_count > 8:  # güç/GND gibi yaygın netleri atla
                continue
            for refdes, _pin in net.connections:
                if refdes_prefix(refdes) in ("R", "C", "CB", "L", "FB"):
                    members.add(refdes)
        circuits.append(Circuit(
            name=f"{ic} bloğu" + (f" ({comp.part_number})" if comp.part_number else ""),
            members=sorted(members),
            nets=sorted(nets),
            source="ic-centric",
            summary=f"{ic} ve çevresindeki pasif elemanlar",
        ))
    return circuits


def build_circuits(board: Board) -> None:
    """Devre bloklarını üretir, board.circuits'i doldurur."""
    annotate_net_classes(board)
    circuits = _by_sheet(board)
    if circuits:
        # sheet birincil; ama net-sınıfı bloklarını da ekle (örtüşmeyenler için)
        circuits = circuits
        source = "sheet"
    else:
        circuits = _by_net_class(board)
        source = "net-heuristic"
    if not circuits:
        circuits = _ic_centric(board)
        source = "ic-centric"
    # üyeleri benzersizleştir
    for c in circuits:
        c.members = sorted(set(c.members))
    board.circuits = circuits
    board.warnings.append(f"Devre gruplama yöntemi: {source}")


# ------------------------------------------------------------ IC bilgi kaydı
# Sınıflandırma (blok tipi, karşılaştırıcı/op-amp, sensör) ve arayüz analizi
# (I2C adresi, akım ölçme formülü) entegre bilgisini YALNIZ IC veritabanından
# okur: önce kartın ic_knowledge'ı, yoksa veritabanı — yalnız birebir/alias
# eşleşme, LLM kaynaklı kayıt değil (fault.Baglam.bilgi ile aynı ölçüt).
_ICDB_ONB: dict = {}


def ic_bilgisi(board: Board, comp) -> dict:
    """Entegrenin doğrulanmış bilgi kaydı (``ICDatabase.to_info`` biçimi) ya da {}."""
    if comp is None or not is_ic(comp):
        return {}
    onb = getattr(board, "_ic_bilgi_onb", None)
    if onb is None:
        onb = {}
        try:
            board._ic_bilgi_onb = onb
        except AttributeError:
            pass
    if comp.refdes in onb:
        return onb[comp.refdes]
    from .classify import ic_db_key
    key = ic_db_key(comp, board.have_bom) or ""
    info = (board.ic_knowledge.get(key) or {}) if key else {}
    # kartın bilgi kaydı yalnız doğrulanmış veritabanı kaydıysa kullanılır:
    # "kayıt yok" taslağı ve LLM kaynaklı bilgi IC gerçeği sayılmaz
    if info and (info.get("knowledge_source") in ("ic-db-missing", "ic-db-llm", "none")
                 or not str(info.get("knowledge_source") or "ic-db").startswith("ic-db")
                 or info.get("confidence") in ("none", "low")):
        info = {}
    if not info and key:
        if "db" not in _ICDB_ONB:
            try:
                from .knowledge.icdb import ICDatabase
                _ICDB_ONB["db"] = ICDatabase()
            except Exception:  # noqa: BLE001 — veritabanı yoksa bilgi boş kalır
                _ICDB_ONB["db"] = None
        db = _ICDB_ONB["db"]
        rec = db.get(key) if db is not None else None
        if rec and rec.get("matched_by") in ("birebir", "alias") and \
                rec.get("source") != "llm":
            from .knowledge.icdb import ICDatabase
            info = ICDatabase.to_info(rec)
    onb[comp.refdes] = info
    return info


def ic_kategori(board: Board, comp) -> str:
    """IC veritabanındaki kategori / bileşen tipi metni ('' = kayıt yok)."""
    info = ic_bilgisi(board, comp)
    tb = info.get("temel_bilgiler") or {}
    return " ".join(x for x in (info.get("category"), tb.get("komponent_tipi"))
                    if isinstance(x, str) and x)


def ic_metinleri(info: dict) -> list[str]:
    """Kaydın taranabilir düz metinleri (teknik özellikler + pin notları)."""
    out: list[str] = []
    for blok in (info.get("key_specs"), info.get("teknik_ozellikler")):
        if isinstance(blok, dict):
            out += [f"{k}: {v}" for k, v in blok.items() if isinstance(v, str)]
    for p in (info.get("pinout") or {}).values() if isinstance(info.get("pinout"), dict) else []:
        if isinstance(p, dict):
            out += [str(v) for v in p.values() if isinstance(v, str)]
    for p in info.get("pinler") or []:
        if isinstance(p, dict):
            out += [str(v) for v in p.values() if isinstance(v, str)]
    return out


def ic_pin_kaydi(info: dict, pin_adi: str | None, pin_no: str | None = None) -> dict:
    """Kayıttaki pin girdisi (pinler[] ad/pin alanından) — yoksa {}."""
    for p in info.get("pinler") or []:
        if not isinstance(p, dict):
            continue
        if (pin_adi and str(p.get("ad") or "").upper() == str(pin_adi).upper()) or \
                (pin_no is not None and str(p.get("pin")) == str(pin_no) and not pin_adi):
            return p
    po = info.get("pinout")
    if isinstance(po, dict):
        for no, p in po.items():
            if isinstance(p, dict) and pin_adi and str(p.get("name") or "").upper() == str(pin_adi).upper():
                return {"pin": no, "ad": p.get("name"), "gorev": p.get("desc"),
                        "notlar": p.get("notes") or p.get("electrical"),
                        "baglanti": p.get("connection")}
    return {}
