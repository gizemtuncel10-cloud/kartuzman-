"""Üretilen JSON'lara bütünlük mührü — elle yapılan değişikliği yakalar.

Doğrulayıcı (``pcbai verify``) JSON'u kendi içinde tutarlılık, kaynağa karşı
tur ve analizin yeniden hesabıyla denetler. Ama bir parçanın ``value``,
``description``, ``footprint`` gibi alanını elle değiştirmek bu denetimlerin
hiçbirini bozmaz: dosya yine kendi içinde tutarlıdır. Bu yüzden dosya
YAZILIRKEN içeriğin özeti (SHA-256) dosyaya ``integrity`` alanı olarak konur;
doğrulama özeti yeniden hesaplar, tutmazsa dosya üretimden sonra
değiştirilmiştir.

Özet kanonik JSON'dan hesaplanır (anahtarlar sıralı, boşluksuz): dosyayı bir
düzenleyicide açıp yalnız girintiyi değiştirmek mührü BOZMAZ, içerikteki tek
bir karakter değişikliği bozar. Hangi parçanın / netin / bölümün değiştiğini
söyleyebilmek için ayrıca parça, net ve bölüm başına kısa özetler tutulur.

Bu bir güvenlik imzası DEĞİLDİR: özeti bilerek yeniden hesaplayan biri onu
geçebilir. Amaç yanlışlıkla ya da test amacıyla yapılan elle düzenlemeyi
görünür kılmaktır.
"""
from __future__ import annotations

import hashlib
import json

ALAN = "integrity"
SURUM = 1


def _kanonik(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")


def _ozet(obj, n: int | None = None) -> str:
    h = hashlib.sha256(_kanonik(obj)).hexdigest()
    return h[:n] if n else h


def _icerik(doc: dict) -> dict:
    return {k: v for k, v in doc.items() if k != ALAN}


def _kimlikli(items, anahtar: str) -> dict[str, str]:
    """Liste öğelerinin kimliğe göre kısa özetleri (refdes / net adı)."""
    out: dict[str, str] = {}
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and isinstance(item.get(anahtar), str):
            out[item[anahtar]] = _ozet(item, 12)
    return out


def hesapla(doc: dict) -> dict:
    """``doc`` için mühür sözlüğünü hesaplar (``doc`` değişmez)."""
    icerik = _icerik(doc)
    return {
        "surum": SURUM,
        "algoritma": "sha256",
        "ozet": _ozet(icerik),
        "bolumler": {k: _ozet(v, 16) for k, v in sorted(icerik.items())},
        "parcalar": _kimlikli(icerik.get("components"), "refdes"),
        "netler": _kimlikli(icerik.get("nets"), "name"),
        "not": ("Dosya yazılırken hesaplandı. İçerikte elle yapılan her "
                "değişiklik doğrulamada HATA verir; dosyayı yeniden üretin."),
    }


def muhurle(doc: dict) -> dict:
    """Mührü ``doc`` içine yazar ve ``doc``u döndürür (yerinde)."""
    doc.pop(ALAN, None)
    doc[ALAN] = hesapla(doc)
    return doc


GENISLIK = 140


def kompakt(obj, genislik: int = GENISLIK, girinti: int = 2) -> str:
    """Okunur ama kısa JSON metni: satıra sığan dizi/nesne tek satıra yazılır.

    ``json.dumps(indent=2)`` her skaleri ayrı satıra koyar; büyük bir kartta
    satırların yarısı yalnız ``[``, ``]``, ``0.0,`` gibi kırıntılardır. Burada
    alt öğeleri tek satıra sığan ve toplam uzunluğu ``genislik``i aşmayan
    kaplar satır içi yazılır. İçerik birebir aynıdır (``json.loads`` aynı
    nesneyi verir; mühür kanonik içerikten hesaplandığı için etkilenmez).
    """
    def tek(x) -> str:
        return json.dumps(x, ensure_ascii=False)

    def yaz(x, duzey: int) -> str:
        if isinstance(x, dict):
            if not x:
                return "{}"
            parcalar = [f"{tek(str(k))}: {yaz(v, duzey + 1)}" for k, v in x.items()]
            ac, kapa = "{", "}"
        elif isinstance(x, (list, tuple)):
            if not x:
                return "[]"
            parcalar = [yaz(v, duzey + 1) for v in x]
            ac, kapa = "[", "]"
        else:
            return tek(x)
        if not any("\n" in p for p in parcalar):
            satir = ac + ", ".join(parcalar) + kapa
            if len(satir) + duzey * girinti <= genislik:
                return satir
        ic = " " * ((duzey + 1) * girinti)
        return (ac + "\n" + ",\n".join(ic + p for p in parcalar) + "\n"
                + " " * (duzey * girinti) + kapa)

    return yaz(obj, 0)


def json_yaz(path: str, doc: dict) -> None:
    """Mühürleyip UTF-8 olarak yazar — üretilen her JSON bu yoldan geçmeli.
    Biçim: ``kompakt`` (kısa kaplar tek satırda; içerik aynı)."""
    muhurle(doc)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(kompakt(doc))
        fh.write("\n")


def ayir(doc):
    """(mühürsüz içerik, mühür ya da None). ``doc`` değişmez."""
    if not isinstance(doc, dict) or ALAN not in doc:
        return doc, None
    return _icerik(doc), doc[ALAN]


def denetle(doc: dict) -> dict:
    """Mührü doğrular.

    Dönen sözlük: ``durum`` ∈ {"yok", "gecersiz", "tamam", "bozuk"} ve bozuksa
    ``degisen`` listesi: (tür, kimlik, ne) üçlüleri — tür "parça" / "net" /
    "bölüm", ne "değişti" / "eklendi" / "silindi".
    """
    icerik, muhur = ayir(doc)
    if muhur is None:
        return {"durum": "yok", "degisen": []}
    if not isinstance(muhur, dict) or not isinstance(muhur.get("ozet"), str):
        return {"durum": "gecersiz", "degisen": []}
    if _ozet(icerik) == muhur["ozet"]:
        return {"durum": "tamam", "degisen": []}

    simdi = hesapla(icerik)
    degisen: list[tuple[str, str, str]] = []
    for tur, alan in (("parça", "parcalar"), ("net", "netler")):
        eski = muhur.get(alan) if isinstance(muhur.get(alan), dict) else {}
        yeni = simdi[alan]
        for k in sorted(set(eski) | set(yeni)):
            if k not in yeni:
                degisen.append((tur, k, "silindi"))
            elif k not in eski:
                degisen.append((tur, k, "eklendi"))
            elif eski[k] != yeni[k]:
                degisen.append((tur, k, "değişti"))
    eski_b = muhur.get("bolumler") if isinstance(muhur.get("bolumler"), dict) else {}
    ayrintili = {"components" if t == "parça" else "nets"
                 for t, _, _ in degisen}
    for k in sorted(set(eski_b) | set(simdi["bolumler"])):
        if k in ayrintili:
            continue   # parça/net düzeyinde zaten ayrıntılı söylendi
        if k not in simdi["bolumler"]:
            degisen.append(("bölüm", k, "silindi"))
        elif k not in eski_b:
            degisen.append(("bölüm", k, "eklendi"))
        elif eski_b[k] != simdi["bolumler"][k]:
            degisen.append(("bölüm", k, "değişti"))
    return {"durum": "bozuk", "degisen": degisen}
