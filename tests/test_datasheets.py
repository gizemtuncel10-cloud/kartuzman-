import json
from pathlib import Path

import pytest

from pcb_analyzer.config import Patterns
from pcb_analyzer.datasheets.loader import parse_datasheet, scan_datasheets
from pcb_analyzer.datasheets.matching import DatasheetMatcher, base_mpn, normalize_mpn
from pcb_analyzer.loading import build_board, load_board
from pcb_analyzer.netlist.loader import parse_netlist
from synthetic import small_board

SMALL = Path(__file__).parent / "fixtures" / "small_board"


def make_ds(tmp_path, name, mpn):
    data = {"1. TEMEL BİLGİLER": {"Parça numarası (MPN)": mpn},
            "4. PINLER VE PIN FONKSİYONLARI": [{"Pin numarası": "1", "Pin adı": "VCC"}]}
    return parse_datasheet(data, tmp_path / f"{name}.json")


def test_parse_turkish_keys_and_not_in_datasheet():
    _, sheets = small_board()
    ds = parse_datasheet(sheets["SYNSW449.json"], Path("SYNSW449.json"))
    assert ds.mpn == "SYNSW449"
    assert len(ds.pins) == 8
    pin6 = ds.pins[5]
    assert (pin6.number, pin6.name, pin6.function) == ("6", "NC", "NC (bağlantısız)")
    assert pin6.electrical is None  # "Datasheet'te bulunmuyor" -> None


def test_key_lookup_is_case_and_accent_insensitive():
    data = {"1. temel bilgiler": {"PARÇA NUMARASI (MPN)": "ABC123"},
            "4. Pinler ve Pin Fonksiyonları": [{"pin numarası": 3, "PİN ADI": "GND"}]}
    ds = parse_datasheet(data, Path("x.json"))
    assert ds.mpn == "ABC123"
    assert (ds.pins[0].number, ds.pins[0].name) == ("3", "GND")


def test_normalize():
    assert normalize_mpn("dg449ds-t1-e3") == "DG449DST1E3"
    assert base_mpn("DG449DS-T1-E3") == "DG449DS"
    assert base_mpn("LM358 /NOPB") == "LM358"


@pytest.mark.parametrize("netlist_mpn,ds_mpn,method", [
    ("DG449DS-T1-E3", "DG449DS-T1-E3", "exact"),
    ("dg449ds-t1-e3", "DG449DS-T1-E3", "exact"),
    ("DG449DS-T1-E3", "DG449DS", "base"),
    ("DG449DS-T1-E3", "DG449", "prefix"),
    ("LM358DR", "LM358", "prefix"),
])
def test_matching_methods(tmp_path, netlist_mpn, ds_mpn, method):
    matcher = DatasheetMatcher([make_ds(tmp_path, "a", ds_mpn)])
    result = matcher.match(netlist_mpn)
    assert result.status == "found" and result.method == method


@pytest.mark.parametrize("netlist_mpn,ds_mpn", [
    ("LM358DR", "LM3"),           # çok kısa önek
    ("TL072CDR", "LM358"),
    ("ADG1419BRMZ", "ADG14"),     # oran düşük (5/11)
])
def test_no_false_matches(tmp_path, netlist_mpn, ds_mpn):
    assert DatasheetMatcher([make_ds(tmp_path, "a", ds_mpn)]).match(netlist_mpn).status == "missing"


def test_ambiguous_and_filename_fallback(tmp_path):
    a, b = make_ds(tmp_path, "a", "OPA2350"), make_ds(tmp_path, "b", "OPA2350")
    result = DatasheetMatcher([a, b]).match("OPA2350EA")
    assert result.ambiguous and result.needs_review
    nameless = parse_datasheet({"4. PINLER VE PIN FONKSİYONLARI": []}, tmp_path / "TPS7A47.json")
    assert DatasheetMatcher([nameless]).match("TPS7A4701RGWR").status == "found"


def test_scan_reports_bad_files(tmp_path):
    (tmp_path / "bozuk.json").write_text("{", encoding="utf-8")
    (tmp_path / "liste.json").write_text("[]", encoding="utf-8")
    (tmp_path / "iyi.json").write_text(json.dumps({"1. TEMEL BİLGİLER": {}}), encoding="utf-8")
    index = scan_datasheets(tmp_path)
    assert len(index.datasheets) == 1
    assert {i.kind for i in index.issues} == {"unreadable", "bad_format", "missing_mpn", "no_pins"}
    assert scan_datasheets(tmp_path / "yok").issues[0].kind == "missing_folder"


def test_load_board_on_small_fixture():
    board = load_board(SMALL / "synthetic_board.json", SMALL / "datasheets", Patterns())
    s = board.summary()
    assert (s.component_count, s.dnp_count, s.ic_count) == (44, 3, 6)
    assert s.matched_count == 5
    assert board.missing_ics() == ["U6"]
    assert board.review_matches() == ["U4"]                     # önek eşleşmesi
    assert [d.key_mpn for d in board.unused_datasheets] == ["SYNUNUSED"]
    assert board.matches["C1"].status == "missing"             # pasifler datasheet aranmaz
    assert board.datasheet_for("U1").key_mpn == "SYNREG5"


def test_ic_without_type_or_datasheet_is_still_ic(tmp_path):
    netlist, _ = small_board()
    board = build_board(parse_netlist(netlist), scan_datasheets(tmp_path), Patterns())
    assert board.category("U1") == "ic" and board.category("U6") == "ic"
    assert board.classes["U1"].reason == "pasif listesinde değil"


# --- Pin alanı adları farklı yazılmış datasheet'ler (kullanıcı bildirimi 2026-11-03) ---

def _write_ds(tmp_path, pins):
    import json as _json
    data = {"1. TEMEL BİLGİLER": {"Parça numarası (MPN)": "ALT1"}, "4. PINLER VE PIN FONKSİYONLARI": pins}
    (tmp_path / "ALT1.json").write_text(_json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return scan_datasheets(tmp_path)


def test_pin_field_synonyms_are_read(tmp_path):
    index = _write_ds(tmp_path, [
        {"Pin No": "01", "Pin Adı": "EN", "Pin Görevi": "Etkinleştirme",
         "Elektriksel Karakteristik": "VIH 1,4 V", "Bağlantı": "Pull-up ile VCC'ye",
         "Notlar": "Boşta bırakmayın"},
        {"Pin": "4, 8", "Name": "GND", "Function": {"Ana": "Toprak", "Ek": "Termal"}},
    ])
    ds = index.datasheets[0]
    by = {p.number: p for p in ds.pins}
    assert by["1"].function == "Etkinleştirme"
    assert by["1"].electrical == "VIH 1,4 V"
    assert by["1"].connection == "Pull-up ile VCC'ye"
    assert by["1"].details == "Boşta bırakmayın"
    assert by["4"].name == by["8"].name == "GND"
    assert by["8"].function == "Ana: Toprak; Ek: Termal"
    assert not [i for i in index.issues if i.kind in ("unknown_pin_fields", "empty_pin_fields")]


def test_unknown_pin_fields_are_reported(tmp_path):
    index = _write_ds(tmp_path, [{"Pin numarası": "1", "Pin adı": "IN", "Xyz": "?"}])
    kinds = {i.kind: i.message for i in index.issues}
    assert "'Xyz'" in kinds["unknown_pin_fields"]
    assert "empty_pin_fields" in kinds


def test_pin_number_forms():
    from pcb_analyzer.datasheets.loader import pin_numbers
    assert pin_numbers("Pin 3") == ["3"]
    assert pin_numbers(5) == ["5"]
    assert pin_numbers("4-6") == ["4", "5", "6"]
    assert pin_numbers("A1") == ["A1"]
    assert pin_numbers("9 ve 10") == ["9", "10"]


# --- Alt çizgili bölüm adları, nesne içinde pin listesi, ek bölümler (kullanıcının datasheet biçimi) ---

UNDERSCORE_DS = {
    "1_TEMEL_BILGILER": {
        "uretici": "SENTETIK", "parca_numarasi_MPN": "SYNSW9-T1-E3",
        "komponent_tipi": "Analog anahtar (SPDT)",
        "kisa_ve_anlasilir_tanim": "Tek kutuplu çift konumlu (SPDT) anahtar.",
    },
    "2_NE_ISE_YARAR": {"genel_calisma_prensibi": "COM ucunu NO veya NC ucuna bağlar."},
    "3_TEKNIK_OZELLIKLER": {
        "paket_ve_fiziksel_ozellikler": {"paket_tipi": "SOT-23-8", "pin_sayisi": 8},
        "besleme_gerilimi": {"tekli_besleme": {"minimum": "7 V", "maksimum": "36 V"}},
    },
    "4_PINLER_VE_PIN_FONKSIYONLARI": {
        "pin_dizilimi": "üstten görünüş",
        "pinler": [
            {"pin_numarasi": 1, "pin_adi": "COM", "gorevi": "Ortak uç",
             "elektriksel_karakteristigi": "Analog G/Ç", "baglanti_sekli": "Sinyal hattına",
             "onemli_elektriksel_ayrintilar": "RON var", "onemi": "Çok yüksek"},
            {"pin_numarasi": 2, "pin_adi": "NC", "gorevi": "Normally Closed uç"},
            {"pin_numarasi": 5, "pin_adi": "N.C. (No Connect)", "gorevi": "Kullanılmayan pin"},
        ],
        "pin_calisma_ozeti": {"IN_LOW": {"COM_NC": "ON"}},
    },
    "TEST_MUHENDISLIGI_ACISINDAN_ONEMLI_NOTLAR": {"1_besleme_kontrolu": "V+ ve GND ölçülmeli."},
}


def test_underscore_format_is_read(tmp_path):
    ds = parse_datasheet(UNDERSCORE_DS, tmp_path / "SYNSW9.json")
    assert ds.mpn == "SYNSW9-T1-E3"
    assert ds.part_type == "Analog anahtar (SPDT)"
    assert ds.purpose == {"genel_calisma_prensibi": "COM ucunu NO veya NC ucuna bağlar."}
    assert "paket_ve_fiziksel_ozellikler" in ds.specs
    p1 = ds.pins[0]
    assert (p1.number, p1.name, p1.function, p1.electrical, p1.connection) == \
        ("1", "COM", "Ortak uç", "Analog G/Ç", "Sinyal hattına")
    assert p1.details == "RON var; Çok yüksek"
    assert [p.number for p in ds.pins] == ["1", "2", "5"]
    assert ds.notes["pin_notes"]["pin_dizilimi"] == "üstten görünüş"
    assert "TEST_MUHENDISLIGI_ACISINDAN_ONEMLI_NOTLAR" in ds.notes
    assert not ds.unknown_pin_keys


def test_underscore_format_nc_pins(tmp_path):
    from pcb_analyzer.discrepancy import _is_nc
    ds = parse_datasheet(UNDERSCORE_DS, tmp_path / "SYNSW9.json")
    by = {p.number: p for p in ds.pins}
    assert not _is_nc(by["2"])      # Normally Closed
    assert _is_nc(by["5"])          # N.C. (No Connect)


# --- Kullanıcının LTC2852 datasheet biçimi (2026-11-08): açıklamalı MPN, "Pin_Listesi", "11 (Exposed Pad)",
#     "3V ≤ VCC ≤ 3.6V" ve aynı alanda mutlak maksimum, 5-15 numaralı ek bölümler ---------------------------

LTC_STYLE = {
    "1_TEMEL_BILGILER": {
        "Parca_Numarasi_MPN": "SYN2852MPDD#TRPBF. Md başlığında bu şekilde yazıyor; '#' sipariş kodunun parçası.",
        "Komponent_Tipi": "RS485/RS422 transceiver (full duplex)."},
    "2_NE_ISE_YARAR": {"Aciklama": "DI'yi Y/Z'den sürer."},
    "3_TEKNIK_OZELLIKLER": {
        "Besleme_Cikis_Gerilimi_Araligi": "VCC: 3V ≤ VCC ≤ 3.6V (Pin Functions). Absolute maximum Supply Voltage "
                                          "(VCC): –0.3V to 7V.",
        "Besleme_Cikis_Akimi": "IOSD ±180 mA",
        "Nem_Araligi": "Datasheet'te belirtilmemiştir.",
        "Sampling_Rate_Bilgileri": "Geçerli değildir."},
    "4_PINLER_VE_PIN_FONKSIYONLARI": {
        "Aciklama": "TOP VIEW",
        "Pin_Listesi": [
            {"Pin_Numarasi": "1", "Pin_Adi": "RO", "Gorevi": "Receiver Output.", "Baglanti_Sekli": "MCU girişine."},
            {"Pin_Numarasi": "10", "Pin_Adi": "VCC", "Gorevi": "Positive Supply."},
            {"Pin_Numarasi": "11 (Exposed Pad)", "Pin_Adi": "Exposed Pad (GND)", "Gorevi": "Ground."}]},
    "14_DOGRULAMA_KONTROL_LISTESI": "- [ ] VCC 3V-3.6V?",
}


def test_user_ltc_style_datasheet(tmp_path):
    from pcb_analyzer.discrepancy import _spec, parse_voltage_range
    from pcb_analyzer.payload import compact_datasheet
    from pcb_analyzer.rails import RailMatcher
    ds = parse_datasheet(LTC_STYLE, tmp_path / "baska_ad.json")
    assert ds.mpn == "SYN2852MPDD#TRPBF"                      # açıklama cümlesi MPN'e girmez
    assert DatasheetMatcher([ds]).match("SYN2852MPDD#TRPBF").method == "exact"
    assert [p.number for p in ds.pins] == ["1", "10", "11"]   # "11 (Exposed Pad)" -> "11"
    assert RailMatcher.from_patterns(Patterns()).pin_kind(ds.pins[2].name) == "ground"
    spec = _spec(ds, "besleme", "supply", "calisma gerilimi")
    assert parse_voltage_range(spec[1]) == (3.0, 3.6, False)   # mutlak maksimum (-0.3..7 V) alınmaz
    assert "14_DOGRULAMA_KONTROL_LISTESI" in ds.notes
    specs = compact_datasheet(ds)["specs"]
    assert "Nem_Araligi" not in specs and "Sampling_Rate_Bilgileri" not in specs   # bilgisiz değerler modele gitmez


def test_voltage_range_forms():
    from pcb_analyzer.discrepancy import parse_voltage_range
    assert parse_voltage_range("2.7 V < VDD < 5.5 V") == (2.7, 5.5, False)
    assert parse_voltage_range("4.5V - 5.5V") == (4.5, 5.5, False)
    assert parse_voltage_range("±2.5V - ±6V") == (2.5, 6.0, True)


def test_user_lt6700_style_pins(tmp_path):
    """LT6700 biçimi (2026-11-08): pin kayıtlarında "Paket" alanı, "–INB"/"+ INA" adları, netlist'te olmayan
    exposed pad (PIN 7)."""
    from pcb_analyzer.discrepancy import find_discrepancies
    data = {"1_TEMEL_BILGILER": {"Parca_Numarasi_MPN": "SYN6700MPDCB-1#TRMPBF (kutupluluk seçeneği, DCB6 paketi)",
                                 "Komponent_Tipi": "Dahili referanslı çift karşılaştırıcı"},
            "3_TEKNIK_OZELLIKLER": {"Besleme_Cikis_Gerilimi_Araligi": "VS: 1.4V–18V (1.4V ≤ VS ≤ 18V). Mutlak "
                                                                       "maksimum Total Supply Voltage: 18.5V."},
            "4_PINLER_VE_PIN_FONKSIYONLARI": {"Pin_Listesi": [
                {"Paket": "DCB6", "Pin_Numarasi": "1", "Pin_Adi": "OUTA", "Gorevi": "Open-collector çıkış."},
                {"Paket": "DCB6", "Pin_Numarasi": "2", "Pin_Adi": "OUTB", "Gorevi": "Open-collector çıkış."},
                {"Paket": "DCB6", "Pin_Numarasi": "3", "Pin_Adi": "VS", "Gorevi": "Besleme."},
                {"Paket": "DCB6", "Pin_Numarasi": "4", "Pin_Adi": "–INB", "Gorevi": "Eviren giriş."},
                {"Paket": "DCB6", "Pin_Numarasi": "5", "Pin_Adi": "GND", "Gorevi": "Toprak."},
                {"Paket": "DCB6", "Pin_Numarasi": "6", "Pin_Adi": "+ INA", "Gorevi": "Evirmeyen giriş."},
                {"Paket": "DCB6", "Pin_Numarasi": "7", "Pin_Adi": "Exposed Pad",
                 "Gorevi": "SOLDERED EXPOSED PAD (PIN 7) INTERNALLY CONNECTED TO GND."}]}}
    ds = parse_datasheet(data, tmp_path / "SYN6700MPDCB-1#TRMPBF.json")
    assert ds.mpn == "SYN6700MPDCB-1#TRMPBF" and not ds.unknown_pin_keys
    assert [p.name for p in ds.pins][3:6] == ["-INB", "GND", "+INA"]
    nl = {"components": [
        {"refdes": "U1", "manufacturer_pn": "SYN6700MPDCB-1#TRMPBF",
         "pins": [{"pin": "1", "net": "OUT"}, {"pin": "2", "net": "OUT"}, {"pin": "3", "net": "3V3"},
                  {"pin": "4", "net": "INB"}, {"pin": "5", "net": "GND"}, {"pin": "6", "net": "INA"}]},
        {"refdes": "R1", "type": "Resistor", "value": "10k", "pins": [{"pin": "1", "net": "INA"}, {"pin": "2", "net": "3V3"}]},
        {"refdes": "R2", "type": "Resistor", "value": "10k", "pins": [{"pin": "1", "net": "INB"}, {"pin": "2", "net": "GND"}]},
        {"refdes": "R3", "type": "Resistor", "value": "10k", "pins": [{"pin": "1", "net": "OUT"}, {"pin": "2", "net": "3V3"}]}],
        "nets": []}
    from pcb_analyzer.datasheets.loader import DatasheetIndex
    board = build_board(parse_netlist(nl), DatasheetIndex([ds]), Patterns())
    rails = [{"net": "3V3", "type": "positive_supply", "nominal_voltage": 3.3},
             {"net": "GND", "type": "ground", "nominal_voltage": 0.0}]
    kinds = {d.kind for d in find_discrepancies(board, rails, Patterns())}
    assert "pin_count_mismatch" not in kinds and "supply_out_of_range" not in kinds
    # netlist'te olmayan exposed pad "besleme pini raya bağlı değil" de üretmez (10 kart denemesinde bulundu)
    assert "supply_pin_not_on_rail" not in kinds


def test_mpn_with_spaces_and_manufacturer_prefixed_file_names(tmp_path):
    """Kullanıcı sorusu 2026-11-08: "DOW_CORNING_RTV_3145_CLEAR", "ANALOG_DEVICES_LTC2852MPDD_TRPBF" dosya adları."""
    def mk(stem, mpn):
        basic = {"Parca_Numarasi_MPN": mpn} if mpn else {}
        return parse_datasheet({"1_TEMEL_BILGILER": basic, "4_PINLER_VE_PIN_FONKSIYONLARI": {"Pin_Listesi": []}},
                               tmp_path / f"{stem}.json")
    ds = mk("DOW_CORNING_RTV_3145_CLEAR", "RTV 3145 CLEAR")
    assert ds.mpn == "RTV 3145 CLEAR"                       # boşluklu MPN kesilmez
    assert DatasheetMatcher([ds]).match("RTV 3145 CLEAR").method == "exact"
    assert mk("x", "SYN6700MPDCB-1#TRMPBF (kutupluluk seçeneği, MP sınıfı)").mpn == "SYN6700MPDCB-1#TRMPBF"
    # MPN alanı yoksa dosya adının üretici öneki atlanarak eşleşir; "kontrol edin" işaretli
    for stem, mpn in (("ANALOG_DEVICES_SYN2852MPDD_TRPBF", "SYN2852MPDD#TRPBF"), ("DOW_CORNING_RTV_3145_CLEAR", "RTV3145-CLEAR")):
        r = DatasheetMatcher([mk(stem, None)]).match(mpn)
        assert r.status == "found" and r.method == "file_suffix" and r.needs_review
    assert DatasheetMatcher([mk("DOW_CORNING_RTV_3145_CLEAR", None)]).match("CLEAR").status == "missing"


def test_part_without_part_number_is_not_populated(tmp_path):
    """Kullanıcı kararı 2026-11-08: part_number'ı olmayan parça BOM'da yok, dizili değil (TR3401); olan dizili (TR107).
    Test noktası BOM'da olmayan bakır peddir, dizili kalır."""
    import json as _json
    from pcb_analyzer.loading import load_board
    nl = {"components": [
        {"refdes": "TR107", "part_number": "31526", "manufacturer_pn": "N**", "type": "Unknown",
         "description": "TR (MFP, PWR, SMD, SOT-323, 30V 1.3A)", "populated": True,
         "pins": [{"pin": "1", "name": "Gate (G)", "net": "Net_1"}, {"pin": "2", "name": "Source (S)", "net": "3V3"},
                  {"pin": "3", "name": "Drain (D)", "net": "Net_2"}]},
        {"refdes": "TR3401", "type": "Unknown", "populated": True,
         "pins": [{"pin": "1", "net": "NetD3_1"}, {"pin": "2", "net": "KA_P"}, {"pin": "3", "net": "2CIK4"}]},
        {"refdes": "TP5", "type": "TestPoint", "populated": True, "pins": [{"pin": "1", "net": "KA_P"}]}],
        "nets": []}
    path = tmp_path / "netlist.json"
    path.write_text(_json.dumps(nl), encoding="utf-8")
    board = load_board(path, None, Patterns(), dnp_without_part_number=True)
    comps = board.netlist.components
    assert comps["TR107"].populated and not comps["TR3401"].populated and comps["TP5"].populated
    assert "part_number" in comps["TR3401"].dnp_note
    assert any(i.kind == "dnp_no_part_number" and i.refs == ["TR3401"] for i in board.netlist.issues)
    assert load_board(path, None, Patterns()).netlist.components["TR3401"].populated   # kural kapalıyken


def test_dnp_parts_not_listed_or_asked(tmp_path):
    """Dizili olmayan parça "Datasheet'siz entegreler ve türü eksik parçalar" tablosunda çıkmaz, yapay zekâya sorulmaz."""
    import json as _json
    from pcb_analyzer.component_types import candidates
    from pcb_analyzer.loading import load_board
    nl = {"components": [
        {"refdes": "U5", "description": "IC LDO", "populated": True, "pins": [{"pin": "1", "net": "a"}]},
        {"refdes": "U6", "part_number": "9", "manufacturer_pn": "X1", "populated": True, "pins": [{"pin": "1", "net": "a"}]},
        {"refdes": "U7", "part_number": "8", "manufacturer_pn": "X2", "populated": False, "pins": [{"pin": "1", "net": "a"}]}],
        "nets": []}
    path = tmp_path / "n.json"
    path.write_text(_json.dumps(nl), encoding="utf-8")
    board = load_board(path, None, Patterns(), dnp_without_part_number=True)
    assert board.missing_ics() == ["U6"] and candidates(board) == ["U6"]


def test_only_selected_extra_sections_go_to_analysis(tmp_path):
    """Kullanıcı kararı 2026-11-10: analize 1-4 + test notları + mutlak maksimum gider; doğrulama listesi,
    belirsizlikler gibi ek bölümler yalnız JSON'da (datasheet_notes) ve soru-cevapta kalır."""
    from pcb_analyzer.payload import compact_datasheet
    data = dict(UNDERSCORE_DS, **{
        "5_MUTLAK_MAKSIMUM_DEGERLER": "VCC 40 V",
        "14_DOGRULAMA_KONTROL_LISTESI": "- [ ] kontrol",
        "15_BELIRSIZLIKLER": "pin 3 belirsiz",
    })
    ds = parse_datasheet(data, tmp_path / "SYNSW9.json")
    sections = Patterns().analysis_note_sections
    sent = compact_datasheet(ds, note_sections=sections)
    assert set(sent["notes"]) == {"pin_notes", "TEST_MUHENDISLIGI_ACISINDAN_ONEMLI_NOTLAR",
                                  "5_MUTLAK_MAKSIMUM_DEGERLER"}
    for key in ("purpose", "specs", "pins", "basic"):      # 1-4 her zaman
        assert key in sent
    assert set(compact_datasheet(ds)["notes"]) == set(ds.notes)               # soru-cevap: hepsi
    assert set(compact_datasheet(ds, note_sections=[])["notes"]) == {"pin_notes"}   # liste boş: yalnız pin ekleri
