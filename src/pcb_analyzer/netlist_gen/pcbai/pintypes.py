"""Pin elektriksel tipi (``pintype``) doldurma — kaynakta yoksa çıkarım.

``pintype`` alanını **yalnız KiCad netlist'i** taşır (``(pintype "power_in")``).
ODB++ / Telesis / Protel / PDF şematik kaynaklarında böyle bir alan YOKTUR;
bu yüzden o kartlarda JSON'da ``"pintype": null`` görünür. Bu modül alanı
deterministik olarak, kanıta dayanarak doldurur.

Kaynak sırası (üstteki kazanır, tümü ``pintype_source`` ile işaretlenir):

1. **parser**   — netlist'ten geldiyse ASLA dokunulmaz.
2. **ic-db**    — yerel IC bilgi veritabanı ``electrical.pins.<no>.type``.
3. **ic-db**    — ``electrical.supply[].pins`` → ``power_in``,
   ``electrical.ground_pins`` → ``power_in`` (toprak da bir besleme girişidir).
4. **pin-adı**  — yalnız entegrelerde: ``VDD/VCC/VSS/GND/VIN`` → ``power_in``,
   ``VOUT/SW/VREG`` → ``power_out``.
5. **net-sınıfı** — entegrenin ``ground`` sınıfı bir nete bağlı pini →
   ``power_in``.
6. **pasif**    — R/C/L/FB/D/LED/kristal/sigorta/test noktası → ``passive``.

Bilinmiyorsa BOŞ bırakılır. ``input``/``output``/``bidirectional`` gibi yön
bildiren tipler **yalnız veritabanı kaydından** yazılır: pin adından yön
tahmini ERC'de sahte "çıkış-çıkış çakışması" üretebilirdi.
"""
from __future__ import annotations

import re

from .classify import ic_db_key, is_ic
from .model import Board

# KiCad sözlüğü — DB kayıtlarındaki serbest metin buna eşlenir
_CANON = {
    "input": "input", "in": "input", "giris": "input", "giriş": "input",
    "output": "output", "out": "output", "cikis": "output", "çıkış": "output",
    "bidirectional": "bidirectional", "bidir": "bidirectional",
    "io": "bidirectional", "i/o": "bidirectional", "inout": "bidirectional",
    "tri_state": "tri_state", "tristate": "tri_state",
    "open_collector": "open_collector", "od": "open_collector",
    "open_drain": "open_collector", "open_emitter": "open_emitter",
    "passive": "passive", "pasif": "passive",
    "power_in": "power_in", "power": "power_in", "supply": "power_in",
    "besleme": "power_in", "ground": "power_in", "gnd": "power_in",
    "toprak": "power_in",
    "power_out": "power_out", "supply_out": "power_out",
    "no_connect": "no_connect", "nc": "no_connect",
    "unspecified": "unspecified", "free": "free",
    "analog": "unspecified",
}

# pin ADINDAN güç/toprak tanıma (yön bildirmez → ERC'yi yanıltmaz)
_NAME_PWR_IN = re.compile(
    r"^(?:A?V(?:CC|DD|SS|EE|BAT|IN|DDA?|CCA?|DDIO|CCIO|DDQ|PP|S)"
    r"|[AD]?GND|GND[A-Z0-9_]*|VSS[A-Z0-9_]*|PGND|EPAD|EP|VBUS|VDD_?\w*)"
    r"(?:[_\-]?\d*)$", re.I)
_NAME_PWR_OUT = re.compile(
    r"^(?:VOUT\w*|V_?O\d?|SW|SWITCH|VREG\w*|LDO_?OUT|VCORE_?OUT)$", re.I)

# pinleri elektriksel olarak "passive" kabul edilen parça tipleri
_PASSIVE_TYPES = {
    "Resistor", "ResistorNetwork", "Capacitor", "Inductor", "FerriteBead",
    "Crystal", "Fuse", "TestPoint", "Diode", "LED", "Transformer",
    "Switch", "Relay", "MountingHole", "Antenna",
}


def canon_pintype(text: str | None) -> str | None:
    """Serbest metni KiCad pin tipi sözlüğüne eşler (tanınmazsa None)."""
    if not text:
        return None
    key = str(text).strip().lower().replace(" ", "_").replace("-", "_")
    return _CANON.get(key) or _CANON.get(key.replace("_", ""))


def pintype_from_name(name: str | None) -> str | None:
    """Pin ADINDAN güç/toprak tipi (yalnız besleme pinleri; yoksa None)."""
    if not name:
        return None
    n = str(name).strip()
    if _NAME_PWR_OUT.match(n):
        return "power_out"
    if _NAME_PWR_IN.match(n):
        return "power_in"
    return None


def db_pin_types(rec: dict | None) -> dict:
    """DB kaydından ``pin no → pintype`` tablosu.

    İki kaynak: ``pinout`` künyesindeki ``type`` alanı ve ``electrical``
    bloğu. Çelişirse ``electrical`` kazanır (datasheet'ten elle girilen kesin
    değer).
    """
    out: dict[str, str] = {}
    from .knowledge.pinspec import normalize_pinout
    for pin, entry in normalize_pinout((rec or {}).get("pinout"),
                                       (rec or {}).get("electrical")).items():
        if entry.get("type"):
            out[str(pin)] = entry["type"]
    elec = (rec or {}).get("electrical") or {}
    for pin, spec in (elec.get("pins") or {}).items():
        if isinstance(spec, dict):
            pt = canon_pintype(spec.get("type"))
            if pt:
                out[str(pin)] = pt
    for rail in (elec.get("supply") or []):
        if isinstance(rail, dict):
            for pin in (rail.get("pins") or []):
                out.setdefault(str(pin), "power_in")
    for pin in (elec.get("ground_pins") or []):
        out.setdefault(str(pin), "power_in")
    return out


def db_rail_pins(rec: dict | None) -> set:
    """YALNIZ rail listesinden (``supply``/``ground_pins``) gelen pin NUMARALARI.

    Bu numaralar bir ad taşımaz: kayıt "5 numara beslemedir" der, "5 numaranın
    adı VDD'dir" demez. Bu yüzden kılıf/varyant farkında doğrulanamazlar ve
    pinin KENDİ adıyla desteklenmeleri gerekir (bkz. ``fill_pin_types``).
    """
    elec = (rec or {}).get("electrical") or {}
    adli = set()
    from .knowledge.pinspec import normalize_pinout
    for pin, entry in normalize_pinout((rec or {}).get("pinout"),
                                       elec).items():
        if entry.get("name") or entry.get("type"):
            adli.add(str(pin))
    for pin, spec in (elec.get("pins") or {}).items():
        if isinstance(spec, dict) and spec.get("type"):
            adli.add(str(pin))

    ray = set()
    for rail in (elec.get("supply") or []):
        if isinstance(rail, dict):
            ray.update(str(p) for p in (rail.get("pins") or []))
    ray.update(str(p) for p in (elec.get("ground_pins") or []))
    return ray - adli


# Ray (besleme/toprak) adı sözcükleri. Pin ADI bunlardan birini içermiyorsa o
# pin bir ray pini DEĞİLDİR — "CLKOUT", "DP", "PA0", "SCL" gibi.
_RAIL_WORDS = ("VCC", "VDD", "VSS", "VEE", "VBAT", "VIN", "VOUT", "VBUS",
               "VPP", "VDDA", "VDDQ", "VCORE", "GND", "AGND", "DGND", "PGND",
               "EPAD", "VL", "VN", "VP", "PWR", "POWER", "SUPPLY", "RAIL")


def name_looks_like_rail(name: str | None) -> bool:
    """Pin ADI bir besleme/toprak rail’ini anlatıyor mu?

    Kapsayıcı davranır: ``VCCINT``, ``AVDD33``, ``VDDIO_1``, ``GND_A`` hepsi
    rail sayılır. Amaç rail adlarını eksiksiz tanımak değil, rail OLMADIĞI açık
    olan adları (CLKOUT, SDA, PA0) ayırmaktır.
    """
    if not name:
        return False
    n = str(name).strip().upper().lstrip("~!/#")
    if not n:
        return False
    if any(w in n for w in _RAIL_WORDS):
        return True
    # "V33", "V5", "V1P8" gibi gerilim adları
    return bool(re.match(r"^A?V[\d_.]", n))


def _record_for(board: Board, comp, icdb):
    """Parçanın bilgi kaydı — önce ``board.ic_knowledge``, sonra IC DB.

    ENTEGREDE anahtar tektir: BOM'daki üretici parça numarası
    (:func:`classify.ic_db_key`). Kurum içi parça numarası ya da ``value``
    yedek anahtar olarak denenmez — pin adı/görevi yanlış kayıttan gelmesin.
    Pasif/ayrık parçalar bu kısıtın dışındadır: onlarda eşleşme zaten AİLE
    seri öneki iledir ve value alanı ("100nF") gerçek kimliğin parçasıdır.
    """
    if is_ic(comp):
        keys = (ic_db_key(comp, board.have_bom),)
    else:
        keys = (comp.manufacturer_pn, comp.part_number, comp.value)
    for key in keys:
        if not key:
            continue
        rec = board.ic_knowledge.get(key)
        if rec:
            return rec
    if icdb is None:
        return None
    for key in keys:
        if key:
            rec = icdb.get(key)
            if rec:
                return rec
    return None


def _open_icdb(icdb=None):
    """Verilmediyse IC bilgi veritabanını açar (açılamazsa None)."""
    if icdb is not None:
        return icdb
    try:
        from .knowledge.icdb import ICDatabase
        return ICDatabase()
    except Exception:          # noqa: BLE001 — DB yoksa çıkarım yine çalışır
        return None


def fill_pin_identity(board: Board, icdb=None) -> dict:
    """Pin ADI ve GÖREVİNİ IC bilgi künyesinden (``pinout``) doldurur.

    Netlist yalnız pin numarası + net taşır; pinin adı ("SCL") ve görevi
    ("I2C saat girişi; hatta pull-up gerekir") bilgi katmanından gelir.

    **Eşleştirme sırası önemlidir.** Netlist pin ADI taşıyorsa künye ADA göre
    eşlenir; pin NUMARASI kılıfa göre değişir (aynı parçanın QFN/TSSOP
    varyantı) ve numaraya körü körüne güvenmek bir pinin görevini başka pine
    yazar. Ad taşımayan pinlerde (Telesis/ODB++ tipi kaynak) numara kullanılır.
    Kaynaktan gelen ad hiçbir durumda EZİLMEZ.

    Yeniden çağrılabilir: LLM zenginleştirmesinden sonra tekrar çalıştırılır →
    o turda gelen künyeler de işlenir.

    Dönüş: ``{"names", "functions", "types", "electrical", "connection"}``
    """
    from .knowledge.pinspec import ad_anahtarlari, ad_indeksi, normalize_pinout

    icdb = _open_icdb(icdb)
    named = described = typed = elektriksel = baglanti = 0
    for comp in board.components.values():
        rec = _record_for(board, comp, icdb)
        entries = normalize_pinout((rec or {}).get("pinout"),
                                   (rec or {}).get("electrical"))
        if not entries:
            continue
        by_name = ad_indeksi((e.get("name"), e) for e in entries.values())
        for pin in comp.pins:
            if pin.name:
                # ad var: yalnız ADI tutan künye kaydı kullanılır (kılıf farkı
                # yüzünden yanlış pine görev yazılmasın)
                entry = next((by_name[k] for k in ad_anahtarlari(pin.name)
                              if k in by_name), None)
            else:
                entry = entries.get(str(pin.pin))
            if not entry:
                continue
            if not pin.name and entry.get("name"):
                pin.name = entry["name"]
                named += 1
            if not pin.function and entry.get("desc"):
                pin.function = entry["desc"]
                described += 1
            if not pin.pintype and entry.get("type"):
                pin.pintype = entry["type"]
                comp.extra.setdefault("pintype_source", "ic-db")
                typed += 1
            # veri sayfası sınırı + önerilen bağlantı: kartın gerçeğini
            # (net/voltage) değiştirmez, onun YANINDA durur
            if not pin.electrical and entry.get("electrical"):
                pin.electrical = entry["electrical"]
                elektriksel += 1
            if not pin.connection and entry.get("connection"):
                pin.connection = entry["connection"]
                baglanti += 1
    result = {"names": named, "functions": described, "types": typed,
              "electrical": elektriksel, "connection": baglanti}
    board.analysis["pin_identity"] = result
    return result


def fill_pin_types(board: Board, icdb=None) -> dict:
    """Boş ``Pin.pintype`` alanlarını deterministik olarak doldurur.

    Önce pin künyesi (ad/görev/tip) işlenir, sonra kalan boş tipler çıkarımla
    doldurulur. Parser'dan gelen değerlere DOKUNULMAZ. Dönüş:
    ``{"filled": n, "by_source": {...}, "coverage": 0.0-1.0}``
    """
    from .knowledge.pinspec import ad_uyumlu, normalize_pinout

    icdb = _open_icdb(icdb)
    identity = fill_pin_identity(board, icdb)

    by_source: dict[str, int] = {}
    filled = total = from_parser = celisen = 0

    for comp in board.components.values():
        rec = _record_for(board, comp, icdb)
        db_types = db_pin_types(rec)
        # Yalnız ray listesinden gelen (adı olmayan) pin numaraları
        rail_only = db_rail_pins(rec)
        # DB'deki pin numarası → adı: numaraya göre tip yazmadan önce aynı pin
        # mi diye bakmak için (bkz. aşağıdaki kılıf farkı notu)
        db_names = {pin: e.get("name")
                    for pin, e in normalize_pinout((rec or {}).get("pinout"),
                                                   (rec or {}).get("electrical")).items()
                    if e.get("name")}
        ic = is_ic(comp)
        passive_default = (comp.type in _PASSIVE_TYPES) and not ic
        for pin in comp.pins:
            total += 1
            if pin.pintype:                      # 1) kaynaktan geldi
                from_parser += 1
                continue
            pt = source = None
            if db_types:                         # 2-3) veritabanı
                pt = db_types.get(str(pin.pin))
                source = "ic-db"
                # Kılıf farkı: pinin kendi adı, DB'de AYNI NUMARADAKİ pinin
                # adıyla çelişiyorsa numara başka bir kılıfa aittir. Tipi
                # körü körüne yazmak CP2102N'nin "DP" veri pinini "VBUS"
                # sanıp power_in yapıyordu; LTspice üreteci de o pine besleme
                # akımı arıyordu.
                if pt is not None and pin.name:
                    db_name = db_names.get(str(pin.pin))
                    if db_name and not ad_uyumlu(pin.name, db_name):
                        pt = None
                    # Ray listesinden gelen numaralarda karşılaştıracak AD
                    # yoktur ("5 numara beslemedir" der, adını söylemez).
                    # Pinin kendi adı rayı anlatmıyorsa numara başka bir
                    # kılıfa aittir: "CLKOUT" pini power_in yazılıyordu.
                    elif str(pin.pin) in rail_only \
                            and not name_looks_like_rail(pin.name):
                        pt = None
                        celisen += 1
            if pt is None and ic:                # 4) pin adı (yalnız IC)
                pt = pintype_from_name(pin.name)
                source = "pin-adı"
            if pt is None and ic and pin.net:    # 5) net sınıfı: toprak
                net = board.nets.get(pin.net)
                # Pinin ADI rayı anlatmıyorsa net sınıfı tek başına yetmez:
                # toprağa çekilmiş bir ÇIKIŞ pini besleme girişi değildir.
                if net is not None and net.net_class == "ground" \
                        and (not pin.name or name_looks_like_rail(pin.name)):
                    pt, source = "power_in", "net-sınıfı"
            if pt is None and passive_default:   # 6) pasif parça
                pt, source = "passive", "pasif-parça"
            if pt is None:
                continue
            pin.pintype = pt
            comp.extra.setdefault("pintype_source", source)
            by_source[source] = by_source.get(source, 0) + 1
            filled += 1

    # künyeden yazılan tipler yukarıdaki döngüde "kaynaktan geldi" sayıldı;
    # onları doğru kovaya taşı (kaynak: ic-db)
    if identity["types"]:
        from_parser -= identity["types"]
        filled += identity["types"]
        by_source["ic-db"] = by_source.get("ic-db", 0) + identity["types"]

    known = from_parser + filled
    result = {"filled": filled, "from_parser": from_parser,
              "total_pins": total, "by_source": by_source,
              # pinin ADI, numaradan gelen "ray pini" iddiasıyla çeliştiği
              # için yazılmayan tip sayısı (kılıf/varyant farkı belirtisi)
              "name_conflict_skipped": celisen,
              # IC bilgi künyesinden doldurulan pin adı / görev sayısı
              "names_filled": identity["names"],
              "functions_filled": identity["functions"],
              "coverage": round(known / total, 4) if total else 0.0}
    board.analysis["pintype_fill"] = result
    if filled and not from_parser:
        board.warnings.append(
            f"Kaynak dosyada pin tipi yok — {filled} pinin tipi çıkarımla "
            f"dolduruldu (kaynak: {', '.join(sorted(by_source))}); yön bildiren "
            f"tipler yalnız IC veritabanı kaydından yazıldı")
    return result
