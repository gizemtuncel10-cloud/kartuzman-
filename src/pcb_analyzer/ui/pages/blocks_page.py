"""Ekran 4: Blok önizleme (SPEC 5 Adım 2, 9.4)."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QFormLayout, QGroupBox, QHeaderView, QSplitter, QTreeWidget, QVBoxLayout, QWidget,
)
from PySide6.QtCore import Qt

from ...config import AppConfig
from ..widgets import PageHeader, StageNotice, summary_label

BLOCK_COLUMNS = ["Blok / bileşen", "Bileşen sayısı", "Tahmini token", "Raylar", "Girdi / çıktı / kontrol net'i"]


class BlocksPage(QWidget):
    def __init__(self, config: AppConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.config = config
        layout = QVBoxLayout(self)
        layout.addWidget(PageHeader(
            "4. Blok önizleme",
            "Bloklar kodla, onaylanan raylar çıkarılarak bağlantı grafiğinden ayrılır. Modeller blok "
            "sınırlarını değiştirmez. Blok sınırlarını mühendis gözüyle kontrol edin.",
        ))
        layout.addWidget(StageNotice("Blok ayırma ve token tahmini Aşama 4'te bağlanacak."))

        splitter = QSplitter(Qt.Horizontal)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(BLOCK_COLUMNS))
        self.tree.setHeaderLabels(BLOCK_COLUMNS)
        self.tree.header().setSectionResizeMode(QHeaderView.ResizeToContents)
        splitter.addWidget(self.tree)

        detail = QGroupBox("Bütçe")
        form = QFormLayout(detail)
        self.block_count = summary_label()
        self.smallest_window = summary_label()
        self.block_budget = summary_label()
        self.largest_block = summary_label()
        form.addRow("Blok sayısı", self.block_count)
        form.addRow("En küçük model penceresi", self.smallest_window)
        form.addRow("Blok girdi bütçesi", self.block_budget)
        form.addRow("En büyük blok", self.largest_block)
        side = QWidget()
        side_layout = QVBoxLayout(side)
        side_layout.addWidget(detail)
        side_layout.addStretch(1)
        splitter.addWidget(side)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)
        layout.addWidget(splitter, 1)

    def refresh_budget(self) -> None:
        """Ayarlardan bütçe bilgisini günceller (bloklar olmasa da gösterilebilir)."""
        active = [m for m in self.config.models if m.enabled]
        if not active:
            self.smallest_window.setText("Etkin model yok")
            self.block_budget.setText("-")
            return
        smallest = min(active, key=lambda m: m.context_window)
        budget = int(smallest.context_window * smallest.input_budget_ratio)
        self.smallest_window.setText(f"{smallest.context_window:,} token ({smallest.display_name})".replace(",", "."))
        self.block_budget.setText(f"{budget:,} token".replace(",", "."))

    def showEvent(self, event) -> None:  # noqa: N802 - Qt adı
        self.refresh_budget()
        super().showEvent(event)
