"""Ekran 1: Ayarlar (SPEC 7 ve 9.1)."""
from __future__ import annotations

from dataclasses import fields
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout,
    QAbstractItemView, QHeaderView, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSpinBox,
    QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from ... import keystore
from ...config import AppConfig, ModelConfig, Patterns, ScoreWeights, save_config, validate_patterns
from .. import theme
from ..widgets import PageHeader

SSL_LABELS = {"on": "Açık", "off": "Kapalı", "custom_ca": "Özel CA dosyası"}
KEY_SOURCE_LABELS = {
    "keyring": "Anahtar deposunda kayıtlı",
    "file": "Kayıtlı (Windows kullanıcısına şifreli dosyada)",
    "env": "Ortam değişkeninden okunuyor",
    "session": "Yalnızca bu oturumda (bellekte)",
    "none": "Anahtar girilmedi",
}
WEIGHT_LABELS = {
    "accuracy": "Refdes/pin/net doğruluğu, uydurma yok",
    "datasheet_usage": "Datasheet'in doğru kullanımı",
    "discrepancies": "Uyumsuzlukların gerekçeli kararı",
    "coverage": "Kapsam",
    "usefulness": "Test mühendisi için kullanışlılık",
    "schema_validity": "Geçerli JSON / şema uyumu",
}
PATTERN_LABELS = {
    "positive_supply": "Pozitif besleme",
    "negative_supply": "Negatif besleme",
    "ground": "Ground",
    "ambiguous": "Olası (belirsiz, ör. VREF)",
    "analysis_note_sections": "Analize giden ek datasheet bölümleri (bölüm adında geçen sözcük; 1–4 her zaman "
                              "gider, diğerleri yalnız JSON'da ve soru-cevapta)",
    "signal_exclude": "Ray sayılmayacak adlar (ör. VCC_EN, VDD_PG)",
    "passive_types": "Pasif parça türleri (netlist 'type')",
    "passive_prefixes": "Pasif refdes önekleri",
    "discrete_types": "Ayrık parça türleri (entegre sayılmaz)",
    "discrete_prefixes": "Ayrık parça refdes önekleri",
    "connector_prefixes": "Konnektör refdes önekleri",
    "test_point_prefixes": "Test noktası refdes önekleri",
}


def _spin(lo: int, hi: int, step: int = 1, suffix: str = "") -> QSpinBox:
    box = QSpinBox()
    box.setRange(lo, hi)
    box.setSingleStep(step)
    box.setGroupSeparatorShown(True)
    if suffix:
        box.setSuffix(suffix)
    return box


def _dspin(lo: float, hi: float, step: float, decimals: int = 2, suffix: str = "") -> QDoubleSpinBox:
    box = QDoubleSpinBox()
    box.setRange(lo, hi)
    box.setSingleStep(step)
    box.setDecimals(decimals)
    if suffix:
        box.setSuffix(suffix)
    return box


class ModelForm(QWidget):
    def __init__(self, model_id: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.model_id = model_id
        form = QFormLayout(self)

        self.enabled = QCheckBox("Bu model kullanılsın")
        self.display_name = QLineEdit()
        self.api_url = QLineEdit()
        self.api_url.setPlaceholderText("https://sirket-ici-sunucu/v1")
        self.model_name = QLineEdit()
        self.user_name = QLineEdit()
        self.user_name.setPlaceholderText("ör. ad.soyad")
        self.user_name.setToolTip("Yalnız ileride veri toplamak için saklanır; API'ye gönderilmez.")

        self.api_key = QLineEdit()
        self.api_key.setEchoMode(QLineEdit.Password)
        self.key_status = QLabel()
        delete_key = QPushButton("Anahtarı sil")
        delete_key.clicked.connect(self._delete_key)
        key_row = QHBoxLayout()
        key_row.addWidget(self.api_key, 1)
        key_row.addWidget(delete_key)

        self.timeout = _dspin(1, 3600, 10, 0, " sn")
        self.context_window = _spin(1_000, 4_000_000, 1_000, " token")
        self.max_output = _spin(256, 1_000_000, 512, " token")
        self.input_budget = _dspin(0.1, 0.9, 0.05, 2)
        self.temperature = _dspin(0.0, 2.0, 0.05, 2)
        self.max_retries = _spin(0, 20)
        self.rpm = _spin(0, 10_000, 1, " /dk")
        self.rpm.setSpecialValueText("Sınırsız")
        self.stream = QCheckBox("Akışlı cevap (önerilir: uzun cevaplar zaman aşımına düşmez)")
        self.timeout.setToolTip("Akışlı cevapta: modelden iki parça arasında beklenecek en uzun süre. "
                                "Akış kapalıysa: cevabın tamamı için beklenecek süre.")

        self.ssl_mode = QComboBox()
        for key, label in SSL_LABELS.items():
            self.ssl_mode.addItem(label, key)
        self.ca_file = QLineEdit()
        browse_ca = QPushButton("Seç…")
        browse_ca.clicked.connect(self._browse_ca)
        ca_row = QHBoxLayout()
        ca_row.addWidget(self.ca_file, 1)
        ca_row.addWidget(browse_ca)
        self.ssl_mode.currentIndexChanged.connect(self._update_ca_enabled)

        self.role_producer = QCheckBox("Üretici")
        self.role_judge = QCheckBox("Hakem")
        self.role_summarizer = QCheckBox("Özet yazarı")
        roles = QHBoxLayout()
        for box in (self.role_producer, self.role_judge, self.role_summarizer):
            roles.addWidget(box)
        roles.addStretch(1)

        self.test_button = QPushButton("Bağlantıyı test et")
        self.test_button.setToolTip("Formdaki (kaydedilmemiş olsa da) değerlerle küçük bir istek gönderir.")
        self.test_button.clicked.connect(self.run_connection_test)
        self.test_result = QLabel()
        self.test_result.setWordWrap(True)
        self.test_result.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._test_task = None

        # Temel alanlar her zaman görünür; geri kalanlar varsayılanlarla gelir.
        form.addRow(self.enabled)
        form.addRow("API URL", self.api_url)
        form.addRow("Model adı", self.model_name)
        form.addRow("Kullanıcı adı", self.user_name)
        form.addRow("API anahtarı", key_row)
        form.addRow("", self.key_status)
        form.addRow(self.test_button)
        form.addRow(self.test_result)

        self.advanced = QCheckBox("Gelişmiş ayarları göster (genelde değiştirmeye gerek yok)")
        advanced_body = QGroupBox()
        adv = QFormLayout(advanced_body)
        adv.addRow("Görünen ad", self.display_name)
        adv.addRow("Bağlam penceresi", self.context_window)
        adv.addRow("Maks. çıktı", self.max_output)
        adv.addRow("Girdi bütçesi oranı", self.input_budget)
        adv.addRow("Sıcaklık", self.temperature)
        adv.addRow("Zaman aşımı", self.timeout)
        adv.addRow("", self.stream)
        adv.addRow("Yeniden deneme", self.max_retries)
        adv.addRow("Hız sınırı", self.rpm)
        adv.addRow("SSL doğrulama", self.ssl_mode)
        adv.addRow("CA dosyası", ca_row)
        adv.addRow("Roller", roles)
        advanced_body.setVisible(False)
        self.advanced.toggled.connect(advanced_body.setVisible)
        form.addRow(self.advanced)
        form.addRow(advanced_body)

    def load(self, m: ModelConfig) -> None:
        self.enabled.setChecked(m.enabled)
        self.display_name.setText(m.display_name)
        self.api_url.setText(m.api_url)
        self.model_name.setText(m.model_name)
        self.user_name.setText(m.user_name)
        self.timeout.setValue(m.timeout_s)
        self.context_window.setValue(m.context_window)
        self.max_output.setValue(m.max_output_tokens)
        self.input_budget.setValue(m.input_budget_ratio)
        self.temperature.setValue(m.temperature)
        self.max_retries.setValue(m.max_retries)
        self.rpm.setValue(m.requests_per_minute)
        self.stream.setChecked(m.stream)
        self.ssl_mode.setCurrentIndex(max(0, self.ssl_mode.findData(m.ssl_mode)))
        self.ca_file.setText(m.ca_file)
        self.role_producer.setChecked(m.role_producer)
        self.role_judge.setChecked(m.role_judge)
        self.role_summarizer.setChecked(m.role_summarizer)
        self.api_key.clear()
        self._update_ca_enabled()
        self.refresh_key_status()

    def store(self, m: ModelConfig) -> None:
        m.enabled = self.enabled.isChecked()
        m.display_name = self.display_name.text().strip() or self.model_id
        m.api_url = self.api_url.text().strip()
        m.model_name = self.model_name.text().strip()
        m.user_name = self.user_name.text().strip()
        m.timeout_s = self.timeout.value()
        m.context_window = self.context_window.value()
        m.max_output_tokens = self.max_output.value()
        m.input_budget_ratio = self.input_budget.value()
        m.temperature = self.temperature.value()
        m.max_retries = self.max_retries.value()
        m.requests_per_minute = self.rpm.value()
        m.stream = self.stream.isChecked()
        m.ssl_mode = self.ssl_mode.currentData()
        m.ca_file = self.ca_file.text().strip()
        m.role_producer = self.role_producer.isChecked()
        m.role_judge = self.role_judge.isChecked()
        m.role_summarizer = self.role_summarizer.isChecked()

    def form_model(self) -> ModelConfig:
        m = ModelConfig(model_id=self.model_id)
        self.store(m)
        return m

    def run_connection_test(self) -> None:
        from ...llm import make_client
        from ..workers import BackgroundTask

        model = self.form_model()
        typed_key = self.api_key.text().strip() or None
        self.test_button.setEnabled(False)
        self.test_result.setStyleSheet("")
        self.test_result.setText("Test ediliyor…")

        def work(_report, _token):
            return make_client(model, api_key=typed_key).test_connection()

        task = BackgroundTask(work)
        self._tested_key = typed_key
        task.signals.finished.connect(self._on_test_done)
        task.signals.failed.connect(self._on_test_failed)
        self._test_task = task.start()

    def _on_test_done(self, info: dict) -> None:
        self.test_button.setEnabled(True)
        usage = (f"usage: {info['prompt_tokens']} girdi / {info['completion_tokens']} çıktı token"
                 if info["usage_reported"] else "usage bilgisi gelmedi (token tahmini kalibre edilemeyecek)")
        notes = [f"Bağlantı başarılı ({info['elapsed_s']:.1f} sn, model: {info['model'] or '-'})", usage,
                 "JSON modu destekleniyor" if info["json_mode"] else "JSON modu yok, istem içi talimat kullanılacak",
                 "akışlı cevap destekleniyor" if info.get("stream") else "akışlı cevap kapalı/desteklenmiyor "
                 "(uzun cevaplarda zaman aşımı artırılmalı)"]
        if not info["json_ok"]:
            notes.append("Uyarı: model istenen JSON'u döndürmedi")
        # Çalıştığı görülen anahtar "Kaydet" beklenmeden saklanır (kullanıcı bildirimi, 2026-12-30)
        if self._tested_key and self._tested_key == self.api_key.text().strip():
            source = self.save_key_if_entered()
            notes.append("API anahtarı kaydedildi" if source != "session"
                         else "API anahtarı kalıcı kaydedilemedi, yalnız bu oturumda tutuluyor")
        self.test_result.setStyleSheet(f"color: {theme.color('success' if info['json_ok'] else 'warning')};")
        self.test_result.setText("\n".join(notes))

    def _on_test_failed(self, message: str) -> None:
        self.test_button.setEnabled(True)
        self.test_result.setStyleSheet(f"color: {theme.color('danger')};")
        self.test_result.setText(f"Bağlantı başarısız: {message.split(': ', 1)[-1]}")

    def save_key_if_entered(self) -> str | None:
        """Alana yeni anahtar yazıldıysa saklar; alan hemen temizlenir."""
        value = self.api_key.text().strip()
        if not value:
            return None
        source = keystore.set_api_key(self.model_id, value)
        self.api_key.clear()
        self.refresh_key_status()
        return source

    def refresh_key_status(self) -> None:
        _, source = keystore.get_api_key(self.model_id)
        text = KEY_SOURCE_LABELS[source]
        if source == "none" and keystore.saved_key_unreadable(self.model_id):
            text = "Kayıtlı anahtar bu bilgisayarda / Windows kullanıcısında çözülemedi; bir kez yeniden girin"
        if keystore.keyring_unavailable() and source == "session":
            text += (" — Windows anahtar deposu ve şifreli dosya bu oturumda kullanılamıyor; girilen anahtar yalnız "
                     "uygulama açıkken tutulur (kalıcı için PCB_ANALYZER_API_KEY_" + self.model_id.upper()
                     + " ortam değişkeni)")
            self.key_status.setToolTip(keystore.keyring_unavailable())
        elif keystore.keyring_unavailable():
            text += " — Windows anahtar deposu kullanılamıyor; anahtar şifreli dosyaya kaydedilir"
            self.key_status.setToolTip(keystore.keyring_unavailable())
        self.key_status.setText(text)
        self.api_key.setPlaceholderText(
            "Değiştirmek için yeni anahtar girin" if source != "none" else "API anahtarı"
        )

    def _delete_key(self) -> None:
        keystore.delete_api_key(self.model_id)
        self.refresh_key_status()

    def _update_ca_enabled(self) -> None:
        self.ca_file.setEnabled(self.ssl_mode.currentData() == "custom_ca")

    def _browse_ca(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "CA dosyası seç", "", "Sertifika (*.pem *.crt *.cer);;Tümü (*)")
        if path:
            self.ca_file.setText(path)


class SettingsPage(QWidget):
    config_saved = Signal()

    def __init__(self, config: AppConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.config = config
        layout = QVBoxLayout(self)
        layout.addWidget(PageHeader(
            "1. Ayarlar",
            "Modelleri, eşikleri ve ray tespit desenlerini girin. API anahtarları Windows "
            "kullanıcınıza şifrelenerek saklanır, ayar dosyasına yazılmaz.",
        ))

        tabs = QTabWidget()
        self.model_forms: dict[str, ModelForm] = {}
        for m in config.models:
            form = ModelForm(m.model_id)
            self.model_forms[m.model_id] = form
            tabs.addTab(_scroll(form), m.model_id)
        tabs.addTab(_scroll(self._build_thresholds()), "Eşikler ve skor")
        tabs.addTab(_scroll(self._build_patterns()), "Desenler")
        tabs.addTab(_scroll(self._build_review()), "Tasarım kontrolü")
        layout.addWidget(tabs, 1)

        bottom = QHBoxLayout()
        self.status = QLabel()
        save = theme.mark(QPushButton("Kaydet"))
        save.setDefault(True)
        save.clicked.connect(self.save)
        reset = QPushButton("Kaydedilen değerlere dön")
        reset.clicked.connect(self.load)
        bottom.addWidget(self.status, 1)
        bottom.addWidget(reset)
        bottom.addWidget(save)
        layout.addLayout(bottom)

        self.load()

    def _build_thresholds(self) -> QWidget:
        w = QWidget()
        outer = QVBoxLayout(w)

        general = QGroupBox("Eşikler")
        form = QFormLayout(general)
        self.rail_ic_count = _spin(1, 1000)
        self.block_max_ics = _spin(0, 1000)
        self.block_max_ics.setSpecialValueText("Sınırsız")
        self.block_max_ics.setToolTip("0 / Sınırsız: bloklar yalnız token bütçesine göre bölünür (önerilen).")
        self.block_min_components = _spin(1, 50)
        self.hub_min_nets = _spin(4, 10000)
        self.hub_min_ics = _spin(1, 100)
        self.local_rail_max = _spin(0, 50)
        self.local_rail_max.setSpecialValueText("Kapalı")
        self.local_rail_max.setToolTip("Kartta üretilen (regülatör, ferrit, yük anahtarı) ve en fazla bu kadar "
                                       "entegre/ayrık parçayı besleyen ray blok ayırmada bağlantı sayılır; üreten "
                                       "devre ile beslediği parçalar aynı blokta kalır. 0: tüm raylar kesilir.")
        self.dispute_diff = _dspin(0.0, 10.0, 0.5, 1, " puan")
        self.judge_ratio = _dspin(0.0, 1.0, 0.05, 2)
        self.chars_per_token = _dspin(1.0, 8.0, 0.1, 1)
        self.output_factor = _dspin(1.0, 4.0, 0.1, 2)
        self.output_factor.setToolTip("Model cevapları çıktı tahmininden bu kadar uzun. Analizde ölçülür ve "
                                      "kendiliğinden büyür; bloklar cevap modelin çıktı sınırına sığacak şekilde "
                                      "bölünür. 1: varsayılan tahmin.")
        self.max_correction = _spin(0, 10)
        self.retry_passes = _spin(0, 10)
        self.retry_passes.setToolTip("Model bütün blokları bitirince başarısız kalanlar bu kadar tur daha denenir.")
        self.retry_wait = _dspin(0, 3600, 10, 0, " sn")
        self.dnp_without_pn = QCheckBox("part_number'ı olmayan parça dizili değil sayılsın (BOM'da yok; test noktaları hariç)")
        self.dnp_without_pn.setToolTip("Netlist'te part_number alanı olmayan parçalar populated: true yazsa da DNP "
                                       "sayılır. Değişiklik netlist yeniden yüklenince uygulanır.")
        self.make_test_plan = QCheckBox("Test planı oluştur (test_plan.xlsx/csv ve sonuç ekranındaki sekme)")
        self.make_test_plan.setToolTip("Kapalıyken test planı üretilmez; önceki çalıştırmadan kalan test_plan dosyaları "
                                       "silinir. Planı kod üretir, modele ek çağrı yapılmaz.")
        self.bias_correction = QCheckBox("Hakem sapması düzeltmesi (sert/cömert hakem etkisini giderir, yalnız 3 model)")
        self.bias_min_blocks = _spin(1, 1000)
        self.debug_logging = QCheckBox("Hata ayıklama modu (ham istem ve netlist loga yazılır)")
        form.addRow("Ray adayı için entegre eşiği (>)", self.rail_ic_count)
        form.addRow("Blokta en fazla entegre", self.block_max_ics)
        form.addRow("Entegresiz en küçük blok (parça)", self.block_min_components)
        self.hub_min_nets.setToolTip("FPGA/işlemci gibi merkez entegreler kendi bloğuna alınır; çevre birimleri "
                                     "ayrı bloklara ayrılır. Merkez sayılmak için gereken en az sinyal net'i.")
        form.addRow("Merkez entegre: en az sinyal net'i", self.hub_min_nets)
        form.addRow("Merkez entegre: en az bağlı entegre", self.hub_min_ics)
        form.addRow("Yerel ray: en fazla beslenen parça", self.local_rail_max)
        form.addRow("Tartışmalı blok skor farkı", self.dispute_diff)
        form.addRow("Hakem oranı (kalanı kod doğrulama)", self.judge_ratio)
        form.addRow(self.bias_correction)
        form.addRow(self.dnp_without_pn)
        form.addRow(self.make_test_plan)
        form.addRow("Düzeltme için en az blok", self.bias_min_blocks)
        form.addRow("Token tahmini: karakter / token", self.chars_per_token)
        form.addRow("Çıktı tahmin katsayısı (ölçülür)", self.output_factor)
        form.addRow("Şema düzeltme turu (maks.)", self.max_correction)
        form.addRow("Başarısız blok yeniden deneme turu", self.retry_passes)
        form.addRow("İlk yeniden denemeden önce bekleme", self.retry_wait)
        form.addRow(self.debug_logging)

        weights = QGroupBox("Skor ağırlıkları")
        wform = QFormLayout(weights)
        self.weight_boxes: dict[str, QDoubleSpinBox] = {}
        for f in fields(ScoreWeights):
            box = _dspin(0.0, 100.0, 1.0, 1)
            box.valueChanged.connect(self._update_weight_sum)
            self.weight_boxes[f.name] = box
            wform.addRow(WEIGHT_LABELS[f.name], box)
        self.weight_sum = QLabel()
        wform.addRow("Toplam", self.weight_sum)

        outer.addWidget(general)
        outer.addWidget(weights)
        outer.addStretch(1)
        return w

    def _build_patterns(self) -> QWidget:
        w = QWidget()
        outer = QVBoxLayout(w)
        outer.addWidget(QLabel(
            "Her satıra bir desen (regex). Net adındaki hiyerarşi öneki ve büyük/küçük harf yok "
            "sayılır, desenler tam eşleşme için sabitlenir."
        ))
        suffix_form = QFormLayout()
        self.rail_suffix = QLineEdit()
        suffix_form.addRow("İzin verilen sonek", self.rail_suffix)
        outer.addLayout(suffix_form)
        self.pattern_edits: dict[str, QPlainTextEdit] = {}
        for f in fields(Patterns):
            if f.name == "rail_suffix":
                continue
            box = QGroupBox(PATTERN_LABELS[f.name])
            inner = QVBoxLayout(box)
            edit = QPlainTextEdit()
            edit.setFixedHeight(90)
            inner.addWidget(edit)
            self.pattern_edits[f.name] = edit
            outer.addWidget(box)
        outer.addStretch(1)
        return w

    def _build_review(self) -> QWidget:
        """Tasarım kontrolü (7. ekran) ayarları ve Excel'den soru listesi (kullanıcı kararları 2026-12-07/08)."""
        w = QWidget()
        outer = QVBoxLayout(w)
        box = QGroupBox("Kurallar")
        form = QFormLayout(box)
        self.review_prefixes = QLineEdit()
        self.review_prefixes.setToolTip("Ek-A refdes önekleri, virgülle ayrılmış (R, C, L, U, J, TP …).")
        self.review_digits = _spin(1, 6)
        self.review_digits.setToolTip("Refdes numarasının ilk N hanesi blok kodudur: TR450 → R450, R451; U48 → R487, R488.")
        self.review_derating = _dspin(1.0, 100.0, 5.0, 0, " %")
        self.review_ambient = _dspin(-55.0, 200.0, 5.0, 0, " °C")
        self.review_tp_ohm = _dspin(0.0, 1e7, 1000.0, 0, " Ω")
        self.review_critical = QPlainTextEdit()
        self.review_critical.setFixedHeight(90)
        self.review_critical.setToolTip("Her satıra bir desen (regex). Net adında sözcük başında aranır.")
        form.addRow("Ek-A refdes önekleri", self.review_prefixes)
        form.addRow("Blok kodu: numaranın ilk … hanesi", self.review_digits)
        form.addRow("Derating (anma değerinin en fazla)", self.review_derating)
        form.addRow("En yüksek ortam sıcaklığı", self.review_ambient)
        form.addRow("Test noktası seri direnci", self.review_tp_ohm)
        form.addRow("Kritik sinyal desenleri", self.review_critical)
        # Rapor dili (kullanıcı isteği, 2026-12-22): İngilizcede model cevapları ve PDF İngilizce, datasheet
        # alıntıları özgün metniyle; Türkçede önceki gibi (alıntılar Türkçeye çevrilir).
        self.review_language = QComboBox()
        self.review_language.addItem("English", "en")
        self.review_language.addItem("Türkçe", "tr")
        self.review_language.setToolTip("Tasarım kontrolü cevaplarının ve PDF raporunun dili. English: datasheet "
                                        "alıntıları özgün metniyle yazılır (çeviri yok). Türkçe: alıntılar modelle "
                                        "Türkçeye çevrilir. Excel soruları olduğu gibi kalır.")
        form.addRow("Rapor dili", self.review_language)
        self.review_feedback = QLineEdit()
        self.review_feedback.setPlaceholderText("ör. http://sunucu.sirket/kartai/geri-bildirim (boş: bağlantı yok)")
        self.review_feedback.setToolTip("PDF raporunda her bulgunun altına 'Doğru / Yanlış alarm' bağlantıları "
                                        "eklenir; tıklanınca bu şirket içi adrese kart, soru/uyumsuzluk kimliği, "
                                        "bulgu numarası, karar ve kullanıcı adı sorgu parametresi olarak gider.")
        form.addRow("Geri bildirim adresi", self.review_feedback)
        qbox = QGroupBox("Soru listesi (Excel; işareti kaldırılan soru sorulmaz)")
        qlay = QVBoxLayout(qbox)
        buttons = QHBoxLayout()
        load = QPushButton("Excel'den yükle…")
        load.setToolTip("Sütunlar: Kategori, Kontrol sorusu, Kritiklik (Hata/Yüksek, Tavsiye/Orta gibi: Hata veya Tavsiye + "
                        "Yüksek / Orta / Düşük), Nasıl doğrulanır, "
                        "İyi örnek, Kötü örnek, BRS Bağımlı Kurallar (Evet / Hayır; boş = Hayır). Sütun sırası önemli değil, başlık adıyla tanınır.")
        load.clicked.connect(lambda: self._choose_question_file())
        self.review_reload = QPushButton("Yeniden yükle")
        self.review_reload.setToolTip("Aynı Excel dosyasını yeniden okur (işaretler korunur).")
        self.review_reload.clicked.connect(lambda: self.load_question_file(self._review_file))
        template = QPushButton("Şablon Excel kaydet…")
        template.setToolTip("Sütun başlıkları, sorular ve taslak doğrulama yöntemi / örneklerle dolu şablon.")
        template.clicked.connect(lambda: self._choose_template_file())
        for b in (load, self.review_reload, template):
            buttons.addWidget(b)
        buttons.addStretch(1)
        qlay.addLayout(buttons)
        self.review_source = QLabel()
        self.review_source.setWordWrap(True)
        qlay.addWidget(self.review_source)
        self.review_table = QTableWidget(0, 6)
        self.review_table.setHorizontalHeaderLabels(["Kullan", "No", "Kategori", "Soru", "Kritiklik", "BRS"])
        self.review_table.verticalHeader().setVisible(False)
        self.review_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.review_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        head = self.review_table.horizontalHeader()
        for col in (0, 1, 2, 4, 5):
            head.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        head.setSectionResizeMode(3, QHeaderView.Stretch)
        self.review_table.setMinimumHeight(320)
        qlay.addWidget(self.review_table)
        check = QHBoxLayout()
        all_on = QPushButton("Tümünü işaretle")
        all_on.clicked.connect(lambda: self._check_all_questions(True))
        all_off = QPushButton("İşaretleri kaldır")
        all_off.clicked.connect(lambda: self._check_all_questions(False))
        check.addWidget(all_on)
        check.addWidget(all_off)
        check.addStretch(1)
        qlay.addLayout(check)
        outer.addWidget(box)
        outer.addWidget(qbox)
        outer.addStretch(1)
        self._review_questions: list[dict] = []
        self._review_file = ""
        self._review_loaded_at = ""
        return w

    def _question_states(self) -> dict[str, bool]:
        from ...question_sheet import question_key
        out = {}
        for row in range(self.review_table.rowCount()):
            item = self.review_table.item(row, 0)
            out[item.data(Qt.UserRole)] = item.checkState() == Qt.Checked
        return out if out or not self._review_questions else {
            question_key(q["question"]): True for q in self._review_questions}

    def _fill_question_table(self, unchecked: set[str]) -> None:
        from ...question_sheet import question_key
        qs = self._review_questions
        width = max(2, len(str(len(qs))))
        self.review_table.setRowCount(len(qs))
        for row, q in enumerate(qs):
            use = QTableWidgetItem()
            use.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            key = question_key(q.get("question", ""))
            use.setData(Qt.UserRole, key)
            use.setCheckState(Qt.Unchecked if key in unchecked else Qt.Checked)
            self.review_table.setItem(row, 0, use)
            tip = "\n\n".join(x for x in (
                f"Nasıl doğrulanır: {q['how_to_check']}" if q.get("how_to_check") else "",
                f"İyi örnek: {q['good_example']}" if q.get("good_example") else "",
                f"Kötü örnek: {q['bad_example']}" if q.get("bad_example") else "") if x)
            for col, text in enumerate((f"Q{row + 1:0{width}d}", q.get("category", ""), q.get("question", ""),
                                        q.get("criticality", ""), q.get("brs") or "Hayır"), start=1):
                item = QTableWidgetItem(text)
                item.setToolTip(tip or text)
                self.review_table.setItem(row, col, item)
        if not qs:
            self.review_source.setText("Soru listesi yüklenmedi. Tasarım kontrolü için 'Excel'den yükle…' ile listeyi "
                                       "yükleyin; 'Şablon Excel kaydet…' doldurulmuş bir şablon verir.")
        else:
            name = Path(self._review_file).name if self._review_file else "?"
            self.review_source.setText(f"{name} · {len(qs)} soru · yüklendi: {self._review_loaded_at or '?'}"
                                       " · Değişiklik Excel'den yapılır, sonra 'Yeniden yükle'. "
                                       "Ayarlar 'Kaydet' ile saklanır.")
        self.review_reload.setEnabled(bool(self._review_file))

    def _check_all_questions(self, on: bool) -> None:
        for row in range(self.review_table.rowCount()):
            self.review_table.item(row, 0).setCheckState(Qt.Checked if on else Qt.Unchecked)

    def _choose_question_file(self) -> None:
        start = str(Path(self._review_file).parent) if self._review_file else str(Path.home())
        path, _ = QFileDialog.getOpenFileName(self, "Soru listesi (Excel)", start, "Excel (*.xlsx);;Tüm dosyalar (*)")
        if path:
            self.load_question_file(path)

    def _choose_template_file(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Şablon Excel kaydet", str(Path.home() / "tasarim_kontrol_sorulari.xlsx"),
                                              "Excel (*.xlsx)")
        if path:
            self.save_question_template(path)

    def save_question_template(self, path) -> bool:
        from ...question_sheet import write_template
        try:
            write_template(path)
        except OSError as exc:
            QMessageBox.warning(self, "Şablon kaydedilemedi", f"{path}: {exc}")
            return False
        QMessageBox.information(self, "Şablon kaydedildi", f"{path}\n\nDoldurup 'Excel'den yükle…' ile yükleyin. "
                                "Doğrulama yöntemi ve örnekler taslaktır; kendi kurallarınıza göre düzeltin.")
        return True

    def load_question_file(self, path, quiet: bool = False) -> bool:
        """Excel'deki soru listesini okur; mevcut işaretler soru metniyle korunur, yeni sorular işaretli gelir."""
        from datetime import datetime
        from ...question_sheet import QuestionSheetError, compare_lists, read_question_sheet
        if not path:
            return False
        try:
            res = read_question_sheet(path)
        except QuestionSheetError as exc:
            if not quiet:
                QMessageBox.warning(self, "Soru listesi yüklenemedi", str(exc))
            return False
        except Exception as exc:  # noqa: BLE001 - bozuk dosya kullanıcıya gösterilir, uygulama çökmez
            if not quiet:
                QMessageBox.warning(self, "Soru listesi yüklenemedi", f"{Path(path).name}: {exc}")
            return False
        states = self._question_states()
        unchecked = {k for k, on in states.items() if not on}
        added, removed = compare_lists(self._review_questions, res.questions) if self._review_questions else ([], [])
        self._review_questions = res.questions
        self._review_file = str(path)
        self._review_loaded_at = datetime.now().strftime("%d.%m.%Y %H:%M")
        self._fill_question_table(unchecked)
        if not quiet:
            lines = [f"{len(res.questions)} soru yüklendi ({Path(path).name}"
                     + (f", sayfa '{res.sheet}'" if res.sheet else "") + ")."]
            if added:
                lines.append(f"Yeni ya da metni değişen ({len(added)}): " + "; ".join(x[:70] for x in added[:10])
                             + (" …" if len(added) > 10 else ""))
            if removed:
                lines.append(f"Listeden çıkan ({len(removed)}): " + "; ".join(x[:70] for x in removed[:10])
                             + (" …" if len(removed) > 10 else ""))
            if res.warnings:
                lines.append("Uyarılar:\n- " + "\n- ".join(res.warnings[:25])
                             + (f"\n… ve {len(res.warnings) - 25} uyarı daha" if len(res.warnings) > 25 else ""))
            lines.append("Saklamak için ayarları kaydedin.")
            QMessageBox.information(self, "Soru listesi", "\n\n".join(lines))
        return True

    def _load_review(self) -> None:
        r = self.config.design_review
        self.review_prefixes.setText(", ".join(r.refdes_prefixes))
        self.review_digits.setValue(r.block_number_digits)
        self.review_derating.setValue(r.derating_percent)
        self.review_ambient.setValue(r.max_ambient_c)
        self.review_tp_ohm.setValue(r.tp_series_ohm)
        self.review_critical.setPlainText("\n".join(r.critical_signals))
        k = self.review_language.findData("tr" if r.report_language == "tr" else "en")
        self.review_language.setCurrentIndex(max(0, k))
        self.review_feedback.setText(r.feedback_url)
        self._review_questions = [dict(q) for q in r.question_list]
        self._review_file = r.question_list_file
        self._review_loaded_at = r.question_list_loaded_at
        self._fill_question_table(set(r.unchecked_questions))

    def _store_review(self, cfg: AppConfig) -> None:
        import re
        r = cfg.design_review
        r.refdes_prefixes = [x.strip().upper() for x in re.split(r"[,;\s]+", self.review_prefixes.text()) if x.strip()]
        r.block_number_digits = self.review_digits.value()
        r.derating_percent = self.review_derating.value()
        r.max_ambient_c = self.review_ambient.value()
        r.tp_series_ohm = self.review_tp_ohm.value()
        r.critical_signals = [ln.strip() for ln in self.review_critical.toPlainText().splitlines() if ln.strip()]
        r.report_language = self.review_language.currentData() or "en"
        r.feedback_url = self.review_feedback.text().strip()
        r.question_list = [dict(q) for q in self._review_questions]
        r.question_list_file = self._review_file
        r.question_list_loaded_at = self._review_loaded_at
        r.unchecked_questions = sorted(k for k, on in self._question_states().items() if not on)

    def _update_weight_sum(self) -> None:
        total = sum(box.value() for box in self.weight_boxes.values())
        self.weight_sum.setText(f"{total:g} (skorlar bu toplama göre normalize edilir)")

    def load(self) -> None:
        cfg = self.config
        for m in cfg.models:
            self.model_forms[m.model_id].load(m)
        t = cfg.thresholds
        self.rail_ic_count.setValue(t.rail_ic_count)
        self.block_max_ics.setValue(t.block_max_ics)
        self.block_min_components.setValue(t.block_min_components)
        self.hub_min_nets.setValue(t.hub_min_nets)
        self.hub_min_ics.setValue(t.hub_min_ics)
        self.local_rail_max.setValue(t.local_rail_max)
        self.dispute_diff.setValue(t.dispute_score_diff)
        self.judge_ratio.setValue(t.judge_ratio)
        self.bias_correction.setChecked(t.judge_bias_correction)
        self.dnp_without_pn.setChecked(t.dnp_without_part_number)
        self.make_test_plan.setChecked(t.make_test_plan)
        self.bias_min_blocks.setValue(t.bias_min_blocks)
        self.chars_per_token.setValue(t.chars_per_token)
        self.output_factor.setValue(t.output_token_factor)
        self.max_correction.setValue(t.max_correction_rounds)
        self.retry_passes.setValue(t.failed_block_retry_passes)
        self.retry_wait.setValue(t.failed_block_retry_wait_s)
        self.debug_logging.setChecked(t.debug_logging)
        for name, box in self.weight_boxes.items():
            box.setValue(getattr(cfg.weights, name))
        self._update_weight_sum()
        self.rail_suffix.setText(cfg.patterns.rail_suffix)
        for name, edit in self.pattern_edits.items():
            edit.setPlainText("\n".join(getattr(cfg.patterns, name)))
        self._load_review()
        self.status.clear()

    def collect(self) -> AppConfig:
        """Form değerlerini yeni bir AppConfig'e yazar (kaydetmeden)."""
        cfg = AppConfig.from_dict(self.config.to_dict())
        for m in cfg.models:
            self.model_forms[m.model_id].store(m)
        t = cfg.thresholds
        t.rail_ic_count = self.rail_ic_count.value()
        t.block_max_ics = self.block_max_ics.value()
        t.block_min_components = self.block_min_components.value()
        t.hub_min_nets = self.hub_min_nets.value()
        t.hub_min_ics = self.hub_min_ics.value()
        t.local_rail_max = self.local_rail_max.value()
        t.dispute_score_diff = self.dispute_diff.value()
        t.judge_ratio = self.judge_ratio.value()
        t.dnp_without_part_number = self.dnp_without_pn.isChecked()
        t.judge_bias_correction = self.bias_correction.isChecked()
        t.make_test_plan = self.make_test_plan.isChecked()
        t.bias_min_blocks = self.bias_min_blocks.value()
        t.chars_per_token = self.chars_per_token.value()
        t.output_token_factor = self.output_factor.value()
        t.max_correction_rounds = self.max_correction.value()
        t.failed_block_retry_passes = self.retry_passes.value()
        t.failed_block_retry_wait_s = self.retry_wait.value()
        t.debug_logging = self.debug_logging.isChecked()
        for name, box in self.weight_boxes.items():
            setattr(cfg.weights, name, box.value())
        cfg.patterns.rail_suffix = self.rail_suffix.text().strip()
        for name, edit in self.pattern_edits.items():
            lines = [ln.strip() for ln in edit.toPlainText().splitlines() if ln.strip()]
            setattr(cfg.patterns, name, lines)
        self._store_review(cfg)
        return cfg

    def save(self) -> bool:
        new_cfg = self.collect()
        errors = validate_patterns(new_cfg.patterns)
        import re
        for frag in new_cfg.design_review.critical_signals:
            try:
                re.compile(frag)
            except re.error as exc:
                errors.append(f"Kritik sinyal deseni geçersiz: {frag!r} ({exc})")
        if sum(box.value() for box in self.weight_boxes.values()) <= 0:
            errors.append("Skor ağırlıklarının toplamı sıfırdan büyük olmalı.")
        if errors:
            QMessageBox.warning(self, "Ayarlar kaydedilmedi", "\n".join(errors))
            self._set_status("Kaydedilmedi: hatalı değerler var.", ok=False)
            return False

        # Mevcut nesneyi yerinde güncelle; diğer ekranlar aynı referansı kullanıyor.
        self.config.__dict__.update(new_cfg.__dict__)
        save_config(self.config)
        key_notes = []
        for model_id, form in self.model_forms.items():
            source = form.save_key_if_entered()
            if source == "session":
                key_notes.append(f"{model_id}: anahtar deposu yok, anahtar yalnızca bu oturumda tutuluyor")
        self._set_status("Kaydedildi." + (" " + "; ".join(key_notes) if key_notes else ""), ok=True)
        self.config_saved.emit()
        return True

    def _set_status(self, text: str, ok: bool) -> None:
        self.status.setObjectName("statusOk" if ok else "statusError")
        self.status.setStyleSheet("")  # objectName değişikliğinin stile yansıması için
        self.status.setText(text)


def _scroll(widget: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setWidget(widget)
    return area
