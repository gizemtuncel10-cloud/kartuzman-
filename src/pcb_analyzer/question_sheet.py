"""Tasarım kontrolü soru listesi Excel'den (kullanıcı kararları, 2026-12-08).

Excel tek kaynaktır: sütunlar kategori, kontrol sorusu, kritiklik ("Hata/Yüksek", "Tavsiye/Orta" gibi: tür Hata ya
da Tavsiye, düzey Yüksek / Orta / Düşük; kullanıcı kararları 2026-12-09, 2026-12-14), nasıl doğrulanır,
iyi örnek, kötü örnek, BRS bağımlı kurallar (Evet / Hayır; boş = Hayır, kullanıcı kararı 2026-12-09). "No" sütunu yoktur; numara satır sırasından (Q01…) verilir, soru ayarlarda metniyle
(``question_key``) tanınır. Kritiklik sonucu (uygun / uygun değil) değiştirmez; uygun olmayan sorular çıktıda
kritikliğe göre gruplanır (Hata/Yüksek, Hata/Orta …).

.xlsx ek kütüphane olmadan okunur (zip + XML). Şablon ``write_template`` ile yazılır.
"""
from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET

from .text import fold

FIELDS = ("category", "question", "criticality", "how_to_check", "good_example", "bad_example", "brs")
HEADERS = {"category": "Kategori", "question": "Kontrol sorusu", "criticality": "Kritiklik",
           "how_to_check": "Nasıl doğrulanır", "good_example": "İyi örnek", "bad_example": "Kötü örnek",
           "brs": "BRS Bağımlı Kurallar"}
YES, NO = "Evet", "Hayır"
_YES = {"evet", "e", "yes", "y", "x", "1", "dogru", "true", "var"}
_NO = {"hayir", "h", "no", "n", "0", "yanlis", "false", "yok", "-"}
CRITICALITY = {"yuksek": "Yüksek", "orta": "Orta", "dusuk": "Düşük"}
LEGACY_LEVELS = {"kritik": "Yüksek"}     # eski düzey (2026-12-14'e kadar): uyarıyla Yüksek sayılır
KINDS = {"hata": "Hata", "tavsiye": "Tavsiye"}
LEVELS = ("Yüksek", "Orta", "Düşük")


def parse_criticality(text: str) -> tuple[str, str, bool]:
    """'Hata/Yüksek', 'tavsiye - düşük', 'Orta/Hata', 'Orta' → (tür, düzey, tanındı mı). Boşta ('', '', True).
    Eski 'Kritik' düzeyi Yüksek alınır ama tanınmadı sayılır (yüklemede uyarı)."""
    parts = [p for p in re.split(r"[^0-9a-z]+", fold(str(text or ""))) if p]
    kind = level = ""
    ok = True
    for p in parts:
        if p in KINDS and not kind:
            kind = KINDS[p]
        elif p in CRITICALITY and not level:
            level = CRITICALITY[p]
        elif p in LEGACY_LEVELS and not level:
            level = LEGACY_LEVELS[p]
            ok = False
        else:
            ok = False
    return kind, level, ok


def format_criticality(kind: str, level: str) -> str:
    return f"{kind}/{level}" if kind and level else (kind or level)
_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
       "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
       "p": "http://schemas.openxmlformats.org/package/2006/relationships"}


class QuestionSheetError(Exception):
    """Dosya okunamadı ya da soru sütunu bulunamadı (kullanıcıya gösterilir)."""


@dataclass
class SheetResult:
    questions: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    sheet: str = ""


def question_key(text: str) -> str:
    """Sorunun ayarlardaki kimliği: büyük/küçük harf, Türkçe harf, boşluk ve noktalama farkı yok sayılır."""
    return re.sub(r"[^0-9a-z]+", "", fold(str(text or "")))


def _header_field(text: str) -> str | None:
    t = " ".join(re.sub(r"[^0-9a-z]+", " ", fold(str(text or ""))).split())
    if not t:
        return None
    if "brs" in t.split() or t.startswith("brs"):
        return "brs"
    if "kotu" in t or "bad" in t or "yanlis" in t:
        return "bad_example"
    if "iyi" in t or "good" in t or "dogru ornek" in t:
        return "good_example"
    if "dogrula" in t or "nasil" in t or "yontem" in t or "how" in t or "method" in t:
        return "how_to_check"
    if "kritik" in t or "critical" in t or "onem" in t or "severity" in t:
        return "criticality"
    if "soru" in t or "question" in t or "kontrol" in t:
        return "question"
    if "kategori" in t or "category" in t or "grup" in t or "group" in t:
        return "category"
    return None


def brs_value(text: str) -> str | None:
    """'BRS Bağımlı Kurallar' hücresi: Evet / Hayır; boş hücre Hayır. Tanınmayan değerde ``None``."""
    t = " ".join(re.sub(r"[^0-9a-z-]+", " ", fold(str(text or ""))).split())
    if not t or t in _NO:
        return NO
    if t in _YES:
        return YES
    return None


def _col_index(ref: str) -> int:
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group(0):
        n = n * 26 + ord(ch) - 64
    return n - 1


def _text(node) -> str:
    return "".join(t.text or "" for t in node.iter(f"{{{_NS['m']}}}t"))


def _read_rows(path: Path) -> tuple[str, list[list[str]]]:
    try:
        z = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise QuestionSheetError(f"{path.name} okunamadı: .xlsx biçiminde değil ya da açılamıyor ({exc}). "
                                 "Eski .xls dosyasını Excel'de .xlsx olarak kaydedin.") from exc
    with z:
        names = set(z.namelist())
        shared = []
        if "xl/sharedStrings.xml" in names:
            root = ET.fromstring(z.read("xl/sharedStrings.xml"))
            shared = [_text(si) for si in root.findall("m:si", _NS)]
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        sheets = wb.findall("m:sheets/m:sheet", _NS)
        if not sheets:
            raise QuestionSheetError(f"{path.name}: çalışma kitabında sayfa yok.")
        rels = {}
        if "xl/_rels/workbook.xml.rels" in names:
            for rel in ET.fromstring(z.read("xl/_rels/workbook.xml.rels")).findall("p:Relationship", _NS):
                target = rel.get("Target", "")
                target = target.lstrip("/") if target.startswith("/") else "xl/" + target
                rels[rel.get("Id")] = target
        out = []
        for sheet in sheets:
            target = rels.get(sheet.get(f"{{{_NS['r']}}}id"), "xl/worksheets/sheet1.xml")
            if target not in names:
                continue
            root = ET.fromstring(z.read(target))
            rows = []
            for row in root.findall("m:sheetData/m:row", _NS):
                values: dict[int, str] = {}
                for i, c in enumerate(row.findall("m:c", _NS)):
                    col = _col_index(c.get("r")) if c.get("r") else i
                    kind = c.get("t")
                    if kind == "inlineStr":
                        value = _text(c)
                    else:
                        v = c.find("m:v", _NS)
                        value = v.text if v is not None and v.text is not None else ""
                        if kind == "s" and value.strip().isdigit() and int(value) < len(shared):
                            value = shared[int(value)]
                        elif kind == "b":
                            value = "Doğru" if value == "1" else "Yanlış"
                    values[col] = value.strip()
                rows.append([values.get(i, "") for i in range(max(values) + 1)] if values else [])
            out.append((sheet.get("name") or "", rows))
    for name, rows in out:                               # soru sütunu olan ilk sayfa
        if _find_header(rows) is not None:
            return name, rows
    return (out[0] if out else ("", []))


def _find_header(rows: list[list[str]]) -> tuple[int, dict[str, int]] | None:
    """Başlık satırı: ilk 15 satırda soru sütunu ve en çok tanınan başlığı olan satır (üstteki "Tasarım kontrol
    listesi" gibi başlık satırları tek sütun tanındığı için seçilmez)."""
    best = None
    for r, row in enumerate(rows[:15]):
        cols: dict[str, int] = {}
        for c, value in enumerate(row):
            f = _header_field(value)
            if f and f not in cols:
                cols[f] = c
        if "question" in cols and (best is None or len(cols) > len(best[1])):
            best = (r, cols)
    return best


def read_question_sheet(path) -> SheetResult:
    """Excel'deki soru listesini okur. Satır numaralı uyarılar döner; hiçbir şey uydurulmaz (boş alan boş kalır)."""
    path = Path(path)
    sheet, rows = _read_rows(path)
    found = _find_header(rows)
    if found is None:
        raise QuestionSheetError(f"{path.name}: 'Kontrol sorusu' başlıklı sütun bulunamadı. Beklenen başlıklar: "
                                 + ", ".join(HEADERS.values()) + ".")
    head, cols = found
    res = SheetResult(sheet=sheet)
    missing = [HEADERS[f] for f in FIELDS if f not in cols and f != "brs"]
    if missing:
        res.warnings.append("Bulunamayan sütunlar: " + ", ".join(missing) + " (boş kabul edildi).")
    seen: dict[str, int] = {}
    last_category = ""
    for r in range(head + 1, len(rows)):
        row = rows[r]
        line = r + 1
        cell = {f: " ".join((row[c] if c < len(row) else "").split()) if f in ("category", "criticality", "question")
                else (row[c] if c < len(row) else "").strip()
                for f, c in cols.items()}
        if not any(cell.values()):
            continue
        q = cell.get("question", "")
        if not q:
            res.warnings.append(f"Satır {line}: kontrol sorusu boş, satır atlandı.")
            continue
        category = cell.get("category", "")
        if category:
            last_category = category
        elif last_category:
            category = last_category                     # birleştirilmiş kategori hücresi
        else:
            res.warnings.append(f"Satır {line}: kategori boş.")
        key = question_key(q)
        if key in seen:
            res.warnings.append(f"Satır {line}: aynı soru satır {seen[key]}'de de var, ikincisi yüklenmedi.")
            continue
        seen[key] = line
        crit_raw = cell.get("criticality", "")
        kind, level, ok = parse_criticality(crit_raw)
        crit = format_criticality(kind, level)
        if not crit_raw:
            res.warnings.append(f"Satır {line}: kritiklik boş.")
        elif not ok or not (kind and level):
            res.warnings.append(f"Satır {line}: kritiklik '{crit_raw}' tam tanınmadı (Hata/Yüksek, Tavsiye/Orta gibi "
                                "yazılmalı: tür Hata veya Tavsiye, düzey Yüksek, Orta veya Düşük)"
                                + (f"; '{crit}' olarak alındı." if crit else ", boş bırakıldı."))
        brs_raw = cell.get("brs", "")
        brs = brs_value(brs_raw)
        if brs is None:
            res.warnings.append(f"Satır {line}: BRS bağımlı kurallar '{brs_raw}' tanınmadı (Evet veya Hayır olmalı), "
                                "Hayır sayıldı.")
            brs = NO
        if not cell.get("how_to_check"):
            res.warnings.append(f"Satır {line}: 'Nasıl doğrulanır' boş; model kendi yöntemini kullanır.")
        res.questions.append({"category": category, "question": q, "criticality": crit,
                              "how_to_check": cell.get("how_to_check", ""), "good_example": cell.get("good_example", ""),
                              "bad_example": cell.get("bad_example", ""), "brs": brs})
    if not res.questions:
        raise QuestionSheetError(f"{path.name}: hiç soru okunamadı.")
    return res


def compare_lists(old: list[dict], new: list[dict]) -> tuple[list[str], list[str]]:
    """Yeniden yüklemede yeni ve silinen sorular (metniyle; metni değişen soru yeni sayılır)."""
    ok = {question_key(q.get("question", "")) for q in old}
    nk = {question_key(q.get("question", "")) for q in new}
    added = [q["question"] for q in new if question_key(q["question"]) not in ok]
    removed = [q.get("question", "") for q in old if question_key(q.get("question", "")) not in nk]
    return added, removed


# --------------------------------------------------------------------------------------------------------------
# Şablon (kullanıcının 2026-12-08 listesi; doğrulama ve örnekler taslaktır, kullanıcı düzeltir)
# --------------------------------------------------------------------------------------------------------------

_I, _E, _K, _G, _S, _F, _T, _D = ("İsimlendirme", "ERC ve kütüphane", "Konnektörler", "Güç", "Sinyal ve lojik",
                                  "FPGA / MCU / analog", "Test erişimi", "Entegre kullanımı ve genel tasarım")

TEMPLATE: list[tuple[str, str, str, str, str, str]] = [
    (_I, "Sinyal isimleri işlevsel özelliği tanımlıyor, kısa ve doküman genelinde aynı dilde mi?", "Orta",
     "Kart kapsamındaki net adlarını incele. Otomatik adlar (N$123, Net-(U1-Pad3)) bağlantı kurulan sinyallerde "
     "sayılır; anlamlı ad verilmemiş ve birden çok bloğa giden sinyalleri listele. Adların işlevi anlatıp "
     "anlatmadığını, çok uzun (> ~20 karakter) olup olmadığını, Türkçe/İngilizce karışımını kontrol et.",
     "ADC_CS, MOTOR_EN, TEMP_ALERT_N; hepsi İngilizce, kısa.",
     "SINYAL1, N$4512 (iki blok arasında), MOTOR_ENABLE_SIGNAL_FROM_FPGA_TO_DRIVER, BASLAT_SPI_CLK (karışık dil)."),
    (_I, "RS-422, UART, I2C, SPI gibi hatlar doküman genelinde tutarlı isimlendirilmiş mi?", "Orta",
     "Haberleşme hatlarını entegre datasheet pin adlarından (TX/RX, SDA/SCL, SCK/MOSI/MISO/CS, A/B, Y/Z) bul; aynı "
     "türdeki hatların ad kalıbını karşılaştır (önek, sıra, kanal numarası, yön eki).",
     "UART1_TX / UART1_RX / UART2_TX; I2C0_SDA / I2C0_SCL.",
     "UART1_TX ile RX_UART_2 birlikte; SDA1 ile I2C_DATA_2 aynı kartta."),
    (_I, "Güç hatları doküman genelinde tutarlı isimlendirilmiş mi?", "Orta",
     "Onaylı rayların (verified_rails) adlarını karşılaştır: aynı gerilim için farklı yazımlar, gerilimi adından "
     "anlaşılmayan raylar, filtreli dalların ana rayla ilişkisi (3V3 → 3V3_A).",
     "+3V3, +3V3_A, +5V, -5V, GND, AGND.",
     "3V3, +3.3V ve VCC_3V3 aynı kartta; ad gerilimi söylemiyor (PWR1)."),
    (_I, "Diferansiyel çiftler _P/_N veya _H/_L son ekleriyle isimlendirilmiş mi?", "Orta",
     "Datasheet pin adında +/−, P/N, D+/D−, A/B (RS-422/485), Y/Z, CANH/CANL olan pin çiftlerini bul; bu pinlerin "
     "net adlarının _P/_N veya _H/_L ile bitip bitmediğine bak. USB D+/D− gibi standart adları istisna olarak yaz.",
     "LVDS_CLK_P / LVDS_CLK_N; CAN_H / CAN_L.",
     "CLK+ / CLK-; CLKA / CLKB; çiftin bir ucu _P, öbürü N$77."),
    (_I, "Bileşen isimleri Ek-A'daki ön eklerle (R, C, L, U, J, TP vb.) ve doküman genelinde tutarlı mı?", "Orta",
     "Kurallardaki refdes_prefixes listesiyle kart kapsamındaki refdes öneklerini karşılaştır; listede olmayan "
     "önekleri ve aynı tür için farklı önek kullanımını (kondansatör hem C hem CAP) parçalarıyla yaz.",
     "R101, C101, U1, J3, TP12.",
     "CAP12 ve C13 birlikte; IC5 (U yerine); X1 bir konnektör için."),
    (_I, "Referanslar devre bloklarına göre mantıksal sırayla mı verilmiş (U01, R0101, C0101; IC olmayan bloklarda "
         "TVS0301 gibi)?", "Orta",
     "Her blokta entegrenin numarasını bul; blok_number_digits kuralına göre bloğun pasiflerinin numarasının ilk "
     "haneleri entegrenin blok koduyla aynı mı bak. Başka bloğun koduyla numaralanmış parçaları listele.",
     "U48'in bloğunda R4801, C4802; TR450 bloğunda R4501.",
     "U48'in bloğunda R12, C305; aynı numara aralığı iki ayrı blokta."),
    (_E, "ERC/netlist raporu temiz mi? Referans tanımlayıcılar tekil mi, bağlantısız pin veya tek pinli net var mı?",
     "Yüksek",
     "Netlist dönüştürücü uyarılarını, tekrarlanan refdes'leri, yalnız tek pine giden net'leri ve 'bağlantısız' "
     "pinleri kontrol et. Datasheet'e göre bağlanması gereken bağlantısız pinleri ayrıca yaz. ERC raporunun "
     "kendisi gelmediği için yalnız netlist'ten görülebilenleri değerlendir ve bunu belirt.",
     "Tekil refdes; tek pinli net yok; bağlantısız pinler datasheet'te NC.",
     "R12 iki kez; U3.7 (EN) bağlantısız; TX_DATA yalnız U4.12'ye gidiyor."),
    (_E, "Tasarımda kullanılan tüm bileşenler merkezi kütüphanede tanımlı mı ve her bileşen için kendi modeli mi "
         "kullanılmış?", "Orta",
     "Merkezi kütüphane bilgisi gelmez. Netlist'ten görülebilenler: parça numarası (part_number) olmayan dizili "
     "parçalar, MPN'i açıklamasıyla çelişen parçalar, aynı MPN'in farklı türlerle kullanımı. Kütüphane kaydı için "
     "'değerlendirilemedi' de ve eksik veriyi yaz.",
     "Her dizili parçanın part_number'ı var; MPN ve açıklama aynı parçayı anlatıyor.",
     "U7'nin part_number'ı yok; C22 açıklaması kondansatör, türü 'Logic'."),
    (_E, "Bağlantı yapılmamış pinler \"NC\" olarak işaretlenmiş mi?", "Orta",
     "Entegrelerin bağlantısız pinlerini datasheet pin adlarıyla karşılaştır: datasheet'te NC/DNC olan pin "
     "bağlantısız olmalı; datasheet'te işlevi olan pin bağlantısızsa bulgu yaz. pins_not_in_netlist listesindeki "
     "pinler kartta bağlı değildir.",
     "U5.8 datasheet'te NC, kartta bağlantısız.",
     "U5.3 datasheet'te FAULT çıkışı, kartta bağlantısız ve NC işareti yok; NC pinine sinyal bağlanmış."),
    (_E, "Özellikle yeni/değiştirilmiş kütüphane parçalarında sembol pin numaraları ve kutuplu parçaların yönü "
         "datasheet ile aynı mı?", "Yüksek",
     "Her datasheet'li entegrede pin numarası → datasheet adı → karttaki net'i karşılaştır (VCC pini rayda mı, GND "
     "pini toprakta mı, OUT pini yükte mi). Kutuplu parçalarda (diyot, elektrolitik/tantal kondansatör, LED) "
     "anot/katot ve +/- pinlerinin hangi rayda olduğuna bak.",
     "U2.5 (VIN) +12V'de, U2.2 (GND) GND'de; D3 katodu +5V tarafında.",
     "U2.5 datasheet'te GND, kartta +12V'de; C40 (+) ucu GND'de."),
    (_K, "Güç pinleri dönüşlerinin yanında, diferansiyel çiftler yan yana, hızlı sinyaller toprak yanında mı?",
     "Orta",
     "Konnektörlerin pin numarası → net listesine bak; pin numarası sırasına göre komşulukları değerlendir. Güç "
     "pininin yanında dönüş (GND) pini, diferansiyel çiftin iki ucunun ardışık pinlerde, saat/hızlı hatların toprak "
     "pinine komşu olup olmadığını yaz. Pin dizilimi (sıra/kolon) bilinmiyorsa bunu belirt.",
     "J1.1 +5V, J1.2 GND; J1.5 LVDS_P, J1.6 LVDS_N, J1.7 GND.",
     "J1.1 +5V, en yakın GND J1.20; LVDS_P J1.3, LVDS_N J1.9."),
    (_K, "Programlanabilir her eleman (FPGA, MCU, CPLD) için programlama/debug konnektörü var mı?", "Yüksek",
     "Programlanabilir entegreleri datasheet türünden bul; JTAG/SWD/UART boot/SPI flash pinlerinin (TCK, TMS, TDI, "
     "TDO, SWDIO, SWCLK, BOOT…) bir konnektöre ya da test noktasına ulaşıp ulaşmadığını net üzerinden izle.",
     "U1 (FPGA) TCK/TMS/TDI/TDO → J9 JTAG konnektörü.",
     "U4 (MCU) SWDIO/SWCLK hiçbir konnektöre gitmiyor."),
    (_K, "Kart dışına çıkan pinlerde ESD/aşırı gerilim koruması var mı?", "Yüksek",
     "Her konnektör sinyal pininin net'inde TVS/ESD diyotu, kelepçe diyotları, seri direnç veya koruma entegresi "
     "var mı bak; korumanın gerilim değerini hattın çalışma gerilimiyle karşılaştır. Güç ve toprak pinleri ayrı "
     "değerlendirilir.",
     "J2.3 RS422_A: TVS4 (SM712) ve R50 (10R) seri.",
     "J2 dış sinyalleri doğrudan U6 pinlerine gidiyor, koruma yok."),
    (_K, "Güç ve dönüş pinleri yük akımını konnektörün izin verdiği değerle taşıyor mu?", "Yüksek",
     "Konnektörün datasheet'inden kontak başına akımı oku; güç ve dönüş için kullanılan pin sayısını say; beslenen "
     "yükü (regülatör ve entegre akımları) datasheet'lerden tahmin et. Akım bilgisi yoksa 'değerlendirilemedi' de "
     "ve eksik veriyi yaz.",
     "3 A yük, J1'de 2 güç + 2 GND pini, kontak başına 3 A.",
     "3 A yük tek pinden, kontak sınırı 1 A."),
    (_K, "Konnektör gövdesi (shell) ve kablo shield'i şasiye nasıl bağlanıyor?", "Orta",
     "Konnektörlerin shell/mounting/shield pinlerini bul ve net'ine bak: şasiye doğrudan, RC (1 MΩ ∥ kondansatör) "
     "ile ya da GND'ye mi bağlı, boşta mı. Bağlantı şeklini ve şasi-GND ilişkisini yaz.",
     "J3 shell → CHASSIS; CHASSIS–GND arası R80 1M ∥ C80 4n7.",
     "J3 shell bağlantısız; shield doğrudan dijital GND'de."),
    (_K, "Konnektörün hız kapasitesi ve kontak empedansı, konektöre çıkan yüksek hızlı hatlar için uygun mu?",
     "Orta",
     "Konnektöre giden yüksek hızlı hatları (LVDS, Ethernet, USB, SDI, saat) bul; konnektör datasheet'inde hız/"
     "empedans bilgisi var mı bak. Bilgi yoksa 'değerlendirilemedi' de.",
     "LVDS hatları 100 Ω diferansiyel, konnektör 5 Gb/s.",
     "1 Gb/s hatlar genel amaçlı pin başlığından çıkıyor, hız bilgisi yok."),
    (_G, "Elektriksel yalıtım varsa yalıtılmış bölümlerin toprakları ayrı ve uygun isimlendirilmiş mi?", "Yüksek",
     "İzolatör, izoleli DC/DC, optokuplör, trafo gibi parçaları bul; iki taraftaki ground net'lerinin ayrı olup "
     "olmadığına ve adlarının tarafı belirtip belirtmediğine bak. İki tarafı birleştiren parça (direnç, kondansatör "
     "dışında) varsa yaz.",
     "U9 (ISO7741): taraf 1 GND, taraf 2 GND_ISO; +5V_ISO.",
     "İzolatörün iki tarafı da GND'de; GND2 adı tarafı söylemiyor."),
    (_G, "Güç girişinde ters polarite, sigorta veya akım sınırlama var mı?", "Yüksek",
     "Giriş güç konnektöründen ilk regülatöre kadar yolu izle: sigorta/PTC, seri diyot, P-MOSFET ters polarite, "
     "eFuse/hot-swap var mı. Değerlerini giriş gerilimi ve yük akımıyla karşılaştır.",
     "J1 +24V → F1 (2 A) → Q1 (P-MOSFET ters polarite) → U1.",
     "J1 +24V doğrudan U1 girişinde; koruma yok."),
    (_G, "Kart dışına çıkarılan güç hatlarına kısa devre koruması konmuş mu?", "Yüksek",
     "Konnektörlerden kart dışına giden ray pinlerini bul; arada sigorta, PTC, yük anahtarı (akım sınırlı) ya da "
     "seri direnç var mı bak.",
     "J5.1 +5V_OUT ← U12 (TPS2553 akım sınırlı yük anahtarı).",
     "J5.1 doğrudan +5V ana rayında."),
    (_G, "Regülatör kapasiteleri toplam yük + derating payını karşılıyor mu?", "Yüksek",
     "Her regülatörün çıkış akım sınırını datasheet'ten oku; beslediği entegrelerin akımlarını datasheet'lerinden "
     "topla (bilinmeyeni yaz); derating kuralıyla (derating_percent) karşılaştır. Akım bilgisi eksikse 'kısmen' ya "
     "da 'değerlendirilemedi'.",
     "U1 3 A; yük toplamı 1,1 A → %37.",
     "U1 1 A; FPGA çekirdeği tek başına 1,2 A."),
    (_G, "FPGA/işlemci için gereken açılış sırası ve rampa süreleri sağlanıyor mu?", "Yüksek",
     "FPGA/işlemci datasheet notlarındaki güç sırası gereksinimini oku; rayları üreten regülatörlerin EN/PG "
     "bağlantılarını (zincir, RC gecikme, sıralayıcı) ve soft-start kondansatörlerini incele. Sıra datasheet'e uyuyor "
     "mu yaz; rampa süresi hesaplanamıyorsa belirt.",
     "1V0 PG → 1V8 EN → 3V3 EN; datasheet çekirdek önce diyor.",
     "Bütün regülatörlerin EN'i aynı anda girişe bağlı; datasheet sıra istiyor."),
    (_G, "Her entegrenin güç pininde datasheet'e uygun dekuplaj kondansatörü var mı?", "Yüksek",
     "Her entegrenin besleme pinlerinin rayında aynı bloktaki kondansatörleri say ve değerlerini datasheet'in "
     "önerdiği değerle (ör. 0,1 µF her pine + 10 µF toplu) karşılaştır. Her besleme pinine ayrı kondansatör olup "
     "olmadığı netlist'ten tam görülemeyebilir; bunu yaz.",
     "U3 iki VDD pini; aynı blokta C30, C31 100 nF + C32 10 µF.",
     "U3'ün bloğunda 3V3 rayında hiç kondansatör yok; datasheet 1 µF istiyor."),
    (_G, "Ayarlanabilir regülatörlerde geri besleme dirençleriyle hesaplanan çıkış, yükün gerilim aralığında mı?",
     "Yüksek",
     "Regülatörün FB pinindeki bölücüyü bul (üst direnç çıkışa, alt direnç toprağa); Vout = Vfb × (1 + Rüst/Ralt) "
     "hesapla (Vfb datasheet'ten). Sonucu ray gerilimi ve beslenen entegrelerin besleme aralığıyla karşılaştır.",
     "Vfb 0,8 V, R1 31,6k / R2 10k → 3,33 V; yük 3,0–3,6 V.",
     "R1 49,9k / R2 10k → 4,79 V; ray 3V3 adında."),
    (_G, "Regülatörlerin güç kaybı, en yüksek ortam sıcaklığında paket sınırı içinde mi?", "Yüksek",
     "Lineer regülatörde P = (Vin − Vout) × I, anahtarlamalıda verimden kayıp hesapla; datasheet θJA ve en yüksek "
     "eklem sıcaklığıyla max_ambient_c'de sınırı karşılaştır. Yük akımı bilinmiyorsa varsayımı açıkça yaz.",
     "LDO 5→3,3 V, 0,2 A → 0,34 W; θJA 50 °C/W, 85 °C'de Tj 102 °C < 125 °C.",
     "LDO 12→3,3 V, 0,5 A → 4,35 W, SOT-23 paket."),
    (_G, "Entegrelere uygulanan besleme gerilimleri, datasheet'te önerilen çalışma aralığında mı?", "Yüksek",
     "Her entegrenin besleme pininin rayını ve onaylı gerilimini bul; datasheet'in önerilen çalışma aralığıyla "
     "(mutlak maksimumla değil) karşılaştır. Çift beslemeli parçalarda V+ − V− farkına da bak.",
     "U5 VCC 3,3 V, aralık 2,7–5,5 V.",
     "U5 VCC 5 V, aralık 1,65–3,6 V."),
    (_G, "Regülatörlere uygulanan giriş gerilimi; sıcaklık, çıkış akımı ve transient dahil tüm çalışma "
         "koşullarında datasheet aralığında mı?", "Yüksek",
     "Regülatör giriş rayının gerilimini (ve kartın giriş toleransını, varsa) datasheet giriş aralığı, dropout ve "
     "transient (mutlak maksimum) değerleriyle karşılaştır; girişte TVS/kelepçe varsa kelepçe gerilimini de hesaba "
     "kat.",
     "24 V giriş, regülatör 4,5–40 V, TVS 33 V kelepçe.",
     "24 V giriş, regülatör mutlak maks. 28 V, TVS yok."),
    (_G, "Tüm anahtarlamalı güç çeviricilerinin girişine yeterli giriş filtresi (EMI, ripple, transient) eklenmiş "
         "mi?", "Yüksek",
     "Anahtarlamalı regülatörlerin VIN pinindeki giriş kondansatörlerini (değer, tür), ferrit/bobin (LC/π filtre) "
     "ve TVS'yi bul; datasheet'in önerdiği giriş kondansatörüyle karşılaştır.",
     "U2 VIN: 2× 10 µF seramik + 47 µF elektrolitik, FB1 ve L1 π filtre.",
     "U2 VIN'de yalnız 100 nF; datasheet en az 10 µF istiyor."),
    (_S, "Tüm işaretler için VOH_MIN yeterince yüksek, VIH_MIN yeterince düşük mü?", "Yüksek",
     "Entegreler arası lojik hatlarda sürücünün besleme rayını ve datasheet VOH değerini, alıcının VIH/VIL değerini "
     "karşılaştır (farklı gerilim rayları arasındaki hatlara öncelik ver). Seviye dönüştürücü varsa onu da yaz.",
     "1V8 FPGA → 1V8 ADC; VOH 1,35 V > VIH 1,17 V.",
     "3V3 MCU → 5 V lojik kapı; VOH 2,9 V < VIH 3,5 V."),
    (_S, "Çıkışların akım sürme yetenekleri yeterli mi?", "Orta",
     "Entegre çıkış pinlerinin sürdüğü yükleri (LED, röle, transistör tabanı, uzun hat, çok sayıda giriş) net "
     "üzerinden bul; datasheet IOH/IOL değeriyle karşılaştır, gerekirse yük akımını seri dirençten hesapla.",
     "MCU pini 8 mA, LED akımı (3,3−2)/330 = 4 mA.",
     "MCU pini 4 mA, doğrudan röle bobini (70 mA)."),
    (_S, "Yüksek hızlı, haberleşme ve video hatlarının (RS-422, SDI, LVDS, CAN) terminasyon gereksinimleri "
         "karşılanmış mı?", "Yüksek",
     "Alıcı/sürücü entegreleri bul (datasheet türü); alıcı uçta diferansiyel terminasyon direncini (100/120 Ω), "
     "SDI'da 75 Ω, sürücüde seri terminasyonu kontrol et; dahili terminasyon varsa datasheet'ten yaz. DNP "
     "terminasyonları belirt.",
     "U7 (RS-422 alıcı) A–B arası R70 120 Ω; CAN uçlarında 2× 60 Ω + 4n7.",
     "LVDS alıcıda terminasyon yok, dahili de değil; R70 DNP."),
    (_S, "Hızlı sinyallerde buffer, cable driver, seri direnç kullanımı değerlendirilmiş mi?", "Orta",
     "Saat ve hızlı dijital hatları (CLK, SPI SCK, veri yolları) sürücü pininden yüke kadar izle; seri sönümleme "
     "direnci (22–33 Ω), tampon ya da kablo sürücüsü var mı, birden çok yük doğrudan mı sürülüyor bak.",
     "U1 CLK_OUT → R10 33 Ω → U5 CLK_IN; konnektöre çıkan saat U8 tamponundan.",
     "Bir saat çıkışı dört entegreye ve bir konnektöre doğrudan gidiyor."),
    (_S, "Açık kollektör/açık drenaj hatlarında (I2C, reset, interrupt) pull-up var ve değeri uygun mu?", "Yüksek",
     "Datasheet'te çıkış tipi open-drain/open-collector olan pinleri ve SDA, SCL, RESET, INT, ALERT, PG adlı pinleri "
     "bul; net'te bir raya giden direnç var mı, değeri 1–10 kΩ aralığında mı, bağlandığı ray hattaki cihazların "
     "seviyesine uygun mu bak. Birden çok pull-up (paralel) ve DNP pull-up'ı yaz.",
     "I2C_SDA → R20 4,7k → 3V3; tek pull-up.",
     "PG çıkışı açık drenaj, pull-up yok; SDA'da üç ayrı 4,7k paralel."),
    (_S, "Kullanılmayan CMOS giriş pinlerine pull-up/pull-down direnci takılmış mı?", "Yüksek",
     "Datasheet'te giriş olan ve kartta bağlantısız ya da yalnız konnektör/test noktasına giden pinleri bul; "
     "datasheet dahili pull-up/down veriyorsa bunu yaz.",
     "U4.9 (kullanılmayan giriş) R45 10k ile GND'de.",
     "U4.9 giriş, bağlantısız; dahili pull yok."),
    (_S, "Konfigürasyon/kontrol pinleri güç veya toprak hatlarına direnç üzerinden bağlanmış mı?", "Orta",
     "EN, MODE, SEL, ADDR, BOOT, WP gibi konfigürasyon pinlerini bul; doğrudan raya mı, direnç üzerinden mi "
     "bağlı bak. Doğrudan bağlantı uygun olabilir (datasheet izin veriyorsa) ama sonradan değiştirilemez; bunu "
     "gerekçede belirt.",
     "U3.MODE R31 10k ile GND'de (gerekirse R30 DNP ile 3V3'e alınabilir).",
     "U3.BOOT doğrudan 3V3'te; değiştirme imkânı yok."),
    (_S, "I2C cihaz adresleri çakışmasız ve BRS'de listelenmiş mi?", "Yüksek",
     "Aynı I2C hattındaki cihazları bul; adres pinlerinin (A0/A1/A2, ADDR) bağlantısından ve datasheet'teki temel "
     "adresten 7 bit adresleri hesapla; çakışma var mı bak. BRS belgesi gelmediği için listelenme kısmını "
     "'değerlendirilemedi' olarak yaz.",
     "U10 0x50 (A0..A2=GND), U11 0x51 (A0=3V3).",
     "U10 ve U11 aynı hatta, adres pinleri ikisinde de GND → 0x50 çakışıyor."),
    (_F, "FPGA/MCU I/O bank gerilimleri, o bankta kullanılan arayüz standartlarıyla uyumlu mu?", "Yüksek",
     "FPGA/MCU'nun VCCO/VDDIO bank besleme pinlerinin rayını bul; o banktaki sinyallerin bağlandığı karşı "
     "entegrelerin seviyesiyle karşılaştır (LVDS bankı 2,5 V, 3V3 lojik bankı 3,3 V gibi). Kısıt dosyası "
     "(I/O standardı) gelmediği için yalnız gerilim uyumunu değerlendir.",
     "Bank 34 VCCO 3V3, bağlı ADC 3,3 V lojik.",
     "Bank 15 VCCO 1V8, bağlı sensör 3,3 V çıkışlı ve seviye dönüştürücü yok."),
    (_F, "FPGA/MCU pinleri reset ve konfigürasyon sırasında dış devreleri tehlikeli duruma sokmuyor mu?", "Yüksek",
     "FPGA/MCU pinlerinin sürdüğü kritik çıkışları (güç anahtarı, motor sürücü, röle, EN pinleri) bul; datasheet'e "
     "göre konfigürasyon sırasında pinler yüzer ya da dahili pull-up'lı olabilir; hatta güvenli seviyeye çeken "
     "harici direnç var mı bak.",
     "MOTOR_EN → R60 10k pull-down; reset sırasında motor kapalı.",
     "RELAY_ON hattı yalnız FPGA'ya bağlı, pull yok; konfigürasyonda röle çekebilir."),
    (_F, "FPGA pin ataması; bank, I/O standardı, clock, transceiver ve güç pinleri açısından uygun mu?", "Yüksek",
     "Netlist'ten görülebilenler: saat girişlerinin datasheet'te saat yetenekli (GCLK/MRCC/CC) pinlere, diferansiyel "
     "çiftlerin P/N pin çiftlerine, transceiver hatlarının GT pinlerine bağlı olması ve bütün güç/toprak pinlerinin "
     "bağlı olması. I/O standardı kısıt dosyasında olduğu için değerlendirilemez; bunu yaz.",
     "SYS_CLK U1.MRCC_P pinine; LVDS çiftleri _P/_N pin çiftlerine.",
     "Saat genel I/O pinine; bir diferansiyel çiftin uçları farklı çiftlerin pinlerinde."),
    (_F, "Op-amp'lerin common-mode aralığı, slew rate, offset, bias current ve gürültü değerleri tasarım kriterlerine "
         "uygun mu?", "Yüksek",
     "Her op-amp'in besleme raylarını, giriş/çıkış gerilim aralığını (rail-to-rail mi), kazancı (geri besleme "
     "dirençlerinden) ve giriş kaynak empedansını bul; datasheet değerleriyle karşılaştır. Tasarım kriteri (bant "
     "genişliği, doğruluk) verilmediği için yalnız tutarsızlıkları yaz.",
     "U6 ±5 V, giriş 0–2 V, CM aralığı −5…+3 V.",
     "U6 tek 3V3 beslemeli, girişte 0 V sinyal, CM aralığı V−+1,5 V."),
    (_F, "Çoklu paketli bileşenlerde kullanılmayan kapı/kanal/pinler uygun şekilde termine edilmiş mi?", "Orta",
     "Çift/dörtlü op-amp, kapı, anahtar entegrelerinin kanallarını datasheet pin adlarından (A/B, 1/2) ayır; "
     "kullanılmayan kanalın girişleri bağlantısız mı, uygun bağlanmış mı (op-amp'te tampon + giriş referansta) bak.",
     "U8B kullanılmıyor: OUT ↔ −IN, +IN GND'de.",
     "U8B'nin girişleri bağlantısız."),
    (_F, "Bileşenlerin gerilim, akım ve güç değerleri derating kuralına göre pay bırakıyor mu?", "Yüksek",
     "Kondansatörlerin gerilim değerini (değer/açıklama alanından) bulunduğu ray gerilimiyle, dirençlerin güç "
     "değerini hesaplanan kayıpla, diyot/transistörlerin sınırlarını devredeki gerilim ve akımla karşılaştır; "
     "derating_percent kuralını uygula. Değeri okunamayan parçaları yaz.",
     "+12V rayında 25 V kondansatör → %48.",
     "+12V rayında 16 V kondansatör → %75 (kural %50)."),
    (_T, "Her güç rayı ve dönüşü için test noktası var mı?", "Yüksek",
     "Onaylı rayları test noktalarıyla eşleştir (doğrudan aynı net'te ya da 0 Ω/ferrit üzerinden); test noktası "
     "olmayan rayları ve ground türlerini (GND, AGND, GND_ISO) listele.",
     "+5V TP1, +3V3 TP2, GND TP3, AGND TP4.",
     "+1V0 ve GND_ISO için test noktası yok."),
    (_T, "Kritik sinyaller (saat, reset, PG, haberleşme) için test noktası var mı?", "Orta",
     "critical_signal_patterns kurallarına uyan net'leri bul; her birinde test noktası (doğrudan ya da seri direnç "
     "üzerinden) var mı bak.",
     "SYS_CLK TP10, RESET_N TP11, I2C_SDA TP12.",
     "PGOOD ve UART_TX'te test noktası yok."),
    (_T, "Test noktaları anlamlı isim ve referansla etiketlenmiş mi?", "Orta",
     "Test noktalarının refdes'ini ve bağlı olduğu net'in adını incele: net adı anlamlı mı (N$ değil), refdes "
     "önek kuralına (TP) uyuyor mu.",
     "TP12 → +3V3; TP20 → ADC_CLK.",
     "TP7 → N$1203; test noktası X5 adıyla."),
    (_T, "JTAG zinciri sırası, TDI/TDO yönü, TMS/TRST pull'ları ve seviye uyumu doğru mu?", "Yüksek",
     "JTAG konnektöründen başlayarak TDI → entegre TDI … TDO → sonraki TDI → … → konnektör TDO zincirini net "
     "üzerinden izle; TCK/TMS'in bütün entegrelere gittiğini, TMS pull-up ve TRST pull-down dirençlerini, "
     "konnektör seviyesi (VREF pini) ile entegre bank geriliminin uyumunu kontrol et.",
     "J9.TDI → U1.TDI, U1.TDO → U2.TDI, U2.TDO → J9.TDO; TMS R90 10k pull-up.",
     "U1.TDO doğrudan J9.TDO'da, U2 zincirde değil; TMS pull yok."),
    (_T, "Güç raylarının akımı ölçülebiliyor veya ray ayrılabiliyor mu (0 Ω link, düşük değerli şönt, jumper)?",
     "Orta",
     "Her ray için üretildiği noktayla tüketicileri arasında 0 Ω, şönt (mΩ), jumper ya da ferrit var mı bak; "
     "rayı ayırma veya akım ölçme imkânı olmayan rayları listele.",
     "+1V0: U1 çıkışı → R5 0 Ω → FPGA; R6 10 mΩ şönt +5V'de.",
     "+3V3 doğrudan bütün tüketicilere; ayırma noktası yok."),
    (_T, "Test point kullanılan hatlarda, ölçüm sırasında yanlış kısa devre riskini azaltmak için 10 kΩ seri direnç "
         "kullanılmış mı?", "Orta",
     "Her sinyal test noktasından hatta yürü: test noktası doğrudan sinyal net'inde mi, yoksa tp_series_ohm "
     "değerindeki direncin arkasında mı; direncin değerini kontrol et. "
     "Güç rayı ve toprak test noktaları istisnadır.",
     "TP20 → R120 10k → ADC_CLK.",
     "TP20 doğrudan ADC_CLK'da; R120 1k."),
    (_D, "Kullanılan entegrenin datsheeti referans alındığında, kart üzerinde anlamlı ve doğru kulanılmış mı? "
         "Devrede kullanılma şekline göre entegrenin fonksiyonel yapısı hedeflenen amaç için uygun mu?", "Yüksek",
     "Her datasheet'li entegrede datasheet'in 'ne işe yarar' ve uygulama notlarını kartta bağlanma şekliyle "
     "karşılaştır: hangi işlevler kullanılmış, kullanılmayanlar uygun bırakılmış mı, bloğun amacına (blok işlevi, "
     "bağlı parçalar) uyuyor mu.",
     "U4 (RS-422 alıcı/verici): DE/RE kontrolü FPGA'dan, hat konnektöre, terminasyon var.",
     "U4 tam çift yönlü sürücü olarak kullanılmış ama DE sabit GND'de, verici hiç açılmıyor."),
    (_D, "Entegre devreler, pasif ve aktif tüm devre elemanları; datasheetindeki mutlak maksimum değerler altında "
         "kalıyor ve mevcut devre tasarımında fonksiyonlarını tam ve eksiksiz yerine getirebiliyor mu?", "Yüksek",
     "Pinlere gelen gerilimleri (ray gerilimleri, sinyal seviyeleri, bölücü çıkışları) datasheet mutlak maksimum "
     "değerleriyle karşılaştır (önerilen çalışma aralığı ayrı sorudur); girişi beslemesinden yüksek olabilecek "
     "pinlere ve pasiflerin anma değerlerine bak.",
     "U5 girişi 3,3 V, mutlak maks. VCC+0,3 V = 3,6 V.",
     "U5 3V3 beslemeli, girişine 5 V sinyal geliyor (mutlak maks. 3,6 V)."),
    (_D, "Devrede -var ise- açılış akımı limitleme, düşük/yüksek gerilim koruma ve aşırı akım koruma devreleri doğru "
         "ve istenen limitler aralığında tasarlanmış mı?", "Yüksek",
     "Hot-swap/eFuse, UVLO/OVLO bölücüleri, akım şöntleri ve soft-start parçalarını bul; datasheet formülleriyle "
     "eşik ve limitleri hesapla (UVLO bölücüsü, ILIM direnci, dv/dt kondansatörü) ve giriş geriliminin "
     "aralığıyla karşılaştır. Koruma yoksa 'uygulanmaz'.",
     "U1 eFuse: ILIM 2,2k → 2 A; UVLO bölücüsü 18 V'ta açıyor, giriş 24 V.",
     "UVLO bölücüsü 26 V'ta açıyor, giriş 24 V: kart hiç açılmaz."),
    (_D, "Entegre devrelerde güç girişleri, toprak pinleri, entegrenin fonksiyonuna özgün diğer işlevsel pinler "
         "doğru şekilde devre ile bağlanmış mı?", "Yüksek",
     "Her entegrenin bütün pinlerini datasheet'teki 'bağlantı şekli' ile karşılaştır: besleme pinleri doğru rayda, "
     "toprak/exposed pad toprakta, BOOT/BST, SS, COMP, REF, VCAP gibi işlevsel pinlerde datasheet'in istediği "
     "parça (kondansatör, direnç, değer) var mı.",
     "U2 BST: C15 100 nF SW'ye; SS: C16 10 nF; EP GND'de.",
     "U2 VCAP pininde kondansatör yok; datasheet 1 µF istiyor."),
    (_D, "Güç çevirici devrelerde kullanılan pasif devre elamanları istenen güç için uygun, aynı zamanda istenen "
         "gücü istenen seviyede üretebilir kapasitede mi?", "Yüksek",
     "Anahtarlamalı çeviricilerde bobin değeri ve akımı (açıklamadan), çıkış kondansatörlerinin değeri/gerilimi, "
     "akım algılama direncinin gücü, diyotun akım/gerilim değerini datasheet tasarım denklemleri ve çıkış "
     "akımıyla karşılaştır. Değer okunamıyorsa yaz.",
     "U2 3 A çıkış: L1 4,7 µH 5,5 A doyma, Cout 2× 22 µF 10 V.",
     "U2 3 A çıkış: L1 1,5 A doyma akımlı; Cout 6,3 V'luk 5 V rayında."),
    (_D, "Gereksiz komponent kullanımı, işlevsiz devre bloğu ya da malzeme listesinde birbiri yerine muadil "
         "kullanılabilecek malzemeler ile malzeme türü sayısını azaltabilecek devre elemanı var mı?", "Orta",
     "Kart kapsamında aynı değer ve kılıfta farklı parça numaraları, birbirine çok yakın değerler (10k ve 10,2k "
     "gibi gerekçesiz), çıkışı hiçbir yere gitmeyen devre parçaları ve hep DNP kalan grupları bul.",
     "Bütün 100 nF 0402 kondansatörler tek parça numarası.",
     "100 nF 0402 için üç farklı parça numarası; U12 çıkışı hiçbir yere bağlı değil."),
]


def template_rows() -> list[dict]:
    out = []
    for row in TEMPLATE:
        d = dict(zip(FIELDS, row + (NO,)))
        # Taslak tür: isimlendirme soruları tavsiye, diğerleri hata (kullanıcı Excel'de düzeltir).
        d["criticality"] = format_criticality("Tavsiye" if d["category"] == _I else "Hata", d["criticality"])
        out.append(d)
    return out


def write_template(path) -> Path:
    """Şablon .xlsx (kullanıcı listesi + taslak doğrulama yöntemi ve örnekler)."""
    from .pipeline.test_plan import write_xlsx
    return write_xlsx(template_rows(), Path(path), sheet_name="Sorular",
                      columns=[(f, HEADERS[f]) for f in FIELDS], widths=[22, 60, 15, 80, 45, 45, 14], wrap=True)
