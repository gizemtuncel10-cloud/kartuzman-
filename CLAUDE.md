# PCB Kart Analiz Arayüzü

Tam şartname: @SPEC.md (tek doğru kaynak). Kod yazmadan önce ilgili bölümü oku.

## Çalışma kuralları
- Gerçek `netlist.json` ve datasheet JSON'larını ASLA Read/cat/head ile açma, içeriğini yazdırma. Yapıyı öğrenmek için yalnızca `tools/inspect_netlist.py` çıktısını kullan. Gizli veri.
- Geliştirme ve testler sentetik veriyle (`tests/fixtures/`) ve sahte LLM sunucusuyla (`tests/mock_llm_server.py`) yapılır.
- Veri yalnızca kullanıcının girdiği şirket içi API adreslerine gider. Telemetri, harici API, indirilen model yok.
- API anahtarı dosyaya düz metin yazılmaz (keyring).
- Uydurma yok: bilinmeyen alan `null` olur ve `uncertainties` listesine girer.
- Datasheet JSON'ları mutlak doğru kabul edilmez. Uyumsuzluk kodla tespit edilir, kararı model verir ve gerekçesini yazar.
- Bağlantı verisini (pin-net) kod üretir, modeller yeniden yazmaz.

## Teknoloji
Python 3.11+, PySide6, httpx, networkx, jsonschema/pydantic, pytest. Arayüz arka plan iş parçacıklarında çalışır.

## Süreç
- SPEC.md bölüm 11'deki aşamalara sırayla git. Her aşama sonunda testleri çalıştır, kısa özet ver ve sonraki aşamadan önce onay iste.
- Belirsiz bir nokta varsa (özellikle gerçek netlist alan adları, API formatı) varsayım yapmadan önce sor.
- Dil: arayüz metinleri, log yorumları ve model çıktısındaki değerler Türkçe. JSON anahtarları ve kod İngilizce.
