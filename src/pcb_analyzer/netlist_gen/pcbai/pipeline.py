"""Orkestrasyon: girdi dosyaları/klasör → Board → graf → JSON.

Akış (yol haritası 0. mimari):
  detect → parser(lar) → merge → classify → circuits → (knowledge) → jsonbuild
"""
from __future__ import annotations

import os

from . import circuits as circuits_mod
from . import config as config_mod
from . import muhur
from . import classify
from . import buses as buses_mod
from . import electrical as electrical_mod
from . import erc as erc_mod
from . import funcblocks as funcblocks_mod
from . import icsignals as icsignals_mod
from . import jtag as jtag_mod
from . import netvalues as netvalues_mod
from . import opamp as opamp_mod
from . import transistor as transistor_mod
from . import xjtag as xjtag_mod
from . import partvalue as partvalue_mod
from . import pintypes as pintypes_mod
from . import power as power_mod
from . import critical as critical_mod
from . import shorts as shorts_mod
from . import signalchain as signalchain_mod
from . import simblocks as simblocks_mod
from . import simulate as simulate_mod
from . import topology as topology_mod
from .graph import BoardGraph
from .jsonbuild import build_board_json, build_ics_json, build_netlist_json
from .knowledge.datasheets import DatasheetLibrary
from .knowledge.llm import make_llm_client
from .knowledge.rag import DatasheetRAG
from .model import Board
from .parsers import bom as bom_parser
from .parsers import detect
from .parsers import kicad_pcb, netlist_generic, netlist_kicad, odbpp
from .parsers import schsource


def _merge(into: Board, other: Board) -> None:
    """İkinci board'un verisini ilkine birleştir (netlist + bom füzyonu)."""
    for refdes, comp in other.components.items():
        dst = into.get_or_create_component(refdes)
        for attr in ("part_number", "manufacturer_pn", "value", "footprint",
                     "type", "sheet", "manufacturer", "description", "function",
                     "role"):
            if not getattr(dst, attr) and getattr(comp, attr):
                setattr(dst, attr, getattr(comp, attr))
        if not comp.populated:            # DNP bilgisi hangi kaynaktan gelirse gelsin korunur
            dst.populated = False
            dst.dnp_note = dst.dnp_note or comp.dnp_note
        if not dst.pins and comp.pins:
            dst.pins = comp.pins
        dst.extra.update({k: v for k, v in comp.extra.items() if k not in dst.extra})
    for name, net in other.nets.items():
        dst = into.get_or_create_net(name)
        for r, p in net.connections:
            dst.add(r, p)
    # okuyucunun girdi düzeyindeki kayıtları (GIRDI_ANALIZ: ör. KiCad güç sembolü
    # takma adları) birleşimde kaybolmasın
    from .jsonbuild import GIRDI_ANALIZ
    for k in GIRDI_ANALIZ:
        v = other.analysis.get(k)
        if isinstance(v, list):
            into.analysis.setdefault(k, []).extend(x for x in v if x not in into.analysis[k])
        elif v is not None:
            into.analysis.setdefault(k, v)
    into.warnings.extend(other.warnings)


def _kaynak_dizini(board: Board, path: str) -> None:
    d = os.path.dirname(os.path.abspath(path))
    if d not in board.source_dirs:
        board.source_dirs.append(d)


def parse_inputs(paths: list[str], board_name: str | None = None) -> Board:
    """Bir veya daha çok girdi yolunu tek Board'a ayrıştırır."""
    # tek klasör verildiyse içindekileri tara
    expanded: list[str] = []
    for p in paths:
        if os.path.isdir(p) and not odbpp.is_odbpp_dir(p):
            for f in sorted(os.listdir(p)):
                expanded.append(os.path.join(p, f))
        else:
            expanded.append(p)

    name = board_name or _guess_board_name(expanded)
    board = Board(name=name)

    # bağlantı kaynaklarını önce işle (netlist/odbpp), sonra BOM zenginleştirir
    netlist_files = []
    bom_files = []
    sch_files = []
    ksch_files = []
    proje_files = []
    for path in expanded:
        kind = detect.classify_path(path)
        if kind in ("kicad_netlist", "kicad_pcb", "generic_netlist", "edif",
                    "altium_pcb", "odbpp_dir", "odbpp_archive"):
            netlist_files.append((path, kind))
        elif kind == "bom":
            bom_files.append(path)
        elif kind == "schematic":
            sch_files.append(path)
        elif kind == "kicad_sch":
            ksch_files.append(path)
        elif kind == "altium_proje":
            proje_files.append(path)
        elif kind in ("unknown", "directory"):
            board.warnings.append(f"Atlandı ({kind}): {os.path.basename(path)}")

    odb_present = any(k in ("odbpp_dir", "odbpp_archive") for _p, k in netlist_files)
    if odb_present and not bom_files:
        board.warnings.append(
            "ODB++ verildi ama BOM dosyası yok — üretici parça numaraları "
            "(manufacturer_pn) eksik kalacak. .bom/.csv/.xlsx BOM ekleyin.")

    for path, kind in netlist_files:
        board.source_files.append(os.path.basename(path))
        _kaynak_dizini(board, path)
        try:
            sub = _parse_one(path, kind, name)
            _merge(board, sub)
        except Exception as e:  # noqa: BLE001
            board.warnings.append(f"Parse hatası {os.path.basename(path)}: {e}")

    for path in bom_files:
        board.source_files.append(os.path.basename(path))
        _kaynak_dizini(board, path)
        try:
            with open(path, "rb") as fh:
                bom_parser.parse(os.path.basename(path), fh.read(), board)
        except Exception as e:  # noqa: BLE001
            board.warnings.append(f"BOM hatası {os.path.basename(path)}: {e}")

    # --- KiCad 6+ şematik (.kicad_sch): kicad-cli GEREKMEZ. Yalnız KÖK sayfa
    # okunur (alt sayfalar ondan yüklenir). PCB/netlist de verildiyse bağlantı
    # onlardan gelir; şematik yalnız metadata (DNP, MPN, sayfa) katar.
    if ksch_files:
        from .parsers import kicad_sch
        for p in kicad_sch.kok_sayfalar(ksch_files):
            board.source_files.append(os.path.basename(p))
            _kaynak_dizini(board, p)
            try:
                sub = kicad_sch.parse(p, name)
            except Exception as e:  # noqa: BLE001
                board.warnings.append(f"KiCad şematik okunamadı {os.path.basename(p)}: {e}")
                continue
            if netlist_files:
                _merge_metadata(board, sub, have_bom=bool(bom_files))
                board.warnings.extend(w for w in sub.warnings if w not in board.warnings)
            else:
                _merge(board, sub)
                board.warnings.append(
                    "Netlist verilmedi — bağlantılar KiCad şematik geometrisinden (tel/etiket/"
                    "hiyerarşi/bus) eeschema kurallarıyla çözüldü")
                # Girdi kapısı: aynı adlı .kicad_pcb varsa bağlantıyı onunla sağla
                from . import pcb_denetim
                pcb_denetim.denetle(sub, p, board.warnings)

    # --- Şematik KAYNAK dosyaları (Altium .SchDoc / Mentor sayfaları, zip) ---
    # Kural: netlist varsa BAĞLANTI netlist'ten gelir; şematik yalnız metadata
    # (değer, parça no, sayfa/blok, dizgi durumu) katar. Netlist yoksa
    # şematiğin geometrik bağlantı çıkarımı kullanılır (yaklaşık — uyarılı).
    if sch_files:
        for p in sch_files:
            board.source_files.append(os.path.basename(p))
            _kaynak_dizini(board, p)
        src = schsource.load(sch_files, name)
        if netlist_files:
            _merge_metadata(board, src.board, have_bom=bool(bom_files))
        else:
            _merge(board, src.board)
            # Kaynağın bağlantıyı NASIL verdiği söylenmelidir: ViewDraw
            # sayfası pini nete kimlikle bağlar (kesin), Altium'da eşleşme
            # koordinattan kurulur (yaklaşık). İkisine aynı uyarıyı yazmak
            # kesin veriyi gereksiz yere şüpheli gösteriyordu.
            board.warnings.append(
                "Netlist verilmedi — bağlantılar şematik sayfalarındaki AÇIK "
                "pin↔net kayıtlarından kuruldu (kesin)"
                if src.exact_conn else
                "Netlist verilmedi — bağlantılar şematikten geometrik çıkarım "
                "ile (tel ↔ pin ucu) kuruldu; YAKLAŞIKTIR")
        board.warnings.extend(w for w in src.warnings
                              if w not in board.warnings)

    # Altium montaj varyantları (.PrjPcb): parçalar okunduktan SONRA uygulanır
    for p in proje_files:
        from .parsers import altium_proje
        board.source_files.append(os.path.basename(p))
        altium_proje.uygula(board, _read_text(p), os.path.basename(p))

    _finish_material_source(board, bool(bom_files))
    # KiCad 'unconnected-(...)' netleri, DNP değerleri, kütüphane adı biçimli değerler
    from . import girdi_duzelt
    girdi_duzelt.duzelt(board)
    return board


def _finish_material_source(board: Board, have_bom: bool) -> None:
    """Malzeme bilgisinin kaynağını netleştir.

    BOM VARSA: malzeme alanları yalnız BOM'dan gelir; ODB++'ın ``CMP`` paket
    adı parça numarası yerine geçmez ve BOM'da bulunmayan parçalar uyarıyla
    bildirilir. BOM YOKSA: elde başka bir şey olmadığı için ODB++ ``CMP`` adı
    ``part_number``'a geri yüklenir (eski davranış).
    """
    board.have_bom = have_bom
    missing: list[str] = []
    for refdes, comp in board.components.items():
        odb_part = comp.extra.get("odb_part")
        if not have_bom:
            if odb_part and not comp.part_number:
                comp.part_number = odb_part
            continue
        if not comp.extra.get("in_bom"):
            missing.append(refdes)

    if missing:
        head = ", ".join(sorted(missing)[:15])
        more = f" (+{len(missing) - 15} parça daha)" if len(missing) > 15 else ""
        board.warnings.append(
            f"BOM'da bulunmayan {len(missing)} parça var — malzeme bilgileri "
            f"(parça no/üretici/değer) boş kalacak: {head}{more}")


def _merge_metadata(into: Board, other: Board, have_bom: bool = False) -> None:
    """Yalnız tanımlayıcı alanları aktar (bağlantıya dokunma) — şematik+netlist
    füzyonunda şematiğin yaklaşık bağlantısı kesin netlist'i kirletmesin.

    BOM varsa malzeme alanları BOM'a aittir; şematikten yalnız sayfa/blok
    bilgisi ve DNP damgası alınır."""
    attrs = ("sheet",) if have_bom else ("part_number", "manufacturer_pn", "value", "sheet",
                                         "manufacturer")
    for refdes, comp in other.components.items():
        dst = into.components.get(refdes)
        if dst is None:
            continue  # netlist'te olmayan refdes (şematik yanlış pozitifi)
        for attr in attrs:
            if not getattr(dst, attr) and getattr(comp, attr):
                setattr(dst, attr, getattr(comp, attr))
        # şematikte DNP işaretliyse netlist'ten geleni de dizilmiyor say
        if not comp.populated:
            dst.populated = False
            dst.dnp_note = dst.dnp_note or comp.dnp_note
        # netlist/PCB pin adı ya da tipi taşımıyorsa (KiCad 5 PCB, ODB++) şematikten
        kaynak = {str(p.pin): p for p in comp.pins}
        for p in dst.pins:
            k = kaynak.get(str(p.pin))
            if k is not None:
                p.name = p.name or k.name
                p.pintype = p.pintype or k.pintype


def _read_text(path: str) -> str:
    """Metin kaynak dosyasını okur: önce UTF-8, olmazsa yerel kod sayfası.

    KiCad dosyaları UTF-8'dir (``"100µF"``). Kodlama verilmezse Python
    Windows'ta cp1254 ile okur ve değer ``"100ÂµF"`` olur: kapasite
    çözülemez, parça simülasyondan sessizce düşer. Eski Windows araçlarının
    netlist'leri UTF-8 olmayabilir; onlar için yerel kodlamaya düşülür.
    """
    import locale
    with open(path, "rb") as fh:
        data = fh.read()
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode(locale.getpreferredencoding(False), errors="replace")


def _parse_one(path: str, kind: str, name: str) -> Board:
    if kind == "kicad_netlist":
        return netlist_kicad.parse(_read_text(path), name)
    if kind == "kicad_pcb":
        b = kicad_pcb.parse(_read_text(path), name)
        # KiCad 5 PCB pin adı/tipi taşımaz: aynı klasördeki .sch + sembol
        # kütüphanesinden (cache.lib) tamamlanır
        if any(not p.name for c in b.components.values() for p in c.pins):
            from .parsers import kicad5_proje
            kicad5_proje.zenginlestir(b, os.path.dirname(os.path.abspath(path)))
        return b
    if kind == "generic_netlist":
        return netlist_generic.parse(_read_text(path), name)
    if kind == "edif":
        from .parsers import edif
        return edif.parse(_read_text(path), name)
    if kind == "altium_pcb":
        from .parsers import altium_pcb
        with open(path, "rb") as fh:
            return altium_pcb.parse(fh.read(), name)
    if kind == "odbpp_dir":
        return odbpp.parse_dir(path, name)
    if kind == "odbpp_archive":
        with open(path, "rb") as fh:
            return odbpp.parse_archive(os.path.basename(path), fh.read(), name)
    raise ValueError(f"bilinmeyen tür: {kind}")


def _guess_board_name(paths: list[str]) -> str:
    for p in paths:
        base = os.path.splitext(os.path.basename(p))[0]
        if base and detect.classify_path(p) in ("kicad_netlist", "kicad_pcb", "kicad_sch",
                                                "generic_netlist", "edif", "altium_pcb"):
            return base
    if paths:
        return os.path.splitext(os.path.basename(paths[0]))[0] or "board"
    return "board"


def enrich_knowledge(board: Board, datasheet_dir: str | None = None,
                     model: str | None = None) -> dict:
    """IC'leri datasheet+RAG+LLM ile zenginleştir (varsa). Özet rapor döner.

    Arama anahtarı ÜRETİCİ parça numarasıdır (BOM'dan, ``manufacturer_pn``);
    yoksa kurum içi ``part_number``'a düşülür. Datasheet bulunamasa bile LLM
    (kurum içi Kimi/Qwen) erişilebiliyorsa parça LLM bilgisiyle doldurulur.
    """
    lib = DatasheetLibrary(datasheet_dir)
    llm = make_llm_client(model=model)
    rag = DatasheetRAG(lib, llm)
    report = {"llm_available": llm.available(), "datasheet_dir": datasheet_dir,
              "ic_db_dir": rag.icdb.dir, "ic_db_count": len(rag.icdb),
              "enriched": [], "missing_datasheets": [], "from_ic_db": [],
              "ic_db_load_errors": list(rag.icdb.load_errors)}

    # OKUNAMAYAN VERİTABANI DOSYASI SESSİZ KALMAMALI. Elle düzenlenen bir
    # dosyada tek eksik virgül, içindeki TÜM kayıtları devre dışı bırakır;
    # o parçalar "veritabanında yok" gibi görünür ve neden hiç anlaşılmaz.
    # JSON hatası satır/sütun numarası taşır — düzeltmek için yeterli.
    for err in rag.icdb.load_errors:
        board.warnings.append(
            f"IC veritabanı dosyası okunamadı, içindeki kayıtlar KULLANILMADI "
            f"— {err}")

    # ARAMA ANAHTARI: BOM'daki üretici parça numarası. BOM verilmişken üretici
    # PN'i olmayan entegre ARANMAZ — bilgisi boş kalır (bkz. classify.ic_db_key).
    ic_comps = [c for c in board.components.values() if classify.is_ic(c)]
    ics = [(c, classify.ic_db_key(c, board.have_bom)) for c in ic_comps]
    report["no_mpn"] = sorted(c.refdes for c, pn in ics if not pn)
    ics = [(c, pn) for c, pn in ics if pn]
    if report["no_mpn"]:
        head = ", ".join(report["no_mpn"][:15])
        more = (f" (+{len(report['no_mpn']) - 15} parça daha)"
                if len(report["no_mpn"]) > 15 else "")
        board.warnings.append(
            f"BOM'da üretici parça numarası olmayan {len(report['no_mpn'])} "
            f"entegre var — bilgi alanları boş kalacak: {head}{more}")

    # Isınma: sunucu modeli ilk istekte yükler ve bu çağrı zaman aşımına
    # düşüp ilk entegreyi boş bırakabilir. Önce küçük bir çağrı ile modeli
    # ısıtırız (hata olursa yok sayılır). Tüm IC'ler yerel IC veritabanında
    # varsa LLM'e hiç gidilmez → ısınma da atlanır (hız).
    global _ISINDI
    need_llm = any(rag.icdb.get(pn) is None for _c, pn in ics)
    if report["llm_available"] and need_llm and not rag.ic_db_only and not _ISINDI:
        try:
            # önbelleğe alınmaz (ısınmanın amacı sunucuya gerçekten gitmek)
            llm.generate("Hazır mısın? Sadece 'EVET' yaz.", use_cache=False, max_tokens=5)
            _ISINDI = True
        except TypeError:
            llm.generate("Hazır mısın? Sadece 'EVET' yaz.")
        except Exception:
            pass

    # Entegreler PARALEL sorgulanır (llm_paralel): veritabanında olanlar
    # zaten anında döner; LLM'e gidenler aynı anda gönderilir.
    def _sor(cp):
        comp, pn = cp
        return rag.explain_ic(pn, comp.refdes, manufacturer=comp.manufacturer or "")
    paralel = max(1, int(getattr(llm, "paralel", 1) or 1)) if need_llm else 1
    if paralel > 1 and len(ics) > 1:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=paralel) as ex:
            bilgiler = list(ex.map(_sor, ics))
    else:
        bilgiler = [_sor(cp) for cp in ics]

    from .knowledge.simparams import with_sim_numbers
    for (comp, pn), info in zip(ics, bilgiler):
        # JSON'a yazılan biçimin aynısı (simülasyon sayıları tamamlanmış):
        # bellekteki analiz ile doğrulayıcının yeniden hesabı aynı veriyi görsün
        info = with_sim_numbers(info)
        board.ic_knowledge[pn] = info
        # İŞ BÖLÜMÜ: description = BOM'daki tanım (kaynak veri, dokunulmaz),
        # function = LLM/veritabanının verdiği işlev açıklaması.
        if info.get("summary") or info.get("how_it_works"):
            comp.function = comp.function or info.get("summary") \
                or info["how_it_works"].split("\n")[0]
        if str(info.get("knowledge_source", "")).startswith("ic-db"):
            report["from_ic_db"].append(comp.refdes)
        if info.get("summary") or info.get("available_offline"):
            report["enriched"].append(comp.refdes)
        else:
            report["missing_datasheets"].append(
                {"refdes": comp.refdes, "part": pn})

    # entegre işlevi blok gerçeklerine (alt bloklar, işlev özeti) girer
    funcblocks_mod.islevleri_tazele(board)

    # --- pasif DEĞERLERİ: parça no'dan çözülemeyenler için DB → LLM ---
    report["value_fill_knowledge"] = fill_values_from_knowledge(board, rag)

    # --- pasifler/ayrıklar: YALNIZ yerel veritabanı (LLM'e gidilmez) ---
    # Bir kartta binlerce R/C/D vardır; her biri için LLM sorgusu ne gerçekçi
    # ne de gerekli. Direnç/kondansatör/diyot AİLE kayıtları (CRCW, GRM, BAS…)
    # veritabanında seri öneki ile eşleşir; eşleşme yoksa alan boş kalır.
    report["from_ic_db_passive"] = enrich_passives(board, rag.icdb)

    # --- pin künyesi: bu turda gelen pinout'lar (LLM/DB) pinlere işlensin ---
    # analyze() sırasında henüz bilinmeyen ad/görev/tip alanları burada dolar;
    # kart JSON'unda pinlerin "function" alanı bu adımdan gelir.
    report["pin_identity"] = pintypes_mod.fill_pin_identity(board, rag.icdb)

    # Künyeden yeni pin adı/görevi geldiyse deterministik analiz BAYATLAR:
    # gözden kaçan sinyaller (icsignals) o adlardan bulunur, net sınıfları
    # değişir, blok gerçekleri/arayüzler ona göre yeniden kurulur. Bu yüzden
    # analiz zinciri tazelenir — LLM blok açıklaması da güncel gerçekleri görür
    # (ve JSON, doğrulayıcının yeniden hesabıyla çelişmez).
    # Entegre bilgisi (elektriksel karakteristik) analizden SONRA geldiyse
    # elektriksel analiz de bayattır: doğrulayıcı onu JSON'daki bilgiyle
    # yeniden hesaplar ve farklı kapsam bulurdu.
    from . import electrical as electrical_mod
    eksik = ((board.analysis.get("electrical") or {}).get("coverage") or {}).get("missing") or []
    elektrik_bayat = any(
        board.components.get(r) is not None and
        electrical_mod._knowledge_for(board, board.components[r], None) is not None
        for r in eksik)
    if any(report["pin_identity"].values()) or elektrik_bayat:
        # SIFIRDAN yeniden analiz (doğrulayıcının yeniden hesabıyla aynı
        # başlangıç): ilk turun net sınıfları, rolleri ve analog kat blokları
        # taşınırsa ikinci tur farklı sonuç verir (ör. zaten sınıflanmış net
        # "gözden kaçan sinyal" sayılmaz, analog kat blokları yeniden
        # sınıflanır) ve JSON yeniden hesapla uyuşmaz.
        from .jsonbuild import turetilmisi_sifirla
        analyze(turetilmisi_sifirla(board))
        seen: set[str] = set()
        board.warnings = [w for w in board.warnings
                          if not (w in seen or seen.add(w))]

    # --- devre bloğu açıklamaları (LLM, yalnız çıkarılmış gerçeklere dayanır) ---
    # hızlı modda atlanır; "hızlı model" tanımlıysa o kullanılır
    if config_mod.load().get("llm_hizli_mod"):
        report["explained_blocks"] = []
        report["hizli_mod"] = True
    else:
        report["explained_blocks"] = explain_circuits(board, _hizli_istemci(llm))
        # LLM tasarım değerlendirmesi: deterministik doğrulamaya EK bulgular
        # (veri sayfası alıntısı ve kart adları/sayıları denetlenir)
        if config_mod.load().get("llm_tasarim_degerlendirme", True):
            from . import llm_yorum
            tl = llm_yorum.tasarim_degerlendir(board, llm)
            if tl is not None:
                report["tasarim_llm"] = {"bulgu": len(tl["bulgular"]),
                                         "reddedilen": len(tl["reddedilen"]),
                                         "entegre": tl["degerlendirilen_entegre"]}
    if hasattr(llm, "istatistik"):
        report["llm_istatistik"] = dict(llm.istatistik)
    return report


_ISINDI = False


def _hizli_istemci(llm):
    """Ayarlarda hızlı model (api_model_hizli) varsa onun istemcisi, yoksa
    ana istemci."""
    try:
        if config_mod.load().get("api_model_hizli"):
            from .knowledge.llm import make_llm_client as _m
            return _m(hizli=True)
    except Exception:  # noqa: BLE001
        pass
    return llm


_VALUE_SPEC_HINTS = ("deger", "değer", "value", "direnc", "direnç", "resistance",
                     "kapasite", "capacitance", "endüktans", "enduktans",
                     "inductance")
# Aynı kartta binlerce pasif olur ama AYRI parça numarası çok daha azdır;
# yine de sorgu sayısı sınırlanır (ayar: PCBAI_VALUE_LLM_MAX, 0 = sınırsız).
_VALUE_LLM_MAX = int(os.environ.get("PCBAI_VALUE_LLM_MAX", "400") or 0)

_VALUE_SYSTEM = (
    "Sen bir elektronik mühendisisin. Verilen ÜRETİCİ PARÇA NUMARASININ nominal "
    "değerini söyle. SADECE değeri yaz: 100R, 4.7K, 1M, 22pF, 100nF, 10uF, 47uH "
    "gibi. Açıklama, birim adı, cümle YAZMA. Parçayı tanımıyorsan yalnızca "
    "BİLİNMİYOR yaz — TAHMİN ETME.")
_KIND_LABEL = {"R": "direnç", "C": "kondansatör", "H": "bobin/ferrit"}


def _value_from_record(rec: dict | None, kind: str) -> str | None:
    """Veritabanı kaydından değer — yalnız BİREBİR/alias eşleşmede geçerli.

    Aile/seri kaydı (ör. 'CRCW0402' ailesi) tek bir değeri temsil etmez;
    oradan değer okumak yanlış olur.
    """
    if not rec or rec.get("matched_by") not in (None, "birebir", "alias"):
        return None
    cands = [rec.get("value")]
    specs = rec.get("key_specs") or {}
    if isinstance(specs, dict):
        cands += [v for k, v in specs.items()
                  if any(h in str(k).lower() for h in _VALUE_SPEC_HINTS)]
    for cand in cands:
        val = partvalue_mod.normalize_value_text(str(cand or ""), kind)
        if val:
            return val
    return None


def _value_from_llm(llm, mpn: str, manufacturer: str, kind: str) -> str | None:
    """LLM'e parça numarasının değerini sorar; cevabı SÜZGEÇTEN geçirir."""
    label = f"{manufacturer} {mpn}".strip()
    prompt = (f"Parça numarası: {label}\n"
              f"Parça türü: {_KIND_LABEL.get(kind, '')}\n"
              f"Nominal değeri nedir?")
    for _attempt in range(2):
        try:
            answer = llm.generate(prompt, system=_VALUE_SYSTEM)
        except Exception:  # noqa: BLE001 — model erişilemezse değer boş kalır
            return None
        if not answer:
            continue
        # Model bazen "**100 nF**" + açıklama satırı döndürür; satırları
        # sırayla tarayıp KALIBA UYAN ilk belirteci alırız.
        for line in [x.strip(" *`.:-") for x in answer.splitlines()]:
            if not line:
                continue
            for token in [line] + line.split():
                val = partvalue_mod.normalize_value_text(token.strip(" *`.:,-"),
                                                         kind)
                if val:
                    return val
    return None


def fill_values_from_knowledge(board: Board, rag) -> dict:
    """Parça numarasından ÇÖZÜLEMEYEN pasif değerlerini DB → LLM ile doldurur.

    Deterministik çözücü (``partvalue.fill_missing_values``) yalnız tanıdığı
    seri kodlarını (CRCW, GRM, ERJ …) açar. Tanımadığı seride değer boş kalır;
    burada önce yerel veritabanı, sonra LLM denenir. LLM cevabı ``100R`` /
    ``100nF`` kalıbına uymuyorsa REDDEDİLİR (uydurma değer yazılmaz).
    """
    result = {"filled": [], "count": 0, "asked_llm": 0, "skipped_limit": 0}
    if rag is None:
        return result
    llm_ok = bool(getattr(rag, "llm", None)) and rag.llm.available() and \
        not config_mod.load().get("llm_hizli_mod")
    cache: dict[str, tuple[str | None, str]] = {}

    for refdes in sorted(board.components):
        comp = board.components[refdes]
        if comp.value:
            continue
        kind = partvalue_mod.value_kind(comp.refdes, comp.type)
        if kind is None:
            continue
        mpn = comp.manufacturer_pn or comp.part_number
        if not mpn:
            continue
        key = f"{kind}:{mpn.strip().upper()}"
        if key not in cache:
            val = _value_from_record(rag.icdb.get(mpn), kind)
            source = "ic-db"
            if val is None and llm_ok:
                if _VALUE_LLM_MAX and result["asked_llm"] >= _VALUE_LLM_MAX:
                    result["skipped_limit"] += 1
                    cache[key] = (None, "")
                    continue
                result["asked_llm"] += 1
                val = _value_from_llm(rag.llm, mpn, comp.manufacturer or "", kind)
                source = "llm"
            cache[key] = (val, source if val else "")
        val, source = cache[key]
        if not val:
            continue
        comp.value = val
        comp.extra["value_source"] = f"{source}:{mpn}"
        result["filled"].append({"refdes": refdes, "value": val,
                                 "from": mpn, "source": source})
    result["count"] = len(result["filled"])
    if result["count"]:
        by_llm = sum(1 for f in result["filled"] if f["source"] == "llm")
        board.warnings.append(
            f"{result['count']} pasifin değeri parça numarasından çözülemedi, "
            f"bilgi katmanından alındı ({by_llm} LLM, "
            f"{result['count'] - by_llm} veritabanı) — value_source alanına bakın")
    if result["skipped_limit"]:
        board.warnings.append(
            f"{result['skipped_limit']} parça için değer sorgusu LLM sınırına "
            f"({_VALUE_LLM_MAX}) takıldı — PCBAI_VALUE_LLM_MAX ile artırılabilir")
    return result


def enrich_passives(board: Board, icdb) -> list[str]:
    """IC olmayan parçaların açıklamasını YEREL veritabanından doldurur.

    LLM çağrısı yapılmaz. Yalnız ``description``/``function`` boşsa yazılır;
    kayıt bulunamazsa parça olduğu gibi bırakılır (uydurma yok).
    """
    done: list[str] = []
    if icdb is None:
        return done
    for comp in board.components.values():
        if classify.is_ic(comp) or comp.function:
            continue
        key = classify.part_key(comp)
        if not key:
            continue
        rec = icdb.get(key)
        if rec is None or not (rec.get("summary") or rec.get("how_it_works")):
            continue
        from .knowledge.icdb import ICDatabase
        info = ICDatabase.to_info(rec)
        board.ic_knowledge.setdefault(key, info)
        comp.function = info.get("summary") \
            or info["how_it_works"].split("\n")[0]
        done.append(comp.refdes)
    return done


def explain_circuits(board: Board, llm) -> list[str]:
    """Entegre içeren her fonksiyonel bloğa, çıkarılmış gerçeklere dayanan kısa
    bir açıklama (``Circuit.explanation``) yazar. LLM yoksa/erişilemezse atlar —
    uydurma yapılmaz; model yalnızca verilen gerçekleri yorumlar.
    """
    explained: list[str] = []
    if not llm or not llm.available():
        return explained
    system = ("Sen bir elektronik mühendisisin. SADECE verilen gerçekleri "
              "(entegreler, güç rail’leri, arayüzler, roller) kullanarak bu devre "
              "bloğunun ne işe yaradığını 2-3 cümlede açıkla. Verilmeyen bilgiyi "
              "UYDURMA. Türkçe ve teknik yaz.")
    isler = []
    for circ in board.circuits:
        facts = funcblocks_mod.block_facts(board, circ)
        # yalnız entegre içeren blokları açıkla (pasif ağlar zaten rol metniyle
        # yeterince anlaşılır; LLM çağrısını da sınırlar)
        if not facts["ics"]:
            continue
        isler.append((circ, funcblocks_mod.facts_to_prompt(facts)
                      + "\n\nBu devre bloğu ne işe yarar?"))
    # bloklar PARALEL sorulur (generate_many); boş dönenler bir kez daha
    cevaplar: list = [None] * len(isler)
    for _attempt in range(2):
        bekleyen = [i for i, c in enumerate(cevaplar) if not c]
        if not bekleyen or not llm.available():
            break
        if hasattr(llm, "generate_many"):
            # yanıt uzunluğu SINIRLANMAZ (önceki davranış): açıklama kırpılmasın
            sonuc = llm.generate_many([{"prompt": isler[i][1], "system": system}
                                       for i in bekleyen])
        else:
            sonuc = [llm.generate(isler[i][1], system=system) for i in bekleyen]
        for i, c in zip(bekleyen, sonuc):
            cevaplar[i] = c
    for (circ, _p), answer in zip(isler, cevaplar):
        if answer:
            circ.explanation = answer.strip()
            circ.source = circ.source or "llm"
            explained.append(circ.name)
    return explained


def analyze(board: Board) -> Board:
    """Ayrıştırılmış kartın TÜM analiz katmanlarını sırayla çalıştırır.

    Sıra önemlidir (ör. blok tipleri güç ağacı ve bus'lardan sonra kurulur).
    Bu dizi **tek yerde** durmalıdır: doğrulayıcı, JSON'da hesaplanabilir ama
    boş kalan her bölümü eksik sayar; adım listesini kopyalayan bir çağrı yeri
    yeni analiz modülü eklendiğinde sessizce geride kalır.
    """
    classify.annotate_types(board)
    partvalue_mod.fill_missing_values(board)  # boş değeri parça no'dan çıkar
    circuits_mod.annotate_net_classes(board)  # net adından sınıf (1. kademe)
    pintypes_mod.fill_pin_types(board)        # pin künyesi + elektriksel tip
    # Entegre pin künyesinden net sınıfı düzeltmesi (2. kademe). Gruplama ve
    # buses/erc/critical/jtag hepsi net sınıfını okur → bu adım ONLARDAN ÖNCE
    # gelmelidir, yoksa adı anlamsız netler ("N$117") hiçbirine girmez.
    icsignals_mod.review_signals(board)
    # Devre blokları İŞLEVE göre kurulur (pcbai/bloklama.py) — güç ağacı,
    # roller, transistör/op-amp katları gerektiği için aşağıda, katlardan sonra
    hazir_bloklar = bool(board.circuits)   # JSON'dan yüklenmiş kartın grupları korunur
    shorts_mod.analyze_shorts(board)   # 0 Ω köprüler → elektriksel düğümler
    power_mod.build_power_tree(board)
    topology_mod.annotate_roles(board)
    critical_mod.analyze_critical(board)  # sonlandırma/reset/saat/strap/koruma
    buses_mod.analyze_buses(board)
    signalchain_mod.analyze_signal_chains(board)  # uçtan uca sinyal yolları
    jtag_mod.analyze_jtag(board)            # JTAG sinyalleri + zincir
    xjtag_mod.build_access_map(board)       # tarayıcı pin → hedef IC/transistör
    from . import bsdl as bsdl_mod
    from . import jtag_analiz as jtag_analiz_mod
    bsdl_mod.kart_icin_yukle(board)              # OPSİYONEL: BSDL klasörü varsa
    jtag_analiz_mod.analyze_jtag_analiz(board)   # yetenek, zincir denetimi, kapsam
    erc_mod.run_checks(board)
    simulate_mod.run_simulation(board)
    electrical_mod.analyze_electrical(board)   # V/mA verisiyle elektriksel analiz
    # sayısal sonuçların toplandığı son adım: net gerilimi/akımı, ray statik
    # yükü, direnç gücü ↔ kılıf sınırı (simülasyon çözümünden türer)
    netvalues_mod.annotate_net_values(board)
    # op-amp/karşılaştırıcı katları: geri besleme yolundan yapılandırma +
    # kazanç/kesim frekansı/eşik (IN+ referansı için net gerilimi gerekir →
    # net_values'tan SONRA)
    opamp_mod.analyze_opamps(board)
    # transistör katları: anahtar / yükselteç / izleyici / seviye çevirici
    transistor_mod.analyze_transistors(board)
    # eleman analizi: her R/C/L/FB/diyot/zener/LED/TVS/BJT/MOSFET/trafo/kristal
    # için çalışma noktası, değer payları ve hesap satırları
    from . import eleman as eleman_mod
    eleman_mod.analyze_elemanlar(board)
    # tolerans / en kötü durum: FB çıkışı, eşikler, referans, kazanç, RC
    from . import tolerans as tolerans_mod
    tolerans_mod.analyze_tolerans(board)
    # sistem analizi: termal, güç sıralaması, seviye haritası, saat ağacı,
    # yapılandırma pinleri, konnektör pinout, BOM tutarlılığı
    from . import sistem as sistem_mod
    sistem_mod.analyze_sistem(board)
    # işlevsel bloklama: çekirdek (entegre / transistör katı / güç girişi /
    # hat) + rol, kat, bölücü, özel net, çekme, ray kurallarıyla atama
    if not hazir_bloklar:
        from . import bloklama as bloklama_mod
        bloklama_mod.build(board)
    # blok tipleri EN SON: güç ağacı, bus'lar, sinyal gözden geçirmesi ve
    # op-amp katlarının hepsi blok gerekçesine/detaylarına giriyor
    funcblocks_mod.annotate_blocks(board)
    # her op-amp/transistör katı ayrı, simülasyona hazır blok (ltsim girdisi);
    # funcblocks'tan SONRA — o adım blokların block_type'ını yeniden yazar
    simblocks_mod.build_sim_blocks(board)
    # Arıza etki analizi (debug) board JSON'una GİRMEZ: üçüncü JSON'dur
    # (debug_<isim>.json, pcbai/debug_json.py) ve board JSON'undan üretilir.
    # tasarım doğrulama EN SONDA: ERC, elektriksel analiz ve veri sayfası
    # hesaplı tasarım bulgularını da toplar
    from . import tasarim_dogrulama as tasarim_mod
    tasarim_mod.analyze_tasarim(board)
    # kart dosyası EN SON: parça dosyaları, doğrulanmış raylar, devre
    # iddiaları, veri kalitesi ve kart özeti — bütün bölümleri birleştirir
    from . import kart_dosyasi as kart_dosyasi_mod
    kart_dosyasi_mod.analyze_kart_dosyasi(board)
    return board


def build_debug(board_json: dict, llm_kullan: bool = True, model: str | None = None) -> dict:
    """Üçüncü JSON (debug): board JSON'undan arıza senaryoları + onarım.

    ``llm_kullan`` ve ayar (``llm_debug_anlatim``) açıksa, hızlı mod değilse
    LLM senaryolara debug anlatımı ekler (uydurma denetimli)."""
    from . import debug_json
    cfg = config_mod.load()
    llm = None
    if llm_kullan and cfg.get("llm_debug_anlatim", True) and not cfg.get("llm_hizli_mod") \
            and cfg.get("api_base_url"):
        try:
            llm = make_llm_client(model=model)
        except Exception:  # noqa: BLE001
            llm = None
    return debug_json.build_debug_json(board_json, llm, cfg.get("llm_debug_kapsam", "onemli"),
                                       sure_s=float(cfg.get("llm_debug_sure_s") or 0) or None)


def debug_guvenli(board_json: dict, llm_kullan: bool = True, model: str | None = None) -> dict:
    """build_debug; beklenmedik hata olursa ayrıntıyı log dosyasına yazar ve
    nedenini taşıyan bir debug kaydı döndürür (arayüz hatayı gösterebilsin)."""
    try:
        return build_debug(board_json, llm_kullan=llm_kullan, model=model)
    except Exception as e:  # noqa: BLE001
        import traceback
        log = hata_logu("debug JSON üretimi", traceback.format_exc())
        return {"debug": {"llm": {"kullanildi": False}}, "parcalar": [],
                "uretim_hatasi": f"{type(e).__name__}: {e}"[:400], "log": log}


def hata_logu(baslik: str, ayrinti: str) -> str:
    """~/.pcbai/pcbai_hata.log dosyasına ekler; dosya yolunu döndürür."""
    from datetime import datetime
    yol = os.path.join(os.path.expanduser("~"), ".pcbai", "pcbai_hata.log")
    try:
        os.makedirs(os.path.dirname(yol), exist_ok=True)
        with open(yol, "a", encoding="utf-8") as fh:
            fh.write(f"\n===== {datetime.now().isoformat(timespec='seconds')} — {baslik}\n{ayrinti}\n")
    except OSError:
        pass
    return yol


def process(paths: list[str], out_dir: str, board_name: str | None = None,
            datasheet_dir: str | None = None, enrich: bool = True,
            model: str | None = None) -> dict:
    """Uçtan uca: girdi → üç JSON dosyası (netlist, board, debug). Sonuç
    özeti döner. Debug JSON board JSON'undan üretilir."""
    board = analyze(parse_inputs(paths, board_name))

    enrich_report = None
    if enrich:
        enrich_report = enrich_knowledge(board, datasheet_dir, model)

    os.makedirs(out_dir, exist_ok=True)
    board_json = build_board_json(board)
    # netlist_<isim>.json: yalnız netlist+BOM (devre analizi bölümleri YOK) —
    # board dosyası analiz katmanlarıyla çok büyüyebiliyor.
    netlist_json = build_netlist_json(board)
    # ics artık DOSYAYA yazılmaz; sayım için bellekte üretilir.
    ic_count = build_ics_json(board)["ic_count"]

    board_path = os.path.join(out_dir, f"board_{board.name}.json")
    netlist_path = os.path.join(out_dir, f"netlist_{board.name}.json")
    # encoding açıkça UTF-8: ensure_ascii=False ile "→", "Ω" gibi karakterler
    # yazılır; Windows'un yerel kod sayfası (cp1254) bunları kodlayamaz, yazım
    # yarıda çöker ve geriye okunamayan YARIM bir JSON kalır.
    # Mühür: içeriğin özeti dosyaya konur → elle yapılan değişikliği
    # doğrulama yakalar (bkz. pcbai/muhur.py).
    muhur.json_yaz(board_path, board_json)
    muhur.json_yaz(netlist_path, netlist_json)
    # debug_<isim>.json: board JSON'undan (yazılan, mühürlü haliyle) üretilir
    debug_doc = debug_guvenli(board_json, llm_kullan=enrich, model=model)
    debug_path = os.path.join(out_dir, f"debug_{board.name}.json")
    if debug_doc.get("uretim_hatasi"):
        board.warnings.append(f"Debug JSON üretilemedi: {debug_doc['uretim_hatasi']} "
                              f"(ayrıntı: {debug_doc.get('log')})")
        debug_path = None
    else:
        muhur.json_yaz(debug_path, debug_doc)

    return {
        "board_name": board.name,
        "stats": board.stats(),
        "ic_count": ic_count,
        "board_json": board_path,
        "netlist_json": netlist_path,
        "debug_json": debug_path,
        "debug_llm": (debug_doc.get("debug") or {}).get("llm"),
        "debug_hata": debug_doc.get("uretim_hatasi"),
        "debug_atlanan": len(debug_doc.get("hatalar") or []),
        "enrich": enrich_report,
        "warnings": board.warnings,
    }
