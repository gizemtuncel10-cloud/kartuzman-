"""Debug JSON (``debug_<isim>.json``) — kartın arıza ve onarım kılavuzu.

Üç JSON'un üçüncüsü:

1. ``netlist_<isim>.json``: ham netlist + BOM.
2. ``board_<isim>.json``: şematiğin öğrenildiği ve doğrulandığı JSON (bloklar,
   güç ağacı, roller, pin bağlantıları, veri sayfasına göre tasarım doğrulama).
3. ``debug_<isim>.json`` (bu modül): kart **board JSON'undan** yeniden
   kurulur ve her malzeme için arıza senaryoları çıkarılır:

   * **ne olur** — parça dizilmezse, açık/kısa devre olursa, değeri
     değişirse, transistör uçları kısa/açık olursa, entegre ya da pini
     arızalanırsa (``fault.py``: yerel DC çözüm, güç ağacı yayılımı, pin
     rolü kuralları, veri sayfası eşikleri);
   * **neresi etkilenir** — etkilenen rail’ler, sinyaller, entegreler ve
     devre blokları;
   * **nasıl bulunur** — ölçüm noktaları ve test yolları;
   * **nasıl çözülür** — deterministik onarım adımları (parça türü ve arıza
     moduna göre, parçanın değeri ve netleriyle);
   * **LLM debug anlatımı** (opsiyonel) — parça başına bir istek; LLM
     deterministik bulguları bir onarım teknisyeni gözüyle anlatır: belirti,
     arıza ayırma sırası, onarım. Uydurma denetimi geçmeyen anlatım atılır.

Debug JSON board JSON'un mührünü (``kaynak.board_muhur``) taşır: board JSON
değişirse debug JSON'un bayatladığı anlaşılır.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from . import fault as fault_mod
from .classify import is_ic
from .fault_anlatim import uydurma_denetimi
from .jsonbuild import board_from_json

SURUM = 1

_ONEMLI = {"kritik", "yüksek"}

SISTEM_DEBUG = (
    "Sen deneyimli bir elektronik kart onarım (debug) mühendisisin. Sana bir "
    "parçanın arıza senaryoları için DETERMİNİSTİK analiz bulguları JSON olarak "
    "verilecek: ne olur, etkilenen netler/parçalar, test yolları ve deterministik "
    "onarım adımları.\n"
    "Her senaryo için bir teknisyenin kullanacağı kısa bir debug anlatımı yaz: "
    "kartta hangi belirti görülür, arıza hangi sırayla ayırt edilir (önce ne "
    "ölçülür, beklenen ne, sapma neyi gösterir), nasıl onarılır.\n"
    "Çıktı YALNIZ JSON olsun:\n"
    '{"senaryolar": [{"anahtar": "<verilen anahtar>", "belirti": "...", '
    '"ayirma": "...", "onarim": "..."}]}\n'
    "KESİN KURALLAR: verilen bulgularda OLMAYAN parça, net, pin ya da sayı yazma; "
    "genel bilgiyi sayı vermeden kullanabilirsin. Türkçe, kısa ve uygulanabilir yaz."
)


# ------------------------------------------------------------ onarım kuralları
def _deger_metni(comp) -> str:
    return f" ({comp.value})" if comp.value else ""


def _ac(nets):
    return " ile ".join(nets[:2]) if nets else "uçları"


def _net_siniflari(board) -> tuple[set[str], set[str]]:
    """(toprak, besleme) net kümeleri; her senaryoda bütün netleri taramamak için."""
    onb = getattr(board, "_net_sinif_onb", None)
    if onb is None or onb[0] != len(board.nets):
        g = {n for n, x in board.nets.items() if x.net_class == "ground"}
        p = {n for n, x in board.nets.items() if x.net_class == "power"}
        onb = (len(board.nets), g, p)
        try:
            board._net_sinif_onb = onb
        except AttributeError:
            pass
    return onb[1], onb[2]


def cozum_adimlari(board, comp, mod: str, deger=None) -> list[str]:
    """Parça türü ve arıza moduna göre deterministik onarım adımları."""
    ref, val = comp.refdes, _deger_metni(comp)
    nets = comp.connected_nets()
    ground, power = _net_siniflari(board)
    tur = comp.type or ""
    s: list[str] = []
    if mod == "acik":
        if is_ic(comp):
            bes = sorted({p.net for p in comp.pins if p.net in power})
            s.append(f"{ref} besleme pinlerindeki gerilimi ölç"
                     + (f" ({', '.join(bes)})" if bes else "") + " ve toprak bağlantısını doğrula")
            s.append(f"{ref} pin lehimlerini büyüteçle kontrol et (soğuk lehim, kalkık bacak)")
            s.append(f"Besleme ve lehim sağlamsa {ref} entegresini değiştir")
        elif tur == "Crystal":
            s.append(f"{ref} uçlarında salınımı osiloskopla ölç (prob kapasitesi salınımı etkileyebilir)")
            s.append(f"{ref} ve yük kondansatörlerinin lehimini kontrol et, gerekirse {ref} değiştir")
        else:
            s.append(f"{ref}{val} kartta takılı mı, lehimleri sağlam mı kontrol et")
            if tur == "Resistor":
                s.append(f"Enerjisizken {_ac(nets)} arası direnci ölç: {comp.value or 'BOM değeri'} "
                         "beklenir, sonsuz ise açık devre")
            elif tur in ("Capacitor",):
                s.append(f"Kondansatörü söküp kapasitesini ölç ({comp.value or 'BOM değeri'} beklenir)")
            elif tur in ("Inductor", "FerriteBead", "Fuse"):
                s.append(f"Enerjisizken {_ac(nets)} arası sürekliliği ölç (≈0 Ω beklenir)")
            elif tur in ("Diode", "LED"):
                s.append(f"Diyot ölçümüyle {ref} iletim yönünü kontrol et")
            s.append(f"Eksik ya da açıksa {ref}{val} BOM'daki parçayla tak/değiştir")
    elif mod == "kisa":
        s.append(f"Enerjisizken {_ac(nets)} arası direnci ölç: ≈0 Ω kısa devreyi gösterir")
        if any(n in power for n in nets) and any(n in ground for n in nets):
            s.append("Rail–toprak kısası: beslemeyi akım sınırlı aç, ısınan parçayı "
                     "termal kamera ya da dokunarak bul")
        s.append(f"{ref} çevresinde lehim köprüsü ara; parçayı sökerek kısanın "
                 "parçada mı kartta mı olduğunu ayır")
        s.append(f"Parça kısaysa {ref}{val} yenisiyle değiştir")
    elif mod == "deger":
        s.append(f"{ref} markajını/ölçülen değerini BOM değeriyle ({comp.value or '?'}) karşılaştır"
                 + (f"; senaryodaki değer {deger}" if deger else ""))
        s.append(f"Yanlış değer takılmışsa {ref}{val} BOM değeriyle değiştir")
    elif mod in ("ds_kisa", "gs_kisa", "gd_kisa"):
        uc = {"ds_kisa": "drain–source", "gs_kisa": "gate–source", "gd_kisa": "gate–drain"}[mod]
        s.append(f"Enerjisizken {ref} {uc} arası direnci ve diyot ölçümünü yap: ≈0 Ω kısayı gösterir")
        s.append(f"Kısa ise {ref} transistörünü değiştir")
        if mod == "gd_kisa":
            s.append("Gate–drain kısası gate sürücüsüne ve gate direncine yüksek gerilim "
                     "taşır: onları da ölç, gerekirse değiştir")
        else:
            s.append(f"{ref} gate sürme yolundaki direnç ve sürücü pinini de kontrol et "
                     "(yanan transistör çoğunlukla sürücüyü de etkiler)")
    elif mod in ("ds_acik", "g_acik"):
        s.append(f"{ref} lehimlerini (özellikle {'gate' if mod == 'g_acik' else 'drain/source'} "
                 "bacağı) kontrol et")
        s.append(f"Çalışırken gate–source gerilimini ölç; sürülüyor ama iletmiyorsa {ref} değiştir")
    elif mod in ("pin_kisa", "pin_acik"):
        s.append(f"{ref} ilgili pininin lehimini büyüteçle kontrol et; komşu pinle köprü ara")
        s.append("Enerjisizken pin ile komşu pin/toprak arası direnci ölç")
        s.append(f"Lehim sağlamsa ve pin hâlâ arızalıysa {ref} entegresini değiştir")
    return s


# ------------------------------------------------------------ dönüşüm
def _bloklar(board, parcalar: set[str]) -> list[str]:
    from .simblocks import SOURCE as _SIM
    onb = getattr(board, "_blok_ix_onb", None)
    if onb is None or onb[0] != len(board.circuits):
        ix: dict[str, set[int]] = {}
        for i, c in enumerate(board.circuits):
            if c.source != _SIM:
                for m in c.members:
                    ix.setdefault(m, set()).add(i)
        onb = (len(board.circuits), ix)
        try:
            board._blok_ix_onb = onb
        except AttributeError:
            pass
    sira = sorted({i for r in parcalar for i in onb[1].get(r, ())})
    out = []
    for i in sira:
        n = board.circuits[i].name
        if n not in out:
            out.append(n)
    return out


def _senaryo(board, comp, m: dict) -> dict:
    netler, parcalar = [], []
    for e in m.get("etkiler") or []:
        for n in e.get("netler") or []:
            if n not in netler:
                netler.append(n)
        for p in e.get("parcalar") or []:
            if p not in parcalar and p != comp.refdes:
                parcalar.append(p)
    anahtar = m["mod"] + (f":{m['deger']}" if m.get("deger") else "")
    olc = list((m.get("test") or {}).get("yollar") or [])
    return {
        "anahtar": anahtar,
        "mod": m["mod"],
        "etiket": m.get("etiket"),
        **({"deger": m["deger"]} if m.get("deger") else {}),
        "onem": m.get("onem"),
        "ne_olur": m.get("ozet"),
        "etkiler": m.get("etkiler") or [],
        "etkilenen": {"netler": netler, "parcalar": parcalar,
                      "bloklar": _bloklar(board, set(parcalar) | {comp.refdes})},
        "nasil_bulunur": {"olcum": olc,
                          "zor": bool((m.get("test") or {}).get("zor"))},
        "cozum": cozum_adimlari(board, comp, m["mod"], m.get("deger")),
        # ölçüm imzası: bu arızada netlerin sağlam / arızalı gerilimi (teşhis girdisi)
        **({"olcum_imzasi": m["imza"]} if m.get("imza") else {}),
        **({"notlar": m["notlar"]} if m.get("notlar") else {}),
    }


def _json_coz(metin: str):
    import re
    m = re.search(r"\{.*\}", metin or "", re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except ValueError:
        return None


def _llm_anlat(board, parcalar: list[dict], llm, kapsam: str, sure_s: float | None = None) -> dict:
    """Parça başına bir LLM isteği; senaryolara ``llm`` alanı yazılır.

    ``sure_s`` toplam süre bütçesidir: istekler en önemli parçadan başlayarak
    paket paket (paralel istek sayısı kadar) gönderilir; bütçe dolunca kalan
    parçalar anlatımsız kalır ve sayısı raporlanır — sunucu yavaşken debug
    JSON'un saatlerce beklememesi için."""
    import time
    hedef = [p for p in parcalar
             if kapsam == "tumu" or any(s["onem"] in _ONEMLI for s in p["senaryolar"])]
    if not hedef:
        return {"kullanildi": False, "istek": 0}
    sira = {"kritik": 0, "yüksek": 1, "orta": 2, "düşük": 3}
    hedef.sort(key=lambda p: min((sira.get(s["onem"], 9) for s in p["senaryolar"]), default=9))
    paketler, istekler = [], []
    for p in hedef:
        paket = {"parca": p["refdes"], "tip": p["tip"], "deger": p["deger"],
                 "gorev": p.get("gorev"),
                 "senaryolar": [{k: s[k] for k in ("anahtar", "etiket", "onem", "ne_olur",
                                                    "etkilenen", "nasil_bulunur", "cozum")}
                                for s in p["senaryolar"]]}
        paketler.append(paket)
        istekler.append({"prompt": "PARÇA VE ARIZA SENARYOLARI (JSON):\n"
                                   + json.dumps(paket, ensure_ascii=False, indent=1),
                         "system": SISTEM_DEBUG, "temperature": 0.1})
    paket_boy = max(1, int(getattr(llm, "paralel", 0) or 0) or 4)
    bas, cevaplar, butce_doldu = time.monotonic(), [], False
    try:
        for i in range(0, len(istekler), paket_boy):
            if sure_s and time.monotonic() - bas > sure_s:
                butce_doldu = True
                break
            grup = istekler[i:i + paket_boy]
            cevaplar += llm.generate_many(grup) if hasattr(llm, "generate_many") \
                else [llm.generate(**k) for k in grup]
    except Exception:  # noqa: BLE001 — LLM hatası debug JSON'u düşürmez
        if not cevaplar:
            return {"kullanildi": False, "istek": len(istekler), "hata": True}
    atlanan = len(istekler) - len(cevaplar)
    kabul = red = 0
    for p, paket, cevap in zip(hedef, paketler, cevaplar):
        veri = _json_coz(cevap or "") or {}
        kaynak = json.dumps(paket, ensure_ascii=False)
        senaryo = {s["anahtar"]: s for s in p["senaryolar"]}
        for x in veri.get("senaryolar") or []:
            if not isinstance(x, dict) or x.get("anahtar") not in senaryo:
                continue
            metin = " ".join(str(x.get(k) or "") for k in ("belirti", "ayirma", "onarim"))
            sorun = uydurma_denetimi(metin, kaynak, board)
            s = senaryo[x["anahtar"]]
            if sorun or not metin.strip():
                s["llm_red"] = sorun or ["boş anlatım"]
                red += 1
                continue
            s["llm"] = {k: str(x.get(k) or "").strip() for k in ("belirti", "ayirma", "onarim")}
            kabul += 1
    return {"kullanildi": True, "model": getattr(llm, "model", None), "istek": len(istekler),
            "kapsam": kapsam, "kabul": kabul, "reddedilen": red,
            "atlanan_parca": atlanan, "sure_s": round(time.monotonic() - bas, 1),
            **({"not": f"süre bütçesi ({sure_s:g} s) doldu — {atlanan} parça anlatımsız kaldı "
                       "(deterministik senaryolar eksiksiz)"} if butce_doldu else {})}


# ------------------------------------------------------------ ana giriş
def _nominal(board) -> dict:
    from .teshis import nominal
    try:
        return {n: round(v, 4) for n, v in sorted(nominal(board).items())}
    except Exception:  # noqa: BLE001
        return {}


def _ekler(board, parcalar) -> dict:
    """Belirti indeksi, ölçüm tablosu, açılış listesi, aşırı akım senaryoları."""
    from . import debug_ek, fault
    from .teshis import nominal
    out = {}
    try:
        ctx = fault.baglam(board)
        out["belirti_indeksi"] = debug_ek.belirti_indeksi(board, parcalar)
        tablo = debug_ek.olcum_tablosu(board, ctx, nominal(board, ctx))
        out["olcum_tablosu"] = tablo
        out["acilis_listesi"] = debug_ek.acilis_listesi(board, ctx, tablo)
        out["asiri_akim"] = debug_ek.asiri_akim(board, ctx)
    except Exception as e:  # noqa: BLE001 — ek bölümler debug JSON'u düşürmez
        out["ek_hata"] = f"{type(e).__name__}: {e}"
    return out


def teshis_et(debug: dict, board_json: dict | None, olcumler: dict, board=None) -> dict:
    """Debug JSON'daki ölçüm imzalarıyla teşhis (kart board JSON'undan kurulur;
    ``board`` verilirse o kullanılır)."""
    from .teshis import teshis
    if board is None:
        from . import muhur
        board = board_from_json(muhur.ayir(board_json)[0])
    fa = {"components": [{"refdes": p["refdes"],
                          "modlar": [{"mod": s["mod"], "etiket": s["etiket"],
                                      **({"deger": s["deger"]} if s.get("deger") else {}),
                                      "onem": s["onem"], "ozet": s["ne_olur"],
                                      **({"imza": s["olcum_imzasi"]}
                                         if s.get("olcum_imzasi") else {})}
                                     for s in p["senaryolar"]]}
                         for p in debug.get("parcalar") or []]}
    return teshis(board, olcumler, fa=fa)


def build_debug_json(board_json: dict, llm=None, llm_kapsam: str = "onemli",
                     sure_s: float | None = None) -> dict:
    """Board JSON'undan debug JSON'u üretir. ``llm`` verilirse (ve
    erişilebilirse) senaryolara debug anlatımı eklenir."""
    from . import muhur
    from .jsonbuild import _pcbai_version, _uretim_kimligi
    icerik, muhr = muhur.ayir(board_json)
    board = board_from_json(icerik)
    fa = fault_mod.analyze_faults(board)
    parcalar = []
    for item in fa["components"]:
        comp = board.components.get(item["refdes"])
        if comp is None:
            continue
        kayit = {"refdes": item["refdes"], "tip": item.get("type"), "deger": item.get("value"),
                 "parca_no": item.get("part_number"), "dizili": item.get("populated", True)}
        for k in ("gorev", "baglantilar", "kritiklik", "etki_alani", "besleme",
                  "kritik_harici_elemanlar"):
            if item.get(k):
                kayit[k] = item[k]
        senaryolar = []
        for m in item["modlar"]:
            try:
                senaryolar.append(_senaryo(board, comp, m))
            except Exception as e:  # noqa: BLE001
                fa.setdefault("hatalar", []).append(
                    fault_mod._hata_kaydi(item["refdes"], f"senaryo {m.get('mod')}", e))
        kayit["senaryolar"] = senaryolar
        parcalar.append(kayit)
    llm_ozet = {"kullanildi": False}
    if llm is not None:
        try:
            hazir = llm.available()
        except Exception:  # noqa: BLE001
            hazir = False
        if hazir:
            try:
                llm_ozet = _llm_anlat(board, parcalar, llm, llm_kapsam, sure_s)
            except Exception as e:  # noqa: BLE001 — LLM anlatımı debug JSON'u düşürmez
                llm_ozet = {"kullanildi": False, "hata": f"{type(e).__name__}: {e}"[:300]}
    meta = icerik.get("board") or {}
    return {
        "debug": {
            "board_name": meta.get("name") or board.name,
            "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "surum": SURUM,
            "generator_version": _pcbai_version(),
            "generator_build": _uretim_kimligi(),
            "kaynak": {"dosya": f"board_{meta.get('name') or board.name}.json",
                       "board_muhur": (muhr or {}).get("ozet") or muhur.hesapla(icerik)["ozet"]},
            "llm": llm_ozet,
        },
        "yontem": fa["method"],
        "varsayimlar": fa["assumptions"],
        "aciklama": ("parcalar[]: malzeme başına görev, bağlantılar, kritiklik, etki alanı ve "
                     "senaryolar[]: arıza modu başına ne_olur, etkiler (kaynak/güven), etkilenen "
                     "(netler, parçalar, bloklar), nasil_bulunur (ölçüm), cozum (onarım "
                     "adımları), llm (belirti, ayırma, onarım — uydurma denetimli). netler: "
                     "rail’ler ve sinyal hatlarının kayıp/kısa etkisi."),
        "ozet": {**fa["summary"], "parca": len(parcalar),
                 "etkisiz_parca": len(fa.get("etkisiz_parcalar") or [])},
        "parcalar": parcalar,
        # arızası devreyi değiştirmeyen malzemeler (kaçırılmadı: denendi, etkisi yok)
        "etkisiz_parcalar": fa.get("etkisiz_parcalar") or [],
        "netler": fa["net_cikarimlari"],
        # sağlam kartın DC gerilimleri (ölçümden teşhis için referans)
        "nominal_gerilimler": _nominal(board),
        **_ekler(board, parcalar),
        "yarim_kopruler": fa["yarim_kopruler"],
        # aynı kök neden (aynı sinyal neti) tek bulgu; ilgili kurallar altında
        "tasarim_bulgulari": fault_mod.tb_birlestir(list(fa["tasarim_bulgulari"] or []),
                                                    fault_mod.baglam(board)),
        # hata veren parça/senaryolar: atlandı, geri kalan debug JSON üretildi
        "hatalar": fa.get("hatalar") or [],
    }


def debug_metni(debug: dict | None, azami_parca: int | None = None) -> list[str]:
    """GUI/rapor için okunur satırlar."""
    if not debug or not debug.get("parcalar"):
        if debug and debug.get("uretim_hatasi"):
            return [f"Debug JSON üretilemedi: {debug['uretim_hatasi']}",
                    f"Ayrıntı (log): {debug.get('log') or '—'}", "",
                    "'↻ Debug JSON'u yeniden üret' düğmesiyle tekrar deneyin; hata sürerse log dosyasını iletin."]
        return ["Debug JSON yok — '↻ Debug JSON'u yeniden üret' düğmesine basın ya da kartı yeniden işleyin."]
    o = debug.get("ozet") or {}
    llm = (debug.get("debug") or {}).get("llm") or {}
    s = [f"DEBUG — {o.get('parca', 0)} parça, {o.get('senaryo', 0)} senaryo · önem: "
         + ", ".join(f"{k} {v}" for k, v in sorted((o.get("onem") or {}).items()))
         + (f" · LLM anlatımı: {llm.get('kabul', 0)} (reddedilen {llm.get('reddedilen', 0)})"
            if llm.get("kullanildi") else "")]
    if debug.get("hatalar"):
        s.append(f"⚠ {len(debug['hatalar'])} parça/senaryo analizde hata verdi ve atlandı "
                 "(geri kalanı üretildi): " + ", ".join(f"{h['refdes']} ({h['nerede']}: {h['hata'][:60]})"
                                                       for h in debug["hatalar"][:6]))
    if llm.get("not"):
        s.append(f"ⓘ LLM: {llm['not']}")
    for a in debug.get("acilis_listesi") or []:
        s.append("")
        s.append(f"▶ {a['adim']}")
        s += [f"   • {x}" for x in a["kontroller"]]
    if debug.get("asiri_akim"):
        s.append("")
        s.append("▶ Kısa devre / aşırı akım (rail toprağa kısa olursa)")
        s += [f"   • {e['rail']}: {e.get('ilk_zorlanan') or '—'}" for e in debug["asiri_akim"]]
    if debug.get("belirti_indeksi"):
        s.append("")
        s.append(f"▶ Belirti indeksi ({len(debug['belirti_indeksi'])} belirti)")
        for k, e in debug["belirti_indeksi"].items():
            s.append(f"   • {k}: " + ", ".join(f"{a['refdes']} ({a['senaryo']})"
                                                for a in e["adaylar"][:8])
                     + (f" — ilk ölçüm: {e['ilk_olcum']}" if e.get("ilk_olcum") else ""))
    parcalar = debug["parcalar"] if azami_parca is None else debug["parcalar"][:azami_parca]
    for p in parcalar:
        s.append("")
        s.append(f"■ {p['refdes']} {p.get('deger') or ''} [{p.get('kritiklik') or ''}]"
                 + (f" — {p['gorev'][0]}" if p.get("gorev") else ""))
        for sc in p["senaryolar"]:
            s.append(f"  ▸ {sc['etiket']}" + (f" ({sc['deger']})" if sc.get("deger") else "")
                     + f" [{sc['onem']}]: {sc['ne_olur']}")
            et = sc["etkilenen"]
            if et.get("netler") or et.get("parcalar"):
                s.append("     etkilenen: " + ", ".join(et.get("netler", []) + et.get("parcalar", []))
                         + (f" · blok: {', '.join(et['bloklar'])}" if et.get("bloklar") else ""))
            if sc["nasil_bulunur"].get("olcum"):
                s.append("     ölç: " + "; ".join(sc["nasil_bulunur"]["olcum"]))
            for adim in sc["cozum"]:
                s.append(f"     ✓ {adim}")
            if sc.get("llm"):
                for k, b in (("belirti", "belirti"), ("ayirma", "ayırma"), ("onarim", "onarım")):
                    if sc["llm"].get(k):
                        s.append(f"     🤖 {b}: {sc['llm'][k]}")
    return s
