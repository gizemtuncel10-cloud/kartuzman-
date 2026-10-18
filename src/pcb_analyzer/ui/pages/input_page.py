"""Ekran 2: Girdi seçimi ve yükleme özeti (SPEC 5 Adım 0, 9.2)."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QListWidget, QPushButton, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout,
    QWidget,
)

from ...config import AppConfig, save_config
from ...loading import LoadedBoard, load_board
from ...netlist.classify import CATEGORY_LABELS
from ..state import AppState
from .. import theme
from ..widgets import PageHeader, summary_label
from ..workers import BackgroundTask

METHOD_LABELS = {"exact": "birebir", "base": "kök", "prefix": "önek (kontrol edin)"}
TYPE_SOURCE_LABELS = {"netlist": "netlist", "datasheet": "datasheet", "model": "yapay zekâ", None: "bilinmiyor"}


def _table(headers: list[str]) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.verticalHeader().setVisible(False)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    table.horizontalHeader().setStretchLastSection(True)
    return table


def _fill(table: QTableWidget, rows: list[list[str]]) -> None:
    table.setSortingEnabled(False)
    table.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            table.setItem(r, c, QTableWidgetItem(value if value is not None else "-"))
    # Verilen sırayı koru; kullanıcı başlığa tıklayarak sıralayabilir.
    table.horizontalHeader().setSortIndicator(-1, Qt.AscendingOrder)
    table.setSortingEnabled(True)


class InputPage(QWidget):
    def __init__(self, config: AppConfig, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.config = config
        self.state = state
        self._task: BackgroundTask | None = None
        layout = QVBoxLayout(self)
        layout.addWidget(PageHeader(
            "2. Girdi",
            "Netlist dosyasını ve datasheet JSON klasörünü seçin. Dosyalar yalnızca bu bilgisayarda "
            "okunur; içerik yalnızca analiz sırasında ayarlarda girdiğiniz şirket içi API'lere gider.",
        ))

        files = QGroupBox("Dosyalar")
        form = QFormLayout(files)
        self.netlist_path = QLineEdit(config.last_netlist_path)
        self.datasheet_dir = QLineEdit(config.last_datasheet_dir)
        self.output_dir = QLineEdit(config.output_dir)
        form.addRow("Netlist (JSON)", self._with_browse(self.netlist_path, self._browse_netlist))
        form.addRow("Datasheet klasörü", self._with_browse(self.datasheet_dir, self._browse_datasheets))
        form.addRow("Çıktı klasörü", self._with_browse(self.output_dir, self._browse_output))
        load_row = QHBoxLayout()
        self.load_button = theme.mark(QPushButton("Yükle ve kontrol et"))
        self.load_button.clicked.connect(self.start_load)
        self.load_status = QLabel()
        load_row.addWidget(self.load_button)
        load_row.addWidget(self.load_status, 1)
        self.infer_types = QPushButton("Eksik türleri yapay zekâyla tamamla")
        self.infer_types.setToolTip("Türü netlist'te ve datasheet'te olmayan parçaları seçili modele sorar. "
                                    "Modele yalnız parça numarası, açıklama ve üretici gider; bağlantı bilgisi gitmez.")
        self.infer_types.clicked.connect(self.start_type_inference)
        self.infer_model = QComboBox()
        self.infer_model.setToolTip("Tür tamamlamada kullanılacak model")
        load_row.addWidget(self.infer_model)
        load_row.addWidget(self.infer_types)
        self._infer_task: BackgroundTask | None = None
        form.addRow(load_row)
        layout.addWidget(files)

        summary = QGroupBox("Yükleme özeti")
        grid = QHBoxLayout(summary)
        left, right = QFormLayout(), QFormLayout()
        self.board_name = summary_label()
        self.component_count = summary_label()
        self.dnp_count = summary_label()
        self.net_count = summary_label()
        self.ic_count = summary_label()
        self.matched_count = summary_label()
        self.missing_count = summary_label()
        self.review_count = summary_label()
        self.untyped_count = summary_label()
        self.issue_count = summary_label()
        left.addRow("Kart", self.board_name)
        left.addRow("Bileşen", self.component_count)
        left.addRow("DNP (dizilmeyen)", self.dnp_count)
        left.addRow("Net / pin", self.net_count)
        left.addRow("Entegre", self.ic_count)
        right.addRow("Datasheet eşleşen", self.matched_count)
        right.addRow("Datasheet'i olmayan entegre", self.missing_count)
        right.addRow("Kontrol edilecek eşleşme", self.review_count)
        right.addRow("Netlist tutarsızlığı", self.issue_count)
        right.addRow("Türü bilinmeyen parça", self.untyped_count)
        grid.addLayout(left, 1)
        grid.addLayout(right, 1)
        layout.addWidget(summary)

        self.tabs = QTabWidget()
        self.missing_table = _table(["Refdes", "MPN", "Açıklama", "Sınıflandırma gerekçesi"])
        self.match_table = _table(["Refdes", "Netlist MPN", "Datasheet MPN", "Yöntem", "Dosya"])
        self.issue_table = _table(["Tür", "Açıklama"])
        self.warning_list = QListWidget()
        self.parts_table = _table(["Refdes", "Sınıf", "Tür", "Tür kaynağı", "MPN", "Değer", "Dizili", "Pin"])
        self.tabs.addTab(self.missing_table, "Datasheet'i olmayan entegreler")
        self.tabs.addTab(self.match_table, "Datasheet eşleşmeleri")
        self.tabs.addTab(self.issue_table, "Tutarsızlıklar")
        self.tabs.addTab(self.warning_list, "Dönüştürücü uyarıları")
        self.tabs.addTab(self.parts_table, "Tüm parçalar")
        layout.addWidget(self.tabs, 1)

        for edit in (self.netlist_path, self.datasheet_dir, self.output_dir):
            edit.editingFinished.connect(self._remember_paths)
        self.refresh_models()
        self.show_board(None)

    # --- dosya seçimi ---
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

    # --- yükleme ---
    def start_load(self) -> None:
        self._remember_paths()
        netlist = self.config.last_netlist_path
        ds_dir = self.config.last_datasheet_dir or None
        if not netlist:
            self._status("Önce netlist dosyasını seçin.", ok=False)
            return
        patterns = self.config.patterns
        self.load_button.setEnabled(False)
        self._status("Yükleniyor…", ok=True)
        task = BackgroundTask(lambda report, _token: load_board(netlist, ds_dir, patterns, report))
        task.signals.progress.connect(lambda done, total, msg: self._status(f"{msg} ({done}/{total})", ok=True))
        task.signals.finished.connect(self._on_loaded)
        task.signals.failed.connect(self._on_failed)
        self._task = task.start()

    def refresh_models(self) -> None:
        from ...llm import usable_models
        current = self.infer_model.currentData()
        self.infer_model.clear()
        for m in usable_models(self.config):
            self.infer_model.addItem(m.display_name, m.model_id)
        if current is not None and self.infer_model.findData(current) >= 0:
            self.infer_model.setCurrentIndex(self.infer_model.findData(current))
        self._update_infer_button()

    def _update_infer_button(self) -> None:
        from ...component_types import inference_requests
        board = self.state.board
        pending = len(inference_requests(board)) if board else 0
        has_model = self.infer_model.count() > 0
        self.infer_types.setEnabled(bool(pending and has_model) and self._infer_task is None)
        if not has_model:
            self.infer_types.setToolTip("Önce Ayarlar'da bir modelin adresini ve adını girin.")
        self.infer_types.setText(f"Eksik türleri yapay zekâyla tamamla ({pending})" if pending
                                 else "Eksik türleri yapay zekâyla tamamla")

    def start_type_inference(self) -> None:
        from ...component_types import run_type_inference
        from ...llm import make_client
        board = self.state.board
        model_id = self.infer_model.currentData()
        if board is None or model_id is None:
            return
        client = make_client(self.config.model(model_id), self.config)
        patterns = self.config.patterns
        self.infer_types.setEnabled(False)
        self._status("Türler yapay zekâya soruluyor…", ok=True)
        task = BackgroundTask(lambda report, token: run_type_inference(board, client, patterns,
                                                                       report=report, token=token))
        task.signals.progress.connect(lambda d, t, msg: self._status(msg, ok=True))
        task.signals.finished.connect(lambda out: self._on_types_done(board, out))
        task.signals.failed.connect(self._on_types_failed)
        self._infer_task = task.start()

    def _on_types_done(self, board: LoadedBoard, out) -> None:
        self._infer_task = None
        results, errors = out
        board.type_inference.extend(results)
        accepted = sum(r.accepted for r in results)
        rejected = len(results) - accepted
        # Sınıflandırma değişmiş olabilir: ray ve blok adımları yeniden hesaplanır.
        self.state.set_board(board)
        self.show_board(board)
        text = f"Tür tamamlama: {accepted} parça tamamlandı, {rejected} parça bilinmiyor olarak kaldı."
        if errors:
            text += f" {len(errors)} grup başarısız: {errors[0]}"
        self._status(text, ok=not errors)

    def _on_types_failed(self, message: str) -> None:
        self._infer_task = None
        self._update_infer_button()
        self._status(f"Tür tamamlama başarısız: {message}", ok=False)

    def _on_loaded(self, board: LoadedBoard) -> None:
        self.load_button.setEnabled(True)
        self.state.set_board(board)
        self.show_board(board)
        s = board.summary()
        note = " Kontrol edilmesi gereken noktalar var." if (s.netlist_issue_count or s.review_count or s.missing_ic_count) else ""
        self._status("Yüklendi." + note, ok=True)

    def _on_failed(self, message: str) -> None:
        self.load_button.setEnabled(True)
        self.state.set_board(None)
        self.show_board(None)
        self._status(f"Yüklenemedi: {message}", ok=False)

    def _status(self, text: str, ok: bool) -> None:
        self.load_status.setStyleSheet("" if ok else f"color: {theme.color('danger')};")
        self.load_status.setText(text)

    # --- gösterim ---
    def show_board(self, board: LoadedBoard | None) -> None:
        labels = [self.board_name, self.component_count, self.dnp_count, self.net_count, self.ic_count,
                  self.matched_count, self.missing_count, self.review_count, self.issue_count,
                  self.untyped_count]
        self._update_infer_button()
        if board is None:
            for label in labels:
                label.setText("-")
            for table in (self.missing_table, self.match_table, self.issue_table, self.parts_table):
                table.setRowCount(0)
            self.warning_list.clear()
            return

        nl, s = board.netlist, board.summary()
        self.board_name.setText(str(nl.board.get("name") or nl.source_file))
        self.component_count.setText(str(s.component_count))
        self.dnp_count.setText(str(s.dnp_count))
        self.net_count.setText(f"{s.net_count} / {s.pin_count}")
        self.ic_count.setText(str(s.ic_count))
        self.matched_count.setText(f"{s.matched_count} (klasörde {s.datasheet_files} dosya, {s.unused_datasheet_count} kullanılmadı)")
        self.missing_count.setText(str(s.missing_ic_count))
        self.review_count.setText(str(s.review_count))
        self.untyped_count.setText(f"{s.untyped_count} (yapay zekâ ile tamamlanacak)" if s.untyped_count else "0")
        self.issue_count.setText(f"{s.netlist_issue_count} netlist, {s.datasheet_issue_count} datasheet")

        comps = nl.components
        _fill(self.missing_table, [
            [r, comps[r].mpn, comps[r].description, board.classes[r].reason] for r in board.missing_ics()
        ])
        match_rows = []
        for refdes, m in board.matches.items():
            if m.status != "found":
                continue
            method = METHOD_LABELS.get(m.method, m.method)
            if m.ambiguous:
                method += f", {len(m.candidates)} aday"
            match_rows.append([refdes, comps[refdes].mpn, m.datasheet.key_mpn, method, m.datasheet.path.name])
        match_rows.sort(key=lambda row: (0 if "kontrol" in row[3] or "aday" in row[3] else 1, row[0]))
        _fill(self.match_table, match_rows)
        issue_rows = [[i.kind, i.message] for i in nl.issues]
        issue_rows += [[f"datasheet: {i.kind}", f"{i.file}: {i.message}" if i.file else i.message]
                       for i in board.datasheets.issues]
        issue_rows += [["kullanılmayan datasheet", f"{d.path.name} ({d.key_mpn}) hiçbir parçayla eşleşmedi"]
                       for d in board.unused_datasheets]
        _fill(self.issue_table, issue_rows)
        self.warning_list.clear()
        self.warning_list.addItems(nl.warnings or ["(uyarı yok)"])
        _fill(self.parts_table, [
            [c.refdes, CATEGORY_LABELS[board.category(c.refdes)], c.type,
             TYPE_SOURCE_LABELS.get(c.type_source, c.type_source), c.mpn,
             (c.value + (" (MPN'den)" if c.value_source == "mpn" else "")) if c.value else None,
             "evet" if c.populated else "hayır (DNP)", str(len(c.pins))]
            for c in comps.values()
        ])
