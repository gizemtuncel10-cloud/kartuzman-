"""Pin künyesi: **numara → {ad, tip, görev}** — tek biçim, tek yerden.

IC bilgi veritabanındaki ``pinout`` alanı eskiden düz metindi::

    "pinout": {"3": "RSTb (aktif-düşük reset, dahili pull-up)"}

Ad, tip ve görev tek dizeye sıkışınca ne kart JSON'una pin görevi yazılabiliyor
ne de pin tipi güvenle okunabiliyordu. Yeni biçim üç alanı ayırır::

    "pinout": {"3": {"name": "RSTb", "type": "input",
                     "desc": "Aktif-düşük reset; dahili pull-up'lı"}}

Eski kayıtlar okunmaya devam eder: ``normalize_pinout`` düz metni ayrıştırıp
aynı üçlüye çevirir (``NAME (görev)`` kalıbı). Böylece veritabanı dosyaları
elden geçmeden de çalışır; ``pcbai icdb --migrate-pins`` dosyaları yeni biçime
kalıcı olarak yazar.

Tip sözlüğü KiCad'inkiyle aynıdır (``pintypes`` modülüyle ortak): ``input``,
``output``, ``bidirectional``, ``power_in``, ``power_out``, ``open_collector``,
``passive``, ``no_connect``, ``unspecified``. LLM Türkçe cevap verdiğinde
("Giriş", "Güç", "Giriş / Çıkış") ``canon_type`` bunu sözlüğe eşler.
"""
from __future__ import annotations

import re

from ..pintypes import canon_pintype, pintype_from_name

# kanonik tip → kullanıcıya gösterilen Türkçe etiket (tablo/rapor için)
TYPE_LABELS = {
    "input": "Giriş",
    "output": "Çıkış",
    "bidirectional": "Giriş/Çıkış",
    "tri_state": "Üç durumlu",
    "open_collector": "Açık drain",
    "open_emitter": "Açık emiter",
    "passive": "Pasif",
    "power_in": "Güç",
    "power_out": "Güç çıkışı",
    "no_connect": "Bağlantısız",
    "unspecified": "Belirsiz",
    "free": "Serbest",
}

# LLM'in Türkçe yazdığı tip adları → kanonik sözlük. ``canon_pintype`` zaten
# birkaçını tanır; buradakiler tablo cevaplarında geçen serbest yazımlardır.
_TR_TYPE = {
    "giris": "input", "giriş": "input", "giriş pini": "input",
    "cikis": "output", "çıkış": "output", "çıkış pini": "output",
    "giris/cikis": "bidirectional", "giriş/çıkış": "bidirectional",
    "giriş / çıkış": "bidirectional", "giris-cikis": "bidirectional",
    "giriş-çıkış": "bidirectional", "gç": "bidirectional",
    "guc": "power_in", "güç": "power_in", "besleme": "power_in",
    "guc girisi": "power_in", "güç girişi": "power_in",
    "toprak": "power_in", "gnd": "power_in", "ground": "power_in",
    "guc cikisi": "power_out", "güç çıkışı": "power_out",
    "acik drain": "open_collector", "açık drain": "open_collector",
    "acik kollektor": "open_collector", "açık kollektör": "open_collector",
    "pasif": "passive", "analog": "unspecified", "bağlantısız": "no_connect",
    "baglantisiz": "no_connect", "kullanılmıyor": "no_connect",
}


def canon_type(text: str | None) -> str | None:
    """Serbest tip metnini (TR/EN) kanonik pin tipine eşler; tanınmazsa None."""
    if not text:
        return None
    key = str(text).strip().lower().strip(".:;")
    return (_TR_TYPE.get(key) or _TR_TYPE.get(key.replace(" ", ""))
            or canon_pintype(key))


def type_label(pintype: str | None) -> str:
    """Kanonik tip → Türkçe etiket (bilinmiyorsa boş dize)."""
    return TYPE_LABELS.get(pintype or "", "")


# "RSTb (aktif-düşük reset, dahili pull-up)" → ad + parantez içi görev
_NAME_DESC = re.compile(r"^\s*([^\s(]+)\s*(?:[(\[](.+)[)\]])?\s*$")
# bağlanmayan pin adları — tip çıkarımı güvenli (yön bildirmez)
_NC_NAME = re.compile(r"^(?:NC|N\.C\.?|DNC|NO_?CONNECT)$", re.I)
# "NC" iki anlamlıdır: IC'de bağlantısız pin, anahtar/rölede NORMALDE KAPALI
# kontak. Görev/bağlantı metni kontağı anlatıyorsa pin bağlantısız DEĞİLDİR.
_NC_CONTACT = re.compile(
    r"normal(?:de|ly)?[\s-]*(?:kapal|closed)|kontak|contact|anahtar|switch|"
    r"\bCOM\b|sinyal terminal", re.I)


def normalize_pin_entry(value, pin: str = "") -> dict | None:
    """Tek pin kaydını ``{name, type, desc}`` üçlüsüne çevirir.

    Girdi düz metin (eski biçim) ya da sözlük (yeni biçim) olabilir. Tip
    verilmemişse pin ADINDAN yalnız güç/toprak çıkarımı yapılır — yön bildiren
    tipler (giriş/çıkış) tahmin EDİLMEZ, çünkü yanlış yön ERC'de sahte
    çakışma üretir.
    """
    name = desc = ptype = None
    elec = conn = None
    if isinstance(value, dict):
        name = (value.get("name") or value.get("ad") or "").strip() or None
        desc = (value.get("desc") or value.get("description")
                or value.get("gorev") or value.get("görev") or "").strip() or None
        ptype = canon_type(value.get("type") or value.get("tip"))
        # ELEKTRİKSEL KARAKTERİSTİK ve BAĞLANTI ŞEKLİ ayrı alanlardır:
        # "3.3V/5V CMOS lojik giriş" pinin veri sayfası SINIRIDIR, devre
        # analizinin hesapladığı çalışma noktası (voltage) değildir. İkisi
        # karışmasın diye görevden ayrı taşınır.
        elec = (value.get("electrical") or value.get("elektriksel")
                or "").strip() or None
        conn = (value.get("connection") or value.get("baglanti")
                or value.get("bağlantı") or "").strip() or None
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        m = _NAME_DESC.match(text)
        if m:
            name, desc = m.group(1), (m.group(2) or "").strip() or None
        else:
            # "SCL - I2C saat" / "SCL: I2C saat" gibi ayraçlı yazımlar
            parts = re.split(r"\s*[-—:]\s+", text, maxsplit=1)
            name = parts[0].strip()
            desc = parts[1].strip() if len(parts) > 1 else None
    else:
        return None
    if not name:
        return None
    if ptype is None:
        ptype = pintype_from_name(name)
    if ptype is None and _NC_NAME.match(name) and not (
            name.upper() == "NC"
            and _NC_CONTACT.search(" ".join(filter(None, (desc, elec, conn))))):
        ptype = "no_connect"
    if desc:
        desc = desc[0].upper() + desc[1:] if desc[0].islower() else desc
    entry = {"name": name}
    if ptype:
        entry["type"] = ptype
    if desc:
        entry["desc"] = desc
    if elec:
        entry["electrical"] = elec
    if conn:
        entry["connection"] = conn
    return entry


def normalize_pinout(pinout, electrical: dict | None = None) -> dict:
    """Tüm ``pinout`` alanını ``{pin: {name, type, desc}}`` biçimine getirir.

    ``electrical`` verilirse tip için ONA öncelik tanınır (datasheet'ten elle
    girilmiş kesin bilgi, ad sezgisinden üstündür).
    """
    if not isinstance(pinout, dict):
        return {}
    elec_types = _electrical_types(electrical)
    out: dict[str, dict] = {}
    for pin, value in pinout.items():
        key = str(pin).strip()
        if not key:
            continue
        entry = normalize_pin_entry(value, key)
        if entry is None:
            continue
        if elec_types.get(key):
            entry["type"] = elec_types[key]
        out[key] = entry
    return out


def _electrical_types(electrical: dict | None) -> dict:
    """``electrical`` bloğundan pin → kanonik tip (besleme/toprak dahil)."""
    if not isinstance(electrical, dict):
        return {}
    out: dict[str, str] = {}
    for pin, spec in (electrical.get("pins") or {}).items():
        if isinstance(spec, dict):
            t = canon_type(spec.get("type"))
            if t:
                out[str(pin)] = t
    for rail in (electrical.get("supply") or []):
        if isinstance(rail, dict):
            for pin in (rail.get("pins") or []):
                out.setdefault(str(pin), "power_in")
    for pin in (electrical.get("ground_pins") or []):
        out.setdefault(str(pin), "power_in")
    return out


def normalize_name(name: str | None) -> str:
    """Pin adını karşılaştırılabilir biçime indirger: ``VDD-1`` = ``VDD1``.

    Ad eşleştirmesi pin künyesinin bel kemiğidir: pin NUMARASI kılıfa göre
    değişir, ad değişmez.
    """
    return re.sub(r"[^A-Z0-9]", "", str(name or "").upper())


# Datasheet araçları pin adına açıklama ekleyebiliyor:
# "DATA3 (AS x4) / VCC (AS x1 diyagramı)". Parantez içi açıklama atılır, "/"
# ile ayrılan alternatif adların her biri ayrı anahtar olur.
_AD_ACIKLAMA = re.compile(r"\([^)]*\)|\[[^\]]*\]")


def ad_anahtarlari(name: str | None) -> list[str]:
    """Pin adının karşılaştırma anahtarları, önce en kesin olanı.

    Sıra: tam ad, açıklaması atılmış ad, sonra "/" ile ayrılan alternatifler.
    ``"DATA3 (AS x4) / VCC (AS x1)"`` için ``["DATA3ASX4VCCASX1", "DATA3VCC",
    "DATA3", "VCC"]`` döner.
    """
    ham = str(name or "")
    out: list[str] = []
    for k in (normalize_name(ham), normalize_name(_AD_ACIKLAMA.sub(" ", ham))):
        if k and k not in out:
            out.append(k)
    for parca in re.split(r"\s*/\s*|,|\||\s+veya\s+|\s+or\s+", _AD_ACIKLAMA.sub(" ", ham)):
        k = normalize_name(parca)
        if k and k not in out:
            out.append(k)
    return out


def ad_uyumlu(a: str | None, b: str | None) -> bool:
    """İki pin adı aynı pini anlatıyor mu? Alternatif adlardan biri ortaksa
    evet. Adlardan biri boşsa karar verilemez ve True döner."""
    ka, kb = ad_anahtarlari(a), ad_anahtarlari(b)
    if not ka or not kb:
        return True
    return bool(set(ka) & set(kb))


def ad_indeksi(entries) -> dict:
    """``{anahtar: kayıt}`` indeksi: ``entries``, ``(ad, kayıt)`` çiftleridir.

    Önce bütün kayıtların KESİN adları (tam ve açıklamasız) yazılır, sonra
    alternatifleri. Böylece başka bir pinin gerçek adı alternatif ada ezilmez:
    pin 2 "VCC" iken pin 1 "DATA3 / VCC" bu anahtarı alamaz.
    """
    idx: dict = {}
    entries = list(entries)
    for tur in ("kesin", "alternatif"):
        for ad, kayit in entries:
            anahtar = ad_anahtarlari(ad)
            for k in (anahtar[:2] if tur == "kesin" else anahtar[2:]):
                idx.setdefault(k, kayit)
    return idx


def pin_name(entry) -> str | None:
    """Normalize edilmiş ya da ham pin kaydından yalnız adı verir."""
    if isinstance(entry, dict):
        return entry.get("name")
    e = normalize_pin_entry(entry)
    return e["name"] if e else None


def format_pin_table(pinout: dict) -> list[str]:
    """Pin künyesini okunur satırlara çevirir: ``3  RSTb  Giriş  görev``."""
    lines = []
    for pin, entry in sort_pins(pinout):
        parts = [pin, entry.get("name") or "?"]
        label = type_label(entry.get("type"))
        if label:
            parts.append(label)
        if entry.get("desc"):
            parts.append(entry["desc"])
        lines.append(" · ".join(parts))
    return lines


def sort_pins(pinout: dict) -> list[tuple[str, dict]]:
    """Pinleri numara sırasına dizer (BGA gibi harfli pinlerde alfabetik)."""
    items = list((pinout or {}).items())

    def key(kv):
        try:
            return (0, int(kv[0]), "")
        except (TypeError, ValueError):
            return (1, 0, str(kv[0]))

    return sorted(items, key=key)


# --------------------------------------------------------- LLM cevabı ayrıştırma
# Tablo satırı: "| 1 | SCL | Giriş | I2C saat girişi |" ya da
# "1 | SCL | Giriş | I2C saat girişi" ya da "1. SCL (Giriş): I2C saat girişi"
_ROW_PIPE = re.compile(r"^\|?\s*([A-Za-z]?\d+[A-Za-z]?)\s*\|\s*([^|]+?)\s*\|"
                       r"\s*([^|]*?)\s*(?:\|\s*(.*?)\s*)?\|?\s*$")
_ROW_PLAIN = re.compile(r"^(?:pin\s*)?([A-Za-z]?\d+[A-Za-z]?)\s*[).:\-]\s*"
                        r"([^\s(:-]+)\s*(?:[(\[]([^)\]]*)[)\]])?\s*[:\-–]?\s*(.*)$",
                        re.I)
# başlık satırı ("Pin No | Pin Adı | Pin Tipi | Açıklama") ve ayraç ("|---|")
_HEADER = re.compile(r"pin\s*(no|numara)|^-{3,}$|^[\s|:-]+$", re.I)


def parse_llm_pinout(text: str | None) -> dict:
    """LLM cevabındaki pin tablosunu ``{pin: {name, type, desc}}`` yapar.

    Kalıba uymayan satırlar sessizce atılır — model serbest metin yazdığında
    yanlış pin künyesi üretmektense hiç üretmemek doğrudur.
    """
    if not text:
        return {}
    out: dict[str, dict] = {}
    for raw in str(text).splitlines():
        line = raw.strip().strip("*` ")
        if not line or _HEADER.search(line):
            continue
        pin = name = ptype = desc = None
        m = _ROW_PIPE.match(line) if "|" in line else None
        if m:
            pin, name, ptype, desc = (m.group(1), m.group(2),
                                      m.group(3), m.group(4))
        else:
            m = _ROW_PLAIN.match(line)
            if not m:
                continue
            pin, name, ptype, desc = (m.group(1), m.group(2),
                                      m.group(3), m.group(4))
        entry = normalize_pin_entry(
            {"name": (name or "").strip(" *`"),
             "type": (ptype or "").strip(" *`"),
             "desc": _clean_desc(desc)}, pin)
        if entry:
            out.setdefault(str(pin).strip(), entry)
    return out


# LLM'den istenen bölüm başlıkları
_SEC_SUMMARY = re.compile(r"^\**\s*(?:ÖZET|OZET|SUMMARY)\s*\**\s*:?\s*", re.I)
_SEC_FUNC = re.compile(r"^\**\s*(?:İŞLEVLER|ISLEVLER|TEMEL İŞLEVLER)\s*\**\s*:?\s*$",
                       re.I)
_SEC_PINS = re.compile(r"^\**\s*(?:PINOUT|PİNOUT|PIN\s*TABLOSU)\s*\**\s*:?\s*$", re.I)
_UNKNOWN = re.compile(r"\bB[İI]L[İI]NM[İI]YOR\b", re.I)


def parse_ic_answer(text: str | None) -> dict:
    """Yapılandırılmış LLM cevabını kayda çevirir.

    Beklenen biçim (bkz. ``rag.IC_PROMPT``)::

        ÖZET: tek cümlelik tanım
        İŞLEVLER:
        - hap bilgi maddesi
        PINOUT:
        1 | SCL | Giriş | I2C saat girişi

    Dönüş: ``{"summary", "how_it_works", "pinout"}``. Model biçime uymazsa
    eldeki metin özet olarak alınır; pin tablosu yoksa ``pinout`` boş kalır —
    uydurma yapılmaz. Model "BİLİNMİYOR" derse boş sözlük döner.
    """
    if not text or _UNKNOWN.search(text):
        return {}
    summary = None
    bullets: list[str] = []
    pin_lines: list[str] = []
    section = "summary"
    for raw in str(text).splitlines():
        line = raw.strip()
        if not line:
            continue
        if _SEC_FUNC.match(line):
            section = "func"
            continue
        if _SEC_PINS.match(line):
            section = "pins"
            continue
        m = _SEC_SUMMARY.match(line)
        if m:
            section = "summary"
            line = line[m.end():].strip()
            if not line:
                continue
        if section == "pins":
            pin_lines.append(line)
        elif section == "func":
            item = _clean_desc(line.lstrip("-•*").strip())
            if item:
                bullets.append(item)
        elif summary is None:
            summary = _clean_desc(line)
    parts = [p for p in (summary, *bullets) if p]
    return {
        "summary": summary,
        "how_it_works": "\n".join(parts) if parts else None,
        "pinout": parse_llm_pinout("\n".join(pin_lines)),
    }


_MATH = re.compile(r"\$+([^$]*)\$+")           # $-55^\circ\text{C}$ → içerik
_TEX = re.compile(r"\\(?:text|mathrm|circ|mu|Omega)\b\{?|[{}\\]")


def _clean_desc(text: str | None) -> str | None:
    """Açıklamadan markdown/LaTeX süsünü ayıklar, tek satıra indirir."""
    if not text:
        return None
    t = _MATH.sub(r"\1", str(text))
    t = _TEX.sub("", t)
    t = t.replace("^circ", "°")
    # I^2C → I2C (harften sonra); "10^3" gibi gerçek üslere dokunulmaz
    t = re.sub(r"(?<=[A-Za-z])\^(\d)", r"\1", t)
    t = re.sub(r"\s+", " ", t).strip(" *`.-–—:|")
    return t or None
