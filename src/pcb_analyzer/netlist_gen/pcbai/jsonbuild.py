"""Karta-özel JSON üretimi (yol haritası Bölüm 4 + 4.1).

İki çıktı:
- board_<isim>.json   : tam (components + nets + circuits + devre analizi)
- netlist_<isim>.json : yalnız netlist + BOM (parça, bacak, net) — analiz yok

``build_ics_json`` (entegre alt kümesi) hâlâ vardır ama artık DOSYAYA
YAZILMAZ; arayüzdeki entegre tablosu ve doğrulama için bellekte üretilir.

ÖNEMLİ: her iki çıktı da board'un ALT KÜMESİDİR; ayrı doğruluk kaynağı değil.
Hepsi tek modelden türetilir → asla çelişmezler.
"""
from __future__ import annotations

from datetime import datetime, timezone

from . import netvalues
from .classify import is_ic
from .knowledge.simparams import with_sim_numbers_all
from .model import Board, Circuit, Component, Net, Pin

SCHEMA_VERSION = "1.0"


def _iso_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _uretim_kimligi() -> str:
    from .surum import uretim_kimligi
    return uretim_kimligi()


def _pcbai_version() -> str:
    from . import __version__
    return __version__


# Bu anahtarlar değer boş olsa bile HER ZAMAN yazılır (şema/okuyucu bekliyor).
_ALWAYS = {"refdes", "pin", "pins", "populated", "pin_count", "key_pins",
           "connected_nets", "knowledge_source", "confidence"}


def _prune(entry: dict) -> dict:
    """Boş (None / "" / {} / []) alanları JSON'dan düşürür.

    Altium/Mentor/Telesis netlist'lerinde pin adı, sayfa, üretici gibi alanlar
    kaynakta HİÇ yoktur; bunları ``null`` olarak yazmak dosyayı şişirir ve
    "veri var ama boş" izlenimi verir. Yalnız KiCad'in taşıdığı alanlar da
    aynı kapsamdadır. ``_ALWAYS`` listesindekiler istisnadır.
    """
    return {k: v for k, v in entry.items()
            if k in _ALWAYS or v not in (None, "", {}, [])}


def _knowledge_for(board: Board, comp: Component) -> dict:
    """Parçanın IC bilgi kaydı — anahtar BOM'daki üretici parça numarası.

    BOM verilmişken üretici PN'i olmayan entegrede bilgi ARANMAZ; kurum içi
    parça numarası ya da ``value`` yedek anahtar değildir (bkz.
    ``classify.ic_db_key``). BOM yoksa eski sıraya düşülür — KiCad'de parça
    numarası ``value`` alanındadır.
    """
    from .classify import ic_db_key
    know = board.ic_knowledge.get(ic_db_key(comp, board.have_bom) or "") or {}
    if not know and not board.have_bom:
        know = (board.ic_knowledge.get(comp.part_number or "")
                or board.ic_knowledge.get(comp.value or "") or {})
    return know


def _pin_role(pintype: str | None, net_class: str | None) -> str:
    if pintype:
        pt = pintype.lower()
        if "power" in pt:
            return "power"
        if pt in ("input", "in"):
            return "input"
        if pt in ("output", "out"):
            return "output"
        if "bidir" in pt:
            return "bidirectional"
    if net_class == "ground":
        return "ground"
    if net_class == "power":
        return "power"
    return "gpio"


# board.analysis içindeki GİRDİ anahtarları (türetilmiş değil): sıfırdan yeniden
# analizde (pipeline.enrich_knowledge, doğrulayıcı K4) bunlar KORUNUR.
GIRDI_ANALIZ = ("bsdl", "baglantisiz_pinler", "guc_sembolu_takma")


def turetilmisi_sifirla(board: Board) -> Board:
    """Türetilmiş her şeyi siler (sıfırdan analiz için); girdileri korur.

    Net sınıfları ve roller de silinir: ``annotate_net_classes`` yalnız BOŞ
    sınıfı doldurur, taşınan eski sınıf yeni kuralları gölgeler ve ikinci tur
    farklı sonuç verir. Tek kaynak: pipeline, doğrulayıcı (K4) ve CLI'nın
    board_*.json yolu bunu çağırır."""
    board.analysis = {k: board.analysis[k] for k in GIRDI_ANALIZ if k in board.analysis}
    board.circuits = []
    for comp in board.components.values():
        comp.role = None
    for net in board.nets.values():
        net.net_class = None
    return board


# circuit_analysis dizini: anahtar → üst düzey bölüm adı
CIRCUIT_ANALYSIS_DIZINI = {
    "power_tree": "power_tree", "shorts": "shorts", "critical": "critical",
    "signal_chains": "signal_chains", "topologies": "topology", "buses": "buses",
    "func_blocks": "func_blocks", "jtag": "jtag", "xjtag": "xjtag",
    "design_checks": "design_checks", "simulation": "simulation",
    "electrical": "electrical", "net_values": "net_values",
    "signal_review": "signal_review", "opamps": "opamps", "transistors": "transistors",
}


def circuit_analysis_bolumu(board_json: dict, anahtar: str):
    """``circuit_analysis.<anahtar>`` içeriği — yeni dizin biçimi ("$.bolum")
    ve eski kopya biçimi için aynı sonucu verir."""
    ca = board_json.get("circuit_analysis") or {}
    v = ca.get(anahtar)
    if isinstance(v, str) and v.startswith("$."):
        return board_json.get(v[2:])
    if v is None:
        return board_json.get(CIRCUIT_ANALYSIS_DIZINI.get(anahtar, anahtar))
    return v

def build_board_json(board: Board) -> dict:
    # devre analizinin SAYISAL sonuçları: netin gerilimi net kaydında, pinin
    # gerilimi pin kaydında, pasifin çalışma noktası parça kaydında görünsün
    # (ayrıntı/kaynak yine net_values + simulation bölümlerinde durur)
    net_values = (board.analysis.get("net_values") or {}).get("by_net") or {}
    volts = {n: e["voltage"] for n, e in net_values.items()
             if isinstance(e, dict) and e.get("voltage") is not None}
    # Çözülmüş ray gerilimleri (power_tree): sayısal analiz o neti çözmemiş
    # olsa bile rayın kaç volt olduğu bilinir. Bunlar JSON'a yazılmazsa
    # kartı okuyan simülasyon üreteci raya kaynak koyamaz ve bütün düğümler
    # sıfır çıkar; devre analizi de aynı sayıyı zaten kullanıyor.
    rails = {r["net"]: r for r in (board.analysis.get("power_tree") or {}).get("rails") or []
             if isinstance(r, dict) and isinstance(r.get("voltage"), (int, float))}
    for name, rail in rails.items():
        volts.setdefault(name, rail["voltage"])
    # gerilimin NASIL bulunduğu: "toprak" / "ray-adı" / "düğüm-analizi" /
    # "güç-ağacı". 0.0 V'un ölçülmüş bir gerçek mi yoksa statik DC modelinin
    # sonucu mu olduğu ancak bununla anlaşılır.
    v_src = {n: e["source"] for n, e in net_values.items()
             if isinstance(e, dict) and e.get("source")}
    for name, rail in rails.items():
        v_src.setdefault(name, rail.get("voltage_source") or "güç-ağacı")
    ops = netvalues.component_op_map(board)

    components = []
    for refdes in sorted(board.components):
        comp = board.components[refdes]
        know = _knowledge_for(board, comp)
        entry = {
            "refdes": comp.refdes,
            "part_number": comp.part_number,
            "manufacturer_pn": comp.manufacturer_pn,
            "type": comp.type,
            "value": comp.value,
            "manufacturer": comp.manufacturer,
            "sheet": comp.sheet,
            "description": comp.description,
            # BİLGİ KATMANI (IC veritabanından; anahtar = BOM üretici PN):
            #   function     kısa tanım — "ne bu parça?"
            #   intended_use ana kullanım amacı — "niye bu kartta?"
            #   how_it_works devrede ne yapar / nasıl çalışır (uzun anlatı)
            #   key_specs    teknik özellikler (paket, besleme, akım, sıcaklık…)
            # Dördü aynı kaydın ayrı bölümleridir; tek alana sıkıştırılırsa
            # hangisinin nereden geldiği kaybolur.
            "function": comp.function,
            "intended_use": know.get("intended_use"),
            "how_it_works": know.get("how_it_works"),
            "key_specs": know.get("key_specs"),
            # komponent seviyesi devre analizi bulgusu (deterministik). Eski
            # sürümler aynı metni "analysis" adıyla bir kez daha yazıyordu;
            # tekrar kaldırıldı (okuyucular "role"ü kullanır).
            "role": comp.role,
            "populated": comp.populated,
            "dnp_note": comp.dnp_note,
            "datasheet_ref": comp.extra.get("datasheet_ref"),
            # değerin kaynağı (ör. "mpn:manufacturer_pn": değer parça
            # numarasından çözüldü) ve BOM'da bulunup bulunmadığı — veri
            # kalitesi raporu bunlara dayanır, JSON'dan geri kurulumda korunur
            "value_source": comp.extra.get("value_source"),
            "in_bom": comp.extra.get("in_bom"),
            # kütüphane adı biçimli ham değer ('C_1u_16V_0402' → value '1u');
            # gerilim/tolerans gibi kısaltmada düşen bilgi buradan okunur
            "ham_deger": comp.extra.get("ham_deger"),
            # Kılıf (footprint) BOŞSA anahtar hiç yazılmaz: ODB++/netlist çoğu
            # zaman kılıf vermez ve "footprint": null satırları JSON'u şişirir.
            "footprint": comp.footprint,
            # çalışma noktası (pasifler): uç gerilimleri, düşüm, akım, güç ve
            # varsa kılıf güç sınırıyla karşılaştırma — devre analizi sayıları
            "operating_point": ops.get(refdes),
            # pin bölümü — İKİ AYRI KATMAN yan yana durur:
            #   KART GERÇEĞİ : net, voltage (+ voltage_source = nasıl bulundu)
            #   VERİ SAYFASI : name, pintype, function, electrical, connection
            # "electrical" pinin SINIRIDIR ("+2.7V ile +5.5V DC"), "voltage" ise
            # bu karttaki statik DC beklentisidir; biri ötekini doğrulamaz —
            # ikisinin çelişmesi tasarım bulgusudur, veri hatası değil.
            "pins": [
                _prune({"pin": p.pin, "name": p.name, "net": p.net,
                        "pintype": p.pintype, "function": p.function,
                        "electrical": p.electrical, "connection": p.connection,
                        "voltage": volts.get(p.net) if p.net else None,
                        "voltage_source": (v_src.get(p.net) if p.net and
                                           volts.get(p.net) is not None
                                           else None)})
                for p in comp.pins
            ],
        }
        components.append(_prune(entry))

    nets = []
    for name in sorted(board.nets):
        net = board.nets[name]
        val = net_values.get(name) or {}
        entry = {"name": net.name, "class": net.net_class}
        # sayısal devre analizi sonucu (net_values bölümünden): gerilim +
        # nasıl bulunduğu, netten akan/nete gelen akım, güç. Hesaplanmayan
        # alan hiç yazılmaz — "null" satırları dosyayı şişirir.
        for key, src in (("voltage", "voltage"), ("voltage_source", "source"),
                         ("i_out_ma", "i_out_ma"), ("i_in_ma", "i_in_ma"),
                         ("p_out_mw", "p_out_mw")):
            if val.get(src) is not None:
                entry[key] = val[src]
        # sayısal analiz bu neti çözmediyse ama net bir güç rayıysa, rayın
        # çözülmüş gerilimi yazılır (kaynağı da: ad / regülatör / entegre)
        if entry.get("voltage") is None and name in rails:
            entry["voltage"] = rails[name]["voltage"]
            entry["voltage_source"] = rails[name].get("voltage_source") or "güç-ağacı"
            entry["is_power_rail"] = True
        elif name in rails:
            entry["is_power_rail"] = True
        entry["connections"] = [{"refdes": r, "pin": p}
                                for r, p in net.connections]
        nets.append(entry)

    circuits = [
        {
            "name": c.name,
            "members": c.members,
            "nets": c.nets,
            "summary": c.summary,
            "source": c.source,
            "block_type": c.block_type,
            "evidence": c.evidence,
            "explanation": c.explanation,
            "details": c.details,
        }
        for c in board.circuits
    ]

    return {
        "board": {
            "name": board.name,
            "source_files": board.source_files,
            "source_dirs": board.source_dirs,
            "generated_at": _iso_now(),
            "schema_version": SCHEMA_VERSION,
            # ÜRETEN SÜRÜM. Şema sürümü alanların ADINI, bu ise analizin
            # KURALLARINI damgalar. Doğrulayıcı JSON'u yeniden hesaplayıp
            # karşılaştırdığı için, JSON eski bir sürümle üretilmişse kurallar
            # değişmiş olabilir ve onlarca sahte "fark" çıkar. Damga sayesinde
            # bu durum TEK bir bulguyla "bayat JSON" olarak bildirilir.
            "generator_version": _pcbai_version(),
            # ÜRETİM KİMLİĞİ: sürüm + kodun parmak izi (bkz. pcbai/surum.py).
            # Sürüm numarası elle artırılmadığı için bayat JSON'u bu ayırt eder.
            "generator_build": _uretim_kimligi(),
            # BOM verildi mi? Entegrede bilgi arama anahtarını (üretici PN)
            # belirler; JSON'dan kart yeniden kurulurken de gerekir.
            "have_bom": board.have_bom,
            "stats": board.stats(),
        },
        # KART ÖZETİ ve VERİ KALİTESİ en üstte: dosyayı açan önce kartı ve
        # verinin ne kadar eksiksiz olduğunu görür (deterministik, atıflı)
        "kart_ozeti": board.analysis.get("kart_ozeti"),
        "veri_kalitesi": board.analysis.get("veri_kalitesi"),
        "dogrulanmis_raylar": board.analysis.get("dogrulanmis_raylar"),
        "components": components,
        "nets": nets,
        "circuits": circuits,
        "power_tree": board.analysis.get("power_tree"),
        "shorts": board.analysis.get("shorts"),
        "critical": board.analysis.get("critical"),
        "signal_chains": board.analysis.get("signal_chains"),
        "topology": board.analysis.get("topology"),
        "buses": board.analysis.get("buses"),
        "func_blocks": board.analysis.get("func_blocks"),
        "jtag": board.analysis.get("jtag"),
        "xjtag": board.analysis.get("xjtag"),
        "design_checks": board.analysis.get("design_checks"),
        "simulation": board.analysis.get("simulation"),
        # elektriksel analiz (Faz 8): besleme gerilim uyumu, ray akım bütçesi,
        # pin seviyesi sınırlar — IC veritabanındaki V/mA verisinden
        "electrical": board.analysis.get("electrical"),
        # sayısal sonuçlar (Faz 9): net gerilimi/akımı, ray statik yükü,
        # direnç gücü ↔ kılıf sınırı
        "net_values": board.analysis.get("net_values"),
        # entegre pin künyesinden sinyal gözden geçirmesi (Faz 9a): net
        # adından anlaşılmayan sinyaller, çelişkiler, bağlanmamış uçlar
        "signal_review": board.analysis.get("signal_review"),
        # op-amp/karşılaştırıcı katları (Faz 10): geri besleme yolundan
        # yapılandırma + kazanç / kesim frekansı / eşik gerilimi
        "opamps": board.analysis.get("opamps"),
        # transistör katları (Faz 11): anahtar/yükselteç/izleyici,
        # çalışma noktası ve doyum için gereken hFE
        "transistors": board.analysis.get("transistors"),
        # arıza etki analizi (debug) burada DEĞİL: üçüncü JSON
        # debug_<isim>.json (pcbai/debug_json.py) board JSON'undan üretilir
        # JTAG/boundary-scan: cihaz yeteneği, zincir denetimi, test kapsamı
        "jtag_analiz": board.analysis.get("jtag_analiz"),
        # tasarım doğrulama: pin bağlantıları veri sayfasına göre, seviye
        # uyumu, kondansatör gerilimi + ERC/elektriksel/datasheet bulguları
        "tasarim_dogrulama": board.analysis.get("tasarim_dogrulama"),
        # işlevsel bloklama: blok çekirdekleri ve her elemanın atanma gerekçesi
        "bloklama": board.analysis.get("bloklama"),
        # eleman analizi: her pasif/ayrık elemanın çalışma noktası, değer payları, hesapları
        "eleman_analizi": board.analysis.get("eleman_analizi"),
        # tolerans / en kötü durum analizi
        "tolerans": board.analysis.get("tolerans"),
        # sistem analizi: termal, güç sıralaması, seviye haritası, saat ağacı,
        # yapılandırma pinleri, konnektör pinout, BOM tutarlılığı
        "sistem_analizi": board.analysis.get("sistem_analizi"),
        # devre iddiaları: regülatör/op-amp/transistör katları, toplama düğümleri
        # (süperpozisyon), korumalı girişler — atıfları kodla denetlenmiş
        "devre_iddialari": board.analysis.get("devre_iddialari"),
        # parça dosyaları: her parça için blok, görev, pinlerde karttaki bağlantı,
        # özellikler, çalışma noktası, hesaplar, çalışma sınırları (kodla
        # karşılaştırılmış), beklenen DC ölçümler, bulgular — tek yerde
        "parca_dosyalari": board.analysis.get("parca_dosyalari"),
        # LLM tasarım değerlendirmesi (EK; deterministik değildir, doğrulayıcı
        # yeniden hesaplamaz — veri sayfası alıntısı denetlenmiş bulgular)
        "tasarim_llm": board.analysis.get("tasarim_llm"),
        # kullanılan BSDL bilgisi (opsiyonel; doğrulayıcı yeniden hesapta bunu kullanır)
        "bsdl": board.analysis.get("bsdl"),
        # KiCad 'unconnected-(...)' netlerinden ayrıştırmada çıkarılan pinler
        # (girdi_duzelt). Türetilmiş değil GİRDİDİR: pin.net artık boş olduğundan
        # JSON'dan geri kurulamaz; taşınmazsa yeniden hesapta 'bağlanmamış
        # besleme pini' bulguları kaybolur ve doğrulayıcı sahte fark bildirir.
        "baglantisiz_pinler": board.analysis.get("baglantisiz_pinler"),
        # toplu devre analizi dizini: eski sürümler 16 bölümün tam KOPYASINI
        # burada tutuyordu (dosyanın ~%16'sı). Artık her anahtar üst düzey
        # bölümün JSON yolunu gösterir; içerik tek yerde durur.
        "circuit_analysis": {k: f"$.{v}" for k, v in CIRCUIT_ANALYSIS_DIZINI.items()
                             if board.analysis.get(v) is not None},
        # ic-db kayıtlarının metnindeki op-amp/LDO sayıları electrical altına
        # yapılandırılmış alan olarak da yazılır (LTspice-Sim-Generator girdisi)
        "ic_knowledge": with_sim_numbers_all(board.ic_knowledge),
        "warnings": board.warnings,
    }


def board_from_json(board_json: dict) -> Board:
    """``build_board_json`` çıktısından ``Board`` modelini geri kurar.

    Veritabanından yüklenen bir kartın graf/trace/chatbot gibi canlı özelliklerini
    yeniden kullanabilmek için gerekir. board_json tüm komponent/pin/net bilgisini
    içerdiğinden tam (kayıpsız) yeniden kurulum mümkündür.
    """
    meta = board_json.get("board", {})
    board = Board(name=meta.get("name", "board"),
                  source_files=meta.get("source_files", []) or [],
                  source_dirs=meta.get("source_dirs", []) or [],
                  # BOM verilip verilmediği entegrede bilgi ARAMA ANAHTARINI
                  # belirler (üretici PN mi, yoksa eski yedek sıra mı). JSON'da
                  # taşınmazsa yeniden kurulan kart farklı kayıt bulur ve K3
                  # round-trip denetimi sahte fark bildirir.
                  have_bom=bool(meta.get("have_bom", False)))
    board.warnings = board_json.get("warnings", []) or []
    board.ic_knowledge = board_json.get("ic_knowledge", {}) or {}
    if board_json.get("power_tree"):
        board.analysis["power_tree"] = board_json["power_tree"]
    if board_json.get("topology"):
        board.analysis["topology"] = board_json["topology"]
    if board_json.get("buses"):
        board.analysis["buses"] = board_json["buses"]
    if board_json.get("design_checks"):
        board.analysis["design_checks"] = board_json["design_checks"]
    if board_json.get("simulation"):
        board.analysis["simulation"] = board_json["simulation"]
    if board_json.get("electrical"):
        board.analysis["electrical"] = board_json["electrical"]
    if board_json.get("net_values"):
        board.analysis["net_values"] = board_json["net_values"]
    if board_json.get("signal_review"):
        board.analysis["signal_review"] = board_json["signal_review"]
    if board_json.get("opamps"):
        board.analysis["opamps"] = board_json["opamps"]
    if board_json.get("transistors"):
        board.analysis["transistors"] = board_json["transistors"]
    if board_json.get("shorts"):
        board.analysis["shorts"] = board_json["shorts"]
    if board_json.get("critical"):
        board.analysis["critical"] = board_json["critical"]
    if board_json.get("signal_chains"):
        board.analysis["signal_chains"] = board_json["signal_chains"]

    for cj in board_json.get("components", []):
        comp = Component(
            refdes=cj["refdes"], part_number=cj.get("part_number"),
            manufacturer_pn=cj.get("manufacturer_pn"),
            type=cj.get("type"), value=cj.get("value"),
            footprint=cj.get("footprint"), manufacturer=cj.get("manufacturer"),
            sheet=cj.get("sheet"), description=cj.get("description"),
            function=cj.get("function"), role=cj.get("role"),
            populated=cj.get("populated", True),
            dnp_note=cj.get("dnp_note"),
        )
        for k in ("datasheet_ref", "value_source", "in_bom", "ham_deger"):
            if cj.get(k):
                comp.extra[k] = cj[k]
        for pj in cj.get("pins", []):
            comp.pins.append(Pin(refdes=cj["refdes"], pin=pj["pin"],
                                 name=pj.get("name"), net=pj.get("net"),
                                 pintype=pj.get("pintype"),
                                 function=pj.get("function"),
                                 electrical=pj.get("electrical"),
                                 connection=pj.get("connection")))
        board.components[comp.refdes] = comp

    for nj in board_json.get("nets", []):
        net = Net(name=nj["name"], net_class=nj.get("class"))
        for conn in nj.get("connections", []):
            net.add(conn["refdes"], conn["pin"])
        board.nets[net.name] = net

    for cj in board_json.get("circuits", []):
        board.circuits.append(Circuit(
            name=cj["name"], members=cj.get("members", []),
            nets=cj.get("nets", []), summary=cj.get("summary"),
            source=cj.get("source"), block_type=cj.get("block_type"),
            evidence=cj.get("evidence"), explanation=cj.get("explanation"),
            details=cj.get("details")))

    # analiz bölümlerini geri yükle (func_blocks/jtag dahil)
    if board_json.get("func_blocks"):
        board.analysis["func_blocks"] = board_json["func_blocks"]
    if board_json.get("jtag"):
        board.analysis["jtag"] = board_json["jtag"]
    if board_json.get("xjtag"):
        board.analysis["xjtag"] = board_json["xjtag"]
    if board_json.get("fault_analysis"):
        board.analysis["fault_analysis"] = board_json["fault_analysis"]
    if board_json.get("jtag_analiz"):
        board.analysis["jtag_analiz"] = board_json["jtag_analiz"]
    if board_json.get("sistem_analizi"):
        board.analysis["sistem_analizi"] = board_json["sistem_analizi"]
    for k in ("kart_ozeti", "veri_kalitesi", "dogrulanmis_raylar", "devre_iddialari",
              "parca_dosyalari"):
        if board_json.get(k) is not None:
            board.analysis[k] = board_json[k]
    if board_json.get("tolerans"):
        board.analysis["tolerans"] = board_json["tolerans"]
    if board_json.get("eleman_analizi"):
        board.analysis["eleman_analizi"] = board_json["eleman_analizi"]
    if board_json.get("bloklama"):
        board.analysis["bloklama"] = board_json["bloklama"]
    if board_json.get("tasarim_dogrulama"):
        board.analysis["tasarim_dogrulama"] = board_json["tasarim_dogrulama"]
    if board_json.get("tasarim_llm"):
        board.analysis["tasarim_llm"] = board_json["tasarim_llm"]
    if board_json.get("bsdl") is not None:
        board.analysis["bsdl"] = board_json["bsdl"]
        board._bsdl_jsondan = True     # yeniden hesapta dosyalar değil bu kayıt
    if board_json.get("baglantisiz_pinler"):
        board.analysis["baglantisiz_pinler"] = board_json["baglantisiz_pinler"]

    return board


# netlist JSON'a giren komponent alanları — YALNIZ netlist/BOM kaynaklı olanlar.
# ``role``/``analysis`` (topoloji) ve ``function`` (LLM) buraya GİRMEZ; onlar
# board_<isim>.json'daki analiz katmanına aittir.
_NETLIST_COMP_FIELDS = ("refdes", "part_number", "manufacturer_pn", "type",
                        "value", "manufacturer", "sheet", "description",
                        "footprint", "populated", "dnp_note", "pins")
# pin sözlüğünde netlist'e giren alanlar — ``function`` (pinin görevi) bilgi
# katmanından, ``voltage`` devre analizinden gelir; ikisi de netlist kaynağında
# yoktur → board JSON'da kalır.
_NETLIST_PIN_FIELDS = ("pin", "name", "net", "pintype")
# net sözlüğünde netlist'e giren alanlar — gerilim/akım devre analizi sonucudur
_NETLIST_NET_FIELDS = ("name", "class", "connections")


def netlist_from_board_json(board_json: dict) -> dict:
    """Hazır ``board_<isim>.json`` sözlüğünden netlist alt kümesini keser.

    Board nesnesi gerektirmez → kayıtlı bir JSON'dan da üretilebilir.
    """
    components = []
    for comp in board_json.get("components") or []:
        if not isinstance(comp, dict):
            continue
        entry = {k: v for k, v in comp.items() if k in _NETLIST_COMP_FIELDS}
        if entry.get("pins"):
            entry["pins"] = [
                {k: v for k, v in p.items() if k in _NETLIST_PIN_FIELDS}
                for p in entry["pins"] if isinstance(p, dict)
            ]
        components.append(entry)
    nets = [{k: v for k, v in n.items() if k in _NETLIST_NET_FIELDS}
            for n in board_json.get("nets") or [] if isinstance(n, dict)]
    return {
        "board": board_json.get("board") or {},
        "components": components,
        "nets": nets,
        "warnings": board_json.get("warnings") or [],
    }


def build_netlist_json(board: Board) -> dict:
    """Yalnız netlist + BOM bilgisini içeren hafif JSON.

    ``board_<isim>.json`` devre analizi bölümleriyle (bloklar, güç ağacı,
    sinyal zincirleri, ERC, simülasyon…) hızla büyür. Bu dosya o bölümlerin
    HİÇBİRİNİ içermez: parçalar, bacaklar, netler ve kaynak dosya bilgisi.
    Ana modelden türetilir → board dosyasıyla asla çelişmez.
    """
    return netlist_from_board_json(build_board_json(board))


def build_ics_json(board: Board) -> dict:
    """Ana modelden yalnızca IC'leri süzerek ikinci, hafif JSON üretir."""
    ics = []
    ic_count = 0
    for refdes in sorted(board.components):
        comp = board.components[refdes]
        included = is_ic(comp)
        if not included:
            continue
        ic_count += 1
        know = _knowledge_for(board, comp)
        # anahtar pinler: güç + ilk birkaç sinyal
        key_pins = []
        for p in comp.pins:
            net = board.net(p.net) if p.net else None
            role = _pin_role(p.pintype, net.net_class if net else None)
            key_pins.append(_prune({"pin": p.pin, "name": p.name,
                                    "net": p.net, "role": role,
                                    "pintype": p.pintype,
                                    "function": p.function}))

        datasheet_file = know.get("source") or comp.extra.get("datasheet_ref")
        offline = bool(know.get("available_offline", False))
        ic_entry = {
            "refdes": comp.refdes,
            "part_number": comp.part_number,
            "manufacturer_pn": comp.manufacturer_pn,
            "manufacturer": comp.manufacturer,
            "category": comp.type,
            "sheet": comp.sheet,
            # description = BOM'daki tanım (kaynak veri) — LLM buraya YAZMAZ
            "description": comp.description,
            # function = LLM/veritabanı özeti ("ne işe yarar"); enrich aşaması
            # comp.function'a yazar → ics ile board birebir aynı kalır (K2)
            "function": comp.function,
            "how_it_works": know.get("how_it_works"),
            "key_specs": know.get("key_specs", {}),
            # yerel IC veritabanından (ic-db) gelen pin haritası (varsa)
            "pinout": know.get("pinout"),
            "pin_count": comp.pin_count,
            "key_pins": key_pins,
            "connected_nets": comp.connected_nets(),
            # kılıf boşsa 'package' anahtarı yazılmaz (board JSON ile tutarlı)
            "package": comp.footprint,
            "knowledge_source": know.get("knowledge_source", "none"),
            "confidence": know.get("confidence", "none"),
            "note": know.get("note"),
        }
        if datasheet_file or offline:
            ic_entry["datasheet"] = {"file": datasheet_file,
                                     "available_offline": offline}
        ics.append(_prune(ic_entry))

    return {
        "board": board.name,
        "generated_at": _iso_now(),
        "schema_version": SCHEMA_VERSION,
        "ic_count": ic_count,
        "ics": ics,
    }
