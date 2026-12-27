"""Veri sayfası (IC kaydı) metninden arıza analizi için bilgi çıkarımı.

Arıza etki analizi (``fault.py``) pin rolü kurallarını veri sayfalarının
ORTAK davranışından kurar. Bu modül, o parçanın KENDİ veri sayfasından gelen
bilgiyi okur. Bilgi, IC veritabanı kaydının pin görevi, elektriksel
karakteristik, bağlantı ve not alanlarında; teknik özellik satırlarında da
bulunur.

* ``esik_gerilimi``: eşik ve referans gerilimi. Örnekler: "0.405V eşikli",
  "ADJ pin gerilimi toprağa göre 1.21 V'tur", "Kapalı→açık eşiği tipik 0.90 V",
  "VOUT = 1.21 V • (1 + R2/R1)". Bulunan değerle bölücüyle ayarlanan eşik
  (UVLO, SENSE, EN) ve regülatör çıkışı mutlak olarak hesaplanır.
* ``cumleler``: pine bağlı parça eksik ya da kısa olduğunda veri sayfasının
  o pin için söylediği cümleler. Örnekler: "CT pini açıkta bırakılırsa:
  20 ms", "salınımı önlemek için en az 10 µF çıkış kondansatörü gerekir",
  "Kullanılmıyorsa boş bırakılabilir".
* ``min_kapasite``: "en az 10 µF" gibi ifadeden farad değeri.

İlke: metinde açıkça yazmayan bir değer üretilmez; bulunamazsa None ya da
boş liste döner.
"""
from __future__ import annotations

import re

_SAYI = r"(\d+(?:[.,]\d+)?)"
_V = r"\s*(m?V)(?![a-zA-Z])"

# Formüller en güvenilir kaynaktır: "= 1.21 V • (1 + R2/R1)" ve
# "(1 + R1/R2) × 0.405 V".
_FORMUL_1 = re.compile(r"=\s*" + _SAYI + _V + r"\s*[•·*x×]\s*\(\s*1\s*\+", re.I)
_FORMUL_2 = re.compile(r"\(\s*1\s*\+[^)]{1,20}\)\s*[•·*x×]\s*" + _SAYI + _V, re.I)
# Değer anahtar kelimeden sonra gelir: "eşiği tipik 0.90 V", "VREF = 1.2 V".
_ONCE = re.compile(
    r"(eşi[kğ]\w*|esi[kğ]\w*|threshold|\bV_?IT\w*|\bV_?TH\w*|referans\w*|"
    r"reference|\bV_?REF\w*|\bV_?FB\w*|\bV_?ADJ\w*|\bV_?SENSE\w*|toprağa göre|"
    r"regulates?\s+to|servo)" + r"([^.;\n]{0,40}?)" + _SAYI + _V, re.I)
# Değer anahtar kelimeden önce gelir: "0.405V eşikli", "1.21 V referans".
_SONRA = re.compile(_SAYI + _V + r"\s*'?\w{0,4}\s*\(?\s*(?:eşik\w*|esik\w*|referans\w*|"
                    r"threshold|reference)", re.I)
_MAKS = re.compile(r"maks|max|mutlak|abs\b|en fazla|kenetlen|clamp|dayanım|"
                   r"histerez|hyster|kaçak|bias|akım", re.I)


def _volt(sayi: str, birim: str) -> float | None:
    try:
        v = float(sayi.replace(",", "."))
    except ValueError:
        return None
    if birim.lower() == "mv":
        v /= 1000.0
    return v if 0.05 <= v <= 10.0 else None


def esik_gerilimi(*metinler: str | None) -> float | None:
    """Pin metinlerinden eşik/referans gerilimi (V). Bulunamazsa None.

    Önce formüller, sonra anahtar kelime yakınlığı denenir. Mutlak maksimum,
    kenetleme, histerezis ya da bias ifadelerine bağlı sayılar alınmaz.
    """
    for kalip in (_FORMUL_1, _FORMUL_2):
        for metin in metinler:
            m = kalip.search(metin or "")
            if m:
                v = _volt(m.group(1), m.group(2))
                if v is not None:
                    return v
    for metin in metinler:
        for m in _ONCE.finditer(metin or ""):
            if _MAKS.search(m.group(2)):
                continue
            v = _volt(m.group(3), m.group(4))
            if v is not None:
                return v
        for m in _SONRA.finditer(metin or ""):
            once = (metin or "")[max(0, m.start() - 12):m.start()]
            if _MAKS.search(once):
                continue
            v = _volt(m.group(1), m.group(2))
            if v is not None:
                return v
    return None


# ------------------------------------------------------------ cümleler
_ACIK = re.compile(
    r"aç[ıi]k(?:ta)?\s*\)?\s*\(?\s*(?:boşta)?\s*\)?\s*b[ıi]rak|boş(?:ta)?\s*\)?\s*b[ıi]rak|"
    r"\bboşta\b|\bbosta\b|floating|\bfloat\b|left\s+open|bağlanmazsa|bağlantısız|"
    r"eksik|yoksa|olmazsa|kullan[ıi]lm[ıi]yorsa|unconnected|not\s+connected|"
    r"if\s+unused|\bunused\b|kullan[ıi]lmayan|açıkta", re.I)
_GEREK = re.compile(
    r"gerek|must\b|required|bağlanmal[ıi]|yerleştirilmel[ıi]|şart|zorunlu|en\s+az\b|"
    r"\bminimum\b|salınım|osilasyon|oscillat|kararl[ıi]|kararsız|stabil|önlemek", re.I)
_KISA = re.compile(
    r"GND'?\s*(?:ye|e)?\s*bağlan|toprağa\s*bağlan|k[ıi]sa\s*devre|\bshort|"
    r"LOW'?\s*(?:a|e)?\s*çek|düşük\s*(?:seviyeye\s*)?çek|GND\s*(?:ile|arasına)|"
    r"tied?\s+to\s+(?:GND|ground)", re.I)
_BOL = re.compile(r"(?<=[.;!?])\s+(?=[A-ZÇĞİÖŞÜ0-9(/\"'])|\n+|;\s*")


_KISALTMA = re.compile(r"\b(maks|min|tip|örn|vb|yakl|max|typ|approx|fig|şek|bkz|ref|no)\.(?=\s)",
                       re.I)


def _parcala(metin: str) -> list[str]:
    # "maks. ESR 3 Ω" cümle sonu değildir
    korunan = _KISALTMA.sub(lambda m: m.group(1) + "\u2024", metin or "")
    out = []
    for s in _BOL.split(korunan):
        s = (s or "").replace("\u2024", ".").strip(" ;-•\t")
        s = s.rstrip(".").strip() if not s.endswith(("maks.", "min.")) else s
        if s:
            out.append(s)
    return out


def _norm(s: str) -> str:
    return re.sub(r"\W+", " ", s.lower()).strip()


def cumleler(pin_metinleri: list[str | None], mod: str, pin_adi: str | None = None,
             ozellikler: dict | None = None, azami: int = 3) -> list[str]:
    """Pin için ``mod``a uygun veri sayfası cümleleri.

    ``mod``:
    * ``acik``: pine bağlı parça yok, pin boşta kalır ya da gereken parça
      eksiktir. Boşta bırakma ve gereklilik cümleleri döner.
    * ``kisa``: pin toprağa veya sabit seviyeye bağlanır.

    ``ozellikler`` (teknik özellik satırları) yalnız pin ADI aynı cümlede
    geçiyorsa kullanılır, böylece başka pine ait bilgi buraya taşınmaz.
    """
    if mod not in ("acik", "kisa"):
        return []
    kaliplar = (_ACIK, _GEREK) if mod == "acik" else (_KISA,)
    adaylar: list[str] = []
    for metin in pin_metinleri:
        adaylar.extend(_parcala(metin or ""))
    ad = (pin_adi or "").strip().lstrip("/~!").upper()
    if ozellikler and len(ad) >= 2 and ad not in ("IN", "OUT", "NC", "GND"):
        ad_re = re.compile(rf"(?<![A-Za-z0-9]){re.escape(ad)}(?![A-Za-z0-9])", re.I)
        for anahtar, deger in ozellikler.items():
            for s in _parcala(str(deger)):
                if ad_re.search(s) or ad_re.search(str(anahtar)):
                    adaylar.append(s)
    out: list[str] = []
    gorulen: set[str] = set()
    for s in adaylar:
        if len(s) < 8 or not any(k.search(s) for k in kaliplar):
            continue
        n = _norm(s)
        if n in gorulen:
            continue
        gorulen.add(n)
        out.append(s if len(s) <= 260 else s[:257] + "…")
        if len(out) >= azami:
            break
    return out


# ------------------------------------------------------------ formüller
_FORMUL_C = re.compile(r"\bC[A-Z_]{0,6}\s*\(\s*(?:nF|µF|μF|uF|pF)\s*\)|"
                       r"\bC_?(?:SS|T|TIMER|DLY|DELAY|OSC|SET|TR|BOOT|BST|P)\b", re.I)
_FORMUL_R = re.compile(r"\bR[A-Z_]{0,6}\s*\(\s*(?:kΩ|kohm|Ω|ohm|MΩ)\s*\)|"
                       r"\bR_?(?:T|OSC|SET|FREQ|ILIM|LIM|DLY|TIMER|ISET)\b", re.I)


def formul_cumleleri(metinler, eleman: str, azami: int = 2) -> list[str]:
    """Veri sayfasında bu elemanın (``"C"`` ya da ``"R"``) değerini içeren
    formül cümleleri. Örnek: "tD = CT(nF)/175 + 0.5 ms", "fSW = 25000/RT".

    Formül HESAPLANMAZ, olduğu gibi aktarılır: veri sayfası metnindeki birim
    karışıklıkları ("CT(nF)/175 + 0.5 ms" saniye mi milisaniye mi?) hesabı
    yanıltıcı yapabilir. Sayı uydurulmaz."""
    kalip = _FORMUL_C if eleman == "C" else _FORMUL_R
    out, gorulen = [], set()
    for metin in metinler:
        for s in _parcala(metin or ""):
            if "=" in s and kalip.search(s):
                n = _norm(s)
                if n not in gorulen:
                    gorulen.add(n)
                    out.append(s if len(s) <= 220 else s[:217] + "…")
                    if len(out) >= azami:
                        return out
    return out


_DEGER_C = re.compile(r"(\d+(?:[.,]\d+)?)\s*(pF|nF|µF|μF|uF)\b")


def onerilen_kapasiteler(*metinler: str | None) -> list[str]:
    """Bağlantı metninde geçen kapasite değerleri ("22 nF", "0.1 µF")."""
    out = []
    for metin in metinler:
        for m in _DEGER_C.finditer(metin or ""):
            t = f"{m.group(1)} {m.group(2)}"
            if t not in out:
                out.append(t)
    return out


# ------------------------------------------------------------ kapasite
_MIN_C = re.compile(r"(?:en\s+az|minimum|min\.?|≥|>=|at\s+least)\s*" + _SAYI +
                    r"\s*([pnuµμ])F", re.I)
_C_CARPAN = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6}


def min_kapasite(*metinler: str | None) -> float | None:
    """'en az 10 µF çıkış kondansatörü' → 1e-5 F. Bulunamazsa None."""
    for metin in metinler:
        m = _MIN_C.search(metin or "")
        if m:
            try:
                return float(m.group(1).replace(",", ".")) * _C_CARPAN[m.group(2).lower()]
            except (ValueError, KeyError):
                continue
    return None


# ------------------------------------------------------------ zamanlama
# Formül HESAPLANIR, ama yalnız sonucun birimi AÇIKÇA yazıyorsa:
# "tD(s) = CT(nF) / 175 + 0.5 × 10⁻³ s" → birim s, CT nF cinsinden.
# "tD = CT(nF)/175 + 0.5 ms" gibi sonucun birimi belirsiz yazımlar
# HESAPLANMAZ (1/175 terimi saniye mi milisaniye mi bilinmez).
_ZAMAN_BIRIM = {"s": 1.0, "ms": 1e-3, "µs": 1e-6, "μs": 1e-6, "us": 1e-6, "ns": 1e-9}
_C_BIRIM = {"pf": 1e-12, "nf": 1e-9, "µf": 1e-6, "μf": 1e-6, "uf": 1e-6}
_FORMUL_T = re.compile(
    r"\bt_?\w{0,8}\s*\(\s*(?P<lu>s|ms|µs|μs|us)\s*\)\s*=\s*(?P<ifade>[^;=]{3,80})", re.I)
_C_DEGISKEN = re.compile(r"\bC[A-Z_]{0,6}\s*\(\s*(pF|nF|µF|μF|uF)\s*\)", re.I)
_US10 = re.compile(r"[×x*·]\s*10\s*(?:\^|\*\*)?\s*([⁻\-−]?)\s*([⁰¹²³⁴⁵⁶⁷⁸⁹\d]+)")
_UST = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")
_ACIK_SURE = re.compile(
    r"(aç[ıi]kta|boşta|boş\s+b[ıi]rak\w*|floating|left\s+open|bağlant[ıi]s[ıi]z)"
    r"[^.;]{0,40}?(\d+(?:[.,]\d+)?)\s*(ms|s|µs|μs|us)\b"
    r"(?:[^.;(]{0,12}\(\s*(\d+(?:[.,]\d+)?)\s*[–\-]\s*(\d+(?:[.,]\d+)?)\s*(ms|s|µs|μs|us)\s*\))?",
    re.I)
_CAPA = re.compile(r"\bC\w{0,4}\s*=\s*(\d+(?:[.,]\d+)?)\s*(pF|nF|µF|μF|uF)\W{0,3}\w{0,3}\s+"
                   r"(\d+(?:[.,]\d+)?)\s*(ms|s|µs|μs|us)\b", re.I)


def _sayi(t: str) -> float:
    return float(t.replace(",", "."))


def _terim(t: str, lu: float, cdeg: float, cbirim: float) -> float | None:
    """Tek toplam terimi: sayılar, CT(nF), ×10⁻³ ve sondaki zaman birimi."""
    t = t.strip()
    carpan = 1.0
    m = re.search(r"(ms|µs|μs|us|ns|s)\s*$", t)
    if m and not _C_DEGISKEN.search(t[m.start() - 1:m.end()] if m.start() else t):
        carpan = _ZAMAN_BIRIM[m.group(1).lower().replace("μ", "µ")] / lu
        t = t[:m.start()]
    t = _C_DEGISKEN.sub(lambda _m: repr(cdeg / cbirim) if _m.group(1).lower().replace(
        "μ", "µ") in _C_BIRIM else "x", t)
    t = _US10.sub(lambda m: "*1e" + ("-" if m.group(1) else "") + m.group(2).translate(_UST), t)
    t = t.replace("×", "*").replace("·", "*").replace("•", "*").replace(",", ".")
    if not re.fullmatch(r"[\d.e\-+*/() ]+", t) or not re.search(r"\d", t):
        return None
    try:
        return float(eval(t, {"__builtins__": {}}, {})) * carpan  # noqa: S307 — salt sayı
    except Exception:  # noqa: BLE001
        return None


def zaman_formulu(metinler, c_farad: float) -> dict | None:
    """Pin metinlerinde ``t…(birim) = …C(nF)…`` formülü → C değeriyle
    hesaplanan süre: ``{"formul", "deger_s"}``. Sonucun birimi açık değilse,
    formülde tek bir C değişkeni yoksa ya da veri sayfasının verdiği örnek
    noktayla (\"CT = 100 pF'ta 1.25 ms\") 2 kattan fazla çelişiyorsa None."""
    for metin in metinler:
        for s in _parcala(metin or ""):
            m = _FORMUL_T.search(s)
            if not m:
                continue
            ifade = m.group("ifade")
            cm = _C_DEGISKEN.findall(ifade)
            if len(cm) != 1:
                continue
            lu = _ZAMAN_BIRIM[m.group("lu").lower().replace("μ", "µ")]
            cbirim = _C_BIRIM[cm[0].lower().replace("μ", "µ")]
            # ifadeyi kes: formülden sonra gelen açıklama "(1.25 ms ile 10 s …)"
            ifade = re.split(r"\s\(|\s(?:ile|to|için|olur)\b", ifade)[0]

            def hesap(cf):
                parcalar = re.split(r"(?<=[\d)a-zA-Zµ])\s*([+\-])\s*(?=[\dC(])", ifade)
                top, isaret = 0.0, 1.0
                for p in parcalar:
                    if p in ("+", "-"):
                        isaret = 1.0 if p == "+" else -1.0
                        continue
                    v = _terim(p, lu, cf, cbirim)
                    if v is None:
                        return None
                    top += isaret * v
                return top * lu
            deger = hesap(c_farad)
            if deger is None or deger <= 0:
                continue
            # veri sayfasının örnek noktalarıyla sağlama
            celiski = False
            for mm in metinler:
                for a in _CAPA.finditer(mm or ""):
                    cf = _sayi(a.group(1)) * _C_BIRIM[a.group(2).lower().replace("μ", "µ")]
                    beklenen = _sayi(a.group(3)) * _ZAMAN_BIRIM[a.group(4).lower().replace("μ", "µ")]
                    v = hesap(cf)
                    if v is None or not 0.5 <= v / beklenen <= 2.0:
                        celiski = True
            if celiski:
                continue
            bas = m.group(0)[:m.start("ifade") - m.start()]
            return {"formul": (bas + ifade).strip(), "deger_s": deger}
    return None


def acik_sure(metinler) -> dict | None:
    """Pin boşta bırakılınca veri sayfasının verdiği süre: "CT pini açıkta
    bırakılırsa: 20 ms tipik (12 – 29 ms)" → ``{"deger_s", "aralik_s",
    "cumle"}``. Bulunamazsa None."""
    bulunan = []
    for metin in metinler:
        for s in _parcala(metin or ""):
            m = _ACIK_SURE.search(s)
            if not m:
                continue
            b = _ZAMAN_BIRIM[m.group(3).lower().replace("μ", "µ")]
            out = {"deger_s": _sayi(m.group(2)) * b, "cumle": m.group(0).strip()}
            if m.group(4):
                b2 = _ZAMAN_BIRIM[m.group(6).lower().replace("μ", "µ")]
                out["aralik_s"] = [_sayi(m.group(4)) * b2, _sayi(m.group(5)) * b2]
            bulunan.append(out)
    # aralığı (min–maks) da veren cümle tercih edilir; değerler çelişirse
    # (iki farklı "boşta" süresi) hiçbiri seçilmez
    if not bulunan or len({round(x["deger_s"], 9) for x in bulunan}) > 1:
        return None
    return next((x for x in bulunan if "aralik_s" in x), bulunan[0])


def fmt_sure(s: float) -> str:
    if s >= 1:
        return f"{s:.3g} s"
    if s >= 1e-3:
        return f"{s * 1e3:.3g} ms"
    if s >= 1e-6:
        return f"{s * 1e6:.3g} µs"
    return f"{s * 1e9:.3g} ns"


# ------------------------------------------------------------ MOSFET
_NUM = r"(\d+(?:[.,]\d+)?)"


def _deger_sec(metin: str, birim: str) -> dict:
    """"Minimum 1.0 V, Maksimum 2.5 V (Tipik 1.6 V)" / "2.1–3.3 V" →
    {"min","tip","max"} (yalnız yazanlar)."""
    out: dict = {}
    for etiket, alan in (("min(?:imum)?\\.?", "min"), ("maks(?:imum)?\\.?|max(?:imum)?\\.?", "max"),
                         ("tip(?:ik)?\\.?|typ(?:ical)?\\.?", "tip")):
        m = re.search(rf"(?:{etiket})\s*:?\s*{_NUM}\s*{birim}", metin, re.I)
        if m:
            out[alan] = _sayi(m.group(1))
    if "min" not in out and "max" not in out:
        m = re.search(rf"{_NUM}\s*{birim}?\s*[–\-]\s*{_NUM}\s*{birim}", metin)
        if m:
            out["min"], out["max"] = _sayi(m.group(1)), _sayi(m.group(2))
    return out


def mosfet_parametreleri(rec: dict | None) -> dict:
    """IC/parça kaydından MOSFET sınırları (yalnız yazanlar):
    ``vgs_th`` {min,tip,max} V · ``rds_on`` [{vgs, max, tip} Ω] ·
    ``id_maks_a`` · ``vds_maks_v`` · ``vgs_maks_v``."""
    if not rec:
        return {}
    satirlar: list[str] = []
    ts = rec.get("teknik_ozellikler")
    if isinstance(ts, dict):
        satirlar += [f"{k}: {v}" for k, v in ts.items()]
    for p in rec.get("pinler") or []:
        if isinstance(p, dict) and p.get("elektriksel"):
            satirlar += [str(p["elektriksel"])]
    out: dict = {}
    rds: dict[float, dict] = {}
    for sat in satirlar:
        n = sat.replace("_", "")
        if "vgs_th" not in out:
            m = re.search(r"V\s*GS\s*\(\s*th\s*\)\)?\s*[:)]?\s*([^;|]{0,80})", n, re.I)
            if m:
                d = _deger_sec(m.group(1), "V")
                if d:
                    out["vgs_th"] = d
        if re.search(r"R\s*DS\s*\(\s*on\s*\)", n, re.I):
            for m in re.finditer(r"V\s*GS\s*=\s*" + _NUM + r"\s*V([^;|]{0,80})", n, re.I):
                d = _deger_sec(m.group(2), r"(m?Ω|mohm|ohm)")
                if d:
                    k = _sayi(m.group(1))
                    olcek = 1e-3 if re.search(r"\d\s*m(?:Ω|ohm)", m.group(2), re.I) else 1.0
                    rds.setdefault(k, {"vgs": k, **{a: v * olcek for a, v in d.items()
                                                     if a in ("max", "tip")}})
        if "id_maks_a" not in out and re.search(r"(?:Sürekli\s+Drenaj|continuous\s+drain|"
                                                r"\bI\s*D\s*(?:@|\(|maks|max))", n, re.I) \
                and not re.search(r"darbe|pulse|\bI\s*DM\b", n, re.I):
            m = re.search(r":\s*" + _NUM + r"\s*(m?A)\b", n)
            if m:
                out["id_maks_a"] = _sayi(m.group(1)) * (1e-3 if m.group(2) == "mA" else 1)
        if "vds_maks_v" not in out:
            m = re.search(r"V\s*\(?BR\)?\s*DS\w*\)?[^0-9]{0,30}?" + _NUM + r"\s*V\b|"
                          r"V\s*DS\b[^0-9;]{0,25}?(?:maks\w*|max\w*)\s*\.?\s*" + _NUM + r"\s*V\b",
                          n, re.I)
            if m:
                out["vds_maks_v"] = _sayi(m.group(1) or m.group(2))
        if "vgs_maks_v" not in out:
            m = re.search(r"V\s*GS\b[^0-9;(]{0,30}?±\s*" + _NUM + r"\s*V", n, re.I) or \
                re.search(r"(?:Kapı-Kaynak|gate-source)[^:]*:[^±]{0,20}±\s*" + _NUM + r"\s*V",
                          n, re.I)
            if m:
                out["vgs_maks_v"] = _sayi(m.group(1))
    if rds:
        out["rds_on"] = [rds[k] for k in sorted(rds)]
    return out


def pin_ozellik_cumleleri(ozellikler: dict | None, pin_adi: str | None) -> list[str]:
    """Teknik özellik satırlarından yalnız pin ADININ geçtiği cümleler (başka
    pinin bilgisi bu pine taşınmasın)."""
    ad = (pin_adi or "").strip().lstrip("/~!").upper()
    if not ozellikler or len(ad) < 2 or ad in ("IN", "OUT", "NC", "GND"):
        return []
    ad_re = re.compile(rf"(?<![A-Za-z0-9]){re.escape(ad)}(?![A-Za-z0-9])", re.I)
    out = []
    for anahtar, deger in ozellikler.items():
        for s in _parcala(str(deger)):
            if ad_re.search(s) or ad_re.search(str(anahtar)):
                out.append(s)
    return out


def zamanlama(pin_metinleri, ozellikler: dict | None, pin_adi: str | None,
              c_farad: float | None) -> dict:
    """Zamanlama pininin veri sayfası değerleri: ``{"formul", "nominal_s",
    "acik_s", "acik_aralik_s", "acik_cumle"}`` (yalnız bulunanlar)."""
    metinler = [m for m in pin_metinleri if m] + pin_ozellik_cumleleri(ozellikler, pin_adi)
    out: dict = {}
    for m in metinler:
        f = _FORMUL_T.search(m)
        if f and _C_DEGISKEN.search(f.group("ifade")):
            out["nicelik"] = re.match(r"\s*(\S+?)\s*\(", f.group(0)).group(1)
            break
    if c_farad:
        f = zaman_formulu(metinler, c_farad)
        if f:
            out["formul"], out["nominal_s"] = f["formul"], f["deger_s"]
    a = acik_sure(metinler)
    if a:
        out["acik_s"], out["acik_cumle"] = a["deger_s"], a["cumle"]
        if a.get("aralik_s"):
            out["acik_aralik_s"] = a["aralik_s"]
    return out
