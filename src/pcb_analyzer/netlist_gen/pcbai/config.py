"""Kalıcı kullanıcı ayarları — ``~/.pcbai/config.json``.

Kurum içi LLM (API-key'li Kimi 2.6 / Qwen) bağlantı bilgileri burada
saklanır. GUI'deki ayar penceresi bu dosyayı okur/yazar;
``knowledge.llm.make_llm_client`` da buradan beslenir.
"""
from __future__ import annotations

import json
import os

DEFAULTS = {
    # Kurum içi OpenAI-uyumlu uç nokta (Kimi 2.6 / Qwen). Adres boşsa LLM
    # kapalı sayılır ve sistem deterministik yolla eksiksiz çalışır.
    "api_base_url": os.environ.get("PCBAI_API_BASE_URL", ""),
    "api_key": os.environ.get("PCBAI_API_KEY", ""),
    "api_model": os.environ.get("PCBAI_API_MODEL", "kimi-2.6"),
    # ENTEGRELERDE bilgi kaynağı YALNIZ yerel IC veritabanı olsun mu?
    # Açıkken (varsayılan) kart işlenirken entegre için LLM'e HİÇ gidilmez:
    # kayıt varsa oradan gelir, yoksa alanlar BOŞ kalır. Veritabanını
    # bilinçli olarak LLM ile büyütmek için "pcbai icdb --refresh-*"
    # komutları kullanılır — onlar bu ayardan etkilenmez.
    "ic_db_only": True,
    # Datasheet bulunamayan parçalar için LLM'in kendi bilgisini kullan
    # (düşük güven, "datasheet ile doğrulanmadı" notuyla). Açıkken LLM ayarlı
    # ise IC'ler için description/how_it_works modelden doldurulur.
    "llm_knowledge": True,
    # IC bilgi veritabanı dizini (boş = ~/.pcbai/ic_bilgi). Elle bakılan
    # JSON kayıtları: açıklama/pinout/çalışma. LLM'den ÖNCE buraya bakılır.
    "ic_db_dir": os.environ.get("PCBAI_IC_DB_DIR", ""),
    # LLM'den çekilen IC bilgisini veritabanına otomatik kaydet (ikinci
    # işleyiş hızlı olur; elle girilmiş kayıtlar asla ezilmez)
    "ic_db_autosave": True,
    # "X dizilmezse ne olur?" cevaplarını LLM akıcı Türkçeye çevirsin mi?
    # LLM yalnız ANLATIR: bulgularda olmayan sayı/parça/net yazarsa anlatım
    # atılır ve deterministik cevap gösterilir (pcbai/fault_anlatim.py).
    # Varsayılan AÇIK (ilk sürümdeki davranış); yoğun sunucuda kapatılabilir.
    "ariza_llm_anlatim": True,
    # Sohbette deterministik cevabın altına LLM mühendis yorumu; hiçbir
    # motorun tanımadığı soruya kart verisiyle LLM cevabı (uydurma denetimli)
    "llm_sohbet_yorum": True,
    # Kart işlenirken LLM her entegrenin pin bağlantılarını veri sayfası
    # metniyle karşılaştırır (deterministik doğrulamaya EK, alıntı denetimli)
    "llm_tasarim_degerlendirme": True,
    # Debug JSON'unda (debug_<isim>.json) arıza senaryolarına LLM debug
    # anlatımı (belirti, ayırma, onarım); kapsam: "onemli" (kritik/yüksek önemli
    # senaryosu olan parçalar) ya da "tumu" — parça başına bir istek
    "llm_debug_anlatim": True,
    "llm_debug_kapsam": "onemli",
    # ---- LLM hız ayarları (yoğun kurum içi sunucu için) ----
    # Varsayılanlar TEK modelli ilk yapının davranışıdır: istekler sırayla
    # gider, 120 s beklenir, hata olsa da sonraki istek yine denenir (devre
    # kesici kapalı) → yanıt geç de olsa gelir. Hızlandırmalar isteğe bağlı.
    # hızlı mod: blok açıklamaları, LLM'den pasif değeri ve arıza anlatımı
    # atlanır; LLM yalnız entegre bilgisi ve açıkça sorulan sorular için
    "llm_hizli_mod": False,
    "llm_onbellek": True,          # aynı istem yeniden sorulmaz (diskte)
    "llm_onbellek_gun": 90,
    "llm_timeout": 120,            # tek istek için en uzun bekleme (s)
    "llm_max_tokens": 0,           # 0 = sınırsız; ör. 1024 üretimi kısaltır
    "llm_paralel": 1,              # aynı anda gönderilen istek sayısı (1 = sırayla)
    "llm_hata_esigi": 0,           # art arda bu kadar hata → devre kesici (0 = kapalı)
    "llm_bekleme_sn": 300,         # devre kesici açıkken LLM'e gidilmez (s)
    # debug JSON'daki LLM anlatımı için toplam süre bütçesi (s, 0 = sınırsız):
    # en önemli parçadan başlanır, bütçe dolunca kalanlar anlatımsız kalır.
    # Varsayılan 0: süre sınırı yok, bütün önemli parçalar anlatılır.
    "llm_debug_sure_s": 0,
    # İKİNCİ MODEL (ör. ana model Qwen, ikinci DeepSeek — aynı sunucu ve
    # anahtar): iki model havuz olarak çalışır; toplu işler boşta olana
    # dağıtılır, biri yavaşlar/durursa öbürü devralır (pcbai/knowledge/llm.py)
    "api_model_ikinci": "",
    "api_base_url_ikinci": "",     # boşsa ana adres
    "llm_yedek_bekleme_sn": 20,    # tek istekte bu süre yanıt yoksa öbür model de denenir
    "llm_tur_sayisi": 2,           # iki model de yanıt vermezse en çok bu kadar tur (A→B→A→B)
    # hafif işler (blok açıklaması, arıza anlatımı) için ayrı/küçük model
    "api_model_hizli": "",
    "api_base_url_hizli": "",
    # BSDL klasörü (opsiyonel): FPGA/CPLD/DSP/MCU gibi boundary-scan
    # cihazlarının .bsd/.bsdl dosyaları. Boşsa ~/.pcbai/bsdl ve IC bilgi
    # veritabanı klasörü de taranır; hiç dosya yoksa analiz pin adlarından
    # tahminle devam eder.
    "bsdl_dir": os.environ.get("PCBAI_BSDL_DIR", ""),
    # ---- RAG / vektör veritabanı (pcbai/rag) ----
    # Kart verisi + belgeler (datasheet, BRS, kontrol listesi, istasyon
    # dokümanı…) parçalanıp gömülür, hibrit (vektör + BM25 + birebir ad)
    # aranır, yeniden sıralanır ve LLM cevabı kaynak atıflı üretilir.
    # Adres/anahtar boşsa yukarıdaki LLM bağlantısı kullanılır.
    "rag_base_url": os.environ.get("PCBAI_RAG_BASE_URL", ""),
    "rag_api_key": os.environ.get("PCBAI_RAG_API_KEY", ""),
    # embedding modeli ("" = gömme yok: yalnız BM25 + birebir ad araması;
    # "yerel" = bağımlılıksız yerel özetleme vektörü — sunucusuz çalışır)
    "rag_gomme_model": os.environ.get("PCBAI_RAG_EMBED_MODEL", "Qwen3-Embedding-8B"),
    # yeniden sıralama (rerank) modeli ("" = kapalı)
    "rag_rerank_model": os.environ.get("PCBAI_RAG_RERANK_MODEL", "bge-reranker-v2-m3"),
    # cevap modeli ("" = LLM ayarlarındaki ana model)
    "rag_llm_model": os.environ.get("PCBAI_RAG_LLM_MODEL", ""),
    # vektör boyutu (0 = modelin kendi boyutu). Matryoshka destekli modellerde
    # (Qwen3-Embedding) 1024 hem belleği hem aramayı hızlandırır.
    "rag_boyut": 1024,
    "rag_parca_token": 380,        # parça (chunk) hedef boyu (yaklaşık token)
    "rag_ortusme_token": 60,       # ardışık belge parçaları arası örtüşme
    "rag_gomme_azami_token": 0,    # 0 = modele göre (e5: 512, Qwen3/bge-m3: 8192)
    "rag_toplu": 32,               # embedding isteği başına parça sayısı
    "rag_paralel": 2,              # aynı anda giden embedding isteği
    "rag_timeout": 120,
    "rag_aday": 60,                # her arama kolundan gelen aday sayısı
    "rag_rerank_aday": 40,         # yeniden sıralamaya giren aday sayısı
    "rag_sonuc": 10,               # cevaba giren parça sayısı (en çok)
    "rag_baglam_token": 7000,      # LLM'e giden kaynak metni bütçesi
    "rag_mmr_lambda": 1.0,         # <1: MMR çeşitliliği (ör. 0.78); 1 = kapalı
    "rag_crag_esik_alt": 0.10,     # rerank en iyi puanı bunun altındaysa LLM çağrılmaz
    "rag_crag_esik_ust": 0.45,     # bunun üstü (ya da birebir ad isabeti) "güvenilir"
    "rag_duzelt_deneme": 1,        # denetimden geçmeyen cevap için düzeltme turu
    "rag_sohbet": True,            # sohbette dizin varsa RAG bağlamı kullan
    # kart açılınca arka planda dizinle (yalnız değişen bölümler yazılır,
    # yalnız vektörü eksik parçalar gömülür — ikinci açılış saniyeler sürer)
    "rag_otomatik": True,
    "rag_sorgu_oneki": "",         # boş = model adına göre (e5: "query: ")
    "rag_belge_oneki": "",         # boş = model adına göre (e5: "passage: ")
    "rag_db": os.environ.get("PCBAI_RAG_DB", ""),   # boş = ~/.pcbai/rag.sqlite
    # Datasheet kütüphanesi: PDF'ler <KURUM_PN>.pdf ya da <Üretici>_<MPN>.pdf
    # adıyla bir klasörde. Her PDF özetine göre bir kez işlenir (önbellek).
    "datasheet_klasoru": os.environ.get("PCBAI_DATASHEET_DIR", ""),
    "datasheet_onbellek": "",      # boş = ~/.pcbai/datasheet
    # görüntü modeli (VLM): boş = sunucunun model listesinden otomatik bulunur
    "datasheet_vlm_model": os.environ.get("PCBAI_DATASHEET_VLM", ""),
    # kullanıcının çelişki kararları (kilitli; PDF özetine göre). Kurumda
    # ortak bir klasör verilirse ekip aynı kararları paylaşır.
    "datasheet_kararlar": os.environ.get("PCBAI_DATASHEET_KARARLAR", ""),  # boş = ~/.pcbai/datasheet_kararlar
    "datasheet_vlm_dpi": 150,
    # ayar dosyası sürümü (eski dosyaları güvenli varsayılana taşımak için)
    "llm_ayar_surumu": 2,
}

# Sürüm 1'in (hızlandırma ilk eklendiğinde) varsayılanları. Kullanıcı
# Ayarlar'ı kaydettiyse bu değerler dosyaya yazılmış olabilir; kendisi
# değiştirmediyse (değer hâlâ o varsayılansa) güvenli varsayılana dönülür.
_SURUM1_VARSAYILAN = {"llm_timeout": 60, "llm_paralel": 4, "llm_hata_esigi": 2,
                      "ariza_llm_anlatim": False}


def _env_bool(name: str) -> bool | None:
    """Ortam değişkenini bool olarak çöz; tanımsızsa None döner."""
    val = os.environ.get(name)
    if val is None:
        return None
    return val.strip().lower() in ("1", "true", "yes", "on")


def _config_path() -> str:
    base = os.path.join(os.path.expanduser("~"), ".pcbai")
    os.makedirs(base, exist_ok=True)
    return os.path.join(base, "config.json")


# Ollama desteği kaldırıldı; eski config.json'larda kalan anahtarlar sessizce
# yok sayılır (kullanıcı dosyasını elle temizlemek zorunda kalmasın).
_LEGACY_KEYS = ("llm_provider", "ollama_host", "ollama_model")


def load() -> dict:
    """Ayarları yükle; dosya yoksa/bozuksa varsayılanlar döner."""
    cfg = dict(DEFAULTS)
    try:
        with open(_config_path(), "r", encoding="utf-8") as fh:
            dosya = json.load(fh)
        if isinstance(dosya, dict):
            if int(dosya.get("llm_ayar_surumu") or 1) < 2:
                for k, v in _SURUM1_VARSAYILAN.items():
                    if k in dosya and dosya[k] == v:
                        dosya.pop(k)
            dosya.pop("llm_ayar_surumu", None)
            cfg.update(dosya)
    except (OSError, ValueError, TypeError):
        pass
    for key in _LEGACY_KEYS:
        cfg.pop(key, None)
    env_db_only = _env_bool("PCBAI_IC_DB_ONLY")
    if env_db_only is not None:
        cfg["ic_db_only"] = env_db_only
    # env her zaman dosyayı ezebilsin (sunucu/otomasyon senaryosu)
    env_knowledge = _env_bool("PCBAI_LLM_KNOWLEDGE")
    if env_knowledge is not None:
        cfg["llm_knowledge"] = env_knowledge
    return cfg


def save(cfg: dict) -> None:
    merged = dict(DEFAULTS)
    merged.update(cfg)
    for key in _LEGACY_KEYS:
        merged.pop(key, None)
    with open(_config_path(), "w", encoding="utf-8") as fh:
        json.dump(merged, fh, ensure_ascii=False, indent=2)
