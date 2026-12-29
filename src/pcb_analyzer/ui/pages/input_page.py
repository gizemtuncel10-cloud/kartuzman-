"""Ekran 2: Girdi seçimi ve yükleme özeti (SPEC 5 Adım 0, 9.2)."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QListWidget, QPushButton, QSizePolicy, QStyledItemDelegate, QTableWidget, QTableWidgetItem,
    QTabWidget, QVBoxLayout, QWidget,
)

from ...config import AppConfig, save_config
from ...loading import LoadedBoard, load_board
from ...netlist.classify import CATEGORY_LABELS
from ..state import AppState
from .. import theme
from ..widgets import PageHeader, summary_label
from ..workers import BackgroundTask

METHOD_LABELS = {"exact": "birebir", "base": "kök", "prefix": "önek (kontrol edin)",
                 "file_suffix": "dosya adından (kontrol edin)"}
TYPE_SOURCE_LABELS = {"netlist": "netlist", "datasheet": "datasheet", "description": "açıklama kuralı",
                      "model": "yapay zekâ", "user": "kullanıcı",
                      None: "bilinmiyor"}
CONF_LABELS = {"low": "düşük", "medium": "orta", "high": "yüksek"}
# Tür tablosu sütunları
TC_APPLY, TC_REF, TC_MPN, TC_DESC, TC_CURRENT, TC_SUGGEST, TC_TYPE, TC_REASON = range(8)
# Tüm parçalar tablosu sütunları (Sınıf ve Tür düzenlenebilir)
PC_REF, PC_CLASS, PC_TYPE, PC_TYPE_SRC, PC_MPN, PC_DESC, PC_VALUE, PC_POP, PC_PINS = range(9)
PART_HEADERS = ["Refdes", "Sınıf", "Tür", "Tür kaynağı", "MPN", "Açıklama", "Değer", "Dizili", "Pin"]
AUTO_CLASS = "Otomatik (kurallara göre)"
USER_CLASS_KEYS = ("ic", "passive", "discrete", "connector", "test_point")
_CLASS_BY_LABEL = {CATEGORY_LABELS[k]: k for k in USER_CLASS_KEYS}
_KEEP = object()          # bekleyen düzenlemede "sınıf değişmedi"
CATEGORY_HINT_LABELS = {"ic": "entegre", "passive": "pasif", "discrete": "ayrık", "connector": "konnektör",
                        "test_point": "test noktası", "mechanical": "mekanik"}


class _PartsDelegate(QStyledItemDelegate):
    """Tüm parçalar tablosu: Sınıf sütununda seçim kutusu, Tür sütununda yazılabilir seçim kutusu."""

    def __init__(self, vocab: list[str], parent=None) -> None:
        super().__init__(parent)
        self.vocab = vocab

    def createEditor(self, parent, option, index):  # noqa: N802 - Qt adı
        combo = QComboBox(parent)
        if index.column() == PC_CLASS:
            combo.addItems([AUTO_CLASS] + [CATEGORY_LABELS[k] for k in USER_CLASS_KEYS])
        else:
            combo.setEditable(True)
            combo.addItems([""] + self.vocab)
        return combo

    def setEditorData(self, editor, index):  # noqa: N802
        text = str(index.data(Qt.EditRole) or "")
        if index.column() == PC_CLASS:
            text = text.removesuffix(" (elle)")
        editor.setCurrentText("" if text == "-" else text)

    def setModelData(self, editor, model, index):  # noqa: N802
        model.setData(index, editor.currentText().strip(), Qt.EditRole)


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
            "Kartın kaynak dosyalarını (ODB++, BOM, KiCad, Altium, Mentor, EDIF…) ya da hazır netlist.json'u ve "
            "datasheet JSON klasörünü seçin. Netlist bu bilgisayarda üretilir; dosyalar yalnızca bu bilgisayarda "
            "okunur, içerik yalnızca analiz sırasında ayarlarda girdiğiniz şirket içi API'lere gider.",
        ))

        files = QGroupBox("Dosyalar")
        form = QFormLayout(files)
        self.netlist_path = QLineEdit(config.last_netlist_path)
        self.datasheet_dir = QLineEdit(config.last_datasheet_dir)
        self.output_dir = QLineEdit(config.output_dir)
        # Netlist kaynağı (kullanıcı isteği, 2026-12-27): kaynak dosyalardan üret (varsayılan) ya da hazır JSON.
        self.source_mode = QComboBox()
        self.source_mode.addItem("Kaynak dosyalardan üret (ODB++, BOM, KiCad, Altium, Mentor, EDIF…)", "generate")
        self.source_mode.addItem("Hazır netlist.json seç", "file")
        self.source_mode.setCurrentIndex(max(0, self.source_mode.findData(config.netlist_source)))
        self.source_mode.currentIndexChanged.connect(self._source_mode_changed)
        form.addRow("Netlist", self.source_mode)
        self.source_paths = QLineEdit("; ".join(config.last_source_paths))
        self.source_paths.setPlaceholderText("Dosyalar ya da klasör (ör. kart.tgz; kart_bom_filled.xlsx)")
        self.source_paths.setToolTip("Birden çok dosya ';' ile ayrılır. Netlist çıktı klasörüne "
                                     "netlist_<kart>.json olarak yazılır ve yüklenir.")
        src_row = QWidget()
        sh = QHBoxLayout(src_row)
        sh.setContentsMargins(0, 0, 0, 0)
        sh.addWidget(self.source_paths, 1)
        pick_files = QPushButton("Dosya seç…")
        pick_files.clicked.connect(self._browse_sources)
        pick_dir = QPushButton("Klasör seç…")
        pick_dir.clicked.connect(self._browse_source_dir)
        sh.addWidget(pick_files)
        sh.addWidget(pick_dir)
        self._source_row = src_row
        form.addRow("Kaynak dosyalar", src_row)
        self._netlist_row = self._with_browse(self.netlist_path, self._browse_netlist)
        form.addRow("Netlist (JSON)", self._netlist_row)
        self._form = form
        form.addRow("Datasheet klasörü", self._with_browse(self.datasheet_dir, self._browse_datasheets))
        form.addRow("Çıktı klasörü", self._with_browse(self.output_dir, self._browse_output))
        load_row = QHBoxLayout()
        self.load_button = theme.mark(QPushButton("Yükle ve kontrol et"))
        self.load_button.clicked.connect(self.start_load)
        # Durum metni uzun olabilir (model hataları): ayrı satırda, satır kaydırarak gösterilir; aksi halde
        # pencere genişler ve düğmeler ekran dışına itilir.
        self.load_status = QLabel()
        self.load_status.setWordWrap(True)
        self.load_status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.load_status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        load_row.addWidget(self.load_button)
        load_row.addStretch(1)
        self.infer_types = QPushButton("Eksik türler için yapay zekâya sor")
        self.infer_types.setToolTip("Türü netlist'te ve datasheet'te olmayan parçaları seçili modele sorar; modele "
                                    "yalnız açıklama (esas alınır), parça numarası ve üretici gider, bağlantı bilgisi "
                                    "gitmez. Öneriler hemen uygulanmaz: tabloda işaretleyip 'Seçilenleri uygula'.")
        self.infer_types.clicked.connect(self.start_type_inference)
        self.infer_model = QComboBox()
        self.infer_model.setToolTip("Tür tamamlamada ve netlist üretilirken değeri bulunamayan pasiflerde kullanılacak model")
        load_row.addWidget(self.infer_model)
        load_row.addWidget(self.infer_types)
        self._infer_task: BackgroundTask | None = None
        form.addRow(load_row)
        form.addRow(self.load_status)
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
        self.missing_table = QTableWidget(0, 8)
        self.missing_table.setHorizontalHeaderLabels(
            ["Uygula", "Refdes", "MPN", "Açıklama", "Şu anki tür", "Yapay zekâ önerisi", "Tür (seç veya yaz)",
             "Sınıflandırma gerekçesi"])
        self.missing_table.verticalHeader().setVisible(False)
        self.missing_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.missing_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.missing_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.missing_table.horizontalHeader().setStretchLastSection(True)
        self.missing_table.verticalHeader().setDefaultSectionSize(36)
        # İşaret kutusuna elle tıklanınca da düğmeler güncellensin (yalnız tür kutusu değil).
        self.missing_table.itemChanged.connect(
            lambda item: self._update_type_buttons() if item.column() == TC_APPLY else None)
        self._suggestions: dict = {}           # refdes -> TypeInference (geçerli öneriler)
        self._type_rows: list[str] = []
        missing_tab = QWidget()
        mt = QVBoxLayout(missing_tab)
        mt.setContentsMargins(0, 6, 0, 0)
        hint = QLabel("Türü yazmak için 'Tür' hücresine 'direnç', 'kondansatör', 'Resistor', 'Op-Amp'… yazın ya da "
                      "listeden seçin; satır kendiliğinden işaretlenir. Yapay zekâ önerileri işaretlenmeden uygulanmaz: "
                      "'Tümünü seç' ile hepsini işaretleyip beğenmediklerinizi çıkarabilirsiniz. Datasheet'i olan "
                      "parçalar bu listede yoktur; türleri datasheet'ten kendiliğinden gelir.")
        hint.setWordWrap(True)
        hint.setObjectName("pageDescription")
        mt.addWidget(hint)
        mt.addWidget(self.missing_table, 1)
        type_buttons = QHBoxLayout()
        self.check_suggestions = QPushButton("Önerileri işaretle")
        self.check_suggestions.setToolTip("Yapay zekânın önerdiği tüm satırları işaretler (uygulamaz).")
        self.check_suggestions.clicked.connect(self.mark_suggestions)
        self.select_all_types = QPushButton("Tümünü seç")
        self.select_all_types.setToolTip("Tür hücresi dolu (öneri gelmiş veya yazılmış) tüm satırları işaretler; "
                                         "beğenmediklerinizin işaretini kaldırıp 'Seçilenleri uygula'ya basın.")
        self.select_all_types.clicked.connect(self.select_all_type_rows)
        self.clear_type_selection = QPushButton("Seçimi kaldır")
        self.clear_type_selection.clicked.connect(self.clear_type_rows)
        self.apply_types_button = theme.mark(QPushButton("Seçilenleri uygula"))
        self.apply_types_button.clicked.connect(lambda: self.apply_selected_types())
        self.type_status = QLabel()
        self.type_status.setWordWrap(True)
        self.type_status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        type_buttons.addWidget(self.type_status, 1)
        type_buttons.addWidget(self.select_all_types)
        type_buttons.addWidget(self.clear_type_selection)
        type_buttons.addWidget(self.check_suggestions)
        type_buttons.addWidget(self.apply_types_button)
        mt.addLayout(type_buttons)
        self.match_table = _table(["Refdes", "Netlist MPN", "Datasheet MPN", "Yöntem", "Dosya"])
        self.issue_table = _table(["Tür", "Açıklama"])
        self.warning_list = QListWidget()
        self.parts_table = _table(PART_HEADERS)
        from ...component_types import TYPE_VOCABULARY, UNKNOWN
        self.parts_table.setItemDelegate(_PartsDelegate([t for t in TYPE_VOCABULARY if t != UNKNOWN],
                                                        self.parts_table))
        self.parts_table.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.SelectedClicked
                                         | QAbstractItemView.EditKeyPressed)
        self.parts_table.verticalHeader().setDefaultSectionSize(30)
        self.parts_table.itemChanged.connect(self._part_edited)
        self._part_edits: dict[str, dict] = {}      # refdes -> {"type": str|None, "category": key|None|_KEEP}
        self._filling_parts = False
        parts_tab = QWidget()
        pt = QVBoxLayout(parts_tab)
        pt.setContentsMargins(0, 6, 0, 0)
        parts_hint = QLabel("Sınıf ve Tür hücrelerine çift tıklayıp değiştirin; değişen hücreler renkli görünür ve "
                            "'Değişiklikleri uygula' ile uygulanır. Sınıf: entegre/pasif/ayrık/konnektör/test "
                            "noktası (ray sayımı ve blok ayırma buna göre yapılır); 'Otomatik' tür ve önek "
                            "kurallarına döner. Elle seçilen sınıf her kuralın önündedir.")
        parts_hint.setWordWrap(True)
        parts_hint.setObjectName("pageDescription")
        pt.addWidget(parts_hint)
        self.parts_filter = QLineEdit()
        self.parts_filter.setPlaceholderText("Ara: refdes, sınıf, tür, MPN, açıklama…")
        self.parts_filter.setClearButtonEnabled(True)
        self.parts_filter.textChanged.connect(self._filter_parts)
        pt.addWidget(self.parts_filter)
        pt.addWidget(self.parts_table, 1)
        part_buttons = QHBoxLayout()
        self.parts_status = QLabel()
        self.parts_status.setWordWrap(True)
        self.parts_status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.discard_parts_button = QPushButton("Değişiklikleri at")
        self.discard_parts_button.clicked.connect(self.discard_part_edits)
        self.apply_parts_button = theme.mark(QPushButton("Değişiklikleri uygula"))
        self.apply_parts_button.clicked.connect(lambda: self.apply_part_edits())
        part_buttons.addWidget(self.parts_status, 1)
        part_buttons.addWidget(self.discard_parts_button)
        part_buttons.addWidget(self.apply_parts_button)
        pt.addLayout(part_buttons)
        self.tabs.addTab(missing_tab, "Datasheet'siz entegreler ve türü eksik parçalar")
        self.tabs.addTab(self.match_table, "Datasheet eşleşmeleri")
        self.tabs.addTab(self.issue_table, "Tutarsızlıklar")
        self.tabs.addTab(self.warning_list, "Dönüştürücü uyarıları")
        self.tabs.addTab(parts_tab, "Tüm parçalar")
        layout.addWidget(self.tabs, 1)

        for edit in (self.netlist_path, self.datasheet_dir, self.output_dir, self.source_paths):
            edit.editingFinished.connect(self._remember_paths)
        self._source_mode_changed()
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

    def generate_mode(self) -> bool:
        return self.source_mode.currentData() == "generate"

    def _source_mode_changed(self, *_args) -> None:
        gen = self.generate_mode()
        self._form.setRowVisible(self._source_row, gen)
        self._form.setRowVisible(self._netlist_row, not gen)
        self.load_button.setText("Netlist üret, yükle ve kontrol et" if gen else "Yükle ve kontrol et")
        self._remember_paths()

    def source_list(self) -> list[str]:
        return [p.strip().strip('"') for p in self.source_paths.text().split(";") if p.strip().strip('"')]

    def _browse_sources(self) -> None:
        current = self.source_list()
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Kaynak dosyaları seç", self._start_dir(current[0] if current else ""),
            "Kart dosyaları (*.tgz *.tar *.gz *.zip *.xlsx *.xlsm *.xls *.csv *.bom *.net *.txt *.edf *.edif "
            "*.kicad_pcb *.kicad_sch *.PcbDoc *.SchDoc *.PrjPcb *.pro *.kyn *.hkp *.asc *.cmp);;Tümü (*)")
        if paths:
            self._set_sources(paths)

    def _set_sources(self, paths: list[str]) -> None:
        """Yalnız BOM seçildiyse önceki ODB++/kart seçimine eklenir (eskiden onu siliyordu), yoksa seçimi değiştirir."""
        from ...netlist_gen import is_bom
        if all(is_bom(p) for p in paths):
            paths = [p for p in self.source_list() if not is_bom(p)] + list(paths)
        self.source_paths.setText("; ".join(paths))
        self._remember_paths()

    def _ask_bom(self) -> str:
        path, _ = QFileDialog.getOpenFileName(
            self, "ODB++ için BOM dosyasını seçin (parça no, üretici ve pin adları BOM'dan gelir)",
            self._start_dir(self.source_list()[0]), "BOM (*.xlsx *.xls *.csv *.bom);;Tümü (*)")
        return path

    def _browse_source_dir(self) -> None:
        current = self.source_list()
        path = QFileDialog.getExistingDirectory(self, "Kaynak klasörü seç (ODB++ klasörü ya da kart dosyaları)",
                                                self._start_dir(current[0] if current else ""))
        if path:
            self.source_paths.setText(path)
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
            self.check_output_dir()

    def check_output_dir(self) -> str | None:
        """Seçilen çıktı klasörüne yazılabildiğini dener; yazılamıyorsa durum satırında Türkçe açıklama gösterir."""
        from ...outdir import check_writable
        path = self.output_dir.text().strip()
        problem = check_writable(path) if path else None
        if problem:
            self.load_status.setText(problem)
        return problem

    def _remember_paths(self) -> None:
        self.config.last_netlist_path = self.netlist_path.text().strip()
        self.config.last_datasheet_dir = self.datasheet_dir.text().strip()
        self.config.output_dir = self.output_dir.text().strip()
        if hasattr(self, "source_mode"):
            self.config.netlist_source = self.source_mode.currentData() or "generate"
            self.config.last_source_paths = self.source_list()
        save_config(self.config)

    # --- yükleme ---
    def start_load(self) -> None:
        self._remember_paths()
        netlist = self.config.last_netlist_path
        ds_dir = self.config.last_datasheet_dir or None
        sources = self.source_list() if self.generate_mode() else []
        if self.generate_mode():
            if not sources:
                self._status("Önce kartın kaynak dosyalarını ya da klasörünü seçin.", ok=False)
                return
            missing = [p for p in sources if not Path(p).exists()]
            if missing:
                self._status(f"Kaynak bulunamadı: {'; '.join(missing)}", ok=False)
                return
            out_dir = self.config.output_dir
            if not out_dir:
                self._status("Önce çıktı klasörünü seçin (üretilen netlist oraya yazılır).", ok=False)
                return
            if self.check_output_dir():
                return
            from ...netlist_gen import missing_bom
            if missing_bom(sources):              # schematic-ai'deki gibi: ODB++ var, BOM yok → sor
                bom = self._ask_bom()
                if bom:
                    sources.append(bom)
                    self.source_paths.setText("; ".join(sources))
                    self._remember_paths()
        elif not netlist:
            self._status("Önce netlist dosyasını seçin.", ok=False)
            return
        patterns = self.config.patterns
        self.load_button.setEnabled(False)
        self._status("Netlist üretiliyor…" if sources else "Yükleniyor…", ok=True)
        no_pn_dnp = self.config.thresholds.dnp_without_part_number
        value_client = None
        if sources:                       # değeri boş pasifler için seçili model (tür sorusundaki model)
            self.refresh_models()
            model_id = self.infer_model.currentData()
            if model_id is not None:
                from ...llm import make_client
                value_client = make_client(self.config.model(model_id), self.config)

        def work(report, token):
            path, value_sources = netlist, {}
            if sources:
                from ...netlist_gen import generate_netlist
                report(0, 1, "Netlist kaynak dosyalardan üretiliyor")
                _doc, path = generate_netlist(sources, self.config.output_dir, client=value_client,
                                              report=report, token=token, datasheet_dir=ds_dir,
                                              value_sources=value_sources)
                self._generated_path = path
            board = load_board(path, ds_dir, patterns, report, dnp_without_part_number=no_pn_dnp)
            for refdes, src in value_sources.items():      # dosyada yok; analizde "doğrulanmadı" uyarısı için
                if refdes in board.netlist.components:
                    board.netlist.components[refdes].value_source = src
            return board

        self._generated_path = None
        task = BackgroundTask(work)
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
        from ...component_types import candidates
        board = self.state.board
        pending = len(candidates(board)) if board else 0
        has_model = self.infer_model.count() > 0
        self.infer_types.setEnabled(bool(pending and has_model) and self._infer_task is None)
        if not has_model:
            self.infer_types.setToolTip("Önce Ayarlar'da bir modelin adresini ve adını girin.")
        self.infer_types.setText(f"Eksik türler için yapay zekâya sor ({pending})" if pending
                                 else "Eksik türler için yapay zekâya sor")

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
                                                                       report=report, token=token, apply=False))
        task.signals.progress.connect(lambda d, t, msg: self._status(msg, ok=True))
        task.signals.finished.connect(lambda out: self._on_types_done(board, out))
        task.signals.failed.connect(self._on_types_failed)
        self._infer_task = task.start()

    def _on_types_done(self, board: LoadedBoard, out) -> None:
        self._infer_task = None
        results, errors = out
        board.type_inference.extend(results)
        self._suggestions.update({r.refdes: r for r in results if r.accepted})
        self._update_infer_button()
        self._fill_type_table(board)
        self.tabs.setCurrentIndex(0)
        valid = sum(r.accepted for r in results)
        by_rule = sum(r.accepted and r.source == "description" for r in results)
        text = (f"{valid} parça için tür önerildi ({by_rule} açıklama kuralıyla, {valid - by_rule} yapay zekâ), "
                f"{len(results) - valid} parçada öneri yok. Tabloda kontrol edip işaretleyin, sonra "
                "'Seçilenleri uygula'.")
        if errors:
            first = errors[0] if len(errors[0]) <= 200 else errors[0][:197] + "…"
            text += f" {len(errors)} grup başarısız: {first}"
        self._status(text, ok=not errors)
        self.load_status.setToolTip("\n".join(errors))

    # --- tür tablosu ---
    def _fill_type_table(self, board: LoadedBoard) -> None:
        """Datasheet'siz entegreler ve türü eksik parçalar: öneri, düzenlenebilir tür, uygula kutusu."""
        from ...component_types import type_conflicts
        comps = board.netlist.components
        conflicts = type_conflicts(board)
        for refdes, sug in conflicts.items():          # netlist türü açıklamayla çelişiyor: kod önerisi
            self._suggestions.setdefault(refdes, sug)
        rows = sorted(set(board.missing_ics()) | {r for r in board.untyped() if comps[r].populated} | set(conflicts),
                      key=lambda r: (0 if board.category(r) == "ic" else 1, r))
        self._type_rows = rows
        table = self.missing_table
        # Doldururken her işaret kutusu itemChanged gönderiyor ve her biri tüm satırları tarıyordu (satır sayısının
        # karesi kadar iş: kullanıcı bildirimi 2026-11-16, 53 değişiklik uygulanınca program dondu). Sinyaller
        # doldurma bitene kadar kapalı; düğmeler sonda bir kez güncellenir.
        table.blockSignals(True)
        try:
            self._fill_type_rows(board, rows)
        finally:
            table.blockSignals(False)
        self._update_type_buttons()

    def _fill_type_rows(self, board: LoadedBoard, rows: list[str]) -> None:
        from ...component_types import TYPE_VOCABULARY, UNKNOWN
        comps = board.netlist.components
        table = self.missing_table
        table.setSortingEnabled(False)
        for i in range(table.rowCount()):            # eski kutular hemen gizlensin (deleteLater olay döngüsünü bekler)
            old = table.cellWidget(i, TC_TYPE)
            if old is not None:
                table.removeCellWidget(i, TC_TYPE)
                old.hide()
                old.deleteLater()
        table.setRowCount(len(rows))
        vocab = [t for t in TYPE_VOCABULARY if t != UNKNOWN]
        for i, refdes in enumerate(rows):
            c = comps[refdes]
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            check.setCheckState(Qt.Unchecked)
            table.setItem(i, TC_APPLY, check)
            current = (c.type or "-") + (f" ({TYPE_SOURCE_LABELS.get(c.type_source, c.type_source)})"
                                         if c.type else "")
            sug = self._suggestions.get(refdes)
            sug_text = "-"
            if sug:
                sug_text = sug.type + (f" ← {sug.model_type}" if sug.model_type else "")
                sug_text += f" [{CATEGORY_HINT_LABELS.get(sug.category, sug.category)}]" if sug.category else ""
                sug_text += f" ({CONF_LABELS.get(sug.confidence, sug.confidence)})" if sug.confidence else ""
                sug_text += f" – {sug.reason}" if sug.reason else ""
            for col, value in ((TC_REF, refdes), (TC_MPN, c.mpn), (TC_DESC, c.description), (TC_CURRENT, current),
                               (TC_SUGGEST, sug_text), (TC_REASON, board.classes[refdes].reason)):
                shown = value or "-"
                if col == TC_SUGGEST and len(shown) > 70:
                    shown = shown[:67] + "…"
                item = QTableWidgetItem(shown)
                if col == TC_SUGGEST and sug and sug.reason:
                    item.setToolTip(sug.reason)
                table.setItem(i, col, item)
            combo = QComboBox()
            combo.setObjectName("cellCombo")
            combo.setEditable(True)
            combo.setMinimumWidth(170)
            combo.addItems([""] + vocab)
            combo.setCurrentText(sug.type if sug else "")
            combo.setToolTip("Listeden seçin ya da yazın: 'direnç', 'kondansatör', 'bobin', 'diyot', 'konnektör'…")
            combo.currentTextChanged.connect(lambda _t, r=i: self._row_edited(r))
            table.setCellWidget(i, TC_TYPE, combo)

    def _row_edited(self, row: int) -> None:
        if getattr(self, "_bulk_type_edit", False):
            return
        item = self.missing_table.item(row, TC_APPLY)
        if item is not None and self.missing_table.cellWidget(row, TC_TYPE).currentText().strip():
            item.setCheckState(Qt.Checked)
        self._update_type_buttons()

    def _checked_rows(self) -> list[int]:
        items = (self.missing_table.item(i, TC_APPLY) for i in range(self.missing_table.rowCount()))
        return [i for i, item in enumerate(items) if item is not None and item.checkState() == Qt.Checked]

    def _update_type_buttons(self) -> None:
        n = len(self._checked_rows())
        self.apply_types_button.setText(f"Seçilenleri uygula ({n})" if n else "Seçilenleri uygula")
        self.apply_types_button.setEnabled(n > 0)
        self.check_suggestions.setEnabled(any(r in self._suggestions for r in self._type_rows))
        has_rows = bool(self._type_rows)
        self.select_all_types.setEnabled(has_rows)
        self.clear_type_selection.setEnabled(n > 0)

    def select_all_type_rows(self) -> int:
        """Tür hücresi dolu satırları işaretler (öneri gelmiş ama hücresi boşalmış satıra öneri yazılır)."""
        n = 0
        with self._quiet_type_table():
            for i, refdes in enumerate(self._type_rows):
                combo = self.missing_table.cellWidget(i, TC_TYPE)
                if not combo.currentText().strip() and refdes in self._suggestions:
                    combo.setCurrentText(self._suggestions[refdes].type)
                if combo.currentText().strip():
                    self.missing_table.item(i, TC_APPLY).setCheckState(Qt.Checked)
                    n += 1
        self._update_type_buttons()
        return n

    def clear_type_rows(self) -> None:
        with self._quiet_type_table():
            for i in range(self.missing_table.rowCount()):
                self.missing_table.item(i, TC_APPLY).setCheckState(Qt.Unchecked)
        self._update_type_buttons()

    def mark_suggestions(self) -> None:
        with self._quiet_type_table():
            for i, refdes in enumerate(self._type_rows):
                if refdes in self._suggestions:
                    self.missing_table.cellWidget(i, TC_TYPE).setCurrentText(self._suggestions[refdes].type)
                    self.missing_table.item(i, TC_APPLY).setCheckState(Qt.Checked)
        self._update_type_buttons()

    @contextmanager
    def _quiet_type_table(self):
        """Toplu işaretlemede satır başına sinyal (ve her birinde tüm tabloyu tarama) olmasın; tür kutusunun
        _row_edited çağrısı da beklesin. Düğmeler işlem sonunda bir kez güncellenir."""
        self._bulk_type_edit = True
        self.missing_table.blockSignals(True)
        try:
            yield
        finally:
            self.missing_table.blockSignals(False)
            self._bulk_type_edit = False

    def apply_selected_types(self) -> int:
        """İşaretli satırların türünü uygular. Öneriyle aynıysa kaynak 'yapay zekâ', değilse 'kullanıcı'."""
        from ...component_types import TypeInference, apply_type, normalize_user_type
        from ...netlist.loader import TYPE_FROM_USER
        board = self.state.board
        if board is None:
            return 0
        applied, skipped = [], []
        for i in self._checked_rows():
            refdes = self._type_rows[i]
            type_name = normalize_user_type(self.missing_table.cellWidget(i, TC_TYPE).currentText())
            if not type_name:
                skipped.append(refdes)
                continue
            sug = self._suggestions.get(refdes)
            source = sug.source if sug and sug.type == type_name else TYPE_FROM_USER
            apply_type(board, refdes, type_name, source, self.config.patterns,
                       sug.category if source != TYPE_FROM_USER else None)
            if source == TYPE_FROM_USER:
                board.type_inference.append(TypeInference(refdes, type_name, None, "kullanıcı girdi", True))
            applied.append(f"{refdes} → {type_name}")
        if applied:
            # Sınıflandırma değişmiş olabilir: ray ve blok adımları yeniden hesaplanır.
            self.state.set_board(board)
            self.show_board(board)
        text = f"{len(applied)} parçanın türü uygulandı" + (f": {', '.join(applied[:6])}" if applied else "")
        if len(applied) > 6:
            text += f" … (+{len(applied) - 6})"
        if skipped:
            text += f". Türü boş olduğu için atlanan: {', '.join(skipped)}"
        self.type_status.setText(text + ".")
        return len(applied)

    def _on_types_failed(self, message: str) -> None:
        self._infer_task = None
        self._update_infer_button()
        self._status(f"Tür tamamlama başarısız: {message}", ok=False)

    def _on_loaded(self, board: LoadedBoard) -> None:
        self.load_button.setEnabled(True)
        generated = getattr(self, "_generated_path", None)
        if generated:                       # üretilen netlist "Hazır netlist.json" satırında da görünsün
            self.netlist_path.setText(generated)
            self.config.last_netlist_path = generated
            save_config(self.config)
        self._suggestions.clear()
        self.type_status.setText("")
        self.state.set_board(board)
        self.show_board(board)
        s = board.summary()
        note = " Kontrol edilmesi gereken noktalar var." if (s.netlist_issue_count or s.review_count or s.missing_ic_count) else ""
        made = f" Netlist üretildi: {generated}." if generated else ""
        no_bom = generated and any("BOM dosyası yok" in w for w in board.netlist.warnings)
        if no_bom:
            made += " BOM VERİLMEDİ: parça no, üretici ve pin adları eksik; kaynaklara BOM ekleyip yeniden üretin."
        self._status("Yüklendi." + made + note, ok=not no_bom)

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
            for table in (self.missing_table, self.match_table, self.issue_table):
                table.setRowCount(0)
            self._fill_parts(None)
            self._suggestions.clear()
            self._type_rows = []
            self.type_status.setText("")
            self._update_type_buttons()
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
        from ...component_types import type_conflicts
        n_conf = len(type_conflicts(board))
        self.untyped_count.setText((f"{s.untyped_count} (yapay zekâ ile tamamlanacak)" if s.untyped_count else "0")
                                   + (f"; {n_conf} parçada netlist türü açıklamayla çelişiyor" if n_conf else ""))
        self.issue_count.setText(f"{s.netlist_issue_count} netlist, {s.datasheet_issue_count} datasheet")

        comps = nl.components
        self._fill_type_table(board)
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
        from ...component_types import type_conflicts
        issue_rows += [["tür çelişkisi", f"{r}: netlist türü '{comps[r].type}', açıklama '{comps[r].description}' "
                        f"→ öneri {sug.type} (tür tablosunda onaylayın)"]
                       for r, sug in sorted(type_conflicts(board).items())]
        issue_rows += [["kullanılmayan datasheet", f"{d.path.name} ({d.key_mpn}) hiçbir parçayla eşleşmedi"]
                       for d in board.unused_datasheets]
        _fill(self.issue_table, issue_rows)
        self.warning_list.clear()
        self.warning_list.addItems(nl.warnings or ["(uyarı yok)"])
        self._fill_parts(board)

    # --- tüm parçalar: sınıf ve tür düzenleme ---
    def _fill_parts(self, board: LoadedBoard | None) -> None:
        self._part_edits.clear()
        table = self.parts_table
        self._filling_parts = True
        try:
            table.setSortingEnabled(False)
            comps = list(board.netlist.components.values()) if board else []
            table.setRowCount(len(comps))
            for r, c in enumerate(comps):
                cls = CATEGORY_LABELS[board.category(c.refdes)] + (" (elle)" if c.category_user else "")
                row = [c.refdes, cls, c.type, TYPE_SOURCE_LABELS.get(c.type_source, c.type_source), c.mpn,
                       c.description,
                       (c.value + (" (MPN'den)" if c.value_source == "mpn" else "")) if c.value else None,
                       "evet" if c.populated else "hayır (DNP)", str(len(c.pins))]
                for col, value in enumerate(row):
                    item = QTableWidgetItem(value if value is not None else "-")
                    if col not in (PC_CLASS, PC_TYPE):
                        item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                    else:
                        item.setToolTip("Değiştirmek için çift tıklayın")
                    if col == PC_CLASS:
                        item.setToolTip(f"{board.classes[c.refdes].reason}. Değiştirmek için çift tıklayın")
                    table.setItem(r, col, item)
            table.horizontalHeader().setSortIndicator(-1, Qt.AscendingOrder)
            table.setSortingEnabled(True)
        finally:
            self._filling_parts = False
        self._filter_parts(self.parts_filter.text())
        self._update_part_buttons()

    def _filter_parts(self, text: str) -> None:
        needle = text.strip().casefold()
        table = self.parts_table
        for r in range(table.rowCount()):
            cells = (table.item(r, c) for c in range(table.columnCount()))
            hay = " ".join(i.text() for i in cells if i is not None).casefold()
            table.setRowHidden(r, bool(needle) and needle not in hay)

    def _part_edited(self, item: QTableWidgetItem) -> None:
        if self._filling_parts or item.column() not in (PC_CLASS, PC_TYPE) or self.state.board is None:
            return
        from ...component_types import normalize_user_type
        table = self.parts_table
        refdes = table.item(item.row(), PC_REF).text()
        board = self.state.board
        comp = board.netlist.components[refdes]
        edit = self._part_edits.setdefault(refdes, {"type": None, "category": _KEEP})
        text = item.text().strip()
        self._filling_parts = True
        try:
            if item.column() == PC_TYPE:
                new = normalize_user_type(text) if text and text != "-" else None
                if new is None or new == comp.type:
                    edit["type"] = None
                    item.setText(comp.type or "-")
                else:
                    edit["type"] = new
                    item.setText(new)
                changed = edit["type"] is not None
            else:
                key = None if text in ("", AUTO_CLASS) else _CLASS_BY_LABEL.get(text.removesuffix(" (elle)"))
                same = key == comp.category_user or (comp.category_user is None and key == board.category(refdes))
                edit["category"] = _KEEP if same else key
                if same:
                    item.setText(CATEGORY_LABELS[board.category(refdes)] + (" (elle)" if comp.category_user else ""))
                changed = edit["category"] is not _KEEP
            font = item.font()
            font.setBold(changed)
            item.setFont(font)
            item.setForeground(theme.qcolor("warning") if changed else table.palette().text())
        finally:
            self._filling_parts = False
        if edit["type"] is None and edit["category"] is _KEEP:
            self._part_edits.pop(refdes, None)
        self._update_part_buttons()

    def _update_part_buttons(self) -> None:
        n = len(self._part_edits)
        self.apply_parts_button.setText(f"Değişiklikleri uygula ({n})" if n else "Değişiklikleri uygula")
        self.apply_parts_button.setEnabled(n > 0)
        self.discard_parts_button.setEnabled(n > 0)

    def discard_part_edits(self) -> None:
        self._fill_parts(self.state.board)
        self.parts_status.setText("Değişiklikler atıldı.")

    def set_part_edit(self, refdes: str, *, type_name: str | None = None, category: str | None = None) -> None:
        """Tabloda bir parçanın sınıf/tür hücresini düzenler (kullanıcının çift tıklayıp seçmesiyle aynı)."""
        table = self.parts_table
        for r in range(table.rowCount()):
            if table.item(r, PC_REF).text() == refdes:
                if type_name is not None:
                    table.item(r, PC_TYPE).setText(type_name)
                if category is not None:
                    table.item(r, PC_CLASS).setText(CATEGORY_LABELS.get(category, AUTO_CLASS))
                return
        raise KeyError(refdes)

    def apply_part_edits(self) -> int:
        """Bekleyen sınıf/tür değişikliklerini uygular; ray ve blok adımları yeniden hesaplanır."""
        from ...component_types import TypeInference, apply_category, apply_type
        from ...netlist.loader import TYPE_FROM_USER
        board = self.state.board
        if board is None or not self._part_edits:
            return 0
        done = []
        for refdes, edit in sorted(self._part_edits.items()):
            parts = []
            if edit["type"] is not None:
                apply_type(board, refdes, edit["type"], TYPE_FROM_USER, self.config.patterns)
                board.type_inference.append(TypeInference(refdes, edit["type"], None, "kullanıcı girdi", True))
                parts.append(f"tür {edit['type']}")
            if edit["category"] is not _KEEP:
                apply_category(board, refdes, edit["category"], self.config.patterns)
                parts.append("sınıf " + (CATEGORY_LABELS[edit["category"]] if edit["category"] else "otomatik"))
            done.append(f"{refdes}: {', '.join(parts)} → {CATEGORY_LABELS[board.category(refdes)].lower()}")
        self.state.set_board(board)                      # sınıflandırma değişti: raylar ve bloklar yeniden
        self.show_board(board)
        text = f"{len(done)} parça güncellendi: " + "; ".join(done[:5])
        if len(done) > 5:
            text += f" … (+{len(done) - 5})"
        self.parts_status.setText(text + ".")
        return len(done)
