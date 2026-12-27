# IC Bilgi Veritabanı — örnek kayıtlar

## Veritabanı nerede? **İki dizin birden okunur**

| # | Dizin | Ne var | Yazılabilir mi |
|---|---|---|---|
| 1 | **Paketlenen** — kaynaktan: `sample_data/ic_bilgi` · exe içinde: derleme anında gömülür | uygulamayla gelen hazır kayıtlar | hayır (exe'de) |
| 2 | **Kullanıcı** — `~/.pcbai/ic_bilgi` (Windows: `C:\Users\<ad>\.pcbai\ic_bilgi`) | LLM oto-kayıtları + elle eklenenler | evet |

İkisi **birleşir**; ayar penceresindeki sayı ikisinin toplamıdır. Aynı parça
iki dosyadaysa kural tek: **LLM oto-kaydı (`source: "llm"`) elle bakımlı bir
kaydın üstüne asla geçemez**; bunun dışında sonra yüklenen kazanır.

Kimin kazandığını görmek için:

```bash
pcbai icdb --nerede LTC2909ITS8-5#PBF   # bu parça hangi dosyadan geliyor?
pcbai icdb --nerede                     # dosya başına özet + gölgede kalanlar
```

Kullanıcı dizini ayarlardaki `ic_db_dir` ile kendi kütüphane klasörünüze
çevrilebilir. **Alt klasörler dahil** bütün JSON'lar okunur: parça başına ayrı
dosya ya da çok kayıtlı dosya. IC kaydı olmayan JSON'lar atlanır. Açıklamalı
parça numarası (`"EPCQ256SI16N (Ordering Code …)"`) ve açıklamalı pin adları
(`"DATA3 (AS x4) / VCC (AS x1)"`) doğru eşleşir. Aynı klasördeki `.md`
datasheet'ler de RAG için kullanılır.

Yeni kayıtları **kullanıcı dizinine** koymak yeterlidir — exe'yi yeniden
derlemek gerekmez; eski LLM oto-kayıtlarını silmek de gerekmez, elle kayıt
onları zaten eler.

---

Bu dizin, **IC bilgi veritabanının** hazır örneğidir. Kart işlenirken her
entegre için LLM'e sorulmadan **önce** buraya bakılır; kayıt varsa açıklama /
pinout / çalışma bilgisi buradan gelir (hızlı ve kurum onaylı).

## Entegrelerde bilgi kaynağı: YALNIZ bu veritabanı

Varsayılan ayar `ic_db_only` **açıktır**: kart işlenirken bir entegre için

- veritabanında **kayıt varsa** → bilgi oradan gelir,
- **kayıt yoksa** → alanlar **boş kalır**; LLM'e *hiç* sorulmaz.

Böylece kart JSON'una yalnız kurum onaylı içerik girer; model uydurması
sessizce çıktıya karışamaz. Bulunamayan parça `ic_knowledge` içinde
`knowledge_source: "ic-db-missing"` ile işaretlenir ve doğrulamanın K5
katmanı bunu "bilgi yok" sayar.

Kapatmak için: ⚙ Ayarlar → *"Entegre bilgisi YALNIZ veritabanından"*,
`ic_db_only: false` ya da `PCBAI_IC_DB_ONLY=0`.

### Arama anahtarı: BOM'daki üretici parça numarası

Entegrede kaydın kimliği **BOM'daki üretici parça numarasıdır**. BOM
verildiyse yalnız o kullanılır:

| BOM'da üretici PN | Veritabanında | Sonuç |
|---|---|---|
| var | var | bilgi buradan gelir (`knowledge_source: ic-db`) |
| var | yok | alanlar **boş** (`ic-db-missing`) |
| yok | — | alanlar **boş**; hiç aranmaz, uyarı verilir |

Kurum içi parça numarası ve `value` alanı **yedek anahtar değildir**: bunlar
kılıf/kütüphane adı (`LQFP100_KUTUPHANE`) veya kaba bir aile adı olabilir ve
entegreye *başka* bir parçanın bilgisini yazdırır. BOM hiç verilmediyse (ör.
KiCad şematiği tek başına) eski sıraya düşülür — orada parça numarası `value`
alanındadır.

Eşleşmenin nasıl kurulduğu kayıtta görünür: `matched_by` = `birebir` /
`alias` / `seri-öneki` / `aile-öneki`. Aile öneki ile eşleşen kayıtlarda
(ör. DB'de `STM32F407`, BOM'da `STM32F407VGT6`) ayrıca not düşülür.

Veritabanını **büyütmek** ayrı ve bilinçli bir iştir — bu ayardan
etkilenmez:

```bash
pcbai icdb --template CC2D33S        # elle doldurulacak boş kayıt
pcbai icdb --refresh-pins            # eksik pin tipi/görevini LLM'e sordur
pcbai icdb --refresh-summaries       # uzun açıklamaları kısalt
pcbai icdb --fill-specs              # LLM'SİZ: kayıttaki electrical verisini
                                     # teknik özellik/pin alanlarına taşı
pcbai icdb --migrate-format          # eski kayıtları şablon biçimine çevir
```

`--fill-specs` hiçbir şey uydurmaz: yalnız kayıtta **zaten bulunan**
`electrical` bloğundaki sayıları (besleme aralığı, akım, logic seviyeleri,
pin V/mA sınırları) şablonun 3. ve 4. bölümüne taşır ve aile kayıtlarına
`urun_ailesi` yazar. Dolu alanların üzerine yazmaz.

## Kullanım

- **GUI**: ⚙ Ayarlar (LLM · IC DB) → "IC bilgi veritabanı" → Gözat… ile bu
  dizini seçin → Kaydet. Sonraki işleyişlerde kayıtlı entegreler LLM'siz dolar.
- **CLI/env**: `PCBAI_IC_DB_DIR=<bu dizin>` ya da ayarlardaki `ic_db_dir`.
- Listeleme: `pcbai icdb` · Yeni şablon: `pcbai icdb --template <PARÇA_NO>`

## Bu dizindeki kayıtlar (örnek kartların entegreleri)

| Dosya | Parça | Kart |
|---|---|---|
| `STM32F407VGT6.json` | Cortex-M4F MCU | sample_data/demo_board |
| `AMS1117-3.3.json` | 3.3 V LDO regülatör | sample_data/demo_board |
| `CP2102N-A02-GQFN28.json` | USB-UART köprüsü | sample_data/demo_board |
| `BL4054B-42TPRN.json` | Li-Po şarj entegresi | Olimex RP2040-PICO-PC |
| `74LVC125APW.json` | Dörtlü 3-state tampon | Olimex RP2040-PICO-PC |
| `entegre_kayitlari.json` | 139 parça — tek dosyada toplu kayıt | elle verilen 104 kayıt + datasheet'ten yazılan 35 kayıt (BOM'daki güç/sinyal/ayrık parçalar) |

`entegre_kayitlari.json` dışarıdan gelen kayıtların **birleştirilmiş tek
JSON**'udur: aynı parça birden çok kaynakta geçtiyse tek kayıtta toplanmış,
şablonun dört bölümüne oturtulmuş ve `pcbai icdb --audit` ile *hatasız*
doğrulanmıştır. Diğer dosyalar gibi dizinden okunur — ayrı bir kurulum yok.

Dosyanın sonuna eklenen 35 kayıt (BSC014N06NS … B260A-13-F) **yalnız
üreticinin datasheet'inden** yazıldı: pin numarası/adı sipariş kodunun
kılıfına göre (Ordering Information ile doğrulandı), her pin ayrı satır ve
`tip` alanıyla. Datasheet'te bulunmayan bilgi (ör. ESD değeri verilmeyen
parçalarda `ESD rating bilgileri`) kayda hiç konmadı. Datasheet'i pin numarası
vermeyen ayrık parçalarda (BSS123W, ZXTR2105F, B260A) pinler adlarıyla
(`G/S/D`, `VIN/GND/VOUT`, `K/A`) tutulur — numara uydurulmadı.
Aynı turda `TMP100NA/3K` (pin 4/5 yer değiştirmişti) ve `TPS3808G01MDBVTEP`
kayıtlarındaki datasheet'le çelişen değerler düzeltildi.

## Aileler (167 kayıt)

MCU/MPU/DSP · FPGA/CPLD · bellek (SRAM/FRAM/MRAM/NAND/NOR/EEPROM) · Ethernet
PHY · USB/UART/RS-232/RS-485/CAN · saat üreteci ve tampon · ADC/DAC/referans ·
op-amp/komparatör · sensör · RTC · güç (LDO/buck/boost/supervisor/monitör) ·
video/SDI/DVI · aviyonik (ARINC 429, MIL-STD-1553) · analog anahtar · lojik ·
**I/O genişletici (PCF8574, MCP23017/23S17, PCA9555, TCA9535, TCA6416A,
PCA9548A)** · **motor sürücü (A4988, DRV8825, TMC2209, DRV8833, DRV8871,
TB6612FNG, L293D, L298N)** · **gate driver (DRV8323, IR2110, IR2104, TLP250)** ·
**LED/PWM sürücü (MAX7219, PCA9685, ULN2803A)** · **izolatör (PC817, 6N137,
ISO7721, ADuM1201)** · **güç anahtarı (TPS22918, TPS2553)** · **akım algılama
(ACS712, INA240, INA219, INA226)**

## Elektriksel blok (`electrical`) — devre analizini besler

Kayıtların bir bölümünde (şu an 68 kayıt) parçanın **kaç volt ile çalıştığı ve
kaç mA çektiği** yapılandırılmış olarak durur. `pcbai` bu veriyi kartın gerçek
bağlantılarıyla birleştirip `electrical` analizini üretir (besleme gerilimi
uyumu, ray akım bütçesi, pin sınırları).

```json
"electrical": {
  "supply": [{"name": "VDD", "pins": ["16"], "v_min": 2.5, "v_typ": 3.3,
              "v_max": 6.0, "i_typ_ma": 0.04, "i_max_ma": 0.1}],
  "ground_pins": ["8"],
  "logic": {"vih_min": 2.0, "vil_max": 0.8},
  "io_current_max_ma": 25,
  "pins": {"13": {"type": "open_drain", "i_max_ma": 25, "note": "pull-up gerekir"}},
  "i_out_max_ma": 1000,
  "isolation_v": 5000
}
```

Alanların tamamı **opsiyoneldir**; verilmeyen alan için kontrol yapılmaz
(uydurma değer üretilmez). `pins[].type`: `power_in`, `gnd`, `input`, `output`,
`open_drain`, `open_collector`, `bidir`, `analog`, `nc`.
Regülatörlerde `i_out_max_ma` çıkış kapasitesidir → ray bütçesi hesabında
kullanılır.

## Dışarıdan kayıt alma: `pcbai icdb --import`

LLM'den (Gemini/ChatGPT/kurum içi model) toplu parça bilgisi geldiğinde
birleştirip veritabanına işler:

```bash
pcbai icdb --import cevap.json --import-out birlesik.json   # birleştir + işle
pcbai icdb --import a.json b.json c.json                    # birden çok kaynak
pcbai icdb --import cevap.txt --dry-run                     # önce ne olacağına bak
pcbai icdb --import cevap.json --overwrite                  # gelen kayıt esas olsun
```

Girdi biçiminde toleranslıdır — hepsi kabul edilir:

| Biçim | Örnek |
|---|---|
| tek kayıt | `{"part_number": "MAX3232", …}` |
| kayıt listesi | `[{…}, {…}]` |
| parça no anahtarlı | `{"MAX3232": {…}, "LM358": {…}}` |
| şablon başlıklı cevap | `{"1. TEMEL BİLGİLER": {…}, "NE İŞE YARAR?": …}` |
| kod bloğuna sarılmış / arka arkaya birden çok JSON | ```` ```json … ``` ```` |

Aynı parça birden çok kaynakta geçerse **birleştirilir**: dolu alan boş alanı
ezmez, listeler birleşir, pinler numaraya göre tekilleşir. Veritabanında zaten
varsa varsayılan davranış **tamamlayıcıdır** — mevcut kaydın dolu alanlarına
dokunulmaz, yalnız boşluklar dolar (`--overwrite` bunu tersine çevirir). Kayıt
hangi dosyadaysa **o dosya** güncellenir; ikinci bir dosya açılmaz. İşlem
sonunda denetim (`--audit`) otomatik çalışır.

## Denetim: `pcbai icdb --audit`

Kayıtları iki ayrı soruya göre denetler:

```bash
pcbai icdb --audit                          # özet + bulgular
pcbai icdb --audit --audit-csv kapsam.csv   # parça başına doluluk tablosu
```

- **hata** — kaydın KENDİ içinde kanıtlanabilir çelişki: `pinler` ile
  `electrical` arasında pin tipi çelişkisi, toprak/besleme pininin güç
  tipinde olmaması, aynı pinin iki kez yazılması, `parca_numarasi` ile
  `part_number` uyuşmazlığı ve **bir sorgunun yanlış kayda yönlenmesi**.
- **uyarı** — şüpheli/eksik yazılmış değer (anlamsız `-`/`TBD`, birimsiz
  sayı). Adet bildiren başlıklar (`kanal: 4`) muaftır.
- **eksik** — şablon alanı boş; hata değil, doldurulacak iş.

> **Datasheet karşılaştırması bu aracın işi değildir.** Bir değerin
> datasheet'te gerçekten öyle yazdığını ancak datasheet okunarak
> söyleyebilirsiniz. `--audit-csv` çıktısı bu işi sıraya koymak içindir:
> hangi parçanın hangi alanı eksik, tek tabloda görürsünüz.

### Seri öneki tuzağı (gerçek bir hata)

Kısa seri öneklerinde (3 karakter) **kuyruk şekli** kuralı vardır: kuyruk
tamamen rakamsa eşleşme YAPILMAZ. Pasif aile numaralarının kuyruğunda hep
harf bulunur (`GRM155R61A105KE15`, `TPSD226K025R0200`), entegre numaraları
ise "harf öneki + rakam"dır (`TPS62130`). Bu kural olmadan AVX'in `TPS`
tantal ailesi TI'nin bütün TPS güç entegrelerini yutuyordu — `TPS62130`
sorgusu tantal kondansatör kaydından cevap alıyordu.

## Kayıt biçimi

Dosya başına bir kayıt (`<PN>.json`) **veya** tek dosyada toplu liste/sözlük.
Zorunlu alan yalnızca `part_number`.

Kayıt, LLM'e sorulan **datasheet şablonuyla birebir aynı** dört bölümü taşır
(şablon: [`docs/datasheet_prompt.txt`](../../docs/datasheet_prompt.txt)):

| Bölüm | Alan | İçerik |
|---|---|---|
| 1. TEMEL BİLGİLER | `temel_bilgiler` | `uretici` · `parca_numarasi` · `komponent_tipi` · `urun_ailesi` · `kullanim_amaci` · `tanim` |
| 2. NE İŞE YARAR? | `ne_ise_yarar` | devrede ne yaptığı, nasıl çalıştığı |
| 3. TEKNİK ÖZELLİKLER | `teknik_ozellikler` | `{"başlık": "değer"}` — yalnız parça için geçerli olanlar |
| 4. PİNLER | `pinler` (+ `pin_gruplari`) | pin başına `pin` · `ad` · `tip` · `gorev` · `elektriksel` · `baglanti` · `notlar` |

```json
{
  "part_number": "AMS1117-3.3",
  "temel_bilgiler": {
    "uretici": "Advanced Monolithic Systems",
    "parca_numarasi": "AMS1117-3.3",
    "komponent_tipi": "LDO gerilim regülatörü (sabit 3.3 V)",
    "tanim": "1 A, sabit 3.3 V çıkışlı düşük düşümlü doğrusal regülatör, SOT-223."
  },
  "ne_ise_yarar": "Dahili bant aralığı referansı ve hata yükselteci …",
  "teknik_ozellikler": {"cikis": "3.3 V ±%1", "akim": "1 A (maks)"},
  "pinler": [
    {"pin": "3", "ad": "VIN", "tip": "power_in", "gorev": "Giriş, tipik 5 V"}
  ]
}
```

Ayrıca: `aliases`, `series_prefix`, `notes`, `datasheet`, `source`,
`electrical` (yukarıya bakın) ve kılıfa göre pin numarası değişen parçalar
için `pin_functions`.

**Türev alanlar dosyada tutulmaz.** `manufacturer`, `category`, `summary`,
`how_it_works`, `key_specs` ve `pinout` yüklemede yukarıdaki dört bölümden
hesaplanır; devre analizi, kart JSON'u ve doğrulama bunları okumaya devam
eder. Tek doğruluk kaynağı dört bölümdür — aynı bilgi iki yerde durup
birbirinden ayrı düşmez.

**Eski (v1) kayıtlar çalışmaya devam eder:** dört bölüm yoksa türev
alanlardan kurulur. Dosyaları kalıcı çevirmek için:

```bash
python -m pcbai.knowledge.icdb_migrate --kuru-calistir ~/.pcbai/ic_bilgi  # deneme
python -m pcbai.knowledge.icdb_migrate ~/.pcbai/ic_bilgi                  # yaz
```

Dönüşüm kayıpsızdır: araç her kayıtta türev alanların aynı kaldığını doğrular,
kalmıyorsa o dosyaya dokunmaz ve uyarır.

### `pinler` / türev `pinout` — pin künyesi (ad · tip · görev)

Her pin için üç alan tutulur; kart JSON'unda pinlerin `name` / `pintype` /
`function` alanları buradan dolar:

```json
"pinout": {
  "1": {"name": "SCL",  "type": "input",    "desc": "I2C saat girişi; pull-up gerekir"},
  "2": {"name": "GND",  "type": "power_in", "desc": "Sistem toprağı"},
  "6": {"name": "SDA",  "type": "bidirectional", "desc": "I2C veri hattı, açık drain"}
}
```

Geçerli `type` değerleri: `input`, `output`, `bidirectional`, `power_in`,
`power_out`, `open_collector`, `passive`, `no_connect`, `unspecified`
(boş bırakılabilir — emin değilseniz **yazmayın**).

Açıklamalar **hap bilgi** olmalı: tek satır, en fazla bir iki cümle.

Eski düz metin biçimi (`"3": "RSTb (aktif-düşük reset)"`) hâlâ okunur; kalıcı
çevirmek için: `pcbai icdb --migrate-pins` (önce `--dry-run` ile bakın).

**Eksik tipleri LLM ile tamamlama.** Çevrilen eski kayıtlarda yön bildiren
tipler (giriş/çıkış) boş kalır — ad sezgisiyle yön uydurmak ERC'de sahte
çakışma üretirdi. Bunları LLM'e sordurmak için:

```bash
pcbai icdb --refresh-pins --dry-run        # eksiği olan TÜM kayıtlar (deneme)
pcbai icdb --refresh-pins                  # gerçekten yaz
pcbai icdb --refresh-pins CP2102N STM32F407VGT6   # yalnız bu parçalar
pcbai icdb --refresh-pins --limit 20       # oturum başına 20 parça sor
```

Yalnız **boş** `type`/`desc` alanları dolar; mevcut ad/tip/görev asla
değişmez, elle girilmiş kayıtlar korunur. Eşleşme pin ADINA göre yapılır
(model başka kılıfın numaralarını verse bile yanlış pine yazılmaz). Dolduran
kayda `pinout_source: "llm"` düşülür. Kayıtta hiç olmayan pinleri de eklemek
için `--add-pins` (numara kılıfa göre değişebilir — dikkatli kullanın).
`--add-pins` ayrıca **künyesi hiç olmayan** kayıtları da aday yapar: o
kayıtlarda ezilecek bilgi olmadığı için künye sıfırdan kurulur.

`--only-ics` ile yalnız **entegreler** işlenir; direnç/kondansatör/diyot gibi
pasif ve ayrık parça kayıtları atlanır (onlarda pin künyesi anlamsızdır).
Eleme iki kanıta bakar: `series_prefix` (yalnız pasif ailelerinde bulunur) ve
kategori metninin başı. "LED sürücü", "diyot denetleyicisi" gibi entegreler
elenmez; kategorisi olmayan kayıt entegre sayılır. Parça numarası açıkça
verilirse süzgeç devreye girmez.

### Uzun açıklamaları kısaltma (`--refresh-summaries`)

`how_it_works` alanı uzun kalmış kayıtları LLM'e "hap bilgi" biçiminde
yeniden yazdırır:

```bash
pcbai icdb --refresh-summaries --dry-run     # 200 karakteri aşan TÜM kayıtlar
pcbai icdb --refresh-summaries MAX3232       # yalnız bu parça
pcbai icdb --refresh-summaries --max-len 300 --limit 20
```

Pin künyesinin aksine burada **mevcut metin değişir**, bu yüzden üç koruma
vardır: (1) yeni metin eskisinden kısa değilse yazılmaz, (2) eski metin
`details` alanında saklanır (elle yazılmış ayrıntı kaybolmaz, geri
alınabilir), (3) model parçayı tanımazsa kayıt olduğu gibi kalır. Değişen
kayda `summary_source: "llm"` düşülür.

**Eşleştirme:** netlist pin ADI varsa künye ada göre eşlenir (pin numarası
kılıfa göre değişir; numaraya güvenmek bir pinin görevini başka pine yazardı).
Ad yoksa numara kullanılır.

- `source: "manuel"` → yüksek güvenle sunulur (kurum onaylı içerik).
- `source: "llm"` → LLM'den otomatik kaydedilmiş demektir; düşük güven +
  "datasheet ile doğrulanmadı" notuyla sunulur ve elle girilen kayıt onu ezer
  (tersi asla olmaz).

Eşleşme: birebir → `aliases` → aile öneki (≥7 karakter; `STM32F407` kaydı
`STM32F407VGT6`'yı da karşılar).
