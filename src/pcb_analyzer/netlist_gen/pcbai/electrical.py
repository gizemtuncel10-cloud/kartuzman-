"""Elektriksel devre analizi — IC bilgi veritabanındaki "kaç V / kaç mA"
verisini kartın gerçek bağlantılarıyla birleştirir (devre analizi Faz 8).

Bu modül, deterministik analizin en somut katmanıdır: veritabanı kaydı olan her
entegre için

* **besleme gerilimi uyumu** — entegrenin VDD pini hangi rail’e bağlı, o rail’in
  gerilimi datasheet aralığında mı (``v_min``-``v_max``)? Aralık dışıysa kart
  yanma riski taşır; en değerli bulgu budur.
* **akım bütçesi** — her rail’in tüketicilerinin tipik/azami akımı toplanır,
  rail’i üreten regülatörün kapasitesiyle karşılaştırılır (kapasite DB'de
  ``i_out_max_ma`` ile verilir) → doluluk oranı ve aşım uyarısı.
* **pin seviyesi sınırlar** — açık kolektör/open-drain çıkışta pull-up var mı,
  bir pinin ``v_max``ını aşan rail’e bağlanmış mı, pin akım sınırı.

Besleme ucunun kartta hangi nete gittiği üç kademede bulunur: (1) kayıttaki
pin numarası, (2) netlistteki pin ADI (``pinfunction``) ile rail adının birebir
eşleşmesi — pin numarası kılıfa göre değişir, pin adı değişmez, (3) parça tek
bir güç rail’ine bağlıysa ve kayıtta tek besleme ucu varsa çıkarım. Hangi
kademenin kullanıldığı ``supplies[].pin_source`` ile belirtilir.

İlke: **veri yoksa kontrol yapılmaz.** Veritabanında elektriksel blok
bulunmayan entegre sessizce atlanır (``coverage`` alanında raporlanır) —
uydurma değer üretilmez.

Çıktı: ``board.analysis["electrical"]`` → board JSON ``electrical`` bölümü.
"""
from __future__ import annotations

import re

from .circuits import annotate_net_classes
from .classify import is_ic, part_key
from .knowledge.icdb import pin_electrical, supply_rails
from .model import Board, Component
from .pintypes import name_looks_like_rail
from .power import parse_voltage
from .topology import parse_r

# gerilim karşılaştırmasında tolerans (ray adı nominal, datasheet kesin)
_V_TOL = 0.06          # %6 — 3.3 V rayda 3.14-3.50 V arası kabul
# pull-up sayılan azami direnç (open-drain hat için)
_PULLUP_MAX_OHM = 100_000.0


def _rail_voltage(board: Board, net_name: str,
                  power_tree: dict | None) -> float | None:
    """Rail’in nominal gerilimi: önce güç ağacı, sonra net adı."""
    if power_tree:
        for rail in power_tree.get("rails") or []:
            if rail.get("net") == net_name and rail.get("voltage") is not None:
                return rail["voltage"]
    return parse_voltage(net_name)


def _cmp_voltage(volt: float, vmin: float | None, vmax: float | None
                 ) -> tuple[bool, bool, str | None]:
    """Rail gerilimini datasheet sınırlarıyla karşılaştırır → (düşük, aşım, not).

    İki incelik:

    * Tolerans **genlik** üzerinden uygulanır (``vmin - |vmin|*tol``); aksi
      halde negatif sınırlarda tolerans ters yöne açılır ve -20 V sınırlı bir
      parçada -19 V "düşük" sayılırdı.
    * Rail negatif ama veritabanı sınırları pozitifse (kayıtlar negatif
      beslemeyi çoğu zaman GENLİK olarak yazar: "4.5-5.5 V"), karşılaştırma
      genlikle yapılır ve durum notta belirtilir — uydurma "düşük gerilim"
      uyarısı üretilmez.
    """
    bounds = [b for b in (vmin, vmax) if b is not None]
    note = None
    v = volt
    if volt < 0 and bounds and all(b >= 0 for b in bounds):
        v = abs(volt)
        note = "negatif rail; veritabanı sınırı genlik kabul edilip karşılaştırıldı"
    low = vmin is not None and v < vmin - abs(vmin) * _V_TOL
    high = vmax is not None and v > vmax + abs(vmax) * _V_TOL
    return low, high, note


def _pin_name_of(comp: Component, pin: str) -> str | None:
    for p in comp.pins:
        if str(p.pin) == str(pin):
            return p.name
    return None


def _net_of_pin(comp: Component, pin: str) -> str | None:
    for p in comp.pins:
        if str(p.pin) == str(pin):
            return p.net
    return None


def _rail_token(name: str | None) -> str | None:
    """Veritabanı rail adını eşleştirilebilir bir simgeye indirger.

    ``"VDDA (analog)"`` → ``VDDA``, ``"VCC (lojik)"`` → ``VCC``,
    ``"VMOT (motor)"`` → ``VMOT``. Açıklama parantezi ve boşluk atılır.
    """
    if not name:
        return None
    tok = str(name).split("(")[0].strip().upper()
    return tok or None


def _pin_name_token(name: str | None) -> str | None:
    """Netlistteki pin adını rail simgesiyle karşılaştırılabilir hale getirir.

    ``VDD_1``/``VDD1``/``VDD-2`` gibi numaralı kopyalar aynı rail’e aittir →
    hepsi ``VDD`` olur. ``VDDA`` ayrı bir rail’dir, sadeleştirilmez.
    """
    if not name:
        return None
    tok = str(name).strip().upper()
    tok = re.sub(r"[_\-]?\d+$", "", tok)
    return tok or None


def _pins_by_name(comp: Component, rail_name: str | None) -> list[str]:
    """Rail adıyla AYNI ada sahip pinlerin numaraları (netlist pinfunction).

    Pin numarası kılıfa göre değişir, pin adı değişmez — kaydında pin numarası
    olmayan (ya da başka kılıfa ait numara yazılmış) parçalarda besleme ucunu
    bulmanın güvenilir yolu budur. Eş anlamlı sayılan ad yoktur: ``VCC`` ile
    ``VDD`` eşleştirilmez, tahmin üretilmez.
    """
    tok = _rail_token(rail_name)
    if not tok:
        return []
    return [str(p.pin) for p in comp.pins if _pin_name_token(p.name) == tok]


def _has_pullup(board: Board, net_name: str, power_nets: set[str]) -> bool:
    """Nette güç rail’ine giden bir direnç (≤100k) var mı?"""
    net = board.net(net_name)
    if net is None:
        return False
    for refdes, _pin in net.connections:
        comp = board.component(refdes)
        if comp is None or comp.type != "Resistor" or not comp.populated:
            continue      # dizilmeyen (DNP) direnç pull-up değildir
        r = parse_r(comp.value)
        if r is not None and r > _PULLUP_MAX_OHM:
            continue
        others = {p.net for p in comp.pins if p.net and p.net != net_name}
        if others & power_nets:
            return True
    return False


def _knowledge_for(board: Board, comp: Component, icdb) -> dict | None:
    """Parçanın bilgi kaydı — veri kalitesi / tasarım doğrulama / arıza
    bağlamıyla AYNI arama (``railvolt.ic_kaydi``: BOM üretici PN'i, IC
    veritabanında yalnız birebir/alias eşleşme). Kayıt yoksa None."""
    from .railvolt import ic_kaydi
    return ic_kaydi(board, comp, icdb) or None


# ------------------------------------------------ IC kaydı metninden sayılar
#: "1.0 mA", "45 µA", "1.5 A" — birimi açık sayı (birimsiz sayı ALINMAZ)
_AKIM_SAYI = r"(\d+(?:[.,]\d+)?)\s*(mA|µA|μA|uA|nA|A)(?![a-zA-Z])"
_AKIM_TIP = re.compile(r"(?:tipik|typ(?:ical)?\.?)\s*:?\s*" + _AKIM_SAYI + "|"
                       + _AKIM_SAYI + r"\s*\((?:tipik|typ)", re.I)
_AKIM_MAX = re.compile(r"(?:maks(?:imum|\.)?|azami|max(?:imum|\.)?|en çok)\s*:?\s*"
                       + _AKIM_SAYI + "|" + _AKIM_SAYI
                       + r"\s*\((?:maks|azami|max)", re.I)
_AKIM_HER = re.compile(_AKIM_SAYI)
_ARALIK = re.compile(r"\d\s*(?:–|-|ile|to)\s*\d")
_CARPAN_MA = {"ma": 1.0, "µa": 1e-3, "μa": 1e-3, "ua": 1e-3, "na": 1e-6, "a": 1e3}

_AKIM_ANAHTAR = re.compile(r"sükunet|quiescent|aktif akım|besleme akımı|supply current|"
                           r"gnd pin akımı|ground current|çalışma akımı|operating current|"
                           r"\bI_?(?:DD|CC|Q)\b", re.I)
_AKIM_DISLA = re.compile(r"shutdown|kapanma|kapalı|uyku|sleep|power[- ]?down|kısa devre|"
                         r"short|sınır|limit|çıkış akımı|output current|sink|pin başına", re.I)


def _ma(m) -> float | None:
    g = [x for x in m.groups() if x is not None]
    if len(g) < 2:
        return None
    return float(g[0].replace(",", ".")) * _CARPAN_MA[g[1].lower()]


def _ozellikler(info: dict) -> list[tuple[str, str]]:
    """IC kaydının teknik özellik satırları (anahtar, değer) — tekrarsız."""
    out, gorulen = [], set()
    for alan in ("teknik_ozellikler", "key_specs"):
        d = info.get(alan)
        if not isinstance(d, dict):
            continue
        for k, v in d.items():
            if k not in gorulen and isinstance(v, (str, int, float)):
                gorulen.add(k)
                out.append((str(k), str(v)))
    return out


def _etkin_anahtar(k: str) -> str:
    """'Standby akımı ve Aktif akım · Aktif akım' → 'Aktif akım' (alt başlık)."""
    return k.split("·")[-1].strip()


def metin_akimi(info: dict | None) -> dict | None:
    """IC kaydının metin alanlarından besleme / sükunet akımı (mA).

    Muhafazakâr: yalnız anahtarı açıkça aktif/sükunet/besleme akımı diyen
    satır; kapanma/bekleme/çıkış akımı satırları alınmaz. Değerin ilk
    cümlesindeki (";" öncesi) birimi yazılı "tipik X" / "maks. Y" sayıları
    okunur; işaretsiz TEK sayı tipik sayılır, aralık ("2–10 mA") ve birden
    çok raylı değer ("VDD: … · VDDA: …") okunmaz. Dönüş {i_typ_ma, i_max_ma,
    kaynak} ya da None.
    """
    for k, v in _ozellikler(info or {}):
        ek = _etkin_anahtar(k)
        if not _AKIM_ANAHTAR.search(ek) or _AKIM_DISLA.search(ek):
            continue
        if re.search(r"standby|bekleme", ek, re.I) and \
                not re.search(r"quiescent|sükunet", ek, re.I):
            continue
        if "·" in v:
            continue
        seg = v.split(";")[0]
        mt, mm = _AKIM_TIP.search(seg), _AKIM_MAX.search(seg)
        typ = _ma(mt) if mt else None
        mx = _ma(mm) if mm else None
        if typ is None and mx is None:
            hep = _AKIM_HER.findall(seg)
            if len(hep) != 1 or _ARALIK.search(seg):
                continue
            typ = float(hep[0][0].replace(",", ".")) * _CARPAN_MA[hep[0][1].lower()]
        return {"i_typ_ma": typ, "i_max_ma": mx, "kaynak": f"IC kaydı: {ek}"}
    return None


_V_SAYI = re.compile(r"(\d+(?:[.,]\d+)?)\s*V(?![a-zA-Z])")


def dropout(info: dict | None) -> dict | None:
    """Regülatörün düşüm (dropout) gerilimi: yapısal ``electrical.dropout_v``
    tipik; metindeki ("Dropout", "Düşüm Gerilimi") en büyük gerilim en kötü
    durum (``dropout_max_v``) — ikisi de IC kaydından, uydurma yok."""
    info = info or {}
    elec = info.get("electrical") if isinstance(info.get("electrical"), dict) else {}
    typ = elec.get("dropout_v") if isinstance(elec.get("dropout_v"), (int, float)) else None
    mx = None
    for k, v in _ozellikler(info):
        if not re.search(r"dropout|düşüm", _etkin_anahtar(k), re.I):
            continue
        seg = v.split(";")[0]
        sayi = [float(x.replace(",", ".")) for x in _V_SAYI.findall(seg)]
        if not sayi:
            continue
        m = re.search(r"(?:tipik|typ)\.?\s*(\d+(?:[.,]\d+)?)\s*V", seg, re.I)
        if typ is None:
            typ = float(m.group(1).replace(",", ".")) if m else sayi[0]
        mx = max(sayi)
        break
    if typ is None:
        return None
    out = {"dropout_v": float(typ)}
    if mx is not None and mx > typ:
        out["dropout_max_v"] = mx
    return out


def _kapasite(info: dict | None) -> tuple[float | None, str | None]:
    """Regülatörün çıkış akımı kapasitesi (mA): ``electrical.i_out_max_ma``,
    yoksa "Çıkış akımı" metninin ilk birimli sayısı."""
    elec = (info or {}).get("electrical") or {}
    cap = elec.get("i_out_max_ma") if isinstance(elec, dict) else None
    if isinstance(cap, (int, float)):
        return float(cap), None
    for k, v in _ozellikler(info or {}):
        ek = _etkin_anahtar(k)
        if not re.search(r"çıkış akımı|output current|besleme / çıkış akımı", ek, re.I) or \
                re.search(r"pin başına|sink|kısa devre|sınır|limit", ek, re.I):
            continue
        m = _AKIM_HER.search(v.split(";")[0])
        if m:
            return _ma(m), f"IC kaydı: {ek}"
    return None, None


def analyze_electrical(board: Board, icdb=None) -> dict:
    """Elektriksel analizi çalıştırır, ``board.analysis['electrical']``e yazar."""
    annotate_net_classes(board)
    if icdb is None:
        try:
            from .knowledge.icdb import ICDatabase
            icdb = ICDatabase()
        except Exception:  # noqa: BLE001 — DB yoksa analiz yine çalışır
            icdb = None

    power_tree = board.analysis.get("power_tree")
    power_nets = {n for n, net in board.nets.items() if net.net_class == "power"}
    ground_nets = {n for n, net in board.nets.items() if net.net_class == "ground"}

    checks: list[dict] = []
    devices: list[dict] = []
    rail_loads: dict[str, list[dict]] = {}
    covered, uncovered = [], []
    status_counts: dict[str, int] = {}

    def add(severity: str, check_id: str, message: str, **refs) -> None:
        checks.append({"id": check_id, "severity": severity,
                       "message": message, "refs": refs})

    infos: dict[str, dict] = {}
    for refdes in sorted(board.components):
        comp = board.components[refdes]
        if not is_ic(comp) or not comp.populated:
            continue
        rec = _knowledge_for(board, comp, icdb)
        if rec is None:
            uncovered.append(refdes)
            continue
        covered.append(refdes)
        infos[refdes] = rec
        dev = _analyze_device(board, comp, rec, power_tree, power_nets,
                              ground_nets, rail_loads, add)
        for sup in dev["supplies"]:
            status_counts[sup["status"]] = status_counts.get(sup["status"], 0) + 1
        # besleme verisi de pin bulgusu da olmayan kayıt boş satır yazmasın
        if dev["supplies"] or dev["pin_findings"]:
            devices.append(dev)

    budget, akimsiz = _rail_budget(board, rail_loads, power_tree, infos, power_nets,
                                   ground_nets, add)

    counts = {"warn": sum(1 for c in checks if c["severity"] == "warn"),
              "info": sum(1 for c in checks if c["severity"] == "info")}
    result = {
        "devices": devices,
        "rail_budget": budget,
        "checks": checks,
        "counts": counts,
        # kapsam: IC veritabanı KAYDI olan entegre (veri kalitesi ve tasarım
        # doğrulamayla aynı arama) + kaydı olup akım verisi olmayanlar
        "coverage": {
            "ics_with_data": len(covered),
            "ics_without_data": len(uncovered),
            "supply_status": status_counts,
            "missing": sorted(uncovered)[:200],
            **({"akim_verisi_yok": akimsiz[:200]} if akimsiz else {}),
        },
    }
    board.analysis["electrical"] = result
    return result


# ------------------------------------------------------------ cihaz analizi
def _analyze_device(board: Board, comp: Component, rec: dict,
                    power_tree, power_nets, ground_nets, rail_loads,
                    add) -> dict:
    refdes = comp.refdes
    entry = {"refdes": refdes, "part": part_key(comp), "supplies": [],
             "pin_findings": []}

    for rail_spec in supply_rails(rec):
        kayit_pinleri = [str(p) for p in (rail_spec.get("pins") or [])]
        # Kayıttaki numara başka bir kılıfa ait olabilir: kartta o numaradaki
        # pinin ADI rayı anlatmıyorsa (CLKOUT, SDA …) numara kabul EDİLMEZ.
        # Kabul edilseydi besleme bir sinyal netine bağlanmış sayılır, gerçek
        # ray hiç denetlenmez ve sinyal neti ray bütçesine "güç rayı" diye
        # girerdi. Reddedilince aşağıdaki pin-ADI yolu doğru pini bulur.
        pins, celisen = [], []
        for pin in kayit_pinleri:
            ad = _pin_name_of(comp, pin)
            (celisen if ad and not name_looks_like_rail(ad) else pins).append(pin)
        nets = []
        for pin in pins:
            net = _net_of_pin(comp, pin)
            if net:
                nets.append(net)
        seen: list[str] = []
        for n in nets:
            if n not in seen:
                seen.append(n)
        sup = {
            "name": rail_spec.get("name") or "besleme",
            "pins": pins,
            "nets": seen,
            "v_min": rail_spec.get("v_min"),
            "v_typ": rail_spec.get("v_typ"),
            "v_max": rail_spec.get("v_max"),
            "i_typ_ma": rail_spec.get("i_typ_ma"),
            "i_max_ma": rail_spec.get("i_max_ma"),
            "rail_voltage": None,
            "status": "bilinmiyor",
        }
        if celisen:
            # kayıttaki bu numaralar kartta sinyal pinine denk geliyor
            sup["pin_conflict"] = celisen
        known_pins = {str(p.pin) for p in comp.pins}
        present = [p for p in pins if p in known_pins]
        inferred = False
        if not seen:
            # Kayıttaki pin numarası yok ya da bu kılıfa uymuyor: netlistteki
            # pin ADI (pinfunction) ray adıyla birebir aynıysa besleme ucu
            # odur. Pin numarası kılıfa göre değişir, pin adı değişmez.
            by_name = _pins_by_name(comp, rail_spec.get("name"))
            named_nets: list[str] = []
            for pin in by_name:
                net = _net_of_pin(comp, pin)
                if net and net not in named_nets:
                    named_nets.append(net)
            if named_nets:
                seen = named_nets
                sup["pins"] = by_name
                sup["nets"] = seen
                sup["pin_source"] = "eşleşme: netlistteki pin adı"
        if not pins and not seen:
            # Kayıtta besleme pini numarası yoksa (kılıf değişkenliği ya da
            # eksik kayıt) parçanın bağlandığı güç raylarından çıkarım yapılır:
            # TEK bir güç rayına bağlıysa besleme odur. Birden çoksa hangi
            # rayın hangi besleme ucuna gittiği belirsizdir → kontrol yapılmaz.
            comp_power = [n for n in comp.connected_nets() if n in power_nets]
            if len(comp_power) == 1 and len(supply_rails(rec)) == 1:
                seen = comp_power
                sup["nets"] = seen
                sup["pin_source"] = "çıkarım: parçanın tek güç rail’i"
                inferred = True

        if not seen:
            if celisen and not pins:
                # kayıttaki numaraların hepsi kartta başka pine denk geldi ve
                # pin ADIYLA da bulunamadı — kılıf/varyant uyuşmuyor
                sup["status"] = "kılıf-uyuşmazlığı"
            elif not pins:
                sup["status"] = "pin-tanımsız"
            elif not present:
                # kaynak veride bu pinler hiç yok (kısmi netlist / PDF çıkarımı)
                # — "bağlanmamış" demek yanlış olur, kontrol yapılamaz
                sup["status"] = "pin-veride-yok"
            else:
                sup["status"] = "bağlanmamış"
                add("warn", "supply-pin-unconnected",
                    f"{refdes}: {sup['name']} pini ({', '.join(present)}) kartta "
                    "var ama hiçbir nete bağlı değil", refdes=refdes,
                    pins=present)
        else:
            net_name = seen[0]
            volt = _rail_voltage(board, net_name, power_tree)
            sup["rail_voltage"] = volt
            if volt is None:
                sup["status"] = "gerilim-bilinmiyor"
            else:
                vmin, vmax = rail_spec.get("v_min"), rail_spec.get("v_max")
                low, high, vnote = _cmp_voltage(volt, vmin, vmax)
                if vnote:
                    sup["voltage_note"] = vnote
                if high:
                    sup["status"] = "AŞIM"
                    add("warn", "supply-overvoltage",
                        f"{refdes} ({sup['name']}): '{net_name}' rail’i {volt:g} V, "
                        f"parçanın azami beslemesi {vmax:g} V — AŞIRI GERİLİM "
                        "riski" + (" (besleme rail’i çıkarımla bulundu)"
                                   if inferred else ""),
                        refdes=refdes, net=net_name, rail_v=volt, v_max=vmax,
                        cikarim=inferred or None)
                elif low:
                    sup["status"] = "düşük"
                    add("warn", "supply-undervoltage",
                        f"{refdes} ({sup['name']}): '{net_name}' rail’i {volt:g} V, "
                        f"parçanın asgari beslemesi {vmin:g} V — çalışmayabilir"
                        + (" (besleme rail’i çıkarımla bulundu)" if inferred else ""),
                        refdes=refdes, net=net_name, rail_v=volt, v_min=vmin,
                        cikarim=inferred or None)
                else:
                    sup["status"] = "uygun"
            if seen:
                rail_loads.setdefault(seen[0], []).append({
                    "refdes": refdes, "part": entry["part"],
                    "supply": sup["name"],
                    "i_typ_ma": rail_spec.get("i_typ_ma"),
                    "i_max_ma": rail_spec.get("i_max_ma"),
                })
        entry["supplies"].append(sup)

    entry["pin_findings"] = _analyze_pins(board, comp, rec, power_tree,
                                          power_nets, ground_nets, add)
    return entry


def _analyze_pins(board: Board, comp: Component, rec: dict, power_tree,
                  power_nets, ground_nets, add) -> list[dict]:
    """Pin seviyesi sınır kontrolleri (tip, azami gerilim, pull-up ihtiyacı)."""
    findings: list[dict] = []
    refdes = comp.refdes
    elec_pins = pin_electrical(rec)
    if not elec_pins:
        return findings

    # Kayıttaki pin numarası → ADI (pinout künyesinden). Sınırlar numarayla
    # yazılıdır; kartta o numaradaki pinin adı kayıttakiyle çelişiyorsa numara
    # başka bir kılıfa aittir ve sınır YANLIŞ PİNE uygulanır (VDD pinine
    # "açık drain, pull-up yok" uyarısı gibi). O pin atlanır.
    from .knowledge.pinspec import ad_uyumlu, normalize_pinout
    kayit_adlari = {str(k): e.get("name")
                    for k, e in normalize_pinout(rec.get("pinout"),
                                                 rec.get("electrical")).items()
                    if e.get("name")}

    for pin, spec in sorted(elec_pins.items()):
        net_name = _net_of_pin(comp, pin)
        if not net_name:
            continue
        kart_adi = _pin_name_of(comp, pin)
        kayit_adi = kayit_adlari.get(str(pin)) or spec.get("name")
        if kart_adi and kayit_adi and not ad_uyumlu(kart_adi, kayit_adi):
            continue
        ptype = str(spec.get("type") or "").lower()
        volt = _rail_voltage(board, net_name, power_tree)

        # 1) pin azami gerilimi aşılıyor mu (güç rayına bağlı sinyal pini)
        v_max = spec.get("v_max")
        if v_max is not None and volt is not None and _cmp_voltage(volt, None, v_max)[1]:
            findings.append({"pin": pin, "net": net_name,
                             "issue": "pin-overvoltage", "v": volt,
                             "v_max": v_max})
            add("warn", "pin-overvoltage",
                f"{refdes}.{pin}: '{net_name}' {volt:g} V, pin azami "
                f"{v_max:g} V — gerilim seviyesi uyumsuz",
                refdes=refdes, pin=pin, net=net_name, rail_v=volt, v_max=v_max)

        # 2) açık kolektör/drain çıkış pull-up'sız mı
        if ptype in ("open_drain", "open_collector"):
            if not _has_pullup(board, net_name, power_nets):
                findings.append({"pin": pin, "net": net_name,
                                 "issue": "open-drain-no-pullup"})
                add("warn", "open-drain-no-pullup",
                    f"{refdes}.{pin} açık kolektör/drain çıkış ('{net_name}') "
                    "ama hatta pull-up direnci görünmüyor",
                    refdes=refdes, pin=pin, net=net_name)

        # 3) güç pini sinyal netine, GND pini güç rayına gibi tip çelişkileri
        if ptype == "gnd" and net_name not in ground_nets:
            findings.append({"pin": pin, "net": net_name,
                             "issue": "gnd-pin-not-ground"})
            add("warn", "gnd-pin-not-ground",
                f"{refdes}.{pin} GND pini ama '{net_name}' netine bağlı "
                "(toprak olarak sınıflanmadı)",
                refdes=refdes, pin=pin, net=net_name)
        elif ptype == "power_in" and net_name not in power_nets:
            findings.append({"pin": pin, "net": net_name,
                             "issue": "power-pin-not-rail"})
            add("info", "power-pin-not-rail",
                f"{refdes}.{pin} besleme pini ama '{net_name}' güç rail’i olarak "
                "sınıflanmadı", refdes=refdes, pin=pin, net=net_name)
    return findings


# ------------------------------------------------------------- akım bütçesi
_GUC_YOLU = ("diode", "filter", "internal")


# pin tipi yazılmamış op-amp/karşılaştırıcı besleme adları (V+, VS+, +VS)
_BESLEME_ADI = re.compile(r"^(?:V\+|VS\+|\+VS|V_?CC|V_?DD|VS)$", re.I)


def _ic_rails(comp: Component, power_nets) -> list[str]:
    """Entegrenin BESLENDİĞİ raylar: power_in tipli ya da adı ray olan pinler
    (power_out — entegrenin ürettiği ray — hariç)."""
    out = []
    for p in comp.pins:
        if not p.net or p.net not in power_nets:
            continue
        tip = (p.pintype or "").lower()
        if tip == "power_out":
            continue
        if tip == "power_in" or (tip in ("", "unspecified") and (
                name_looks_like_rail(p.name or "") or _BESLEME_ADI.match(p.name or ""))):
            if p.net not in out:
                out.append(p.net)
    return out


def _bobin_akimi(comp: Component, v: float | None) -> float | None:
    """Röle bobini akımı (mA) — yalnız BOM metni söylüyorsa: "… 30 mA" ya
    da bobin direnci "… 400 Ω" (I = V/R). Yoksa None (uydurma yok)."""
    metin = " ".join(x for x in (comp.value, comp.description) if x)
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*mA\b", metin)
    if m:
        return float(m.group(1).replace(",", "."))
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(k)?\s*(?:Ω|ohm)", metin, re.I)
    if m and v:
        r = float(m.group(1).replace(",", ".")) * (1e3 if m.group(2) else 1.0)
        return v / r * 1e3 if r > 0 else None
    return None


def _rail_budget(board: Board, rail_loads: dict, power_tree, infos: dict,
                 power_nets: set[str], ground_nets: set[str],
                 add) -> tuple[list[dict], list[str]]:
    """Ray başına akım bütçesi; aşağı akış raylarının yükü yukarı taşınır.

    Bir rayın yükleri:
    * entegre besleme akımı — ``electrical.supply`` (tipik/azami), yoksa IC
      kaydının metninden (sükunet/aktif akım, tek besleme raylı entegrede);
    * bu raydan beslenen regülatör: kendi ÇIKIŞ yükü + sükunet akımı (Iq) —
      regülatörün azami çıkış akımı (kapasitesi) yük DEĞİLDİR;
    * seri diyot / ferrit köprüsü: aşağı rayın toplam yükü;
    * röle bobini (akımı BOM'da yazıyorsa).
    Akımı bilinmeyen yük ``i_typ_ma: null`` + ``neden`` ile listelenir ve
    ``veri_yok``a (aşağı akıştakiler dahil) yazılır: toplam o zaman ALT
    sınırdır. ``i_*_total_ma`` rayın kendi PASİF yollarını içermez (onlar
    ``net_values.rails``ta); aşağı rayın taşınan yüküne pasifi dahildir.
    Kapasite payı (``headroom_ma``) pasif yollarla birlikte hesaplanır.
    """
    from .netvalues import pasif_ray_akimlari
    rails_meta = {r["net"]: r for r in ((power_tree or {}).get("rails") or [])}
    edges = [e for e in (power_tree or {}).get("edges") or [] if isinstance(e, dict)]
    pasif = pasif_ray_akimlari(board)
    reg_out: dict[str, list[tuple[str, str]]] = {}     # giriş rayı → [(regülatör, çıkış)]
    seri: dict[str, list[tuple[str, str, str]]] = {}   # üst ray → [(eleman, alt ray, tür)]
    ureten: dict[str, str] = {}
    for e in edges:
        if e.get("kind") == "regulator":
            reg_out.setdefault(e["from"], []).append((e["via"], e["to"]))
            ureten.setdefault(e["to"], e["via"])
        elif e.get("kind") in ("diode", "filter"):
            from .railvolt import _is_zero_drop
            if e["kind"] == "diode" or _is_zero_drop(board, e.get("via")):
                seri.setdefault(e["from"], []).append((e["via"], e["to"], e["kind"]))
    ic_uretilen = {(e["via"], e["to"]) for e in edges if e.get("kind") in ("regulator", "internal")}

    memo: dict[str, tuple] = {}

    def rail_loads_of(net_name: str, yol: tuple) -> list[dict]:
        loads: list[dict] = []
        kayitli = set()
        reg_refs = {r for r, _o in reg_out.get(net_name, [])}
        # 1) veri tabanı besleme kaydı olan entegreler (regülatör hariç)
        for ld in rail_loads.get(net_name, []):
            if ld["refdes"] in reg_refs:
                continue
            kayitli.add(ld["refdes"])
            loads.append(dict(ld))
        # 2) regülatörler: çıkış yükü + Iq
        for ref, out in reg_out.get(net_name, []):
            kayitli.add(ref)
            info = infos.get(ref) or {}
            alt = total(out, yol)
            iq = _iq(info)
            typ = mx = None
            if alt[0] is not None or iq:
                typ = (alt[0] or 0.0) + (iq["i_typ_ma"] if iq and iq["i_typ_ma"] is not None
                                         else (iq or {}).get("i_max_ma") or 0.0)
                mx = (alt[1] or 0.0) + (iq["i_max_ma"] if iq and iq["i_max_ma"] is not None
                                        else (iq or {}).get("i_typ_ma") or 0.0)
            comp = board.component(ref)
            e = {"refdes": ref, "part": part_key(comp) if comp else None,
                 "supply": f"regülatör girişi → {out}",
                 "i_typ_ma": _r3(typ), "i_max_ma": _r3(mx),
                 "kaynak": f"{out} yükü + Iq" + (f" ({iq['kaynak']})" if iq else
                                                 " (Iq IC kaydında yok)")}
            if alt[2]:
                e["veri_yok"] = alt[2]
            loads.append(e)
        # 3) seri diyot / ferrit: aşağı rayın tüm yükü
        for via, alt_ray, tur in seri.get(net_name, []):
            alt = total(alt_ray, yol)
            e = {"refdes": via, "supply": f"seri {'diyot' if tur == 'diode' else 'filtre'} → {alt_ray}",
                 "i_typ_ma": _r3(alt[0]), "i_max_ma": _r3(alt[1])}
            if alt[2]:
                e["veri_yok"] = alt[2]
            loads.append(e)
        # 4) DB besleme kaydı olmayan entegreler + röle bobinleri
        net = board.net(net_name)
        for ref in sorted({r for r, _p in (net.connections if net else [])}):
            comp = board.component(ref)
            if comp is None or not comp.populated or ref in kayitli:
                continue
            if comp.type == "Relay":
                i = _bobin_akimi(comp, rails_meta.get(net_name, {}).get("voltage"))
                e = {"refdes": ref, "part": comp.value, "supply": "röle bobini",
                     "i_typ_ma": _r3(i), "i_max_ma": _r3(i)}
                if i is None:
                    e["neden"] = "bobin akımı/direnci BOM'da yok"
                loads.append(e)
                continue
            if not is_ic(comp) or (ref, net_name) in ic_uretilen or \
                    net_name not in _ic_rails(comp, power_nets):
                continue
            info = infos.get(ref)
            e = {"refdes": ref, "part": part_key(comp), "supply": None,
                 "i_typ_ma": None, "i_max_ma": None}
            if info is None:
                e["neden"] = "IC kaydı yok"
            else:
                ak = metin_akimi(info) if _ic_rails(comp, power_nets) == [net_name] else None
                if ak:
                    e.update({"i_typ_ma": _r3(ak["i_typ_ma"]), "i_max_ma": _r3(ak["i_max_ma"]),
                              "kaynak": ak["kaynak"]})
                else:
                    e["neden"] = "IC kaydında bu ray için akım verisi yok"
            e = {k: v for k, v in e.items() if v is not None or k in ("i_typ_ma", "i_max_ma")}
            loads.append(e)
        return loads

    def total(net_name: str, yol: tuple = ()) -> tuple:
        """(tipik, azami, veri_yok) — rayın toplam yükü, pasif yollar dahil."""
        if net_name in memo:
            return memo[net_name]
        if net_name in yol or len(yol) > 8:
            return None, None, []
        loads = rail_loads_of(net_name, yol + (net_name,))
        typ, mx, eksik = _topla(loads)
        ip = pasif.get(net_name)
        if ip:
            typ, mx = (typ or 0.0) + ip, (mx or 0.0) + ip
        memo[net_name] = (typ, mx, eksik, loads)
        return memo[net_name]

    out: list[dict] = []
    for net_name in sorted(power_nets):
        total(net_name)
    akimsiz: list[str] = []
    for net_name in sorted(memo):
        _t, _m, eksik, loads = memo[net_name]
        if not loads:
            continue
        typ, mx, _e = _topla(loads)
        known = sum(1 for l in loads
                    if l.get("i_typ_ma") is not None or l.get("i_max_ma") is not None)
        for l in loads:
            if l.get("neden", "").startswith("IC kaydında") and l["refdes"] not in akimsiz:
                akimsiz.append(l["refdes"])
        reg = ureten.get(net_name)
        cap, cap_src = _kapasite(infos.get(reg)) if reg else (None, None)
        entry = {
            "net": net_name,
            "voltage": _rail_voltage(board, net_name, power_tree),
            "consumers": len(loads),
            "consumers_with_data": known,
            "i_typ_total_ma": _r3(typ) if known else None,
            "i_max_total_ma": _r3(mx) if known else None,
            "regulator": reg,
            "regulator_capacity_ma": cap,
            "headroom_ma": None,
            "utilization": None,
            "loads": loads,
        }
        if cap_src:
            entry["capacity_source"] = cap_src
        if eksik:
            entry["veri_yok"] = eksik
        need = (mx or 0.0) + (pasif.get(net_name) or 0.0)
        if cap and known:
            entry["headroom_ma"] = _r3(cap - need)
            entry["utilization"] = round(need / cap, 3) if cap else None
            if need > cap:
                add("warn", "rail-over-budget",
                    f"'{net_name}' rail’i: bilinen tüketim azami {need:g} mA, "
                    f"regülatör kapasitesi {cap:g} mA ({reg}) — kapasite aşımı",
                    net=net_name, need_ma=_r3(need), capacity_ma=cap, regulator=reg)
            elif need > cap * 0.8:
                add("info", "rail-tight-budget",
                    f"'{net_name}' rail’i kapasitesinin %{need / cap * 100:.0f}'ini "
                    f"kullanıyor ({need:g}/{cap:g} mA) — yedek pay düşük",
                    net=net_name, need_ma=_r3(need), capacity_ma=cap, regulator=reg)
        out.append(entry)

    # güç yolu seri diyotunun akımı = aşağı rayın toplam yükü → simülasyon
    # kayıtlarına (diode_states / component_op) yazılır; böylece D0102 gibi
    # ters polarite diyotu "kesimde, 0 mA" görünmez
    from .simulate import seri_diyot_akimi_yaz
    for e in edges:
        if e.get("kind") != "diode":
            continue
        typ, _mx, eksik, _l = memo.get(e["to"]) or (None, None, [], [])
        kaynak = (f"ray bütçesi: {e['to']} toplam yükü"
                  + (f" (alt sınır; verisi yok: {', '.join(eksik[:4])})" if eksik else ""))
        seri_diyot_akimi_yaz(board, e["via"], typ, kaynak)
    return out, akimsiz


def _iq(info: dict) -> dict | None:
    """Regülatörün sükunet akımı: ``electrical.quiescent_ma`` ya da metin."""
    elec = info.get("electrical") if isinstance(info.get("electrical"), dict) else {}
    q = elec.get("quiescent_ma")
    if isinstance(q, (int, float)):
        return {"i_typ_ma": float(q), "i_max_ma": None, "kaynak": "IC kaydı: quiescent_ma"}
    return metin_akimi(info)


def _topla(loads: list[dict]) -> tuple:
    typ = mx = None
    eksik: list[str] = []
    for l in loads:
        t, m = l.get("i_typ_ma"), l.get("i_max_ma")
        if t is not None:
            typ = (typ or 0.0) + t
        if m is not None or t is not None:
            mx = (mx or 0.0) + (m if m is not None else t)
        # seri eleman/regülatör kendi değil, aşağı akıştaki eksik yüzünden
        # bilinmiyorsa eksik listesine aşağı akıştakiler girer
        if t is None and m is None and not l.get("veri_yok") and l["refdes"] not in eksik:
            eksik.append(l["refdes"])
        for x in l.get("veri_yok") or []:
            if x not in eksik:
                eksik.append(x)
    return typ, mx, eksik


def _r3(x: float | None) -> float | None:
    return None if x is None else round(x, 4)


def summarize(result: dict | None) -> str:
    """Elektriksel analizi kısa metne çevirir (rapor/sohbet için)."""
    if not result:
        return "Elektriksel analiz yok."
    cov = result.get("coverage") or {}
    lines = [f"Veritabanı elektriksel verisi olan entegre: "
             f"{cov.get('ics_with_data', 0)} "
             f"(veri yok: {cov.get('ics_without_data', 0)})"]
    for rail in result.get("rail_budget") or []:
        if rail.get("i_max_total_ma") is None:
            continue
        seg = (f"  {rail['net']}"
               + (f" ({rail['voltage']:g} V)" if rail.get("voltage") is not None
                  else "")
               + f": {rail['consumers_with_data']}/{rail['consumers']} tüketici, "
                 f"azami {rail['i_max_total_ma']:g} mA")
        if rail.get("regulator_capacity_ma"):
            seg += (f" / kapasite {rail['regulator_capacity_ma']:g} mA "
                    f"({rail['regulator']})")
        lines.append(seg)
    checks = result.get("checks") or []
    if checks:
        lines.append(f"Elektriksel bulgular ({len(checks)}):")
        for c in checks[:20]:
            lines.append(f"  · [{c['severity']}] {c['message']}")
        if len(checks) > 20:
            lines.append(f"  … ve {len(checks) - 20} bulgu daha")
    return "\n".join(lines)
