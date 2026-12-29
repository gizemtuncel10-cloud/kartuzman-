"""BOM (Bill of Materials) parser — csv / xlsx / .bom, akıllı kolon eşleme.

BOM bağlantı kaynağı DEĞİL; mevcut komponentleri zenginleştirir
(part_number, manufacturer_pn, manufacturer, value, footprint). Her BOM farklı
başlık kullanır → sezgisel kolon eşleme + tek refdes hücresinde birden çok
refdes (U1,U2,U3) ayrıştırma.

**Malzeme bilgisinin tek kaynağı BOM'dur** (``BOM_FIELDS``): ODB++/netlist/PDF
aynı alanı doldurmuş olsa bile BOM değeri onu EZER. ODB++'ın ``CMP`` alanı
paket/kütüphane adıdır ve BOM'la çeliştiğinde JSON'a yanlış parça numarası
sızdırıyordu. Birden çok BOM verilirse ilk BOM alanı sahiplenir.

Ayrım: ``part_number`` = kurum içi / tasarım numarası, ``manufacturer_pn`` =
üretici parça numarası (MPN). BOM'da açık MPN kolonu varsa oraya, yoksa genel
"part number" kolonu MPN olarak da kullanılır (çoğu üretim BOM'unda öyledir).

**Dizgi (DNP) bilgisi** de BOM'dan okunur — bkz. ``_read_populated``. Üç kaynak,
bu öncelikle: (1) olumlu anlamlı durum kolonu ("Durum: dizili değil"),
(2) olumsuz anlamlı bayrak kolonu ("DNP: X"), (3) tanım/değer hücresinde tek
başına geçen DNP damgası. Şematik kaynağından gelen DNP ile birlikte çalışır:
**hangi kaynaktan gelirse gelsin "dizilmiyor" bilgisi yapışkandır**, hiçbir
kaynak bir parçayı yeniden "dizili" yapamaz.
"""
from __future__ import annotations

import csv
import io
import re
import unicodedata

from ..model import Board, Component

# kanonik alan -> olası başlık parçaları (küçük harf, normalize)
# ÖNEMLİ: ``manufacturer_pn`` ipuçları ``part_number`` ile ÇAKIŞMAMALI.
# manufacturer_pn'i part_number'dan ÖNCE tanımla → paylaşılan kolonu (ör. tek
# "Manufacturer Part Number") önce MPN sahiplensin.
_COLUMN_HINTS = {
    "refdes": ["refdes", "reference", "references", "designator", "designators",
               "ref des", "ref", "part reference", "reference name"],
    # dizgi durumu — OLUMLU anlam: hücre "dizili" / "dizili değil" der
    "assembly": ["durum", "dizgi", "dizili", "dizilme", "montaj", "monte",
                 "populated", "populate", "population", "fitted", "fit",
                 "assembly", "assemble", "mount", "mounted", "yerlesim",
                 "yerleşim", "takilir", "takılır"],
    # dizgi bayrağı — OLUMSUZ anlam: hücre doluysa parça DİZİLMEZ
    "dnp_flag": ["dnp", "dni", "do not populate", "do not place", "do not fit",
                 "no populate", "nopop", "nofit", "no fit", "not fitted",
                 "unfitted", "dizilmez", "dizilmeyecek", "takilmaz",
                 "takılmaz"],
    # üretici parça numarası (MPN) — açık başlıklar
    "manufacturer_pn": ["manufacturer pn", "manufacturer_pn", "manufacturer part",
                        "mpn", "mfr pn", "mfr part", "mfg pn", "mfg part",
                        "vendor part", "maker part", "üretici parça",
                        "üretici pn", "üretici no"],
    # kurum içi / firma parça numarası — MPN/üretici ipuçları ASLA buraya
    "part_number": ["company part no", "company part number", "company part",
                    "part no", "part number", "partnumber", "part_number",
                    "internal part", "stock code", "stok", "malzeme no",
                    "kurum", "lcsc",
                    # Türkçe kurum içi numara başlıkları — "Üretici Parça No"
                    # bunlardan ÖNCE (manufacturer_pn'de) eşleştiği için
                    # çakışma olmaz
                    "parça no", "parca no", "parça numarası", "malzeme kodu",
                    "stok kodu", "tasarım no"],
    # Türkçe BOM'larda değer kolonu "Değer"/"DEGER" olur → _norm ile "deger"
    "value": ["value", "val", "comment", "deger", "değer", "birim deger",
              "malzeme degeri"],
    "footprint": ["footprint", "geometry", "package", "pattern", "case",
                  "kilif", "kılıf", "paket"],
    "manufacturer": ["manufacturer", "mfr", "mfg", "mfn", "brand", "maker",
                     "üretici"],
    # Türkçe BOM başlıkları: "TANIM" → lower() 'tanim', "Tanım" → 'tanım'
    "description": ["description", "desc", "note", "notes", "açıklama",
                    "aciklama", "tanim", "tanım", "malzeme tanimi",
                    "malzeme tanımı", "malzeme aciklamasi", "part description"],
    "quantity": ["quantity", "qty", "count", "adet"],
}

# "manufacturer" alanı MPN kolonunu kapmasın diye: başlıkta parça-no iması
# NOT: başlıklar _norm ile ASCII'ye katlanır → kalıp da ASCII olmalı
_PN_LIKE = re.compile(r"part|pn\b|p/n|no\b|number|numara|parca")

_REFDES_SPLIT = re.compile(r"[,\s;]+")

# MALZEME ALANLARI — bunların TEK doğruluk kaynağı BOM'dur. CAD kaynakları
# (ODB++, netlist, PDF) bir değer koyduysa BOM onu EZER; sadece BOM yoksa
# CAD'den gelen değer yerinde kalır.
BOM_FIELDS = ("part_number", "manufacturer_pn", "value", "footprint",
              "manufacturer", "description")


def _set(comp: Component, field: str, value: str | None) -> None:
    """BOM alanını yaz. BOM CAD'i ezer; ilk BOM satırı sonraki BOM'u ezmez."""
    if not value:
        return
    src = comp.extra.setdefault("_src", {})
    if src.get(field) == "bom":
        return                       # bu alanı zaten bir BOM satırı sahiplendi
    setattr(comp, field, value)
    src[field] = "bom"


def looks_like(filename: str) -> bool:
    return filename.lower().endswith((".csv", ".xlsx", ".xls", ".bom"))


def _fold(s: str) -> str:
    """Türkçe harfleri ASCII'ye indirger: 'DİZİLİ DEĞİL' → 'dizili degil'.

    ``str.lower()`` tek başına yetmez: 'I' → 'i' olurken 'İ' birleşik noktalı
    'i̇' üretir ve 'ğ/ş/ç/ö/ü' olduğu gibi kalır. Başlık ve hücre eşlemesi bu
    yüzden Türkçe BOM'larda kaçırılıyordu.
    """
    s = str(s).replace("İ", "I").replace("I", "ı").replace("ı", "i")
    s = unicodedata.normalize("NFKD", s.lower())
    return "".join(c for c in s if not unicodedata.combining(c))


def _norm(s: str) -> str:
    # alt çizgi/noktalama → boşluk (ör. "MANUFACTURER_PN" → "manufacturer pn")
    s = re.sub(r"[_/\-.]+", " ", _fold(s).strip())
    return re.sub(r"\s+", " ", s).strip()


# --------------------------------------------------------------- dizgi durumu
# Hücre metninden dizgi kararı. Kalıplar _norm'dan geçmiş (ASCII, küçük) metne
# uygulanır: "Dizili Değil" → "dizili degil".
_NOT_POPULATED = re.compile(
    r"^(?:"
    r"dizili\s*degil|dizilmez|dizilmeyecek|dizilmiyor|monte\s*edilmez|"
    r"takilmaz|takilmayacak|yerlestirilmez|kullanilmaz|bos|yok|"
    r"dnp|dni|d\s*n\s*p|nopop|no\s*pop(?:ulate)?|do\s*not\s*(?:populate|place|fit|mount)|"
    r"not\s*(?:populated|fitted|placed|mounted|installed)|nofit|no\s*fit|"
    r"unfitted|unpopulated|omit(?:ted)?|"
    r"hayir|no|false|0"
    r")$")
_POPULATED = re.compile(
    r"^(?:dizili|dizilir|dizilecek|monte|monte\s*edilir|takilir|takilacak|"
    r"yerlestirilir|var|evet|yes|true|populated?|populate|fitted?|fit|"
    r"place[dt]?|mount(?:ed)?|assembled?|1)$")
# olumsuz bayrak kolonunda (başlığı "DNP" olan) doluluk işaretleri
_FLAG_TRUE = re.compile(r"^(?:x{1,3}|\*|v|✓|evet|yes|true|1|dnp|dni|var)$")
# tanım/değer hücresinde TEK BAŞINA geçen damga (parça no içindekiler sayılmaz)
_DNP_TOKEN = re.compile(
    r"(?:^|[\s,;()\[\]/|-])(dnp|dni|nofit|no\s*fit|not\s*fitted|unpopulated|"
    r"do\s*not\s*populate|dizilmez|dizili\s*degil)(?:$|[\s,;()\[\]/|-])")


# adı tek başına "dizilmez" anlamına gelen alanlar — DEĞER dolu ise parça
# dizilmez (polarite ters). BOM'daki "DNP" kolonuyla aynı kural.
_NEGATIVE_NAMES = {"dnp", "dni", "nofit", "no fit", "not fitted", "no load",
                   "noload", "no_load", "do not populate", "do not place",
                   "do not fit", "nopop", "unfitted", "dizilmez",
                   "dizilmeyecek", "takilmaz"}


def attr_populated(name: str, value: str | None) -> bool | None:
    """Öznitelik ADI + DEĞERİnden dizgi kararı — polarite ADA göre belirlenir.

    Şematik özniteliği/parametresi iki türlü olur::

        DNP = YES          → dizilmez   (ad olumsuz, değer dolu)
        Durum = dizili     → dizili     (ad nötr, karar değerde)

    Karar verilemiyorsa ``None``. ``pcbai.parsers.bom`` dışında Altium ve
    Mentor şematik okuyucuları da bunu kullanır: kural tek yerde durur.
    """
    key = _norm(name)
    if key in _NEGATIVE_NAMES:
        return False if (value and _FLAG_TRUE.match(_norm(value))) else None
    return parse_populated(value)


def parse_populated(text: str | None) -> bool | None:
    """Durum hücresi → ``False`` dizilmiyor, ``True`` dizili, ``None`` bilinmiyor."""
    if text is None:
        return None
    t = _norm(text)
    if not t:
        return None
    if _NOT_POPULATED.match(t):
        return False
    if _POPULATED.match(t):
        return True
    return None


# İpuçları da başlıklarla AYNI süzgeçten geçmeli: başlık "Üretici Parça No" →
# "uretici parca no" olurken ipucu ham "üretici parça" kalırsa eşleşme kaçar.
_HINTS = {field: [_norm(h) for h in hints]
          for field, hints in _COLUMN_HINTS.items()}


def _match_columns(headers: list[str]) -> dict[str, int]:
    """başlık listesinden kanonik alan → kolon indeksi.

    İki geçiş: önce TAM eşleşme (``==``), sonra içerik eşleşmesi (``in``).
    Bir kolon yalnız bir alana atanır (en spesifik olan önce kapar) →
    böylece ``part_number`` ile ``manufacturer_pn`` çakışmaz.
    """
    mapping: dict[str, int] = {}
    used: set[int] = set()
    norm_headers = [_norm(h) for h in headers]

    # 1. geçiş: tam eşleşme
    for field, hints in _HINTS.items():
        for idx, h in enumerate(norm_headers):
            if idx in used:
                continue
            if any(hint == h for hint in hints):
                mapping[field] = idx
                used.add(idx)
                break

    # 2. geçiş: içerik eşleşmesi (yalnız hâlâ eşleşmemiş alanlar için)
    for field, hints in _HINTS.items():
        if field in mapping:
            continue
        for idx, h in enumerate(norm_headers):
            if idx in used:
                continue
            if field == "manufacturer" and _PN_LIKE.search(h):
                continue  # "Manufacturer Part Number" üretici kolonu değil
            if any(hint in h for hint in hints):
                mapping[field] = idx
                used.add(idx)
                break
    return mapping


_ARALIK = re.compile(r"^([A-Za-z]+)(\d+)(?:-|\.\.|–)(?:\1)?(\d+)$")


def _aralik_ac(ref: str) -> list[str]:
    """'R1-R4' / 'C1..C5' / 'R1-4' → tek tek refdes. Ters ya da çok geniş
    aralık (>200) açılmaz; 'U1-A' gibi birim gösterimi olduğu gibi kalır."""
    m = _ARALIK.match(ref.strip())
    if not m:
        return [ref]
    a, b = int(m.group(2)), int(m.group(3))
    if b <= a or b - a > 200:
        return [ref]
    return [f"{m.group(1)}{i}" for i in range(a, b + 1)]


def _metin_coz(data: bytes) -> str:
    """CSV baytları → metin: UTF-8 (BOM'lu/BOM'suz), olmazsa Windows Excel'in
    yerel kod sayfası (Türkçe cp1254, Batı cp1252). 'replace' ile UTF-8'e
    zorlamak 'Değer'/'Üretici' başlıklarını bozup kolon eşleşmesini düşürüyordu."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    for kod in ("cp1254", "cp1252"):
        try:
            return data.decode(kod)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def _xlsx_satirlari(data: bytes) -> list[list[str]]:
    """Etkin sayfanın satırları, yalnız standart kütüphaneyle (xlsx = zip + XML).

    openpyxl kurulu olmayan bilgisayarda BOM'un tamamı düşüyor, netlist parça no /
    üretici / pin adı olmadan yazılıyordu. Hücre metni openpyxl yoluyla aynıdır."""
    import posixpath
    import zipfile
    import xml.etree.ElementTree as ET
    metin = lambda k: "".join(t.text or "" for t in  # noqa: E731
                              k.findall("{*}t") + k.findall("{*}r/{*}t"))
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        adlar = set(z.namelist())
        ortak = [metin(si) for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("{*}si")] \
            if "xl/sharedStrings.xml" in adlar else []
        kitap = ET.fromstring(z.read("xl/workbook.xml"))
        gorunum = kitap.find("{*}bookViews/{*}workbookView")
        sayfalar = kitap.findall("{*}sheets/{*}sheet")
        sira = int(gorunum.get("activeTab") or 0) if gorunum is not None else 0
        sayfa = sayfalar[sira if sira < len(sayfalar) else 0]
        rid = next(v for k, v in sayfa.attrib.items() if k.endswith("}id"))
        hedef = next(r.get("Target") for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
                     if r.get("Id") == rid)
        yol = hedef.lstrip("/") if hedef.startswith("/") else posixpath.normpath("xl/" + hedef)
        kok = ET.fromstring(z.read(yol))

    def hucre(c) -> str:
        tip = c.get("t")
        if tip == "inlineStr":
            ic = c.find("{*}is")
            return metin(ic) if ic is not None else ""
        v = c.find("{*}v")
        ham = (v.text or "") if v is not None else ""
        if tip == "s":
            return ortak[int(ham)] if ham else ""
        if tip == "b":
            return str(ham == "1") if ham else ""
        if tip in ("str", "e", "d") or not ham:
            return ham
        try:
            return str(float(ham)) if re.search(r"[.eE]", ham) else str(int(ham))
        except ValueError:
            return ham

    rows: list[list[str]] = []
    for satir in kok.findall("{*}sheetData/{*}row"):
        dolu: dict[int, str] = {}
        for c in satir.findall("{*}c"):
            kolon = 0
            for ch in re.match(r"[A-Z]*", c.get("r") or "").group(0):
                kolon = kolon * 26 + ord(ch) - 64
            dolu[kolon - 1 if kolon else len(dolu)] = hucre(c)
        rows.append([dolu.get(i, "") for i in range(max(dolu) + 1)] if dolu else [])
    return rows


def _read_rows(filename: str, data: bytes) -> list[list[str]]:
    if filename.lower().endswith(".xls") or data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        try:
            import xlrd                      # isteğe bağlı: eski Excel 97-2003
        except ImportError:
            raise RuntimeError("eski Excel (.xls) biçimi okunamıyor — dosyayı Excel'de "
                               ".xlsx ya da .csv olarak kaydedin (ya da 'pip install xlrd')")
        sayfa = xlrd.open_workbook(file_contents=data).sheet_by_index(0)
        return [["" if v is None else str(v) for v in sayfa.row_values(i)] for i in range(sayfa.nrows)]
    if filename.lower().endswith(".xlsx"):
        try:
            from openpyxl import load_workbook
        except ImportError:
            return _xlsx_satirlari(data)      # openpyxl kurulu değil: BOM yine okunur
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        ws = wb.active
        rows = []
        for row in ws.iter_rows(values_only=True):
            rows.append(["" if c is None else str(c) for c in row])
        return rows
    # csv (ayraç otomatik)
    text = _metin_coz(data)
    delim = _ayirici_sec(text)
    rows = [row for row in csv.reader(io.StringIO(text), delimiter=delim)]
    # .bom gibi metin BOM'lar ayraçsız, boşlukla hizalı olabilir →
    # csv tek kolon üretiyorsa 2+ boşluk/sekme üzerinden böl
    if rows and max(len(r) for r in rows) <= 1:
        rows = [re.split(r"\t+| {2,}", line.strip())
                for line in text.splitlines() if line.strip()]
    return rows



def _ayirici_sec(text: str) -> str:
    """CSV ayırıcısını satır tutarlılığından seçer.

    csv.Sniffer Python sürümüne göre farklı tahmin edebiliyor; tırnaklı bir
    açıklamadaki virgülü ayırıcı sanabiliyor. Burada her aday için ilk satırlar
    tırnaklara uyularak bölünür. En çok satırda aynı (>1) sütun sayısını veren
    aday seçilir."""
    from collections import Counter
    ornek = "\n".join(text.splitlines()[:40])
    en_iyi, puan = ",", (-1, -1)
    for aday in (";", "\t", ","):
        sayilar = [len(r) for r in csv.reader(io.StringIO(ornek), delimiter=aday) if any(c.strip() for c in r)]
        if not sayilar:
            continue
        mod, adet = Counter(sayilar).most_common(1)[0]
        p = (adet if mod > 1 else 0, mod)
        if p > puan:
            en_iyi, puan = aday, p
    return en_iyi

def _find_header_row(rows: list[list[str]]) -> int:
    """refdes benzeri bir başlık içeren ilk satırı bul."""
    for i, row in enumerate(rows[:15]):
        norm = [_norm(c) for c in row]
        if any(h in _HINTS["refdes"] for h in norm):
            return i
    return 0


def parse(filename: str, data: bytes, board: Board | None = None) -> Board:
    """BOM'u ayrıştırır. ``board`` verilirse mevcut komponentleri zenginleştirir."""
    board = board or Board(name="board")
    rows = _read_rows(filename, data)
    if not rows:
        return board

    hdr_i = _find_header_row(rows)
    headers = rows[hdr_i]
    cols = _match_columns(headers)
    if "refdes" not in cols:
        board.warnings.append(f"BOM '{filename}': refdes kolonu bulunamadı, atlandı")
        return board

    def cell(row, field):
        idx = cols.get(field)
        if idx is None or idx >= len(row):
            return None
        v = str(row[idx]).strip()
        return v or None

    dnp_count = 0
    for row in rows[hdr_i + 1:]:
        if not any(str(c).strip() for c in row):
            continue
        refs_cell = cell(row, "refdes")
        if not refs_cell:
            continue
        dnp_reason = _read_populated(row, cell, cols, headers)
        refdes_list = [x for r in _REFDES_SPLIT.split(refs_cell) if r for x in _aralik_ac(r)]
        for refdes in refdes_list:
            comp = board.get_or_create_component(refdes)
            comp.extra["in_bom"] = True
            pn = cell(row, "part_number")
            _set(comp, "part_number", pn)
            # üretici PN: açık MPN kolonu öncelikli; yoksa genel parça-no
            # kolonu MPN kabul edilir (çoğu üretim BOM'unda öyledir)
            mpn = cell(row, "manufacturer_pn") or pn
            _set(comp, "manufacturer_pn", mpn)
            # kurum no BOM'da yoksa MPN'e düş (boş kalmasın)
            _set(comp, "part_number", mpn)
            _set(comp, "value", cell(row, "value"))
            _set(comp, "footprint", cell(row, "footprint"))
            _set(comp, "manufacturer", cell(row, "manufacturer"))
            _set(comp, "description", cell(row, "description"))
            # Dizgi bilgisi YAPIŞKANDIR: bir kez "dizilmiyor" olan parça hiçbir
            # kaynak tarafından yeniden "dizili" yapılamaz (şematikten
            # gelen DNP ile BOM birlikte çalışır).
            if dnp_reason and comp.populated:
                comp.populated = False
                comp.dnp_note = comp.dnp_note or dnp_reason
                dnp_count += 1

    if dnp_count:
        board.warnings.append(
            f"BOM '{filename}': {dnp_count} parça DİZİLMİYOR olarak işaretlendi "
            f"(populated=false) — gerekçe dnp_note alanında")
    return board


# Damga taramasının DIŞINDA tutulan kolonlar: parça numaraları. Bir parça
# numarasının içinde geçen harf dizisi dizgi kararı vermemeli.
_NO_SCAN = ("refdes", "part_number", "manufacturer_pn")


def _read_populated(row: list, cell, cols: dict, headers: list) -> str | None:
    """Satırdan dizgi kararı — dizilmiyorsa GEREKÇE metni, aksi halde None.

    Sıra (ilki kazanır):
      1. olumlu anlamlı durum kolonu  — "Durum: dizili değil"
      2. olumsuz anlamlı bayrak kolonu — başlığı "DNP", hücresi "X"
      3. herhangi bir SERBEST METİN hücresinde tek başına geçen damga —
         "100nF DNP", "Comment: DO NOT POPULATE". Parça numarası kolonları
         taranmaz.
    Miktar 0 tek başına gerekçe SAYILMAZ: birçok BOM'da bilgi amaçlı 0'lar var.
    """
    status = cell(row, "assembly")
    if status is not None:
        state = parse_populated(status)
        if state is False:
            return f"BOM durum kolonu: {status.strip()}"
        if state is True:
            return None          # açıkça dizili — damga taraması yapılmaz

    flag = cell(row, "dnp_flag")
    if flag and _FLAG_TRUE.match(_norm(flag)):
        return f"BOM DNP kolonu: {flag.strip()}"

    skip = {cols[f] for f in _NO_SCAN if f in cols}
    for idx, raw in enumerate(row):
        if idx in skip or not str(raw).strip():
            continue
        m = _DNP_TOKEN.search(_norm(raw))
        if m:
            head = str(headers[idx]).strip() if idx < len(headers) else f"#{idx}"
            return f"BOM '{head}' hücresinde '{m.group(1).upper()}' damgası"
    return None
