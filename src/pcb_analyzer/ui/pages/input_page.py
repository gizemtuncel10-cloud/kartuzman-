"""Ekran 2: Girdi seçimi ve yükleme özeti (SPEC 5 Adım 0, 9.2)."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLineEdit, QListWidget, QPushButton,
    QVBoxLayout, QWidget,
)

from ...config import AppConfig, save_config
from ..widgets import PageHeader, StageNotice, summary_label


class InputPage(QWidget):
    def __init__(self, config: AppConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.config = config
        layout = QVBoxLayout(self)
        layout.addWidget(PageHeader(
            "2. Girdi",
            "Netlist dosyasını ve datasheet JSON klasörünü seçin. Dosyalar yalnızca bu bilgisayarda "
            "okunur; içerik yalnızca analiz sırasında ayarlarda girdiğiniz şirket içi API'lere gider.",
        ))
        layout.addWidget(StageNotice(
            "Yükleme, tutarlılık kontrolü ve MPN eşleştirme Aşama 2'de bağlanacak. "
            "Şimdilik dosya seçimi kaydedilir."
        ))

        files = QGroupBox("Dosyalar")
        form = QFormLayout(files)
        self.netlist_path = QLineEdit(config.last_netlist_path)
        self.datasheet_dir = QLineEdit(config.last_datasheet_dir)
        self.output_dir = QLineEdit(config.output_dir)
        form.addRow("Netlist (netlist.json)", self._with_browse(self.netlist_path, self._browse_netlist))
        form.addRow("Datasheet klasörü", self._with_browse(self.datasheet_dir, self._browse_datasheets))
        form.addRow("Çıktı klasörü", self._with_browse(self.output_dir, self._browse_output))
        self.load_button = QPushButton("Yükle ve kontrol et")
        self.load_button.setEnabled(False)
        self.load_button.setToolTip("Aşama 2'de etkinleşecek.")
        form.addRow(self.load_button)
        layout.addWidget(files)

        summary = QGroupBox("Yükleme özeti")
        sform = QFormLayout(summary)
        self.component_count = summary_label()
        self.dnp_count = summary_label()
        self.net_count = summary_label()
        self.matched_count = summary_label()
        self.unmatched_count = summary_label()
        self.netlist_issue_count = summary_label()
        sform.addRow("Bileşen sayısı", self.component_count)
        sform.addRow("DNP (dizilmeyen) parça", self.dnp_count)
        sform.addRow("Net sayısı", self.net_count)
        sform.addRow("Eşleşen datasheet", self.matched_count)
        sform.addRow("Eşleşmeyen parça", self.unmatched_count)
        sform.addRow("Netlist tutarsızlığı", self.netlist_issue_count)
        layout.addWidget(summary)

        unmatched = QGroupBox("Datasheet'i bulunamayan parçalar")
        ulayout = QVBoxLayout(unmatched)
        self.unmatched_list = QListWidget()
        ulayout.addWidget(self.unmatched_list)
        layout.addWidget(unmatched, 1)

        for edit in (self.netlist_path, self.datasheet_dir, self.output_dir):
            edit.editingFinished.connect(self._remember_paths)

    @staticmethod
    def _with_browse(edit: QLineEdit, handler) -> QWidget:
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(edit, 1)
        button = QPushButton("Seç…")
        button.clicked.connect(handler)
        h.addWidget(button)
        return row

    def _start_dir(self, current: str) -> str:
        return str(Path(current).parent) if current else str(Path.home())

    def _browse_netlist(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Netlist seç", self._start_dir(self.netlist_path.text()), "JSON (*.json);;Tümü (*)"
        )
        if path:
            self.netlist_path.setText(path)
            self._remember_paths()

    def _browse_datasheets(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Datasheet klasörü seç", self.datasheet_dir.text())
        if path:
            self.datasheet_dir.setText(path)
            self._remember_paths()

    def _browse_output(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Çıktı klasörü seç", self.output_dir.text())
        if path:
            self.output_dir.setText(path)
            self._remember_paths()

    def _remember_paths(self) -> None:
        self.config.last_netlist_path = self.netlist_path.text().strip()
        self.config.last_datasheet_dir = self.datasheet_dir.text().strip()
        self.config.output_dir = self.output_dir.text().strip()
        save_config(self.config)
