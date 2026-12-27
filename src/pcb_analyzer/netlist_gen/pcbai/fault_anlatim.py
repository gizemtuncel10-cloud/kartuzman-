"""Arıza analizi cevabının LLM ile anlatılması. LLM yalnız anlatır, bulgu
üretmez.

Arıza etki analizi (``fault.py``) sonuçları deterministiktir: hesap,
regülatör oranı, güç ağacı, kural ve veri sayfası. Kurum içi LLM (Kimi/Qwen)
yalnız bu bulguları bir test mühendisinin yazacağı gibi akıcı Türkçeye
çevirir: önce ne olur, sonra neden, sonra nasıl yakalanır.

LLM'in "anlatırken" bilgi uydurmaması DENETLENİR (``uydurma_denetimi``):

* Cevaptaki her SAYI bulgularda geçmeli; yalnız yuvarlama farkına (±%1)
  izin verilir.
* Cevaptaki her parça, net ya da refdes biçimli kelime bulgularda geçmeli.

Denetimden geçmeyen anlatım ATILIR ve deterministik cevap döner. Her
durumda deterministik cevap "kanıt" olarak anlatımın altına eklenir.
"""
from __future__ import annotations

import json
import re

from .model import Board

SISTEM = (
    "Sen deneyimli bir elektronik kart test ve tasarım mühendisisin. Sana bir "
    "parçanın tek bir arıza modu için DETERMİNİSTİK devre analizi bulguları "
    "JSON olarak verilecek. Görevin bu bulguları teknik, akıcı ve kısa Türkçe "
    "ile anlatmak: 1) ne olur (sonuç zinciri, en önemli etkiden başla), "
    "2) neden olur (bulgudaki hesap/kanıt), 3) testte nasıl yakalanır.\n"
    "KESİN KURALLAR:\n"
    "- Bulgularda OLMAYAN hiçbir parça, net, pin, sayı, birim ya da sonuç "
    "ekleme. Genel bilgiyle tamamlama yapma.\n"
    "- Sayıları ve adları bulgudaki gibi aynen kullan.\n"
    "- Güveni 'düşük' ya da 'orta' olan bulguları 'olası/muhtemel' diye yaz; "
    "'dinamik' işaretli olanların DC ölçümde görülmeyebileceğini belirt.\n"
    "- Madde işareti kullanma; en fazla 3 kısa paragraf yaz."
)


def _bulgu_paketi(sonuc: dict) -> dict:
    return {
        "parca": sonuc.get("refdes"),
        "ariza_modu": sonuc.get("etiket"),
        "onem": sonuc.get("onem"),
        "bulgular": [{"metin": e["metin"], "kaynak": e["kaynak"],
                      "guven": e["guven"], **({"dinamik": True} if e.get("dinamik") else {})}
                     for e in sonuc.get("etkiler") or []],
        "tasarim_bulgulari": sonuc.get("tasarim") or [],
        "test_yollari": (sonuc.get("test") or {}).get("yollar") or [],
        "notlar": sonuc.get("notlar") or [],
        "ozet": sonuc.get("ozet"),
    }


_SAYI = re.compile(r"(?<![A-Za-z_])[-−]?\d+(?:[.,]\d+)?")
_REFDES = re.compile(r"\b[A-Z]{1,4}\d{2,5}[A-Z]?\b")


def _sayilar(metin: str) -> list[float]:
    out = []
    for t in _SAYI.findall(metin):
        try:
            out.append(float(t.replace(",", ".").replace("−", "-")))
        except ValueError:
            pass
    return out


def uydurma_denetimi(metin: str, kaynak: str, board: Board | None = None) -> list[str]:
    """LLM metninde kaynakta olmayan sayı ve ad listesi; boşsa metin temizdir."""
    sorun: list[str] = []
    # refdes/net içindeki rakamlar ayrı "sayı" sayılmasın
    temiz = _REFDES.sub(" ", metin)
    if board is not None:
        for n in sorted(board.nets, key=len, reverse=True):
            if len(n) >= 2 and n in temiz:
                temiz = temiz.replace(n, " ")
    kaynak_sayi = _sayilar(kaynak)
    for x in _sayilar(temiz):
        if not any(abs(x - s) <= max(0.01 * abs(s), 1e-9) or
                   abs(abs(x) - abs(s)) <= max(0.01 * abs(s), 1e-9) for s in kaynak_sayi):
            # paragraf numarası gibi küçük tamsayılar ("1)", "2.") sorun değil
            if float(x).is_integer() and 0 < x <= 3:
                continue
            sorun.append(f"sayı {x:g}")
    for t in set(_REFDES.findall(metin)):
        if t not in kaynak:
            sorun.append(f"ad {t}")
    if board is not None:
        for n in board.nets:
            if len(n) >= 3 and re.search(rf"(?<![\w.]){re.escape(n)}(?![\w.])", metin) \
                    and n not in kaynak:
                sorun.append(f"net {n}")
    return sorted(set(sorun))


def anlat(board: Board, sonuc: dict, llm=None) -> dict:
    """``ne_olur`` sonucunu anlatır.

    Dönüş: ``{"metin", "llm": bool, "red": [...]}``. LLM yoksa, cevap
    vermezse ya da denetimden geçmezse deterministik cevap döner."""
    from .fault import cevap_metni
    kanit = cevap_metni(board, sonuc)
    if llm is None or sonuc.get("hata") or not sonuc.get("etkiler"):
        return {"metin": kanit, "llm": False, "red": []}
    try:
        if not llm.available():
            return {"metin": kanit, "llm": False, "red": []}
        paket = _bulgu_paketi(sonuc)
        cevap = llm.generate("Bulgular (JSON):\n" + json.dumps(paket, ensure_ascii=False,
                                                                indent=1),
                             system=SISTEM, temperature=0.1)
    except Exception as e:  # noqa: BLE001 — LLM hatası analizi düşürmez
        return {"metin": kanit, "llm": False, "red": [f"LLM hatası: {e}"]}
    cevap = (cevap or "").strip()
    if not cevap:
        return {"metin": kanit, "llm": False, "red": ["LLM boş cevap verdi"]}
    kaynak = json.dumps(paket, ensure_ascii=False) + "\n" + kanit
    sorun = uydurma_denetimi(cevap, kaynak, board)
    if sorun:
        return {"metin": kanit + "\n(LLM anlatımı bulgularda olmayan bilgi içerdiği "
                                 "için kullanılmadı: " + ", ".join(sorun[:5]) + ")",
                "llm": False, "red": sorun}
    return {"metin": cevap + "\n\n— Kanıt (deterministik analiz) —\n" + kanit,
            "llm": True, "red": []}
