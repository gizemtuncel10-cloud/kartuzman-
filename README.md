# PCB Kart Analiz Arayüzü

Bir elektronik kartın netlist'ini ve datasheet JSON'larını analiz edip test amaçlı **kart bilgi JSON'u** üreten masaüstü uygulaması. Tam tanım: [SPEC.md](SPEC.md). Geliştirme kuralları: [CLAUDE.md](CLAUDE.md).

## Durum

**Aşama 10 tamamlandı** (SPEC bölüm 11): tüm aşamalar uygulandı. Kullanım: [docs/KULLANIM_KILAVUZU.md](docs/KULLANIM_KILAVUZU.md).

| Ekran | Durum |
|---|---|
| 1. Ayarlar | Çalışıyor: model bilgileri, eşikler, desenler, **Bağlantıyı test et**; API anahtarı keyring'de |
| 2. Girdi | Çalışıyor: netlist + datasheet yükleme, çapraz kontrol, MPN eşleştirme, parça sınıflandırma, eksik türleri yapay zekâyla tamamlama |
| 3. Ray onayı | Çalışıyor: ad/net sınıfı/datasheet pini ile tespit, çelişki uyarısı, düzenleme ve onay |
| 4. Blok önizleme | Çalışıyor: kodla blok ayırma, blok arayüzleri, token tahmini, datasheet–netlist uyumsuzluk raporu |
| 5. Çalıştırma | Çalışıyor: modellerle blok analizi, düzeltme/devam turları, ilerleme kaydı ve devam, `modelN.json` çıktıları, ardından kör çapraz skorlama (hakem sapması düzeltmeli), birleştirme ve kart özeti |
| 6. Sonuç | Skor tablosu, kazanan, tartışmalı bloklar, skor logu, kart özeti ve yazarını değiştirme, dışa aktarma (isteğe bağlı blok başına bölme), çalışma kayıtlarını silme |
| 7. Tasarım kontrolü | Ayarlar'da Excel'den yüklenen tasarım gözden geçirme listesine (kategori, soru, kritiklik, doğrulama yöntemi, iyi/kötü örnek) göre uygunsuzluklar (bütün sorular seçilen modelle, blok bazında; sorular dışı uyumsuzluklar da listelenir); `tasarim_kontrolu.json/.md/.xlsx` ve kanıtlı PDF raporu (`tasarim_kontrolu.pdf`: datasheet ve şematik PDF'lerinden vurgulu kesitler) |
| 8. Soru-cevap | Kart hakkında soru-cevap: parça bağlantıları, görevler, raylar, bloklar, test bilgisi. Analiz dosyası (`merged_best.json`) açılarak sonradan da kullanılır |

Denemek için sentetik kart: `tests/fixtures/small_board/synthetic_board.json` ve `tests/fixtures/small_board/datasheets/`.

## Kurulum

**Windows, Python'suz:** `KARTAI-Sematik-Analizi.exe` dosyasını çift tıklayın. Exe, GitHub Actions'taki "Windows exe" iş akışıyla derlenir; en son exe repodaki **Releases → "Son exe"** sürümündedir (her derlemede yenilenir).

**Python ile:**

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate     # Linux / macOS
pip install -e ".[dev]"
```

## Çalıştırma

```bash
pcb-analyzer
# veya
python -m pcb_analyzer
```

Arayüzsüz (toplu) çalıştırma, rayların varsayılan işaretli satırlarını kabul eder:

```bash
pcb-analyzer-cli --netlist kart.json --datasheets datasheetler/ --out cikti/ --models model1,model2,model3
```

## Gerçek netlist yapısını özetleme (gizli veri göstermeden)

```bash
python tools/inspect_netlist.py C:\yol\netlist.json --datasheets C:\yol\datasheetler --show-values type,class,pintype,value_source -o yapi_ozeti.txt
```

`--show-values` yalnızca adı verilen kategori alanlarının değer listesini (ör. `'Capacitor'×120`) ekler. `refdes`, `net`, `name`, parça numarası ve açıklama alanları bu seçenekle bile gösterilmez.

Çıktıda yalnızca anahtar yolları, sayılar, alan tipleri ve en fazla 2 **maskeli** örnek bulunur (`/N$13935` → `"/X$99999"`). Ham değer yazılmaz. `yapi_ozeti.txt` içeriğini kontrol edip paylaşabilirsiniz.

## Model bağlantısı

- API OpenAI uyumlu olmalı (`/v1/chat/completions`). API URL alanına şunlardan biri yazılabilir:
  `https://sunucu` (→ `/v1/chat/completions` eklenir), `https://sunucu/v1` (→ `/chat/completions` eklenir) veya tam adres.
- Şirket içi sertifika kendi imzalıysa: Ayarlar → Gelişmiş → SSL doğrulama → "Özel CA dosyası" (veya "Kapalı").
- Sistem proxy ayarları kullanılmaz; istek doğrudan girilen adrese gider.
- Uygulamayı modele bağlamadan denemek için sahte sunucu: `python tests/mock_llm_server.py`
  (yazdığı adresi API URL'ye, model adına `good` yazın).

## Testler

```bash
pytest
```

Testler yalnızca `tests/fixtures/` altındaki sentetik veriyi ve sahte model sunucusunu kullanır. `tests/test_end_to_end.py` tüm hattı dosyadan çıktıya kadar çalıştırır.

## Çıktılar

Çıktı klasörü Girdi ekranında seçilir (boşsa `~/pcb_analyzer_cikti/<kart adı>`):
- `model1.json`, `model2.json`, `model3.json`: her modelin kart bilgi JSON'u (`src/pcb_analyzer/schema/board_info.schema.json` ile doğrulanır)
- `merged_best.json`: her bloğun en yüksek skorlu versiyonu + birleştirilmiş kart özeti
- `scoring_log.md` / `scoring_log.json`: kim kimi nasıl puanladı, kanıtlar, kazananlar, karar yorumu
- `.pcb_run/`: ilerleme kaydı ve modellerin ham cevapları. Gizli bilgi içerir; iş bitince Sonuç ekranındaki **Çalışma kayıtlarını sil** ile silinebilir.
- Sonuç ekranındaki **Dışa aktar…** çıktıları başka klasöre kopyalar (`.pcb_run` hariç) ve istenirse `merged_best.json`'u `merged_blocks/B01.json …` + `index.json` olarak blok başına böler.

## Ayarlar ve anahtarlar

- Ayar dosyası: Windows'ta `%APPDATA%\pcb_analyzer\settings.json`, Linux'ta `~/.config/pcb_analyzer/settings.json` (`PCB_ANALYZER_CONFIG_DIR` ile değiştirilebilir).
- API anahtarları dosyaya yazılmaz. Sıra: işletim sistemi anahtar deposu (keyring), sonra `PCB_ANALYZER_API_KEY_MODEL1` gibi ortam değişkenleri, en son yalnızca oturum belleği.
