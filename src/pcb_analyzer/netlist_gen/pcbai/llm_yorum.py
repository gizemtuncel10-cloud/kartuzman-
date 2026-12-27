"""Deterministik analizin üzerine LLM: yorum, serbest soru ve tasarım
değerlendirmesi — hepsi uydurma denetimli.

Temel her zaman deterministik analizdir (netlist, güç ağacı, roller, veri
sayfası kuralları). LLM yalnız şunları EKLER:

* **Sohbet yorumu** (``yorumla``): deterministik cevabın altına mühendis
  yorumu — ne anlama gelir, tasarım açısından doğru mu, nelere dikkat
  edilmeli, ne ölçülmeli. Deterministik cevap her zaman kalır.
* **Serbest cevap** (``serbest``): hiçbir deterministik motorun tanımadığı
  soruya, sorudaki parça ve netlerin kart verisiyle cevap.
* **Tasarım değerlendirmesi** (``tasarim_degerlendir``): her entegrenin
  pinleri karttaki gerçek bağlantılarıyla ve veri sayfası metniyle LLM'e
  verilir; LLM kuralların okuyamadığı uyumsuzlukları bulur.

Uydurma denetimi (``fault_anlatim.uydurma_denetimi``):

* kart hakkındaki her sayı, parça ve net verilen veride geçmeli;
* tasarım bulgusunun veri sayfası alıntısı o pinin metninde AYNEN bulunmalı;
* pin kartta olmalı; deterministik denetimin zaten bulduğu tekrar sayılmaz.

Denetimden geçmeyen LLM çıktısı atılır ve nedeni kaydedilir. LLM
erişilemezse ya da kapalıysa her şey deterministik cevaplarla çalışır.
"""
from __future__ import annotations

import json
import re

from .classify import is_ic
from .fault_anlatim import uydurma_denetimi
from .model import Board

_AZAMI_BAGLAM = 14000         # LLM'e giden kart verisi (karakter) — yoğun sunucu

SISTEM_YORUM = (
    "Sen deneyimli bir elektronik tasarım ve test mühendisisin. Sana bir kart "
    "hakkında kullanıcının sorusu, deterministik analiz motorunun cevabı ve "
    "ilgili kart verisi (parçalar, pinler, netler, veri sayfası pin metinleri, "
    "tasarım doğrulama bulguları) verilecek.\n"
    "Görevin: deterministik cevabı TEKRAR ETMEDEN mühendis yorumu eklemek — bu "
    "ne anlama gelir, tasarım açısından doğru ya da riskli mi, veri sayfası "
    "metnine göre nelere dikkat edilmeli, testte ne ölçülmeli.\n"
    "KESİN KURALLAR:\n"
    "- Kart hakkındaki her iddia verilen veriye dayanmalı.\n"
    "- Verilen veride OLMAYAN parça, net, pin adı ya da SAYI yazma; genel "
    "elektronik bilgisini sayı vermeden kullanabilirsin.\n"
    "- Emin olmadığın şeyi 'olası' diye yaz.\n"
    "- Türkçe, teknik, en fazla 2 kısa paragraf; madde işareti kullanma."
)

SISTEM_SERBEST = (
    "Sen deneyimli bir elektronik tasarım mühendisisin. Kullanıcının bir kart "
    "hakkındaki sorusunu YALNIZ verilen kart verisine dayanarak yanıtla. Veride "
    "cevap yoksa 'Kart verisinde bu bilgi yok' de ve verinin neyi gösterdiğini "
    "kısaca söyle.\n"
    "KESİN KURALLAR: verilen veride olmayan parça, net, pin adı ya da sayı "
    "yazma; genel bilgiyi sayı vermeden kullanabilirsin. Türkçe, kısa ve teknik."
)

SISTEM_TASARIM = (
    "Sen şematik tasarım gözden geçirme (design review) mühendisisin. Sana bir "
    "entegrenin pinleri, her pinin karttaki GERÇEK bağlantısı (net ve o netteki "
    "elemanlar) ve VERİ SAYFASI pin metinleri verilecek.\n"
    "Her pini veri sayfası metniyle karşılaştır. YALNIZ veri sayfası metnine "
    "açıkça aykırı olan ya da metindeki koşulu sağlamayan bağlantıları raporla "
    "(eksik eleman, yanlış uca bağlantı, boş bırakılmaması gereken pin, yanlış "
    "seviye, değer aralığı dışı). 'deterministik' alanında zaten 'uyumsuz' "
    "yazan durumları TEKRAR ETME.\n"
    "Çıktı YALNIZ JSON olsun:\n"
    '{"bulgular": [{"pin": "<pin numarası>", "durum": "uyumsuz" | "riskli", '
    '"gerekce": "<kısa Türkçe gerekçe>", "alinti": "<o pinin veri sayfası '
    'metninden AYNEN kopyalanmış cümle parçası>"}]}\n'
    "Bulgu yoksa {\"bulgular\": []} yaz. Verilmeyen parça, net ya da sayı uydurma."
)


# ------------------------------------------------------------ yardımcılar
def _llm_hazir(llm) -> bool:
    try:
        return llm is not None and llm.available()
    except Exception:  # noqa: BLE001
        return False


def _kisa(metin, n=300) -> str:
    t = " ".join(str(metin or "").split())
    return t if len(t) <= n else t[:n - 1] + "…"


def _parca_satiri(board: Board, ref: str, tum_pinler: bool = True) -> list[str]:
    c = board.components.get(ref)
    if c is None:
        return []
    s = [f"PARÇA {ref}: tip {c.type or '?'}, değer {c.value or '-'}, "
         f"parça no {c.manufacturer_pn or c.part_number or '-'}"
         + (", DİZİLMİYOR" if not c.populated else "")]
    if c.role:
        s.append(f"  rol: {c.role}")
    if c.function:
        s.append(f"  işlev (IC veritabanı): {_kisa(c.function, 400)}")
    if is_ic(c):
        pins = sorted(c.pins, key=lambda p: (len(str(p.pin)), str(p.pin)))
        if not tum_pinler and len(pins) > 40:
            pins = pins[:40]
        for p in pins:
            t = f"  pin {p.pin} {p.name or ''} → {p.net or 'boşta'}"
            if p.connection:
                t += f" | veri sayfası bağlantı: {_kisa(p.connection, 220)}"
            s.append(t)
    else:
        s.append("  netler: " + ", ".join(c.connected_nets()))
    for blok in board.circuits:
        for a in (blok.details or {}).get("alt_bloklar") or []:
            if a.get("refdes") == ref:
                for b in a.get("sinyal_baglantilari") or []:
                    s.append(f"  bağlı entegre {b['ic']}: {', '.join(b['netler'])}")
    return s


def _net_satiri(board: Board, net: str) -> list[str]:
    n = board.net(net)
    if n is None:
        return []
    pt = board.analysis.get("power_tree") or {}
    ray = next((r for r in pt.get("rails", []) if r["net"] == net), None)
    bas = f"NET {net}: {n.node_count} uç, sınıf {n.net_class or '?'}"
    if ray:
        bas += (f", rail {ray.get('voltage')} V" if ray.get("voltage") is not None else ", rail")
        if ray.get("produced_by"):
            bas += f", üreten {', '.join(ray['produced_by'])}"
    s = [bas]
    if n.node_count > 30:
        s.append("  (kalabalık net — uçlar listelenmedi)")
        return s
    for r, pn in n.connections:
        c = board.components.get(r)
        if c is None:
            continue
        p = next((x for x in c.pins if str(x.pin) == str(pn)), None)
        t = f"  {r}.{p.name if p is not None and p.name else pn}"
        if not is_ic(c):
            t += f" ({c.type} {c.value or ''})" + (f" rol: {c.role}" if c.role else "")
        s.append(t)
    return s


def _tasarim_satirlari(board: Board, refs: set[str], nets: set[str]) -> list[str]:
    td = board.analysis.get("tasarim_dogrulama") or {}
    s = []
    for f in td.get("bulgular", []):
        if not refs and not nets or set(f.get("parcalar") or []) & refs or \
                set(f.get("netler") or []) & nets:
            s.append(f"TASARIM BULGUSU [{f['seviye']}] {f['kural']}: {_kisa(f['mesaj'], 300)}")
    for f in (board.analysis.get("tasarim_llm") or {}).get("bulgular", []):
        if not refs or f["refdes"] in refs:
            s.append(f"LLM TASARIM DEĞERLENDİRMESİ {f['refdes']}.{f.get('ad') or f['pin']}: "
                     f"{_kisa(f['gerekce'], 250)}")
    return s


def kart_baglami(board: Board, soru: str, ek_metin: str = "") -> str:
    """Soruyla ilgili kart verisi (metin). Sorudaki ve deterministik
    cevaptaki parça/netler; hiçbiri yoksa kart özeti."""
    from .sema_soru import SemaSoru
    ss = SemaSoru(board)
    refs = ss.refdesler(soru)
    nets = ss.netler(soru)
    for r in re.findall(r"\b[A-Z]{1,4}\d{1,5}[A-Z]?\b", ek_metin or ""):
        if r in board.components and r not in refs and len(refs) < 12:
            refs.append(r)
    s: list[str] = []
    for r in refs[:12]:
        s += _parca_satiri(board, r, tum_pinler=len(refs) <= 2)
    for n in nets[:8]:
        s += _net_satiri(board, n)
    if not refs and not nets:
        for blok in board.circuits:
            d = blok.details or {}
            if d.get("islev_ozeti"):
                s.append(f"BLOK {blok.name}: işlevler {', '.join(d.get('islevler') or [])}")
                s += [f"  {t}" for t in d["islev_ozeti"]]
        pt = board.analysis.get("power_tree") or {}
        for r in pt.get("rails", []):
            s.append(f"RAY {r['net']} {r.get('voltage')} V, üreten "
                     f"{', '.join(r.get('produced_by') or []) or '-'}")
    s += _tasarim_satirlari(board, set(refs), set(nets))
    metin = "\n".join(s)
    return metin if len(metin) <= _AZAMI_BAGLAM else metin[:_AZAMI_BAGLAM] + "\n…(kısaltıldı)"


# ------------------------------------------------------------ sohbet
def yorumla(board: Board, soru: str, det_cevap: str, llm, ek_baglam: str = "") -> dict:
    """Deterministik cevaba LLM yorumu. ``{"metin", "llm", "red"}``;
    ``metin`` yalnız yorumdur (deterministik cevap ayrıca gösterilir).
    ``ek_baglam``: vektör veritabanından (pcbai.rag) gelen ilgili kaynaklar
    (veri sayfası, gereksinim, kart parçaları) — kart verisine eklenir."""
    if not _llm_hazir(llm):
        return {"metin": None, "llm": False, "red": ["LLM erişilemiyor"]}
    baglam = kart_baglami(board, soru, det_cevap)
    if ek_baglam:
        baglam += "\n\nİLGİLİ KAYNAKLAR (dizin):\n" + _atifsiz(ek_baglam)
    istem = (f"SORU: {soru}\n\nDETERMİNİSTİK CEVAP:\n{det_cevap}\n\n"
             f"KART VERİSİ:\n{baglam}")
    try:
        cevap = (llm.generate(istem, system=SISTEM_YORUM, temperature=0.2) or "").strip()
    except Exception as e:  # noqa: BLE001
        return {"metin": None, "llm": False, "red": [f"LLM hatası: {e}"]}
    if not cevap:
        return {"metin": None, "llm": False, "red": ["LLM boş cevap verdi"]}
    sorun = uydurma_denetimi(cevap, soru + "\n" + det_cevap + "\n" + baglam, board)
    if sorun:
        return {"metin": None, "llm": False, "red": sorun}
    return {"metin": cevap, "llm": True, "red": []}


def _atifsiz(metin: str) -> str:
    """RAG kaynak numaralarını ([K3]) kaldırır: yorum metni atıf biçimi taşımaz."""
    return re.sub(r"^\[K\d+\] ", "", metin, flags=re.M)


def serbest(board: Board, soru: str, llm, ek_baglam: str = "") -> dict:
    """Deterministik motorların tanımadığı soruya kart verisiyle LLM cevabı."""
    if not _llm_hazir(llm):
        return {"metin": None, "llm": False, "red": ["LLM erişilemiyor"]}
    baglam = kart_baglami(board, soru)
    if ek_baglam:
        baglam += "\n\nİLGİLİ KAYNAKLAR (dizin):\n" + _atifsiz(ek_baglam)
    try:
        cevap = (llm.generate(f"SORU: {soru}\n\nKART VERİSİ:\n{baglam}",
                              system=SISTEM_SERBEST, temperature=0.1) or "").strip()
    except Exception as e:  # noqa: BLE001
        return {"metin": None, "llm": False, "red": [f"LLM hatası: {e}"]}
    if not cevap:
        return {"metin": None, "llm": False, "red": ["LLM boş cevap verdi"]}
    sorun = uydurma_denetimi(cevap, soru + "\n" + baglam, board)
    if sorun:
        return {"metin": None, "llm": False, "red": sorun}
    return {"metin": cevap, "llm": True, "red": []}


# ------------------------------------------------------------ tasarım
def _ic_paketi(board: Board, comp, det: list[dict]) -> dict:
    ground = {n for n, x in board.nets.items() if x.net_class == "ground"}
    pinler = []
    for p in sorted(comp.pins, key=lambda p: (len(str(p.pin)), str(p.pin))):
        metin = [x for x in (p.connection, p.function, p.electrical) if x]
        e: dict = {"pin": str(p.pin), "ad": p.name, "tip": p.pintype, "net": p.net or "boşta"}
        if metin:
            e["veri_sayfasi"] = " | ".join(_kisa(x, 400) for x in metin)
        n = board.net(p.net) if p.net else None
        if p.net in ground:
            e["bagli"] = "toprak"
        elif n is not None:
            uc = []
            kalabalik = n.node_count > 12
            for r, pn in n.connections:
                c = board.components.get(r)
                if c is None or (r == comp.refdes and str(pn) == str(p.pin)):
                    continue
                if is_ic(c):
                    if kalabalik:
                        continue
                    q = next((x for x in c.pins if str(x.pin) == str(pn)), None)
                    uc.append(f"{r}.{q.name if q is not None and q.name else pn}")
                else:
                    diger = [x for x in c.connected_nets() if x != p.net]
                    if kalabalik and not (c.type == "Capacitor" and set(diger) & ground):
                        continue
                    uc.append(f"{r} {c.type} {c.value or ''} → {', '.join(diger) or '-'}")
            e["bagli"] = uc if uc else "başka uç yok"
            if kalabalik:
                e["not"] = f"{n.node_count} uçlu rail; yalnız toprağa kondansatörler listelendi"
        d = [f"{x['kural']}: {x['sonuc']} (beklenen {x['beklenen']}, bulunan {x['bulunan']})"
             for x in det if x["pin"] == str(p.pin)]
        if d:
            e["deterministik"] = d
        pinler.append(e)
    return {"entegre": comp.refdes, "parca": comp.manufacturer_pn or comp.part_number,
            "islev": _kisa(comp.function, 300) if comp.function else None, "pinler": pinler}


def _json_coz(metin: str) -> dict | None:
    m = re.search(r"\{.*\}", metin or "", re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except ValueError:
        return None


def _norm_metin(t: str) -> str:
    return re.sub(r"\s+", " ", str(t or "")).strip().lower().strip(".\"'“”")


def tasarim_degerlendir(board: Board, llm) -> dict | None:
    """Kaydı olan her entegre için LLM tasarım değerlendirmesi →
    ``board.analysis['tasarim_llm']``. LLM yoksa None (bölüm yazılmaz)."""
    if not _llm_hazir(llm):
        return None
    td = board.analysis.get("tasarim_dogrulama") or {}
    kayitsiz = set((td.get("ozet") or {}).get("kayitsiz_entegre") or [])
    det_hepsi = td.get("pin_denetimi") or []
    hedefler = []
    for ref in sorted(board.components):
        c = board.components[ref]
        if not is_ic(c) or not c.populated or ref in kayitsiz:
            continue
        if not any(p.connection or p.function for p in c.pins):
            continue
        paket = _ic_paketi(board, c, [x for x in det_hepsi if x["refdes"] == ref])
        hedefler.append((c, paket))
    if not hedefler:
        return None
    istekler = [{"prompt": "ENTEGRE VE BAĞLANTILARI (JSON):\n"
                           + json.dumps(p, ensure_ascii=False, indent=1),
                 "system": SISTEM_TASARIM, "temperature": 0.0}
                for _c, p in hedefler]
    try:
        if hasattr(llm, "generate_many"):
            cevaplar = llm.generate_many(istekler)
        else:
            cevaplar = [llm.generate(**k) for k in istekler]
    except Exception:  # noqa: BLE001 — LLM hatası analizi düşürmez
        return None
    kabul, red = [], []
    for (comp, paket), cevap in zip(hedefler, cevaplar):
        veri = _json_coz(cevap or "")
        if veri is None:
            if cevap:
                red.append({"refdes": comp.refdes, "sebep": "JSON okunamadı"})
            continue
        kaynak = json.dumps(paket, ensure_ascii=False)
        det_uyumsuz = {x["pin"] for x in det_hepsi
                       if x["refdes"] == comp.refdes and x["sonuc"] == "uyumsuz"}
        for b in veri.get("bulgular") or []:
            if not isinstance(b, dict):
                continue
            pin_no = str(b.get("pin") or "").strip()
            p = next((x for x in comp.pins if str(x.pin) == pin_no or
                      (x.name and x.name.upper() == pin_no.upper())), None)
            if p is None:
                red.append({"refdes": comp.refdes, "pin": pin_no, "sebep": "pin kartta yok"})
                continue
            pin_metni = _norm_metin(" ".join(x for x in (p.connection, p.function,
                                                          p.electrical) if x))
            alinti = _norm_metin(b.get("alinti"))
            if len(alinti) < 12 or alinti not in pin_metni:
                red.append({"refdes": comp.refdes, "pin": p.pin,
                            "sebep": "veri sayfası alıntısı pin metninde yok"})
                continue
            if str(p.pin) in det_uyumsuz:
                continue                       # deterministik zaten buldu
            gerekce = str(b.get("gerekce") or "").strip()
            sorun = uydurma_denetimi(gerekce, kaynak, board)
            if sorun or not gerekce:
                red.append({"refdes": comp.refdes, "pin": p.pin,
                            "sebep": "uydurma denetimi: " + ", ".join(sorun[:4]) if sorun
                            else "gerekçe boş"})
                continue
            kabul.append({"refdes": comp.refdes, "pin": str(p.pin), "ad": p.name,
                          "net": p.net, "durum": "riskli" if b.get("durum") == "riskli"
                          else "uyumsuz", "gerekce": gerekce, "alinti": b.get("alinti")})
    sonuc = {
        "model": getattr(llm, "model", None),
        "degerlendirilen_entegre": len(hedefler),
        "bulgular": kabul,
        "reddedilen": red,
        "not": ("LLM değerlendirmesi: veri sayfası alıntısı pin metninde doğrulandı, kart "
                "hakkındaki adlar ve sayılar denetlendi; yine de mühendis onayı gerekir. "
                "Deterministik doğrulamaya (tasarim_dogrulama) eklenir, onu değiştirmez."),
    }
    board.analysis["tasarim_llm"] = sonuc
    return sonuc
