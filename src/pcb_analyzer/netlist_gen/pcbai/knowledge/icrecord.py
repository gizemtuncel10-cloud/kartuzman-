"""IC bilgi kaydının BİÇİMİ — datasheet sorgu şablonuyla birebir aynı.

LLM'e sorulan şablon (``rag.ic_prompt``) dört bölümden oluşur; veritabanı
kaydı da **aynı dört bölümü** taşır. Böylece "sorulan biçim" ile "saklanan
biçim" ayrışmaz: modelden gelen cevap doğrudan kayıttır, elle bakılan kayıt da
modelden bekleneni gösterir.

    temel_bilgiler    1. TEMEL BİLGİLER
    ne_ise_yarar      2. NE İŞE YARAR?
    teknik_ozellikler 3. TEKNİK ÖZELLİKLER
    pinler            4. PİNLER VE PİN FONKSİYONLARI  (+ ``pin_gruplari``)

**Türev alanlar dosyada tutulmaz, YÜKLEMEDE hesaplanır** (:func:`normalize`):
``manufacturer``, ``category``, ``summary``, ``how_it_works``, ``key_specs``,
``pinout``. Tek doğruluk kaynağı yukarıdaki dört bölümdür; devre analizi,
şematik doğrulama ve kart JSON'u türev alanları okumaya devam eder.

Dönüşüm İKİ YÖNLÜDÜR: eski (v1) kayıtlarda dört bölüm yoksa türev alanlardan
kurulur. Böylece elde kalan eski kayıtlar da yeni biçimde görünür ve dosyaları
dönüştürmek zorunlu değildir.

``electrical`` bloğu ayrıdır: sayısal devre analizi verisidir (V/mA sınırları),
serbest metin değil. Şablonun 3. bölümü insan/LLM için, ``electrical`` makine
içindir.
"""
from __future__ import annotations

import re
import unicodedata

from . import pinspec

SCHEMA_VERSION = 2

# 1. bölüm alanları — şablondaki başlıklarla aynı sırada
TEMEL_ALANLAR = ("uretici", "parca_numarasi", "komponent_tipi", "urun_ailesi",
                 "kullanim_amaci", "tanim")

# 4. bölümde her pinin alanları
PIN_ALANLAR = ("pin", "ad", "tip", "gorev", "elektriksel", "baglanti", "notlar")

# 20'den çok pinde gruplama beklenir (şablon kuralı)
GRUPLAMA_ESIGI = 20


def _clean(value) -> str:
    return str(value).strip() if value not in (None, "") else ""


# --------------------------------------------------------- çoklu pin açılımı
_PIN_AYIRAC = None
_PIN_ARALIK = None

# "1 - 250" gibi bir aralık gerçek pin numarası aralığıdır; bundan büyüğü
# yazım hatasıdır, açılmaz (kayıt olduğu gibi kalır).
AZAMI_ARALIK = 256


def _pin_numaralari(text: str) -> list[str] | None:
    """``"5, 6"`` / ``"7 - 11"`` ifadesini tek tek pin numaralarına ayırır.

    Yalnız **her parçası düz pin numarası olan** ifadeler açılır. ``"Exposed
    Pad"``, ``"Grup (4 Pin)"``, ``"5, 6, 7, 8 ve Exposed Pad"`` gibi metinsel
    tanımlar olduğu gibi bırakılır — uydurma pin numarası üretilmez.
    Açılacak bir şey yoksa ``None`` döner.
    """
    global _PIN_AYIRAC, _PIN_ARALIK
    if _PIN_AYIRAC is None:
        import re as _re
        _PIN_AYIRAC = _re.compile(r"\s*[,;]\s*")
        _PIN_ARALIK = _re.compile(r"^(\d+)\s*[-–—]\s*(\d+)$")

    parcalar = [p for p in _PIN_AYIRAC.split(text.strip()) if p]
    if not parcalar:
        return None
    pinler: list[str] = []
    for parca in parcalar:
        if parca.isascii() and parca.isdigit():
            pinler.append(str(int(parca)))
            continue
        aralik = _PIN_ARALIK.match(parca)
        if not aralik:
            return None
        bas, son = int(aralik.group(1)), int(aralik.group(2))
        if son < bas or son - bas + 1 > AZAMI_ARALIK:
            return None
        pinler.extend(str(n) for n in range(bas, son + 1))
    return pinler if len(pinler) > 1 else None


def expand_pins(raw: dict) -> list[dict]:
    """Tek satırda toplanmış pinleri ayrı kayıtlara böler.

    ``{"pin": "5, 6", "ad": "NC"}`` iki kayda; ad alanı da aynı uzunlukta bir
    liste ise ``{"pin": "2, 4", "ad": "1A1, 1A2"}`` pin↔ad eşleşerek bölünür.
    Bölünecek bir şey yoksa kayıt tek başına döner.
    """
    pinler = _pin_numaralari(_clean(raw.get("pin")))
    if not pinler:
        return [raw]
    adlar = [a.strip() for a in _clean(raw.get("ad")).split(",")]
    esli = len(adlar) == len(pinler) and len(adlar) > 1
    out = []
    for i, pin in enumerate(pinler):
        entry = dict(raw)
        entry["pin"] = pin
        if esli:
            entry["ad"] = adlar[i]
        out.append(entry)
    return out


# "Tek Pin" gibi ifadeler pin NUMARASI değil, "bu tekil bir pindir" notudur;
# gerçek künye pinin adıdır (VDD, SDA…).
_PIN_YER_TUTUCU = ("tek pin", "pin", "tekil pin", "fbga pini", "bga pini")


def _grup_satiri(pin_folded: str) -> bool:
    """Satır tek bir pini değil, bir pin ÖBEĞİNİ anlatıyor mu?

    ``"Grup"``, ``"Grup (4 Pin)"``, ``"FBGA Matrisi (Grup)"`` gibi künyeler
    çok pinli bir öbeği gösterir; bunlar şablonun ``pin_gruplari`` bölümüne
    aittir. Pin listesinde kalırlarsa aynı künye bir kayıtta tekrarlanır ve
    hem denetim hata verir hem de ``pinout`` sözlüğünde satırlar birbirini ezer.
    """
    return "grup" in pin_folded or "matris" in pin_folded


def ayikla_gruplar(rows) -> tuple[list[dict], list[dict]]:
    """Pin satırlarını "gerçek pinler" ve "pin öbekleri" diye ayırır."""
    pinler: list[dict] = []
    gruplar: list[dict] = []
    for raw in rows or []:
        if not isinstance(raw, dict):
            continue
        pin = _clean(raw.get("pin"))
        ad = _clean(raw.get("ad"))
        folded = _fold_key(pin)
        if pin and _grup_satiri(folded):
            aciklama = " · ".join(x for x in (_clean(raw.get("gorev")),
                                              _clean(raw.get("elektriksel")),
                                              _clean(raw.get("baglanti")),
                                              _clean(raw.get("notlar"))) if x)
            grup = {"ad": ad or pin, "pinler": pin, "aciklama": aciklama}
            gruplar.append({k: v for k, v in grup.items() if v})
            continue
        if ad and folded in _PIN_YER_TUTUCU:
            raw = dict(raw)
            raw["pin"] = ad
        pinler.append(raw)
    return pinler, gruplar


def _pin_entries(rec: dict) -> list[dict]:
    """``pinler`` listesini normalleştirir (eksik alanlar atılır)."""
    out: list[dict] = []
    for item in rec.get("pinler") or []:
        if not isinstance(item, dict):
            continue
        if isinstance(item.get("pin"), str):
            item = {**item, "pin": pin_no_duzelt(item["pin"])}
        for raw in expand_pins(item):
            entry = {k: _clean(raw.get(k)) for k in PIN_ALANLAR}
            if not entry["pin"]:
                continue
            entry["tip"] = pinspec.canon_type(
                entry["tip"] or entry["elektriksel"]) or ""
            out.append({k: v for k, v in entry.items() if v})
    return _yinelenenleri_birlestir(out)


def _pin_kimligi(pin: str) -> str:
    """'01' ile '1' aynı pindir; harfli künyeler büyük/küçük harf duyarsız."""
    pin = pin.strip()
    # isascii: "①" gibi karakterler isdigit() der ama int() onları çeviremez
    return str(int(pin)) if pin.isascii() and pin.isdigit() else pin.casefold()


def pin_no_duzelt(pin: str) -> str:
    """Datasheet'lerde görülen yazımları düz pin numarasına çevirir:
    daire içi rakam (① → 1, ⑩ → 10), tam genişlikli rakam (１２ → 12).
    NFKC uyumluluk biçimi yalnız rakam/harf yazımını değiştirir, anlamı değil."""
    if not pin or pin.isascii():
        return pin
    return unicodedata.normalize("NFKC", pin)


def _ad_kimligi(ad: str | None) -> str:
    return re.sub(r"[^0-9a-z+\-]", "", (ad or "").casefold())


def _yinelenenleri_birlestir(entries: list[dict]) -> list[dict]:
    """Aynı pin numarası birden çok satırda geliyorsa birleştirir.

    Datasheet'ler çoğu zaman birden çok kılıfı kapsar (TSSOP-48 + TVSOP-48
    gibi) ve datasheet aracı pin tablosunu HER KILIF İÇİN tekrar yazar: 1–48
    iki kez gelir, kayıt "aynı pin künyesi birden çok satırda" diye
    reddediliyordu. Aynı numara + AYNI ad → tek pin (farklı açıklamalar " / "
    ile korunur, tip ilk satırdan). Aynı numaraya FARKLI ad verilmişse (farklı
    kılıf/varyant) birleştirme yapılmaz — hangisinin doğru olduğu bilinmez;
    satırlar kalır ve kayıt denetimi çakışmayı adlarıyla gösterir.
    """
    out: list[dict] = []
    ilk: dict[str, dict] = {}
    for e in entries:
        k = _pin_kimligi(e["pin"])
        m = ilk.get(k)
        if m is None:
            ilk[k] = e
            out.append(e)
            continue
        if _ad_kimligi(m.get("ad")) != _ad_kimligi(e.get("ad")):
            out.append(e)                       # gerçek çakışma: denetim gösterir
            continue
        for alan in PIN_ALANLAR:
            yeni = e.get(alan)
            if not yeni or alan == "pin":
                continue
            if not m.get(alan):
                m[alan] = yeni
            elif alan in ("gorev", "elektriksel", "baglanti", "notlar") \
                    and yeni not in m[alan]:
                m[alan] = f"{m[alan]} / {yeni}"
    return out


def _pinout_anahtari(entry: dict, pinout: dict) -> str:
    """``pinout`` sözlüğünde çakışmayan anahtar üretir.

    ``"Tek Pin"`` / ``"Grup"`` gibi metinsel tanımlar bir kayıtta birden çok
    kez geçer; düz sözlükte hepsi aynı anahtara düşüp **son satır dışındakiler
    kaybolurdu**. Çakışmada pin adı (yoksa sıra numarası) ayırt edici olur.
    """
    key = str(entry["pin"])
    if key not in pinout:
        return key
    ad = entry.get("ad") or ""
    aday = f"{key} ({ad})" if ad else ""
    if aday and aday not in pinout:
        return aday
    n = 2
    while f"{key} #{n}" in pinout:
        n += 1
    return f"{key} #{n}"


def from_legacy(rec: dict) -> dict:
    """Eski (v1) kayıttan dört bölümü kurar — dosyayı değiştirmeden."""
    temel = {
        "uretici": _clean(rec.get("manufacturer")),
        "parca_numarasi": _clean(rec.get("part_number")),
        "komponent_tipi": _clean(rec.get("category")),
        "urun_ailesi": "",
        "kullanim_amaci": "",
        "tanim": _clean(rec.get("summary")),
    }
    pinler = []
    for pin, entry in pinspec.sort_pins(rec.get("pinout") or {}):
        if not isinstance(entry, dict):
            continue
        pinler.append({k: v for k, v in {
            "pin": str(pin),
            "ad": _clean(entry.get("name")),
            "tip": _clean(entry.get("type")),
            "gorev": _clean(entry.get("desc")),
        }.items() if v})
    out = {
        "temel_bilgiler": {k: v for k, v in temel.items() if v},
        "ne_ise_yarar": _clean(rec.get("how_it_works")),
        "teknik_ozellikler": dict(rec.get("key_specs") or {}),
        "pinler": pinler,
    }
    return {k: v for k, v in out.items() if v}


def to_legacy(rec: dict) -> dict:
    """Dört bölümden türev (makine tarafından okunan) alanları üretir."""
    temel = rec.get("temel_bilgiler") or {}
    pinout: dict = {}
    for entry in _pin_entries(rec):
        item = {"name": entry.get("ad") or "",
                "desc": entry.get("gorev") or entry.get("elektriksel") or "",
                # veri sayfası SINIRI ve bağlantı önerisi — görevden ayrı
                # tutulur; kart JSON'unda pinin yanında görünür
                "electrical": entry.get("elektriksel") or "",
                "connection": entry.get("baglanti") or ""}
        if entry.get("tip"):
            item["type"] = entry["tip"]
        pinout[_pinout_anahtari(entry, pinout)] = {k: v for k, v in item.items() if v}

    kategori = _clean(temel.get("komponent_tipi"))
    aile = _clean(temel.get("urun_ailesi"))
    if aile and aile.lower() not in kategori.lower():
        kategori = f"{kategori} ({aile})" if kategori else aile

    out = {
        "manufacturer": _clean(temel.get("uretici")),
        "category": kategori,
        "summary": _clean(temel.get("tanim")) or _clean(temel.get("kullanim_amaci")),
        "how_it_works": _clean(rec.get("ne_ise_yarar")),
        "key_specs": dict(rec.get("teknik_ozellikler") or {}),
        "pinout": pinout,
    }
    return {k: v for k, v in out.items() if v}


def temiz_pn(pn) -> str:
    """Açıklama eklenmiş parça numarasından yalnız numarayı çıkarır.

    Datasheet araçları numaraya not ekleyebiliyor: ``"EPCQ256SI16N (Ordering
    Code tablosunda EPCQ256 için; N = lead free)"`` → ``"EPCQ256SI16N"``.
    Yalnız parantez/köşeli parantez içi ve ";" sonrası atılır. Boşluklu parça
    numaraları gerçektir ("BSC190N15NS3 G", "PTS525 SK10 SMTR LFS") ve
    korunur; metin yalnız açıklamadan oluşuyorsa olduğu gibi döner.
    """
    ham = str(pn or "").strip()
    t = re.sub(r"\s*[\(\[][^)\]]*[\)\]]", " ", ham)
    t = re.sub(r"\s+", " ", t.split(";", 1)[0]).strip(" ,;:-")
    return t or ham


def normalize(rec: dict) -> dict:
    """Kaydı iki yönlü tamamlar: v2 bölümleri ↔ türev alanlar.

    Hangi biçimde yazılmış olursa olsun, dönen kayıtta **her ikisi de** bulunur.
    Dosyada zaten dolu olan alan EZİLMEZ — elle yapılmış ince ayar korunur.
    """
    if not isinstance(rec, dict):
        return rec
    out = dict(rec)
    # açıklamalı parça numarası: anahtar yalnız numara olur, açıklama korunur
    pn0 = out.get("part_number") or _clean((out.get("temel_bilgiler") or {})
                                           .get("parca_numarasi"))
    if pn0:
        pn1 = temiz_pn(pn0)
        if pn1 != str(pn0).strip():
            out["part_number"] = pn1
            out.setdefault("part_number_notu", str(pn0).strip())
    # "ne_ise_yarar": {"Aciklama": "…"} ve iç içe teknik özellikler: dosya
    # doğrudan kayıt biçiminde olsa da (parse_llm_json'dan geçmeden) düz metne
    ne = out.get("ne_ise_yarar")
    if isinstance(ne, (dict, list)):
        if isinstance(ne, dict) and all(_fold_key(k) in ("aciklama", "ozet", "metin",
                                                         "tanim") for k in ne):
            ne = list(ne.values())
        out["ne_ise_yarar"] = _as_text(ne)
    ts = out.get("teknik_ozellikler")
    if isinstance(ts, dict) and any(isinstance(v, (dict, list)) for v in ts.values()):
        out["teknik_ozellikler"] = _flat_specs(ts)
    if out.get("pinler"):
        pinler, gruplar = ayikla_gruplar(out["pinler"])
        out["pinler"] = pinler
        if gruplar:
            out["pin_gruplari"] = list(out.get("pin_gruplari") or []) + gruplar
    has_v2 = any(out.get(k) for k in
                 ("temel_bilgiler", "ne_ise_yarar", "teknik_ozellikler",
                  "pinler", "pin_gruplari"))
    if has_v2:
        for key, val in to_legacy(out).items():
            if not out.get(key):
                out[key] = val
    else:
        for key, val in from_legacy(out).items():
            if not out.get(key):
                out[key] = val
    if out.get("pinler"):
        out["pinler"] = _pin_entries(out)
    return out


def template(part_number: str, manufacturer: str = "") -> dict:
    """Elle doldurulacak boş kayıt — şablondaki dört bölümle."""
    return {
        "part_number": part_number,
        "aliases": [],
        "temel_bilgiler": {
            "uretici": manufacturer,
            "parca_numarasi": part_number,
            "komponent_tipi": "",
            "urun_ailesi": "",
            "kullanim_amaci": "",
            "tanim": "",
        },
        "ne_ise_yarar": "",
        "teknik_ozellikler": {},
        "pinler": [{"pin": "1", "ad": "", "tip": "", "gorev": "",
                    "elektriksel": "", "baglanti": "", "notlar": ""}],
        "pin_gruplari": [],
        # sayısal devre analizi verisi (opsiyonel, makine okur)
        "electrical": {},
        "notes": "",
        "datasheet": "",
        "source": "manuel",
    }


def format_record(rec: dict, part_number: str = "") -> str:
    """Kaydı şablonun dört bölümü hâlinde okunur metne çevirir."""
    rec = normalize(rec)
    temel = rec.get("temel_bilgiler") or {}
    lines: list[str] = []
    baslik = part_number or _clean(temel.get("parca_numarasi"))
    if baslik:
        lines.append(baslik)

    etiket = {"uretici": "Üretici", "parca_numarasi": "Parça numarası (MPN)",
              "komponent_tipi": "Komponent tipi", "urun_ailesi": "Ürün ailesi",
              "kullanim_amaci": "Ana kullanım amacı", "tanim": "Kısa tanım"}
    satirlar = [f"  {etiket[k]}: {temel[k]}" for k in TEMEL_ALANLAR
                if _clean(temel.get(k))]
    if satirlar:
        lines += ["", "1. TEMEL BİLGİLER"] + satirlar
    if _clean(rec.get("ne_ise_yarar")):
        lines += ["", "2. NE İŞE YARAR?", "  " + rec["ne_ise_yarar"]]
    specs = rec.get("teknik_ozellikler") or {}
    if specs:
        lines += ["", "3. TEKNİK ÖZELLİKLER"]
        lines += [f"  - {str(k).replace('_', ' ')}: {v}" for k, v in specs.items()]

    pinler = _pin_entries(rec)
    gruplar = rec.get("pin_gruplari") or []
    pin_notu = _clean(rec.get("pin_aciklama"))
    if pinler or gruplar or pin_notu:
        lines += ["", "4. PİNLER VE PİN FONKSİYONLARI"]
        if pin_notu:
            lines.append(f"  {pin_notu}")
        for g in gruplar:
            if isinstance(g, dict) and _clean(g.get("ad")):
                lines.append(f"  [{g['ad']}] {_clean(g.get('pinler'))} "
                             f"{_clean(g.get('aciklama'))}".rstrip())
        for entry in pinler:
            parts = [f"  {entry['pin']}"]
            if entry.get("ad"):
                parts.append(entry["ad"])
            if entry.get("tip"):
                parts.append(f"[{pinspec.type_label(entry['tip'])}]")
            if entry.get("gorev"):
                parts.append("— " + entry["gorev"])
            lines.append(" ".join(parts))
            for k, baslik2 in (("elektriksel", "elektriksel"),
                               ("baglanti", "bağlantı"), ("notlar", "not")):
                if entry.get(k):
                    lines.append(f"      {baslik2}: {entry[k]}")
    return "\n".join(lines)


# ------------------------------------------------------- LLM cevabı → kayıt
_ALIAS_KEYS = {
    # şablon başlıkları ve sık görülen İngilizce karşılıkları → kayıt anahtarı
    "temel bilgiler": "temel_bilgiler", "temel_bilgiler": "temel_bilgiler",
    "basic": "temel_bilgiler", "genel": "temel_bilgiler",
    "ne ise yarar": "ne_ise_yarar", "ne_ise_yarar": "ne_ise_yarar",
    "ne işe yarar": "ne_ise_yarar", "aciklama": "ne_ise_yarar",
    "teknik ozellikler": "teknik_ozellikler",
    "teknik_ozellikler": "teknik_ozellikler",
    "teknik özellikler": "teknik_ozellikler", "specs": "teknik_ozellikler",
    "pinler": "pinler", "pins": "pinler", "pinout": "pinler",
    # şablonun 4. bölüm başlığı tam haliyle de gelir
    "pinler ve pin fonksiyonlari": "pinler",
    "pinler ve fonksiyonlari": "pinler",
    "pin fonksiyonlari": "pinler",
    "pin_gruplari": "pin_gruplari", "pin gruplari": "pin_gruplari",
    "pin grupları": "pin_gruplari",
}
_TEMEL_ALIAS = {
    "uretici": "uretici", "üretici": "uretici", "manufacturer": "uretici",
    "parca numarasi": "parca_numarasi", "parca_numarasi": "parca_numarasi",
    "parça numarası": "parca_numarasi", "mpn": "parca_numarasi",
    # "(MPN)" parantez içindeyse zaten atılıyor; parantezsiz yazılırsa
    # ("Parca_Numarasi_MPN") anahtar eşleşmiyordu
    "parca numarasi mpn": "parca_numarasi", "parca no": "parca_numarasi",
    "urun kodu": "parca_numarasi", "uretici parca numarasi": "parca_numarasi",
    "komponent tipi": "komponent_tipi", "komponent_tipi": "komponent_tipi",
    "tip": "komponent_tipi",
    "urun ailesi": "urun_ailesi", "urun_ailesi": "urun_ailesi",
    "ürün ailesi": "urun_ailesi", "aile": "urun_ailesi",
    "kullanim amaci": "kullanim_amaci", "kullanim_amaci": "kullanim_amaci",
    "kullanım amacı": "kullanim_amaci", "ana kullanim amaci": "kullanim_amaci",
    "tanim": "tanim", "tanım": "tanim", "kisa tanim": "tanim",
    "kısa tanım": "tanim", "kisa ve anlasilir tanim": "tanim",
    "kisa ve detayli tanim": "tanim", "detayli tanim": "tanim",
    "kisa ve oz tanim": "tanim",
}
_PIN_ALIAS = {
    "pin": "pin", "pin numarasi": "pin", "pin numarası": "pin", "no": "pin",
    "ad": "ad", "pin adi": "ad", "pin adı": "ad", "name": "ad", "isim": "ad",
    "tip": "tip", "type": "tip", "pin tipi": "tip",
    "gorev": "gorev", "görev": "gorev", "gorevi": "gorev", "görevi": "gorev",
    "function": "gorev", "islev": "gorev",
    "elektriksel": "elektriksel", "elektriksel karakteristigi": "elektriksel",
    "elektriksel karakteristiği": "elektriksel", "elektriksel ozellik": "elektriksel",
    "baglanti": "baglanti", "bağlantı": "baglanti", "baglanti sekli": "baglanti",
    "bağlantı şekli": "baglanti",
    "notlar": "notlar", "not": "notlar", "diger": "notlar", "diğer": "notlar",
    "onemli diger elektriksel ayrintilar": "notlar",
    "onemli ayrintilar": "notlar",
}
# Pin GRUBU kaydının alanları — çok pinli parçalarda pin yerine öbek yazılır
_GRUP_ALIAS = {
    "ad": "ad", "grup": "ad", "grup adi": "ad", "grup adı": "ad",
    "oebek": "ad", "obek": "ad", "ad grup": "ad",
    "pinler": "pinler", "pin": "pinler", "pin sayisi": "pinler",
    "pin sayisi ve ornekler": "pinler", "pin listesi": "pinler",
    "ornek pinler": "pinler", "pin araligi": "pinler",
    "aciklama": "aciklama", "açıklama": "aciklama", "ozet": "aciklama",
    "gorev": "gorev", "gorevi": "gorev", "görevi": "gorev", "islev": "gorev",
    "elektriksel": "elektriksel", "elektriksel karakteristigi": "elektriksel",
    "elektriksel karakteristiği": "elektriksel",
    "baglanti": "baglanti", "baglanti sekli": "baglanti",
    "bağlantı şekli": "baglanti",
    "notlar": "notlar", "onemli ayrintilar": "notlar",
    "onemli diger elektriksel ayrintilar": "notlar",
}


_KEY_NOISE = None


def _fold_key(text) -> str:
    """Başlığı eşleme anahtarına indirger.

    Model başlıkları şablondaki gibi süslü gelir: "1. TEMEL BİLGİLER",
    "Parça numarası (MPN)", "NE İŞE YARAR?". Sıra numarası, parantez içi ek ve
    noktalama atılır; Türkçe harfler ASCII'ye katlanır.
    """
    global _KEY_NOISE
    if _KEY_NOISE is None:
        import re as _re
        # Sıra numarası: "1. TEMEL BİLGİLER", "1) TEMEL", "1_TEMEL_BILGILER",
        # "1 TEMEL". Ayraç ALT ÇİZGİ de olabilir — bazı üreticiler başlıkları
        # dosya adı gibi yazıyor ve o zaman bölüm hiç tanınmıyordu.
        # Sondaki bakış (lookahead) yanlış kırpmayı engeller: numaradan sonra
        # en az İKİ harf gelmeli, yoksa "3V3_Rail" / "5_V_Besleme" gibi gerçek
        # değerlerin başı yenirdi.
        _KEY_NOISE = (_re.compile(r"^\s*\d{1,2}\s*[.)_]?\s*(?=[^\W\d_]{2,})"),
                      _re.compile(r"\([^)]*\)"),         # "(MPN)" parantez eki
                      _re.compile(r"[^\w\s]+$"))         # sondaki "?" ":" vb.
    from ..parsers.bom import _norm
    t = str(text)
    for pat in _KEY_NOISE:
        t = pat.sub(" ", t)
    return _norm(t)


def bolum_basligi_mi(key) -> bool:
    """Bu anahtar şablonun bir BÖLÜM başlığı mı? ("3_TEKNIK_OZELLIKLER")

    Bölüm başlığı tanınmazsa kayıt "parça numarası → kayıt" sözlüğü sanılır ve
    başlığın kendisi parça numarası olarak yazılır. Bu süzgeç o sessiz hatayı
    gürültülü hale getirir.
    """
    return _fold_key(key) in _ALIAS_KEYS


def _remap(obj, alias: dict, prefix: bool = False) -> dict:
    """Sözlük anahtarlarını şablon adlarına eşler (tanınmayanlar korunur).

    ``prefix`` açıkken başlığın **başlangıcı** da eşleşir: bölüm başlıkları
    şablondakinden uzun gelebilir ("PİNLER VE PİN FONKSİYONLARI - TAM LİSTE").
    En uzun eşleşme kazanır; sözcük sınırı aranır ki "pins" başka bir başlığın
    içine denk gelmesin.
    """
    out: dict = {}
    uzun = sorted(alias, key=len, reverse=True) if prefix else ()
    for key, val in (obj or {}).items():
        k = _fold_key(key)
        ad = alias.get(k)
        if ad is None and prefix:
            ad = next((alias[a] for a in uzun if k.startswith(a + " ")), None)
        out[ad or str(key)] = val
    return out


# Datasheet'ten üretilen JSON'larda bilgi bulunmayan alan boş bırakılmaz,
# "Datasheet'te belirtilmemiştir." / "Geçerli değildir." gibi bir YER TUTUCU
# yazılır. Bu bir veri değildir: kayda değer olarak girerse pin numarası,
# gerilim aralığı ya da bağlantı bilgisi "varmış gibi" görünür. Yalnız
# BAŞKA HİÇBİR ŞEY içermeyen yer tutucu boş sayılır; "Geçerli değildir (iki
# terminalli diyot)." gibi açıklamalı metin korunur.
_YER_TUTUCU = re.compile(
    r"^\s*(?:datasheet'?\s*(?:te|de|’te|'de)?\s*)?"
    r"(?:belirtilme(?:miş|mis)(?:tir)?|verilme(?:miş|mis)(?:tir)?|"
    r"bulunma(?:mak|mış|mis)(?:tadır|tir)?|geçerli değil(?:dir)?|"
    r"gecerli degil(?:dir)?|uygulanamaz|bilinmiyor|yok|n/?a|none|null|"
    r"not (?:specified|applicable|available)|-+|—)\s*[.!]*\s*$", re.I)


def yer_tutucu_mu(text) -> bool:
    """Metin yalnız 'bilgi yok' anlamına gelen bir yer tutucu mu?"""
    return isinstance(text, str) and bool(_YER_TUTUCU.match(text))


def _as_text(value) -> str:
    """Metin, liste ya da sözlüğü tek metne indirger (LLM biçimi serbesttir)."""
    if value in (None, ""):
        return ""
    if isinstance(value, str):
        return "" if yer_tutucu_mu(value) else value.strip()
    if isinstance(value, (list, tuple)):
        return " ".join(x for x in (_as_text(v) for v in value) if x)
    if isinstance(value, dict):
        return " · ".join(f"{k}: {_as_text(v)}" for k, v in value.items()
                          if _as_text(v))
    return str(value)


def _spec_basligi(key) -> str:
    """Özellik başlığını okunur hale getirir — BÜYÜK/küçük harfe dokunmadan.

    Bazı kayıtlar başlıkları dosya adı gibi yazar: ``Paket_Tipi``,
    ``OVP_UVP_OCP_SCP_OTP_Reverse_Current_Voltage``. Boşluk hiç yoksa alt
    çizgiler boşluğa çevrilir; kısaltmaların yazımı korunur. Zaten boşluk
    içeren başlığa dokunulmaz — oradaki alt çizgi bilinçli olabilir
    (``VDD_1 pini`` gibi).
    """
    text = str(key)
    if "_" in text and " " not in text:
        text = text.replace("_", " ").strip()
    return text or str(key)


# Teknik özellik başlıklarının veritabanındaki STANDART adları. Kayıtlar
# başlıkları farklı yazar ("Paket_Tipi", "PAKET TİPİ", "Paket tipi"); hepsi
# aynı ada indirgenmezse aynı bilgi üç ayrı satır olur ve arayan bulamaz.
_STANDART_OZELLIK = {
    "paket tipi": "Paket tipi",
    "arayuz tipi": "Arayüz tipi",
    "protokol ozellikleri": "Protokol özellikleri",
    "kanal giris cikis sayisi": "Kanal / giriş / çıkış sayısı",
    "calisma modlari": "Çalışma modları",
    "besleme cikis gerilim araligi": "Besleme / çıkış gerilimi aralığı",
    "besleme cikis gerilimi araligi": "Besleme / çıkış gerilimi aralığı",
    "onerilen besleme gerilimi": "Önerilen besleme gerilimi",
    "besleme cikis akimi": "Besleme / çıkış akımı",
    "standby akimi ve aktif akim": "Standby akımı ve Aktif akım",
    "guc tuketimi ve modlari": "Güç tüketimi ve modları",
    "enable reset ozellikleri": "Enable / Reset vb. özellikler",
    "enable reset vb ozellikler": "Enable / Reset vb. özellikler",
    "logic high low seviyeleri": "Logic HIGH / LOW seviyeleri",
    "input output impedans bilgileri": "Input / output impedans bilgileri",
    "pull up pull down gereksinimleri": "Pull up / pull down gereksinimleri",
    "direction bilgileri": "Direction bilgileri",
    "response time bilgileri": "Response time bilgileri",
    "sampling bilgileri": "Sampling bilgileri",
    "cozunurluk bilgileri": "Çözünürlük bilgileri",
    "sicaklik araligi": "Sıcaklık aralığı",
    "nem araligi": "Nem aralığı",
    "esd rating bilgileri": "ESD rating bilgileri",
    "malzeme icin onemli diger elektriksel ozellikler":
        "Malzeme için önemli diğer elektriksel özellikler",
}
# uzun başlıklar yalnız BAŞLANGICIYLA tanınır ("OVP_UVP_OCP_SCP_OTP_reverse…")
_STANDART_ONEK = (
    ("ovp uvp ocp", "OVP - UVP - OCP - SCP - OTP - reverse current/voltage vb. özellikler"),
    ("frekans bant genisligi", "Frekans / bant genişliği ve diğer frekans / saat özellikleri"),
    ("setup hold rise fall", "Setup / Hold / Rise / Fall time / Timeout ve diğer zaman özellikleri"),
    ("kazanc oranlari", "Kazanç oranları"),
)
# Şablonun 5.–15. bölümleri (datasheet'ten üretilen genişletilmiş JSON).
# Kaydın yapısı değişmesin diye ayrı alan açılmaz; teknik özelliklere bu
# başlıklarla girer — form, arama ve kontrol katmanı onları oradan okur.
EK_BOLUMLER = {
    "mutlak maksimum degerler": "Mutlak maksimum değerler",
    "onerilen calisma kosullari": "Önerilen çalışma koşulları",
    "elektriksel karakteristikler": "Elektriksel karakteristikler",
    "zamanlama": "Zamanlama",
    "guc baslatma ve siralama": "Güç başlatma ve sıralama",
    "kullanilmayan ve ozel pin kurallari": "Kullanılmayan ve özel pin kuralları",
    "uygulama devresi ve harici elemanlar": "Uygulama devresi ve harici elemanlar",
    "yerlesim termal emi": "Yerleşim, termal ve EMI",
    "register komut arayuz": "Register / komut arayüzü",
    "dogrulama kontrol listesi": "Doğrulama kontrol listesi",
    "datasheette olmayan ve belirsiz": "Datasheet'te olmayan ve belirsiz bilgiler",
}


def _ek_bolum_adi(key) -> str | None:
    k = _fold_key(key)
    if k in EK_BOLUMLER:
        return EK_BOLUMLER[k]
    return next((v for a, v in EK_BOLUMLER.items() if k.startswith(a + " ")), None)


def _ozellik_adi(key) -> str:
    k = _fold_key(key)
    if k in _STANDART_OZELLIK:
        return _STANDART_OZELLIK[k]
    for onek, ad in _STANDART_ONEK:
        if k.startswith(onek):
            return ad
    return _spec_basligi(key)


def _metin_blogu(value) -> str:
    """Bölüm metni: satır yapısı korunur (madde listesi, tablo, kontrol listesi)."""
    if isinstance(value, (list, tuple)):
        return "\n".join(x for x in (_metin_blogu(v) for v in value) if x)
    if isinstance(value, dict):
        return "\n".join(f"{_spec_basligi(k)}: {t}" for k, v in value.items()
                         if (t := _metin_blogu(v)))
    return _as_text(value)


def _flat_specs(value) -> dict:
    """3. bölümü ``{başlık: değer}`` sözlüğüne indirger (iç içe olabilir)."""
    out: dict = {}
    if isinstance(value, dict):
        for key, val in value.items():
            if isinstance(val, dict):
                for k2, v2 in _flat_specs(val).items():
                    out[f"{_ozellik_adi(key)} · {k2}"] = v2
            elif isinstance(val, (list, tuple)) and val and \
                    all(isinstance(v, str) for v in val):
                if _metin_blogu(val):
                    out[_ozellik_adi(key)] = _metin_blogu(val)
            elif _as_text(val):
                out[_ozellik_adi(key)] = _as_text(val)
    elif isinstance(value, (list, tuple)):
        for item in value:
            if isinstance(item, dict) and len(item) == 1:
                out.update(_flat_specs(item))
            elif isinstance(item, dict):
                key = _as_text(item.get("ozellik") or item.get("baslik")
                               or item.get("ad"))
                val = _as_text(item.get("deger") or item.get("value"))
                if key and val:
                    out[key] = val
            elif ":" in _as_text(item):
                key, _, val = _as_text(item).partition(":")
                if key.strip() and val.strip():
                    out[key.strip()] = val.strip()
    return out


def _pin_bolumu(value) -> tuple[list, list, str]:
    """4. bölümü ``(pin listesi, grup listesi, açıklama)`` diye ayırır.

    Bölüm üç ayrı biçimde gelebilir:

    ``[ {...}, {...} ]``            doğrudan pin listesi
    ``{ "1": {...}, "2": {...} }``  pin numarası anahtarlı sözlük
    ``{ "Aciklama": "…",            çok pinli parçalarda GRUPLANMIŞ biçim —
        "Pin_Gruplari": [ … ] }``   pin listesi hiç yoktur

    Sonuncusu tanınmıyordu: sözlüğün her anahtarı bir pin sanılıyor,
    "Aciklama" pin numarası oluyor ve grup listesi tek satıra eziliyordu.
    """
    if value is None:
        return [], [], ""
    if isinstance(value, list):
        return value, [], ""
    if not isinstance(value, dict):
        return [], [], ""

    pinler: list = []
    gruplar: list = []
    notlar: list[str] = []
    kalan: dict = {}
    for key, val in value.items():
        k = _fold_key(key)
        if "grup" in k and isinstance(val, list):
            gruplar += val
        elif k in ("pinler", "pin listesi", "pins") and isinstance(val, list):
            pinler += val
        elif k in ("aciklama", "not", "notlar", "ozet") and _as_text(val):
            notlar.append(_as_text(val))
        else:
            kalan[key] = val
    # geriye kalan anahtarlar "pin numarası → künye" sözlüğüdür
    if not pinler and not gruplar:
        pinler = [{**(v if isinstance(v, dict) else {"ad": v}), "pin": k}
                  for k, v in kalan.items()]
    return pinler, gruplar, " ".join(notlar)


def parse_llm_json(data) -> dict:
    """LLM'in JSON cevabını kayda çevirir (anahtar adlarında toleranslı).

    Model başlıkları Türkçe/İngilizce, düz/iç içe, liste/sözlük verebilir;
    hepsi şablonun dört bölümüne indirgenir. Hiç içerik yoksa boş sözlük.
    """
    if not isinstance(data, dict):
        return {}
    top = _remap(data, _ALIAS_KEYS, prefix=True)
    rec: dict = {}

    temel = _remap(top.get("temel_bilgiler") or {}, _TEMEL_ALIAS)
    temel = {k: _as_text(v) for k, v in temel.items()
             if k in TEMEL_ALANLAR and _as_text(v)}
    if temel:
        rec["temel_bilgiler"] = temel
    ne = top.get("ne_ise_yarar")
    # {"Aciklama": "…"} biçiminde gelirse "Aciklama: …" öneki metne girmesin
    if isinstance(ne, dict) and all(_fold_key(k) in ("aciklama", "ozet", "metin",
                                                     "tanim") for k in ne):
        ne = [v for v in ne.values()]
    if _as_text(ne):
        rec["ne_ise_yarar"] = _as_text(ne)
    specs = _flat_specs(top.get("teknik_ozellikler"))
    for key, val in data.items():
        ad = _ek_bolum_adi(key)
        if ad and _metin_blogu(val):
            specs[ad] = _metin_blogu(val)
    if specs:
        rec["teknik_ozellikler"] = specs

    raw_pins, raw_gruplar, pin_notu = _pin_bolumu(top.get("pinler"))
    if top.get("pin_gruplari"):
        raw_gruplar = list(raw_gruplar) + list(top["pin_gruplari"])

    pinler = []
    for item in raw_pins or []:
        if not isinstance(item, dict):
            continue
        entry = {k: _as_text(v) for k, v in _remap(item, _PIN_ALIAS).items()
                 if k in PIN_ALANLAR and _as_text(v)}
        # Datasheet pin NUMARASI vermiyorsa (iki uçlu diyot, SOT-323 MOSFET…)
        # pin ADIYLA tutulur ("Anode", "Cathode", "G") — numara uydurulmaz.
        if not entry.get("pin") and entry.get("ad"):
            entry["pin"] = entry["ad"]
        if entry.get("pin"):
            pinler.append(entry)
    if pinler:
        rec["pinler"] = pinler

    gruplar = []
    for item in raw_gruplar or []:
        if not isinstance(item, dict):
            continue
        g = _remap(item, _GRUP_ALIAS)
        # Grubun görev/elektriksel/bağlantı/not alanları TEK açıklamada
        # toplanır: grup kaydının üç alanı vardır (ad · pinler · açıklama).
        ek = [_as_text(g.get(k)) for k in
              ("gorev", "elektriksel", "baglanti", "notlar")]
        aciklama = " · ".join(x for x in [_as_text(g.get("aciklama"))] + ek if x)
        kayit = {"ad": _as_text(g.get("ad")),
                 "pinler": _as_text(g.get("pinler")),
                 "aciklama": aciklama}
        if kayit["ad"] or kayit["pinler"]:
            gruplar.append({k: v for k, v in kayit.items() if v})
    if gruplar:
        rec["pin_gruplari"] = gruplar
    if pin_notu:
        rec["pin_aciklama"] = pin_notu
    if not rec:
        return {}
    # Kaydın KİMLİĞİ tek yerde dursun: şablonun 1. bölümündeki parça numarası
    # üst düzey ``part_number``a da yazılır. Yazılmazsa kaydı okuyan her yer
    # (kayıt seçme listesi, form, birleştirme) parçayı ayrı ayrı aramak
    # zorunda kalıyor ve biri unutulduğunda kayıt "adsız" görünüyordu.
    pn = _clean((rec.get("temel_bilgiler") or {}).get("parca_numarasi"))
    if pn:
        rec.setdefault("part_number", pn)
    return normalize(rec)
