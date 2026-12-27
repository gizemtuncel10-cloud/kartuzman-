"""LLM istemcisi — OpenAI-uyumlu API (kurum içi Kimi 2.6 / Qwen).

Tek istemci vardır: ``OpenAICompatClient``; ``available()`` / ``generate()`` /
``generate_many()`` / ``list_models()`` sunar. Bağlantı bilgisi
``config.json``'dan gelir (``make_llm_client``). Uç nokta erişilemiyorsa
``available()`` False döner ve sistem LLM'siz çalışmaya devam eder. Standart
kütüphane dışında bağımlılık yoktur.

Yoğun sunucu için hız önlemleri (hepsi ayarlardan değiştirilebilir):

* **Yanıt önbelleği** (``llm_onbellek``): aynı model + sistem + istem bir
  kez sorulur, yanıt diske (``~/.pcbai/llm_onbellek.sqlite``) yazılır.
  Aynı kart ya da aynı parça yeniden işlendiğinde LLM'e gidilmez. Süre
  ``llm_onbellek_gun`` ile sınırlıdır.
* **Devre kesici** (``llm_hata_esigi`` / ``llm_bekleme_sn``, varsayılan
  KAPALI): art arda
  belirli sayıda zaman aşımı ya da hata olursa LLM bir süre "yok" sayılır.
  Her istek yeniden 60–120 saniye beklemez; analiz deterministik yoldan
  hemen devam eder. Süre dolunca yeniden denenir.
* **Zaman aşımı** (``llm_timeout``) ve **yanıt uzunluğu sınırı**
  (``llm_max_tokens``): uzun cevap üretimi sunucuyu meşgul eder.
* **Sunucu "meşgul" derse** (HTTP 429/503) ``Retry-After`` kadar (en çok
  10 s) bir kez beklenip yeniden denenir.
* **Paralel istek** (``llm_paralel``): ``generate_many`` birden çok istemi
  aynı anda gönderir. Sunucu toplu işleme (vLLM, TGI) yapıyorsa toplam süre
  belirgin kısalır.
* **Erişilebilirlik sonucu** paylaşılır: her istemci için yeniden ``/models``
  sorgulanmaz.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from .. import config as config_mod

# İstekler HER ZAMAN doğrudan verilen adrese gider: ortamdaki
# HTTP_PROXY/HTTPS_PROXY yok sayılır. Böylece intranet LLM isteği yanlışlıkla
# kurumsal proxy'ye/dışarıya yönlenemez. Dışarıya başka hiçbir istek yoktur.
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))

_KILIT = threading.Lock()
# uç nokta → {"hata": art arda hata, "acik_kadar": devre açıkken bitiş zamanı}
_DEVRE: dict[str, dict] = {}
# (uç nokta, anahtar) → (erişilebilir mi, zaman)
_ERISIM: dict[tuple, tuple] = {}
_ERISIM_SURE = 120.0


def _urlopen(req, timeout: float):
    return _DIRECT.open(req, timeout=timeout)


# ------------------------------------------------------------ önbellek
class _Onbellek:
    """sqlite tabanlı yanıt önbelleği (iş parçacığı güvenli)."""

    def __init__(self, yol: str):
        self.yol = yol
        self._kilit = threading.Lock()
        os.makedirs(os.path.dirname(yol), exist_ok=True)
        with self._baglan() as db:
            db.execute("CREATE TABLE IF NOT EXISTS yanit (anahtar TEXT PRIMARY KEY, "
                       "metin TEXT, zaman REAL)")

    def _baglan(self):
        return sqlite3.connect(self.yol, timeout=10)

    def al(self, anahtar: str, en_eski: float) -> str | None:
        with self._kilit, self._baglan() as db:
            r = db.execute("SELECT metin, zaman FROM yanit WHERE anahtar = ?",
                           (anahtar,)).fetchone()
        if r and r[1] >= en_eski:
            return r[0]
        return None

    def koy(self, anahtar: str, metin: str) -> None:
        with self._kilit, self._baglan() as db:
            db.execute("INSERT OR REPLACE INTO yanit VALUES (?, ?, ?)",
                       (anahtar, metin, time.time()))

    def temizle(self) -> int:
        with self._kilit, self._baglan() as db:
            n = db.execute("SELECT COUNT(*) FROM yanit").fetchone()[0]
            db.execute("DELETE FROM yanit")
        return n

    def sayi(self) -> int:
        with self._kilit, self._baglan() as db:
            return db.execute("SELECT COUNT(*) FROM yanit").fetchone()[0]


_ONBELLEKLER: dict[str, _Onbellek] = {}


def onbellek_yolu() -> str:
    return os.environ.get("PCBAI_LLM_CACHE") or os.path.join(
        os.path.expanduser("~"), ".pcbai", "llm_onbellek.sqlite")


def onbellek(yol: str | None = None) -> _Onbellek | None:
    yol = yol or onbellek_yolu()
    with _KILIT:
        if yol not in _ONBELLEKLER:
            try:
                _ONBELLEKLER[yol] = _Onbellek(yol)
            except (OSError, sqlite3.Error):
                return None
        return _ONBELLEKLER[yol]


def onbellek_temizle() -> int:
    o = onbellek()
    return o.temizle() if o else 0


# ------------------------------------------------------------ istemci
class OpenAICompatClient:
    """OpenAI-uyumlu chat-completions istemcisi (kurum içi Kimi 2.6 / Qwen).

    ``base_url`` örn. ``http://intranet-llm:8000/v1``; istekler
    ``Authorization: Bearer <api_key>`` ile gider.
    """

    def __init__(self, base_url: str, api_key: str = "",
                 model: str = "kimi-2.6", timeout: float = 120.0,
                 max_tokens: int | None = None, cache: bool = False,
                 cache_days: float = 90.0, hata_esigi: int = 2,
                 bekleme_sn: float = 300.0, paralel: int = 1):
        self.base_url = (base_url or "").rstrip("/")
        self.api_key = api_key or ""
        self.model = model
        self.timeout = timeout
        self.max_tokens = max_tokens
        self.cache = cache
        self.cache_days = cache_days
        self.hata_esigi = max(0, int(hata_esigi or 0))   # 0 = devre kesici kapalı
        self.bekleme_sn = bekleme_sn
        self.paralel = max(1, int(paralel))
        self._available: bool | None = None
        self.istatistik = {"istek": 0, "onbellek": 0, "hata": 0, "devre_acik": 0}

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json"}
        if self.api_key:
            h["Authorization"] = f"Bearer {self.api_key}"
        return h

    # ---- devre kesici (MODEL başına: aynı sunucudaki iki model farklı
    # yoğunlukta olabilir — biri tıkanınca öbürü kullanılmaya devam eder)
    def _devre(self) -> dict:
        with _KILIT:
            return _DEVRE.setdefault((self.base_url, self.model),
                                     {"hata": 0, "acik_kadar": 0.0, "sure": None})

    def ortalama_sure(self) -> float | None:
        """Son başarılı yanıtların üstel ortalama süresi (s)."""
        return self._devre().get("sure")

    def devre_acik(self) -> bool:
        return time.time() < self._devre()["acik_kadar"]

    def _basari(self, sure: float | None = None) -> None:
        d = self._devre()
        with _KILIT:
            d["hata"] = 0
            d["acik_kadar"] = 0.0
            if sure is not None:
                d["sure"] = sure if d.get("sure") is None else 0.7 * d["sure"] + 0.3 * sure

    def _hata(self) -> None:
        d = self._devre()
        with _KILIT:
            d["hata"] += 1
            if self.hata_esigi and d["hata"] >= self.hata_esigi:
                d["acik_kadar"] = time.time() + self.bekleme_sn
                d["hata"] = 0
        self.istatistik["hata"] += 1

    def available(self) -> bool:
        if not self.base_url:
            return False
        if self.devre_acik():
            return False
        if self._available is not None:
            return self._available
        k = (self.base_url, self.api_key)
        with _KILIT:
            hit = _ERISIM.get(k)
        if hit and time.time() - hit[1] < _ERISIM_SURE:
            self._available = hit[0]
            return hit[0]
        try:
            req = urllib.request.Request(self.base_url + "/models",
                                         headers=self._headers())
            with _urlopen(req, timeout=5) as resp:
                ok = resp.status == 200
        except urllib.error.HTTPError as e:
            # uç nokta /models sunmuyor olabilir; 404/405 yine "erişilebilir" demek
            ok = e.code in (404, 405)
        except Exception:
            ok = False
        self._available = ok
        with _KILIT:
            _ERISIM[k] = (ok, time.time())
        return ok

    def list_models(self) -> list[str]:
        if not self.available():
            return []
        try:
            req = urllib.request.Request(self.base_url + "/models",
                                         headers=self._headers())
            with _urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read())
            return [m.get("id", "") for m in data.get("data", []) if m.get("id")]
        except Exception:
            return []

    def _anahtar(self, prompt, system, temperature, max_tokens) -> str:
        ham = json.dumps([self.base_url, self.model, system or "", prompt,
                          round(float(temperature), 3), max_tokens], ensure_ascii=False)
        return hashlib.sha256(ham.encode("utf-8")).hexdigest()

    def generate(self, prompt: str, system: str | None = None,
                 temperature: float = 0.2, max_tokens: int | None = None,
                 use_cache: bool | None = None) -> str | None:
        max_tokens = max_tokens if max_tokens is not None else self.max_tokens
        kullan = self.cache if use_cache is None else use_cache
        anahtar = self._anahtar(prompt, system, temperature, max_tokens) if kullan else None
        if anahtar:
            o = onbellek()
            hit = o.al(anahtar, time.time() - self.cache_days * 86400) if o else None
            if hit is not None:
                self.istatistik["onbellek"] += 1
                return hit
        if not self.available():
            if self.devre_acik():
                self.istatistik["devre_acik"] += 1
            return None
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        payload = {"model": self.model, "messages": messages,
                   "temperature": temperature, "stream": False}
        if max_tokens:
            payload["max_tokens"] = int(max_tokens)
        for deneme in range(2):
            self.istatistik["istek"] += 1
            t0 = time.time()
            try:
                req = urllib.request.Request(
                    self.base_url + "/chat/completions",
                    data=json.dumps(payload).encode(),
                    headers=self._headers(),
                )
                with _urlopen(req, timeout=self.timeout) as resp:
                    data = json.loads(resp.read())
                choices = data.get("choices") or []
                content = ((choices[0].get("message") or {}).get("content", "")
                           if choices else "")
                content = (content or "").strip() or None
                self._basari(time.time() - t0)
                if content and anahtar:
                    o = onbellek()
                    if o:
                        try:
                            o.koy(anahtar, content)
                        except sqlite3.Error:
                            pass
                return content
            except urllib.error.HTTPError as e:
                # sunucu meşgul: söylediği kadar (en çok 10 s) bekleyip bir kez dene
                if e.code in (429, 503) and deneme == 0:
                    try:
                        bekle = float(e.headers.get("Retry-After") or 2)
                    except (TypeError, ValueError):
                        bekle = 2.0
                    time.sleep(min(max(bekle, 0.5), 10.0))
                    continue
                self._hata()
                return None
            except Exception:
                self._hata()
                return None
        self._hata()
        return None

    def generate_image(self, prompt: str, png: bytes, system: str | None = None,
                       temperature: float = 0.0, max_tokens: int | None = 2000) -> str | None:
        """Görüntülü istek (VLM): OpenAI-uyumlu ``image_url`` (base64 data URL).

        Datasheet tablo kırpıntısını okutmak için. Önbellek burada tutulmaz:
        çağıran (``datasheet.vlm``) sonucu PDF özeti + tablo + model ile saklar."""
        import base64
        if not self.available():
            return None
        url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
        messages = [{"role": "system", "content": system}] if system else []
        messages.append({"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": url}}]})
        payload = {"model": self.model, "messages": messages, "temperature": temperature,
                   "stream": False}
        if max_tokens:
            payload["max_tokens"] = int(max_tokens)
        for deneme in range(2):
            self.istatistik["istek"] += 1
            t0 = time.time()
            try:
                req = urllib.request.Request(self.base_url + "/chat/completions",
                                             data=json.dumps(payload).encode(),
                                             headers=self._headers())
                with _urlopen(req, timeout=self.timeout) as resp:
                    data = json.loads(resp.read())
                choices = data.get("choices") or []
                content = ((choices[0].get("message") or {}).get("content", "")
                           if choices else "")
                self._basari(time.time() - t0)
                return (content or "").strip() or None
            except urllib.error.HTTPError as e:
                if e.code in (429, 503) and deneme == 0:
                    try:
                        bekle = float(e.headers.get("Retry-After") or 2)
                    except (TypeError, ValueError):
                        bekle = 2.0
                    time.sleep(min(max(bekle, 0.5), 10.0))
                    continue
                self._hata()
                return None
            except Exception:  # noqa: BLE001
                self._hata()
                return None
        self._hata()
        return None

    def generate_many(self, istekler: list[dict], paralel: int | None = None) -> list:
        """Birden çok istemi paralel gönderir. ``istekler`` öğeleri
        ``generate`` argümanlarıdır ({"prompt", "system", …}); sıra korunur."""
        n = max(1, int(paralel or self.paralel))
        if n == 1 or len(istekler) <= 1:
            return [self.generate(**k) for k in istekler]
        with ThreadPoolExecutor(max_workers=n) as ex:
            return list(ex.map(lambda k: self.generate(**k), istekler))


# ------------------------------------------------------------ model havuzu
class ModelHavuzu:
    """Aynı (ya da farklı) sunucudaki birden çok modeli TEK istemci gibi
    kullanır (ör. Qwen + DeepSeek). İstemci arayüzü aynıdır: ``available``,
    ``generate``, ``generate_many``, ``list_models``, ``istatistik``.

    * **Toplu işlerde** (``generate_many``) istekler ortak bir kuyruğa
      konur. Her modelin kendi işçileri vardır (model başına
      ``llm_paralel``) ve boşaldıkça kuyruktan iş alır: hızlı model daha
      çok iş bitirir. Bir modelde başarısız olan istek öbür modele geçer.
      Devre kesicisi açılan modelin işçileri durur, iş öbürüne kalır.
    * **Tek istekte** (``generate``) son yanıt sürelerine göre o an daha
      hızlı olan model önce denenir. ``yedek_bekleme_sn`` içinde yanıt
      gelmezse aynı istek öbür modele de gönderilir; önce gelen iyi yanıt
      kullanılır. İlk model hata verirse öbürüne beklemeden geçilir.
    * **Tur:** iki model de yanıt veremezse ``tur_sayisi`` kadar tur
      tekrarlanır (A → B → A → B …). Turlar arasında kısa bekleme
      (``tur_arasi_sn``) vardır. Devre kesicisi açılan model sonraki turda
      denenmez. Hiçbir model kalmazsa ya da turlar biterse istek boş döner,
      böylece sonsuz deneme olmaz.
    * Önbellek ve devre kesici model başınadır. Önbellekte herhangi bir
      modelin yanıtı varsa sunucuya gidilmez.
    """

    def __init__(self, istemciler: list, yedek_bekleme_sn: float = 20.0,
                 tur_sayisi: int = 2, tur_arasi_sn: float = 2.0):
        self.istemciler = [c for c in istemciler if c is not None]
        self.yedek_bekleme_sn = max(0.0, float(yedek_bekleme_sn))
        self.tur_sayisi = max(1, int(tur_sayisi))
        self.tur_arasi_sn = max(0.0, float(tur_arasi_sn))
        self.model = " + ".join(c.model for c in self.istemciler)
        self.base_url = self.istemciler[0].base_url if self.istemciler else ""
        self.paralel = sum(c.paralel for c in self.istemciler) or 1
        self._ortak_istat = {"yedege_gecis": 0, "es_zamanli_yedek": 0, "tekrar_tur": 0}
        self._aktif = {id(c): 0 for c in self.istemciler}     # o an süren istek
        self._akt_kilit = threading.Lock()

    @property
    def istatistik(self) -> dict:
        top = {"istek": 0, "onbellek": 0, "hata": 0, "devre_acik": 0}
        modeller = {}
        for c in self.istemciler:
            for k in top:
                top[k] += c.istatistik.get(k, 0)
            modeller[c.model] = {**c.istatistik, "ortalama_sn": (
                round(c.ortalama_sure(), 2) if c.ortalama_sure() is not None else None),
                "devre_acik_simdi": c.devre_acik()}
        return {**top, **self._ortak_istat, "modeller": modeller}

    def available(self) -> bool:
        return any(c.available() for c in self.istemciler)

    def list_models(self) -> list[str]:
        for c in self.istemciler:
            m = c.list_models()
            if m:
                return m
        return []

    def _sirali(self) -> list:
        """Kullanılabilir modeller: önce o an daha az meşgul olan (süren
        istek / paralel kapasite), eşitlikte son yanıtları hızlı olan."""
        hazir = [c for c in self.istemciler if c.available()]
        with self._akt_kilit:
            yuk = {id(c): self._aktif[id(c)] / max(1, c.paralel) for c in hazir}
        return sorted(hazir, key=lambda c: (round(yuk[id(c)], 3),
                                            c.ortalama_sure() is None,
                                            c.ortalama_sure() or 0.0,
                                            self.istemciler.index(c)))

    def _cagir(self, c, kw):
        with self._akt_kilit:
            self._aktif[id(c)] += 1
        try:
            return c.generate(**kw)
        finally:
            with self._akt_kilit:
                self._aktif[id(c)] -= 1

    def generate(self, prompt: str, system: str | None = None,
                 temperature: float = 0.2, max_tokens: int | None = None,
                 use_cache: bool | None = None) -> str | None:
        kw = {"prompt": prompt, "system": system, "temperature": temperature,
              "max_tokens": max_tokens, "use_cache": use_cache}
        # önbellekte herhangi bir modelin yanıtı var mı?
        for c in self.istemciler:
            if (c.cache if use_cache is None else use_cache):
                o = onbellek()
                mt = max_tokens if max_tokens is not None else c.max_tokens
                hit = o.al(c._anahtar(prompt, system, temperature, mt),
                           time.time() - c.cache_days * 86400) if o else None
                if hit is not None:
                    c.istatistik["onbellek"] += 1
                    return hit
        for tur in range(self.tur_sayisi):
            if tur:
                if not any(c.available() for c in self.istemciler):
                    return None              # tüm modellerin devre kesicisi açık
                time.sleep(self.tur_arasi_sn)
                self._ortak_istat["tekrar_tur"] += 1
            cevap = self._bir_tur(kw)
            if cevap:
                return cevap
        return None

    def _bir_tur(self, kw: dict) -> str | None:
        """Bir tur: önce seçilen model, olmazsa (ya da geç kalırsa) öbürü."""
        sira = self._sirali()
        if not sira:
            return None
        if len(sira) == 1:
            return self._cagir(sira[0], kw)
        ilk, ikinci = sira[0], sira[1]
        from concurrent.futures import FIRST_COMPLETED, wait
        ex = ThreadPoolExecutor(max_workers=2)
        try:
            gorevler = {ex.submit(self._cagir, ilk, kw): ilk}
            bitti, _ = wait(gorevler, timeout=self.yedek_bekleme_sn or None,
                            return_when=FIRST_COMPLETED)
            if bitti:
                f = next(iter(bitti))
                if f.result():
                    return f.result()
                self._ortak_istat["yedege_gecis"] += 1       # ilk model hata verdi
                return self._cagir(ikinci, kw)
            # ilk model geç kaldı: aynı istek öbür modele de gider, önce gelen kazanır
            self._ortak_istat["es_zamanli_yedek"] += 1
            gorevler[ex.submit(self._cagir, ikinci, kw)] = ikinci
            kalan = set(gorevler)
            while kalan:
                bitti, kalan = wait(kalan, return_when=FIRST_COMPLETED)
                for f in bitti:
                    if f.result():
                        return f.result()
            return None
        finally:
            ex.shutdown(wait=False)

    def generate_many(self, istekler: list[dict], paralel: int | None = None) -> list:
        """İş çalma kuyruğu: her model kendi işçileriyle boşaldıkça iş alır."""
        import queue
        sonuc: list = [None] * len(istekler)
        if not istekler:
            return sonuc
        kuyruk: "queue.Queue" = queue.Queue()
        for i in range(len(istekler)):
            kuyruk.put((i, frozenset(), 0, 0.0))
        kilit = threading.Lock()
        bekleyen = {"n": len(istekler)}
        hazir = [c for c in self.istemciler if c.available()]
        if not hazir:
            return sonuc

        def isci(c):
            while True:
                with kilit:
                    if bekleyen["n"] <= 0:
                        return
                try:
                    i, denenen, tur, zaman = kuyruk.get(timeout=0.2)
                except queue.Empty:
                    continue
                if zaman > time.time():
                    # yeni tur için bekleme süresi dolmadı
                    kuyruk.put((i, denenen, tur, zaman))
                    time.sleep(0.05)
                    continue
                if c.model in denenen:
                    # bu model zaten denedi: başka modele bırak (yoksa vazgeç)
                    baska = [x for x in hazir if x.model not in denenen and not x.devre_acik()]
                    if baska:
                        kuyruk.put((i, denenen, tur, zaman))
                        time.sleep(0.05)
                        continue
                    with kilit:
                        bekleyen["n"] -= 1
                    continue
                if c.devre_acik():
                    kuyruk.put((i, denenen, tur, zaman))
                    return                       # bu model şimdilik devre dışı
                cevap = self._cagir(c, istekler[i])
                if cevap:
                    sonuc[i] = cevap
                    with kilit:
                        bekleyen["n"] -= 1
                    continue
                yeni = denenen | {c.model}
                if any(x.model not in yeni and not x.devre_acik() for x in hazir):
                    self._ortak_istat["yedege_gecis"] += 1
                    kuyruk.put((i, yeni, tur, 0.0))   # öbür model denesin
                elif tur + 1 < self.tur_sayisi and any(not x.devre_acik() for x in hazir):
                    # bu turda hepsi denedi: kısa beklemeden sonra yeni tur
                    self._ortak_istat["tekrar_tur"] += 1
                    kuyruk.put((i, frozenset(), tur + 1, time.time() + self.tur_arasi_sn))
                else:
                    with kilit:
                        bekleyen["n"] -= 1

        isciler = []
        for c in hazir:
            n = max(1, int(paralel or c.paralel))
            for _ in range(n):
                t = threading.Thread(target=isci, args=(c,), daemon=True)
                t.start()
                isciler.append(t)
        for t in isciler:
            t.join()
        return sonuc


def make_llm_client(model: str | None = None, hizli: bool = False):
    """Ayarlardaki kurum içi API uç noktasına bağlı istemciyi kurar.

    ``model`` verilirse ayarlardaki model adını ezer. ``hizli`` True ise
    hafif işler (blok açıklaması, arıza anlatımı) için ayarlardaki **hızlı
    model** (``api_model_hizli``, varsa ayrı ``api_base_url_hizli``)
    kullanılır; tanımlı değilse ana model. Adres girilmemişse istemci yine
    döner ama ``available()`` False olur → sistem LLM'siz çalışır.
    """
    cfg = config_mod.load()
    base = cfg.get("api_base_url", "")
    ad = model or cfg.get("api_model", "kimi-2.6")
    tek = bool(model)
    if hizli and not model and cfg.get("api_model_hizli"):
        ad = cfg["api_model_hizli"]
        base = cfg.get("api_base_url_hizli") or base
        tek = True
    ikinci = (cfg.get("api_model_ikinci") or "").strip()
    if not tek and ikinci and ikinci != ad:
        # iki model havuzu: aynı sunucu ve anahtar (ayrı adres verilebilir)
        return ModelHavuzu(
            [_istemci(cfg, base, ad),
             _istemci(cfg, cfg.get("api_base_url_ikinci") or base, ikinci)],
            yedek_bekleme_sn=float(cfg.get("llm_yedek_bekleme_sn", 20) or 0),
            tur_sayisi=int(cfg.get("llm_tur_sayisi", 2) or 1))
    return _istemci(cfg, base, ad)


def _istemci(cfg: dict, base: str, ad: str) -> OpenAICompatClient:
    return OpenAICompatClient(
        base_url=base,
        api_key=cfg.get("api_key", ""),
        model=ad,
        timeout=float(cfg.get("llm_timeout", 120) or 120),
        max_tokens=int(cfg.get("llm_max_tokens", 0) or 0) or None,
        cache=bool(cfg.get("llm_onbellek", True)),
        cache_days=float(cfg.get("llm_onbellek_gun", 90) or 90),
        hata_esigi=int(cfg.get("llm_hata_esigi", 0) or 0),
        bekleme_sn=float(cfg.get("llm_bekleme_sn", 300) or 300),
        paralel=int(cfg.get("llm_paralel", 1) or 1),
    )
