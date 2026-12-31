# Kullanım Kılavuzu

Bu uygulama bir kartın `netlist.json` dosyasını ve datasheet JSON klasörünü okur. Şirket içi 1, 2 veya 3 dil modeliyle kartı blok blok analiz eder ve test amaçlı **kart bilgi JSON'u** üretir. Ayrıntılı tanım için [SPEC.md](../SPEC.md) dosyasına bakın.

Kısa akış: **Ayarlar → Girdi → Ray onayı → Blok önizleme → Çalıştırma → Sonuç → Tasarım kontrolü → Soru-cevap**. Pencerenin altındaki `← Geri` / `İleri →` düğmeleriyle veya soldaki adım listesinden ilerlenir.

---

## 1. Kurulum

### Kolay yol: Windows .exe (Python gerekmez)

`KARTAI-Sematik-Analizi.exe` dosyasını istediğiniz bir klasöre koyup çift tıklayın. Kurulum gerekmez.
- İlk açılış 10-20 saniye sürebilir, çünkü dosya kendini geçici klasöre açar.
- Ayarlar her kullanıcı için `%APPDATA%\pcb_analyzer\` altında tutulur. API anahtarları aynı klasörde Windows kullanıcınıza şifrelenmiş `api_keys.dat` dosyasında ve Windows Kimlik Bilgisi Yöneticisi'nde saklanır.
- SSL doğrulama "Açık" iken Windows'un sertifika deposu kullanılır. Şirket kök sertifikası orada kayıtlıysa ek ayar gerekmez.
- Uygulama açılmazsa hata ayrıntısı `%APPDATA%\pcb_analyzer\baslatma_hatasi.log` dosyasına yazılır.
- Uygulama kendiliğinden kapanırsa yeniden açmadan önce ya da sonra `%APPDATA%\pcb_analyzer\baslatma_gunlugu_onceki.log` (yeniden açıldıysa) veya `baslatma_gunlugu.log` dosyasına bakın; çökme dökümü (faulthandler) buradadır.

Exe, depodaki "Windows exe" GitHub Actions iş akışıyla Windows sunucusunda derlenir (`packaging/pcb_analyzer.spec`). Elle derlemek için: `pip install pyinstaller` ve `pyinstaller packaging/pcb_analyzer.spec`.

### Python ile kurulum

**En kolay yol:** klasördeki `baslat.bat` dosyasına çift tıklayın. `pip install -e .` gerekmez: gereken kütüphaneler (`requirements.txt`) eksikse bir kez kurulur, sonra program bu klasördeki kaynaktan açılır. `pip install -e .` sırasında "subprocess-exited-with-error" alıyorsanız bu yolu kullanın. Klasörde `.venv` veya `venv` sanal ortamı varsa `baslat.bat` onun Python'unu kullanır (kütüphaneler oradaysa hiçbir şey indirilmez); yeni sürümü bu klasörün üzerine kopyalarken sanal ortam klasörüne dokunmayın. Sonraki açılışlarda yalnız program açılır. Yeni sürüm ZIP'ini başka bir klasöre açarsanız o klasördeki `baslat.bat`'ı kullanın; her zaman o klasördeki kod çalışır.

Komutla çalıştırmak isterseniz: `pip install -e .` **yalnız bir kez** (klasör başına) gerekir; sonraki her açılışta yalnız `pcb-analyzer` yazın. Yeni sürümü **aynı klasöre** açıp eski dosyaların üzerine yazarsanız kurulumu tekrarlamanız gerekmez; **yeni bir klasöre** açarsanız o klasörde `pip install -e .` komutunu bir kez daha çalıştırın (yoksa `pcb-analyzer` eski klasördeki kodu açar).

Python 3.11 veya üstü gerekir.

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate     # Linux / macOS
pip install .                   # geliştirme için: pip install -e ".[dev]"
```

Şirket ağı pip'te `CERTIFICATE_VERIFY_FAILED` hatası verirse, önce aynı pencerede `set PIP_TRUSTED_HOST=pypi.org files.pythonhosted.org` yazıp `python -m pip install --upgrade pip` çalıştırın. Güncel pip Windows sertifika deposunu kullanır.

İnternet erişimi olmayan bir makinede, wheel dosyası bağımlılıklarla birlikte başka bir makinede hazırlanıp taşınabilir:
`pip wheel . -w paketler` ve hedefte `pip install --no-index --find-links paketler pcb-analyzer`.

Başlatma:

```bash
pcb-analyzer            # arayüz
python -m pcb_analyzer  # aynı şey
```

---

## Model istemleri

Modellere giden bütün istemler (sistem metni, görev ve cevap şablonu) `docs/MODEL_ISTEMLERI.md` dosyasındadır. Dosya koddan üretilir: `python tools/dump_prompts.py`.

## Görünüm

Uygulama varsayılan olarak koyu temayla açılır. Sol alttaki **Açık tema / Koyu tema** düğmesi temayı değiştirir; seçim hatırlanır (yalnız görünüm tercihi saklanır, kart verisi değil). Ana eylem düğmeleri (Yükle, Rayları onayla, Başlat, Sor, Kaydet, İleri) renkli, geri alınamaz eylemler (Çalışma kayıtlarını sil) kırmızı çerçevelidir. Tüm listelerin ve tabloların kaydırma çubuklarının iki ucunda ok düğmeleri vardır: her tıklama bir satır (yatayda bir adım) kaydırır, basılı tutunca sürekli kaydırır.

## 2. Ayarlar (1. ekran)

![Ayarlar](screenshots/1_ayarlar.png)

Her model (`model1`, `model2`, `model3`) kendi sekmesindedir:

| Alan | Açıklama |
|---|---|
| Bu model kullanılsın | İşaretli olmayan model hiç çağrılmaz. |
| API URL | `https://sunucu`, `https://sunucu/v1` veya tam `/v1/chat/completions` adresi. |
| Model adı | Sunucudaki model kimliği. |
| Kullanıcı adı | Sizin adınız (ör. ad.soyad). Yalnız ileride veri toplamak için ayar dosyasında saklanır; API'ye gönderilmez. |
| API anahtarı | Bir kez girip `Kaydet`e basmanız yeter; `Bağlantıyı test et` başarılı olursa da kaydedilir. `Anahtarı sil` ile kaldırılır. Anahtar ayar dosyasına yazılmaz; Windows kullanıcınıza şifrelenmiş olarak ayar klasöründeki `api_keys.dat` dosyasında ve Windows anahtar deposunda saklanır (durum: "Kayıtlı (Windows kullanıcısına şifreli dosyada)"). Dosya yalnız sizin Windows kullanıcınızla bu bilgisayarda çözülebilir; başka bilgisayarda bir kez yeniden girmeniz gerekir. İkisi de olmazsa anahtar yalnız program açıkken tutulur; kalıcı olsun isterseniz `PCB_ANALYZER_API_KEY_MODEL1` (MODEL2, MODEL3) ortam değişkenine yazın. |

**Bağlantıyı test et** düğmesi formdaki (henüz kaydedilmemiş) değerlerle kısa bir istek gönderir. Cevap süresini, `usage` bilgisini ve JSON modunun desteklenip desteklenmediğini gösterir.

**Gelişmiş ayarları göster** kutusu şunları açar:
- zaman aşımı, bağlam penceresi, maksimum çıktı token'ı, sıcaklık
- SSL doğrulama (Açık / Kapalı / Özel CA dosyası)
- yeniden deneme sayısı, hız sınırı
- roller: **Üretici**, **Hakem**, **Özet yazarı**

Hiçbir model hakem olarak işaretlenmezse tüm modeller hakemlik yapar.

Diğer sekmeler:
- **Eşikler ve skor:**
  - entegre eşiği (varsayılan 3) ve blok sınırları (entegre sayısı varsayılan sınırsız, yalnız token bütçesi; entegresiz en küçük blok 3 parça)
  - merkez entegre eşikleri (en az 24 sinyal net'i ve en az 3 bağlı entegre; bkz. Blok önizleme)
  - girdi bütçesi oranı, düzeltme turu sayısı (3)
  - skor ağırlıkları, hakem/kod oranı (%70 / %30) ve tartışmalı blok eşiği (3 puan)
  - hakem sapması düzeltmesi ve hata ayıklama modu
- **Desenler:** besleme ve ground adı desenleri (ör. `PWR_3P3` eklenebilir), pasif tür ve refdes önek listesi, konnektör ve test noktası önekleri. Varsayılan önekler: pasif `R, C, L, IND, FB, D, ZD, TP, J`; test noktası `TP, T`; ayrık parça `Q, Y, F, RLY, LED, RN, RA, SW, S, JP, BT, MH, H, FID, FP, RV`; konnektör `J, P, CN, K, KN`. K önekli röleler türü "Relay" yazılırsa röle (ayrık) sayılır. Bu listeleri daha önce değiştirdiyseniz yeni önekler kendiliğinden eklenmez; Ayarlar'dan elle ekleyin.

`Kaydet` düğmesi ayarları dosyaya yazar. `Kaydedilen değerlere dön` düğmesi kaydedilmemiş değişiklikleri geri alır.

> Ayar dosyası: Windows'ta `%APPDATA%\pcb_analyzer\settings.json`, Linux'ta `~/.config/pcb_analyzer/settings.json`. Anahtar yoksa sırasıyla `PCB_ANALYZER_API_KEY_MODEL1` gibi ortam değişkenlerine, sonra yalnızca oturum belleğine bakılır.

---

## 3. Girdi (2. ekran)

![Girdi](screenshots/2_girdi.png)

1. **Netlist** kutusunda kaynağı seçin:
   - **Kaynak dosyalardan üret** (varsayılan): kartın kaynak dosyalarını **Dosya seç…** ile (ör. ODB++ `kart.tgz` ve BOM `kart_bom_filled.xlsx`; birden çok dosya seçilebilir) ya da **Klasör seç…** ile (ODB++ klasörü ya da kart dosyalarının olduğu klasör) seçin. ODB++, BOM (csv/xlsx), KiCad, Altium (PcbDoc/SchDoc), Mentor, EDIF, PADS ve düz netlist dosyaları okunur. Netlist bu bilgisayarda üretilir, çıktı klasörüne `netlist_<kart>.json` olarak yazılır ve yüklenir; üretici uyarıları "Dönüştürücü uyarıları" sekmesinde görünür. Bu yüzden çıktı klasörü seçilmiş olmalıdır. BOM'da değer sütunu yoksa direnç, kondansatör ve bobinlerin değeri önce yerel parça veritabanından, kalanlar için "Eksik türler için yapay zekâya sor" yanındaki seçili modelden alınır. ODB++ seçip BOM seçmezseniz program BOM dosyasını sorar; parça numarası, üretici ve pin adları BOM olmadan gelmez. BOM okunamazsa netlist üretilmez ve nedeni durum satırında yazar. Modelden gelen değerler analizde belirsizlik olarak listelenir.
   - **Hazır netlist.json seç**: daha önce üretilmiş bir netlist dosyasını seçersiniz (eski yol).

   Datasheet klasörünü ve çıktı klasörünü `Seç…` ile seçin. Çıktı klasörü boş bırakılırsa `~/pcb_analyzer_cikti/<kart adı>` kullanılır. Seçilen klasöre yazılıp yazılamadığı hemen denenir; yazılamıyorsa (ör. Windows 'Denetimli klasör erişimi' Masaüstü/Belgeler'i koruyorsa) durum satırında nedeni yazar ve analiz başlamaz. Çözüm: Windows Güvenliği → Virüs ve tehdit koruması → Fidye yazılımı koruması → 'Denetimli klasör erişimi aracılığıyla bir uygulamaya izin ver' bölümünden programı ekleyin ya da başka bir klasör seçin.
2. **Netlist üret, yükle ve kontrol et** (hazır netlist'te **Yükle ve kontrol et**) düğmesine basın. Yükleme arka planda yapılır. Özet kutusunda şunlar görünür:
   - bileşen sayısı, DNP sayısı, net sayısı
   - eşleşen ve eşleşmeyen datasheet sayısı
   - netlist iç tutarsızlıkları
3. Sekmeler:
   - **Tüm parçalar:** refdes, tür ve türün kaynağı (`netlist` / `datasheet` / `model`), sınıf (entegre/pasif/konnektör/test noktası), datasheet durumu. **Sınıf ve Tür hücrelerine çift tıklayıp değiştirebilirsiniz:** sınıf listeden (Entegre, Pasif, Ayrık parça, Konnektör, Test noktası ya da "Otomatik (kurallara göre)"), tür listeden seçilir veya yazılır ("direnç", "konnektör"…). Değişen hücreler renkli görünür; "Değişiklikleri uygula" ile uygulanır, "Değişiklikleri at" vazgeçer. Elle seçilen sınıf "(elle)" diye gösterilir ve tür/önek kurallarının önündedir; "Otomatik" seçilirse kurallara döner. Üstteki arama kutusuyla parça bulabilirsiniz. Uygulayınca raylar ve bloklar yeniden hesaplanır. Netlist'teki tür birleşik bir adsa ("Zener Diode", "Schottky Diode", "NTC Thermistor") sınıf türdeki sözcüklerden bulunur: diyot/zener/kondansatör/direnç sözcüğü → pasif; LED, transistör, termistör, potansiyometre, buzzer → ayrık parça; adında driver, regulator, amplifier, analog, sensor gibi bir entegre sözcüğü varsa ("LED Driver", "Analog-Switch") entegre.
   - **Datasheet eşleşmeleri:** hangi parça hangi dosyayla, hangi kuralla (birebir / kök / önek / dosya adından) eşleşti. Eşleşme önce dosyanın içindeki MPN alanına bakar; dosya adında üretici öneki olması (`ANALOG_DEVICES_LTC2852MPDD_TRPBF.json`) sorun değildir. MPN alanı boşsa dosya adının sonu denenir ve satır "dosya adından (kontrol edin)" olarak işaretlenir.
   - **Datasheet'siz entegreler ve türü eksik parçalar:** datasheet'i bulunmayan entegreler (yalnız tür, değer ve bağlantılarıyla analiz edilirler) ve türü olmayan parçalar. Türleri bu tabloda düzeltilir (aşağıya bakın).
   - **Tutarsızlıklar:** `components[].pins` ile `nets[].connections` arasındaki farklar ve `board.stats` sayım farkları.
     **part_number'ı olmayan parçalar dizili değil sayılır:** netlist'te `part_number` alanı olmayan parça BOM'da yoktur, bu yüzden `populated: true` yazsa da dizilmemiş (DNP) kabul edilir. Test noktaları (TP…) bunun dışındadır. Hangi parçaların bu kuralla DNP sayıldığı burada tek satırda listelenir. İstemezseniz Ayarlar → Eşikler → "part_number'ı olmayan parça dizili değil sayılsın" kutusunu kaldırıp netlist'i yeniden yükleyin. Dizili olmayan parçalar "Datasheet'siz entegreler ve türü eksik parçalar" tablosunda görünmez ve yapay zekâya sorulmaz.
     Datasheet sorunları da burada listelenir. **"Pin alanları tanınmadı"** veya **"Hiçbir pinde görev/elektriksel/bağlantı bilgisi yok"** satırı görürseniz datasheet'teki pin alanlarının adı programın tanıdığı adlardan farklıdır; satırda alan adları yazar (içerik değil). Bu adları bize bildirin, okuyucuya eklenir. Alt çizgili adlar (`4_PINLER_VE_PIN_FONKSIYONLARI`, `pin_numarasi`, `gorevi`…) ve pin listesinin bir nesne içinde (`"pinler": [...]`) olması desteklenir; datasheet'in 1–4. bölümleri (temel bilgiler, ne işe yarar, teknik özellikler, pinler) her zaman modele verilir; ek bölümlerden yalnız **test mühendisliği notları** ve **mutlak maksimum değerler** analize gider. Doğrulama kontrol listesi, belirsizlikler gibi diğer ek bölümler analize gitmez ama çıktıda `datasheet_notes` alanında saklanır ve **soru-cevap** ekranında kullanılır. Hangi ek bölümlerin analize gideceğini Ayarlar → desenler → "Analize giden ek datasheet bölümleri" listesinden değiştirebilirsiniz (bölüm adında geçen sözcük; değişiklik netlist yeniden yüklenince uygulanır). Tanınan adlar: Pin numarası/Pin No/Pin, Pin adı/Name/Sinyal adı, Görevi/Fonksiyon/Function/Açıklama, Elektriksel karakteristik, Bağlantı şekli/Bağlantı/Önerilen bağlantı, Önemli diğer ayrıntılar/Detay/Not.
   - **Dönüştürücü uyarıları:** netlist'teki `warnings` metinleri.

**Türleri tamamlama:** Türü olmayan veya `unknown` olan parçaların datasheet'i varsa tür datasheet'teki "Tip" alanından kendiliğinden gelir. Kalanlar için:
1. **Eksik türler için yapay zekâya sor:** seçilen modele parçaların **açıklaması (esas alınır)**, parça numarası ve üreticisi gider; bağlantı bilgisi gitmez. Model sabit bir listeden tür önerir, gerekçesini açıklamadan alıntılar; emin değilse öneri vermez.
2. Öneriler **hemen uygulanmaz**: tablodaki "Yapay zekâ önerisi" sütununda görünür ve "Tür" kutusuna yazılır. Satırları tek tek **Uygula** kutusundan işaretleyin ya da **Tümünü seç** ile hepsini işaretleyip beğenmediklerinizin işaretini kaldırın (**Seçimi kaldır** tüm işaretleri temizler, **Önerileri işaretle** yalnız öneri gelen satırları işaretler). Datasheet'i olan parçalar bu tabloda yoktur, işaretlemeniz gerekmez: türleri datasheet'ten kendiliğinden gelir. Model türü sabit bir listeye bağlı kalmadan yazar (LED, Buzzer, TVS Diode…) ve parçanın sınıfını (entegre/pasif/ayrık/konnektör/mekanik) köşeli parantezde belirtir; sınıflandırma buna göre yapılır. Modelin yazdığı ad listedeki bir türe açıkça karşılık geliyorsa ("Ceramic Capacitor" → Capacitor) listedeki ad önerilir, modelin yazdığı ok işaretiyle yanında görünür (`Capacitor ← Ceramic Capacitor`).
   **Açıklama kuralı:** açıklamasında CAP, RES, IND, FERRITE, DIODE, LED, XTAL, FUSE, CONN/HEADER gibi bir sözcük olan parçanın türünü program kendisi önerir (gerekçe: "açıklamada 'CAP' geçiyor, refdes öneki C (kod kuralı)"). Refdes öneki de aynı türü gösteriyorsa (C + CAP) parça yapay zekâya hiç sorulmaz; göstermiyorsa kural yalnız yapay zekânın emin olmadığı parçada kullanılır. Açıklamada DRIVER, CONTROLLER, IC gibi entegre sözcükleri varsa kural uygulanmaz ("LED DRIVER" bir entegredir). Uygulanan türün kaynağı JSON'da "description" olarak yazılır. **Netlist türü yanlışsa:** netlist'te türü dolu olan parça normalde "türü eksik" sayılmaz ve yapay zekâya sorulmaz. Ama açıklama ile refdes öneki aynı türü gösteriyor ve netlist türü farklıysa (ör. C22: açıklama "CAP,330PF…", netlist türü "Logic"), parça yüklemede tabloya "Capacitor" önerisiyle gelir ve Tutarsızlıklar sekmesinde "tür çelişkisi" olarak yazılır. Satırı işaretleyip "Seçilenleri uygula" deyin; netlist'teki eski tür "raw_type" olarak saklanır.
3. **Elle yazmak:** "Tür (seç veya yaz)" kutusundan listeden seçin ya da yazın: `direnç`, `kondansatör`/`kapasitör`, `bobin`, `ferrit`, `diyot`, `transistör`, `kristal`, `konnektör`, `opamp`, `regülatör`, `bellek`… Diyotlar için ayrı türler var: `Zener-Diode`, `Schottky-Diode`, `TVS-Diode` (`zener`, `zener diyot`, `schottky`, `tvs` yazmak da olur); genel diyot `Diode`. Türkçe adlar listedeki karşılığına çevrilir (`direnç` → Resistor); listede olmayan bir ad yazılırsa olduğu gibi kullanılır. Kutuya yazınca satır kendiliğinden işaretlenir. Netlist'te türü olan bir entegrenin türü de buradan değiştirilebilir.
4. **Seçilenleri uygula:** işaretli satırların türü yazılır ve parça yeniden sınıflandırılır (ör. direnç yazılan parça entegre listesinden çıkar). Türün kaynağı öneri aynen kabul edildiyse "yapay zekâ", değiştirildi veya elle yazıldıysa "kullanıcı" olarak JSON'a yazılır.

Türü olmayan parça belirsizlikler listesine yazılır. Tür değişince entegre sayımı da değiştiği için bu işlemi ray onayından **önce** yapın (sonra yapılırsa ray ve blok adımları yeniden hesaplanır). Elle girilen türler yalnız bu oturumda geçerlidir; netlist yeniden yüklenirse yeniden girilmeleri gerekir.

---

## 4. Ray onayı (3. ekran)

> **Net adını kopyalamak:** satırı (ya da birkaç satırı) seçip **Ctrl+C**'ye basın veya satıra sağ tıklayıp **Net adını kopyala** deyin. Birden çok satır seçiliyse her net adı ayrı satıra kopyalanır; "(olası)" eki kopyalanmaz.

![Ray onayı](screenshots/3_ray_onayi.png)

Hiçbir model çağrılmadan önce besleme ve ground net'leri onaylanır. Liste kodla çıkarılır:

| Satır nereden gelir | Varsayılan |
|---|---|
| Adı desenle eşleşen net (`VCC`, `+5V`, `GND`, `-12V`…) | işaretli |
| Netlist sınıfı `power` / `ground` olan net | işaretli (gerilim boş, siz girersiniz) |
| Desene uymayan ama 3'ten fazla entegreye giden net | işaretsiz |
| Yalnız bir entegrenin besleme/ground pinine bağlı net | **Elenenler** bölümünde, işaretsiz |

Sütunlar: onay kutusu, net adı, entegre sayısı, bağlı IC pinleri, tür, gerilim, bloklarda bağlantı, tespit kaynağı, uyarı.
- **Bloklarda bağlantı (yerel / ortak):** blok ayırmada bu rayın parçaları birbirine bağlayıp bağlamadığını belirler.
  - **Ortak** (işaretsiz): GND, birçok parçayı besleyen dağıtım rayları ve konnektörle kart dışından gelen besleme. Bloklar bu raylardan ayrılır; yoksa tüm kart tek blok olurdu.
  - **Yerel** (işaretli): kartta bir regülatörün, ferritin veya yük anahtarının (MOSFET) ürettiği ve en fazla 3 parçayı besleyen ray. Rayı üreten devre ile beslediği parçalar aynı blokta kalır. Örnek: işlemci GPIO'su → MOSFET → LDO'nun EN pini → LDO'nun ürettiği `3V3_SENS` → sıcaklık sensörü tek blok olur.
  - Kod öneriyi gerekçesiyle yazar (fareyi hücrenin üzerine getirin: "kaynak U3 (regülatör çıkışı); besler: U4" ya da "konnektöre gidiyor: kart dışı besleme"). Kutuyu değiştirerek kararı siz verirsiniz; değişiklik loga yazılır.
  - Sınır Ayarlar → Eşikler → **Yerel ray: en fazla beslenen parça** (varsayılan 3; "Kapalı" seçilirse tüm raylar ortak sayılır).
- **Tür** ve **gerilim** hücreleri düzenlenebilir. Ground satırında analog / dijital / şasi seçilebilir.
- ⚠ simgesi, adla pin bilgisinin çeliştiğini gösterir. Örnek: adı `-5V` olan bir net, bir entegrenin `V+` pinine bağlıysa. Böyle satırları mutlaka kontrol edin.
- Ferritten sonraki adsız yerel besleme (ör. `N$77`) gibi, adı desene uymayan ama bağlı bütün entegre pinleri (datasheet'e göre) aynı türde besleme/ground pini olan net'ler de işaretli gelir. Tespit kaynağında "tüm IC pinleri besleme" yazar.
- **Listede olmayan net ekle…** ile elle ray eklenir. **Yeniden tespit et** düğmesi listeyi baştan kurar.
- **Yapay zekâya sor** (isteğe bağlı): Ad deseni ve net sınıfının kaçırdığı besleme/ground net'lerini seçili modele sorar. `$11N6624`, `N$12` gibi otomatik adlı net'ler sorulmaz; bunlardan biri gerçekten beslemeyse elle ekleyin.
  - Modele yalnız henüz işaretli olmayan net'ler gider. Her net için ad, net sınıfı, bağlı entegre pinleri (datasheet pin adlarıyla) ve pasif sayıları gönderilir.
  - Önerilen yeni net'ler listeye **işaretsiz** eklenir. Tespit kaynağında "yapay zekâ" yazar. "Uyarı / model notu" sütununda modelin türü, güveni ve gerekçesi görünür.
  - Listede zaten olan bir net için model başka bir tür söylerse satıra uyarı eklenir. Sizin seçtiğiniz tür ve işaret değişmez.
  - Önerileri kontrol edip uygun gördüklerinizi işaretleyin. İşaretlediğiniz öneriler skor loguna "işaretlendi" olarak yazılır.
- **Rayları onayla** düğmesi `verified_rails` listesini kaydeder. Bu liste tüm modellere "kullanıcının doğruladığı gerçek" olarak verilir. Yaptığınız değişiklikler skor loguna yazılır.

---

## 5. Blok önizleme (4. ekran)

![Blok önizleme](screenshots/4_blok_onizleme.png)

Bloklar kodla ayrılır. Modeller blok sınırlarını belirlemez. Bu ekranda şunlar görünür:
- **Bloklar:** her bloğun parçaları, kullandığı raylar, arayüz net'leri (giriş / çıkış / kontrol / yönü belirsiz) ve tahmini token sayısı.
- **Ayırma notları:** bölünen veya birleştirilen kümeler, bütçeyi aşan bloklar.
- **Uyumsuzluklar:** datasheet ile netlist arasında kodun bulduğu farklar (ör. SPST/SPDT, ters polarite, "NC" pinde sinyal, beslemesiz entegre). Kararı modeller verir. Her uyumsuzluk tek satırdır; uzun açıklamalar "…" ile kısalır. Bir satıra tıklayınca bütün açıklama (datasheet ne diyor, netlist'te ne var, pinler) tablonun altındaki kutuda görünür.

![Uyumsuzluklar](screenshots/4_uyumsuzluklar.png)

**FPGA / işlemci gibi merkez entegreler:** Çok sayıda sinyal net'i olan ve birçok entegreye bağlanan entegre "merkez" sayılır (varsayılan: en az 24 sinyal net'i ve en az 3 bağlı entegre). Merkez entegre her şeye bağlı olduğu için kümelemede raylar gibi dışarıda tutulur:
- Çevre birimleri kendi devreleriyle ayrı bloklara ayrılır: ADC ve önündeki analog kat, SDRAM, Ethernet PHY ve trafosu, RS-232 ve konnektörü gibi.
- Yalnız merkeze hizmet eden parçalar merkezin bloğuna girer: LED'ler, seri dirençler, GPIO konnektörü, osilatör, konfigürasyon belleği (merkezle en fazla 8 net paylaşan küçük entegreler).
- Merkezle çevre birimleri arasındaki net'ler blok arayüzü olur. Ayırma notlarında hangi entegrenin merkez sayıldığı yazar.
- 64'ten fazla pinli datasheet'lerden (FPGA, işlemci) modele yalnız kartta bağlı pinler gönderilir.

Blok bütçesi, seçili modellerin **en küçük** bağlam penceresine göre hesaplanır: pencere × girdi oranı − 3.000. Ayarları değiştirdiyseniz **Yeniden hesapla** düğmesine basın.

İlk gerçek kartta blok sınırlarını bir mühendis gözüyle kontrol etmeniz önerilir. Uymayanlar için blok sınırlarını (entegre sayısı, en küçük blok, merkez entegre eşikleri) Ayarlar'dan değiştirebilirsiniz.

**Yeni blok türleri:**
- **Besleme gösterge LED'leri ve küçük devreler:** hiçbir entegreye veya konnektöre bağlı olmayan, yalnız raylara giden küçük devreler (ör. 3V3 → direnç → LED → GND gösterge LED'i). Bunlar tek tek blok olmaz, hepsi bu tek blokta toplanır. Bir entegre pininden sürülen LED o entegrenin bloğundadır.
- **Konnektörler arası hatlar:** entegreye gitmeyen, bir konnektörden başka konnektöre giden hatlar (doğrudan veya seri direnç, ESD diyotu, filtre üzerinden). Bu pasifler ve yalnız bu hatları taşıyan konnektörler bu bloktadır. Hatlar dokundukları konnektörlere göre ayrı bloklara ayrılır ("J1 ↔ J2 hatları", "J3 ↔ J4 ↔ J5 hatları"); bir grup çok büyükse hat hat bölünür, bir hattın direnci ile kondansatörü ayrı bloklara düşmez.
- **Merkez ↔ konnektör hatları:** FPGA/işlemci gibi merkez entegreden bir konnektöre giden hatlar (konnektör + aradaki seri/ESD pasifleri), konnektör başına ayrı blok ("U1 ↔ J5 hatları").
- **Bloklar bütçe yüzünden bölünmez, çağrılar bölünür:** blok sınırını devre belirler (birbirine bağlı anahtar ve op-amp'ler, konnektörden konnektöre hatlar, güç çeviricileri, haberleşme arayüzleri bir arada kalır). Bir blok modelin tek cevabına veya girdisine sığmıyorsa "Tahmini token" sütununda **(N çağrı)** yazar: blok önce parça gruplarıyla (her grup kendi tam datasheet'leriyle), sonra pasiflerle, en son blok özeti için sorulur. Her çağrıda bloğun tüm bağlantısı vardır, bu yüzden bağlam kopmaz; yalnız süre ve çağrı sayısı artar. Blok yalnız bağlantı özeti tek başına bütçeyi aşacak kadar büyükse (çok büyük kartlar) entegre merkezlerinden bölünür. Model cevapları tahminden uzun çıkarsa Ayarlar → Eşikler'deki **Çıktı tahmin katsayısı** büyür; bu blokları küçültmez, çağrı sayısını artırır.
- **Entegre sayısı sınırı yoktur** (Ayarlar → Eşikler'de "Sınırsız"); bloklar yalnız modelin token bütçesine sığmazsa bölünür. Eski ayardaki 6 değeri kendiliğinden sınırsıza çevrilir.

**Yerel raylar:** ray onayında "yerel" işaretli raylar blok ayırmada bağlantı sayılır; regülatör/filtre ile beslediği parçalar aynı bloğa girer. Ayırma notlarında hangi rayın neden yerel sayıldığı yazar. Yerel ray bağlantısı bloğu bütçenin üstüne çıkarırsa o ray ortak sayılır ve notta belirtilir. Yalnız işlemciyi/FPGA'yı besleyen yerel raylar (VDDA, PLL beslemesi) regülatörü işlemcinin bloğuna yapıştırmasın diye kesilir; üzerlerindeki ferrit ve kondansatörler işlemcinin bloğuna girer.

**Bağlam kopmasın diye:** Her bloğun model girdisinde, arayüz net'lerinin blok dışında ulaştığı entegre/konnektör pinleri datasheet pin adlarıyla (`interface_pins`, ör. `U1.A5 (IO_L1P)`) ve konnektörden konnektöre hatlar (`connector_links`) da bulunur. Arayüz net'i blok dışındaki bir seri direnç, bobin, ferrit ya da 0 Ω üzerinden devam ediyorsa karşı uç da yazılır (`interface_paths`, ör. `→ R12 (33R) → ADC_SCLK: U10.1 (SCLK)`); direnç yolu bitirir (seri ya da çekme direnci olabilir), kondansatörden geçilmez. Model bloğu analiz ederken sinyalin nereden gelip nereye gittiğini bilir. Bu bilgi 2026-11-16 sürümünde eklendi; o sürümle ilk analizde tüm bloklar yeniden üretilir (eski kayıtlar kullanılmaz).

**Blokları düzenle** paneli:
- **Yapay zekâyla kontrol et:** seçilen modele blok özeti gider (entegreler, parça numaraları, açıklamalar, arayüz net'leri; ham netlist gitmez). Model **kopan bağlam** (ör. algılayıcı → yükselteç → ADC zinciri, regülatör ve FB/EN parçaları, bus ve pull-up'ları iki bloğa bölünmüş) ve birleştirme / parça taşıma / anlamlı ad önerileri verir. Kopan bağlamlar ⚠ ile gösterilir; geçersiz öneriler (kartta olmayan parça, olmayan blok) ✗ ile işaretlenir ve seçilemez. **"Model cevap metni yazmadı" hatası:** düşünen (reasoning) modeller cevabı yazmadan önce ayrı bir düşünme bölümünde çalışır; düşünme çıktı sınırını doldurursa cevap boş kalır. Hata metninde bitiş nedeni, çıktı token'ı ve düşünme uzunluğu yazar. Ayarlar'da o modelin **Maks. çıktı token** değerini artırın (sunucu izin veriyorsa 16.000–32.000). Sunucu cevabı düşünme bölümüne yazıyorsa uygulama oradan alır; tanınmayan cevapta modele bir düzeltme turu verilir.
- Önerileri işaretleyip **Seçili önerileri uygula** deyin. Hiçbir öneri kendiliğinden uygulanmaz.
- **Elle düzenleme:** ağaçta bir parça seçip **Hedef blok**'a **taşıyın** ya da **yeni bloğa taşıyın** (ad kutusundaki adla); bir blok seçip hedef blokla **birleştirin**; seçili bloğa **ad verin**.
- Her düzenlemede kod denetler: her parça yine tam bir blokta olmalı ve bloğun bağlantı özeti token bütçesini aşmamalı; aşan düzenleme gerekçesiyle reddedilir. Cevabın uzun olması birleştirmeyi engellemez (blok birden çok çağrıda üretilir).
- **Blokları kaydet (.md)…** seçtiğiniz klasörün içinde `<kart>_bloklar` klasörü açar ve **her bloğu ayrı bir Markdown dosyasına** yazar (`B01_<blok adı>.md`, `B02_….md`…); `00_ozet.md` dosyası blok tablosunu (her bloğun dosyasına bağlantılı), onaylanan düzenlemeleri ve ayırma notlarını içerir. Blok dosyasında: bloğun parçaları (sınıf, tür, değer, MPN, açıklama, datasheet var mı), raylar, arayüz net'leri (yön, diğer bloklar, blok dışındaki pinler), seri parçalar üzerinden karşı uçlar, konnektörden konnektöre hatlar ve uyumsuzluklar. Aynı klasöre yeniden kaydedince eski blok dosyaları silinir (kendi dosyalarınıza dokunulmaz). Analiz çalıştırıldığında aynı dosyalar çıktı klasöründe `bloklar/` altına da yazılır.
- Düzenlemeler parça adına bağlı tutulur; **Yeniden hesapla** veya ayar değişikliğinden sonra da uygulanır. **Düzenlemeleri geri al** kodun çıkardığı bloklara döner. Analizde üç model de aynı (düzenlenmiş) blokları görür.

---

## 6. Çalıştırma (5. ekran)

![Çalıştırma](screenshots/5_calistirma.png)

1. Çalışacak modelleri seçin (1, 2 veya 3). Seçilmeyen model hiçbir aşamada çağrılmaz. **Tek model** seçilirse yalnız analiz yapılır: çapraz skorlama ve birleştirme olmaz (karşılaştırılacak ikinci model yok). Sonuç `modelN.json`, test planı ve `bloklar/` klasörüdür; sonuç ve soru-cevap ekranları bu sonucu kullanır. Güvenilirlik için 2-3 model önerilir.
2. **Başlat / devam et** düğmesine basın. Aşamalar sırasıyla şöyledir:
   - **Üretim:** Her model her bloğu ayrı analiz eder. Modeller paralel çalışır, bir modelin içinde bloklar sırayla gider. Şemaya uymayan cevap için en fazla 3 düzeltme turu, kesilen cevap için en fazla 2 devam turu yapılır. Model cevabındaki küçük JSON bozuklukları (dizgi içinde ham satır sonu, yorum, sondaki virgül, yarım kalmış son satır) kendiliğinden onarılır. Turlar bittiğinde cevap hâlâ kod kontrolünü geçmiyorsa blok düşürülmez: geçersiz kısımlar (blokta olmayan parça, kartta olmayan pin/net, bozuk sınır kaydı) atılır, kalan kabul edilir ve atılanlar `uncertainties` listesine "repaired_block" olarak yazılır. Bir blok yine de alınamazsa sırayla daha küçük cevaplar isteyen planlar denenir: önce yarım çıktı bütçesi (pasifler ayrı gruplarda), sonra **parça parça** (her entegre ayrı çağrıda). Model bütün blokları bitirince hâlâ başarısız olan bloklar beklemeli turlarla kendiliğinden yeniden denenir (varsayılan 2 tur: 20 sn ve 60 sn sonra; Ayarlar → Eşikler). Yetki (401/403) veya adres (404) hatasında bu denemeler yapılmaz, çünkü sorun ayardadır.
   - **Çapraz skorlama:** Her hakem diğer modellerin bloklarını model adını görmeden ("Aday A / Aday B") puanlar. Buna kodla hesaplanan doğrulama skoru eklenir.
   - **Birleştirme ve kart özeti:** Her bloğun en iyi versiyonu alınır, tutarlılık kontrol edilir ve özet yazılır.
3. Ekranda model başına ilerleme çubukları, tahmini ve gerçek token kullanımı ile olay logu görünür. **İptal** düğmesi çalışmayı güvenli biçimde durdurur.
4. **Bitenlerle bitir:** Bir model tüm bloklarını bitirdiğinde etkinleşir; bitmeyen modeller (süren çağrıları bitince) durdurulur.
   - En az 2 model bitmişse skorlama, birleştirme, kart özeti ve test planı bu modellerle yapılır.
   - Yalnız 1 model bitmişse çapraz skorlama yapılamaz; o modelin JSON'u (`KARTNO_<model adı>_analiz.json`) ve test planı yazılır, soru-cevap ekranı bu dosyayı kullanır.
   - Durdurulan modellerin bitirdiği bloklar kayıtlıdır; **Başlat / devam et** ile kaldığı yerden sürdürülebilir.
5. **Zamanlı başlat:** Düğmelerin altındaki satırdan bir süre ya da saat seçip **Zamanla**'ya basın:
   - **süre sonra:** 03:00 yazılırsa 3 saat sonra başlar (varsayılan 00:00; süreyi siz girin, 00:00 bırakılırsa hemen başlar).
   - **saatinde:** 22:30 yazılırsa saat 22:30'da başlar (saat geçmişse ertesi gün).
   Zaman gelince **Başlat / devam et** kendiliğinden çalışır; kalan süre satırın altında görünür. **Zamanlamayı kaldır** iptal eder, elle başlatmak zamanlamayı kaldırır. Uygulama açık ve bilgisayar uyanık kalmalıdır (uyku modunda başlamaz; uyanınca zamanı geçmişse hemen başlar). Zamanlama bekliyorken uygulamayı kapatırsanız onay sorulur. Seçimler (modeller, raylar, bloklar) zaman geldiğindeki hâliyle kullanılır.
6. **Analiz bitince tasarım kontrolü:** **Analiz bitince tasarım kontrolünü de başlat** kutusunu işaretlerseniz analiz biter bitmez tasarım kontrolü kendiliğinden başlar; Tasarım kontrolü ekranındaki **Kontrolü başlat** ile aynıdır (Excel'deki işaretli bütün sorular). Model, datasheet klasörü, datasheet/şematik PDF'leri ve BRS dosyası Tasarım kontrolü ekranında seçili olanlardır; bunları analizden önce orada seçin. Kontrol bitince dosyalar ve PDF raporu çıktı klasörüne yazılır. Başlatılamazsa (soru listesi yok, model yok…) nedeni günlükte yazar. Zamanlı başlatmayla birlikte kullanırsanız ikisi tek seferde biter. Seçim saklanır.

**Kaldığı yerden devam:** Her cevap çıktı klasöründeki `.pcb_run/` altına hemen kaydedilir. Uygulama kapanırsa ya da iptal edilirse **Başlat / devam et** düğmesi yalnız eksik ve başarısız blokları çalıştırır. Kayıtlar **blok blok** doğrulanır: bir bloğun modele giden girdisi (parçaları ve türleri, onaylı raylar, datasheet'ler, uyumsuzluklar, arayüz, model adresi/adı) aynıysa kayıttan alınır, değiştiyse yalnız o blok yeniden çalışır ve logda nedeni yazar (ör. "B03: girdisi değişti (bloğun parçaları veya türleri), yeniden üretilecek"). Bir parçanın türünü değiştirmek yalnız o parçanın bloğunu etkiler; bir rayın gerilimi tüm bloklara gittiği için hepsini yeniler. Model sayısını 3'ten 2'ye indirmek kalan modellerin kayıtlarını bozmaz. Netlist dosyası değişirse kayıtlar kullanılmaz. **Baştan başlat** düğmesi onay aldıktan sonra bu girdiye ait kayıtlı ilerlemeyi silip her şeyi yeniden çalıştırır.

---

## 7. Sonuç (6. ekran)

![Sonuç](screenshots/6_sonuc.png)

- **Skor tablosu:** blok × model nihai skorları (hakem ortalaması ve kod skoru), blok kazananı.
- **Kazanan** satırında şunlar görünür:
  - tüm JSON düzeyinde en yüksek ortalamayı alan model
  - birleştirilmiş JSON'un skoru ve tek model kazananıyla farkı
  - hangisine güveneceğinize siz karar verirsiniz
- **Tartışmalı bloklar:** iki hakemin aynı adaya verdiği puanlar arasındaki fark eşiği aşan bloklar. Bunları elle kontrol edin.
- **Skor logu:** `KARTNO_scoring_log.md` dosyası. Kim kimi nasıl puanladı, kanıtlar, modellerin ayrıştığı uyumsuzluk kararları, ray değişiklikleriniz ve karar gerekçesi.
- **Kart özeti:** yönetici özeti, teknik ayrıntı, güç mimarisi, sinyal zinciri, arayüzler, test değerlendirmesi, riskler ve kod doğrulama sonucu.
  - Özeti yazan modeli **Özeti yazan model** listesinden değiştirip **Özeti yeniden yaz** düğmesine basabilirsiniz. Yalnız özet yeniden üretilir.
- **Test planı:** birleştirilmiş JSON'daki `test_knowledge.test_plan` tablosu (aşağıya bakın). Erişimi olmayan satırlar kırmızıdır.

Düğmeler:
- **Çıktı klasörünü aç**
- **Şematik analiz PDF'i**: analiz bitince çıktı klasörüne `KARTNO_schematic_analysis.pdf` kendiliğinden yazılır (kart özeti, besleme rayları, bloklar ve her bloğun entegre/ayrık parça/konnektörleri: rol, beklenen çalışma, önemli özellikler ve önemli pinler; pasifler ve test noktaları yazılmaz). Düğmeyle yeniden yazılır; özet yeniden yazılınca da güncellenir. Başlıklar Ayarlar → Tasarım kontrolü → Rapor dili ayarına göre, model metinleri analiz dosyasındaki gibidir.
- **Dışa aktar…** çıktı dosyalarını başka bir klasöre kopyalar. İsterseniz birleştirilmiş analiz dosyasını `merged_blocks/B01.json …` biçiminde blok başına dosyalara da böler. Her dosyada bloğun parçaları, uyumsuzlukları, test bilgisi ve belirsizlikleri bulunur, `index.json` genel bilgileri taşır. `.pcb_run/` (ham cevaplar) kopyalanmaz.
- **Çalışma kayıtlarını sil** `.pcb_run/` klasörünü siler. Bu klasör modellerin ham cevaplarını içerir. Sonuçları aldıktan sonra silmeniz önerilir. Sildikten sonra aynı kart yeniden çalıştırılırsa her şey baştan yapılır.

### Çıktı dosyaları

| Dosya | İçerik |
|---|---|
| `KARTNO_<model adı>_analiz.json` (ör. `KART123_qwen3-235b_analiz.json`) | Her modelin kendi tam çıktısı (sonradan değiştirilmez). Kart no netlist'teki kart adıdır, model adı Ayarlar'daki API model adı; iki model aynı model adını kullanıyorsa sonuna `-model1` gibi kimlik eklenir |
| `KARTNO_merged_analiz.json` | Blok bazında en iyi versiyonlar + birleştirilmiş kart özeti. Her blokta `source_model`, `block_score`, `disputed`, `low_confidence` alanları bulunur |
| `KARTNO_scoring_log.md` / `.json` | Skorlama ve karar logu (okunur / makine okunur) |
| `bloklar/` | Analizde kullanılan bloklar, blok başına bir Markdown dosyası (`B01_….md`) + `00_ozet.md` |
| `KARTNO_design_control.json` / `.md` / `.xlsx` / `.pdf` | Tasarım kontrolü ekranının sonucu (kontrol çalıştırıldıysa); `.pdf`: yalnız kartın işlevini etkileyen bulgular (sorular ve türe göre gruplu uyumsuzluklar), datasheet ve şematik kesitleriyle |
| `KARTNO_test_plan.xlsx` / `.csv` | **Yalnız Ayarlar → Eşikler'de "Test planı oluştur" açıksa** (varsayılan kapalı). `merged_best.json` içindeki test planının Excel ve CSV hâli (CSV: `;` ayırıcı, ondalık virgül, Excel'de doğrudan açılır) |

**Entegre ayrıntıları** (`components[]` içinde):

| Alan | Kim yazar | İçerik |
|---|---|---|
| `datasheet_specs`, `datasheet_purpose` | kod | Datasheet'in teknik özellikleri ve "Ne işe yarar" bölümü ("Datasheet'te bulunmuyor" alanları atılır) |
| `pins[].datasheet_electrical` / `datasheet_connection` / `datasheet_details` | kod | Datasheet'in o pin için yazdığı elektriksel karakteristik, bağlantı şekli ve ayrıntılar |
| `pins[].board_connection` | kod | Pinin kartta gerçekte neye bağlı olduğu: `ray: +5V_A (5 V)` veya `TIA_INV: C7.2 (10pF), R1.2 (100k), R2.2 (10k)` |
| `circuit_analysis` | kod | Op-amp'lar için kanal kanal yapı ve kazanç: evirici / evirmeyen / tampon / transempedans / geri beslemesiz; kazanç (V/V ve dB), formül (`-R1/R2 = -100k/10k`), geri besleme kondansatörüyle köşe frekansı, hesabı etkileyen notlar (değeri MPN'den gelen, okunamayan veya dizilmeyen parça) |
| `pins[].expected_connection`, `check_status`, `check_note` | model | Datasheet'e göre pin nasıl bağlanmalı; kartta uygun mu (`ok` / `mismatch` / `unclear`) ve neden |
| `operating_limits` | model | Besleme aralığı, giriş gerilim aralığı (ortak mod, lojik eşikler, mutlak maksimum) gibi sınırlar: min/typ/max, birim, ilgili pinler, kartta görülen değer ve sınırlar içinde mi. Datasheet'te olmayan değer `null` kalır |
| `key_specs`, `expected_operation` | model | Kazanç, GBW, slew rate, offset gibi test için önemli özellikler; çalışma beklentisi |
| `operating_limits[].code_board_value`, `code_within_limits` | kod | Sınırın pinlerinde koddan bilinen gerilimler (ray veya çözülmüş DC net) ve sınır içinde mi. Besleme aralıklarında pin başına karşılaştırma yanıltıcı olduğu için `code_within_limits` boş kalır |
| `regulator_analysis` | kod | Regülatör girişi/çıkışı (datasheet pin adlarından), çıkış gerilimi: FB/ADJ bölücüsünden `Vfb · (1 + Rüst/Ralt)` veya datasheet'teki sabit değer; onaylı rayla uyuşuyor mu, sapma yüzdesi |
| `control_pins` | kod | EN/SEL/RESET/IN… pinlerinin varsayılan durumu: `HIGH` / `LOW` / `ara seviye` / `yüzer` / `sürülüyor`; gerilim, çekme direnci, sürücüler, dizilmeyen parçalar, datasheet eşikleri |
| `default_state` | model | Kontrol pinlerinin varsayılan seviyesine göre çalışma modu (ör. analog anahtarın doğruluk tablosuyla hangi yolun açık olduğu) |

**Kodla hesaplanan ölçüm bilgisi** (`test_knowledge` içinde, model kullanılmaz):

| Alan | İçerik |
|---|---|
| `dc_operating_points` | Direnç bölücü ve pull-up/pull-down ile çözülen net gerilimleri (ör. `VREF = 2.5 V`, `R3 10k → +5V_A, R4 10k → GND`), koşullar (ör. "J1.5 konnektörü boşta") ve güven. Net'te bir entegre çıkışı, datasheet'i olmayan entegre, ayrık parça veya değeri okunamayan direnç varsa net **çözülmez**, tahmin yapılmaz |
| `test_points[].expected_voltage` | Test noktasında beklenen DC gerilim (onaylı ray veya çözülmüş net) |
| `power_tree_code` | Kod güç ağacı: giriş konnektörü → regülatör → ferrit/0 Ω ile ayrılan raylar; her rayın kaynağı, giriş rayı, hesaplanan ve onaylı gerilim, uyuşma. Modelin yazdığı `power_tree` ayrıca durur |
| `test_access` | Entegre pini olan her net'e erişim: `direct` (test noktası/konnektör), `via_short` (ferrit/0 Ω üzerinden), `via_resistor` (seri direnç üzerinden; dirençten akım akıyorsa değer farklıdır), `none`. Blok başına kapsam yüzdesi ve kritik (ray, kontrol, çıkış, referans, uyumsuzluk pini) olup erişilemeyen net sayısı |
| `inaccessible_critical_nets` | Modelin yazdıkları (`source: "model"`) ve koddan bulunan erişilemeyen kritik net'ler (`source: "code"`) |
| `test_plan` | Ölçüm sırasıyla test planı (aşağıda) |

**Test planı** (`test_knowledge.test_plan`, Excel/CSV'si de yazılır). Satırlar açılış sırasıdır:
1. **Besleme:** onaylı raylar güç ağacı sırasıyla (girişten çıkışa). Beklenen = onaylı gerilim, varsayılan ±%5. Regülatör hesabı rayı tutmuyorsa notta yazar.
2. **Kontrol pini:** varsayılan seviyesi bilinen EN/SEL/IN pinleri. Datasheet eşiği varsa sınır odur (ör. LOW ≤ 0.8 V).
3. **DC çalışma noktası:** bölücü/pull ile çözülen net'ler, ±%5 (direnç toleransı bilinmediği için).
4. **Model önerisi:** modellerin yazdığı beklenen ölçümler (metin; tek bir gerilim yazılmışsa sayı olarak da).

Her satırda ölçüm noktası (önce test noktası, sonra konnektör pini, sonra ferrit/direnç üzerinden; hiçbiri yoksa "U3.3 pini (prob)"), erişim türü, beklenen değer, min/maks, koşul, kaynak ve ilgili parçalar bulunur.

Kodun hesapladığı kazanç modele de verilir, model bunu kullanır ve şüpheliyse belirtir. Model, datasheet'i olan bir entegre için pin değerlendirmesi yazmazsa düzeltme istenir; pinin parçada olmaması veya min > max gibi hatalar da kodla yakalanır.

Bağlantı verisini (pin-net) her zaman kod yazar. Bilinmeyen alanlar `null` olur ve `uncertainties` listesine girer. `fault_hints` kayıtları her zaman `basis: "inferred"` etiketlidir, yani çıkarımdır.

---

## 8. Tasarım kontrolü (7. ekran)

Tasarım kontrolü bir analiz dosyasıyla çalışır. Analiz bitince kart bilgi JSON'u (`KARTNO_merged_analiz.json`, tek modelde `KARTNO_<model adı>_analiz.json`) bu ekrana kendiliğinden yüklenir; daha önce kaydedilmiş bir analiz **Analiz dosyası aç…** ile açılır, böylece kontrolü istediğiniz zaman sonradan çalıştırabilirsiniz. Netlist seçilmez: bağlantılar, raylar, bloklar ve değerler analiz dosyasından gelir.
- **Datasheet klasörü…** (isteğe bağlı): analiz dosyasında datasheet'i olmayan parçalar için kullanılır. Klasördeki datasheet'ler analiz dosyasındaki parçaların MPN'leriyle eşleştirilir (pasifler hariç), eşleşenler eklenir ve sonuç notunda listelenir. Klasörü analiz dosyasından önce de seçebilirsiniz; analiz açılınca eşleştirilir. Girdi ekranındaki kartı değiştirmez.
- Kart, Ayarlar'da Excel'den yüklenen soru listesine göre kontrol edilir. Analiz dosyası açılmadan **Kontrolü başlat** etkin olmaz.

Bütün soruları seçilen model cevaplar; kod hiçbir soruyu değerlendirmez, yalnız modele gidecek veriyi hazırlar. Sorular **Ayarlar → Tasarım kontrolü**'nde yüklenen Excel listesinden gelir; liste yüklenmeden kontrol başlatılamaz (düğmenin ipucunda nedeni yazar).

1. **Model** kutusundan modeli seçin (varsayılan özet yazarı). Kullanılabilir model yoksa kontrol başlatılamaz.
2. **Kontrolü başlat**: her blok için parçalar, pin-net bağlantıları (her pinin net'indeki diğer parçalar, bağlantısız pinler) ve datasheet'ler (Girdi ekranında aynı kartın netlist'i yüklüyse netlist'te hiç bulunmayan datasheet pinleri "netlist'te yok" diye) modele gider; kart geneli için ayrıca refdes/net adları, raylar, konnektörler ve test noktaları gider. Model her soruyu her kapsamda cevaplar ("uygulanmaz" diyebilir) ve her soru için ayrıntılı gerekçe yazar (kontrol ettiği parça/pin/değerler, datasheet'in istediği, kartta olan, risk ve öneri). Cevap sığsın diye bir çağrıda en fazla 10 soru sorulur; çağrı sayısı yaklaşık blok sayısı × soru grubu kadardır. Düşünen bir model çıktı sınırını düşünmeye harcayıp cevap yazamazsa o grubun soruları kendiliğinden ikiye bölünüp yeniden sorulur (notlarda yazar). Dizili olmayan parçalar modele "[DNP, dizili değil]" diye ayrıca gösterilir; model bunları hesaba katmaz (ör. 10 paralel kondansatörden 2'si dizili değilse toplam 8 tanesiyle hesaplanır), gerekçede belirtir ve dizili olmamaları soruna yol açıyorsa bulgu yazar. Her entegre/ayrık/konnektör pininin kart genelindeki yolu da gider: seri direnç, bobin, ferrit, 0 Ω ve jumper üzerinden, blok sınırını ve dizili olmayan parçaları geçerek karşı uçtaki parça ve bloğu yazılır (ör. "→ R2002 (0Ω) [DNP, dizili değil] → OSC_OUT: Y1.3 (OUT) [B07]"); böylece model sinyalin kaynağını başka blokta da görür. Değer alanı boş pasiflerin değeri açıklamadan okunur ("RES,10K,1%" → 10kΩ) ve modele açıkça yazılır. **İkinci aşama (kart geneli):** bloklar bitince "uygun değil", "kısmen" ya da "değerlendirilemedi" çıkan sorular ve "başka blokta olabilir / bu blok verisiyle belirlenemez" diye cevaplanan sorular kartın tamamıyla bir kez daha sorulur. Modele bütün parçalar, bütün net'ler (eksiksiz), her datasheet'li parçanın kısa kimliği, sorunun blok cevapları ve bu cevaplarda adı geçen parçaların tam datasheet'leri gider; model gerekirse başka bir parçanın datasheet'ini isteyebilir, program ekleyip yeniden sorar. Datasheet'ler kırpılmaz: sığmazsa çağrı küçültülür ya da bölünür; yine gönderilemeyen olursa notlarda yazar ve ona dayanan soru "uygun" diye kapanmaz. Sorunun sonucu ikinci aşamanın kararı olur; ayrıntıda blok blok verilen ilk cevaplar "1. aşama — …" diye durur, notlarda değişen sorular yazar (ör. "Q12: Kısmen → Uygun"). Kart çok büyük olup bütçeye sığmazsa ikinci aşama yapılmaz ve notta yazar. **Durdur** süren çağrıdan sonra durur, alınan cevaplar kalır.
   - **Yalnız uyumsuzluk kontrolü**: Excel'deki sorular sorulmaz (soru listesi gerekmez); model her blokta datasheet ile netlist'i karşılaştırıp yalnız uyumsuzlukları listeler (analiz dosyasının uyumsuzlukları da eklenir). Sonuç tabloda "Sorular dışı uyumsuzluklar" olarak görünür; PDF raporunda türe göre gruplu yazılır.
3. Tabloda her soru için kritiklik (Excel'den; yalnız bilgi), sonuç (Uygun / Uygun değil / Kısmen / Değerlendirilemedi), bulgu sayısı ve kısa özet görünür; ayrıntı kutusunda sorunun doğrulama yöntemi de yazar. **Göster** kutusuyla yalnız "Uygun değil" gibi sonuçlar süzülür. Satır seçilince modelin gerekçesi ve bulgular (ilgili parçalar ve blok) alttaki kutuda görünür. Kutunun üstündeki **Kabul et** / **Reddet** düğmelerinin şimdilik bir işlevi yoktur (ileride bulgu geri bildirimi için). PDF raporunda bulgu geri bildirimi için **Ayarlar → Tasarım kontrolü → Geri bildirim adresi**'ne şirket içi sunucunun adresini yazın: her maddenin sonuç etiketinin altına "✓ Doğru" / "✗ Yanlış alarm" bağlantıları gelir (maddenin geneli için; ayrıca her "Bulgu N" satırının altında o bulgu için ayrı bir çift) (fonksiyonu etkileyen bulgularda ve checklist'te). Tıklanınca bu adrese kart adı, rapor zamanı, kullanıcı adı, model, soru/uyumsuzluk kimliği ve metni, sonuç, kısa cevap (en fazla 500 karakter), bulgu düğmesinde bulgunun metni, sorulan soru sayısı, sonuç dağılımı (uygun değil / kısmen / uygun / değerlendirilemedi), bulgu sayıları (toplam bulgu, sorular dışı uyumsuzluk, kartın işlevini etkileyen bulgu ve o maddenin bulgu sayısı) ve karar gönderilir; netlist özeti gönderilmez. Adres boşsa bağlantı çıkmaz.
   **Sorular dışı uyumsuzluklar:** tablonun sonunda (ve "Göster: Sorular dışı uyumsuzluklar" ile ayrıca) önce analiz dosyasının uyumsuzluk kayıtları (D001…: datasheet ne diyor, netlist'te ne var, analizdeki modelin kararı ve gerekçesi; kaynak "Analiz"), sonra modelin her blokta soruların dışında bulduğu datasheet ↔ netlist uyumsuzlukları listelenir (M001, M002…: tür, önem, datasheet ne diyor, kartta ne var, gerekçe; kaynak "Model"). Analiz dosyası olmadan çalıştırıldıysa yalnız modelin buldukları görünür. Soru sayılarına girmez.
4. Sonuç `KARTNO_design_control.json`, `.md` ve `.xlsx` olarak analiz klasörüne kendiliğinden yazılır (analiz dosyası olmadan çalıştırıldıysa **Kaydet…** ile); **Kaydet…** ile başka klasöre de yazılır. Sonuç ekranındaki "Dışa aktar…" bu dosyaları da kopyalar.
5. **PDF raporu** (`KARTNO_design_control.pdf`): **Datasheet PDF klasörü…** ile datasheet PDF'lerinin klasörünü (dosya adları datasheet JSON'larıyla aynı olmalı: `AMPHENOL_CC2D33S.json` → `AMPHENOL_CC2D33S.pdf`; ad tutmazsa MPN'den eşleştirilir), **Şematik PDF…** ile kartın şematiğini (metni aranabilir, Ctrl+F ile refdes bulunabilen PDF) seçin; seçimler hatırlanır. Kontrol bitince rapor diğer dosyaların yanına kendiliğinden yazılır; **PDF raporu oluştur** ile yeniden (ya da analiz dosyası olmadan çalıştırıldıysa klasör seçerek) yazılır, **Kaydet…** onu da kopyalar. Raporda:
   Raporun başındaki kutular: **Kritik · Warning · Tavsiye · Fonksiyonu etkileyen** (İngilizce raporda Critical · Warning · Recommendation · Functional impact). "Uygun değil" ya da "Kısmen" çıkan her soruyu model etiketler: Excel'de **Tavsiye** olan sorular her zaman Tavsiye'dir; **Hata** olanları model bu karttaki bulgulara göre **Kritik** (kartın bir işlevi çalışmaz/bozulur, parça zarar görebilir, üretimden önce düzeltilmeli) ya da **Warning** (kart çalışabilir ama marj, sağlamlık, belge ya da test erişimi zayıf; ya da sorun karşı kart gibi kartta olmayan bir koşula bağlı) diye ayırır. Raporda içindekiler yoktur; iki ana başlık vardır: **Fonksiyonu etkileyen bulgular** (bloklara göre özet ve altında kanıtlı ayrıntılar; özetteki kimliğe tıklayınca maddeye gidilir) ve **Checklist sonuçları**. Checklist sonuçları bölümünde sorulan bütün soruların cevapları vardır: Kritik, Warning, Tavsiye grupları, en altta Uygun ve Değerlendirilemedi; her soruda sonuç, Excel kritikliği, modelin gerekçesi ve bulgular (kanıt kesiti yok; kanıtlı ayrıntısı olan soruda bağlantı var). Fonksiyonu etkileyen bulgular bölümünde kanıtlarıyla yazılmış bir bulgu checklist'te tekrar yazılmaz, yerine "→ Q02.1: …bölümünde kanıtlarıyla yazıldı" bağlantısı görünür; bulgu numaraları iki bölümde de aynıdır. Bu sorularda cevap ve gerekçe de checklist'te tekrar yazılmaz, bağlantıdaki maddede okunur. Raporda "1. aşama / 2. aşama (Stage 1 / Stage 2)" ifadeleri ve 1. aşamanın eski gerekçe ve bulguları yazmaz; kart geneli kontrolden geçen soruda "Kart geneli karar: Uygun değil" (İngilizcede "Whole board decision: Not compliant") ve gerekçesi görünür (eski aşama bilgisi `.md`/`.xlsx`'te ve ekranda kalır). Rapor dili İngilizce ise PDF'te Excel soruları, "Nasıl doğrulanır" metni ve blok adları seçili modelle İngilizceye çevrilerek yazılır (ekran ve `.md`/`.xlsx` Türkçe kalır; model seçilmediyse sorular Türkçe kalır). Etiket `.xlsx`'te "Etiket" sütununda, `.md`'de "Checklist sonuçları" bölümünde de yazar. Eski kontrol sonuçlarında etiket yoktur; Hata sorusu Excel düzeyi Yüksek ise Kritik, değilse Warning sayılır (kontrolü yeniden çalıştırınca model etiketler).

   Fonksiyonu etkileyen bölümlerde **yalnız modelin kartın işlevini etkiler dediği bulgular** kanıtlarıyla yazılır (sorular dışı uyumsuzluklardan işlevi etkilemeyenler PDF'e girmez; hepsi `.md`/`.xlsx` dosyalarında ve ekranda kalır; kaç tanesinin yazılmadığı Notlar'da yazar):
   - "Uygun değil" ya da "Kısmen" çıkıp işlevi etkileyen bulgusu olan sorular, etikete göre (Kritik → Warning → Tavsiye): sonuç, modelin cevabı ve gerekçesi ve yalnız işlevi etkileyen bulgular;
   - işlevi etkileyen sorular dışı uyumsuzluklar **türe göre gruplu**: her tür bir başlık ("Pin sayısı uyumsuzlukları", "Boşta kalan pinler", "NC pininde bağlantı olanlar"…), altında madde madde uyumsuzluklar (önem, datasheet ne diyor, netlist'te ne var, gerekçe); grup içinde önce önemi yüksek olanlar. Her maddenin altında datasheet/şematik kanıtı vardır.
   Uygun çıkmayan her bulgu ve her uyumsuzluk için kanıt: **Netlist** (bulgudaki pinlerin net'i ve net'teki diğer parçalar, parçalar arası bağlantılar), **Datasheet JSON** (bulguyla en ilgili alanlar), **Datasheet PDF** (bulgunun dayandığı yer sarıyla vurgulanmış kesit ve sayfa numarası) ve **Şematik** (parçanın geçtiği yer vurgulanmış kesit ve sayfa numarası; yalnız yanında netlist'te o parçaya bağlı başka bir parça ya da net adı da görünen yerler alınır, şematikte düz yazıyla geçen "U2104" gösterilmez; bulgudaki parçalar aynı yerdeyse birlikte vurgulanır, başka sayfalarda da geçiyorsa yazar). Datasheet PDF'inde yer önce kodla aranır: JSON'daki İngilizce alıntılar ve değerler ("Supply voltage range: 2.7 V to 5.5 V"), bulgudaki pinin adı ve numarası PDF metninde birebir aranır, birden çok sayfada geçerse parçanın adının geçtiği sayfa seçilir. Kod bulamazsa seçili model en ilgili üç sayfanın metninden bir alıntı seçer; alıntı PDF'te kelimesi kelimesine geçmiyorsa ya da sayfa üst/alt bilgisiyse ("Page 3 of 20", ©, web adresi) kullanılmaz (rapor en fazla 60 model çağrısı yapar). Datasheet JSON kanıtına "Datasheet'te bulunmuyor" gibi boş değerler girmez; bağlantı şemasında, öncelikli şekilde bulgunun pini görünmüyorsa o pini gösteren şekil (pin diyagramı) seçilir. Yatay basılmış (döndürülmüş) datasheet sayfalarından da kesit alınır, görüntü dik çevrilir. Bulunamazsa "datasheet PDF'inde yeri bulunamadı" yazar; yer uydurulmaz. Taranmış (metni olmayan) PDF'lerde ve resim olarak çizilmiş pin diyagramlarında yer bulunamaz. **Bağlantı şeması:** bulgu bir bağlantıyla ilgiliyse (pin, çekme/seri direnç, dekuplaj, besleme/çıkış yolu…) datasheet PDF'indeki bağlantı/uygulama şekli de eklenir: şekil başlıkları ("Figure 10.", "Fig 1.", "FIGURE 2-1:", "Figure 8-1." gibi numaralı başlıklar ve "Typical Applications", "Block Diagram" gibi numarasız bölüm başlıkları; farklı üreticilerin biçimleri) taranır, önce "Typical Connection Diagram", "Typical Application Circuit", "Application Circuit" gibi başlıklar, yoksa blok diyagramı / basitleştirilmiş şema, o da yoksa pin dizilimi şekli seçilir (test devreleri ve grafikler alınmaz); başlığın üstündeki ya da altındaki çizim kırpılır ve başlık ile sayfa numarasıyla gösterilir (ör. AD1582: "Figure 10. Typical Connection Diagram", sayfa 12). Şekil bulunamazsa "bağlantı/uygulama şeması bulunamadı" yazar. **Hesap denklemi:** bulgu bir değer ya da hesap üzerineyse (bölücü direnci, kazanç, eşik, frekans, akım sınırı…) datasheet PDF'indeki ilgili denklem de eklenir. Kod, bulgudaki pinin datasheet adını (ör. pin 5 → FB) ve bulgudaki VOUT, RSET gibi adları içeren denklem satırlarını arar ("VOUT = VREF × (1 + R1/R2) (1)"); "is given by", "following equation" gibi giriş cümleleri ve "(1)" denklem numarası öncelik verir, özellik tablosu satırları ve test koşulları alınmaz, bulguyla ilgisiz denklemler (ısıl hesap gibi) gösterilmez. Denklem giriş cümlesi ve açıklamasıyla birlikte kırpılıp sarıyla vurgulanır ve "Datasheet hesap denklemi" başlığı, sayfa numarasıyla gösterilir. Kod bulamazsa seçili model denklemi sayfa metninden alıntılar; alıntı PDF'te birebir geçmiyorsa kullanılmaz. Resim olarak çizilmiş denklemler çoğu zaman bulunamaz; o zaman "hesap denklemi bulunamadı" yazar. **Sınır tablosu, değer tablosu, uygulama notu:** bulgu bir sınır ya da aralık üzerineyse (mutlak maksimum aşılıyor, çalışma aralığı dışında, VIH/VIL eşiği, sıcaklık…) datasheet'in "Absolute Maximum Ratings", "Recommended Operating Conditions" ya da "Electrical Characteristics" tablosundaki ilgili satır (ör. "Supply Voltage … 6.0 V") tablonun Min/Typ/Max başlık satırıyla birlikte kırpılır ve ikisi sarıyla vurgulanır ("Datasheet sınır tablosu"). Bulgu "aşıyor/mutlak" diyorsa mutlak maksimum tablosu, "çalışma aralığı" diyorsa önerilen çalışma koşulları, eşik diyorsa elektriksel karakteristikler önce gelir. Hesap bulgularında denkleme ek olarak, varsa "Table 3. Resistor Values for Common Output Voltages" gibi hazır değer tablosu da eklenir ("Datasheet değer tablosu"). Kondansatör/dekuplaj, çekme direnci, ısıl/güç kaybı bulgularında datasheet'in "Output Capacitor", "External Capacitors", "Pull-Up Resistors", "Thermal Considerations", "Heatsink Requirements" gibi uygulama bölümü başlığı ve altındaki paragraf eklenir ("Datasheet uygulama notu"). Bunları önce kod arar; kod bulamazsa seçili model sayfa metninden satırı, tablo başlığını ya da bölüm başlığını alıntılar, alıntı PDF'te birebir geçiyorsa kesit kodla kırpılır ("model (doğrulandı)"); yine bulunamazsa raporda yazar (değer tablosu her datasheet'te olmadığı için onun eksikliği yazılmaz). **Pin açıklaması:** bulgu belirli pinler üzerineyse (pin numarası, pin adı ya da "chip-select", "sleep", "enable", "reset" gibi işlev sözcükleriyle) datasheet PDF'inin pin açıklama tablosundaki o pinlerin satırları tablo başlığıyla birlikte kırpılıp vurgulanır ("Datasheet pin açıklaması"); bu durumda başka bir metin alıntısı aranmaz. Pin tablosu olmayan datasheet'lerde önceki arama yapılır. **Boşta pin bulguları:** bulgu bağlantısız/boştaki pin üzerineyse datasheet'ten yalnız bağlantı şeması gösterilir; bulgu pinleri adla yazdıysa ("PH, BST") netlist bölümünde o pinlerin bağlantısı gösterilir. **Türkçe alıntı:** model seçiliyse datasheet kesitinin altındaki alıntı modelle Türkçeye çevrilip yalnız Türkçesi yazılır (İngilizcesi kesitte vurgulu görülür); model yoksa İngilizce kalır. **İçindekiler:** raporun başında grup başlıkları (kritiklik sınıfları, uyumsuzluk türleri) ve altında her madde tek satır; satıra tıklayınca maddeye gidilir, maddedeki "↑ İçindekiler" geri götürür. Yazı tipi Segoe UI 9 pt (yüklü değilse Arial).

   **Datasheet PDF kesitleri modelle:** model seçilmediyse datasheet PDF'inden kesit eklenmez. Model seçiliyse her bulgu için model önce bulguyu anlar ve datasheet'in ana hatlarından (bölüm, şekil ve tablo başlıkları) bakılacak sayfaları seçer, sonra bu sayfaların metninden bulguyu kanıtlayan yerleri seçer: sayısal bir sınır için tablo satırı (tablonun MIN/TYP/MAX başlığıyla ve satırın andığı dipnotlarla), bir kural için cümle (paragrafı içinde vurgulu), eksik dış parça için uygulama şekli, hesap için denklem, pin bulgusu için pin açıklama satırları. Program her yeri PDF'te birebir doğrular; bulunamayanı modele bir kez daha sorar, yine bulunamazsa eklemez. Raporda kesitin altında "model seçti, PDF'te doğrulandı" ve modelin gerekçesi ("Neden: …") yazar; kanıt bulunamazsa nedeni yazar.

   **Model ilgi kontrolü:** model seçiliyse datasheet JSON'undan seçilen alanlar modele bulguyla gerçekten ilgili mi diye sorulur; ilgisiz bulunan alan rapora hiç eklenmez.

   **Kartın işlevini etkileyen bulgular:** model her bulgu ve uyumsuzluk için kartın bir işlevini bozup bozmadığına karar verir ve etkiyi yazar (kararı olmayan uyumsuzluklar kontrolün sonunda ayrıca sorulur). Bunlar PDF'te içindekilerden önce, bloklara göre tek başlıkta toplanır (kimliğe tıklayınca maddeye, birden çok bulgusu olan soruda doğrudan o bulguya gider); madde içinde bordo **İŞLEVİ ETKİLER** etiketiyle gösterilir. Model seçiliyse aynı soruna farklı sorularda değinen bulgular tek maddede toplanır: maddenin başlığı sorunu ve etkilenen işlevi söyler, altında her soru tıklanabilir kimliği ve kısa açıklamasıyla yazılır. Bir bulgudaki aynı parça numaralı entegrelerin (ör. U2 ve U3) datasheet kesitleri bir kez gösterilir; başlıkta iki parça da yazar. Aynı bulgu birden çok soruda çıktıysa (etki metni aynı) bu başlıkta tek satır olur: iki sorunun kimliği de yazılır ve yorum iki sorunun cevabı olacak biçimde modelle birleştirilir. Ekranda "Göster: Kartın işlevini etkileyenler" süzgeci, xlsx'te "Kartın işlevini etkiler" sütunu vardır. Rapor renkli özet kutuları, renkli başlık ve sonuç etiketleriyle; her sayfada üst bilgi ve "Sayfa i / N" vardır.

   **Besleme kondansatörleri:** bir rayla GND arasındaki bütün kondansatörler paraleldir; netlist hangisinin hangi entegrenin yanında olduğunu söylemez. Model her entegrenin besleme pini için o raydaki kondansatörlerin özetini (değerlerine göre sayı) görür. Şematik PDF seçildiyse ayrıca şematikte o entegrenin yanında çizilmiş kondansatörleri uzaklıklarıyla görür ("C481 (100 µF) · şematikte 9 mm, s.3"). Datasheet "VCC ile GND arasına 100 µF" diyorsa model hangi kondansatörün o entegreye ait olduğuna buna göre karar verir. Şematikteki yakınlık kartın yerleşimini kesin göstermez; model bunu belirtir. Şematik seçilmezse kondansatörün kime ait olduğunun belirlenemediğini yazar.

   **Konnektörden gelen sinyaller:** eksik pull-up/pull-down ya da boştaki giriş bulgusunda (FPGA/MCU pinleri dahil) sinyal bir konnektörden geliyorsa bulgu hata değil **uyarı** olarak yazılır: metni "UYARI:" ile başlar ve tek başına soruyu "Uygun değil" yapmaz, en çok "Kısmen" olur; metinde konnektör pini ve "pull-up/pull-down karşı kartta olabilir, karşı kart kontrol edilmeli" notu yer alır. Bu sinyalin sürdüğü parçalarla ilgili bulgularda da (ör. op-amp çıkışının sürdüğü transistörün istenmeden açılması) konnektör pini ve aradaki zincir yazılır, bulgunun aynı koşula bağlı olduğu belirtilir; bunlar da uyarıdır.

**Ayarlar → Tasarım kontrolü** sekmesi:
- Kurallar modele her çağrıda verilir: refdes önekleri (varsayılan R, C, L, U, J, TP, T, D, Q, TR (transistör), Y, F, FB, TVS, K, SW, ZD, REL, KN, CN, P).
- Blok kodu basamak sayısı (2): çevre elemanlarının numarası entegrenin numarasının ilk iki hanesiyle başlamalı (U48 → R487, R488).
- Derating yüzdesi (%50), en yüksek ortam sıcaklığı (85 °C), test noktası seri direnci (10 kΩ; netlist'teki değerden okunur; parça numarasına bakılmaz), kritik sinyal desenleri (CLK, RESET, PGOOD, I²C, UART TX/RX, SPI, CAN, RS-232/422/485).
- **Rapor dili** (varsayılan English): tasarım kontrolünün model cevaplarının, kodun yazdığı notların ve PDF raporunun dili. **English**'te model bütün gerekçe ve bulguları İngilizce yazar, PDF'in bütün başlık ve etiketleri İngilizcedir, datasheet alıntıları özgün (İngilizce) metniyle yazılır, çeviri çağrısı yapılmaz. **Türkçe**'de önceki gibidir (alıntılar modelle Türkçeye çevrilir). Excel'deki sorular ve kritiklik değerleri olduğu gibi kalır (PDF'te kritiklik İngilizcede Error/High gibi gösterilir). Ekrandaki düğme ve sütun adları Türkçe kalır. Ayar yeni kontrol ve yeni PDF raporu için geçerlidir; eski kontrolün cevapları kendi dilinde kalır.
- **Soru listesi (Excel, tek kaynak):** **Excel'den yükle…** ile `.xlsx` dosyası seçilir. Sütunlar başlık adıyla tanınır (sıra önemli değil, başlığın üstünde başlık satırı olabilir): **Kategori**, **Kontrol sorusu**, **Kritiklik** (Hata/Yüksek, Tavsiye/Orta gibi; düzey Yüksek / Orta / Düşük), **Nasıl doğrulanır**, **İyi örnek**, **Kötü örnek**. "No" sütunu yoktur; soru numarası satır sırasından verilir (Q01, Q02…). Boş kategori üstteki satırın kategorisini alır (birleştirilmiş hücre). Kontrol sorusu boş satır, aynı soru (büyük/küçük harf, boşluk, noktalama farkı yok sayılır) ve tanınmayan kritiklik satır numarasıyla uyarı olarak gösterilir. Eski `.xls` okunmaz; Excel'de `.xlsx` olarak kaydedin.
- **BRS Bağımlı Kurallar** sütunu: Evet ya da Hayır (boş = Hayır). Evet olan sorular, Tasarım kontrolü sayfasında **BRS dosyası…** ile seçilen BRS'yle (DOORS'tan dışa aktarılan .htm/.html) değerlendirilir. BRS'nin arayüz (2) ve fonksiyonel (3) gereksinimleri kimlikleriyle okunur (1. sütun kimlik, 2. sütun içerik; sütun adları önemsiz), resim olarak dışa aktarılmış tablolar modele görsel olarak gider. Model önce her soru için BRS'de ilgili olabilecek maddeleri bulur; soru diğer sorular gibi (blok blok ve kart geneli) bu maddelerle birlikte sorulur ve sonuçta "İlgili BRS maddeleri" yazar. Tablolar resimse PNG/JPG olmalı (WMF okunamaz). DOORS dışa aktarımındaki resim dosyalarını (adı "OLE…Attribute-Object_Text-0" ile başlayanlar) .htm ile birlikte, aynı klasörde ya da alt klasörlerinde tutun; .htm tek başına kopyalanırsa resimler bulunamaz. BRS'de ilgili madde bulunmazsa ya da BRS seçilmezse soru BRS'siz, normal soru gibi değerlendirilir ve cevabında bu yazar.
- **Kritiklik** sütunu: tür ve düzey birlikte yazılır: Hata/Yüksek, Hata/Orta, Hata/Düşük, Tavsiye/Yüksek, Tavsiye/Orta, Tavsiye/Düşük. Eski listelerdeki "Kritik" düzeyi uyarıyla "Yüksek" sayılır (kayıtlı listede de "Yüksek"e çevrilir). Uygun değil ve kısmen çıkan sorular sonuçta bu sınıflara göre gruplanır (ekranda "Göster" süzgeci ve sayım satırı, Markdown'da "Kritikliğe göre uygunsuzluklar", Excel'de "Bulgu sınıfı" sütunu).
- Eski şablondan yüklenmiş listede TP seri direnç sorusundaki parça numarası ("10023677-457") açılışta silinir; Excel dosyanızda da silin (yeniden yüklemede geri gelmesin).
- Soruların bütün sütunları soruyla birlikte modele gider. Model **Nasıl doğrulanır** yöntemini adım adım uygular ve gerekçesinde buna göre neye baktığını yazar; yöntem yol gösterir, model soruyla ilgili gördüğü başka sorunları da yazar. İyi/kötü örnekler yalnız ölçütü anlatır; model kartta bu adları aramaz. **Kritiklik** şimdilik yalnız bilgidir (tabloda, raporda ve modelde görünür, sonucu etkilemez).
- Liste dosya yolu olarak değil içeriğiyle ayarlara kaydedilir (exe başka bilgisayarda da çalışır); dosya adı, soru sayısı ve yükleme zamanı görünür. Excel'i değiştirince **Yeniden yükle**: yeni / metni değişen ve listeden çıkan sorular gösterilir. Ayarlar **Kaydet** ile saklanır.
- Tablo: yüklenen her soru işaretli gelir; işareti kaldırılan soru sorulmaz. İşaret soru metnine bağlıdır, yeniden yüklemede korunur (metni değişen soru yeni sayılır ve işaretli gelir). Soru metni burada değiştirilemez; Excel'den değiştirilir. Satırın ipucunda doğrulama yöntemi ve örnekler görünür.
- **Şablon Excel kaydet…**: bu sütunlarla, 53 soru ve taslak doğrulama yöntemi / örnekler / kritiklik dolu bir şablon yazar; kendi kurallarınıza göre düzeltip yükleyin.

Tasarım kontrolünün sonuçları Soru-cevap ekranında da sorulabilir (bkz. 9. bölüm, "Tasarım kontrolü bulguları"). Seçili satırın üstündeki **Soru-cevapta aç** düğmesi o soruyu ya da uyumsuzluğu Soru-cevap ekranında açar.

**Boşta kalan enable/kontrol pini:** her pinin bağlantısı ("bağlantısız", "net'te başka dizili parça yok") ve netlist'te hiç olmayan datasheet pinleri modele gittiği için model bunları kendisi değerlendirir (ör. Q33).

---

## 9. Soru-cevap (8. ekran)

![Soru-cevap](screenshots/7_soru_cevap.png)

Kart hakkında serbest soru sorulur. Örnek sorular:
- U11 nereye bağlı? Görevi ne?
- -5V rayına hangi entegreler bağlı?
- Kartın besleme rayları neler? Kartın genel işlevi ne?
- B03 bloğunu anlat. TP4'te ne ölçmeliyim? Hangi parçalar dizilmiyor (DNP)?

**Kaynak:** Analiz bitince sonucu (`KARTNO_merged_analiz.json`) kendiliğinden yüklenir. Daha önce üretilmiş bir analiz için **Analiz dosyası aç…** düğmesiyle `KARTNO_merged_analiz.json` (veya `KARTNO_<model adı>_analiz.json`; eski adlı `merged_best.json` / `modelN.json` da açılır) seçilir. Bu yolla analizi yeniden çalıştırmadan, dosyayı alan herkes soru sorabilir. Aynı kartın netlist'i Girdi ekranında yüklüyse datasheet bilgisi de kullanılır.

**Nasıl çalışır:**
1. Kod sorudaki parçaları (`U11`, `u11'in`), net adlarını (`-5V`, `CTRL_A`), blokları (`B03`) ve konuları (besleme, test, arıza, uyumsuzluk, DNP, genel) bulur.
2. Modele kartın tamamı değil, yalnız bunlarla ilgili veri gider:
   - kısa kart özeti, raylar ve blok listesi
   - sorulan parçanın tüm pinleri ve her pinin bağlı olduğu diğer parçalar (raya bağlı pinlerde rayın gerilimi)
   - her pinden çıkan **yol**: kod bobin, ferrit ve 0 Ω üzerinden yolu izler ve nereye vardığını yazar, ör. `PH → L1 (10uH) → FB3 → 5V (ray, 5 V)`. Dirençten sonra öbür uçta entegre/konnektör/ray yoksa bir sonraki dirence geçer (ör. `RST → R1 (1k) → /N$77075 → R2 (10k) → 3V3_ADJ`); hiçbir yere varmazsa net'te ne olduğunu açıkça yazar, aynı parçanın başka pinine dönen yol (op-amp geri beslemesi) orada durur, 4 parçada kesilen yolda "yol devam ediyor olabilir" yazar. Kondansatörden geçmez, dizili olmayan parçayı "[DNP, dizili değil]" diye gösterir
   - sorulan parçanın bloğunun adı, işlevi ve sinyal akışı
   - sorulan net'in bağlantıları
   - blok özeti ve ilgili konunun bilgileri
3. "Peki görevi ne?" gibi devam sorularında önceki sorudaki parça kullanılır. Soru kartın geneliyle ilgiliyse ("Kartın…") önceki parça kullanılmaz.
4. Her cevabın altında hangi verinin kullanıldığı yazar.

**Güvenilirlik:**
- Bağlantı bilgisi (hangi pin hangi net'e, net'te kimler var) netlist'ten kodla çıkarılır ve kesindir.
- Görev, işlev ve test bilgisi analizdeki modellerin yorumudur, hatalı olabilir. Model bu durumda "analize göre" der.
- Model kart test tasarım mühendisi gibi düşünür ve bağlantıları devre bilgisiyle yorumlar; kendi çıkarımlarını "çıkarım:" diye belirtir. Cevaplar ayrıntılıdır.
- Cevapta kartta olmayan bir refdes geçerse ⚠ uyarısı çıkar.
- Kartta olmayan bir parça sorulursa ("U99 nedir?") model bunu söyler.

**Tasarım kontrolü bulguları:**
- Tasarım kontrolü bitince sonucu bu ekrana da kendiliğinden yüklenir. Kaydedilmiş bir kontrol için **Tasarım kontrolü aç…** ile `KARTNO_design_control.json` seçilir. Kontrol başka bir netlist'le yapılmışsa satırda ⚠ uyarısı çıkar. Analiz dosyası olmadan yapılan kontrolde, kontrolün kullandığı belge soru-cevabın kaynağı olur.
- Soruda kimlik geçerse o kaydın tamamı modele gider: "Q12 neden uygun değil?", "M005'i açıkla", "D003 ne demek?". Bulguda adı geçen parçaların pinleri, yolları ve datasheet'i de kendiliğinden eklenir; model bulguyu gerçek bağlantıyla karşılaştırıp neden sorun olduğunu, kanıtı, riski ve düzeltmeyi anlatır.
- Parça sorulduğunda ("U5 ile ilgili bulgular neler?") o parçanın geçtiği bulgular kısa olarak gider. "Hata/Yüksek bulguları listele", "Kartın işlevini etkileyen bulgular neler?" gibi genel sorularda sonucun özeti gider.
- Tasarım kontrolü ekranında **Soru-cevapta aç** düğmesi seçili kaydı buraya getirir ve giriş kutusuna "… bulgusunu açıkla" sorusunu yazar. Sonraki devam soruları ("neden?", "nasıl düzeltilir?") bu kayda dayanır.
- **İtiraz:** "Bence uygun, R5 var" gibi bir itirazda kayıt bağlamda kalır, yazdığınız parça da eklenir. Model kartın verisiyle yeniden değerlendirir; farklı düşünürse cevabın sonunda "Önerilen yeni sonuç: …" yazar. Kontrol sonucu ve dosyaları değişmez, bu yalnız sohbettir.
- Kontrol sonuçları da bir modelin yorumudur; model bunlara dayandığında "tasarım kontrolüne göre" der.

**Düğmeler:**
- **Cevaplayan model:** soruyu cevaplayacak model. Varsayılan, kart özetini yazan modeldir.
- **Sohbeti kaydet…:** soruları ve cevapları Markdown dosyası olarak kaydeder.
- **Sohbeti temizle:** geçmişi siler.

Sohbet geçmişi yalnız bellekte tutulur, kaydetmediğiniz sürece diske yazılmaz.

---

## 10. Komut satırı (arayüzsüz)

Toplu çalıştırma için:

```bash
pcb-analyzer-cli --netlist kart.json --datasheets datasheetler/ --out cikti/ --models model1,model2,model3 [--writer model2]
```

- Model bilgileri arayüzde kaydedilen ayarlardan okunur.
- Ray onayı adımında tespitin **varsayılan işaretli** satırları olduğu gibi kabul edilir. Uyarılı satırlar loga `UYARI` olarak yazılır. İlk gerçek kartta rayları arayüzden kontrol etmeniz önerilir.
- `--models` verilmezse ayarlarda kullanılabilir olan modeller çalışır. 1, 2 veya 3 model gerekir (tek modelde skorlama/birleştirme yapılmaz).
- Hata olursa çıkış kodu 1 olur ve hata `HATA:` önekiyle yazılır.

---

## 11. Gerçek netlist yapısını paylaşmak

Gerçek netlist'in yapısında bir değişiklik olduğunda (yeni alan, farklı tür değerleri) şu komutu çalıştırın:

```bash
python tools/inspect_netlist.py netlist.json --datasheets datasheetler --show-values type,class,pintype,value_source -o yapi_ozeti.txt
```

Çıktıda yalnız anahtar adları, sayılar, alan tipleri ve maskeli örnekler bulunur. Refdes, net adı, parça numarası ve açıklama gösterilmez. Dosyayı kontrol ettikten sonra paylaşabilirsiniz.

---

## 12. Modele bağlanmadan deneme

```bash
python tests/mock_llm_server.py
```

1. Yazdığı adresi API URL alanına, model adına `good` yazın.
2. Netlist olarak `tests/fixtures/small_board/synthetic_board.json`, datasheet klasörü olarak `tests/fixtures/small_board/datasheets/` seçin.

Sahte sunucunun model adına göre davranışları:
- `good`: düzgün cevap
- `flaky`: ilk cevapta eksik karar verir, düzeltme turu gerekir
- `wrongconn`: yanlış bağlantı iddia eder
- `harsh`: sert hakem gibi puanlar

---

## 13. Güvenlik notları

- Veri **yalnız** Ayarlar'da girilen API adreslerine gider. Telemetri ve harici servis yoktur. Sistem proxy ayarları kullanılmaz.
- API anahtarları dosyaya yazılmaz.
- Loglara ham netlist ve model istemleri yazılmaz. **Hata ayıklama modu** açılırsa yazılır. Bu modu yalnız gerektiğinde açın ve sonra logu silin.
- `.pcb_run/` klasörü modellerin ham cevaplarını, dolayısıyla kart bilgisini içerir. Paylaşmayın, iş bitince silin.
- Datasheet JSON'ları mutlak doğru kabul edilmez. Netlist ile çelişen datasheet bilgileri uyumsuzluk olarak gösterilir. Modelin kararını ve gerekçesini, özellikle `needs_human_check: true` olan kayıtları, kontrol edin.

---

## 14. Sık karşılaşılan durumlar

- **"Kart özeti başarısız: … düzeltme turundan sonra geçerli cevap alınamadı":** model özet bölümlerinden birini boş ya da liste olarak yazdığında oluyordu. Bu sürümde böyle cevaplar düzeltilerek kabul edilir; yalnız yönetici özeti ve teknik özet zorunludur. Analizi yeniden başlatın: bloklar kayıttan alınır, yalnız özet yeniden yazılır.

| Durum | Ne yapmalı |
|---|---|
| Bağlantı testi "SSL" hatası veriyor | Gelişmiş → SSL doğrulama → Özel CA dosyası (şirket sertifikası) |
| 401 / 403 | API anahtarını kontrol edin. Bu hatalarda yeniden deneme yapılmaz |
| Model JSON modunu desteklemiyor | Uygulama bunu kendiliğinden kapatır, şemayı isteme ekler ve cevabı onarır |
| Blok "BAŞARISIZ – Zaman aşımı" | Cevaplar varsayılan olarak akışlı (stream) alınır; zaman aşımı modelden iki parça arasındaki en uzun sessizliktir (varsayılan 300 sn). Zaman aşımında istek bir kez yinelenir, yine olmazsa blok daha küçük cevaplarla (pasifler ayrı gruplarda) bir kez daha denenir. Hâlâ oluyorsa: Gelişmiş → Zaman aşımı'nı artırın; bağlantı testinde "akışlı cevap desteklenmiyor" yazıyorsa sunucu cevabın tamamını bekletir, zaman aşımını 600 sn+ yapın. Başarısız bloklar **Başlat / devam et** ile yeniden denenir, tamamlananlar tekrar çalışmaz |
| Blok "BAŞARISIZ – Request exceeds the model's context window" | İstek modelin penceresine sığmamış. Program isteği kendisi kısaltıp yeniden sorar; kısaltılan bloklar belirsizliklerde `input_trimmed` olarak yazar. Eski sürümde böyle kalan bloklar için **Başlat / devam et** yeterlidir. Nedeni `$NONE$` (hattı olmayan) pinlerse bu pinler o kartta bağlantısız sayılır, blok notlarında sayısı yazar. Kart 1–2 parçalık çok sayıda bloğa bölünmüşse netlist'i yeniden yükleyip blok önizlemeye bakın: bloklar değiştiği için kart yeniden analiz edilir. Hâlâ oluyorsa bağlam penceresi ayarını sunucunun gerçek değeriyle karşılaştırın |
| Bir blok sürekli başarısız | Skor logundaki üretim hatalarına bakın. Maksimum çıktı token'ını artırın veya blok sınırlarını küçültün, sonra **Başlat / devam et** |
| Her şey tek blokta toplanıyor | Ground/besleme net'leri onaylanmamış olabilir. Ray onayına dönün |
| Çok sayıda "Datasheet'i olmayan entegre" | Dosya adının ve MPN alanının netlist'teki `manufacturer_pn` ile eşleştiğini kontrol edin |

### Pin açıklamalarında `code_warning`
Model bir pinin açıklamasında (`effective_function`, `check_note`, `expected_connection`) o pine bağlı olmayan bir parçayı anarsa (ör. çekme direnci U4102 iken "R4102" yazması), kod bunu yakalar: üretimde model düzeltmeye çağrılır; yine de kalırsa pinde `code_warning` alanı ve `uncertainties` listesinde `pin_text_refdes` kaydı çıkar. Doğru bağlantı her zaman `board_connection` alanındadır (koddan gelir). Önceki analizleri güncellemek için aynı çıktı klasörüyle "Başlat / devam et" demek yeterlidir; bloklar kayıttan alınır, JSON yeniden yazılırken uyarılar eklenir.

### Fare tekerleği
Açılır kutular (ray türü, ground türü, malzeme türü, sınıf, model seçimi) ve sayı/saat kutuları fare tekerleğiyle değişmez; imleç bir kutunun üzerindeyken tekerleği çevirmek sayfayı ya da tabloyu kaydırır. Değeri değiştirmek için kutuya tıklayıp listeden seçin, yazın ya da kutunun oklarını kullanın.
