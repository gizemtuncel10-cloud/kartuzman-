"""Ekran 5: Çalıştırma (SPEC 5 Adım 4-9, 9.5)."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QPlainTextEdit,
    QProgressBar, QPushButton, QTableWidget, QVBoxLayout, QWidget,
)

from ...config import AppConfig
from ..widgets import PageHeader, StageNotice

TOKEN_COLUMNS = ["Model", "Tahmini girdi", "Gerçek girdi", "Gerçek çıktı", "Çağrı sayısı"]


class RunPage(QWidget):
    def __init__(self, config: AppConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.config = config
        layout = QVBoxLayout(self)
        layout.addWidget(PageHeader(
            "5. Çalıştırma",
            "Çalışacak modelleri seçin (2 veya 3). 2 model seçilirse üçüncü model hiç çağrılmaz. "
            "İlerleme diske kaydedilir; uygulama kapanırsa kaldığı yerden devam edilir.",
        ))
        layout.addWidget(StageNotice("Üretim, skorlama ve birleştirme Aşama 7-9'da bağlanacak."))

        select = QGroupBox("Modeller")
        slayout = QVBoxLayout(select)
        self.model_checks: dict[str, QCheckBox] = {}
        row = QHBoxLayout()
        for m in config.models:
            box = QCheckBox()
            box.toggled.connect(self._update_mode)
            self.model_checks[m.model_id] = box
            row.addWidget(box)
        row.addStretch(1)
        slayout.addLayout(row)
        self.mode_label = QLabel()
        slayout.addWidget(self.mode_label)
        layout.addWidget(select)

        progress = QGroupBox("İlerleme")
        grid = QGridLayout(progress)
        self.stage_label = QLabel("Bekliyor")
        grid.addWidget(QLabel("Aşama:"), 0, 0)
        grid.addWidget(self.stage_label, 0, 1)
        self.model_bars: dict[str, QProgressBar] = {}
        for i, m in enumerate(config.models, start=1):
            bar = QProgressBar()
            bar.setRange(0, 1)
            bar.setValue(0)
            bar.setFormat("Başlamadı")  # çalışma başlayınca "%v / %m blok" olur
            self.model_bars[m.model_id] = bar
            grid.addWidget(QLabel(m.model_id), i, 0)
            grid.addWidget(bar, i, 1)
        layout.addWidget(progress)

        self.token_table = QTableWidget(0, len(TOKEN_COLUMNS))
        self.token_table.setHorizontalHeaderLabels(TOKEN_COLUMNS)
        self.token_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.token_table.setMaximumHeight(140)
        layout.addWidget(self.token_table)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setPlaceholderText("Çalışma günlüğü burada görünecek.")
        layout.addWidget(self.log_view, 1)

        buttons = QHBoxLayout()
        self.start_button = QPushButton("Başlat")
        self.resume_button = QPushButton("Kaldığı yerden devam et")
        self.cancel_button = QPushButton("İptal")
        for b in (self.start_button, self.resume_button, self.cancel_button):
            b.setEnabled(False)
            b.setToolTip("Aşama 7'de etkinleşecek.")
        buttons.addStretch(1)
        buttons.addWidget(self.resume_button)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.start_button)
        layout.addLayout(buttons)

        self.refresh_models()

    def refresh_models(self) -> None:
        for m in self.config.models:
            box = self.model_checks[m.model_id]
            box.blockSignals(True)
            box.setText(m.display_name if m.display_name == m.model_id else f"{m.display_name} ({m.model_id})")
            box.setEnabled(m.enabled)
            box.setChecked(m.enabled)
            if not m.enabled:
                box.setToolTip("Ayarlarda kullanım dışı.")
            box.blockSignals(False)
        self._update_mode()

    def selected_models(self) -> list[str]:
        return [mid for mid, box in self.model_checks.items() if box.isChecked()]

    def _update_mode(self) -> None:
        n = len(self.selected_models())
        if n == 3:
            text = "Mod: 3 model. Her model diğer ikisini skorlar."
        elif n == 2:
            text = "Mod: 2 model. Modeller birbirini skorlar; skorlar düşük güvenli işaretlenir."
        else:
            text = "En az 2 model seçmelisiniz."
        self.mode_label.setText(text)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt adı
        self.refresh_models()
        super().showEvent(event)
