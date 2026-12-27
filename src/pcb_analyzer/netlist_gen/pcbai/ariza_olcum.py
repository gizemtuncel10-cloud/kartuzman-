"""Arıza analizinin doğruluğunu ölçer: beklenen cevaplı soru seti (Excel/CSV)
ile sistemin cevapları karşılaştırılır.

Mühendisin elindeki tablo ("C0901 dizilmezse ne olur?" → beklenen cevap) bir
TEST SETİ olarak kullanılır. Her soru için:

1. Soru çözülür (``fault.soru_coz``): hangi parça, hangi arıza modu, hangi
   değer. Çözülemeyen soru "anlaşılmadı" sayılır ve puanı 0'dır.
2. Arıza analizi o an çalıştırılır (``fault.ne_olur``) ve cevap metni üretilir.
3. Beklenen cevabın ANAHTARLARI çıkarılır: kartta geçen parça ve net adları,
   birimli sayılar (1.5 V, 20 ms, 2 mΩ), adres kalıpları (1001111) ve
   mühendislik kavramları (charge pump, shoot-through, regülasyon, reset …).
   Tabloda "Anahtar kelimeler" sütunu varsa bunlar doğrudan kullanılır.
4. Puan, cevapta bulunan anahtarların oranıdır (0–100). Sayılar ±%5
   toleransla eşleşir; Türkçe karakter ve büyük/küçük harf farkı yok sayılır.

Puan anlamsal doğruluğun TAM ölçüsü değildir; tablo büyüdükçe "sistem nerede
eksik" sorusuna güvenilir cevap verir. Eksik anahtarlar raporda tek tek
listelenir; iyileştirme bunlara bakılarak yapılır.

Kullanım: ``pcbai ariza-olc board_X.json sorular.xlsx`` ya da arayüzde Arıza
analizi sekmesindeki "Soru setiyle ölç" düğmesi.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import zipfile
import xml.etree.ElementTree as ET

from . import fault
from .model import Board

# ------------------------------------------------------------ metin normalizasyonu
_TR = str.maketrans({"ı": "i", "İ": "i", "ş": "s", "Ş": "s", "ğ": "g", "Ğ": "g",
                     "ü": "u", "Ü": "u", "ö": "o", "Ö": "o", "ç": "c", "Ç": "c",
                     "â": "a", "î": "i", "û": "u"})


def _norm(metin: str) -> str:
    t = str(metin or "").translate(_TR).lower()
    t = t.replace("µ", "u").replace("μ", "u").replace("Ω", "ohm").replace("ω", "ohm")
    return re.sub(r"\s+", " ", t)


# (kavram adı, beklenen/cevap metninde arama kalıbı — normalize metinde)
KAVRAMLAR: list[tuple[str, str]] = [
    ("charge pump", r"charge\s*pump|sarj\s*pompa|\bvcp\b"),
    ("bootstrap", r"bootstrap"),
    ("gate sürme", r"\bgate|kapi\s*sur"),
    ("üst MOSFET (high-side)", r"high[\s-]*side|ust\s*(?:taraf|mosfet|fet|anahtar)"),
    ("alt MOSFET (low-side)", r"low[\s-]*side|alt\s*(?:taraf|mosfet|fet|anahtar)"),
    ("shoot-through", r"shoot[\s-]*through|capraz\s*iletim|cross[\s-]*conduct"),
    ("kısa devre", r"kisa\s*devre|\bshort"),
    ("FAULT bildirimi", r"\bn?fault|\bflt\b|ariza\s*(?:cikis|bildir|pin)"),
    ("regülasyon kaybı", r"regule\s*edil|regulasyon|kontrolsuz|regulate"),
    ("aşırı gerilim", r"asiri\s*gerilim|overvoltage|yuksek\s*gerilim"),
    ("düşük gerilim / UVLO", r"uvlo|dusuk\s*gerilim|undervoltage"),
    ("yüzer (float)", r"yuzer|floating|\bfloat|bosta|bos\s*kal"),
    ("adres", r"\badres|\baddress"),
    ("I2C", r"\bi2c|\bsmbus"),
    ("reset", r"\breset|resette"),
    ("osilasyon / kararlılık", r"osilasyon|salinim|kararsiz|kararlilik|oscillat"),
    ("akım ölçümü", r"akim\s*olc|akim\s*alg|current\s*sens|sont|shunt"),
    ("referans", r"referans|\bvref|reference"),
    ("hasar / yanma", r"hasar|yanar|yanik|zarar|tahrip|damage"),
    ("beslemesiz / çalışmaz", r"beslemesiz|calismaz|calisamaz|devre\s*disi|kapali\s*kal"),
    ("ısınma / kayıp", r"isin|kayip|termal"),
    ("anahtarlama hızı", r"anahtarlama|switching|dv/dt|yavas\s*kapan|hizli\s*kapat"),
    ("motor fazı", r"\bfaz\b|faz\s*(?:hatti|dugum)|phase"),
    ("ölçek / kazanç", r"olcek|kazanc|gain|\bx\s*2\b|iki\s*kat"),
    ("açılmaz / iletime geçmez", r"acilmaz|iletime\s*gec(?:e|mi)|suremez|surulemez"),
]

_BIRIMLI = re.compile(
    r"(?<![a-z0-9_.])(\d+(?:[.,]\d+)?)\s*(mv|v|ma|ua|a|kohm|mohm|ohm|k|r|uf|nf|pf|ms|us|s|mhz|khz|hz|°c|mw|w)"
    r"(?![a-z])")
_ADRES = re.compile(r"\b(?:0x[0-9a-f]{2}|[01]{7,8})\b")
_BIRIM_ES = {"kohm": ("ohm", 1e3), "k": ("ohm", 1e3), "mohm": ("ohm", None),
             "ohm": ("ohm", 1.0), "r": ("ohm", 1.0), "mv": ("v", 1e-3), "v": ("v", 1.0),
             "ma": ("a", 1e-3), "ua": ("a", 1e-6), "a": ("a", 1.0),
             "uf": ("f", 1e-6), "nf": ("f", 1e-9), "pf": ("f", 1e-12),
             "ms": ("s", 1e-3), "us": ("s", 1e-6), "s": ("s", 1.0),
             "mhz": ("hz", 1e6), "khz": ("hz", 1e3), "hz": ("hz", 1.0),
             "mw": ("w", 1e-3), "w": ("w", 1.0), "°c": ("c", 1.0)}


def _birimli_sayilar(norm_metin: str, ham: str = "") -> list[tuple[str, float, str]]:
    """Normalize metindeki birimli sayılar → (sınıf, SI değer, yazım)."""
    out = []
    for m in _BIRIMLI.finditer(norm_metin):
        try:
            x = float(m.group(1).replace(",", "."))
        except ValueError:
            continue
        birim = m.group(2)
        sinif, carpan = _BIRIM_ES[birim]
        if birim == "mohm":
            # mΩ / MΩ ayrımı normalize metinde kaybolur: ham metne bak
            yazim = re.search(re.escape(m.group(1)) + r"\s*([mM])(?:ohm|Ω)", ham or "")
            carpan = 1e6 if yazim and yazim.group(1) == "M" else 1e-3
        out.append((sinif, x * carpan, m.group(0).strip()))
    return out


# ------------------------------------------------------------ anahtar çıkarımı
def anahtarlar(beklenen: str, board: Board | None = None,
               haric: tuple[str, ...] = ()) -> list[dict]:
    """Beklenen cevaptan karşılaştırılacak anahtarlar.

    Her anahtar ``{"tur", "deger", "etiket"}`` biçimindedir; ``tur`` şunlardan
    biridir: ``ad`` (parça/net), ``sayi``, ``adres``, ``kavram``."""
    n = _norm(beklenen)
    out: list[dict] = []
    gorulen: set = set()

    def ekle(tur, deger, etiket):
        k = (tur, str(deger))
        if k not in gorulen:
            gorulen.add(k)
            out.append({"tur": tur, "deger": deger, "etiket": etiket})
    if board is not None:
        for ref in board.components:
            if ref in haric or len(ref) < 2:
                continue
            if re.search(rf"(?<![a-z0-9]){re.escape(ref.lower())}(?![a-z0-9])", n):
                ekle("ad", ref, ref)
        for net in board.nets:
            nn = _norm(net)
            if len(nn) >= 3 and re.search(rf"(?<![a-z0-9_]){re.escape(nn)}(?![a-z0-9_])", n):
                ekle("ad", net, net)
    for sinif, x, yazim in _birimli_sayilar(n, beklenen):
        ekle("sayi", (sinif, round(x, 12)), yazim)
    for m in _ADRES.finditer(n):
        ekle("adres", m.group(0), m.group(0))
    for ad, kalip in KAVRAMLAR:
        if re.search(kalip, n):
            ekle("kavram", ad, ad)
    return out


def _elle_anahtarlar(metin: str) -> list[dict]:
    out = []
    for t in re.split(r"[;\n,]+", metin or ""):
        t = t.strip()
        if t:
            out.append({"tur": "elle", "deger": t, "etiket": t})
    return out


def _var_mi(anahtar: dict, cevap: str, cevap_norm: str, sayilar) -> bool:
    tur, deger = anahtar["tur"], anahtar["deger"]
    if tur == "ad":
        return re.search(rf"(?<![a-z0-9_]){re.escape(_norm(deger))}(?![a-z0-9_])",
                         cevap_norm) is not None
    if tur == "adres":
        return deger in cevap_norm
    if tur == "kavram":
        kalip = dict(KAVRAMLAR)[deger]
        return re.search(kalip, cevap_norm) is not None
    if tur == "sayi":
        sinif, x = deger
        return any(s == sinif and abs(v - x) <= 0.05 * max(abs(x), 1e-15)
                   for s, v, _y in sayilar)
    # elle verilen anahtar: kavram kalıbıysa kalıpla, değilse düz metin
    k = _norm(deger)
    for ad, kalip in KAVRAMLAR:
        if _norm(ad) == k:
            return re.search(kalip, cevap_norm) is not None
    return k in cevap_norm


# ------------------------------------------------------------ soru seti okuma
_SUTUN_SORU = re.compile(r"soru|question|senaryo|durum", re.I)
_SUTUN_CEVAP = re.compile(r"beklenen|cevap|yan[ıi]t|answer|expected|etki|sonuc|sonuç", re.I)
_SUTUN_ANAHTAR = re.compile(r"anahtar|keyword|kelime", re.I)
_SUTUN_NO = re.compile(r"^\s*(no|#|sıra|sira|id)\s*\.?$", re.I)


def _xlsx_satirlar(yol: str) -> list[list[str]]:
    """İlk sayfanın satırları. openpyxl varsa onunla, yoksa (test ortamı)
    standart kütüphaneyle okunur (xlsx = zip + XML)."""
    try:
        from openpyxl import load_workbook
        wb = load_workbook(yol, read_only=True, data_only=True)
        ws = wb.worksheets[0]
        rows = [["" if v is None else str(v) for v in r] for r in ws.iter_rows(values_only=True)]
        wb.close()
        return rows
    except ImportError:
        pass
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(yol) as z:
        paylasilan: list[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            kok = ET.fromstring(z.read("xl/sharedStrings.xml"))
            for si in kok.findall("m:si", ns):
                paylasilan.append("".join(t.text or "" for t in si.iter(f"{{{ns['m']}}}t")))
        sayfalar = sorted(n for n in z.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n))
        kok = ET.fromstring(z.read(sayfalar[0]))
    rows: list[list[str]] = []
    for row in kok.iter(f"{{{ns['m']}}}row"):
        satir: dict[int, str] = {}
        for c in row.findall("m:c", ns):
            harf = re.match(r"[A-Z]+", c.get("r") or "")
            if harf:
                col = 0
                for ch in harf.group(0):
                    col = col * 26 + ord(ch) - 64
                col -= 1
            else:
                col = len(satir)
            tip = c.get("t")
            if tip == "inlineStr":
                deger = "".join(t.text or "" for t in c.iter(f"{{{ns['m']}}}t"))
            else:
                v = c.find("m:v", ns)
                deger = v.text if v is not None and v.text is not None else ""
                if tip == "s" and deger:
                    deger = paylasilan[int(deger)]
            satir[col] = deger
        if satir:
            rows.append([satir.get(i, "") for i in range(max(satir) + 1)])
    return rows


def _csv_satirlar(yol: str) -> list[list[str]]:
    with open(yol, encoding="utf-8-sig", newline="") as fh:
        metin = fh.read()
    # Ayırıcı başlık satırından seçilir. csv.Sniffer Python sürümüne göre
    # farklı tahmin edebiliyor (3.12'de tırnak içindeki virgülü seçti).
    bas = metin.splitlines()[0] if metin else ""
    ayirici = max(";\t,", key=bas.count) if bas else ";"
    return [r for r in csv.reader(io.StringIO(metin), delimiter=ayirici, quotechar='"')]


def soru_seti_oku(yol: str) -> list[dict]:
    """Soru setini okur (.xlsx / .csv / .json).

    Sütunlar başlıktan tanınır: "Soru", "Beklenen cevap", isteğe bağlı
    "Anahtar kelimeler" ve "No". Başlık bulunamazsa 1. sütun soru, 2. sütun
    beklenen cevap sayılır."""
    uz = os.path.splitext(yol)[1].lower()
    if uz == ".json":
        with open(yol, encoding="utf-8") as fh:
            veri = json.load(fh)
        out = []
        for i, x in enumerate(veri if isinstance(veri, list) else veri.get("sorular", []), 1):
            if isinstance(x, dict) and x.get("soru"):
                out.append({"no": str(x.get("no") or i), "soru": str(x["soru"]),
                            "beklenen": str(x.get("beklenen") or x.get("cevap") or ""),
                            "anahtar": str(x.get("anahtar") or "")})
        return out
    rows = _xlsx_satirlar(yol) if uz in (".xlsx", ".xlsm") else _csv_satirlar(yol)
    rows = [r for r in rows if any(str(c).strip() for c in r)]
    if not rows:
        return []
    bas = [str(c) for c in rows[0]]
    i_soru = next((i for i, c in enumerate(bas) if _SUTUN_SORU.search(c)), None)
    i_cevap = next((i for i, c in enumerate(bas) if _SUTUN_CEVAP.search(c) and i != i_soru), None)
    i_anahtar = next((i for i, c in enumerate(bas) if _SUTUN_ANAHTAR.search(c)), None)
    i_no = next((i for i, c in enumerate(bas) if _SUTUN_NO.match(c)), None)
    if i_soru is None:
        i_soru, i_cevap, govde = 0, 1, rows
    else:
        govde = rows[1:]
    out = []
    for k, r in enumerate(govde, 1):
        def al(i):
            return str(r[i]).strip() if i is not None and i < len(r) and r[i] is not None else ""
        if not al(i_soru):
            continue
        out.append({"no": al(i_no) or str(k), "soru": al(i_soru),
                    "beklenen": al(i_cevap), "anahtar": al(i_anahtar)})
    return out


# ------------------------------------------------------------ ölçüm
def olc(board: Board, sorular: list[dict], ctx: "fault.Baglam | None" = None) -> dict:
    """Her soruyu cevaplar ve beklenenle karşılaştırır."""
    ctx = ctx or fault.Baglam(board)
    sonuc = []
    for s in sorular:
        hedef = fault.soru_coz(s["soru"], board)
        kayit = {"no": s["no"], "soru": s["soru"], "beklenen": s["beklenen"],
                 "hedef": None, "anlasildi": bool(hedef), "puan": 0.0,
                 "eslesen": [], "eksik": [], "cevap": "", "onem": None}
        anahtar = _elle_anahtarlar(s.get("anahtar") or "") or \
            anahtarlar(s["beklenen"], board, haric=(hedef[0],) if hedef else ())
        if not hedef:
            kayit["cevap"] = ("Soru çözülemedi: kartta geçen bir parça ve arıza ifadesi "
                              "(dizilmezse / kısa devre / yerine X dizilirse) aranır.")
            kayit["eksik"] = [a["etiket"] for a in anahtar]
            sonuc.append(kayit)
            continue
        r = fault.ne_olur(board, *hedef, ctx=ctx)
        cevap = fault.cevap_metni(board, r)
        cn = _norm(cevap)
        sayilar = _birimli_sayilar(cn, cevap)
        for a in anahtar:
            (kayit["eslesen"] if _var_mi(a, cevap, cn, sayilar) else kayit["eksik"]).append(
                a["etiket"])
        kayit.update(hedef={"refdes": hedef[0], "mod": hedef[1], "deger": hedef[2]},
                     cevap=cevap, onem=r.get("onem"),
                     puan=round(100.0 * len(kayit["eslesen"]) / len(anahtar), 1)
                     if anahtar else None)
        sonuc.append(kayit)
    puanli = [x["puan"] for x in sonuc if x["puan"] is not None]
    return {
        "kart": board.name,
        "sorular": sonuc,
        "ozet": {
            "toplam": len(sonuc),
            "anlasilan": sum(1 for x in sonuc if x["anlasildi"]),
            "ortalama_puan": round(sum(puanli) / len(puanli), 1) if puanli else None,
            "tam_isabet": sum(1 for x in sonuc if x["puan"] == 100.0),
            "zayif": [x["no"] for x in sonuc if x["puan"] is not None and x["puan"] < 50],
        },
    }


def olc_dosya(board: Board, yol: str) -> dict:
    return olc(board, soru_seti_oku(yol))


# ------------------------------------------------------------ rapor
def rapor_md(sonuc: dict) -> str:
    oz = sonuc["ozet"]
    s = [f"# Arıza analizi ölçümü — {sonuc.get('kart') or ''}", "",
         f"- Soru: **{oz['toplam']}** · anlaşılan: **{oz['anlasilan']}** · "
         f"tam isabet: **{oz['tam_isabet']}**",
         f"- Ortalama puan: **{oz['ortalama_puan'] if oz['ortalama_puan'] is not None else '—'}"
         "/100** (beklenen cevaptaki parça/net adları, birimli sayılar, adresler ve "
         "mühendislik kavramlarının sistem cevabında bulunma oranı)", ""]
    if oz["zayif"]:
        s += [f"- 50 puanın altındaki sorular: {', '.join(oz['zayif'])}", ""]
    s += ["| No | Soru | Puan | Eksik anahtarlar |", "|---|---|---|---|"]
    for x in sonuc["sorular"]:
        puan = "anlaşılmadı" if not x["anlasildi"] else (
            "—" if x["puan"] is None else f"{x['puan']:g}")
        s.append(f"| {x['no']} | {x['soru'].replace('|', '/')} | {puan} | "
                 f"{', '.join(x['eksik']).replace('|', '/') or '✓'} |")
    s.append("")
    for x in sonuc["sorular"]:
        s += [f"## {x['no']}. {x['soru']}", "",
              f"**Beklenen:** {x['beklenen'] or '—'}", "",
              "**Sistem cevabı:**", "", "```", x["cevap"], "```", "",
              f"Eşleşen: {', '.join(x['eslesen']) or '—'}  ",
              f"Eksik: {', '.join(x['eksik']) or '—'}", ""]
    return "\n".join(s)


def rapor_csv(sonuc: dict, yol: str) -> None:
    with open(yol, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(["No", "Soru", "Beklenen cevap", "Anlaşıldı", "Puan", "Önem",
                    "Eşleşen anahtarlar", "Eksik anahtarlar", "Sistem cevabı"])
        for x in sonuc["sorular"]:
            w.writerow([x["no"], x["soru"], x["beklenen"], "evet" if x["anlasildi"] else "hayır",
                        "" if x["puan"] is None else x["puan"], x["onem"] or "",
                        "; ".join(x["eslesen"]), "; ".join(x["eksik"]), x["cevap"]])


def raporlari_yaz(sonuc: dict, klasor: str, ad: str) -> dict:
    os.makedirs(klasor, exist_ok=True)
    md = os.path.join(klasor, f"ariza_olcum_{ad}.md")
    cs = os.path.join(klasor, f"ariza_olcum_{ad}.csv")
    with open(md, "w", encoding="utf-8") as fh:
        fh.write(rapor_md(sonuc))
    rapor_csv(sonuc, cs)
    return {"md": md, "csv": cs}
