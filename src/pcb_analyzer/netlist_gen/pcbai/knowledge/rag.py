"""Offline RAG — datasheet metnini parçalayıp basit benzerlik araması yapar.

Tam vektör DB (Chroma/LanceDB/FAISS) + nomic-embed kurulu değilse, bağımlılıksız
bir TF tabanlı yedek kullanılır (gömme yok ama anahtar kelime örtüşmesiyle ilgili
parçaları çeker). Böylece offline ortamda hiç ek paket olmadan da çalışır.

Gerçek bir embedding kaynağı yoktur: arama tamamen yerel ve bağımlılıksızdır.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter

from .. import config as config_mod
from . import icrecord, pinspec
from .datasheets import DatasheetLibrary
from .icdb import ICDatabase
from .llm import make_llm_client
import threading

_YAZ_KILIDI = threading.Lock()

_WORD = re.compile(r"[a-zA-Z0-9_]+")

# --------------------------------------------------------------- LLM sorgusu
# Entegre bilgisi HER ZAMAN bu biçimde istenir: kısa özet + hap bilgi işlev
# maddeleri + pin künyesi tablosu. Tablo sayesinde pin ADI ve TİPİ de
# veritabanına girer; kart JSON'unda pinlerin görev açıklaması buradan gelir.
IC_SYSTEM = (
    "Sen bir elektronik mühendisisin. Bir kart üzerindeki komponenti, üretici "
    "adı ve parça numarasından yola çıkarak bir donanım/test mühendisine "
    "teknik olarak anlaşılır ve DETAYLI biçimde açıklarsın.\n"
    "Bilgiyi mümkün olduğunca ÜRETİCİNİN RESMİ DATASHEET'ine dayandır. "
    "Datasheet'te bulunmayan bir bilgiyi yazma; gerekiyorsa 'datasheet'te "
    "belirtilmemiş' de. TAHMİN YAPMA, kesin olmayanı kesinmiş gibi yazma. "
    "Parçayı hiç tanımıyorsan yalnızca {\"bilinmiyor\": true} döndür.\n"
    "Cevabın SADECE JSON olsun: kod bloğu, başlık, açıklama cümlesi ekleme. "
    "LaTeX kullanma, birimleri düz yaz (-55°C, 0.1 µF, 2.7 V). Türkçe yaz.")

# Şablon: docs/datasheet_prompt.txt ile aynı dört bölüm. Anahtarlar kayıt
# biçimiyle birebir aynı (pcbai.knowledge.icrecord) → cevap doğrudan kayıttır.
_IC_JSON_SEMASI = """{
  "temel_bilgiler": {
    "uretici": "", "parca_numarasi": "", "komponent_tipi": "",
    "urun_ailesi": "", "kullanim_amaci": "", "tanim": ""
  },
  "ne_ise_yarar": "",
  "teknik_ozellikler": { "<ozellik adi>": "<deger>" },
  "pinler": [
    {"pin": "", "ad": "", "tip": "", "gorev": "",
     "elektriksel": "", "baglanti": "", "notlar": ""}
  ],
  "pin_gruplari": [ {"ad": "", "pinler": "", "aciklama": ""} ]
}"""

# 3. bölümde İSTENEN başlıklar — komponent için geçerli olmayanlar yazılmaz
_TEKNIK_BASLIKLAR = (
    "Paket tipi · Arayüz tipi · Protokol özellikleri · Kanal/giriş/çıkış sayısı · "
    "Çalışma modları · Besleme/çıkış gerilimi aralığı · Önerilen besleme gerilimi · "
    "Besleme/çıkış akımı · Standby ve aktif akım · Güç tüketimi ve modları · "
    "OVP/UVP/OCP/SCP/OTP, ters akım-gerilim korumaları · Enable/Reset özellikleri · "
    "Logic HIGH/LOW seviyeleri · Giriş/çıkış empedansı · Pull-up/pull-down "
    "gereksinimleri · Yön (direction) bilgisi · Response time · Sampling rate · "
    "Çözünürlük · Kazanç oranları · Frekans/bant genişliği ve saat özellikleri · "
    "Slave/master özelliği · Device address ve adres seçenekleri · CRC/checksum · "
    "Setup/hold/rise/fall/timeout süreleri · Sıcaklık aralığı · Nem aralığı · "
    "ESD rating · Kazanç-bant genişliği çarpımı (GBW) · Eğim hızı (slew rate) · "
    "Giriş ofset gerilimi (VOS) · Açık çevrim kazancı (AOL) · İletim direnci (RON) · "
    "Düşüm gerilimi (dropout) · Sabit çıkış gerilimi · Durgun akım (quiescent) · "
    "parça için önemli diğer elektriksel özellikler")


def teknik_basliklar() -> list[str]:
    """3. bölümde beklenen başlıklar — elle kayıt girişinde öneri listesidir.

    LLM'e sorulan başlıklarla birebir aynıdır: elle girilen kayıt da aynı
    alanları taşısın, iki kaynak arasında biçim ayrışması olmasın.
    """
    return [b.strip() for b in _TEKNIK_BASLIKLAR.split("·") if b.strip()]


def ic_prompt(part_label: str, manufacturer: str = "") -> str:
    """Entegre künyesi sorgusu — cevap JSON, biçim veritabanı kaydıyla aynı."""
    kimlik = (f"Üretici: {manufacturer}\nParça numarası: {part_label}"
              if manufacturer else f"Parça numarası: {part_label}")
    return (
        f"MALZEME:\n{kimlik}\n\n"
        "Bu komponenti aşağıdaki JSON şemasıyla, TAM OLARAK bu anahtarlarla "
        "açıkla:\n\n" + _IC_JSON_SEMASI + "\n\n"
        "Bölümler:\n"
        "1) temel_bilgiler — üretici, MPN, komponent tipi, ürün ailesi, ana "
        "kullanım amacı ve kısa/anlaşılır tanım.\n"
        "2) ne_ise_yarar — komponentin devrede ne yaptığını ve nasıl "
        "çalıştığını teknik ama anlaşılır anlat.\n"
        "3) teknik_ozellikler — datasheet'teki önemli parametreleri ayrıntılı "
        "listele. Şu başlıkları DEĞERLENDİR, yalnız bu parça için GEÇERLİ "
        f"olanları yaz: {_TEKNIK_BASLIKLAR}.\n"
        "4) pinler — her pin için numara, ad, tip, görev, elektriksel "
        "karakteristik, bağlantı şekli (geçerliyse) ve önemli diğer ayrıntılar. "
        "Önemli pinleri daha ayrıntılı açıkla ve neden önemli olduğunu belirt.\n\n"
        "Kurallar:\n"
        "- 'tip' yalnız şunlardan biri: Giriş, Çıkış, Giriş/Çıkış, Güç, "
        "Açık drain, Pasif, Bağlantısız.\n"
        "- Pin adları datasheet'teki adlardır (SCL, GND, V+, ADD0…); çevirme, "
        "değiştirme.\n"
        "- Kılıfa göre pin numarası değişiyorsa en yaygın kılıfı kullan; pin "
        "numaralarından emin değilsen 'pinler' listesini BOŞ bırak.\n"
        f"- Pin sayısı {icrecord.GRUPLAMA_ESIGI}'den çoksa pinleri tek tek "
        "yazmak yerine 'pin_gruplari' ile grupla (ör. veri yolu, adres, güç) ve "
        "yalnız kritik pinleri 'pinler' içinde ayrıntılandır.\n"
        "- Op-amp/karşılaştırıcı, regülatör ve analog anahtarlarda GBW, eğim "
        "hızı, ofset, açık çevrim kazancı, düşüm gerilimi, durgun akım ve RON "
        "devre simülasyonunda kullanılır: datasheet'te varsa 'Tipik 3 MHz "
        "(Maksimum …)' biçiminde, birimiyle ve koşuluyla (G = +1, 5 V besleme) "
        "yaz.\n"
        "- Geçerli olmayan alanı boş bırak, uydurma.")


_JSON_BLOCK = re.compile(r"\{.*\}", re.S)


def parse_ic_response(answer: str | None) -> dict:
    """LLM cevabını kayda çevirir: önce JSON, olmazsa eski düz metin biçimi.

    Model bazen JSON'u ```json bloğuna sarar ya da öncesine bir cümle ekler;
    metindeki ilk ``{ … }`` bloğu ayıklanır. JSON çözülemezse eski
    ÖZET/İŞLEVLER/PINOUT biçimi denenir — böylece eski modeller de çalışır.
    """
    if not answer:
        return {}
    text = answer.strip()
    m = _JSON_BLOCK.search(text)
    if m:
        try:
            data = json.loads(m.group(0))
        except ValueError:
            data = None
        if isinstance(data, dict):
            if data.get("bilinmiyor") is True:
                return {}
            rec = icrecord.parse_llm_json(data)
            if rec:
                return rec
    # yedek: eski düz metin biçimi
    parsed = pinspec.parse_ic_answer(text)
    if parsed.get("summary") or parsed.get("pinout"):
        return icrecord.normalize({
            "summary": parsed.get("summary"),
            "how_it_works": parsed.get("how_it_works"),
            "pinout": parsed.get("pinout") or {},
        })
    return {}


def _info_from_record(rec: dict, *, source, offline: bool,
                      knowledge_source: str, note: str) -> dict:
    """Çözülen kaydı ``explain_ic`` bilgi sözlüğüne çevirir."""
    info = {
        "summary": rec.get("summary"),
        "how_it_works": rec.get("how_it_works"),
        "pinout": rec.get("pinout") or None,
        "key_specs": rec.get("key_specs") or {},
        "category": rec.get("category"),
        "manufacturer": rec.get("manufacturer"),
        # şablonun dört bölümü — kayda ve rapora olduğu gibi geçer
        "temel_bilgiler": rec.get("temel_bilgiler"),
        "ne_ise_yarar": rec.get("ne_ise_yarar"),
        "teknik_ozellikler": rec.get("teknik_ozellikler"),
        "pinler": rec.get("pinler"),
        "pin_gruplari": rec.get("pin_gruplari"),
        "source": source,
        "available_offline": offline,
        "confidence": "low",
        "knowledge_source": knowledge_source,
        "note": note,
    }
    return {k: v for k, v in info.items()
            if v not in (None, "", [], {}) or k in ("summary", "how_it_works",
                                                    "source", "available_offline")}


def _tokenize(text: str) -> list[str]:
    return [w.lower() for w in _WORD.findall(text)]


def chunk_text(text: str, size: int = 800, overlap: int = 150) -> list[str]:
    """Metni örtüşmeli parçalara böl (yaklaşık kelime bazlı)."""
    words = text.split()
    if not words:
        return []
    chunks, i = [], 0
    while i < len(words):
        chunk = " ".join(words[i:i + size])
        chunks.append(chunk)
        i += size - overlap
    return chunks


class SimpleRetriever:
    """Bağımlılıksız TF-IDF benzeri yedek retriever (offline-first)."""

    def __init__(self):
        self._chunks: list[str] = []
        self._tf: list[Counter] = []
        self._df: Counter = Counter()

    def index(self, chunks: list[str]) -> None:
        self._chunks = chunks
        self._tf = []
        self._df = Counter()
        for ch in chunks:
            toks = _tokenize(ch)
            tf = Counter(toks)
            self._tf.append(tf)
            for term in tf:
                self._df[term] += 1

    def query(self, q: str, k: int = 3) -> list[str]:
        if not self._chunks:
            return []
        n = len(self._chunks)
        qtoks = _tokenize(q)
        scores = []
        for i, tf in enumerate(self._tf):
            s = 0.0
            for term in qtoks:
                if term in tf:
                    idf = math.log((n + 1) / (1 + self._df[term])) + 1
                    s += tf[term] * idf
            scores.append((s, i))
        scores.sort(reverse=True)
        return [self._chunks[i] for s, i in scores[:k] if s > 0]


class DatasheetRAG:
    def __init__(self, library: DatasheetLibrary, llm=None,
                 llm_knowledge: bool | None = None,
                 icdb: ICDatabase | None = None,
                 ic_db_only: bool | None = None):
        self.library = library
        self.llm = llm or make_llm_client()
        # Datasheet yokken LLM kendi bilgisini kullanabilsin mi? Açıkça
        # verilmezse ayarlardan (config + PCBAI_LLM_KNOWLEDGE env) çözülür.
        cfg = config_mod.load()
        if llm_knowledge is None:
            llm_knowledge = bool(cfg.get("llm_knowledge"))
        self.llm_knowledge = llm_knowledge
        # yerel IC bilgi veritabanı: LLM'den ÖNCE bakılır; LLM cevapları
        # (ayar açıksa) buraya otomatik kaydedilir → ikinci işleyiş hızlı
        # DİKKAT: 'icdb or ICDatabase()' YAZILMAZ — ICDatabase __len__
        # tanımlar, boş veritabanı falsy olur ve verilen dizin sessizce
        # yok sayılıp kullanıcı dizinine düşülürdü (oto-kayıt da oraya
        # yazılırdı).
        self.icdb = icdb if icdb is not None else ICDatabase()
        self.icdb_autosave = bool(cfg.get("ic_db_autosave", True))
        # ENTEGRE bilgisi yalnız veritabanından mı gelsin? Açıkken kart
        # işlenirken LLM'e HİÇ gidilmez; kayıt yoksa alanlar boş kalır.
        if ic_db_only is None:
            ic_db_only = bool(cfg.get("ic_db_only", True))
        self.ic_db_only = ic_db_only
        self._cache: dict[str, SimpleRetriever] = {}

    def _autosave(self, part_number: str, manufacturer: str,
                  info: dict) -> None:
        """LLM'den gelen bilgiyi IC veritabanına yaz (elle kayıt ezilmez)."""
        if not self.icdb_autosave:
            return
        with _YAZ_KILIDI:     # paralel zenginleştirmede dosyaya tek tek yazılır
            self._autosave_unsafe(part_number, manufacturer, info)

    def _autosave_unsafe(self, part_number: str, manufacturer: str,
                         info: dict) -> None:
        try:
            # Kayıt, sorgu şablonunun DÖRT BÖLÜMÜYLE saklanır; türev alanlar
            # (summary/how_it_works/pinout) yüklemede yeniden hesaplanır.
            rec = {
                "part_number": part_number,
                "datasheet": info.get("source") or "",
                "notes": "",
                "source": "llm",
                "knowledge_source": info.get("knowledge_source"),
            }
            for key in ("temel_bilgiler", "ne_ise_yarar", "teknik_ozellikler",
                        "pinler", "pin_gruplari"):
                if info.get(key):
                    rec[key] = info[key]
            temel = dict(rec.get("temel_bilgiler") or {})
            temel.setdefault("parca_numarasi", part_number)
            if manufacturer:
                temel.setdefault("uretici", manufacturer)
            if temel:
                rec["temel_bilgiler"] = temel
            # dört bölüm hiç gelmediyse (eski düz metin biçimi) türevleri yaz
            if not any(rec.get(k) for k in ("temel_bilgiler", "ne_ise_yarar",
                                            "teknik_ozellikler", "pinler")):
                rec["manufacturer"] = manufacturer or ""
                rec["summary"] = info.get("summary") or ""
                rec["how_it_works"] = info.get("how_it_works") or ""
                if info.get("pinout"):
                    rec["pinout"] = info["pinout"]
            self.icdb.put(rec)
        except Exception:   # DB yazılamasa da akış bozulmaz
            pass

    def _retriever_for(self, part_number: str) -> SimpleRetriever | None:
        if part_number in self._cache:
            return self._cache[part_number]
        text = self.library.read_text(part_number)
        if not text:
            return None
        r = SimpleRetriever()
        r.index(chunk_text(text))
        self._cache[part_number] = r
        return r

    def context_for(self, part_number: str, question: str, k: int = 3) -> str | None:
        r = self._retriever_for(part_number)
        if not r:
            return None
        chunks = r.query(question, k=k)
        if not chunks:
            # sorgu (ör. Türkçe) İngilizce datasheet'le örtüşmediyse: baş parçalar
            # genelde parçanın tanımını/işlevini içerir → onları kullan.
            chunks = r._chunks[:k]
        return "\n---\n".join(chunks) if chunks else None

    def explain_ic(self, part_number: str, refdes: str = "",
                   role_hint: str = "", manufacturer: str = "") -> dict:
        """IC için {summary, how_it_works, source, confidence} üretir.

        Akış: datasheet bağlamı çek → LLM varsa özetlet → yoksa bağlamdan
        ham özet ver. Datasheet yoksa ve ``llm_knowledge`` açıksa (ayar; varsayılan
        açık, ``PCBAI_LLM_KNOWLEDGE`` env ile ezilebilir) ve LLM
        (kurum içi Kimi/Qwen) erişilebilirse modelin kendi parça bilgisi kullanılır
        (knowledge_source: llm-knowledge, DÜŞÜK güven, açık not). Aksi halde
        eski katı davranış: "bilgi yok", uydurma yok.

        ``manufacturer`` verilirse LLM'e ek bağlam olur (ör.
        "LINEAR TECHNOLOGY LT1076HVIR#PBF").
        """
        # 0) yerel IC bilgi veritabanı — varsa LLM'e hiç gidilmez (hız +
        # kurum onaylı içerik). Elle girilen kayıt yüksek, LLM oto-kaydı
        # düşük güvenle sunulur.
        rec = self.icdb.get(part_number)
        if rec is not None and (rec.get("summary") or rec.get("how_it_works")):
            return ICDatabase.to_info(rec)

        # AYAR: entegre bilgisi yalnız veritabanından. Kayıt yoksa alanlar
        # BOŞ kalır — ne datasheet+LLM ne de LLM'in kendi bilgisi denenir.
        # Veritabanını büyütmek ayrı ve BİLİNÇLİ bir iştir:
        #   pcbai icdb --template <PN>        elle kayıt
        #   pcbai icdb --refresh-pins/-summaries   LLM ile toplu doldurma
        if self.ic_db_only:
            return {
                "summary": None,
                "how_it_works": None,
                "source": None,
                "available_offline": False,
                "confidence": "none",
                "knowledge_source": "ic-db-missing",
                "note": ("Bilgi yok — bu parça IC veritabanında kayıtlı değil. "
                         "Entegrelerde bilgi YALNIZ veritabanından alınıyor "
                         "(ayar: 'Entegre bilgisi yalnız veritabanından'). "
                         "Kayıt eklemek için: pcbai icdb --template "
                         f"{part_number}"),
            }

        # LLM'e verilecek tam etiket: "ÜRETİCİ PN"
        part_label = f"{manufacturer} {part_number}".strip() if manufacturer \
            else part_number
        available = self.library.available(part_number)
        if not available:
            if self.llm_knowledge and self.llm.available():
                # İlk istek (sunucu modeli yüklerken) zaman aşımına düşebilir;
                # boş dönerse bir kez daha dene (geçici hatalar için).
                answer = None
                for _attempt in range(2):
                    answer = self.llm.generate(
                        ic_prompt(part_number, manufacturer),
                        system=IC_SYSTEM)
                    if answer:
                        break
                rec = parse_ic_response(answer)
                if rec:
                    info = _info_from_record(
                        rec, source=None, offline=False,
                        knowledge_source="llm-knowledge",
                        note="LLM bilgisi — datasheet ile doğrulanmadı")
                    self._autosave(part_number, manufacturer, info)
                    return info
                if answer:   # model açıkça "BİLİNMİYOR" dedi
                    note = "Bilgi yok — datasheet yok, LLM parçayı tanımadı"
                else:        # iki denemede de boş → geçici hata/zaman aşımı
                    note = ("Bilgi yok — datasheet yok, LLM yanıt vermedi "
                            "(zaman aşımı/yük olabilir; kartı yeniden işleyin)")
            elif not self.llm_knowledge:
                note = ("Bilgi yok — datasheet bulunamadı (LLM bilgisi için "
                        "LLM ayarlarından 'Datasheet yoksa LLM bilgisini kullan'ı açın)")
            else:   # llm_knowledge açık ama LLM erişilemez
                note = ("Bilgi yok — datasheet bulunamadı ve LLM'e erişilemedi "
                        "(LLM ayarlarından adres/anahtarı kontrol edin)")
            return {
                "summary": None,
                "how_it_works": None,
                "source": None,
                "available_offline": False,
                "confidence": "none",
                "knowledge_source": "missing-datasheet",
                "note": note,
            }

        ctx = self.context_for(part_number, "ne işe yarar nasıl çalışır işlev özellikler")
        path = self.library.find(part_number)

        if self.llm.available() and ctx:
            system = (IC_SYSTEM + " SADECE verilen datasheet bağlamını kullan; "
                      "bağlamda olmayan pini yazma.")
            prompt = (f"Datasheet bağlamı:\n{ctx}\n\n"
                      + ic_prompt(part_number, manufacturer))
            answer = self.llm.generate(prompt, system=system)
            rec = parse_ic_response(answer)
            if rec:
                info = _info_from_record(
                    rec, source=path, offline=True,
                    knowledge_source="rag+llm", note="")
                info["confidence"] = "high"   # datasheet bağlamına dayanıyor
                info.pop("note", None)
                self._autosave(part_number, manufacturer, info)
                return info

        # LLM yok → datasheet bağlamından ham özet (düşük güven)
        if ctx:
            snippet = ctx.replace("\n", " ").strip()[:300]
            return {
                "summary": snippet,
                "how_it_works": None,
                "source": path,
                "available_offline": True,
                "confidence": "low",
                "knowledge_source": "rag-only",
            }
        return {
            "summary": None, "how_it_works": None, "source": path,
            "available_offline": True, "confidence": "none",
            "knowledge_source": "datasheet-no-text",
        }
