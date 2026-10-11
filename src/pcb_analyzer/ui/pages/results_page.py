"""Ekran 6: Sonuç (SPEC 5 Adım 5-8, 9.6)."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QListWidget, QPushButton, QTableWidget,
    QTabWidget, QTextBrowser, QVBoxLayout, QWidget,
)

from ...config import AppConfig
from ..widgets import PageHeader, StageNotice, summary_label

SCORE_COLUMNS = [
    "Blok", "model1", "model2", "model3", "Kod doğrulama", "Kazanan", "Tartışmalı",
]
OUTPUT_FILES = [
    "model1.json", "model2.json", "model3.json", "merged_best.json",
    "scoring_log.md", "scoring_log.json",
]


class ResultsPage(QWidget):
    def __init__(self, config: AppConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.config = config
        layout = QVBoxLayout(self)
        layout.addWidget(PageHeader(
            "6. Sonuç",
            "Blok skorları, tartışmalı bloklar ve kazanan. Birleştirilmiş JSON ile tek model "
            "kazananı arasındaki farka bakarak hangisine güveneceğinize siz karar verin.",
        ))
        layout.addWidget(StageNotice("Sonuçlar Aşama 8-10'da bağlanacak."))

        decision = QGroupBox("Karar")
        form = QFormLayout(decision)
        self.overall_winner = summary_label()
        self.merged_score = summary_label()
        self.best_single_score = summary_label()
        self.score_diff = summary_label()
        form.addRow("Genel kazanan (tüm JSON)", self.overall_winner)
        form.addRow("Birleştirilmiş JSON skoru", self.merged_score)
        form.addRow("Tek model kazananı skoru", self.best_single_score)
        form.addRow("Fark", self.score_diff)
        layout.addWidget(decision)

        tabs = QTabWidget()
        self.score_table = QTableWidget(0, len(SCORE_COLUMNS))
        self.score_table.setHorizontalHeaderLabels(SCORE_COLUMNS)
        self.score_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.score_table.setSortingEnabled(True)
        tabs.addTab(self.score_table, "Skor tablosu")
        self.disputed_list = QListWidget()
        tabs.addTab(self.disputed_list, "Tartışmalı bloklar")
        self.log_browser = QTextBrowser()
        self.log_browser.setPlaceholderText("scoring_log.md burada görüntülenecek.")
        tabs.addTab(self.log_browser, "Skor logu")
        self.summary_browser = QTextBrowser()
        tabs.addTab(self.summary_browser, "Kart özeti")
        layout.addWidget(tabs, 1)

        buttons = QHBoxLayout()
        self.open_folder = QPushButton("Çıktı klasörünü aç")
        self.export_button = QPushButton("Dışa aktar…")
        for b in (self.open_folder, self.export_button):
            b.setEnabled(False)
            b.setToolTip("Aşama 10'da etkinleşecek. Dosyalar: " + ", ".join(OUTPUT_FILES))
        buttons.addStretch(1)
        buttons.addWidget(self.open_folder)
        buttons.addWidget(self.export_button)
        layout.addLayout(buttons)
