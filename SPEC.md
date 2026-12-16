# PCB Kart Analiz Arayüzü: Şartname (SPEC)

Bu belge, bir elektronik kartın netlist'ini ve datasheet'lerini analiz edip test amaçlı bilgi JSON'u üreten masaüstü uygulamasının tam tanımıdır. Claude Code bu belgeyi uygulamanın tek doğru kaynağı olarak kullanır. Belirsiz bir nokta olursa varsayım yapmadan önce kullanıcıya sorar.

---

## 1. Amaç

Girdi: `netlist.json` + datasheet JSON klasörü.
Çıktı: Kartı tam anlamıyla anlatan **kart bilgi JSON'u**. Bu JSON daha sonra şu işler için kullanılacak:
- test arıza analizi
- yeni test tasarımı
- kullanıcı bilgilendirme

Bakış açısı: **elektrik-elektronik kart test tasarım uzmanı**.

Temel zorluk: Netlist ve datasheet'lerin tamamı modelin token limitine (256k / 512k) sığmaz ve çok uzun bağlamda ayrıntılar kaçar. Çözüm: **bilgiyi kodla ön işleyip, modellere fonksiyonel blok bazında parça parça vermek.**

---

## 2. Güvenlik ve çalışma kuralları (ÖNEMLİ)

1. Gerçek netlist ve datasheet'ler gizlidir. Analiz sırasında veri **yalnızca kullanıcının girdiği şirket içi API adreslerine** gider. Başka hiçbir yere (telemetri, log servisi, harici API) veri gönderilmez.
2. Claude Code geliştirme sırasında gerçek `netlist.json` ve datasheet dosyalarını **Read ile açmaz, cat/head ile yazdırmaz**. Gerçek dosyaların yapısını öğrenmek için `tools/inspect_netlist.py` çalıştırılır. Bu script yalnızca anahtar adları, eleman sayıları, alan tipleri ve en fazla 1-2 maskelenmiş örnek yazar. Claude Code yalnızca bu özeti okur.
3. Geliştirme ve testler **sentetik veriyle** yapılır (`tests/fixtures/`). Sahte bir OpenAI uyumlu sunucu (`tests/mock_llm_server.py`) ile test edilir.
4. API anahtarları dosyaya düz metin yazılmaz. İşletim sistemi anahtar deposu (`keyring`) kullanılır. Anahtar yoksa ortam değişkeni, o da yoksa oturumluk bellek. **Depo kullanılamıyorsa (kullanıcı bildirimi, 2026-11-10: ağ klasöründen açılan .exe başka bilgisayarda açılışta `CredRead` 1312 "A specified logon session does not exist" ile çöktü):** deponun her türlü hatası yakalanır, depo o oturumda bir daha denenmez, anahtar ortam değişkeninden veya oturum belleğinden okunur; Ayarlar'da anahtar durumunun yanında "Windows anahtar deposu bu oturumda kullanılamıyor" yazar (`keystore.keyring_unavailable`).
5. Loglara ham netlist veya model istemi tamamının yazılması varsayılan olarak kapalıdır. Hata ayıklama modu ayrı bir ayardır.
6. Veri kaynağı olarak bilinmeyen alan veya kayıp bilgi için **uydurma yapılmaz**. Bilinmeyen `null` olur ve `uncertainties` listesine yazılır.

---

## 3. Teknoloji

- Python 3.11+
- Arayüz: PySide6 (masaüstü)
- HTTP: `httpx` (SSL doğrulama kapatılabilir/özel CA verilebilir, zaman aşımı ayarlı)
- Doğrulama: `jsonschema` veya `pydantic`
- Grafik: `networkx` (bağlantı grafiği ve blok ayırma)
- PDF okuma: `pypdfium2` (tasarım kontrolü raporunda datasheet/şematik arama ve kesit)
- Test: `pytest`
- Paket: `pyproject.toml`, kurulum `pip install -e .`

Önerilen yapı:

```
pcb_analyzer/
  CLAUDE.md
  SPEC.md
  pyproject.toml
  tools/inspect_netlist.py
  src/pcb_analyzer/
    config.py            # model ayarları, eşikler, regex listeleri
    netlist/loader.py    # parse + iç tutarlılık kontrolü
    netlist/graph.py     # networkx grafiği
    datasheets/loader.py # klasör tarama + MPN eşleştirme
    rails.py             # besleme/ground tespiti
    blocks.py            # fonksiyonel blok ayırma
    discrepancy.py       # datasheet <-> netlist uyumsuzluk tespiti
    tokens.py            # token tahmini + kalibrasyon
    llm/client.py        # OpenAI uyumlu istemci, retry, usage okuma
    llm/prompts.py       # üretici ve hakem istemleri
    pipeline/produce.py  # üretim aşaması
    pipeline/judge.py    # çapraz skorlama
    pipeline/validate.py # kod ile doğrulama skoru
    pipeline/merge.py    # merged_best.json
    pipeline/summary.py  # kart özeti
    design_review.py     # tasarım kontrolü (sorular Excel'den)
    pdf_report.py        # tasarım kontrolü PDF raporu (datasheet/şematik kesitleri)
    question_sheet.py    # soru listesi Excel okuma + şablon
    schema/board_info.schema.json
    ui/                  # PySide6 pencereleri
  tests/
    fixtures/
    mock_llm_server.py
```

---

## 4. Girdi formatları

Gerçek dosyalar henüz görülmedi. Aşağıdakiler kullanıcının gönderdiği **örnek parçalardan** çıkarıldı. `tools/inspect_netlist.py` ile gerçek yapı doğrulanmalı, farklıysa kullanıcıya sorulup bu bölüm güncellenmeli.

### 4.1 netlist.json

Yapı, kullanıcının gönderdiği **maskelenmiş gerçek örnekle doğrulandı** (2026-10-12). Netlist, ODB++ (`.tgz`) ve BOM (`_bom_filled.xlsx`) dosyalarından bir dönüştürücüyle üretiliyor.

```json
{
  "board": {
    "name": "...", "source_files": ["....tgz", "..._bom_filled.xlsx"],
    "generated_at": "2026-10-11T12:43:43+00:00", "schema_version": "1.0",
    "stats": { "components": 478, "nets": 220, "circuits": 1, "pins": 1190 }
  },
  "components": [
    { "refdes": "...", "part_number": "...", "manufacturer_pn": "...", "type": "Capacitor",
      "value": "...", "manufacturer": "...", "description": "...", "populated": true,
      "pins": [ { "pin": "1", "net": "..." }, { "pin": "2", "net": "..." } ] },
    { "refdes": "...", "part_number": "...", "manufacturer_pn": "...", "manufacturer": "...",
      "description": "...", "populated": true,
      "pins": [ { "pin": "1", "net": "..." } ] },
    { "refdes": "...", "type": "Transformer", "populated": true,
      "pins": [ { "pin": "1", "net": "..." } ] }
  ],
  "nets": [
    { "name": "...", "class": "signal|power|ground",
      "connections": [ { "refdes": "...", "pin": "1" } ] }
  ],
  "warnings": [ "dönüştürücünün Türkçe uyarı metinleri" ]
}
```

Doğrulanan noktalar:
- Üst düzeyde `board` (ad, kaynak dosyalar, istatistikler) ve `warnings` (dönüştürücü uyarıları) var. Loader `board.stats` sayılarını gerçek sayımlarla karşılaştırır, fark varsa `netlist_issues`'a yazar. `warnings` metinleri kullanıcıya yükleme özetinde gösterilir ve `meta` içinde saklanır.
- Pasif değer alanının adı `value`. Dönüştürücü bazı değerleri üretici parça numarasından çıkarıyor; bu durumda `value_source: "mpn"` alanı olabilir. `value_source: "mpn"` olan değerler kesin kabul edilmez.
- **`type` alanı her parçada yok.** Pasiflerde var (`Capacitor`, `FerriteBead`, `Transformer` ...), örnekteki entegrelerde yok. Entegre tanıma bu yüzden çoğunlukla (b) datasheet ve (c) "pasif değil" kurallarına dayanır. Tür karşılaştırması büyük/küçük harf ve tire/boşluk farkı gözetmeden yapılır (`FerriteBead` = `Ferrite-Bead`).
- BOM'da bulunmayan parçalarda yalnızca `refdes`, `type`, `populated`, `pins` var. Eksik alanlar `null` kabul edilir.
- **Tür tamamlama (kullanıcı kararı, 2026-10-12):** `type` yoksa veya `unknown` (ve benzeri: boş, `n/a`, `?`) ise:
  1. Datasheet eşleştiyse datasheet `"1. TEMEL BİLGİLER" -> "Tip"` alanı yazılır (`type_source: "datasheet"`).
  2. Datasheet yoksa model `manufacturer_pn`, `description` ve `manufacturer` bilgisinden türü çıkarır (`type_source: "model"`). Modele bağlantı bilgisi gitmez. **Tür serbesttir (kullanıcı isteği, 2026-10-23):** `component_types.TYPE_VOCABULARY` yalnız önerilen adlardır (istemde `suggested_types`), kısıtlama değildir; model listede olmayan türü de yazar (LED, Buzzer, TVS Diode…; eş anlamlılar listedeki ada çevrilir, en fazla 40 karakter). Model ayrıca `category` (`ic|passive|discrete|connector|test_point|mechanical`) bildirir; tür pasif/ayrık/konnektör listelerinde tanınmıyorsa sınıflandırma bu sınıfa göre yapılır (`category_hint`; mekanik = ayrık; refdes öneki TP/J… önce gelir; kullanıcı türü değiştirirse silinir). Serbest tür listedeki bir ada açıkça karşılık geliyorsa (`canonical_type`: "Ceramic Capacitor", "MLCC" → Capacitor, "TVS Diode" → Diode; birden çok sözcükte sondaki) listedeki ad kullanılır, modelin yazdığı `model_type` olarak gösterilir. **Açıklama kuralı (kullanıcı bildirimi, 2026-10-27: C önekli, açıklamasında CAP olan parça kapasitör işaretlenmedi):** açıklamada tek bir türü gösteren sözcük (CAP/MLCC, RES, IND, FERRITE/BEAD, DIODE/TVS, LED, XTAL, FUSE, RELAY, MOSFET, CONN/HEADER…) varsa ve entegre sözcüğü (DRIVER, CONTROLLER, IC, REGULATOR, ADC, ARRAY…) yoksa kod türü önerir (`type_source: "description"`); refdes öneki de aynı türü gösteriyorsa (C+CAP, R+RES, J+HEADER) öneri kesindir ve parça modele sorulmaz, göstermiyorsa kural yalnız modelin emin olmadığı/cevap vermediği parçada kullanılır; model farklı tür derse gerekçeye kuralın türü yazılır. Emin değilse `Unknown` der; tür `null` kalır ve `uncertainties`'e girer. MPN ve açıklaması da olmayan parça modele sorulmaz. **Diyot türleri (kullanıcı isteği, 2026-11-29):** `Zener-Diode`, `Schottky-Diode`, `TVS-Diode` ayrı türlerdir (önce "zener", "tvs" yazılınca "Diode"a çevriliyordu): listede ve tür kutularında görünür, "zener diyot", "Zener Diode", "Schottky Barrier Diode" bu adlara çevrilir; pasif sayılır, DC çözümünde diyottur. Açıklama kuralı ZENER/SCHOTTKY/TVS sözcüğünü özel türe, DIODE/RECTIFIER'ı "Diode"a götürür; ikisi birlikteyse ("DIODE ZENER 5V1") özel tür geçerlidir. D öneki bütün diyot türleriyle, ZD öneki zener ile uyuşur; netlist türü "Diode" iken açıklamada ZENER geçmesi tür çelişkisi sayılmaz.
  3. Netlist'te tür varsa (`type_source: "netlist"`) hiçbiri onu değiştirmez. Ham değer `raw_type` olarak saklanır.
  Tür değişince parça sınıflandırması (entegre/pasif) yenilenir. Model çağrısı Girdi ekranındaki "Eksik türler için yapay zekâya sor" düğmesiyle, ray onayından önce yapılır.
  **Kullanıcı onayı (kullanıcı isteği, 2026-10-19):** model `description` alanını esas alır (istemde `reference_field: "description"`, MPN/üretici destekleyici). Öneriler kendiliğinden uygulanmaz; "Datasheet'siz entegreler ve türü eksik parçalar" tablosunda öneri, gerekçe, işaret kutusu ve düzenlenebilir tür kutusu vardır. Kullanıcı satırları işaretleyip ("Tümünü seç": tür hücresi dolu tüm satırlar; "Seçimi kaldır") "Seçilenleri uygula" der; datasheet'i olan parçalar tabloda yoktur (tür datasheet'ten gelir); türü kendisi de yazabilir (Türkçe adlar `normalize_user_type` ile listeye çevrilir: direnç → Resistor, kondansatör → Capacitor…; listede yoksa yazıldığı gibi). Öneri aynen kabul edildiyse önerinin kaynağı (`type_source: "model"` veya `"description"`), değiştirildiyse/elle yazıldıysa `"user"`; netlist türü olan parça da kullanıcı tarafından değiştirilebilir (ham değer `raw_type`). **Netlist türü açıklamayla çelişirse (kullanıcı bildirimi, 2026-11-08: C22, açıklama "CAP,330PF(50V…", netlist türü "Logic"; türü dolu olduğu için hiç önerilmiyor, entegre sayılıyordu):** dizili, türü netlist'ten gelen parçada açıklama kuralı ile refdes öneki aynı türü gösteriyor ve netlist türü bundan farklıysa (`type_conflicts`) parça yüklemede tür tablosuna kod önerisiyle (`type_source: "description"`, gerekçede "netlist türü 'Logic' açıklamayla çelişiyor") gelir, Tutarsızlıklar listesine `tür çelişkisi` satırı yazılır, özet satırında sayısı görünür. Öneri kendiliğinden uygulanmaz; uygulanınca ham tür `raw_type`'ta kalır ve sınıflandırma yenilenir.
- `pintype` kaynak dosyada yok; dönüştürücü bazı pinler için **çıkarımla** dolduruyor (net sınıfından, pasif parçadan). Yönü bildiren tipler yalnız IC veritabanı kaydından geliyor. Bu yüzden `pintype` ray tespitinde yalnızca zayıf kanıttır.
- Net'lerde `class` alanı var: `signal`, `power`, `ground`. Ray tespitinde ayrı bir kaynak olarak kullanılır (bkz. 5 Adım 1).
- Bağlantı bilgisi iki yerde var (`components[].pins` ve `nets[].connections`). Loader ikisini çapraz kontrol eder, tutarsızlıkları `netlist_issues` olarak raporlar. Örnekte dönüştürücü 221 net okuduğunu söylerken `stats.nets` 220; bu tür farklar da raporlanır.
- `populated: false` olan parçalar (DNP) bağlantı grafiğinden çıkarılır, ama bileşen listesinde kalır ve `dnp_impact` için kullanılır. Gerekçe `dnp_note` alanındadır.
- **`part_number` yoksa dizili değil (kullanıcı kararı, 2026-11-08):** BOM'da bulunmayan parçada `part_number` alanı yoktur; böyle bir parça `populated: true` yazsa da dizili değil (DNP) sayılır (`thresholds.dnp_without_part_number`, varsayılan açık, Ayarlar → Eşikler; değişiklik netlist yeniden yüklenince uygulanır). Test noktaları (refdes öneki TP veya tür TestPoint) BOM'da olmayan bakır pedlerdir, dizili kalır. Parçaya `dnp_note: "part_number yok (BOM'da yok): dizili değil sayıldı"` yazılır ve Girdi ekranında tek satırlık `dnp_no_part_number` uyarısı (sayı ve refdes listesi) çıkar. Kütüphane varsayılanı kapalıdır (`load_board(dnp_without_part_number=False)`); arayüz ve CLI ayarı verir. Dizili olmayan parçalar (hangi kuralla olursa olsun) Girdi ekranının "Datasheet'siz entegreler ve türü eksik parçalar" tablosunda listelenmez, datasheet'siz entegre sayısına ve belirsizliklere girmez, tür için yapay zekâya sorulmaz.
- `/N$13935` gibi otomatik net adları tek başına anlam taşımaz, anlamı komşu parçalardan çıkarılır.
- Konnektör ve test noktaları `type` alanından ve refdes öneklerinden tanınır (liste ayarlanabilir). **Kullanıcının kartlarındaki önekler (2026-11-15):** `TR` transistör (ayrık, 2026-12-07), `T` (T101, T11) test noktası, `FP` fiducial (ayrık, entegre sayılmaz), `IND` bobin ve `ZD` zener diyot (pasif; seri yol/ferrit-bobin kurallarında `IND` de bobindir), `K` ve `KN` konnektör (röle önekli değildir; röle türünden — "Relay" — ya da `RLY` önekinden tanınır). Türü olan parça (ör. `T3` "Transformer", türü "Relay" olan `K5`) önekten önce türünden sınıflanır. Kayıtlı ayardaki önek listeleri eski varsayılanla aynıysa yüklemede yeni varsayılana yükseltilir; değiştirilmiş listeye dokunulmaz.

Henüz netleşmeyenler (kullanıcıya soruldu):
- Gerçek refdes'lerin standart önek kullanıp kullanmadığı (R, C, U, J, TP ...).
- `type` alanının gerçek dosyada aldığı tüm değerler (`inspect_netlist.py --show-values type,class,pintype,value_source` ile).
- `board.stats.circuits` ve "devre gruplama" bilgisinin parça veya net düzeyinde bir alana yazılıp yazılmadığı.
- Tek pinli `Transformer` parçalarının gerçekte ne olduğu.

### 4.2 Datasheet JSON (parça başına bir dosya)

Dosya adı ve içindeki `"Parça numarası (MPN)"` alanı netlist'teki `manufacturer_pn` ile eşleşir. Yapı (Türkçe anahtarlar):
- `"1. TEMEL BİLGİLER"`: üretici, MPN, tip, ürün ailesi, tanım
- `"2. NE İŞE YARAR?"`: açıklama
- `"3. TEKNİK ÖZELLİKLER"`: besleme, lojik seviyeler, zamanlar, sıcaklık vb. (alan seti parçaya göre değişir, bazı değerler `"Datasheet'te bulunmuyor"`)
- `"4. PINLER VE PIN FONKSİYONLARI"`: liste; her eleman `Pin numarası`, `Pin adı`, `Görevi`, `Elektriksel karakteristiği`, `Bağlantı şekli`, `Önemli diğer elektriksel ayrıntılar`

**Datasheet JSON'ları mutlak doğru kabul edilmez.** Bunlar muhtemelen PDF'ten bir AI ile üretildi. Kanıt: DG449 JSON'unda parça SPST, pin 6 ve 8 "NC (bağlantısız)" denmiş, ama netlist'te parça `SPDT` ve pin 6'ya bir kontrol sinyali bağlı. "NC" büyük olasılıkla "Normally Closed" demek. Böyle durumlar `discrepancies` olarak işaretlenir ve modele iki kaynak da gösterilir.

Dosya okuma: UTF-8 (BOM'lu da) olmazsa Windows Türkçe (cp1254) denenir ve bildirilir; kökü nesne listesi olan dosyada her nesne ayrı datasheet'tir. Aynı MPN'e birden fazla dosya varsa `duplicate_mpn` bildirilir, pin listesi en dolu olan seçilir ve eşleşme "gözden geçir" olarak işaretlenir.

**Pin alanı adları (kullanıcı bildirimi, 2026-11-03: tüm entegrelerde `datasheet_function`, `datasheet_electrical`, `datasheet_connection` boş geliyordu):** pin kaydındaki anahtarlar tam ad yerine sözcükle tanınır (`pin_field`): numara (Pin No, Pin, numara), ad (Pin adı, Name, Sinyal adı), görev (Görevi, Pin görevi, Fonksiyon, Function, Açıklama, Tanım), elektriksel (Elektriksel karakteristik, Seviye), bağlantı (Bağlantı şekli, Bağlantı, Önerilen…, Kullanım), diğer (Önemli diğer…, Ayrıntı, Detay, Not). İç içe nesne/liste değerleri düz metne açılır. Pin numarası "Pin 1", "01", sayı, "4, 8", "4/8", "4-6", "9 ve 10" biçimlerinde okunur (çok pinli kayıt her pine yazılır). Tanınmayan anahtarlar `unknown_pin_fields`, hiçbir pinde görev/elektriksel/bağlantı bilgisi olmayan dosya `empty_pin_fields` (alan adlarıyla) olarak Girdi ekranının sorunlar listesinde bildirilir. **Kullanıcının datasheet biçimi (2026-11-03):** bölüm ve alan adları alt çizgili olabilir (`1_TEMEL_BILGILER`, `parca_numarasi_MPN`, `komponent_tipi`, `4_PINLER_VE_PIN_FONKSIYONLARI`); anahtarlar `key_fold` ile (alt çizgi/tire/nokta = boşluk) karşılaştırılır. Pin bölümü nesne olabilir (`pinler` listesi + `pin_dizilimi`, `pin_calisma_ozeti`); pin kaydındaki `onemi` ayrıntıya eklenir. 1-4 dışındaki bölümler (ör. `TEST_MUHENDISLIGI_ACISINDAN_ONEMLI_NOTLAR`) ve pin bölümü ekleri `notes` olarak modele gider ve bileşende `datasheet_notes` olarak yazılır. Tür alanı, son sözcüğü tip/tür/type olan anahtardır (paket/montaj tipi hariç). "N.C. (No Connect)" adlı pin bağlantısız sayılır. İç içe teknik özellik nesneleri modele olduğu gibi gider; kodun gerilim aralığı kontrolleri yalnız üst düzeydeki metin değerleri kullanır (iç içe değerden yanlış aralık çıkarılmasın). **LTC2852 biçimi (kullanıcı datasheet'i, 2026-11-08):** MPN alanına açıklama da yazılabilir ("LTC2852MPDD#TRPBF. Md başlığında…"), yalnız ilk sözcük MPN alınır; pin listesi `Pin_Listesi` gibi herhangi bir adla nesne içinde olabilir; "11 (Exposed Pad)" pin numarası "11" okunur, "Exposed Pad (GND)" adlı pin parantez içindeki adla besleme/ground tanınır; gerilim aralığı "3V ≤ VCC ≤ 3.6V" biçiminde de okunur ve aynı metindeki mutlak maksimum kısmı ("Absolute maximum…", "mutlak maks…") çalışma aralığı sayılmaz (önce "–0.3V to 7V" alınıyordu); 5-15 numaralı ek bölümler (mutlak maksimum, doğrulama kontrol listesi, belirsizlikler…) `notes` olarak modele gider; "Datasheet'te belirtilmemiştir." ve "Geçerli değildir." değerleri modele gönderilmez. **Analize giden ek bölümler (kullanıcı kararı, 2026-11-10: büyük bloklarda istekler pencereyi aşıyordu):** 1-4 (temel bilgiler, ne işe yarar, teknik özellikler, pinler; pin bölümünün ekleri dahil) her zaman gider; 1-4 dışındaki bölümlerden yalnız adı `patterns.analysis_note_sections` desenlerinden birini içerenler (varsayılan: test, mutlak, absolute, abs max — test mühendisliği notları ve mutlak maksimum değerler) blok/hakem girdisine girer. Diğerleri (doğrulama kontrol listesi, belirsizlikler…) yalnız bileşenin `datasheet_notes` alanında ve soru-cevapta (kart yüklüyse datasheet tamamıyla) kullanılır. Liste Ayarlar → desenlerde düzenlenir, boşsa ek bölüm gitmez; değişiklik netlist yeniden yüklenince uygulanır (`LoadedBoard.note_sections`; datasheet girdisi değiştiği için blok kayıtları yenilenir). **LT6700 biçimi (2026-11-08):** pin kaydındaki `Paket` alanı pin bilgisi sayılmaz (tanınmayan alan uyarısı çıkmaz); pin adlarında tipografik tire ve işaret sonrası boşluk düzeltilir ("–INB" → "-INB", "+ INA" → "+INA"); netlist'te bulunmayan exposed pad / termal ped (ad ya da görevde "exposed pad", "thermal pad", "EP"…) `pin_count_mismatch` sayımına ve besleme/ground pin kontrollerine girmez (önce "besleme pini raya bağlı değil" üretiyordu). **Dosya adı ve MPN (2026-11-08):** MPN alanındaki açıklama yalnız cümle sonu (". "), parantez, `;` ve ", " noktasından kesilir; boşluklu MPN ("RTV 3145 CLEAR") korunur. Dosya adında üretici öneki olabilir ("ANALOG_DEVICES_LTC2852MPDD_TRPBF", "DOW_CORNING_RTV_3145_CLEAR"): MPN alanı eşleşmezse dosya adının `_`/boşlukla ayrılmış sondaki parçaları (en az 5 karakter, rakam içeren) denenir (`file_suffix`, "dosya adından (kontrol edin)").

Eşleşme kuralları: büyük/küçük harf ve sonek farkını (`-T1-E3`, bant/makara kodları) normalize ederek eşleştir. Eşleşmeyen parçalar `datasheet_status: "missing"` olur. Bu parçalar yalnızca tip, değer ve bağlantılarla analiz edilir.

---

## 5. İş akışı (pipeline)

### Adım 0. Yükleme ve iç kontrol
Netlist'i yükle, iki bağlantı kaynağını çapraz kontrol et, DNP parçaları ayır, datasheet'leri tara ve eşleştir. Özet göster: bileşen sayısı, DNP sayısı, eşleşen/eşleşmeyen datasheet sayısı.

### Adım 1. Besleme ve ground onayı (kullanıcı adımı)
Analiz başlamadan önce kullanıcıya liste gösterilir. Hiçbir model çağrılmadan önce bu adım tamamlanır.

**Aday tespiti (modelsiz):**
1. İsimden (regex). Net adındaki hiyerarşi öneki (`/`, `/BLOK/`) ve büyük/küçük harf yok sayılır, desenler tam eşleşme için sabitlenir.
   - Pozitif besleme: `VCC`, `VDD`, `AVDD`, `DVDD`, `VBAT`, `VBUS`, `VIN`, `+5V`, `5V`, `3V3`, `1V8`, `+3.3V`, `12V`, `V+` (sonek `_A`, `_FILT` olabilir)
   - Negatif besleme: `-5V`, `-12V`, `VEE`, `VNEG`, `V-`
   - Ground: `GND`, `GROUND`, `AGND`, `DGND`, `PGND`, `SGND`, `VSS`, `AVSS`, `CHASSIS`, `EARTH`, `0V`
   - `VREF` gibi belirsiz adlar "olası" etiketlenir. `TIA_GAIN_SELECT_IN` içindeki "IN" besleme sayılmaz.
   - Desen listesi arayüzden düzenlenebilir (örn. `PWR_3P3` eklenebilir).
2. Net sınıfından: netlist `nets[].class` değeri `power` veya `ground` ise aday olur (tespit kaynağı `net_class`).
3. Pin bilgisinden: datasheet pin adı (V+, V-, VCC, GND vb.) ve netlist `pintype: power_in`. `pintype` dönüştürücü tarafından çıkarımla doldurulduğu için tek başına bir net'i listeye sokmaz, yalnızca destekleyici kanıttır.
4. Net sayımı: bir net için sayı = o net'e bağlı **benzersiz entegre sayısı**. Ayrık parçalar (transistör, kristal, sigorta, röle, LED, direnç dizisi, montaj deliği/fiducial: `discrete_types`/`discrete_prefixes` ile Q, Y, F, RLY, LED, RN, SW, JP, BT, MH, FID, FP…, ayrıca hiç bağlantısı olmayan parçalar) "Ayrık parça" sınıfındadır: entegre sayılmaz, datasheet'leri eşleştirilir, analizde zorunlu bileşen olarak açıklanır. Direnç, kondansatör, ferrit, diyot, test noktası, konnektör ve DNP parçalar sayılmaz. Entegre tanıma sırası: (a) netlist `type` alanı (Analog-Switch, Op-Amp, Regulator...), (b) datasheet'i bulunan parçalar entegre sayılır, (c) pasif türleri/önekleri (R, C, L, FB, D, TP, J) hariç. Pasif listesi ayarlanabilir. **Birleşik tür adları (kullanıcı bildirimi, 2026-11-15: "Zener Diode" türlü D önekli parça entegre sayılıp opamp'ın yanında ayrı blok oluyordu):** tür pasif/ayrık listeleriyle birebir eşleşmezse sözcüklerine bakılır (`classify._category_from_words`; `ZenerDiode` → zener, diode): entegre sözcüğü (driver, controller, regulator, amplifier, opamp, ADC, sensor, analog, oscillator, reference…) varsa entegre; yoksa LED → ayrık; pasif sözcüğü (diode, zener, schottky, rectifier, capacitor, resistor, inductor, ferrite, bead…) → pasif; ayrık sözcüğü (transistor, MOSFET, crystal, fuse, relay, thermistor, NTC, potentiometer, buzzer, varistor, mechanical…) → ayrık. "Switch" yalnız tek başına ayrıktır (Analog-Switch, Power-Switch entegre). Önceden bu türler entegre sayılıyordu.

**Listeye giriş ve varsayılan işaret:**
- Regex ile eşleşen net: entegre sayısından bağımsız listeye girer, **varsayılan işaretli**.
- Regex'e uymayıp net sınıfı `power` veya `ground` olan net: listeye girer, **varsayılan işaretli**, türü sınıftan gelir (gerilim boş kalır, kullanıcı girer).
- Regex'e uymayıp 3'ten fazla entegreye giden net (eşik ayarlanabilir): listeye girer, **varsayılan işaretsiz** (aday).
- Hiçbir kurala uymayan ama bir entegrenin besleme/ground pinine bağlı net: "Elenenler" katlanır bölümünde, işaretsiz.
- İsim ile pin bilgisi çelişirse (adı `GND` ama bir IC'nin V+ pinine bağlı) satır uyarı simgesiyle gösterilir.

**Liste sütunları:** onay kutusu, net adı, entegre sayısı, bağlı IC pinleri (`ASW101.4, OP102.7`), tür (pozitif besleme / negatif besleme / ground / rail değil), gerilim, **bloklarda bağlantı** (yerel/ortak, bkz. Adım 2 yerel ray), tespit kaynağı, uyarı.
Kullanıcı türü ve gerilimi değiştirebilir, ground'u analog/dijital/şasi diye ayırabilir, listede olmayan bir net'i elle ekleyebilir.

Sonuç `verified_rails` olarak kaydedilir ve tüm modellerin istemine "kullanıcı doğrulamış gerçek" olarak eklenir. Kullanıcının yaptığı değişiklikler loga yazılır.

**Sağlamlık iyileştirmeleri (2026-10-13, sentetik zorlama testleriyle bulundu):**
- Varsayılan desenler gerçek kartlardaki ad çeşitlerini kapsar: `P3V3`, `VCC_3V3_IO`, `+1V8_PLL`, `VDDIO`, `VCCINT`, `V_BAT`, `24V_IN`, `N5V`, `GND_ISO`, `GNDA`, `AGND1`, `VSSA`, `0V_ISO`, `PE`, `SHIELD`… "Ray sayılmayacak adlar" listesi (`signal_exclude`) `_EN`, `_PG`, `_SENSE`, `_FB`, `_SW`… ekli adları (VCC_EN, VDD_PG, VIN_SENSE) ray saymaz. Kayıtlı ayardaki desen listesi eski varsayılanla aynıysa yüklemede yeni varsayılana yükseltilir; kullanıcının değiştirdiği listeye dokunulmaz.
- `filtered_branch` (2026-11-02): yalnız entegre besleme pinlerine giden net ferrit/bobin/0 Ω ile aynı türde işaretli bir raya bağlıysa işaretli gelir, gerilimi o raydan alınır.
- `supply_pins_only`: datasheet'i olan en az iki entegre bağlıysa ve hepsinin bu net'teki pini aynı türde besleme/ground pini ise (ferritten sonraki adsız "N$77" gibi yerel besleme) net işaretli gelir. Tanınmazsa kanallar tek bloğa yapışır ve yanlış uyumsuzluk çıkar.

**Yapay zekâ önerisi (kullanıcı isteği, 2026-10-13):** Ekrandaki "Yapay zekâya sor" düğmesiyle, isteğe bağlı olarak, seçili modele kodun kaçırdığı besleme/ground net'leri sorulur (`rail_inference.py`). Analiz modelleri yine ray onayından sonra çalışır; bu yalnız kullanıcının başlattığı bir öneri çağrısıdır.
- Modele ad deseni veya net sınıfıyla işaretli gelmeyen, en az iki dizili parçaya bağlı net'lerin profili gider: ad, net sınıfı, bağlantı sayısı, bağlı entegre pinleri (datasheet pin adlarıyla, en fazla 10), diğer parçaların tür sayıları. Gruplar hâlinde (100 net) sorulur.
- Cevap kodla doğrulanır: sorulmuş net, tür `positive_supply`/`negative_supply`/`ground`, gerilim sayı veya `null` (ground'da 0). Uyanlar listeye **işaretsiz** eklenir (`detected_by: ["model"]`, `model_note`: tür, güven, Türkçe gerekçe). Listede olan net'e kaynak ve not eklenir, "Elenenler"deyse ana listeye alınır; işaret ve kullanıcının türü değişmez, tür farklıysa uyarı yazılır.
- Değişiklik logunun başlangıç listesi de önerilerle güncellenir; kullanıcının işaretlediği öneri "işaretlendi" olarak loglanır. Onaylanan rayda `model_note` saklanır.

### Adım 2. Blok ayırma (modelsiz)
Bloklar kodla çıkarılır, modeller blok sınırlarını belirlemez. Böylece üç modelin çıktıları blok bazında değiştirilebilir.

Önerilen algoritma:
1. Bağlantı grafiğini kur, DNP parçaları ve **verified_rails'teki tüm net'leri çıkar** (aksi halde her şey GROUND üzerinden tek blok olur).
2. Kalan sinyal net'leri üzerinden bağlı bileşen kümelerini bul.
3. Çok büyük kümeleri entegre merkezlerine göre böl (örn. her aktif entegre ve ona bağlı pasifler, aralarındaki net'ler blok arayüzü olur).
4. Çok küçük kümeleri komşu bloğa birleştir.
5. Konnektörleri ve test noktalarını ilgili bloğa ata, ortak olanları ayrı "arayüz" bloğuna koy.
6. Her blok için: bileşen listesi, kullanılan raylar, giren/çıkan/kontrol net'leri (blok arayüzü).
7. Blok boyutu (tahmini token), en küçük model penceresine ve girdi bütçesine göre sınırlandırılır.

Uygulama notları (Aşama 4):
- Hiç sinyal net'i olmayan parçalar (regülatör, dekuplaj) ve dışarıya sinyal bağı olmayıp en az iki farklı beslemeye bağlı entegre kümeleri (şarj pompası, DC/DC) "Güç" bloğuna gider.
- Bölme sınırları ayarlardan gelir: blokta en fazla entegre (varsayılan 6), entegresiz en küçük blok (varsayılan 3 parça) ve token bütçesi.
- **Merkez entegre (kullanıcı isteği, 2026-10-13):** FPGA/işlemci gibi en az `hub_min_nets` (24) sinyal net'i olan ve doğrudan ya da tek bir pasif üzerinden en az `hub_min_ics` (3) başka entegreye bağlanan entegre, raylar gibi kümelemeden çıkarılır (yoksa çevre birimlerini tek tek kendi bloğuna çeker, analog zincirleri böler). Merkezsiz kümeleme sonrası entegresiz kümeler ve kendi konnektörü olmayan, merkezle en fazla 8 net paylaşan ≤ `block_min_components` parçalık entegre kümeleri (osilatör, konfigürasyon belleği) en çok net paylaştığı merkezin bloğuna gider; diğerleri (ADC zinciri, SDRAM, PHY) kendi bloklarıdır. Merkez–çevre net'leri blok arayüzüdür. 64'ten fazla pinli datasheet'lerden yalnız kartta bağlı pinler gönderilir (`omitted_pins` notuyla).
- Arayüz yönü yalnızca datasheet pin adından (OUT/IN...) ve net adından (CTRL, EN, SEL, SCL...) çıkarılır. Kanıt yoksa net `unknown` listesine girer; `kind` (analog/dijital) kodla belirlenemediği için `null` kalır.
- Bütçe = en küçük model penceresi × girdi oranı − istem payı (3.000 token).
- **Çıktı bütçesi (kullanıcı bildirimi, 2026-11-03: kart iki büyük bloğa ayrılmış, her bloğun cevabı 8.192 token sınırında kesiliyordu):** bölmede maliyet, girdi tahmini ile bloğun ana çağrı cevabının tahmininin (`output_estimate.py`: entegre/ayrık/konnektör yorumları, datasheet'li entegrede pin kontrolleri ve çalışma sınırları, uyumsuzluk kararları; pasifler ayrı çağrıya gidebildiği için hariç) büyüğüdür; çıktı bütçesi = en küçük model çıktı sınırı × 0,7. Tahmin `output_token_factor` ile ölçeklenir: üretimde modelin gerçekte yazdığı token tahminle karşılaştırılır (düzeltmesiz ana çağrılar), en uzun oran ×1,1 (1–4) ayardakinden büyükse kaydedilir ve sonraki bölmede kullanılır (Ayarlar → Eşikler'de görülür/sıfırlanabilir). Düzenleme bütçe kontrolü de çıktıya bakar.
- **Blok sınırını devre, bütçeyi çağrı belirler (kullanıcı isteği, 2026-11-03: datasheet'ler tam okununca kart çok bloğa bölündü, bağlam koptu; "amacım bağlamın kopmaması"):** işlevsel kümeler (birbirine bağlı anahtar/op-amp zinciri, konnektörler arası hatlar, güç çeviricileri, haberleşme arayüzü + konnektörü, merkez entegre ve çevresi) bütçe yüzünden bölünmez. Bölme maliyeti yalnız her çağrıda bulunan kısımdır: bloğun bağlantı özeti + datasheet kısa özetleri + **en büyük tek** datasheet; bu bütçeyi aşan (çok büyük) küme yine entegre merkezlerinden bölünür. Datasheet toplamı ve cevap boyu yalnız **çağrı sayısını** artırır (`call_plan.py`): blok tek çağrıya sığmazsa (girdi > bütçe veya cevap > çıktı sınırı × 0,7) (1) entegre/ayrık/konnektörler bağlantı sırasıyla gruplanıp her grup kendi tam datasheet'leriyle sorulur, (2) pasifler küçük gruplarda, (3) en son blok çağrısı (`components: []`, `component_notes` = önceki çağrılardaki rol/çalışma, uyumsuzluklu parçaların datasheet'i bütçe izin verdikçe tam) blok alanlarını, uyumsuzluk kararlarını ve test bilgisini yazar. Her çağrıda bloğun tüm bağlantı özeti, arayüzü, kod çözümlemesi ve uyumsuzlukları vardır; tam gönderilmeyen datasheet'ler `datasheet_digests` (MPN, tür, pin adları) olarak gider. `PROMPT_VERSION` 5: parça çağrılarında da pin kontrolü, çalışma sınırları ve rol yönergeleri. Blok önizlemede "Tahmini token" yanında "(N çağrı)" ve ayrıntıda nedeni görünür; düzenlemede birleştirme yalnız bağlantı özeti bütçeyi aşarsa reddedilir. Hakem girdisi bütçeyi aşarsa datasheet'ler kısa özete iner (uyumsuzluklulardan tam), yine aşarsa adayların pin kontrollerinden yalnız `ok` olmayanlar gösterilir. Modele giden datasheet'te "Uygulanmaz"/"n/a" değerleri atılır (çıktı JSON'unda datasheet tam kalır).

- **Yerel ray (kullanıcı kararı, 2026-11-03: "sinyal → MOSFET → regülatör EN → üretilen ray → sıcaklık sensörü" zinciri ray kesildiği için iki bloğa düşüyordu):** ortak raylar (GND, dağıtım rayları, kart dışından gelen besleme) kesilmeye devam eder, yoksa kart tek bloğa yapışır (284 parçalı sentetik kartta raylar dahil 1 küme). Ray **yerel** sayılır ve kümelemede bağlantı gibi davranır (üreten devre ile beslediği parçalar aynı blokta) ancak (`local_rails.py`): ground değil; kartta üretiliyor (regülatör çıkışı `dc_analysis` ile, başka bir raydan ferrit/bobin/0 Ω ile ayrılmış dal, ya da diğer ucu başka rayda olan MOSFET/transistör yük anahtarı); hiçbir konnektöre gitmiyor; üretenler dışında en fazla `thresholds.local_rail_max` (varsayılan 3, 0: kapalı) entegre/ayrık parçayı besliyor; ve bağlantı sayılınca oluşan kümenin bağlantı özeti bütçeyi aşmıyor (aşarsa ortak sayılır, notta yazar). Ray onay ekranında "Bloklarda bağlantı" sütunu öneriyi gerekçesiyle gösterir; kullanıcı değiştirirse `verified_rails[].block_link` (true/false; yoksa öneri) yazılır ve ray değişikliği olarak loglanır. Yerel ray yine `supply_rails`'te ve pin listelerinde ray olarak işaretlidir. Ayırma notlarında her yerel ray kaynağı ve tüketicileriyle yazar. `split_blocks(local_rail_max=0)` kütüphane varsayılanıdır; arayüz ve CLI ayardaki değeri verir. **10 kartlık karşılaştırmadan (2026-11-04):** yalnız merkez entegreyi (ve en fazla bir üreticiyi) besleyen yerel ray (FPGA 1V0 çekirdeği, PLL, işlemcinin VDDA filtresi) kümelemede kesilir ve üzerindeki filtre parçaları merkezin bloğuna gider (yoksa VDDA ferriti güç bloğuna, PLL filtresi regülatörün bloğuna düşüyordu; `hub_fed`, notta yazar, `link_rails`'te görünmez). Yalnız yerel raylarla bağlı entegresiz güç yolu (sigorta → ters polarite MOSFET'i) ayrı küçük blok değil güç bloğudur.

Blok sınırlarının doğruluğu önemlidir. Sonucu kullanıcıya göstermek için basit bir blok önizleme ekranı (blok listesi + bileşenler) eklenir.

**Blok ayırma iyileştirmeleri (kullanıcı isteği, 2026-10-20):**
- Entegre sayısı sınırı varsayılan olarak yok (`block_max_ics = 0`; kayıtlı eski varsayılan 6 yüklemede 0'a çevrilir); kümeler yalnız token bütçesine göre bölünür.
- **`indicator` bloğu "Besleme gösterge LED'leri ve küçük devreler" (kullanıcı bildirimi, 2026-11-15: yalnız bir LED ve bir dirençten oluşan bloklar çıkıyordu):** hiçbir entegreye (merkez entegre dahil) ve konnektöre bağlı olmayan, sinyal hatları yalnız kendi içinde kalan (dış bağlantısı raylar) en fazla `SMALL_ISOLATED_MAX` (4) parçalık kümeler (3V3 → R → LED → GND) tek tek blok olmaz, hepsi bu tek blokta toplanır. Entegre pininden sürülen LED entegrenin bloğunda kalır.
- `passthrough` bloğu "Konnektörler arası hatlar": entegreye dokunmayan, en az iki konnektöre giden pasif kümeleri ve yalnız konnektör–konnektör hatları taşıyan konnektörler. **Konnektör grubuna göre bloklar (kullanıcı bildirimi, 2026-11-17: hat bloğu ~200.000 token oldu, son bloklardan ikisi üretimde hata verdi):** bütün hatlar tek grupta toplanıyor, grup bütçeyi aşınca refdes sırasıyla (önce bütün C'ler, sonra R'ler) paketleniyordu; hattın direnci ve kondansatörü ayrı bloklara düşüyor, her kopan hat arayüz kaydı ürettiği için girdi büyüyordu. Artık hatlar dokundukları konnektörlere göre ayrı bloklardır ("J1 ↔ J2 hatları"); ortak konnektörü olan küçük gruplar, birleşik grup bütçenin yarısını aşmadıkça birleşir. Yalnız konnektör taşıyan konnektör, hatlarının çoğunun bulunduğu bloğa gider. Bütçeyi aşan **her** grup (işlevsel bloklar dahil) refdes sırasıyla değil bağlı birimlerle paketlenir (`_Splitter.connected_units`: konnektör ve merkez entegre üzerinden yayılmaz; birim tek başına bütçeyi aşmadıkça bölünmez). Sentetik arka panel kartında (8 konnektör × 300 hat, 4.209 parça): ayrı bloklara düşen hat 2.099 → 0, en büyük çağrı girdisi 106.000 → 81.000 token (bütçe 112.200). Sunucu 400 döndürürse hata metnine isteğin tahmini token sayısı, modelin penceresi ve istenen cevap boyu eklenir.
- `hub_io` blokları "U1 ↔ J5 hatları": merkez entegreden (FPGA/işlemci) bir konnektöre giden hatlar; konnektör ve aradaki entegresiz pasif kümesi, konnektör başına bir blok. Konnektör başka fonksiyonel bloklara da gidiyorsa eski kural (arayüz bloğu) geçerlidir.
- Blok girdisinde (kod, `PROMPT_VERSION` 4) `interface_pins` (arayüz net'inin blok dışındaki entegre/ayrık/konnektör pinleri, datasheet adlarıyla, net başına en fazla 8) ve `connector_links` (bloktaki konnektörlerin başka konnektörlere doğrudan veya iki pinli pasif üzerinden giden hatları). **Seri parçalar üzerinden karşı uçlar (kullanıcı isteği, 2026-11-16; `PROMPT_VERSION` 6):** `interface_paths` (`payload.interface_paths`): arayüz net'inden blok **dışındaki** iki pinli seri pasifler üzerinden yürünür; bobin, ferrit ve 0 Ω'da devam eder, dirençte durur ve öbür ucunu yazar, kondansatörden geçmez, entegre/ayrık/konnektör pininde, rayda (ad ve gerilimle) ya da DNP parçada durur; en fazla 4 adım, net başına 3 yol ("→ R1 (33R) → ADC_SCLK_F: U10.1 (P1)"). `connector_links` yalnız seri direnç/bobin/ferrit/0 Ω üzerinden sayılır (kondansatör hat değil). Gerekçe: sentetik kartlarda 258 arayüz net'inin 58'inde (FPGA kartında 198'in 47'si) karşı uç blok dışındaki seri sönümleme/çekme direncinin arkasında kaldığı için modele hiç görünmüyordu; girdi %0–5 büyür. Blok Markdown dosyasında "Seri parçalar üzerinden karşı uçlar" bölümü. Girdi değiştiği için önceki kayıtlar yeniden üretilir.
- **Yapay zekâ kontrolü ve düzenleme** (`block_review.py`, `blocks.apply_block_edits`): blok önizlemede isteğe bağlı model çağrısı. Modele blok özeti gider (entegreler MPN/açıklama, konnektörler, pasif sayıları, arayüz net'leri ≤20/blok, bloklar arası ortak net sayıları, blok bütçesi); ham netlist gitmez. Cevap: `broken_context` (kopan bağlam: bloklar, net'ler, not) ve `suggestions` (`merge` / `move` (hedef blok veya `new`) / `rename`). Kod doğrular (blok ve parça var mı); **bir taşıma önerisinde birden çok parça olabilir (kullanıcı bildirimi, 2026-11-30: model "TR180, TR181, …" yazdı, metin tek refdes sanılıp bütün taşıma önerileri "kartta/blokta yok" diye geçersiz sayılıyordu):** `refdes` liste ya da virgül/boşlukla ayrılmış metin olabilir, her parça ayrı doğrulanır, kartta olmayan ya da zaten hedefte olan parçalar notta yazılıp atlanır, kalanlar tek düzenlemede birlikte taşınır (bütçe kontrolü birlikte); düzenlemeler blok kimliğiyle değil çapa refdes'le tutulur, sırayla uygulanır, her parça tam bir blokta kalır, bütçeyi aşan düzenleme reddedilir. **Düşünen modeller (kullanıcı bildirimi, 2026-11-17: 8 bloklu kartta üç modelden ikisi "JSONParseError: Cevap boş"; bağlantı testi geçiyordu):** istemci akışta ve düz cevapta `reasoning_content`/`reasoning` alanını ayrı okur (`ChatResult.reasoning`, cevaba katılmaz). Boş cevapta `empty_answer_note` nedeni yazar (bitiş nedeni, çıktı token'ı, düşünme uzunluğu; düşünmeye harcanmışsa "Maks. çıktı token" artırılsın); üretimde de düzeltme turu hatasına eklenir. Blok kontrolü (`run_block_review`, en fazla 3 tur): cevap düşünme alanına yazılmışsa oradaki son geçerli öneri nesnesi alınır; anahtarlar esnek (`normalize_review`: büyük/küçük harf, `öneriler`, `recommendations`, sarmal nesne, liste); tanınmayan/bozuk cevapta düzeltme turu; düşünmede sınır dolduysa yeniden denenmez (aynı sonuç). Kullanıcı önerileri işaretleyip uygular; ayrıca elle parça taşıma (var olan / yeni bloğa), blok birleştirme, ad verme ve geri alma. Onaylı düzenlemeler (`AppState.block_edits`) yeniden hesaplamada da uygulanır; netlist değişince silinir. Üretimde üç model de düzenlenmiş blokları görür (yalnız değişen blokların kaydı yenilenir).
- **Blokları Markdown'a kaydetme (kullanıcı isteği, 2026-10-23; blok başına dosya 2026-10-26):** `blocks_report.py`; blok önizlemede "Blokları kaydet (.md)…" (klasör seçilir, içinde `<kart>_bloklar/`) ve `write_outputs` ile çıktı klasöründe `bloklar/`. Her blok ayrı dosyadır: `B03_<blok_adı>.md` (parçalar, raylar, arayüz + blok dışı pinler, konnektör hatları, uyumsuzluklar, özete bağlantı); `00_ozet.md` blok tablosu (dosyalara bağlantılı), düzenlemeler ve ayırma notları. Yeniden kaydetmede klasördeki eski blok dosyaları silinir, başka dosyalara dokunulmaz. Dışa aktarmaya dahildir.

### Adım 3. Uyumsuzluk raporu (modelsiz)
Her datasheet'li parça için kod şunları kontrol eder:
- Datasheet pin adı besleme/ground ise netlist'te besleme/ground'a bağlı mı (polarite dahil)?
- "NC / bağlantısız" denen pinde sinyal var mı?
- Pin sayısı eşleşiyor mu? Netlist `description` ile datasheet tipi uyuyor mu (SPDT/SPST gibi)?
- Netlist'te beslemesi olmayan IC, kontrol pini boşta (floating) olan IC.
- Besleme gerilimi, datasheet'in izin verdiği aralığın dışında mı?
- Lojik pin sürücüsü ile datasheet'in HIGH/LOW eşikleri uyuyor mu (yalnızca belirli olduğunda)?

Her uyumsuzluk bir `discrepancy` kaydı olur (id, refdes, tür, datasheet iddiası, netlist kanıtı). Karar alanları boş bırakılır, modeller doldurur.

Uygulama notları (Aşama 5) — `kind` değerleri:
- `supply_polarity` (besleme pini başka türde raya bağlı), `supply_pin_not_on_rail`
- `nc_pin_connected` ("NC / bağlantısız" pinde başka parçalar var; NC "Normally Closed" olabilir)
- `pin_count_mismatch`, `unknown_pin` (datasheet'te olmayan pin numarası)
- `type_mismatch` (anahtar yapısı SPST/SPDT/DPDT…, kanal sayısı tek/çift/dörtlü)
- `ic_without_supply`, `floating_pin` (test noktası dışında başka dizili bağlantı yok; DNP'ler kanıtta yazılır)
- `supply_out_of_range` (besleme/giriş gerilimi aralığı, ± aralıklar dahil), `output_voltage_mismatch`
- `logic_level`: yalnızca giriş, tek bir dirençle bir raya çekiliyorsa (sürücü belli olduğunda)
- VSS adlı pinler hem ground hem negatif raya bağlanabilir kabul edilir.
- `regulator_output_mismatch` (2026-10-15): FB/ADJ bölücüsünden hesaplanan çıkış (`dc_analysis.py`) onaylı ray geriliminden %5'ten fazla farklı.
- Her kayda `block_id` yazılır ve kayıt o bloğun model girdisine eklenir. Arayüzde 4. ekranda "Uyumsuzluklar" sekmesinde listelenir.

### Adım 4. Üretim (3 model, her biri ayrı JSON)
- Hangi modellerin çalışacağı baştan seçilir (1, 2 veya 3). **Seçilmeyen model hiç çağrılmaz.** **Tek model (kullanıcı isteği, 2026-11-02):** yalnız üretim yapılır; çapraz skorlama, birleştirme ve birleştirilmiş özet yoktur (karşılaştırılacak ikinci model yok). Sonuç `modelN.json` (kendi `board_summary`'si ile), `test_plan.xlsx/csv` ve `bloklar/`; sonuç ve soru-cevap ekranları bu belgeyi kullanır. CLI de `--models model1` kabul eder.
- Her model, her blok için aynı girdiyle çalışır: blok bağlantı özeti, ilgili datasheet'ler, uyumsuzluklar, verified_rails.
- Model yalnızca yorum alanlarını yazar: `function`, `summary`, `signal_flow`, `claims`, bileşen `role`/`key_specs`/`expected_operation`, uyumsuzluk kararı, `test_knowledge`, `fault_hints`. **Bağlantı verisini (pin-net) yeniden yazmaz.** Bu çıktı token'ını azaltır ve uydurma riskini düşürür.
- Her model kendi tam çıktısını verir: `model1.json`, `model2.json`, `model3.json`. Bunlar sonradan değiştirilmez.
- Modellerin çıktı limiti küçük olabileceği için blok bazlı çağrı yapılır, bir blok için de çıktı kesilirse devam turu yapılır.
- Şemaya uymayan çıktı reddedilir ve modele hata mesajıyla düzeltme turu verilir (en fazla N deneme).
- Paralel çalıştırma (modeller arası), her model için hız sınırı/yeniden deneme ayarı.

Uygulama notları (Aşama 7, kullanıcı kararları 2026-10-12):
- İstem talimatları İngilizce, tüm değerler Türkçe istenir (`llm/prompts.py`, `PROMPT_VERSION`).
- Model blok başına şunları yazar: `name`, `function`, `summary`, `signal_flow`, `claims` (refs zorunlu), `components` (entegre ve konnektörler zorunlu, pasifler bütçe izin verirse aynı çağrıda, yoksa ayrı gruplarda), `pin_functions` (yalnız uyumsuzluklu pinler + test için önemli kontrol/giriş pinleri), `discrepancy_decisions` (bloğun her uyumsuzluğu için bir karar), `test_knowledge` (beklenen ölçümler, arıza ipuçları, erişilemeyen kritik net'ler, DNP etkisi, güç ağacı).
- DNP parçalar, sinyal net'lerini en çok paylaştıkları bloğa "dnp_neighbors" olarak verilir (yalnız raya bağlıysa güç bloğu).
- Kod kontrolü (düzeltme turunu tetikler): şema, blokta olmayan refdes, eksik zorunlu bileşen, bilinmeyen/eksik uyumsuzluk kararı, uyumsuzluk pinlerinin işlevi, kartta olmayan refs/net, verilmeyen DNP parçası.
- Düzeltme turu: varsayılan 3; kesilen çıktı için en fazla 2 devam turu.
- Bir model içinde bloklar sırayla, modeller paralel çalışır.
- Başarısız blok: denemeler tükenirse blok o model için `status: "failed"` olur, model devam eder; "Başlat / devam et" başarısız blokları yeniden dener.
- **Hata dayanıklılığı (2026-10-18, gerçek kartta görülen hatalar):** JSON ayrıştırıcı dizgi içi ham kontrol karakterlerini, yorumları, sondaki virgülleri onarır ve son çare olarak yarım nesneyi kapatır; devam turu parçalarında kod çiti ve tekrar eden son atılır. `REFDES.PIN` ayrıştırması karttaki refdes'lere göre yapılır (`CHASSIS_R1.1` gibi alt çizgili/noktalı refdes). Düzeltme turları bittiğinde ayrıştırılmış bir cevap varsa blok düşürülmez: `repair_block_response` geçersiz kısımları atar (hiçbir şey uydurulmaz), blok `repaired` notlarıyla kabul edilir ve `uncertainties`'e `repaired_block` yazılır.
- **Çıktı sınırında kesilen cevap (kullanıcı bildirimi, 2026-11-03: tek modelde iki blok ~24.000 karakterde "Expecting ',' delimiter" ile düştü):** sunucu `finish_reason: "length"` bildirmese de JSON ortada bitiyor ve token sayısı sınıra yakınsa (ya da cevap 4.000 karakteri aşıyorsa) devam turu istenir (`looks_unfinished`). Ayrıştırıcı, anahtarın ortasında kesilen metni son tam öğeye kadar geri alıp kapatır (`_close_at_last_complete`; yarım öğe atılır, uydurma yok).
- **Kendini tekrar eden model (kullanıcı bildirimi, 2026-11-03: 4.178 token girdili bir bloğun cevabı 3 × 8.192 token'ı doldurup bitmedi):** cevabın son 300 karakteri metinde en az 3 kez geçiyorsa model döngüdedir; devam turu istenmez, döngünün ilk turundan sonrası atılır ve metin son tam öğeye kadar kapatılır (`_trim_repetition`, kayıtta `loop_trimmed`, logda "tekrar eden cevap kırpıldı").
- **Başarısız blok kalmasın (kullanıcı isteği, 2026-10-19):** blok sırayla üç planla denenir (`BLOCK_STRATEGIES`): normal; yarım çıktı bütçesi; parça parça (ana çağrıda bileşen yok, her entegre/konnektör ayrı çağrıda, pasifler küçük gruplarda). Model tüm blokları bitirince başarısız kalanlar `failed_block_retry_passes` (2) tur, `failed_block_retry_wait_s` (20 sn, sonra 3 katı) beklemeyle yeniden denenir. 401/403/404 ve API URL eksikliği `fatal` sayılır, plan/tur denenmez.
- **Bitenlerle bitir (kullanıcı isteği, 2026-10-18):** çalıştırma ekranında, en az bir model bittiğinde etkin. Bitmeyen modeller durdurulur (`ProductionRun.run(..., stop)`); ≥2 model bittiyse `restrict_models` ile skorlama/birleştirme bitenlerle yapılır, 1 model bittiyse yalnız o modelin JSON'u ve test planı yazılır.
- Her model bloklar bitince kendi blok özetlerinden `board_summary` yazar (Adım 7'deki birleştirilmiş özetten ayrı).
- İlerleme ve ham cevaplar çıktı klasöründe `.pcb_run/<netlist özeti>/<model>/<blok>.json` olarak saklanır (kullanıcı kararı). **Blok bazında yeniden kullanım (kullanıcı bildirimi, 2026-11-02: küçük bir değişiklikte tüm ilerleme kayboluyordu):** her kayıt `input_key` ve `input_parts` taşır (istem sürümü, model adresi/adı, bloğun parçaları/türleri, onaylı raylar, datasheet'ler, uyumsuzluklar, arayüz, DNP, kod çözümlemesi, blok bilgisi). Kayıt yalnız anahtarı aynıysa kullanılır; değişen bloklar için logda neyin değiştiği yazılır ("B03: girdisi değişti (bloğun parçaları veya türleri)"). Model seçimi değişince ortak modellerin kayıtları korunur. Model özeti de girdi özetiyle doğrulanır. Önceki sürümün (girdi anahtarsız) kayıtları doğrulanamadığı için kullanılmaz. Hakem A/B sırası netlist özetine göre tohumlanır.
- **Pin metnindeki refdes kontrolü (kullanıcı bildirimi, 2026-11-29: U4102 önekli çekme direnci `effective_function`'da "R4102" yazıldı; kartta başka bir R4102 olduğu için "kartta olmayan refdes" kontrolüne takılmadı, iki parça karıştı):** `pin_functions[].effective_function` ve `pin_checks[].expected/note` metinlerinde geçen her kart refdes'i o pinin bağlantısında olmalıdır: pinin net'indeki parçalar ya da net'ten seri pasifler (bobin/ferrit/0 Ω/direnç) üzerinden en fazla 3 adımda ulaşılan parçalar (`pin_text_check.py`). Ray net'lerindeki pinler kontrol edilmez. Üretimde aykırı metin düzeltme turunu tetikler (mesajda net'teki parçalar ve "refdes'i board_connection'daki gibi yaz, öneki değiştirme"); çıktı JSON'u yazılırken de kontrol edilir: aykırı pinde `code_warning` (metin değiştirilmez) ve `uncertainties`'te `pin_text_refdes`. Böylece önceki çalıştırmanın kayıtlarından yeniden yazılan JSON'larda da uyarı görünür (model çağrısı gerekmez).
- `fault_hints[].basis` kodla her zaman `"inferred"` yapılır. `uncertainties` kodla üretilir (datasheet'siz entegre, türü bilinmeyen, değeri MPN'den gelen, düşük güvenli bileşen, başarısız blok, çözülmemiş / insan kontrolü isteyen uyumsuzluk).

### Adım 5. Çapraz skorlama
- 3 model: her model diğer ikisini skorlar (1→2,3 / 2→1,3 / 3→1,2). Kimse kendi çıktısını skorlamaz.
- 2 model: ikisi birbirini skorlar, her adayın tek skoru olur. Bu skorlar "düşük güvenli" işaretlenir.
- Skorlama **blok bazındadır**. Hakem; blok girdisini (netlist parçası, datasheet'ler, uyumsuzluklar) ve iki adayın bloğunu görür.
- **Kör değerlendirme:** adaylar "Aday A / Aday B" olarak verilir, model adı gizlenir, sıra her seferinde rastgele.
- Kriterler (0-10, ağırlıklar arayüzden ayarlanır, varsayılanlar yanda):
  - refdes/pin/net doğruluğu, uydurma yok (30)
  - datasheet'in doğru kullanımı (15)
  - uyumsuzlukların fark edilip gerekçeli karara bağlanması (20)
  - kapsam (10)
  - test mühendisi için kullanışlılık (15)
  - geçerli JSON/şema uyumu (10)
- Hakem her puan için kanıt yazar (hangi refdes, hangi hata).
- **Kod doğrulama skoru (modelsiz):** adayın bahsettiği refdes/pin/net netlist'te var mı, iddia edilen bağlantı gerçek mi, JSON şemaya uyuyor mu, her iddiada `refs` var mı.
- **Nihai blok skoru** = %70 hakem ortalaması + %30 kod doğrulama skoru (oran ayarlanabilir). Beraberlikte kod doğrulama skoru belirleyicidir.
- İki hakemin aynı adaya skor farkı eşiği (varsayılan 3 puan) aşarsa blok **tartışmalı** işaretlenir.

Uygulama notları (Aşama 8):
- 3 modelde her hakem bir blok için diğer iki adayı **tek çağrıda** puanlar (A/B etiketli, model adı yok, sıra blok+hakem başına rastgele ama tekrarlanabilir). 2 modelde her çağrıda tek aday vardır.
- Hakem rolü ayarlardaki "Hakem" seçimiyle belirlenir; hiç seçili yoksa tüm modeller hakemdir. Başarısız blok aday olamaz.
- Hakem skoru: kriter puanlarının ayar ağırlıklarıyla ağırlıklı ortalaması (0-10). Kod doğrulama skoru (`pipeline/validate.py`, 0-10): refs geçerliliği %40, "netlist" dayanaklı pin-net iddialarının doğruluğu %20, iddialarda kaynak %10, zorunlu bileşen kapsamı %10, karar kapsamı %10, şema %10.
- Hakem skoru alamayan adayın nihai skoru kod skorudur ve düşük güvenli işaretlenir. Beraberlikte kod skoru, o da eşitse model sırası belirler.
- Model ortalaması tüm bloklar üzerinden alınır; başarısız blok 0 sayılır. Birleştirilmiş skor = blok kazananlarının nihai skor ortalaması.
- Hakem cevapları da `.pcb_run` altında saklanır; adayların içeriği değişmedikçe yeniden kullanılır.
- **Hakem sapması düzeltmesi (kullanıcı kararı, 2026-10-12):** Sert bir hakem rakiplerini toplu düşürerek kendi modelini kazandırabildiği için her hakemin ağırlıklı skorları, o hakemin tüm puanlarının ortalaması ile bütün hakemlerin genel ortalaması arasındaki fark kadar kaydırılır (0-10'a sıkıştırılır). Hakemin kendi içindeki sıralaması korunur. Yalnız 3 model modunda ve blok sayısı ayardaki eşiğe (varsayılan 4) eşit/üstündeyse uygulanır; ayarlardan kapatılabilir. Ham skorlar `rounds[].weighted_raw` olarak logda kalır; tartışmalı blok tespiti düzeltilmiş skorlarla yapılır.
- `scoring_log.json` ek alanları: `code_validation` (blok×model ayrıntı), `model_averages`, `failed_judgements`, `production_failures`, `discrepancy_divergence` (modellerin farklı karar verdiği uyumsuzluklar).

### Adım 6. Birleştirme: `merged_best.json`
- Her bloğun en yüksek nihai skorlu versiyonu alınır. Blok kimlikleri ve arayüzleri kodla sabit olduğundan değiştirilebilir.
- Her blokta `source_model` ve `block_score` yazılır, `meta.source_model_map` dolar.
- **Kod tutarlılık kontrolü:** her refdes tam bir kez geçiyor mu, tüm net'ler bir bloğa bağlı mı, bloklar arası arayüz iddiaları birbirini tutuyor mu. Çelişkiler loga yazılır, ilgili blok işaretlenir.
- İki modelde seçilmeyen model bu aşamada da çalışmaz.

Uygulama notları (Aşama 9):
- `merged_best.json` aynı şemayı kullanır; `meta.model.role = "merged"`, bloklarda ek olarak `disputed`, `low_confidence`, `consistency_flags`. Hiçbir modelin üretemediği blok `status: "failed"` kalır ve `meta.complete = false` olur.
- Tutarlılık kontrolleri (`pipeline/merge.py`): refdes tekrarı / bloksuz parça, hiçbir bloğa bağlı olmayan sinyal net'i, bir bloğun yalnız başka bloğa ait iç net'e iddiada bulunması, güç ağacında onaylı olmayan ray / onaylı gerilimden %5'ten fazla sapma / aynı ray için farklı kaynak, karar verilmemiş uyumsuzluk. Sorunlar `uncertainties`'e (`consistency_*`) ve skor loguna yazılır.
- `uncertainties`'e ayrıca tartışmalı bloklar ve düşük güvenli seçimler eklenir.

### Adım 7. Kart özeti
- Birleştirmeden **sonra** yazılır. Yazan model: varsayılan genel skoru en yüksek model, arayüzden değiştirilebilir.
- Girdi: birleştirilmiş blok özetleri, güç mimarisi, blok arayüzleri, uyumsuzluklar. Ham netlist'e dönülmez.
- İki seviye: `executive` (2-4 cümle) ve `technical` (ayrıntılı). Ayrıca güç mimarisi, sinyal zinciri, arayüzler, test değerlendirmesi, riskler.
- Kod doğrulaması: anlatılan refdes ve bloklar gerçekten var mı, her iddia bir bloğa/refdes'e bağlı mı. **İkinci model kontrolü yoktur.**
- Her modelin kendi JSON'undaki `board_summary` de saklanır. Logda birleştirilmiş özetle farkları kısaca yorumlanır.

Uygulama notları (Aşama 9):
- Özet girdisi birleştirilmiş belgeden kurulur (blok ad/işlev/özet/sinyal akışı, raylar, güç ağacı, arayüzler, uyumsuzluk kararları, test noktası sayısı, erişilemeyen kritik net'ler).
- Kod doğrulaması: kartta olmayan refdes (yalnız karttaki refdes önekleriyle başlayan kelimeler) ve olmayan blok kimlikleri; `unlinked_claims` = yönetici özeti dışında hiçbir refdes/bloğa atıf yapmayan bölüm sayısı.
- Karşılaştırma kodla yapılır: her modelin kendi özetiyle ortak/ayrı refdes-blok atıfları ve uzunluk oranı.
- Sonuç ekranında yazar değiştirilip "Özeti yeniden yaz" ile yalnız özet yeniden üretilir; aynı yazar ve girdi için kayıttan kullanılır.
- **Özet dayanıklılığı (kullanıcı bildirimi, 2026-11-05: iki kartta "Kart özeti başarısız: 3 düzeltme turundan sonra geçerli cevap alınamadı"):** cevap `normalize_summary` ile şemaya yaklaştırılır (uydurma yok): `{"board_summary": {...}}` sarmalı açılır, anahtarlar büyük/küçük harfe duyarsız, liste/nesne yazılmış bölüm düz metne çevrilir, boş bölüm `null` olur. Zorunlu olan yalnız `executive` ve `technical`; düzeltme turları bitince ayrıştırılmış cevap varsa özet düşürülmez, boş kalan bölümler kayıtta `repaired` notu olarak yazılır. Her model özeti ve birleştirilmiş özet için geçerli; başarısız özet yeniden çalıştırmada (bloklar kayıttan) yeniden yazılır.

### Adım 8. Log ve karar
- `scoring_log.md`: okunabilir yorum. Kim kimi değerlendirdi, hangi kriterde kaç puan, kanıtlar, modellerin ayrıştığı noktalar, tartışmalı bloklar, kullanıcının ray değişiklikleri, nihai karar gerekçesi.
- `scoring_log.json`: aynı bilgi makine okunabilir.
- Logun sonunda **"tek model kazananı" ile "birleştirilmiş JSON" arasındaki skor farkı** yazılır. Kullanıcı hangisine güveneceğine karar verir.
- Tüm JSON seviyesinde kazanan (en yüksek ortalama) de belirtilir.

### Adım 9. Soru-cevap (kullanıcı isteği, 2026-10-13)
- Analizden sonra kullanıcı kart hakkında serbest soru sorar (ör. "U11 nereye bağlı, görevi ne?", "kartın besleme rayları ne?", "kartın genel işlevi ne?"). Kaynak kart bilgi JSON'udur (`merged_best.json` veya `modelN.json`); kaydedilmiş bir analiz dosyası açılarak da kullanılır.
- Kartın tamamı modele verilmez (`chat.py`). Kod sorudaki refdes'leri (Türkçe ekleriyle: `U11'in`), net adlarını (hiyerarşi öneksiz, en uzun eşleşme), blok kimliklerini ve konuları (besleme, genel, test, arıza, uyumsuzluk, DNP, belirsizlik) bulur. Bağlama yalnız bunlar girer: kart özeti/raylar/blok listesi, parça (tüm pinler + her pinin net'teki diğer parçaları, raylarda yalnız bağlantı sayısı, uyumsuzluklar, aynı kart yüklüyse datasheet), net bağlantıları, blok özeti, konu verisi. Bütçe: pencere × %50 (en fazla 60k token) − geçmiş; sığmayan bölüm atlanır (önce datasheet) ve cevapta bildirilir.
- **Seri yol, ray gerilimi, parçanın bloğu (kullanıcı bildirimi, 2026-11-13: regülatörün PH pini → bobin → ferrit → 5V yolunu model ilk soruda göremedi; bağlamda pinin yalnız bir adım komşuları vardı):** sorulan parçanın ray dışı her pinine kodla izlenen `path` satırları eklenir (`BoardKnowledge.series_paths`): iki pinli seri elemanlar üzerinden yürür; bobin, ferrit ve 0 Ω'da devam eder (DC'de aynı düğüm), dirençte durur ve öbür ucunu yazar (seri ya da çekme direnci olabilir; op-amp geri besleme zincirleri izlenmez), kondansatörden geçmez, entegre/ayrık/konnektör pininde ya da rayda (ad ve gerilimle) durur, DNP parçada durur ("[DNP, dizili değil]"); en fazla 4 adım, pin başına 3 yol. Ray pinlerine onaylı gerilim (`rail_voltage`) yazılır. Sorulan parçaların blokları blok başına bir kez kısa olarak (`component_blocks`: ad, işlev, sinyal akışı) eklenir; blok ayrıca sorulduysa tam verilir. Bütçe dolarsa önce parçaların datasheet'leri atılır. Analiz dosyası değişmez; eski dosyalarla da çalışır.
- **Soru-cevap istemi (2026-11-13):** model deneyimli bir elektrik-elektronik kart test tasarım mühendisi gibi düşünür, bağlantıları devre bilgisiyle yorumlar (SW/PH → bobin → çıkış rayı, geri besleme, çekme dirençleri) ama kendi çıkarımlarını "çıkarım:" diye belirtir; `path` satırlarının anlamı istemde anlatılır.
- Bağlantılar koddan gelir (kesin); görev/işlev/test bilgisi modellerin analizindendir ve model bunu belirtir. Bilinmeyen bilgi uydurulmaz; kartta olmayan, sorulan refdes `not_found` olarak verilir.
- Devam soruları ("görevi ne?") yeni parça/net/blok yoksa ve soru kart geneline ("kart…", "tüm…") değilse önceki sorunun parçalarını kullanır. Geçmişte son 6 soru-cevap (bağlamsız) tutulur.
- Cevap düz metindir (JSON modu yok); istem Türkçe ve **ayrıntılı** cevap ister (kullanıcı isteği, 2026-11-13; önce "kısa" isteniyordu). Kod denetimi: cevapta kartta olmayan refdes (sorulan `not_found` hariç) uyarı olarak gösterilir; kesilen cevap ve atlanan bağlam bildirilir.
- Arayüz: 7. ekran "Soru-cevap" (kaynak, cevaplayan model — varsayılan özet yazarı, sohbeti kaydet/temizle). Geçmiş yalnız bellekte; "Sohbeti kaydet" ile Markdown olarak yazılır. **"Sor" düğmesi (kullanıcı bildirimi, 2026-11-10: .exe'de "'bool' object has no attribute 'strip'"):** Qt düğmesinin `clicked(checked)` değeri soru metni sanılıyordu; düğme ve Enter soruyu her zaman giriş kutusundan alır. **Sonuç ekranı düğmeleri (kullanıcı bildirimi, 2026-11-27: "Dışa aktar…" → "argument should be a str … not 'bool'"):** aynı nedenle `clicked(checked)` değeri dışa aktarmada hedef klasör, "Çalışma kayıtlarını sil"de `confirm=False` sanılıyordu (kayıtlar onay sorulmadan silinebiliyordu). Düğmeler lambda ile bağlanır; parametreli bir metodu `clicked`/`triggered`'a doğrudan bağlayan kod testte yakalanır.

### Adım 10. Tasarım kontrolü (kullanıcı isteği, 2026-12-07)
Sonuç ile soru-cevap arasındaki ekran. Kullanıcının tasarım gözden geçirme listesine göre (2026-12-08'den beri Excel'den; kütüphanedeki yerleşik `QUESTIONS` yalnız kod kontrolleri ve testler içindir) uygunsuzlukları çıkarır. Kullanıcı kararları:
- **Kaynak:** yüklü analiz JSON'u (`merged_best.json` veya `modelN.json`; analiz bitince kendiliğinden yüklenir, "Analiz dosyası aç…" ile sonradan da). Netlist sorunları ve `part_number` için kart yalnız `meta.netlist_hash` yüklü netlist'le aynıysa kullanılır. **Sayfada netlist ve datasheet klasörü (kullanıcı isteği, 2026-12-07; soru-cevaptaki gibi kaydedilmiş analizle çalışmak için):** "Netlist aç…" ve "Datasheet klasörü…" (ikisi de isteğe bağlı) yalnız bu sayfa için arka planda kart yükler; uygulamanın kartını (Girdi/ray/bloklar) değiştirmez. Kullanılan kart: sayfada seçilen, yoksa Girdi ekranındaki; yalnız netlist özeti analiz dosyasıyla aynıysa (farklıysa "kullanılmıyor" yazar). Bağlantılar her zaman analiz dosyasından gelir; datasheet klasörü yalnız analiz dosyasında datasheet'i olmayan pasif dışı parçalara eşleşen datasheet'i (özellikler, amaç, notlar, pin adları/görevleri) ekler (`with_board_datasheets`, kopya üzerinde; bileşende `datasheet_source: "review_datasheet_dir"`, sonuç notunda parça listesi). Kaynak değişince eski sonuç silinir; yüklenirken başlatılamaz.
- **Yöntem: bütün sorular modelle (kullanıcı kararı, 2026-12-07: "kod+modeli hiç kullanmayacağım", "kod+model seçeneğini tamamen kaldır"):** ekranda yöntem seçimi ve "Yalnız kod" yoktur; kontrol her zaman `run_all_model_review` ile yapılır (aşağıda). Kütüphanedeki kod kontrolleri (`run_code_checks`, `run_review`: 30 kod, 6 karma, 12 model sorusu) arayüzde kullanılmaz. Durumlar: `uygun`, `uygun_degil`, `kismen`, `degerlendirilemedi` (`model_bekliyor` ara durum).
- **Model:** tek model seçilir (varsayılan özet yazarı); model yoksa başlatılamaz. Cevap kodla doğrulanır: eksik/geçersiz cevapta düzeltme turu, kartta olmayan refdes atılır ve notlanır. Bir sorunun blok cevapları birleştirilir (biri uygun değilse uygun değil; kısmen ya da uygun+değerlendirilemedi → kısmen; uygulanmaz atlanır).
- **Çalıştırma:** "Kontrolü başlat": bütün çağrılar arka planda; "Durdur" süren çağrıdan sonra kalanları "Değerlendirilemedi" bırakır, alınan cevaplar korunur.
- **Analiz dosyası olmadan (kullanıcı isteği, 2026-12-07):** sayfada seçilen netlist (+ datasheet klasörü) ya da Girdi ekranındaki kart ile de çalışır. `board_document` belgeyi kodla kurar (`assemble_model_json`, model cevabı boş): Girdi kartıysa onaylı raylar/bloklar/uyumsuzluklar, değilse ray tespitinin varsayılan işaretli satırları ve yeni blok ayırma (notta yazar); blok işlev/özet yok. Sonuç kendiliğinden yazılmaz ("Kaydet…").
- **Yöntem "Tüm sorular modelle" (kullanıcı isteği, 2026-12-07: "kodla bakmadan direkt tüm sorulara model baksın"):** `run_all_model_review`. Kod hiçbir soruyu değerlendirmez, bulgu yazmaz; yalnız veriyi hazırlar. Her blok için tek kapsam: parçalar (tür, değer, MPN, açıklama, DNP), her pin için net ve net'teki diğer parçalar (pasif değerleriyle, en fazla 10) ya da "bağlantısız"/"net'te başka dizili parça yok"/ray türü ve gerilimi, datasheet pin adı/görevi/elektriksel/bağlantı; MPN başına bir datasheet (amaç, özellikler, test/mutlak maks/ısıl notlar, aynı kartın netlist'i yüklüyse netlist'te hiç olmayan datasheet pinleri `pins_not_in_netlist`). Kart kapsamı ("KART"): refdes'ler öneke göre, bloklar, DNP, net adları, konnektörler (pinleriyle), test noktaları, dönüştürücü uyarıları; bütçeyi aşarsa uzun listeler kısaltılır ve yazılır. Kodun uyumsuzluk kayıtları, çözümlemeleri (DC, kontrol pinleri, op-amp), kontrol bulguları gönderilmez. Kurallar (derating, ortam sıcaklığı, önekler, blok basamağı, TP seri direnci, kritik sinyal desenleri) ve onaylı raylar her çağrıdadır. Her kapsamda bütün sorular sorulur; soru grubu büyüklüğü = çıktı sınırı × 0,6 / 700 (en az 3, en fazla `MAX_QUESTIONS_PER_CALL` = 10), bütçeyi aşan blok parça gruplarına bölünür (`part`). **Düşünen modeller (kullanıcı bildirimi, 2026-12-10: 27 soruluk gruplarda 32.256 çıktı token'ının tamamı düşünmeye gitti, cevap yazılmadı):** soru grubu en fazla 10 soru; model yine çıktı sınırını düşünmeye harcayıp (`finish_reason: length`, boş cevap) hiç cevap yazmazsa sorular ikiye bölünüp yeniden sorulur (tek soruya kadar; notta yazar; sorular dışı uyumsuzluklar yalnız ilk yarıda istenir). **Pasif değerleri (kullanıcı bildirimi, 2026-12-10: değer alanı boş, tanımda "RES,10K,1%" yazan dirençler için model "direnç değerleri verilmemiş" dedi):** değer ayrıştırıcı virgül ve parantezi de ayırıcı sayar ("RES,10K,1%", "CAP,330PF(50V)"; rakamlar arası virgül ondalık: "4,7K"); `value` boşsa tanımdan okunan değer parçada `value` + `value_source: "description"` ve pin bağlantılarında kısa değer ("R12.1 (10kΩ)") olarak gider. **Dizili olmayan parçalar (kullanıcı isteği, 2026-12-11: "10 paralel kondansatörden 2'si dizili değilse dikkate alıyor mu?"):** pin bağlantı listesinde (`connection`) yalnız dizili parçalar vardır; aynı net'teki DNP parçalar ayrı `dnp_on_net` listesinde "[DNP, dizili değil]" ile, bloğun ray dışı net'lerine dokunan DNP parçalar (bloklarda yoklar) kapsamda `dnp_parts` (en fazla 40, `populated: false`) olarak gider. İstem kuralı: DNP parçaları hiçbir hesaba katma (paralel kapasite, bölücü, filtre, çekme, yük) ama gerekçede belirt; dizili olmamaları soruna yol açıyorsa (çekme direnci DNP olan boştaki giriş, eksik sonlandırma…) bulgu yaz. **Kart geneli yollar (kullanıcı bildirimi, 2026-12-11: D023'te saat girişi DNP R2002'nin arkasında kaldı, "saatin blokta/konnektörde olup olmadığı bu blok verisiyle kesinleştirilemez" yazıldı):** pasif olmayan parçaların ray dışı her pinine kodla izlenen `paths` eklenir (`board_paths`): kartın tamamında, blok sınırında durmadan, iki pinli seri parçalar (direnç, bobin, ferrit, 0 Ω, jumper) üzerinden; DNP parçanın öbür ucuna da geçer ve "[DNP, dizili değil]" yazar; bobin/ferrit/0 Ω/jumper'da devam eder, dirençte durup öbür ucunu yazar, kondansatörden geçmez, entegre/ayrık/konnektör/test noktası ya da rayda durur; her parçanın bloğu "[B07]" ile yazılır; en fazla 4 adım, pin başına 4 yol. İstem: yollar kart geneli izlemedir; yol bağlantıyı gösteriyorsa "blok verisiyle belirlenemez" denmez, kaynak yoksa kartta yok denir. KART kapsamında parça değeri/pin/datasheet olmadığı, bunları gerektiren soruda "uygulanmaz" yazılacağı istemde (`note`) belirtilir (önce bu kapsamda "değerlendirilemedi" çıkıyordu). Model durumlara ek olarak `uygulanmaz` yazabilir; birleştirmede atlanır, her kapsamda uygulanmazsa "Değerlendirilemedi" ve özetinde nedeni. Cevap doğrulaması ve düzeltme turları: kartta olmayan refdes atılır, eksik cevap düzeltme turunda istenir. Model seçmeden başlatılamaz. **İki aşama: kart geneli (kullanıcı kararı, 2026-12-11: "her uyumsuzluğu, her gözden geçirme sorusunu tüm kartın bütününe sormak"; "başka blokta/konnektörde olup olmadığı bilinemez denmesi hiç doğru değil"):** 1. aşama yukarıdaki gibi blok blok. Birleşik sonucu uygun değil / kısmen / değerlendirilemedi olan (her kapsamda uygulanmaz olanlar hariç), cevap alınamayan ya da uygun olup gerekçesinde "başka blokta", "bu blok verisiyle belirlenemez", "kesinleştirilemez", "bilinemez"… geçen sorular (`needs_board_stage`) 2. aşamada kartın tamamıyla bir kez daha sorulur (`run_board_stage`, istem `SYSTEM_REVIEW_BOARD`). Her çağrıda: `board_netlist` (bütün parçalar: tür, değer ya da MPN, [blok], [DNP, dizili değil]; bütün net'ler bütün pinleriyle; raylar tür/gerilim/pinler; bağlantısız pinler; bağlantı verisi kırpılmaz), `datasheet_digests` (datasheet'li her parçanın MPN, tür, pin adı ve kısa görevi), sorunun 1. aşama cevapları (`stage1`: kapsam, durum, gerekçe en fazla 2.500 karakter, bulgular; uygulanmaz olanlar yok), kurallar ve onaylı raylar. Tam datasheet'ler (`datasheets`: amaç, özellikler, notlar, pinler net/ad/görev/elektriksel/bağlantı) 1. aşama cevaplarında (gerekçe, bulgu metni, refs) adı geçen datasheet'li parçalarındır ve kırpılmaz: sığmazsa çağrıdaki soru sayısı düşer (en fazla 5, çıktı sınırı × 0,6 / 900), tek soru da sığmazsa datasheet'ler çağrılara bölünür (her çağrıda kartın tamamı, `datasheet_part`), sonuç en kötü durumla birleşir. Model kararı için gereken datasheet'i `need_datasheets` ile ister; kod ekleyip yeniden sorar (en fazla 2 tur, notta yazar; datasheet'i olmayan parça istenirse notta yazar). Tek başına bütçeyi aşan ya da tur sınırında kalan datasheet `datasheets_not_sent` ile modele bildirilir ve notta yazar; "uygun" cevap bu parçaya dayanıyorsa (gerekçe ya da bulgu refs) "kısmen" yapılır. Kart (+ kısa kimlikler) girdi bütçesinin %60'ını aşarsa önce ray pinleri yalnız sayı, sonra kısa kimliklerde yalnız pin adları; yine sığmazsa 2. aşama yapılmaz ve notta yazar. 2. aşamanın kararı sonucun yerine geçer (uygulanmaz → "Değerlendirilemedi", kartta devre yok); özet "Kart geneli (2. aşama) karar: Uygun (1. aşama: Kısmen).", bulgular 2. aşamanın bulguları, 1. aşama gerekçe ve bulguları ayrıntıda "1. aşama — …" olarak kalır; notta değişen sorular ("Q12: Kısmen → Uygun"). Düşünen modelde boş cevap sorular ikiye bölünerek yeniden sorulur. Analiz ve analiz dosyasının D… kayıtları değişmez. Kütüphanede `run_all_model_review(whole_board=False)` 2. aşamayı kapatır; arayüzde her zaman açık.
- **Ayrıntılı gerekçe (kullanıcı isteği, 2026-12-07: "1-3 cümle çok az, ayrıntılı güzel bir cevap istiyorum"):** iki yöntemde de istem her soru için kıdemli mühendis notu gibi ayrıntılı gerekçe ister: kontrol edilen parça/pin/net/değerler, datasheet'in istediği, kartta olan, sonucun nedeni, risk ve öneri ("uygulanmaz"da tek cümle yeter). Cevap çıktı sınırına sığsın diye çağrı başına soru sayısı çıktı sınırı × 0,6 / 700 ile sınırlı (8.192 token'da 7 soru); kütüphanedeki kod yöntemi de bu sınırla böler.
- **Sorular dışı uyumsuzluklar (kullanıcı isteği, 2026-12-07: "modelN.json'daki discrepancies gibi, sorular dışında da uyumsuzluk bulursan listele"):** "Tüm sorular modelle" yönteminde her bloğun (parça grubunun) ilk soru grubu çağrısında `report_other_issues: true` ve cevapta `other_issues` (tür, tanım, refs, datasheet ne diyor, netlist'te ne var, gerekçe, önem low/medium/high) istenir; refs kartta olmayan parçalardan süzülür (metinde yazılır), aynı refs+tanım tekrar sayılmaz, kimlik `M001…`. **Analiz dosyasının uyumsuzlukları (kullanıcı isteği, 2026-12-07: "analiz dosyasındaki uyumsuzluklar da yazılsın"):** kaynak bir analiz dosyasıysa `discrepancies` kayıtları (kimlik D…, refdes/tür, pinler, datasheet iddiası, netlist kanıtı, modelin kararı/gerekçesi, insan kontrolü, önem) listenin başına kaynak "analiz" ile girer (`analysis_issues`); analiz dosyası olmadan netlist'ten kurulan belgede model kararı olmadığı için girmez. Çıktı: JSON'da `other_issues`, Markdown'da "Sorular dışındaki uyumsuzluklar" tablosu, xlsx'te soru satırlarından sonra ("Sorular dışı uyumsuzluk" grubu, Sonuç sütununda önem); ekranda tabloda soruların altında ve "Göster: Sorular dışı uyumsuzluklar" süzgecinde, ayrıntı kutusunda datasheet/netlist/gerekçe. Soru sayımlarına girmez.
- **Yalnız uyumsuzluk kontrolü (kullanıcı isteği, 2026-12-16):** sayfadaki "Yalnız uyumsuzluk kontrolü" düğmesi (`run_issues_review`) Excel sorularını sormaz (soru listesi gerekmez). Her blok parça grubu için tek çağrı (`build_all_model_requests(issues_only=True)`: aynı kapsam verisi, KART kapsamı yok, 2. aşama yok), istem `SYSTEM_REVIEW_ISSUES`, cevap yalnız `other_issues` (yoksa düzeltme turu). Analiz dosyasının uyumsuzlukları (D…) başta, modelinkiler M001… ve blok kimliğiyle; aynı refs+tanım tekrar sayılmaz. Sonuç soru cevabı olmadan aynı dosyalara (json/md/xlsx/pdf) yazılır; PDF raporunda yalnız gruplu uyumsuzluklar vardır.
- **Ayarlar → Tasarım kontrolü:** refdes önekleri (varsayılan R,C,L,U,J,TP,T,D,Q,TR,Y,F,FB,TVS,K,SW,ZD,REL,KN,CN,P; `TR` transistör, ayrıca sınıflandırmada `discrete_prefixes`'e eklendi — önce türü olmayan TR parçası entegre sayılıyordu), blok kodu basamak sayısı (2: U48 → R48x; TR450 → R450, R451), derating (%50), en yüksek ortam sıcaklığı (85 °C), TP seri direnci (10 kΩ, netlist değerinden okunur; parça numarası kuralı kullanıcı isteğiyle kaldırıldı, 2026-12-10: kayıtlı soru listesindeki eski şablonun "(10023677-457)" ifadesi yüklemede silinir), kritik sinyal desenleri (CLK, RESET, PGOOD, I2C, UART/TX/RX, SPI, CAN, RS-232/422/485; kullanıcı, 2026-12-07); kayıtlı ayardaki önek ve desen listeleri eski varsayılanla aynıysa yeni varsayılana yükseltilir; aynı sekmede Excel soru listesi (aşağıda).
- **Soru listesi Excel'den, tek kaynak (kullanıcı kararları, 2026-12-08)** (`question_sheet.py`, `design_review.excel_questions`): sütunlar Kategori, Kontrol sorusu, Kritiklik (kullanıcı kararı 2026-12-09: "Hata/Yüksek", "Tavsiye/Orta" biçiminde; tür Hata ya da Tavsiye, düzey Yüksek / Orta / Düşük (kullanıcı kararı 2026-12-14; önce Kritik / Yüksek / Orta: eski "Kritik" yüklemede uyarıyla "Yüksek" alınır, kayıtlı listede de "Yüksek"e çevrilir, şablon Excel'deki "Kritik" sorular "Yüksek" oldu); sıra, büyük/küçük harf ve ayraç serbest; yalnız düzey yazılmışsa uyarıyla düzey alınır), Nasıl doğrulanır, İyi örnek, Kötü örnek, BRS Bağımlı Kurallar (Evet / Hayır; boş hücre Hayır, tanınmayan değer uyarıyla Hayır; kullanıcı kararı 2026-12-09: BRS'ye bağımlı sorular BRS dosyası yüklenip onunla değerlendirilecek, BRS biçimi sonra bildirilecek; o zamana kadar modele sorulmaz, sonuç "Değerlendirilemedi" ve özetinde "BRS dosyası yüklenmedi"; ayarlar ve sonuç tablosunda, json/md/xlsx'te BRS sütunu); başlık adıyla tanınır (sıra serbest, Türkçe harf/büyük-küçük harf duyarsız; ilk 15 satırda en çok başlığı tanınan satır başlık sayılır). "No" sütunu yok: numara satır sırasından (Q01…). Okuma ek kütüphanesiz (zip + XML; paylaşılan/satır içi metin, birden çok sayfada soru sütunu olan ilk sayfa). Boş kategori üstteki satırdan gelir (birleştirilmiş hücre); kontrol sorusu boş satır, aynı soru (`question_key`: harf, boşluk ve noktalama farkı yok sayılır), tanınmayan/boş kritiklik ve boş doğrulama yöntemi satır numarasıyla uyarıdır; `.xls` reddedilir. Liste içeriğiyle `design_review.question_list` ayarına yazılır (dosya yolu ve yükleme zamanı bilgi için). Ayarlar → Tasarım kontrolü: "Excel'den yükle…", "Yeniden yükle" (yeni/metni değişen ve çıkan sorular gösterilir), "Şablon Excel kaydet…" (kullanıcının 53 sorusu + taslak doğrulama yöntemi, örnekler ve kritiklik); tablo (Kullan, No, Kategori, Soru, Kritiklik); her soru işaretli gelir, işareti kaldırılan sorulmaz (`unchecked_questions`, soru metnine bağlı; yeniden yüklemede korunur); soru metni düzenleme ve ek sorular kalktı. Liste yoksa ya da hiçbir soru işaretli değilse tasarım kontrolü başlatılamaz. Sorunun bütün alanları istemde soruyla gider (`_question_entry`); istem: doğrulama yöntemini adım adım uygula ve gerekçede yaz (yol gösterir, sınırlamaz), örnekler yalnız ölçütü anlatır (kartta bu adlar aranmaz), kritiklik sonucu (uygun/uygun değil) değiştirmez, model riski yazarken dikkate alır. **Kritikliğe göre gruplama (kullanıcı isteği, 2026-12-09):** uygun değil ve kısmen çıkan sorular Hata/Yüksek, Hata/Orta, Hata/Düşük, Tavsiye/Yüksek, Tavsiye/Orta, Tavsiye/Düşük sırasıyla gruplanır (tür ya da düzeyi eksik olan "Sınıfsız", en sonda; `ReviewResult.classified`): Markdown'da "Kritikliğe göre uygunsuzluklar" bölümü, xlsx'te "Bulgu sınıfı" sütunu, JSON'da `classified`, ekranda sayım satırı ve "Göster: Uygunsuz: Hata/Yüksek…" süzgeçleri. Sonuç tablosunda kritiklik sütunu, ayrıntıda doğrulama yöntemiyle; `tasarim_kontrolu.json/.md/.xlsx`'te kritiklik ve doğrulama yöntemi. Kütüphane Excel listesi yoksa yerleşik listeyi kullanır (`review_questions`; testler ve arayüzsüz kullanım).
- **Çıktı:** `tasarim_kontrolu.json`, `.md`, `.xlsx` (sorular + sorular dışı uyumsuzluklar) (analiz klasörüne ya da açılan dosyanın klasörüne kendiliğinden, "Kaydet…" ile başka klasöre); dışa aktarmaya dahildir. Soru-cevap şimdilik bu çıktıyı kullanmaz.
- **PDF raporu (kullanıcı kararları, 2026-12-13)** (`pdf_report.py`, `tasarim_kontrolu.pdf`): içerik Hata/Yüksek, Hata/Orta ve Tavsiye/Yüksek kritiklikli bütün sorular (kullanıcı kararı 2026-12-14; önce Hata/Kritik) (soru, sonuç, gerekçe, bulgular; bu sınıf sırasıyla, sınıf içinde uygun değil → kısmen → değerlendirilemedi → uygun) ve bütün sorular dışı uyumsuzluklar türe göre gruplu (kullanıcı isteği, 2026-12-16; önce yalnız önemi `high` olanlar): her tür bir başlık ("Pin sayısı uyumsuzlukları", "Boşta kalan pinler", "NC pininde bağlantı olanlar"…; `ISSUE_GROUP_TITLES`, tanınmayan tür kendi adıyla, "diğer" en sonda), altında madde madde kimlik, tanım, önem, tür/blok/kaynak, datasheet ne diyor, netlist'te ne var, gerekçe; grup içinde önem (yüksek → düşük) ve kimlik sırası, gruplar en yüksek önem ve büyüklük sırasıyla. Uygun olmayan sorunun her bulgusu ve her uyumsuzluk (önemi ne olursa olsun; kullanıcı isteği, 2026-12-16) için kanıt: netlist (bulgudaki `REFDES.PIN`'ler, yoksa bulgunun parçaları ve aralarındaki bağlantılar; kart bilgi JSON'undan), datasheet JSON'unun bulguyla en ilgili alanları (alan yolu + değer), datasheet PDF'inden vurgulu kesit + sayfa, şematik PDF'inden refdes çevresi vurgulu kesit + sayfa. Sayfada iki ayrı seçim (ayarda saklanır: `design_review.datasheet_pdf_dir`, `schematic_pdf`): datasheet PDF klasörü (PDF adı JSON dosya adıyla aynı; kart yüklüyse eşleşen datasheet'in `file_stem`'i, yoksa MPN ve dosya adının sondaki parçaları; alt klasörler taranır) ve tek şematik PDF (metni aranabilir). **Datasheet'te yer bulma:** kod önce arar: JSON alanları bulguyla (bulgu metni; uyumsuzlukta tanım + datasheet iddiası + netlist kanıtı) ortak sözcük/sayı sayısıyla puanlanır (bulgudaki pinin kaydı +3), ilgili alanlardan İngilizce parçalar (tırnak içi alıntılar, `;`/`.`/parantez/`:` ile bölünmüş en az 10 karakter ve iki sözcüklük parçalar) PDF metninde birebir aranır (boşluk, büyük/küçük harf, µ/μ, tipografik tire ve tırnak eşitlenir; en fazla 6 yerde geçen parça kabul); bulgudaki pin için "AD NUMARA"/"NUMARA AD" (pin diyagramı metni) da aranır. Birden çok sayfada geçerse parça adının kökünün (AD1582) geçtiği sayfa seçilir, diğer sayfalar yazılır; parça başına en fazla 2 kesit (aynı yerde olanlar tek). Kod bulamazsa ve model seçiliyse model ilgili 3 sayfanın metninden (sayfa başına 6.000 karakter) bir alıntı seçer (`{"quote", "page"}`); kod alıntının PDF'te birebir geçtiğini doğrular, geçmiyorsa bir kez daha ister, yine geçmiyorsa kullanmaz (rapor başına en fazla 60 model çağrısı; şekil hariç bütün yer bulma aramaları bu sınırı paylaşır). Bulunamazsa "Datasheet PDF'inde yeri bulunamadı"; klasör ya da dosya yoksa nedeni yazar. **Bağlantı şeması (kullanıcı isteği, 2026-12-14: "VOUT pini R5 üzerinden çıkışa gidiyor" gibi bağlantı bulgusunda datasheet'in "Figure 10. Typical Connection Diagram"ı gösterilsin):** bulgu bağlantıyla ilgiliyse (`is_connection_finding`: `REFDES.PIN`, bağlan/pin/çekme/seri/dekuplaj/giriş/çıkış/besleme/GND… sözcükleri; uyumsuzlukta tür + tanım) parçanın datasheet PDF'inde şekil aranır. **Üreticiden bağımsız (kullanıcı isteği, 2026-12-14: "bir sürü farklı datasheet çıkabilir"):** başlık türleri: numaralı şekil başlıkları (`Figure 10.`, `Fig 1.` (NXP), `FIGURE 2-1:` (Microchip), `Figure 10-1.` (TI), `Fig. N:`, `Şekil N.`; gövde atıfları ve içindekiler satırları alınmaz; aynı satıra düşen yan sütun başlığı ayrılır) ve numarasız kısa bölüm başlıkları (`_is_heading`: "Typical Applications", "TYPICAL APPLICATION", "10.2 Typical Application", "■ Block Diagram", "Internal Block Diagram", "Schematic and Connection Diagrams", "Pin Configuration (top view)"; en fazla 7 sözcük, önünde en fazla üç büyük harfli sözcük, cümle/madde/içindekiler satırı değil). Öncelik: 1) typical connection/application/operating circuit, application circuit/diagram, basic/recommended/reference circuit; 2) blok/lojik diyagramı, simplified schematic, equivalent circuit; 3) pin configuration/pinout/connection diagrams; test devreleri, grafikler (vs., distribution, response…), ESD, kılıf/şerit çizimleri alınmaz. Şekil numaralı başlığın üstünde (ADI, ST, TI) ya da altında (Microchip, bazı NXP) olabilir: önce üst taraf denenir, yakın olan seçilir; numarasız bölüm başlığında şekil yalnız altta aranır (araya alt başlık/açıklama satırı girebilir, 70 pt'ye kadar). Başlığın hizasındaki en yakın çizim/görüntü nesnesinden (`pypdfium2` sayfa nesneleri; form XObject içindekiler formun matrisiyle sayfaya çevrilir, sayfanın %60'ından küçük form tek çizim sayılır) başlanır, birbirine yakın (yatay 14, dikey 28 pt) nesneler birleştirilir (en fazla 620 pt); sayfadaki başka bir şekil başlığının ötesine geçilmez (yalnız aynı sütundaki başlıklar), kenardaki kısa etiketler eklenir; tablo ya da düz yazı çıkan bölge (noktalı satırlar, çok sözcüklü satırlar) alınmaz ve sonraki başlık denenir. Başlık kutusu, metin sırası görsel sıradan farklı olsa da yalnız başlığın satırından hesaplanır. **Deneme (2026-12-14):** GitHub'daki açık datasheet arşivlerinden 59 PDF'te (ADI, TI, National, Linear, Microchip, NXP, ST, onsemi, Toshiba, Bosch, Nordic…) önceki sürüm 14'ünde, bu sürüm 52'sinde şekil buldu (AD1582'de yine "Figure 10. Typical Connection Diagram"); bulunamayanlar yalnız test devresi ya da başlıksız şekil içeren datasheet'ler. Bitişik tablo veya ikinci bir şekil kesite girebilir. PDF başına bir kez aranır, parça başına bir şekil; raporda "Datasheet bağlantı şeması: dosya, sayfa · şekil başlığından" ve başlık metniyle; bulunamazsa "bağlantı/uygulama şeması bulunamadı". Görüntü başlıkları görüntünün altındadır (sayfa geçişinde birlikte kalsın). **Hesap denklemi (kullanıcı isteği, 2026-12-14: "entegrenin 5 numaralı pinine bağlı bölücü direnci yanlış takılmış, datasheet'te hesap denklemi var; datasheet'in neresini göstereceksin?"):** bulgu bir değer/hesap üzerineyse (`is_calculation_finding`: değer, hesap, bölücü, kazanç, eşik, frekans, akım sınırı, soft-start, VOUT/VFB/RSET…; uyumsuzlukta tür + tanım + netlist kanıtı) parçanın datasheet PDF'inde denklem aranır (`equation_regions`). Aranan adlar (`equation_keys`): bulgudaki pinlerin datasheet adları (pin 5 → FB) ve metindeki V/R/I/C/F/T ile başlayan büyük harfli adlar (VOUT → VO, VIN → VI de). Denklem satırı (`_is_equation`): "=" içerir, sol taraf en fazla iki sözcük, sağ tarafta birim olmayan değişken ve gerçek işlem (×, /, ikili +, boşluklu −, parantez); özellik tablosu satırları (sayı sütunları, "*"), test koşulları ("IL = 10 mA, VIN = 5 V"), tanım cümleleri (sağ tarafta üç ya da daha çok düz sözcük; kullanıcı bildirimi, 2026-12-14: AD1582'de "VO_TC = VO at 25°C after temperature cycle at +25°C to −40°C" VOUT hesap denklemi sanıldı) ve noktalı satırlar alınmaz; "+" yalnız iki yanı boşluklu ya da bitişikse işlemdir ("at +25" değil). Yalnız VOUT/VFB gibi bir ad geçmesi bulguyu hesap bulgusu yapmaz ("VOUT pini R5 üzerinden çıkışa gidiyor" bağlantı bulgusudur); en düşük puan 6. Puan: denklem 3, "(1)"/"Equation 1" işareti +3, önceki üç satırda giriş cümlesi ("is given by", "set by", "following equation"…) +3, bulgunun adları en fazla +4, sol taraf bulgunun adı (VOUT = …) +2, direnç adı +1, direnç oranı (R1/R2) +2; resim olarak çizilmiş denklem için ":" ile biten giriş satırının hemen altındaki küçük çizim de aday (4 + adlar). Bulgunun hiçbir adını içermeyen denklem (ör. ısıl hesap) alınmaz; parça adının geçtiği sayfalar öncelikli; parça başına en fazla 2 denklem (ikincisi birinciden en fazla 2 puan düşükse). Kesit denklemin sütunu, giriş cümlesi ve altındaki "where …" satırlarıyla alınır, denklem sarıyla vurgulanır. Kod bulamazsa ve model seçiliyse model denklem sayısına göre sıralanmış 3 sayfanın metninden denklem satırını alıntılar; kod PDF'te birebir geçtiğini doğrular (rapor başına model çağrısı sınırına sayılır). Raporda "Datasheet hesap denklemi: dosya, sayfa · denklem araması" ve denklem metni; bulunamazsa "bulguyla ilgili hesap denklemi bulunamadı". Deneme (59 açık datasheet, VOUT/FB/ADJ/VREF/GAIN/RSET adlarıyla): 10'unda denklem buldu (AD620 "G = 1 + (49.4 k/RG)", LMV358 "VTH+ = VREF/(1+R1/R2)…", LD1117 "VOUT = VREF + R2 …", REF01 "ISET = (VOUT – VL)/RSET"); kesirli, çok satırlı denklem metni bölünebilir ama kesit bütün denklemi gösterir; LM317'nin VOUT denklemi resim olduğundan metinden bulunamaz. **Sınır tablosu, değer tablosu, uygulama notu (kullanıcı isteği, 2026-12-14: "nasıl hatalar olabilir ve datasheet'ten hangi bilgileri gösterebiliriz" → 1, 2 ve 4):** önce kod arar; kod bulamazsa ve model seçiliyse model alıntı seçer (kullanıcı isteği, 2026-12-14: "model de arasın"): en ilgili 3 sayfanın metninden (sınır bölüm başlığı + terim, tablo başlığı + direnç/ad, konu başlığı + konu sözcükleri sayısına göre sıralı) sınır satırının parametre metnini, değer tablosunun başlığını ya da uygulama bölümünün başlığını kelimesi kelimesine alıntılar; kod alıntının PDF'te birebir geçtiğini doğrular (geçmiyorsa bir kez daha ister, yine geçmiyorsa kullanmaz) ve kesiti kodla aynı kurallarla kendisi kırpar (sınır satırında tablo başlık satırı ve bölüm başlığı, tabloda başlığın altındaki tablo, bölümde başlık ve paragraf); raporda "model (doğrulandı)". *Sınır tablosu satırı:* bulgu bir sınır/aralık üzerineyse (`is_limit_finding`: sınır, aralık, maks/min, aşıyor, mutlak, derating, VIH/VIL/VOH/VOL…; uyumsuzlukta tür + tanım) "Absolute Maximum Ratings" / "Maximum Ratings" / "Limiting values", "Recommended Operating Conditions" / "Operating Ratings", "Electrical Characteristics" / "Specifications" / "Static/DC… Characteristics" bölüm başlıkları (kısa satır, içindekiler değil; bölüm sonraki sayfaya taşabilir) altında satır aranır. Aranan terimler (`limit_param_terms`): bulgunun pin/sinyal adları (`equation_keys`) ve Türkçe sözcüklerin İngilizce parametre adları (besleme → supply voltage, giriş/çıkış gerilimi/akımı, sıcaklık → temperature/junction, çalışma sıcaklığı → operating temperature, güç kaybı → power dissipation, VIH → input high/high-level input…); terim yalnız satırın sol kısmında (parametre/sembol sütunları; ilk %25 tam, %25–45 yarım puan; koşul sütunundaki "VIN = 0 V" sayılmaz) sayılır, çok satırlı hücrenin alt satırı eklenir. Satırda sayı olmalı; şekil/tablo başlığı, "unless otherwise…"/"Note" satırları, pin tablosu satırı, açıklama paragrafı ve "rejection/regulation/ripple/noise…" satırları alınmaz. Bulgu "mutlak/aşıyor" diyorsa mutlak maksimum, "çalışma/aralık/önerilen" diyorsa önerilen çalışma koşulları, VIH/VIL/eşik diyorsa elektriksel karakteristik bölümü +2. Kesit tablonun başlık satırından (Min/Typ/Max/Parameter/Symbol/Rating… en az iki tanesi; yoksa bölüm başlığı, 300 pt'den uzaksa satırın üstü) satıra kadar, satır ve başlık satırı sarıyla vurgulanır; raporda "Datasheet sınır tablosu" ve "bölüm başlığı · satır metni". *Değer tablosu:* hesap bulgusunda denkleme ek olarak "Table 3. Resistor Values for Common Output Voltages" gibi hazır değer tablosu (tablo başlığı: resistor/component values, values for, for common/standard…, output voltage/current/gain settings/selection, adjustment range, trim, selection guide…; ya da "Resistor Selection" gibi kısa başlık) başlığın altında en az üç sayılı satırla aranır, sonraki tablo/şekil başlığında, düz yazıda ya da 40 pt boşlukta durur; "Datasheet değer tablosu"; bulunamazsa ayrıca yazılmaz. *Uygulama notu:* bulgu kondansatör/dekuplaj, çekme direnci/açık drenaj, ısıl/güç kaybı, bobin ya da yerleşim üzerineyse (`app_topics`) "Output Capacitor", "Input and Output Capacitor Selection", "External Capacitors", "Pull-Up Resistors", "Thermal Considerations", "Heatsink Requirements", "Power Dissipation", "Thermal Resistance" gibi alt bölüm başlıkları (en fazla 6 sözcük, her sözcük büyük harfle, rakam/parantez/virgül/madde işareti yok, hemen altında düz yazı satırı) aranır; başlık ve altındaki paragraf sonraki başlığa ya da 200 pt'ye kadar başlığın sütunundan kırpılır; "Datasheet uygulama notu", bulunamazsa "ilgili uygulama bilgisi bölümü bulunamadı". Sütun: bölgede sayfa ortasını aşan satır (tablo, tam genişlik paragraf) varsa tam genişlik, yoksa başlığın sütunu. Deneme (aynı 59 PDF): besleme gerilimi sınır satırı 46'sında (çoğu Absolute Maximum Ratings), değer tablosu 2'sinde (AD712 "Table 4. Recommended Trim Resistor Values…", REF01 "Table 7. Adjustment Range Using Trim Circuit"), kondansatör bölümü 6'sında (LM317 "EXTERNAL CAPACITORS", TLV61048 "Input and Output Capacitor Selection"…), ısıl bölüm 10'unda (LM317/LM1117 "HEATSINK REQUIREMENTS", ADI "THERMAL RESISTANCE"…); grafik eksen etiketleri seyrek de olsa satır sanılabilir. **Şematik:** refdes tam sözcük aranır (U1, U10'da bulunmaz; "U1A" gibi sembol eki kabul), bulgunun diğer parçalarıyla en çok birlikte göründüğü yer seçilir, kesitteki diğer parçalar da vurgulanır; bulgu başına en fazla 2 kesit. Arama ve görüntü `pypdfium2` (çevrimdışı) ile, rapor Qt `QTextDocument` + `QPdfWriter` ile (yeni Qt modülü yok); arama/görüntü arka planda, yazım ana iş parçacığında. Kontrol bitince çıktı klasörü varsa kendiliğinden yazılır; "PDF raporu oluştur" ile yeniden; "Kaydet…" kopyalar; dışa aktarmaya dahildir; "Durdur" kalan kanıtları bırakıp hazırlananlarla yazar. .exe öz-denetimi PDF yazıp pdfium ile açar.

---

## 6. Token yönetimi

- Her model için ayarlar: bağlam penceresi, maks. çıktı token'ı (varsayılan 8k), girdi bütçesi oranı (varsayılan pencerenin %50-60'ı).
- Blok boyutu, çalışan modeller arasındaki **en küçük** pencereye göre sabitlenir (aynı bloğu üç model de aynı girdiyle görmeli). Alternatif olarak her modele göre ayrı boyut verilmez, çünkü skorlama için aynı girdi gerekir.
- Token tahmini başlangıçta muhafazakâr: JSON'da yaklaşık 3 karakter = 1 token. API cevabındaki `usage` bilgisiyle otomatik kalibre edilir.
- Datasheet JSON'ları bloğa eklenirken tekrarlanan parça türü için bir kez eklenir (aynı MPN için tek kopya). Gereksiz alanlar ("Datasheet'te bulunmuyor") ayıklanır.
- Bir blok yine de sığmazsa daha küçük bloklara bölünür.

---

## 7. Model ayarları (arayüzden girilir, 3 adet)

Her model için: görünen ad (model1/2/3), API URL, model adı, API anahtarı, zaman aşımı, bağlam penceresi, maks. çıktı token'ı, sıcaklık (varsayılan düşük, örn. 0.1), SSL doğrulama (açık/kapalı/özel CA dosyası), kullanılsın/kullanılmasın seçimi, rol seçimleri (üretici, hakem, özet yazarı).

- Varsayılan API formatı: OpenAI uyumlu `/v1/chat/completions`. Farklıysa `llm/client.py` içinde adapter eklenir.
- "Bağlantıyı test et" düğmesi. Cevaptaki `usage` bilgisi okunur.
- JSON çıktısı için model destekliyorsa `response_format` kullanılır, desteklemiyorsa istem içinde şema + "yalnızca JSON" talimatı ve ayrıştırma/onarma.
- Ayarlar yerel bir yapılandırma dosyasında saklanır (anahtar hariç).

Uygulama notları (Aşama 6):
- URL biçimleri: `https://host` → `/v1/chat/completions` eklenir, `https://host/v1` → `/chat/completions` eklenir, tam adres olduğu gibi kullanılır.
- Yeniden deneme yalnız bağlantı hatası, zaman aşımı, 429 ve 5xx için (üstel bekleme). 401/403/404 hemen raporlanır.
- `response_format` 400 ile reddedilirse o model için kapatılır; cevap ayrıştırıcısı kod çiti, baştaki/sondaki metin ve sondaki virgülleri onarır.
- `httpx` sistem proxy ayarlarını kullanmaz (`trust_env=False`); veri yalnızca girilen adrese gider.
- "Bağlantıyı test et" formdaki kaydedilmemiş değerlerle çalışır; süre, `usage`, JSON modu ve akış desteğini gösterir.
- **Akışlı cevap (2026-10-18, kullanıcı bildirimi: bloklar zaman aşımıyla başarısız):** varsayılan `stream: true` (+ `stream_options.include_usage`); zaman aşımı iki SSE parçası arasındaki en uzun sessizliktir (varsayılan 300 sn; kayıtlı eski varsayılan 120 sn yüklemede 300'e yükseltilir). Sunucu `stream`/`stream_options`'ı 400 ile reddederse o model için kapatılır; akış istense de düz JSON dönen sunucu desteklenir. Zaman aşımı en fazla bir kez yinelenir. Bloğu zaman aşımına düşen model, bloğu çıktı bütçesi yarıya inmiş planla (pasifler ayrı gruplarda) bir kez daha dener (`split_retry`).

---

## 8. Çıktı JSON şeması

Üç modele de aynı şema verilir. Anahtarlar İngilizce, değerler (özet, gerekçe, yorum) Türkçe.

Üst düzey: `schema_version`, `meta`, `board_summary`, `verified_rails`, `blocks`, `components`, `discrepancies`, `test_knowledge`, `uncertainties`.

**Kod doldurur:** `meta`, `verified_rails`, blok kimliği/bileşen listesi/raylar/arayüzler, bileşenlerin pin-net listesi, `datasheet_status`, uyumsuzluk kayıtlarının kanıt alanları.
**Model doldurur:** `function`, `summary`, `signal_flow`, `claims`, `role`, `key_specs`, `expected_operation`, `model_decision`/`reasoning`/`confidence`/`severity`, `test_knowledge`, `board_summary`.

```json
{
  "schema_version": "1.0",
  "meta": {
    "generated_at": "", "netlist_file": "", "netlist_hash": "sha256:...",
    "datasheet_count": 0, "component_count": 0, "dnp_count": 0,
    "model": { "id": "model2", "name": "", "role": "producer" },
    "source_model_map": {}
  },
  "board_summary": {
    "written_by": "", "executive": "", "technical": "", "power_architecture": "",
    "signal_chain": "", "interfaces": "", "test_considerations": "", "risks": "",
    "code_validation": { "unknown_refdes": [], "unlinked_claims": 0, "passed": true }
  },
  "verified_rails": [
    { "net": "/-5V", "type": "negative_supply", "nominal_voltage": -5.0, "ground_kind": null,
      "ic_count": 6, "ic_pins": ["ASW101.7"], "detected_by": ["name_regex", "net_class", "pintype"],
      "user_confirmed": true, "user_changed": false, "warning": null }
  ],
  "blocks": [
    { "block_id": "B03", "name": "", "function": "", "components": [], "supply_rails": [], "ground": [],
      "interfaces": { "inputs": [{"net": "", "from_block": [], "kind": null}],
                      "outputs": [{"net": "", "to_block": [], "kind": null}],
                      "control": [{"net": "", "from": [], "blocks": [], "kind": null}],
                      "unknown": [{"net": "", "blocks": [], "kind": null}] },
      "summary": "", "signal_flow": "",
      "claims": [ { "text": "", "basis": "netlist|datasheet|inferred", "refs": [], "confidence": "low|medium|high" } ],
      "source_model": null, "block_score": null }
  ],
  "components": [
    { "refdes": "ASW101", "block_id": "B03", "type": "", "type_source": "netlist|datasheet|model|null",
      "mpn": "", "value": null, "populated": true,
      "datasheet_status": "found|missing", "role": "",
      "pins": [ { "pin": "7", "net": "/-5V", "pintype": null, "datasheet_name": "V+",
                  "datasheet_function": "", "effective_function": "",
                  "function_source": "model_decision", "discrepancy_id": "D012" } ],
      "key_specs": {}, "expected_operation": "", "confidence": "low|medium|high" }
  ],
  "discrepancies": [
    { "id": "D012", "refdes": "", "kind": "pin_function_mismatch", "datasheet_claim": "",
      "netlist_evidence": "", "model_decision": "netlist_trusted|datasheet_trusted|unresolved",
      "reasoning": "", "confidence": "", "needs_human_check": true, "severity": "low|medium|high" }
  ],
  "test_knowledge": {
    "power_tree": [ { "rail": "", "source": "", "feeds_blocks": [], "expected_voltage": 5.0, "tolerance": "" } ],
    "test_points": [ { "refdes": "", "net": "", "block_id": "", "accessible": true } ],
    "inaccessible_critical_nets": [ { "net": "", "reason": "", "block_id": "" } ],
    "expected_measurements": [ { "net": "", "condition": "", "expected": "", "basis": "" } ],
    "fault_hints": [ { "block_id": "", "symptom": "", "possible_causes": [], "check_order": [], "basis": "inferred" } ],
    "dnp_impact": [ { "refdes": "", "effect": "" } ]
  },
  "uncertainties": []
}
```

**Entegre ayrıntıları (kullanıcı isteği, 2026-10-14):** `components[]` ek alanları:
- **Pasif parçaların pinleri (kullanıcı kararı, 2026-11-03):** yalnız `pin`, `net`, `pintype`, `board_connection` yazılır (datasheet ve model pin alanları pasiflerde hep boştu; dosyanın yarısı bu boş alanlardı). Şemada pin için zorunlu alanlar `pin`, `net`.
- Kod: `datasheet_specs` (budanmış "3. TEKNİK ÖZELLİKLER"), `datasheet_purpose`; her pinde `datasheet_electrical`, `datasheet_connection`, `datasheet_details` ve `board_connection` (raysa `ray: NET (V)`, değilse net'teki diğer parçalar değerleriyle, en fazla 8); `circuit_analysis` (`circuit.py`): op-amp kanalları datasheet pin adlarından (OUT/-IN/+IN, A/B/1/2 kanal ekleri) bulunur; tampon, evirici (−Rf/Rin), evirmeyen (1+Rf/Rg), transempedans (Rf, V/A), geri beslemesiz; geri beslemedeki kondansatörle köşe frekansı; DNP, MPN'den gelen veya okunamayan değerler notlanır, belirsizse kazanç `null`. Aynı çözümleme blok girdisine `code_analysis` olarak eklenir.
- Model (`PROMPT_VERSION` 2): datasheet'i olan ve datasheet pin numaraları kartla örtüşen her entegre için `pin_checks` (pin, datasheet'e göre beklenen bağlantı, `ok|mismatch|unclear`, not; 32'den çok pinde en önemli 32) ve `operating_limits` (parametre, pinler, min/typ/max, birim, koşul, karttaki değer, sınırlar içinde mi, kaynak). `pin_checks` pinlere `expected_connection`/`check_status`/`check_note` olarak işlenir. Kod kontrolü: pin parçada olmalı, `operating_limits.pins` geçerli `REFDES.PIN`, min ≤ max, beklenen entegrede `pin_checks` boş olamaz (düzeltme turu). Çıktı tahmini entegre başına pin sayısıyla büyür.

**Kodla ölçüm bilgisi ve test planı (kullanıcı isteği, 2026-10-15)** (`dc_analysis.py`, `pipeline/test_plan.py`, model kullanılmaz):
- DC çözümü: onaylı ray gerilimlerinden direnç ağları düğüm analiziyle çözülür; 0 Ω, ferrit ve bobin kısa devre, kondansatör açık devre, test noktası ve boştaki konnektör (koşul olarak yazılır) akım çekmez, diyot iletimde değil varsayılır (koşul). Datasheet'e göre giriş/NC/FB olan entegre pinleri akım çekmez. Entegre çıkışı veya yönü bilinmeyen pin (datasheet'siz entegre), ayrık parça, okunamayan direnç değeri, gerilimi onaylanmamış ray veya raya direnç yolu olmayan ağ çözülmez (tahmin yok). Sonuç `test_knowledge.dc_operating_points`, `test_points[].expected_voltage`, blok girdisinde `dc_voltages`.
- Regülatör: datasheet tip/amaç metninden tanınır; giriş (IN/VIN…, yoksa V+/VCC/VDD), çıkış (OUT/VOUT…, yoksa SW/LX'ten bobin üzerinden), FB/ADJ pin adlarından. Çıkış = Vfb·(1+Rüst/Ralt) (paralel dirençler birleştirilir; Vfb datasheet "geri besleme/referans gerilimi" alanından, aralıksa ortası) ya da datasheet sabit çıkış değeri. Onaylı rayla ±%5 karşılaştırılır. Bileşende `regulator_analysis`, blok girdisinde `code_analysis.<refdes>.regulator`.
- Kod güç ağacı `test_knowledge.power_tree_code`: giriş konnektörü → regülatör → raylar arası ferrit/0 Ω/bobin; girişten çıkışa sıralı. Modelin `power_tree`'si ayrı kalır.
- Kontrol pinleri `control_pins`: EN/SEL/RESET/IN/CS/WP… adlı veya görevi kontrol/lojik olan datasheet pinleri (op-amp girişleri, regülatör girişi, besleme ve NC hariç). Durum: rayda → HIGH/LOW; çözülmüş gerilim → datasheet VIH/VIL eşiğiyle, yoksa entegrenin pozitif beslemesinin %70/%30'u; entegre/ayrık sürücü → `sürülüyor`; yalnız konnektör veya hiçbir şey → `yüzer`; DNP çekme direnci notlanır. Model (`PROMPT_VERSION` 3) doğruluk tablosuyla birleştirip isteğe bağlı `default_state` yazar.
- `operating_limits` kayıtlarına kod `code_board_value` (pinlerin bilinen gerilimleri) ve `code_within_limits` ekler; besleme sınırlarında `null` (aralık genelde iki ray arasındaki farktır).
- Test erişimi `test_knowledge.test_access`: entegre pini olan her (ground dışı) net için `direct` / `via_short` / `via_resistor` / `none`, ölçüm noktaları, kritiklik (ray, kontrol pini, regülatör çıkış/FB, uyumsuzluk pini, OUT/CLK/REF/FB/RST/EN/SEL… pin veya net adı); blok başına kapsam yüzdesi. Erişilemeyen kritik net'ler `inaccessible_critical_nets`'e `source: "code"` ile eklenir.
- **Test planı isteğe bağlı (kullanıcı isteği, 2026-11-03: "test planı oluşturmasın"):** `thresholds.make_test_plan` (varsayılan kapalı, Ayarlar → Eşikler "Test planı oluştur"). Kapalıyken `test_plan` boş liste kalır, `test_plan.xlsx/csv` yazılmaz ve önceki çalıştırmadan kalanlar silinir. DC çözümü, test erişimi ve kontrol pinleri yine hesaplanır.
- Test planı `test_knowledge.test_plan` (satır: id, kategori, blok, net, ölçüm noktası, erişim, ölçüm, beklenen, birim, min, maks, tolerans, koşul, kaynak, refs, not). Sıra: besleme (güç ağacı sırası, ±%5) → kontrol pinleri (datasheet eşikleri) → DC çalışma noktaları (±%5) → modelin beklenen ölçümleri. `finalize` birleştirilmiş belgeden `test_plan.xlsx` (ek kütüphanesiz) ve `test_plan.csv` (UTF-8 BOM, `;`, ondalık virgül) yazar; sonuç ekranında "Test planı" sekmesi. Dışa aktarma ve blok bölme bu bilgileri de taşır.

Kurallar:
- `fault_hints` ilk sürümde üretilir ama her zaman `basis: "inferred"` etiketlidir.
- `uncertainties` tek yerde toplar: datasheet'i olmayan parçalar, çözülmemiş uyumsuzluklar, tartışmalı bloklar, düşük güvenli seçimler.
- Büyük kartlarda `components` ve `test_knowledge` blok bazında ayrı dosyalara bölünebilir (arıza analizi aracı yalnızca ilgili bloğu yükler).
- Şemanın makine okunur hali `schema/board_info.schema.json` dosyasında tutulur, doğrulama bununla yapılır.

Skor logu şeması (`scoring_log.json`): `mode`, `rounds[]` (block_id, candidate, judge, scores, code_validation_score, comment, evidence, low_confidence), `block_results[]` (block_id, winner, avg_score, disputed), `overall_winner`, `merged_vs_best_single`, `user_rail_edits`, `decision_comment`.

Çıktı dosyaları: `model1.json`, `model2.json`, `model3.json`, `merged_best.json`, `scoring_log.md`, `scoring_log.json`, `test_plan.xlsx`, `test_plan.csv`, `bloklar/` (blok başına `.md`), `tasarim_kontrolu.json/.md/.xlsx/.pdf` (tasarım kontrolü, bkz. 5 Adım 10).

---

## 9. Arayüz

Adım adım ilerleyen pencereler:
1. **Ayarlar:** 3 model (bölüm 7), eşikler (varsayılan 3 entegre, token bütçesi oranı, skor farkı eşiği, skor ağırlıkları, hibrit oran), regex ve pasif listesi.
2. **Girdi:** netlist dosyası ve datasheet klasörü seçimi, yükleme özeti, eşleşmeyen datasheet listesi. **Tüm parçalar tablosunda sınıf ve tür düzenleme (kullanıcı isteği, 2026-11-15):** Sınıf (entegre/pasif/ayrık/konnektör/test noktası veya "Otomatik") ve Tür hücreleri çift tıklayıp değiştirilir; değişen hücreler renkli görünür, "Değişiklikleri uygula" ile uygulanır ("Değişiklikleri at" geri alır), arama kutusu refdes/sınıf/tür/MPN/açıklamada süzer. Elle seçilen sınıf (`Component.category_user`, `component_types.apply_category`) tür ve önek kurallarının önündedir (gerekçe "kullanıcı seçti"); "Otomatik" kurallara döner. Elle yazılan tür `type_source: "user"`. Uygulanınca raylar ve bloklar yeniden hesaplanır; değiştirilen blokların üretim kayıtları yenilenir. Çıktıda bileşene `category_source: "user" | "code"` yazılır. **Donma (kullanıcı bildirimi, 2026-11-16: 53 değişiklik uygulanınca program dondu):** tür tablosu doldurulurken ve toplu işaretlemede (Tümünü seç, Önerileri işaretle, Seçimi kaldır) her işaret kutusu sinyali tüm satırları tarıyordu (satır sayısının karesi; 900 türsüz parçalı sentetik kartta 7,9 sn, yüklemede de); tablo sinyalleri işlem boyunca kapalı, düğmeler sonda bir kez güncellenir (2,5 sn, kalan süre satır başına seçim kutusu).
3. **Ray onayı:** bölüm 5 Adım 1 listesi. **Net adları kopyalanabilir (kullanıcı isteği, 2026-12-01):** Ctrl+C seçili satırların net adlarını (satır başına bir ad), sağ tık menüsü tıklanan satırın ya da seçili satırların net adlarını panoya yazar; "(olası)" eki kopyalanmaz.
4. **Blok önizleme:** kodla çıkan bloklar, bileşen sayıları, tahmini token. **Uyumsuzluklar sekmesi (kullanıcı bildirimi, 2026-11-29: uzun açıklamalar düzgün görünmüyordu; dar panelde açıklama sütunları ekran dışına itiliyor, satırlar çok uzuyordu):** her uyumsuzluk tek satırdır, uzun metin "…" ile kısalır (sütun genişliği elle değiştirilebilir); seçilen satırın bütün metni (ID, blok, parça, tür, pinler, datasheet diyor, netlist'te) tablonun altındaki ayrıntı kutusunda gösterilir.
5. **Çalıştırma:** hangi modeller çalışacak (1/2/3 seçimi), ilerleme (blok/model bazında), tahmini ve gerçek token kullanımı, iptal/devam etme. Uzun işlerde ilerleme diske kaydedilir, uygulama kapanırsa kaldığı yerden devam eder. **Zamanlı başlatma (kullanıcı isteği, 2026-11-17: "3 saat sonra başlatılsın"):** süre ("süre sonra", HH:mm; varsayılan 00:00, kullanıcı isteği 2026-11-29) ya da saat ("saatinde"; geçmişse ertesi gün) seçilip "Zamanla" ile kurulur; saniyelik zamanlayıcı duvar saatine bakar (uyku sonrası geçmişse hemen başlar), zaman gelince `start(restart=False)` çalışır; çalıştırma sürüyorsa yeniden başlatılmaz, hazır değilse günlüğe neden yazılır (zamanlarken de uyarır). Elle başlatma zamanlamayı kaldırır; bekliyorken pencere kapatılırsa onay sorulur. **Çıktı klasörü yazma denemesi (kullanıcı bildirimi, 2026-11-27: Masaüstü seçilince hiçbir dosya, `.pcb_run` bile oluşmadı):** çalıştırma başlamadan önce çıktı klasörü oluşturulup içine deneme dosyası yazılır ve silinir (`outdir.check_writable`); yazılamazsa analiz başlamaz, günlükte klasör yolu ve hata yazar. Erişim engeli (PermissionError, WinError 5) için Windows 'Denetimli klasör erişimi' (fidye yazılımı koruması) ve izin verme yolu önerilir. Aynı deneme Girdi ekranında klasör seçilince yapılır; çalıştırma sırasında çıkan yazma hatasına da aynı öneri eklenir.
6. **Sonuç:** skor tablosu, tartışmalı bloklar, kazanan, birleştirilmiş JSON ile tek model kazananının karşılaştırması, log görüntüleme, dosyaları dışa aktarma.
7. **Tasarım kontrolü:** Excel'den yüklenen soru listesine göre uygunsuzluklar (bütün sorular modelle); tablo (No, grup, soru, kritiklik, sonuç, kaynak, bulgu sayısı, özet; altta sorular dışı uyumsuzluklar), sonuç süzgeci, seçilen sorunun bulguları alttaki ayrıntı kutusunda; datasheet PDF klasörü ve şematik PDF seçimi, "PDF raporu oluştur" (bkz. 5 Adım 10).
8. **Soru-cevap:** kart hakkında serbest soru (bkz. 5 Adım 9).

UI iş parçacıklarında çalışır (arayüz donmaz), tüm ağ çağrıları arka planda.
- **Fare tekerleği (kullanıcı isteği, 2026-11-29: ray türü/malzeme türü kutularının üzerinde sayfa kaydırılırken seçim değişiyordu):** uygulamanın tamamında açılır kutular ve sayı/saat kutuları tekerlekle değişmez; tekerlek olayı kutunun bulunduğu sayfaya/tabloya iletilir, kaydırma sürer (`ui/wheel_guard.py`, uygulama geneli olay süzgeci). Değer tıklayıp seçerek, yazarak ya da oklarla değişir; açık açılır listenin kaydırması etkilenmez.
- **Uygulama adı (kullanıcı isteği, 2026-11-15):** sol üstte üç satır: "KARTAI", altında "Şematik Analiz Asistanı", en altta "YAPAY ZEKÂ DESTEKLİ"; pencere başlığı "KARTAI Şematik Analiz Asistanı <sürüm>". Ayar klasörü ve kayıtlı tercihler değişmedi. **Exe adı** `KARTAI-Sematik-Analizi.exe` (kullanıcı isteği, 2026-11-15; önce `PCB-Kart-Analizi.exe`); Releases'teki eski adlı dosya derlemede silinir.
- **Blok önizleme ayrıntı paneli (kullanıcı bildirimi, 2026-11-15: "Seçili önerileri uygula"da `_show_detail` StopIteration, düzenlemeler yine uygulanıyordu):** ağaç yenilenirken seçim sinyali kapalıdır (Qt seçimi eski, artık olmayan bloğun satırına taşıyabiliyordu); olmayan blok için ayrıntı boş kalır.
- **Kaydırma çubukları (kullanıcı isteği, 2026-11-10):** tüm ekranlarda dikey/yatay kaydırma çubuklarının uçlarında ok düğmeleri vardır (tıklama bir adım, basılı tutma sürekli kaydırma; `theme.py`, `assets/arrow_*_{dark,light}.svg`).
- **Arka plan işleri (kullanıcı bildirimi 2026-11-02, "Signal source has been deleted" çökmesi, tür tamamlamada):** sonuçlar işin kendi sinyal nesnesiyle değil, uygulama boyunca yaşayan tek bir aktarıcıyla ana iş parçacığına iletilir; çalışan işler bitene kadar tutulur, pencere kapanırken iptal edilir (`ui/workers.py`). .exe her açılışta ayar klasörüne `baslatma_gunlugu.log` yazar (aşamalar, faulthandler); önceki açılışın günlüğü `baslatma_gunlugu_onceki.log` olarak saklanır (kullanıcı bildirimi, 2026-12-09: program kendiliğinden kapandı, yeniden açılınca çökme kaydı siliniyordu). Biten işler bir süre daha tutulur (son başvuru iş parçacığı run() içindeyken bırakılmasın).

Uygulama notları (Aşama 10):
- Sonuç ekranı: "Dışa aktar…" çıktı dosyalarını seçilen klasöre kopyalar (`.pcb_run` hariç, kaynakla aynı klasör reddedilir); istenirse `merged_best.json` blok başına `merged_blocks/<blok>.json` + `index.json` olarak bölünür (`pipeline/export.py`). Blok dosyasında bloğun parçaları, uyumsuzlukları, rayları, test bilgisi ve ilgili belirsizlikler bulunur; DNP etkisi, bloğun ray dışı net'lerine dokunan DNP parçalarından seçilir.
- "Çalışma kayıtlarını sil" `.pcb_run` klasörünü (ilerleme + ham cevaplar) onayla siler.
- Arayüzsüz çalıştırma: `pcb-analyzer-cli` (`cli.py`), ray onayında tespitin varsayılan işaretli satırlarını kabul eder ve uyarılı satırları loglar.
- Kullanım kılavuzu: `docs/KULLANIM_KILAVUZU.md`.

---

## 10. Test stratejisi

- Küçük sentetik kart (30-50 parça: regülatör, op-amp, analog anahtar, pasifler, konnektör, test noktaları, birkaç DNP) ve sahte datasheet JSON'ları. İçine bilerek uyumsuzluk koy (SPST/SPDT, yanlış polarite, NC pininde sinyal).
- Sentetik **büyük** kart üreticisi (binlerce parça) ile blok ayırma ve token bütçesi testi.
- `mock_llm_server.py`: OpenAI uyumlu, iyi/kötü/bozuk JSON/kesilmiş çıktı/zaman aşımı senaryoları, farklı `usage` değerleri.
- Birim testleri: loader tutarlılığı, MPN eşleştirme, regex ray tespiti, entegre sayımı, blok ayırma, uyumsuzluk tespiti, skor hesabı (hibrit, beraberlik, 2 model modu), birleştirme tutarlılık kontrolü, şema doğrulama.
- Uçtan uca test: mock sunucularla tüm pipeline.

**Senaryo kartları (2026-11-02, kullanıcı isteği: "birkaç kart oluştur, test et, hata bul")** (`tests/scenario_boards.py`, `tests/test_board_scenarios.py`): A buck+MCU+EEPROM, B analog ön kat, C röle kartı (entegresiz), D bozuk netlist; ayrıca FPGA ve 2130 parçalı büyük kart. Bulunup düzeltilenler:
- Değer okuma: Yunanca μ (U+03BC) çöküyordu; "10K 1%", "4.7uF 10% 16V", "RES 10K 1% 0402" okunuyor; "10mR" miliohm, tek başına "10m" ve "10MF" belirsiz (`null`), "DNP 0402" kılıf sayılmaz.
- "Geri besleme gerilimi (VFB)" besleme aralığı sanılıyordu (yanlış `supply_out_of_range`); "besleme akımı", PSRR de hariç.
- Negatif besleme pini (V-, VEE) ground'da: tek beslemeli kullanım, `supply_polarity` ve ray uyarısı yok.
- Datasheet'te "Normalde kapalı uç" yazan NC pini `nc_pin_connected` sayılmaz ("bağlantısız" yazıyorsa sayılır).
- Ray: ferrit/bobin/0 Ω arkasındaki, yalnız entegre besleme pinlerine giden net (tek entegreli VDDA) işaretli gelir, gerilim kaynak raydan (`filtered_branch`, `filtered_from`). Ad parçalarından gerilim: VIN_24V, VREF_2V5, P3V3, N5V, AVDD_1P8.
- Netlist: `populated` metin/sayı ("false", "0", "DNP") anlaşılır; aynı sorun tek satırda "(N kez)".
- Test planı: doğrudan raya bağlı kontrol pinleri (WP/A0 → GND) satır üretmez; aynı net'teki kontrol pinleri tek satır.
- Bloklar: transistör/röle içeren entegresiz küme "konnektörler arası hat" değil, kendi işlevsel bloğu ("K1, Q1 çevresi"). Bölme tahmini tam blok girdisinden küçük kaldığında (büyük kartta 101k > 60k token) bölme düzeltilmiş katsayıyla tekrarlanır; düzenleme bütçe kontrolü de bu oranı kullanır.
- 64 pinden büyük parçada netlist'in yalnız bağlı pinleri listelemesi `pin_count_mismatch` değildir.
- Soru-cevap: "CHASSIS_R1", "U2.A" gibi refdes'ler bütün olarak bulunur (önce "R1" sanılıyordu).

**10 kart karşılaştırması (2026-11-04, kullanıcı isteği: farklı türde 10 kartta eski ve yeni blok ayırma):** analog ön kat, sayısal G/Ç, FPGA, sensör, işlemci/haberleşme, motor sürücü, röle çıkış, güç, izoleli veri toplama, arayüz kartı (57–119 parça, kullanıcının biçiminde 12–25 bin karakterlik datasheet'ler, parça başına "aynı devrede olmalı" etiketi). Eski (bütçeyle bölen, tüm raylar kesik) → yeni (çağrı bölme + yerel ray): 73 → 50 blok, kopan devre 19/73 → 8/73, ana bloğundan kopan parça 122 → 47, model çağrısı 73 → 77, en büyük çağrı girdisi bütçenin (41.800) altında. Bulunan hata: gerilimi girilmemiş rayın olduğu besleme aralığı kontrolü çöküyordu (`_fmt_v`). **Datasheet biçimi karşılaştırması (2026-11-08, kullanıcı isteği):** aynı 10 kartın 58 datasheet'i LTC2852/LT6700 biçimine çevrildi; önceki sürüm (2c16169) → yeni: uyumsuzluk 87 → 9 (78 yanlış `pin_count_mismatch` exposed pad yüzünden, 1 mutlak maksimumdan yanlış `supply_out_of_range`; gerçek bir aralık dışı besleme önceki sürümde kaçırılıyordu), `unknown_pin_fields` uyarısı 58 → 0, tanınan op-amp kanalı 3 → 8, modele giden girdi %3 az.

---

## 11. Uygulama sırası (aşamalar)

Her aşama sonunda testler çalıştırılır, kullanıcıya kısa özet verilir ve sonraki aşamaya geçmeden onay beklenir.

1. **İskelet + `tools/inspect_netlist.py`**: kullanıcı gerçek netlist'te çalıştırıp yapı özetini yapıştırır. Bu özetle bölüm 4 doğrulanır.
2. Netlist/datasheet loader, MPN eşleştirme, bağlantı grafiği, sentetik fixture'lar.
3. Ray tespiti + ray onay ekranı.
4. Blok ayırma + önizleme + token tahmini.
5. Uyumsuzluk raporu.
6. LLM istemcisi, ayarlar ekranı, mock sunucu, bağlantı testi.
7. Üretim aşaması (istemler, şema doğrulama, düzeltme turları, ilerleme kaydı).
8. Kod doğrulama skoru + çapraz skorlama + log.
9. Birleştirme + tutarlılık kontrolü + kart özeti.
10. Sonuç ekranı, dışa aktarma, uçtan uca test, paketleme (`pip install`) ve kullanım kılavuzu.
11. Soru-cevap ekranı (kart hakkında sohbet).
12. Tasarım kontrolü ekranı (soru listesi Excel'den).

---

## 12. Henüz netleşmemiş noktalar (varsayılanlarla ilerle, kullanıcıya bildir)

- Gerçek netlist'in `type` değer listesi ve refdes önek yapısı (alan adları 4.1'de doğrulandı).
- Şirket içi API'nin gerçekten OpenAI uyumlu olup olmadığı.
- Modellerin gerçek maks. çıktı token'ı.
- Blok ayırma sonucunun mühendis gözüyle uygunluğu (ilk gerçek kartta kullanıcıyla gözden geçirilecek).
