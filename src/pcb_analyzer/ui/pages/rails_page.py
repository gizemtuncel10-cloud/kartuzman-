"""Ekran 3: Besleme ve ground onayı (SPEC 5 Adım 1, 9.3)."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QAbstractItemView, QGroupBox, QHBoxLayout, QHeaderView, QPushButton, QTableWidget,
    QVBoxLayout, QWidget,
)

from ...config import AppConfig
from ..widgets import PageHeader, StageNotice

RAIL_COLUMNS = [
    "Onay", "Net adı", "Entegre sayısı", "Bağlı IC pinleri", "Tür",
    "Gerilim (V)", "Tespit kaynağı", "Uyarı",
]
RAIL_TYPES = {
    "positive_supply": "Pozitif besleme",
    "negative_supply": "Negatif besleme",
    "ground": "Ground",
    "not_rail": "Ray değil",
}
GROUND_KINDS = {"analog": "Analog", "digital": "Dijital", "chassis": "Şasi", None: "-"}


def make_rail_table() -> QTableWidget:
    table = QTableWidget(0, len(RAIL_COLUMNS))
    table.setHorizontalHeaderLabels(RAIL_COLUMNS)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setSortingEnabled(True)
    header = table.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.Interactive)
    header.setSectionResizeMode(3, QHeaderView.Stretch)
    return table


class RailsPage(QWidget):
    def __init__(self, config: AppConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.config = config
        layout = QVBoxLayout(self)
        layout.addWidget(PageHeader(
            "3. Besleme ve ground onayı",
            "Hiçbir model çağrılmadan önce besleme ve ground net'lerini onaylayın. İşaretli satırlar "
            "'kullanıcı doğrulamış gerçek' olarak tüm modellere verilir. Tür ve gerilim düzenlenebilir; "
            "ground analog/dijital/şasi diye ayrılabilir.",
        ))
        layout.addWidget(StageNotice("Ray adaylarının tespiti ve bu tablonun doldurulması Aşama 3'te bağlanacak."))

        self.table = make_rail_table()
        layout.addWidget(self.table, 2)

        self.rejected_group = QGroupBox("Elenenler (bir entegrenin besleme/ground pinine bağlı, kurala uymayan net'ler)")
        self.rejected_group.setCheckable(True)
        self.rejected_group.setChecked(False)
        rlayout = QVBoxLayout(self.rejected_group)
        self.rejected_table = make_rail_table()
        rlayout.addWidget(self.rejected_table)
        self.rejected_table.setVisible(False)
        layout.addWidget(self.rejected_group, 0)
        self.rejected_group.toggled.connect(
            lambda on: (self.rejected_table.setVisible(on), layout.setStretchFactor(self.rejected_group, 1 if on else 0))
        )

        buttons = QHBoxLayout()
        self.add_net = QPushButton("Listede olmayan net ekle…")
        self.confirm = QPushButton("Rayları onayla")
        for b in (self.add_net, self.confirm):
            b.setEnabled(False)
            b.setToolTip("Aşama 3'te etkinleşecek.")
        buttons.addWidget(self.add_net)
        buttons.addStretch(1)
        buttons.addWidget(self.confirm)
        layout.addLayout(buttons)
