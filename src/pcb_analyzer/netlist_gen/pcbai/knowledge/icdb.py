"""IC bilgi veritabanı — elle bakımı kolay, LLM'den önce bakılan yerel kaynak.

Amaç: entegre açıklamaları / pinout / çalışma bilgisi her işleyişte LLM'e
sorulmasın (yavaş). Akış: **önce bu veritabanı**, kayıt yoksa datasheet-RAG/LLM
(eski davranış). Ayar açıksa LLM'den ilk kez çekilen bilgi buraya otomatik
yazılır → aynı parça ikinci kartta anında gelir.

Depolama: bir dizin dolusu JSON (varsayılan ``~/.pcbai/ic_bilgi``; config
``ic_db_dir`` ya da ``PCBAI_IC_DB_DIR`` env ile değiştirilir). İki biçim:

- tek kayıt dosyası:  ``AMS1117-3.3.json`` → ``{...kayıt...}``
- toplu dosya:        ``entegreler.json`` → ``[{...}, {...}]`` veya
  ``{"AMS1117-3.3": {...}, ...}`` (anahtar kayda part_number olarak yazılır)

Kayıt şeması (boş şablon: ``python -m pcbai.cli icdb --template <PN>``)::

    {
      "part_number": "AMS1117-3.3",          # zorunlu
      "aliases": ["AMS1117-33"],             # eş adlar (opsiyonel)
      "series_prefix": ["CRCW0402"],         # SERİ önekleri (pasif aileleri):
                                             # bu önekle başlayan her parça
                                             # bu kayda eşleşir (≥4 karakter)
      "manufacturer": "AMS",
      "category": "LDO regülatör",
      "summary": "1 cümlelik tanım",
      "how_it_works": "kısa işlev maddeleri (hap bilgi)",
      "pinout": {"1": {"name": "GND", "type": "power_in",
                       "desc": "Sistem toprağı"}},
      "key_specs": {"vout": "3.3 V", "iout_max": "1 A"},
      "notes": "serbest not (opsiyonel)",
      "datasheet": "dosya adı ya da URL (opsiyonel)",
      "source": "manuel"                     # manuel | llm (oto-kayıt)
    }

``pinout`` her pin için **ad + tip + görev** taşır (bkz. ``pinspec``). Eski
düz metin biçimi (``"3": "RSTb (reset)"``) okunmaya devam eder: yüklemede
otomatik olarak yeni üçlüye çevrilir. Dosyaları kalıcı olarak yeni biçime
yazmak için: ``pcbai icdb --migrate-pins``.

Elle girilen kayıtlar (``source`` 'llm' DEĞİLSE) yüksek güvenli sayılır;
LLM oto-kayıtları düşük güvenle ve notla sunulur. ``put()`` elle girilmiş
bir kaydın üstüne asla LLM kaydı yazmaz.
"""
from __future__ import annotations

import contextvars
import json
import os
import pickle
import re
import sys
from datetime import date

from .. import config as config_mod
from . import icrecord, pinspec, pn_eslesme

# eşleşme için parça numarası normalizasyonu: harf/rakam dışı her şey atılır
_NORM = re.compile(r"[^A-Z0-9]")
# önek eşleşmesi için alt sınır — "LM3" gibi kısa öneklerin yanlış
# eşleşmesini önler (STM32F407VGT6 ↔ STM32F407 gibi gerçek aile eşleşir)
_MIN_PREFIX = 7
# seri öneki alt sınırı: pasif aileleri 3 harfli olabilir (GRM, ERJ, KGM, TAJ).
# Yalnız açıkça "series_prefix" verilen kayıtlarda kullanılır — kaza olmaz.
_MIN_SERIES_PREFIX = 3
# KISA seri öneklerinde (3 karakter) KUYRUK ŞEKLİ kuralı. Pasif aile parça
# numaraları "önek + kılıf/değer kodu"dur ve kuyrukta MUTLAKA harf bulunur:
#   GRM155R61A105KE15 · ERJ2RKF1002X · TAJA106K016RNJ · TPSD226K025R0200
# Entegre numaraları ise "harf öneki + salt rakam" biçimindedir:
#   TPS62130 · LM2596 · MAX3232
# Bu yüzden 3 harflik bir önek, kuyruğu tamamen rakam olan bir sorguyu
# EŞLEŞTİRMEZ. Aksi hâlde AVX "TPS" tantal ailesi, TI'nin bütün TPS güç
# entegrelerini yutuyordu (sorgu yanlış kayıttan cevap alıyordu).
_SERIES_TAIL_SAFE_LEN = 4


def _series_tail_ok(prefix: str, key: str) -> bool:
    """Kısa önekte kuyruk harf içermeli — salt rakam kuyruk entegre demektir."""
    if len(prefix) >= _SERIES_TAIL_SAFE_LEN:
        return True
    tail = key[len(prefix):]
    return bool(tail) and any(c.isalpha() for c in tail)


def normalize_pn(pn: str) -> str:
    return _NORM.sub("", (pn or "").upper())


# LLM cevaplarındaki soru-başlığı kalıntıları: "**(1) Ne işe yarar?**",
# "(2) Nasıl çalışır:", "**(1) İşlevi:** ..." gibi önekler ayıklanır.
_HEAD_RE = re.compile(
    r"^[\s*#>\-]*\(?\s*\d+\s*\)?[\s.:*\-)]*"
    r"(?:[Nn]e\s+[İi]şe\s+[Yy]arar\w*|[İi]şlev\w*|[Nn]asıl\s+[Çç]alışır\w*|"
    r"[Çç]alışma\s+[Pp]rensibi|[Nn]e\s+için\s+kullanılır)"
    r"[\s?:.!*\-]*")


def clean_llm_answer(text: str | None) -> tuple[str | None, str | None]:
    """LLM cevabından soru başlıklarını ayıklar → (summary, temiz_metin).

    "**(1) Ne işe yarar?**" gibi başlık-satırları atılır; "**(1) İşlevi:**
    içerik" gibi satırlarda önek soyulup içerik korunur. summary = ilk gerçek
    içerik satırı. Hiç içerik kalmazsa (None, None) döner.
    """
    if not text:
        return None, None
    lines: list[str] = []
    for raw in str(text).splitlines():
        line = raw.strip()
        if not line:
            continue
        line = _HEAD_RE.sub("", line).strip().strip("*").strip(" :-—").strip()
        if line:
            lines.append(line)
    if not lines:
        return None, None
    return lines[0][:300], "\n".join(lines)


def repair_llm_record(rec: dict) -> dict:
    """LLM oto-kaydındaki başlık-kalıntılı summary/how_it_works'ü onarır.

    Eski bozuk kayıtlar (özet = "**(1) Ne işe yarar?**") yükleme sırasında
    düzelir; hiç içerik yoksa alanlar boşaltılır → parça bir sonraki işleyişte
    LLM'den yeniden (düzgün ayrıştırmayla) çekilip üstüne yazılır.
    """
    base = rec.get("how_it_works") or rec.get("summary")
    summary, full = clean_llm_answer(base)
    rec["summary"] = summary
    rec["how_it_works"] = full
    return rec


def default_dir() -> str:
    env = os.environ.get("PCBAI_IC_DB_DIR")
    if env:
        return env
    cfg_dir = config_mod.load().get("ic_db_dir")
    if cfg_dir:
        return cfg_dir
    return os.path.join(os.path.expanduser("~"), ".pcbai", "ic_bilgi")


def bundled_dir() -> str | None:
    """Uygulamayla PAKETLENEN (salt-okunur) hazır IC bilgi dizini.

    - PyInstaller .exe içinde: ``sys._MEIPASS/ic_bilgi`` (spec ile gömülür).
    - Kaynaktan çalışırken: repo'daki ``sample_data/ic_bilgi``.
    Böylece kullanıcı hiçbir dizin ayarı yapmadan hazır 100+ kayıt gelir.
    Bulunamazsa None döner.
    """
    base = getattr(sys, "_MEIPASS", None)      # PyInstaller çıkarma dizini
    if base:
        d = os.path.join(base, "ic_bilgi")
        if os.path.isdir(d):
            return d
    d = os.path.normpath(os.path.join(
        os.path.dirname(__file__), "..", "..", "sample_data", "ic_bilgi"))
    return d if os.path.isdir(d) else None


# KARTAI: seçilen datasheet klasörü. YALNIZ bu bilgisayarda schematic-ai'nin kendi
# kullanıcı kayıtları yoksa onların yerine okunur (varsa sonuç schematic-ai ile aynı kalır).
EK_DIZIN: contextvars.ContextVar[str | None] = contextvars.ContextVar("pcbai_icdb_ek_dizin", default=None)


def _kullanici_dizini() -> str:
    user = default_dir()
    ek = EK_DIZIN.get()
    if ek and not (os.path.isdir(user) and any(True for _ in _json_dosyalari(user))):
        return ek
    return user


class ICDatabase:
    """Yerel IC bilgi havuzu. Yükleme bir kez yapılır (init).

    ``base_dir`` verilmezse iki kaynak birleştirilir: önce PAKETLENEN hazır
    dizin (bundled_dir, salt-okunur temel), sonra KULLANICI dizini
    (default_dir) — kullanıcı kayıtları paketlenenleri tamamlar/ezer. LLM
    oto-kayıtları daima kullanıcı dizinine yazılır (pakete yazılmaz).
    """

    def __init__(self, base_dir: str | None = None):
        if base_dir is not None:                # açık dizin (test/özel): yalnız o
            self._dirs = [base_dir]
            self.dir = base_dir
        else:
            user = default_dir()
            self.dir = user                     # yazma daima kullanıcı dizinine
            bundle = bundled_dir()
            # önce paketlenen (temel), sonra kullanıcı (ezer/tamamlar)
            self._dirs = [d for d in (bundle, _kullanici_dizini()) if d]
        self._records: dict[str, dict] = {}    # normalize PN -> kayıt
        self._alias: dict[str, str] = {}       # normalize alias -> normalize PN
        self._series: dict[str, str] = {}      # normalize seri öneki -> PN
        self.load_errors: list[str] = []
        self._load()

    # ---------------------------------------------------------- yükleme
    def _add_record(self, rec: dict, fname: str) -> None:
        # Tek bir bozuk kayıt BÜTÜN veritabanını düşürmesin: hata o kaydın
        # adıyla load_errors'a yazılır, diğer kayıtlar okunmaya devam eder.
        try:
            self._add_record_unsafe(rec, fname)
        except Exception as e:  # noqa: BLE001
            pn = rec.get("part_number") if isinstance(rec, dict) else None
            self.load_errors.append(
                f"{fname}: {pn or '?'} kaydı okunamadı ({type(e).__name__}: "
                f"{e}) — atlandı")

    def _add_record_unsafe(self, rec: dict, fname: str) -> None:
        pn_ham = rec.get("part_number")
        if not pn_ham or not isinstance(rec, dict):
            self.load_errors.append(f"{fname}: part_number alanı yok — atlandı")
            return
        # "EPCQ256SI16N (Ordering Code tablosunda …)" → anahtar yalnız numara
        pn = icrecord.temiz_pn(pn_ham)
        key = normalize_pn(pn)
        if not key:
            return
        # elle girilen kayıt LLM oto-kaydını her zaman ezer (tersi olmaz)
        old = self._records.get(key)
        if old and old.get("source") != "llm" and rec.get("source") == "llm":
            return
        # LLM oto-kayıtlarındaki soru-başlığı kalıntılarını onar
        if rec.get("source") == "llm":
            rec = repair_llm_record(rec)
        # KAYIT BİÇİMİ: dosya ister dört bölümlü yeni biçimde (temel_bilgiler /
        # ne_ise_yarar / teknik_ozellikler / pinler) ister eski türev alanlarla
        # yazılmış olsun, bellekte HER İKİSİ de bulunur → eski okuyucular
        # (devre analizi, kart JSON'u, doğrulama) değişmeden çalışır.
        rec = icrecord.normalize(rec)
        # pin künyesi tek biçime getirilir: eski düz metin ("VDD (besleme)")
        # de yeni {name, type, desc} üçlüsü olarak okunur
        if rec.get("pinout"):
            rec = {**rec, "pinout": pinspec.normalize_pinout(
                rec["pinout"], rec.get("electrical"))}
        self._records[key] = rec
        self.__dict__.pop("_get_onb", None)          # kayıt eklendi: arama önbelleği bayat
        self.__dict__.pop("_aile_ix", None)
        # SERİ ÖNEKİ: pasif ailelerinde (CRCW/GRM/C0603C…) parça numarası
        # "önek + kılıf + değer" biçimindedir; bu önekle BAŞLAYAN her parça bu
        # kayda aittir. Aile-öneki kuralının uzunluk şartına takılmasın diye
        # ayrı indekste tutulur (en az 3 karakter — GRM/ERJ gibi aileler).
        for sp in rec.get("series_prefix") or []:
            spk = normalize_pn(sp)
            if len(spk) >= _MIN_SERIES_PREFIX:
                self._series[spk] = key
        for al in rec.get("aliases") or []:
            ak = normalize_pn(al)
            if ak:
                self._alias[ak] = key
        ham_key = normalize_pn(pn_ham)
        if ham_key and ham_key != key:
            self._alias.setdefault(ham_key, key)

    def _load(self) -> None:
        # birden çok dizin: sonraki dizin öncekini tamamlar/ezer
        seen_dirs = []
        for d in self._dirs:
            if d and d not in seen_dirs:
                seen_dirs.append(d)
        # ÖNBELLEK: kütüphane ağ klasöründe binlerce dosya olabilir ve bir kart
        # işlenirken veritabanı birkaç kez açılır. Dosyaların yolu/boyutu/
        # değişme zamanı aynıysa önceki okuma yeniden kullanılır; tek dosya
        # değişse (ya da eklense/silinse) bütün klasör yeniden okunur.
        imza = _klasor_imzasi(seen_dirs)
        onceki = _ONBELLEK.get(tuple(seen_dirs))
        if onceki is not None and onceki[0] == imza:
            # her örnek BAĞIMSIZ kopya alır: bir yerde kayda yapılan değişiklik
            # başka bir veritabanı nesnesine sızmaz
            (self._records, self._alias, self._series,
             self.load_errors) = pickle.loads(onceki[1])
            return
        for d in seen_dirs:
            self._load_dir(d)
        try:
            _ONBELLEK[tuple(seen_dirs)] = (imza, pickle.dumps(
                (self._records, self._alias, self._series, self.load_errors)))
        except Exception:  # noqa: BLE001 — önbelleğe alınamayan kayıt: önbelleksiz
            _ONBELLEK.pop(tuple(seen_dirs), None)

    def _load_dir(self, base: str) -> None:
        if not os.path.isdir(base):
            return
        for path in _json_dosyalari(base):
            fname = os.path.relpath(path, base)
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
            except (OSError, ValueError) as e:
                self.load_errors.append(f"{fname}: okunamadı ({e})")
                continue
            if isinstance(data, dict) and "part_number" in data:
                self._add_record(data, fname)
            elif isinstance(data, dict) and any(icrecord.bolum_basligi_mi(k)
                                                for k in data):
                # tek parçalık, şablon başlıklı dosya (bkz. _iter_record_files)
                parsed = icrecord.parse_llm_json(data)
                if parsed.get("part_number"):
                    self._add_record(parsed, fname)
                else:
                    self.load_errors.append(
                        f"{fname}: parça numarası bulunamadı — atlandı")
            elif isinstance(data, list):
                for rec in data:
                    if isinstance(rec, dict):
                        self._add_record(rec, fname)
            elif isinstance(data, dict):
                kayitlar = {pn: rec for pn, rec in data.items() if _kayit_gibi(rec)}
                if not kayitlar:
                    # board/netlist JSON'u gibi IC kaydı olmayan dosya: sessizce
                    # geçilir (klasör kütüphane olarak gösterildiğinde yanında
                    # başka JSON'lar da bulunabilir)
                    continue
                for pn, rec in kayitlar.items():
                    rec.setdefault("part_number", pn)
                    self._add_record(rec, fname)

    # ---------------------------------------------------------- sorgu
    def __len__(self) -> int:
        return len(self._records)

    def get(self, part_number: str) -> dict | None:
        """Kayıt ara: birebir → alias → seri öneki → aile öneki (≥7
        karakter) → aile eşleşmesi (paket eki / tek varyant harfi).

        Önek eşleşmesi iki yönlü: DB'de 'STM32F407' varken BOM'daki
        'STM32F407VGT6' bulunur (paket eki farkları için). Aile eşleşmesi
        (``pn_eslesme``) en son denenir: '2N7002' → '2N7002K-T1-E3'; birebir
        eşleşme her zaman kazanır. Eşleşen kayda ``matched_by`` alanı
        eklenerek kopya döndürülür (aile eşleşmesinde ``eslesme_notu`` da).
        """
        key = normalize_pn(part_number)
        if not key:
            return None
        # sonuç önbelleği: büyük kartta aynı PN/değer ("10k", "100nF") binlerce
        # kez sorulur; aile öneki taraması her seferinde tüm kayıtları gezer.
        # Anahtar HAM metin: aile eşleşmesi ayraçlara ("-T1-E3", "/3K") bakar.
        ham = str(part_number).strip().upper()
        onb = self.__dict__.setdefault("_get_onb", {})
        if ham in onb:
            hit = onb[ham]
            return dict(hit) if hit is not None else None
        sonuc = self._get(key)
        if sonuc is None:
            sonuc = self._aile(part_number)
        onb[ham] = sonuc
        return dict(sonuc) if sonuc is not None else None

    def _aile(self, part_number: str) -> dict | None:
        """Paket/sevkiyat eki ya da tek varyant harfi farkıyla eşleşme
        (bkz. ``pn_eslesme``) — düşük güvenli, notlu."""
        ix = self.__dict__.get("_aile_ix")
        if ix is None:
            ix = self.__dict__["_aile_ix"] = pn_eslesme.indeks(self._records)
        hit = pn_eslesme.ara(part_number, ix)
        if hit is None or hit[0] not in self._records:
            return None
        rec = self._records[hit[0]]
        neden = ("paket/sevkiyat eki farkı" if hit[1] == "paket-eki" else
                 "tek varyant harfi + paket eki farkı — değerler varyanta göre değişebilir")
        return {**rec, "matched_by": "aile-eşleşmesi",
                "eslesme_notu": f"aile eşleşmesi: {part_number} ↔ "
                                f"{rec.get('part_number')} ({neden})"}

    def _get(self, key: str) -> dict | None:
        rec = self._records.get(key)
        if rec is not None:
            return {**rec, "matched_by": "birebir"}
        target = self._alias.get(key)
        if target and target in self._records:
            return {**self._records[target], "matched_by": "alias"}
        # seri öneki: sorgu bu önekle başlıyorsa kayıt odur (en uzun önek kazanır)
        best_sp, best_len_sp = None, 0
        for spk, target in self._series.items():
            if not key.startswith(spk) or len(spk) <= best_len_sp:
                continue
            if target not in self._records or not _series_tail_ok(spk, key):
                continue
            best_sp, best_len_sp = self._records[target], len(spk)
        if best_sp is not None:
            return {**best_sp, "matched_by": "seri-öneki"}

        # aile öneki: en uzun eşleşen kayıt kazanır. ALIAS'lar da aday olur —
        # pasif SERİ kayıtlarında (CRCW0402 → CRCW0402100RFKED) eşleşme ancak
        # böyle kurulur; alias "bu kayda ait bilinen kod" demektir.
        candidates = list(self._records.items())
        candidates += [(ak, self._records[target])
                       for ak, target in self._alias.items()
                       if target in self._records]
        best, best_len = None, 0
        for rkey, rec in candidates:
            n = min(len(rkey), len(key))
            if n < _MIN_PREFIX:
                continue
            if key[:n] == rkey[:n] and n > best_len:
                best, best_len = rec, n
        if best is not None:
            return {**best, "matched_by": "aile-öneki"}
        return None

    # ---------------------------------------------------------- yazma
    def put(self, rec: dict) -> bool:
        """Kaydı diske yaz (``<PN>.json``). Elle girilmiş kayıt EZILMEZ.

        Dönüş: yazıldıysa True. LLM oto-kayıtları ``source: llm`` taşır.
        """
        pn = rec.get("part_number")
        if not pn:
            return False
        key = normalize_pn(pn)
        old = self._records.get(key)
        if old and old.get("source") != "llm":
            return False   # elle bakımlı kayıt korunur
        self.__dict__.pop("_get_onb", None)          # yeni kayıt: arama önbelleği bayat
        self.__dict__.pop("_aile_ix", None)
        rec = dict(rec)
        rec.setdefault("source", "llm")
        rec.setdefault("added_at", date.today().isoformat())
        if rec.get("pinout"):
            rec["pinout"] = pinspec.normalize_pinout(rec["pinout"],
                                                     rec.get("electrical"))
        try:
            os.makedirs(self.dir, exist_ok=True)
            safe = re.sub(r"[^\w.+-]", "_", pn)
            with open(os.path.join(self.dir, f"{safe}.json"), "w",
                      encoding="utf-8") as fh:
                json.dump(rec, fh, ensure_ascii=False, indent=2)
        except OSError:
            return False
        self._records[key] = rec
        return True

    # ---------------------------------------------------------- dönüşüm
    @staticmethod
    def to_info(rec: dict) -> dict:
        """DB kaydını ``ic_knowledge`` / ``explain_ic`` bilgi sözlüğüne çevir."""
        from_llm = rec.get("source") == "llm"
        temel = rec.get("temel_bilgiler") or {}
        info = {
            "summary": rec.get("summary"),
            # ANA KULLANIM AMACI — şablonun 1. bölümünden; "kısa tanım"dan
            # (summary) ayrıdır: biri parçanın ne olduğunu, öteki niçin
            # kullanıldığını söyler. Kart JSON'unda ikisi ayrı alanda durur.
            "intended_use": temel.get("kullanim_amaci"),
            "how_it_works": rec.get("how_it_works"),
            "pinout": rec.get("pinout"),
            "pin_functions": rec.get("pin_functions"),
            # elektriksel blok: besleme gerilimi/akımı, pin akım-gerilim
            # sınırları — devre analizinde (electrical.py) kullanılır
            "electrical": rec.get("electrical"),
            "key_specs": rec.get("key_specs") or {},
            "category": rec.get("category"),
            "manufacturer": rec.get("manufacturer"),
            "source": rec.get("datasheet"),
            "available_offline": True,
            "confidence": "low" if from_llm or rec.get("matched_by") == "aile-eşleşmesi"
            else "high",
            "knowledge_source": "ic-db-llm" if from_llm else "ic-db",
            "matched_by": rec.get("matched_by", "birebir"),
            # datasheet sorgu şablonunun dört bölümü — chatbot/rapor bunları
            # olduğu gibi gösterir, LLM cevabı da bu biçimde gelir
            "temel_bilgiler": rec.get("temel_bilgiler"),
            "ne_ise_yarar": rec.get("ne_ise_yarar"),
            "teknik_ozellikler": rec.get("teknik_ozellikler"),
            "pinler": rec.get("pinler"),
            "pin_gruplari": rec.get("pin_gruplari"),
        }
        info = {k: v for k, v in info.items() if v not in (None, "", [], {})
                or k in ("summary", "how_it_works", "available_offline",
                         "confidence", "knowledge_source", "matched_by")}
        notes = []
        if rec.get("notes"):
            notes.append(rec["notes"])
        if from_llm:
            notes.append("LLM bilgisinden otomatik kaydedildi — "
                         "datasheet ile doğrulanmadı")
        if rec.get("matched_by") == "aile-öneki":
            notes.append(f"aile öneki eşleşmesi: {rec.get('part_number')}")
        if rec.get("matched_by") == "aile-eşleşmesi":
            notes.append(rec.get("eslesme_notu") or
                         f"aile eşleşmesi: {rec.get('part_number')}")
        if notes:
            info["note"] = " · ".join(notes)
        return info


# bilgi kaynağı → kullanıcıya gösterilecek etiket
_SOURCE_LABELS = {
    "ic-db": "yerel IC veritabanı (doğrulanmış kayıt)",
    "ic-db-llm": "yerel IC veritabanı (LLM oto-kaydı)",
    "rag+llm": "datasheet + LLM özeti",
    "llm-knowledge": "LLM bilgisi",
    "rag-only": "datasheet alıntısı",
    "ic-db-missing": "IC veritabanında kayıt yok (LLM sorulmadı)",
}


def format_info(info: dict, part_number: str = "") -> str:
    """Bilgi sözlüğünü kullanıcıya sunulacak düzenli metne çevirir.

    ``to_info`` / ``explain_ic`` çıktısını alır; başlık (PN — üretici ·
    kategori), İşlevi, Çalışma prensibi, Öne çıkan özellikler, Pinout ve
    kaynak satırı üretir. Boş alanlar atlanır — yalnız summary'li kayıtlarda
    tek satırlık temiz bir tanım kalır.
    """
    lines: list[str] = []
    head = " · ".join(x for x in (info.get("manufacturer"),
                                  info.get("category")) if x)
    if part_number and head:
        lines.append(f"{part_number} — {head}")
    elif part_number or head:
        lines.append(part_number or head)
    temel = info.get("temel_bilgiler") or {}
    for key, etiket in (("urun_ailesi", "Ürün ailesi"),
                        ("kullanim_amaci", "Ana kullanım amacı")):
        if temel.get(key):
            lines.append(f"{etiket}: {temel[key]}")
    if info.get("summary"):
        lines.append(f"İşlevi: {info['summary']}")
    hw = info.get("how_it_works")
    if hw and hw != info.get("summary"):
        lines.append("Ne işe yarar: " + hw)
    specs = info.get("key_specs") or {}
    if specs:
        lines.append("Teknik özellikler: " + " · ".join(
            f"{str(k).replace('_', ' ')}: {v}" for k, v in specs.items()))
    pin = pinspec.normalize_pinout(info.get("pinout"), info.get("electrical"))
    if pin:
        lines.append("Pin künyesi (no · ad · tip · görev):")
        lines.extend("  " + row for row in pinspec.format_pin_table(pin))
    pinfn = info.get("pin_functions") or {}
    if pinfn and not pin:
        # kılıfa göre pin numarası değişen parçalarda işlev listesi verilir
        lines.append("Pin işlevleri: " + " · ".join(
            f"{k}: {v}" for k, v in pinfn.items()))
    elec = describe_electrical(info.get("electrical"))
    if elec:
        lines.append(elec)
    src = _SOURCE_LABELS.get(info.get("knowledge_source") or "")
    if src:
        lines.append("Kaynak: " + src)
    if info.get("note"):
        lines.append("⚠ " + info["note"])
    return "\n".join(lines)


def describe_electrical(elec: dict | None) -> str:
    """Elektriksel bloğu tek satırlık okunur özete çevirir."""
    if not isinstance(elec, dict):
        return ""
    parts: list[str] = []
    for rail in elec.get("supply") or []:
        if not isinstance(rail, dict):
            continue
        seg = rail.get("name") or "besleme"
        v = _fmt_range(rail.get("v_min"), rail.get("v_typ"), rail.get("v_max"), "V")
        if v:
            seg += f" {v}"
        i = _fmt_current(rail.get("i_typ_ma"), rail.get("i_max_ma"))
        if i:
            seg += f", {i}"
        if rail.get("pins"):
            seg += f" (pin {', '.join(str(p) for p in rail['pins'])})"
        parts.append(seg)
    logic = elec.get("logic") or {}
    if logic.get("vih_min") is not None or logic.get("vil_max") is not None:
        parts.append(f"lojik eşik VIH≥{logic.get('vih_min', '?')} V / "
                     f"VIL≤{logic.get('vil_max', '?')} V")
    if elec.get("io_current_max_ma") is not None:
        parts.append(f"pin başına {elec['io_current_max_ma']} mA")
    return "Elektriksel: " + " · ".join(parts) if parts else ""


def _fmt_range(vmin, vtyp, vmax, unit: str) -> str:
    if vmin is not None and vmax is not None:
        if vtyp is not None:
            return f"{vmin:g}-{vmax:g} {unit} (tipik {vtyp:g})"
        return f"{vmin:g}-{vmax:g} {unit}"
    if vtyp is not None:
        return f"{vtyp:g} {unit}"
    if vmax is not None:
        return f"≤{vmax:g} {unit}"
    if vmin is not None:
        return f"≥{vmin:g} {unit}"
    return ""


def _fmt_current(i_typ, i_max) -> str:
    if i_typ is not None and i_max is not None:
        return f"{i_typ:g} mA tipik / {i_max:g} mA azami"
    if i_typ is not None:
        return f"{i_typ:g} mA tipik"
    if i_max is not None:
        return f"≤{i_max:g} mA"
    return ""


def supply_rails(rec_or_info: dict | None) -> list[dict]:
    """Kayıttaki besleme rail’lerini döndürür (yoksa boş liste)."""
    elec = (rec_or_info or {}).get("electrical") or {}
    return [r for r in (elec.get("supply") or []) if isinstance(r, dict)]


def pin_electrical(rec_or_info: dict | None) -> dict:
    """Pin numarası → elektriksel özellik sözlüğü (tip, v_max, i_max_ma …)."""
    elec = (rec_or_info or {}).get("electrical") or {}
    pins = elec.get("pins") or {}
    return {str(k): v for k, v in pins.items() if isinstance(v, dict)}


def migrate_pins_dir(base_dir: str, dry_run: bool = False) -> dict:
    """Dizindeki tüm kayıtların ``pinout`` alanını yeni biçime çevirip yazar.

    Eski düz metin (``"3": "RSTb (reset)"``) → ``{"name","type","desc"}``.
    Zaten yeni biçimde olan kayıtlara dokunulmaz (dosya yeniden yazılmaz).
    Dönüş: ``{"files": n, "records": n, "changed": n, "errors": [...]}``
    """
    result = {"files": 0, "records": 0, "changed": 0, "errors": []}
    if not os.path.isdir(base_dir):
        result["errors"].append(f"dizin yok: {base_dir}")
        return result
    for fname in sorted(os.listdir(base_dir)):
        if not fname.lower().endswith(".json"):
            continue
        path = os.path.join(base_dir, fname)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as e:
            result["errors"].append(f"{fname}: okunamadı ({e})")
            continue
        result["files"] += 1
        if isinstance(data, dict) and "part_number" in data:
            recs = [data]
        elif isinstance(data, dict) and any(icrecord.bolum_basligi_mi(k)
                                            for k in data):
            # Tek parçalık, şablon BAŞLIKLI dosya ("1_TEMEL_BILGILER",
            # "4_PINLER_VE_PIN_FONKSIYONLARI" …): başlıklar parça numarası
            # sanılıp her bölüm ayrı, adsız bir kayıt oluyordu.
            parsed = icrecord.parse_llm_json(data)
            if not parsed.get("part_number"):
                result["errors"].append(f"{fname}: parça numarası bulunamadı — atlandı")
                continue
            recs = [parsed]
        elif isinstance(data, list):
            recs = [r for r in data if isinstance(r, dict)]
        elif isinstance(data, dict):
            recs = [r for r in data.values() if isinstance(r, dict)]
        else:
            continue
        changed = 0
        for rec in recs:
            result["records"] += 1
            pinout = rec.get("pinout")
            if not isinstance(pinout, dict) or not pinout:
                continue
            new = pinspec.normalize_pinout(pinout, rec.get("electrical"))
            if new and new != pinout:
                rec["pinout"] = new
                changed += 1
        if not changed:
            continue
        result["changed"] += changed
        if dry_run:
            continue
        try:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
        except OSError as e:
            result["errors"].append(f"{fname}: yazılamadı ({e})")
    return result


# IC kaydını tanıtan alanlar: sözlük-biçimli dosyada ({PN: kayıt}) bunlardan
# biri yoksa değer kayıt sayılmaz (board JSON'unun "board"/"stats" alanları)
_KAYIT_ALANLARI = ("part_number", "temel_bilgiler", "ne_ise_yarar", "teknik_ozellikler",
                   "pinler", "pinout", "summary", "how_it_works", "category",
                   "description", "key_specs", "aliases")


_ONBELLEK: dict[tuple, tuple] = {}


def _klasor_imzasi(dizinler) -> tuple:
    out = []
    for d in dizinler:
        if not os.path.isdir(d):
            continue
        for yol in _json_dosyalari(d):
            try:
                st = os.stat(yol)
            except OSError:
                continue
            out.append((yol, st.st_size, st.st_mtime_ns))
    return tuple(out)


def _kayit_gibi(rec) -> bool:
    return isinstance(rec, dict) and any(k in rec for k in _KAYIT_ALANLARI)


def _json_dosyalari(base_dir: str) -> list[str]:
    """Klasördeki JSON dosyaları — ALT KLASÖRLER DAHİL (üreticiye göre
    ayrılmış kütüphaneler). Gizli klasörler ("." ile başlayan) atlanır; sıra
    sabittir (aynı parça iki dosyadaysa sonuncusu kazanır)."""
    out = []
    for kok, dizinler, dosyalar in os.walk(base_dir):
        dizinler[:] = sorted(d for d in dizinler if not d.startswith("."))
        for f in sorted(dosyalar):
            if f.lower().endswith(".json") and not f.startswith("."):
                out.append(os.path.join(kok, f))
    return out


def _iter_record_files(base_dir: str, errors: list):
    """Dizindeki (alt klasörler dahil) her JSON dosyası için ``(yol,
    ham_veri, kayıtlar)`` üretir."""
    if not os.path.isdir(base_dir):
        errors.append(f"dizin yok: {base_dir}")
        return
    for path in _json_dosyalari(base_dir):
        fname = os.path.relpath(path, base_dir)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as e:
            errors.append(f"{fname}: okunamadı ({e})")
            continue
        if isinstance(data, dict) and "part_number" in data:
            recs = [data]
        elif isinstance(data, dict) and any(icrecord.bolum_basligi_mi(k)
                                            for k in data):
            # Tek parçalık, şablon BAŞLIKLI dosya ("1_TEMEL_BILGILER",
            # "4_PINLER_VE_PIN_FONKSIYONLARI" …): başlıklar parça numarası
            # sanılıp her bölüm ayrı, adsız bir kayıt oluyordu.
            parsed = icrecord.parse_llm_json(data)
            if not parsed.get("part_number"):
                errors.append(f"{fname}: parça numarası bulunamadı — atlandı")
                continue
            recs = [parsed]
        elif isinstance(data, list):
            recs = [r for r in data if isinstance(r, dict)]
        elif isinstance(data, dict):
            recs = []
            for pn, rec in data.items():
                if _kayit_gibi(rec):
                    rec.setdefault("part_number", pn)
                    recs.append(rec)
        else:
            continue
        yield path, data, recs


# Pasif / ayrık parça kategorileri — kayıt kategorisinin BAŞI buna uyuyorsa
# entegre değildir. Kayıtlar "Diyot — Schottky", "Kondansatör — MLCC" gibi
# yazıldığı için baş kelimeye bakmak yeterli ve yanlış eleme yapmaz
# ("Motor sürücü — MOSFET çıkışlı" bir entegredir, elenmez).
_PASSIVE_CATEGORY = re.compile(
    r"^(?:direnç|direnc|termistör|termistor|varistör|varistor|potansiyometre|"
    r"kondansat\w*|kapasit\w*|bobin|indüktör|induktor|ferrit|"
    r"diyot|diode|led|kristal|crystal|rezonatör|rezonator|"
    r"sigorta|fuse|ptc|ntc|konnektör|konnektor|soket|jumper|test\s*noktası|"
    r"transistör|transistor|mosfet|jfet|tristör|triyak|"
    r"röle|role|relay|transformatör|transformator|anten|buton|anahtar\s*\(|"
    r"pil|batarya|hoparlör|buzzer)\b", re.I)


# Pasif kelimesiyle başlasa da ENTEGRE olan kategoriler: "LED sürücü",
# "PowerPath ideal diyot denetleyicisi", "MOSFET gate driver" …
_IC_WORD = re.compile(
    r"sürücü|surucu|driver|denetleyici|kontrolcü|kontrolcu|controller|"
    r"regülatör|regulator|dönüştürücü|donusturucu|converter|"
    r"anahtarlayıcı|switch\s*ic|yükselteç|yukseltec|amplifier|"
    r"alıcı|verici|transceiver|çevirici|cevirici|entegre|denetim", re.I)


def is_ic_record(rec: dict) -> bool:
    """Kayıt bir ENTEGREYE mi ait? (pasif/ayrık aile kayıtları hariç)

    İki kanıt kullanılır: ``series_prefix`` (yalnız pasif ailelerinde bulunur:
    CRCW, GRM, ERJ…) ve kategori metninin başı. Emin olunamayan kayıt entegre
    sayılır — süzgecin amacı bariz pasifleri elemektir, agresif eleme değil.
    """
    if rec.get("series_prefix"):
        return False
    head = re.split(r"[—(]", str(rec.get("category") or ""), maxsplit=1)[0].strip()
    if _IC_WORD.search(head):
        return True          # "LED sürücü", "diyot denetleyicisi" → entegre
    return not _PASSIVE_CATEGORY.match(head)


def needs_pin_refresh(rec: dict) -> bool:
    """Kayıtta TİPİ eksik pin var mı? (görev metni eksikse de doldurulabilir)"""
    pinout = rec.get("pinout")
    if not isinstance(pinout, dict) or not pinout:
        return False
    for entry in pinout.values():
        if isinstance(entry, str):
            return True
        if isinstance(entry, dict) and not (entry.get("type")
                                            and entry.get("desc")):
            return True
    return False


def merge_pinout(existing: dict, fresh: dict,
                 add_pins: bool = False) -> tuple[dict, dict]:
    """Yeni künyeyi mevcut kaydın ÜSTÜNE YAZMADAN birleştirir.

    Eşleşme pin ADINA göredir (numara kılıfa göre değişir). Yalnız BOŞ
    ``type``/``desc`` alanları doldurulur; mevcut ad/tip/görev asla değişmez.
    ``add_pins`` açıksa kayıtta hiç olmayan pinler eklenir (numarası boşsa).

    Dönüş: ``(birleşmiş_pinout, {"types": n, "descs": n, "added": n})``
    """
    merged = {k: dict(v) for k, v in existing.items()}
    counts = {"types": 0, "descs": 0, "added": 0}
    by_name = {}
    for pin, entry in merged.items():
        key = pinspec.normalize_name(entry.get("name"))
        if key:
            by_name.setdefault(key, pin)
    for pin, entry in fresh.items():
        key = pinspec.normalize_name(entry.get("name"))
        target = by_name.get(key)
        if target is None:
            if add_pins and str(pin) not in merged:
                merged[str(pin)] = dict(entry)
                counts["added"] += 1
            continue
        cur = merged[target]
        if not cur.get("type") and entry.get("type"):
            cur["type"] = entry["type"]
            counts["types"] += 1
        if not cur.get("desc") and entry.get("desc"):
            cur["desc"] = entry["desc"]
            counts["descs"] += 1
    return merged, counts


def refresh_pins_dir(base_dir: str, ask, part_numbers=None, add_pins=False,
                     dry_run: bool = False, limit: int = 0, only_ics: bool = False,
                     on_progress=None) -> dict:
    """Eksik pin tipi/görevini LLM'e sorup kayıtlara İŞLER (üstüne yazmadan).

    ``ask(part_number, manufacturer) -> {pin: {name, type, desc}}`` çağrılabilir
    olmalıdır (CLI bunu LLM'e bağlar; testte sahte verilir). Model cevap
    vermezse ya da parçayı tanımazsa kayıt olduğu gibi bırakılır.

    Elle girilmiş kayıtlar da işlenir — çünkü yalnız BOŞ alanlar doldurulur;
    dolduran kayıtlara ``pinout_source: "llm"`` düşülür (izlenebilirlik).
    """
    result = {"records": 0, "asked": 0, "updated": 0, "types": 0, "descs": 0,
              "added": 0, "unknown": [], "errors": [], "skipped_non_ic": 0}
    wanted = {normalize_pn(p) for p in (part_numbers or []) if p}
    for path, data, recs in _iter_record_files(base_dir, result["errors"]):
        changed = False
        for rec in recs:
            pn = rec.get("part_number") or ""
            if wanted:
                if normalize_pn(pn) not in wanted:
                    continue
            # ``add_pins`` açıkken pin künyesi HİÇ olmayan kayıtlar da adaydır:
            # ezilecek bir bilgi yoktur, künye sıfırdan kurulur.
            elif not (needs_pin_refresh(rec)
                      or (add_pins and not rec.get("pinout"))):
                continue
            # süzgeç yalnız tarama modunda: parça numarası açıkça verildiyse
            # kullanıcının isteği kazanır
            elif only_ics and not is_ic_record(rec):
                result["skipped_non_ic"] += 1
                continue
            result["records"] += 1
            if limit and result["asked"] >= limit:
                continue
            result["asked"] += 1
            if on_progress:
                on_progress(pn)
            try:
                fresh = ask(pn, rec.get("manufacturer") or "") or {}
            except Exception as e:      # noqa: BLE001 — tek parça patlarsa devam
                result["errors"].append(f"{pn}: {type(e).__name__}: {e}")
                continue
            fresh = pinspec.normalize_pinout(fresh, rec.get("electrical"))
            if not fresh:
                result["unknown"].append(pn)
                continue
            existing = pinspec.normalize_pinout(rec.get("pinout"),
                                                rec.get("electrical"))
            merged, counts = merge_pinout(existing, fresh, add_pins)
            if not any(counts.values()):
                continue
            rec["pinout"] = merged
            rec["pinout_source"] = "llm"
            for key in ("types", "descs", "added"):
                result[key] += counts[key]
            result["updated"] += 1
            changed = True
        if changed and not dry_run:
            try:
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(data, fh, ensure_ascii=False, indent=2)
            except OSError as e:
                result["errors"].append(f"{os.path.basename(path)}: "
                                        f"yazılamadı ({e})")
    return result


# "hap bilgi" sınırı: bundan uzun ``how_it_works`` yeniden yazdırılmaya adaydır
SUMMARY_MAX_LEN = 200


def needs_summary_refresh(rec: dict, max_len: int = SUMMARY_MAX_LEN) -> bool:
    """Kaydın açıklaması "hap bilgi" olamayacak kadar uzun mu?"""
    return len(str(rec.get("how_it_works") or "")) > max_len


def refresh_summaries_dir(base_dir: str, ask, part_numbers=None,
                          max_len: int = SUMMARY_MAX_LEN, dry_run: bool = False,
                          limit: int = 0, only_ics: bool = False,
                          on_progress=None) -> dict:
    """Uzun açıklamaları LLM'e kısa (hap bilgi) biçimde yeniden yazdırır.

    ``ask(part_number, manufacturer) -> {"summary": ..., "how_it_works": ...}``

    Pin künyesinin aksine burada MEVCUT METİN DEĞİŞİR. Bu yüzden üç koruma
    vardır:

    * Yeni metin eskisinden kısa değilse yazılmaz (amaç kısaltmak).
    * Eski metin ``details`` alanında SAKLANIR — elle yazılmış ayrıntı
      kaybolmaz, istenirse geri alınabilir.
    * Model parçayı tanımazsa (boş/BİLİNMİYOR) kayıt olduğu gibi kalır.

    Değişen kayda ``summary_source: "llm"`` düşülür.
    """
    result = {"records": 0, "asked": 0, "updated": 0, "unknown": [],
              "not_shorter": [], "errors": [], "saved_chars": 0,
              "skipped_non_ic": 0}
    wanted = {normalize_pn(p) for p in (part_numbers or []) if p}
    for path, data, recs in _iter_record_files(base_dir, result["errors"]):
        changed = False
        for rec in recs:
            pn = rec.get("part_number") or ""
            if wanted:
                if normalize_pn(pn) not in wanted:
                    continue
            elif not needs_summary_refresh(rec, max_len):
                continue
            elif only_ics and not is_ic_record(rec):
                result["skipped_non_ic"] += 1
                continue
            result["records"] += 1
            if limit and result["asked"] >= limit:
                continue
            result["asked"] += 1
            if on_progress:
                on_progress(pn)
            try:
                fresh = ask(pn, rec.get("manufacturer") or "") or {}
            except Exception as e:      # noqa: BLE001 — tek parça patlarsa devam
                result["errors"].append(f"{pn}: {type(e).__name__}: {e}")
                continue
            new_hw = (fresh.get("how_it_works") or "").strip()
            new_sum = (fresh.get("summary") or "").strip()
            if not new_hw and not new_sum:
                result["unknown"].append(pn)
                continue
            old_hw = str(rec.get("how_it_works") or "")
            if new_hw and len(new_hw) >= len(old_hw) > 0:
                result["not_shorter"].append(pn)
                continue
            if old_hw and not rec.get("details"):
                rec["details"] = old_hw        # ayrıntı kaybolmasın
            if new_sum:
                rec["summary"] = new_sum
            if new_hw:
                rec["how_it_works"] = new_hw
                result["saved_chars"] += len(old_hw) - len(new_hw)
            rec["summary_source"] = "llm"
            result["updated"] += 1
            changed = True
        if changed and not dry_run:
            try:
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(data, fh, ensure_ascii=False, indent=2)
            except OSError as e:
                result["errors"].append(f"{os.path.basename(path)}: "
                                        f"yazılamadı ({e})")
    return result


def template(part_number: str, manufacturer: str = "") -> dict:
    """Elle doldurulacak boş kayıt şablonu (datasheet sorgu biçimiyle aynı).

    Dört bölüm: temel_bilgiler · ne_ise_yarar · teknik_ozellikler · pinler.
    Türev alanlar (summary/how_it_works/pinout) yüklemede hesaplanır.
    """
    return icrecord.template(part_number, manufacturer)
