"""Entegre pin künyesinden sinyal gözden geçirme (devre analizi Faz 9a).

Net sınıfı bugüne dek YALNIZ NET ADINDAN çıkarılıyordu (``circuits.classify_net``).
Altium/Mentor kartlarında net adları çoğu zaman anlamsızdır (``N$117``,
``NetU3_12``) ya da tasarımcıya özel kısaltmadır; o net "signal" kalır ve
arayüz envanteri, ERC (I2C pull-up kontrolü), kritik sinyal analizi, blok
tespiti — hepsi o neti atlar. **Gözden kaçan sinyal** budur.

Oysa netin GİRDİĞİ ENTEGRENİN pin künyesi sinyalin ne olduğunu söyler:
``U7.14`` pininin adı ``SCL`` ise o net I2C saat hattıdır, net adı ne olursa
olsun. Künye netlist'ten (pin adı) ya da IC bilgi veritabanından/LLM'den
(pinin adı + görevi) gelir.

Bu modül her entegre pinini tarar ve iki kanıttan sinyal sınıfı çıkarır:
pin ADI belirteçleri (SCL/MOSI/TCK/NRST…) ve pin GÖREVİ metni ("I2C saat
girişi"). Sonuç:

* net sınıfı boş/``signal`` ise ve çıkarılan sınıfı aşağı akıştaki modüller
  tanıyorsa (``_APPLICABLE``) net sınıfı **düzeltilir** — o net artık arayüz
  envanterine, ERC'ye ve blok tespitine girer;
* JTAG/kesme/enable/analog gibi ``classify_net``in üretmediği sınıflar net
  sınıfına YAZILMAZ (tanımayan modüller sessizce iş kaybederdi), yalnız bulgu
  olarak raporlanır;
* net adı bir şey, entegre pini başka bir şey söylüyorsa **çelişki** yazılır —
  ikisi de raporlanır, hüküm verilmez;
* künyesinde adı/görevi olan ama hiçbir nete bağlanmamış entegre pinleri
  "bağlanmamış sinyal ucu" olarak listelenir;
* IC veritabanı pin listesinde olup NETLİSTTE HİÇ GEÇMEYEN pinler
  (``netlistte_olmayan_pinler``) pin tipi/görevine göre sınıflanır: yüzer
  giriş (PWM/enable/reset/chip-select → hata), besleme/toprak eksik (hata),
  kullanılmayan çıkış (bilgi), boş bırakılabilir (veri sayfası izin veriyor),
  NC (sayılır, listelenmez). Netlist kısmi olabilir: entegrenin pin kapsamı
  ve güven düzeyi kayda yazılır; tasarım doğrulaması bu listeyi bulguya çevirir.

Çıktı: ``board.analysis["signal_review"]`` → board JSON ``signal_review``.
Fonksiyonel bloklar bu bulguları ``circuits[].details.missed_signals`` altında
taşır (``funcblocks.block_facts``).
"""
from __future__ import annotations

import re

from .circuits import annotate_net_classes
from .classify import is_ic
from .model import Board, Pin

# sınıf → insan okuru için kısa etiket
CLASS_LABELS = {
    "i2c": "I2C", "spi": "SPI", "uart": "UART", "usb": "USB", "can": "CAN",
    "ethernet": "Ethernet", "clock": "Saat/Osilatör", "reset": "Reset",
    "pcie": "PCI/PCIe", "hdmi": "HDMI", "sata": "SATA", "lvds": "LVDS",
    "mipi": "MIPI (DSI/CSI)", "ddr": "DDR Bellek", "rf": "RF",
    "jtag": "JTAG / SWD", "interrupt": "Kesme", "enable": "Enable/Shutdown",
    "analog": "Analog / referans", "pwm": "PWM",
}

# Net sınıfına YAZILABİLECEK sınıflar: yalnız ``circuits.classify_net``in de
# üretebildikleri. Aşağı akıştaki modüller (buses, erc, critical, xjtag) bu
# sınıfları zaten tanır; tanımadığı bir sınıf yazmak iş kaybettirir.
_APPLICABLE = {"i2c", "spi", "uart", "usb", "can", "ethernet", "clock",
               "reset", "pcie", "hdmi", "sata", "lvds", "mipi", "ddr", "rf"}

# Pin ADI belirteci → sınıf. Kalıp değil SÖZLÜK: pin adları kısa ve
# standarttır, regex burada yanlış pozitif üretirdi ("PA5" içindeki "A5",
# "MTX" içindeki "TX" gibi). Belirteçler ad ayraçlarla bölünüp (PA9-USART1_TX
# → PA9, USART1, TX) sondaki rakamlar atılarak (USART1 → USART) aranır.
_NAME_TOKENS: dict[str, str] = {}


def _add_tokens(cls: str, *tokens: str) -> None:
    for t in tokens:
        _NAME_TOKENS[t] = cls


_add_tokens("i2c", "SCL", "SDA", "I2C", "SMBCLK", "SMBDAT", "SMBUS", "SMBALERT")
_add_tokens("spi", "MOSI", "MISO", "SCK", "SCLK", "NSS", "SSEL", "COPI", "CIPO",
            "SPI", "SDI", "SDO", "CS", "NCS", "SS")
_add_tokens("uart", "TX", "RX", "TXD", "RXD", "UART", "USART", "SIN", "SOUT",
            "RTS", "CTS", "NRTS", "NCTS", "RS232", "RS485")
_add_tokens("usb", "USB", "DP", "DM", "D+", "D-", "USBDP", "USBDM", "DPLUS",
            "DMINUS", "USBDPLUS", "USBDMINUS")
_add_tokens("can", "CANH", "CANL", "CANTX", "CANRX", "CAN", "CANRXD", "CANTXD")
_add_tokens("ethernet", "MDIO", "MDC", "RGMII", "RMII", "MII", "ETH", "TXEN",
            "RXDV", "CRS", "COL")
_add_tokens("clock", "XTAL", "XIN", "XOUT", "EXTAL", "OSC", "OSCIN", "OSCOUT",
            "CLK", "CLKIN", "CLKOUT", "MCLK", "REFCLK", "XTALIN", "XTALOUT")
_add_tokens("reset", "RST", "NRST", "RESET", "RESETN", "RSTN", "POR", "RESETB")
_add_tokens("jtag", "TCK", "TMS", "TDI", "TDO", "TRST", "NTRST", "RTCK",
            "SWDIO", "SWCLK", "SWO", "JTAG")
_add_tokens("interrupt", "INT", "IRQ", "NINT", "INTN", "INTB", "NMI", "ALERT",
            "ALRT")
_add_tokens("enable", "EN", "CE", "NCE", "SHDN", "NSHDN", "STBY", "PWDN",
            "NPWDN", "ENABLE")
_add_tokens("analog", "AIN", "AOUT", "VREF", "ADC", "DAC", "ADCIN", "VSENSE",
            "REFIN")
_add_tokens("pwm", "PWM")

# Pin GÖREVİ metninden sınıf (künye Türkçe/İngilizce yazılmış olabilir)
_FUNC_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\bi2c\b|smbus", re.I), "i2c"),
    (re.compile(r"\bspi\b", re.I), "spi"),
    (re.compile(r"\buart\b|\busart\b|seri port", re.I), "uart"),
    (re.compile(r"\busb\b", re.I), "usb"),
    (re.compile(r"\bcan\s*(veri|bus|hat)|\bcan\b.*(alıcı|verici)", re.I), "can"),
    (re.compile(r"ethernet|rgmii|rmii|\bmii\b", re.I), "ethernet"),
    (re.compile(r"jtag|\bswd\b", re.I), "jtag"),
    (re.compile(r"kristal|osilat|clock|saat (giriş|çıkış|sinyal)", re.I), "clock"),
    (re.compile(r"reset|sıfırla", re.I), "reset"),
    (re.compile(r"kesme|interrupt", re.I), "interrupt"),
    (re.compile(r"etkinle|enable|shutdown|kapatma ucu", re.I), "enable"),
    (re.compile(r"analog giriş|referans gerilim|\badc\b|\bdac\b", re.I), "analog"),
]

_SPLIT = re.compile(r"[^A-Za-z0-9+\-]+")
_TRAIL_DIGITS = re.compile(r"\d+$")
# net adının kendi sınıfı zaten kesinse dokunulmayan sınıflar
_SETTLED = {"power", "ground", "power_status"}
_MAX_PINS_PER_NET = 6      # kanıt listesi (JSON şişmesin)
_MAX_UNCONNECTED = 200


def _tokens(name: str | None) -> list[str]:
    """Pin adını aranabilir belirteçlere böler: ``PA9-USART1_TX`` →
    ``PA9, USART1, USART, TX``."""
    out: list[str] = []
    for raw in _SPLIT.split(str(name or "")):
        if not raw:
            continue
        tok = raw.upper()
        out.append(tok)
        stripped = _TRAIL_DIGITS.sub("", tok)
        if stripped and stripped != tok:
            out.append(stripped)
    # "D+" / "D-" ayraç bölmesinde kaybolmasın
    upper = str(name or "").upper()
    for special in ("D+", "D-"):
        if special in upper:
            out.append(special)
    return out


def classify_pin(pin: Pin) -> tuple[str, str, str] | None:
    """Pinin sinyal sınıfı → ``(sınıf, kaynak, kanıt belirteci)`` ya da None."""
    for tok in _tokens(pin.name):
        cls = _NAME_TOKENS.get(tok)
        if cls:
            return cls, "pin-adı", tok
    if pin.function:
        for pat, cls in _FUNC_PATTERNS:
            m = pat.search(pin.function)
            if m:
                return cls, "pin-görevi", m.group(0)
    return None


def _evidence(hits: list[dict]) -> str:
    parts = []
    for h in hits[:3]:
        label = f"{h['refdes']}.{h['pin']}"
        if h.get("name"):
            label += f" ({h['name']})"
        parts.append(label)
    tail = f" +{len(hits) - 3}" if len(hits) > 3 else ""
    return ", ".join(parts) + tail


def _best_class(hits: list[dict]) -> str:
    """En çok pinin işaret ettiği sınıf; eşitlikte pin ADI kanıtı kazanır."""
    score: dict[str, float] = {}
    for h in hits:
        w = 1.0 if h["source"] == "pin-adı" else 0.75
        score[h["class"]] = score.get(h["class"], 0.0) + w
    return max(sorted(score), key=lambda c: score[c])


def review_signals(board: Board) -> dict:
    """Entegre pin künyesinden net sınıflarını gözden geçirir.

    Yeniden çağrılabilir: LLM zenginleştirmesi pin adı/görevi doldurduktan
    sonra tekrar çalıştırılınca o turda gelen künyeler de değerlendirilir.
    """
    annotate_net_classes(board)

    per_net: dict[str, list[dict]] = {}
    unconnected: list[dict] = []
    for refdes in sorted(board.components):
        comp = board.components[refdes]
        if not is_ic(comp):
            continue
        for pin in comp.pins:
            hit = classify_pin(pin)
            if hit is None:
                continue
            cls, source, token = hit
            rec = {"refdes": refdes, "pin": pin.pin, "name": pin.name,
                   "function": pin.function, "class": cls, "source": source,
                   "token": token}
            if not pin.net:
                if len(unconnected) < _MAX_UNCONNECTED:
                    unconnected.append(rec)
                continue
            per_net.setdefault(pin.net, []).append(rec)

    found: list[dict] = []
    conflicts: list[dict] = []
    applied = 0
    for net_name in sorted(per_net):
        net = board.net(net_name)
        if net is None:
            continue
        hits = per_net[net_name]
        cls = _best_class(hits)
        current = net.net_class or "signal"
        if current in _SETTLED:
            continue                      # güç/toprak: elektriksel analizin işi
        if current == cls:
            continue                      # net adı zaten aynı şeyi söylüyor
        pins = [{k: h[k] for k in ("refdes", "pin", "name", "function")
                 if h.get(k) is not None} for h in hits[:_MAX_PINS_PER_NET]]
        if current != "signal":
            conflicts.append({
                "net": net_name, "net_class": current, "ic_class": cls,
                "label": CLASS_LABELS.get(cls, cls),
                "evidence": (f"net adı '{net_name}' → {current}; entegre pini "
                             f"{_evidence(hits)} → {CLASS_LABELS.get(cls, cls)}"),
                "pins": pins,
            })
            continue
        can_apply = cls in _APPLICABLE
        if can_apply:
            net.net_class = cls
            applied += 1
        found.append({
            "net": net_name, "class": cls,
            "label": CLASS_LABELS.get(cls, cls),
            "applied": can_apply,
            "source": hits[0]["source"],
            "evidence": (f"net adı sinyali ele vermiyor; {_evidence(hits)} "
                         f"→ {CLASS_LABELS.get(cls, cls)}"),
            "pins": pins,
            "note": None if can_apply else
                    ("bu sınıf net sınıfı olarak yazılmaz (aşağı akıştaki "
                     "analizler tanımıyor) — bulgu olarak raporlandı"),
        })

    eksik = netlistte_olmayan_pinler(board)

    by_class: dict[str, int] = {}
    for f in found:
        by_class[f["class"]] = by_class.get(f["class"], 0) + 1

    result = {
        "method": ("entegre pin künyesi (ad belirteci + görev metni) ile net "
                   "sınıfı gözden geçirmesi"),
        "found": found,
        "conflicts": conflicts,
        "unconnected_pins": unconnected,
        "netlistte_olmayan_pinler": eksik,
        "counts": {
            "found": len(found), "applied": applied,
            "reported_only": len(found) - applied,
            "conflicts": len(conflicts),
            "unconnected_pins": len(unconnected),
            "netlistte_olmayan_pin": sum(len(e["pinler"]) for e in eksik),
            "by_class": by_class,
        },
    }
    board.analysis["signal_review"] = result
    if applied:
        warn = (f"{applied} netin sınıfı net adından değil, bağlandığı "
                f"entegrenin pin künyesinden belirlendi (signal_review)")
        if warn not in board.warnings:
            board.warnings.append(warn)
    return result


def findings_for_nets(board: Board, nets) -> list[dict]:
    """Verilen netlere ait gözden kaçan sinyal bulguları (blok detayları için)."""
    review = board.analysis.get("signal_review") or {}
    wanted = set(nets)
    return [f for f in review.get("found", []) if f.get("net") in wanted]


def conflicts_for_nets(board: Board, nets) -> list[dict]:
    review = board.analysis.get("signal_review") or {}
    wanted = set(nets)
    return [c for c in review.get("conflicts", []) if c.get("net") in wanted]


def unconnected_for_members(board: Board, members) -> list[dict]:
    review = board.analysis.get("signal_review") or {}
    wanted = set(members)
    return [p for p in review.get("unconnected_pins", [])
            if p.get("refdes") in wanted]


def summarize(result: dict | None) -> str:
    """Sinyal gözden geçirmesini kısa metne çevirir (rapor/sohbet için)."""
    if not result:
        return "Sinyal gözden geçirmesi yok."
    c = result.get("counts") or {}
    lines = [f"Entegre pininden bulunan sinyal: {c.get('found', 0)} "
             f"({c.get('applied', 0)} net sınıfı düzeltildi) · çelişki: "
             f"{c.get('conflicts', 0)} · bağlanmamış sinyal ucu: "
             f"{c.get('unconnected_pins', 0)}"]
    for f in (result.get("found") or [])[:15]:
        lines.append(f"  · {f['net']} → {f['label']} ({f['evidence']})")
    for cf in (result.get("conflicts") or [])[:10]:
        lines.append(f"  ! {cf['net']}: {cf['evidence']}")
    return "\n".join(lines)


# ------------------------------------------------------------ netlistte olmayan pinler
HATA, UYARI, BILGI = "hata", "uyarı", "bilgi"
_NC_AD = re.compile(r"^(NC\d*|N/?C|DNC|NU|RSVD\w*|RESERVED)$", re.I)
_NC_METIN = re.compile(r"bağlantısız\s+pin|no\s+connect|not\s+connected|do\s+not\s+connect",
                       re.I)
_TOPRAK_AD = re.compile(r"^(A|D|P|S)?GND\w*$|^VSS\w*$|^(EP|PAD|EPAD|POWERPAD|THERMAL\w*)$", re.I)
_BOS_IZIN = re.compile(r"boş(?:ta)?\s*\)?\s*b[ıi]rak[ıi]labilir|açık(?:ta)?\s*b[ıi]rak[ıi]labilir|"
                       r"left\s+(?:open|floating)|can\s+be\s+left|kullan[ıi]lm[ıi]yorsa\s+boş|"
                       r"dahili\s+[\w\s()kΩ.]{0,30}pull|internal\s+pull|dahili\s+pull|"
                       r"(?:floating|boşta|açık)[^.;]{0,20}?b[ıi]rak[ıi]l(?:ır|abilir)\b", re.I)
_GEREKLI = re.compile(r"gerek|zorunlu|şart|must\b|required|bağlanmal[ıi]|takılmal[ıi]|"
                      r"yerleştirilmel[ıi]|her\s+zaman", re.I)
_PWM = re.compile(r"^(IN[HL]_?[A-C\d]?|PWM\w*|IN[A-C\d])$", re.I)
_CS = re.compile(r"^(N?S?CS\w*|NSS|SS|CS_?N|SSEL)$", re.I)
_CIKIS_TIP = {"output", "open_collector", "open_drain", "tri_state", "open_emitter"}
_KISA = 90


def _db_kaydi(board: Board, comp, db_ref: list) -> dict:
    """Entegrenin DOĞRULANMIŞ kaydı (birebir/alias, LLM değil): pin
    numarası kılıfa özgüdür, aile eşleşmesinden pin listesi alınmaz."""
    from .classify import ic_db_key
    key = ic_db_key(comp, board.have_bom) or ""
    if not key:
        return {}
    know = board.ic_knowledge.get(key) or {}
    if know:
        if know.get("matched_by", "birebir") not in ("birebir", "alias") or \
                str(know.get("knowledge_source", "")).endswith("llm"):
            return {}
        return know
    if not db_ref:
        try:
            from .knowledge.icdb import ICDatabase
            db_ref.append(ICDatabase())
        except Exception:  # noqa: BLE001 — veritabanı yoksa denetim yapılmaz
            db_ref.append(None)
    db = db_ref[0]
    rec = db.get(key) if db is not None else None
    if not rec or rec.get("matched_by") not in ("birebir", "alias") or \
            rec.get("source") == "llm":
        return {}
    return rec


def _db_pinleri(rec: dict) -> list[dict]:
    pins = [p for p in rec.get("pinler") or [] if isinstance(p, dict) and p.get("pin")]
    if pins:
        return pins
    from .knowledge.pinspec import normalize_pinout
    out = []
    for no, e in normalize_pinout(rec.get("pinout"), rec.get("electrical")).items():
        out.append({"pin": no, "ad": e.get("name"), "tip": e.get("type"),
                    "gorev": e.get("desc"), "baglanti": e.get("connection"),
                    "elektriksel": e.get("electrical")})
    return out


def _kisalt(t: str | None) -> str | None:
    t = " ".join(str(t or "").split())
    return t if len(t) <= _KISA else t[:_KISA - 1] + "…"


def _sinifla(e: dict, ozellikler: dict | None) -> dict | None:
    """DB pin kaydı → {sinif, seviye, islev?, not?} (NC için sinif "nc")."""
    from .dsnot import acik_sure, pin_ozellik_cumleleri
    from .pinrole import pin_rolu
    ad = str(e.get("ad") or "")
    tip = str(e.get("tip") or "").lower()
    metin = " ".join(str(e.get(k) or "") for k in ("gorev", "elektriksel", "baglanti", "notlar"))
    if tip == "no_connect" or _NC_AD.match(ad.strip()) or _NC_METIN.search(str(e.get("gorev") or "")):
        return {"sinif": "nc"}
    kok = re.sub(r"\([^)]*\)", "", ad).strip()
    if tip in ("power_in", "power") or _TOPRAK_AD.match(kok):
        if _TOPRAK_AD.match(kok):
            return {"sinif": "toprak_eksik", "seviye": HATA, "islev": "toprak"}
        return {"sinif": "besleme_eksik", "seviye": HATA, "islev": "besleme"}
    if tip == "power_out":
        gerekli = bool(_GEREKLI.search(metin))
        return {"sinif": "ic_besleme_cikisi", "seviye": HATA if gerekli else UYARI,
                "islev": "dahili regülatör/besleme çıkışı"}
    if tip in _CIKIS_TIP:
        return {"sinif": "kullanilmayan_cikis", "seviye": BILGI}
    acik = acik_sure([e.get("gorev"), e.get("elektriksel"), e.get("baglanti")]
                     + pin_ozellik_cumleleri(ozellikler, ad))
    if acik or _BOS_IZIN.search(metin):
        out = {"sinif": "bos_birakilabilir", "seviye": BILGI}
        if acik:
            from .dsnot import fmt_sure
            out["not"] = (f"veri sayfası: boşta → {fmt_sure(acik['deger_s'])}"
                          + (f" ({fmt_sure(acik['aralik_s'][0])}–{fmt_sure(acik['aralik_s'][1])})"
                             if acik.get("aralik_s") else ""))
        else:
            out["not"] = "veri sayfası boş bırakmaya izin veriyor (dahili çekme/kullanılmıyorsa)"
        return out
    if tip == "input":
        rol = pin_rolu(ad, e.get("gorev"))
        gorev = str(e.get("gorev") or "")
        islev = None
        if _PWM.match(kok) or re.search(r"\bPWM\b", gorev):
            islev = "PWM girişi"
        elif _CS.match(kok) or re.search(r"chip\s*select|çip\s*seç", gorev, re.I):
            islev = "chip-select girişi"
        elif rol in ("enable", "reset", "uvlo"):
            islev = {"enable": "etkinleştirme girişi", "reset": "reset girişi",
                     "uvlo": "eşik/izleme girişi"}[rol]
        return {"sinif": "yuzer_giris", "seviye": HATA if islev else UYARI,
                **({"islev": islev} if islev else {})}
    if _GEREKLI.search(str(e.get("baglanti") or "")) or \
            re.search(r"[RC][A-Z_]{1,10}\s*:", str(e.get("baglanti") or "")):
        return {"sinif": "baglanti_gerekli", "seviye": UYARI}
    return {"sinif": "belirsiz", "seviye": BILGI}


def netlistte_olmayan_pinler(board: Board) -> list[dict]:
    """IC veritabanı pin listesinde olup netlistte hiç geçmeyen pinler.

    Pin NUMARASI ancak netlist adlarıyla tutarlıysa (aynı numarada aynı ad,
    ≥%80) kullanılır; değilse (farklı kılıf) yalnız ADA bakılır. Sonuç her
    entegre için kapsama (netlistteki pin / veritabanındaki pin) ve güven
    taşır: kapsama düşükse netlist kısmi olabilir — "netlistte yok" kart
    üzerinde bağlı olmadığı anlamına gelmeyebilir."""
    from .knowledge.pinspec import ad_anahtarlari, ad_uyumlu
    out: list[dict] = []
    db_ref: list = []
    for refdes in sorted(board.components):
        comp = board.components[refdes]
        if not is_ic(comp) or not comp.populated:
            continue
        rec = _db_kaydi(board, comp, db_ref)
        dbp = _db_pinleri(rec) if rec else []
        if not dbp:
            continue
        db_ad = {str(p["pin"]): p.get("ad") for p in dbp}
        adli = [p for p in comp.pins if p.name and str(p.pin) in db_ad]
        uyan = sum(1 for p in adli if ad_uyumlu(p.name, db_ad[str(p.pin)]))
        numara_tutarli = not adli or uyan >= 0.8 * len(adli)
        nl_no = {str(p.pin) for p in comp.pins}
        nl_adlar = {k for p in comp.pins for k in ad_anahtarlari(p.name)}
        ts = rec.get("teknik_ozellikler") if isinstance(rec.get("teknik_ozellikler"), dict) else None
        pinler, nc = [], 0
        for e in dbp:
            no = str(e["pin"])
            if numara_tutarli and no in nl_no:
                continue
            # adıyla netlistte olan pin (numarası farklı kılıftan olsa da) vardır
            if set(ad_anahtarlari(e.get("ad"))) & nl_adlar:
                continue
            s = _sinifla(e, ts)
            if s is None:
                continue
            if s["sinif"] == "nc":
                nc += 1
                continue
            kayit = {"pin": no if numara_tutarli else None, "ad": e.get("ad"),
                     "tip": e.get("tip"), **s}
            if s["seviye"] in (HATA, UYARI):
                kayit["beklenen"] = _kisalt(e.get("baglanti") or e.get("gorev"))
            pinler.append({k: v for k, v in kayit.items() if v is not None})
        if not pinler:
            continue
        toplam = len({str(p["pin"]) for p in dbp})
        var = toplam - len(pinler) - nc
        kapsama = round(var / toplam, 2) if toplam else None
        guven = "orta" if (kapsama or 0) >= 0.5 else "düşük"
        sayim: dict[str, int] = {}
        for p in pinler:
            sayim[p["seviye"]] = sayim.get(p["seviye"], 0) + 1
        out.append({"refdes": refdes, "parca": rec.get("part_number") or comp.manufacturer_pn,
                    "netlistte_pin": var, "veritabaninda_pin": toplam, "kapsama": kapsama,
                    "guven": guven, "numara_eslesmesi": numara_tutarli,
                    **({"nc_pin": nc} if nc else {}),
                    "sayim": sayim, "pinler": pinler})
    return out
