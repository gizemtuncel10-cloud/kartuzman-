"""Ekran 7: Tasarım kontrolü (kullanıcı isteği ve kararları 2026-12-07).

Tasarım gözden geçirme listesindeki sorular analiz sonucuna (kart bilgi JSON'u) göre cevaplanır. Kod soruları
düğmeye basınca hemen, model soruları arka planda (seçilen tek modelle, blok bazında) cevaplanır. Sonuç
``tasarim_kontrolu.json/.md/.xlsx`` olarak analiz dosyasının klasörüne yazılır (dışa aktarmaya dahildir).
"""
from __future__ import annotations

import copy
import html
import threading
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QPushButton, QSplitter, QTableWidget,
    QTableWidgetItem, QTextBrowser, QVBoxLayout, QWidget,
)

from ... import design_review as dr
from ...config import AppConfig
from ..state import AppState
from .. import theme
from ..widgets import PageHeader
from ..workers import BackgroundTask

COLUMNS = ["No", "Grup", "Soru", "Sonuç", "Kaynak", "Bulgu", "Özet"]
STATUS_COLORS = {dr.OK: "success", dr.BAD: "danger", dr.PARTIAL: "warning", dr.UNKNOWN: "faint", dr.PENDING: "accent_text"}
FILTERS = [("Tümü", None), ("Uygun değil", dr.BAD), ("Kısmen", dr.PARTIAL), ("Değerlendirilemedi", dr.UNKNOWN),
           ("Uygun", dr.OK), ("Model bekliyor", dr.PENDING)]
NO_MODEL = "__kod__"


class ReviewPage(QWidget):
    def __init__(self, config: AppConfig, state: AppState | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.config = config
        self.state = state or AppState()
        self.doc: dict | None = None
        self.source: str | None = None
        self.out_dir: Path | None = None
        self.result: dr.ReviewResult | None = None
        self.written: list[Path] = []
        self._task = None
        self._stop = threading.Event()   # "Durdur": kalan sorular bırakılır, cevaplananlar korunur
        self._run_id = 0
        self._shown: list[dr.Answer] = []
        # Bu sayfaya özel netlist + datasheet klasörü (kullanıcı isteği, 2026-12-07): uygulamanın yüklü kartını
        # (ray onayı, bloklar) değiştirmez; yalnız aynı kartın netlist'iyse kullanılır.
        self.board = None
        self.netlist_path: str | None = None
        self.datasheet_dir: str | None = None
        self._load_task = None

        layout = QVBoxLayout(self)
        layout.addWidget(PageHeader(
            "7. Tasarım kontrolü",
            "Tasarım gözden geçirme soruları analiz sonucuna göre cevaplanır. Bağlantıya dayanan sorular kodla "
            "(kesin), değerlendirme isteyenler seçilen modelle blok blok cevaplanır. Netlist'ten cevaplanamayan "
            "sorular \"Değerlendirilemedi\" olur.",
        ))

        top = QHBoxLayout()
        top.addWidget(QLabel("Kaynak:"))
        self.source_label = QLabel("Analiz yok. 5. adımı çalıştırın veya bir analiz dosyası açın.")
        self.source_label.setWordWrap(True)
        top.addWidget(self.source_label, 1)
        self.open_button = QPushButton("Analiz dosyası aç…")
        self.open_button.setToolTip("merged_best.json veya modelN.json")
        self.open_button.clicked.connect(lambda: self.open_file())
        top.addWidget(self.open_button)
        layout.addLayout(top)

        files = QHBoxLayout()
        files.addWidget(QLabel("Netlist / datasheet:"))
        self.board_label = QLabel()
        self.board_label.setWordWrap(True)
        files.addWidget(self.board_label, 1)
        self.netlist_button = QPushButton("Netlist aç…")
        self.netlist_button.setToolTip("Analiz dosyasının netlist'i (isteğe bağlı): dönüştürücü uyarıları ve BOM parça "
                                       "numaraları da kontrol edilir.")
        self.netlist_button.clicked.connect(lambda: self.choose_netlist())
        files.addWidget(self.netlist_button)
        self.datasheet_button = QPushButton("Datasheet klasörü…")
        self.datasheet_button.setToolTip("İsteğe bağlı: analiz dosyasında datasheet'i olmayan parçalar için eşleşen "
                                         "datasheet'ler kullanılır.")
        self.datasheet_button.clicked.connect(lambda: self.choose_datasheet_dir())
        files.addWidget(self.datasheet_button)
        layout.addLayout(files)

        row = QHBoxLayout()
        row.addWidget(QLabel("Model:"))
        self.model_combo = QComboBox()
        self.model_combo.setToolTip("Değerlendirme isteyen soruları cevaplayacak model. \"Yalnız kod\" seçilirse "
                                    "bu sorular \"Değerlendirilemedi\" kalır.")
        row.addWidget(self.model_combo)
        self.start_button = theme.mark(QPushButton("Kontrolü başlat"))
        self.start_button.clicked.connect(lambda: self.start())
        self.stop_button = QPushButton("Durdur")
        self.stop_button.clicked.connect(lambda: self.stop())
        row.addWidget(self.start_button)
        row.addWidget(self.stop_button)
        row.addStretch(1)
        row.addWidget(QLabel("Göster:"))
        self.filter_combo = QComboBox()
        for label, value in FILTERS:
            self.filter_combo.addItem(label, value)
        self.filter_combo.currentIndexChanged.connect(lambda _i: self._fill_table())
        row.addWidget(self.filter_combo)
        self.save_button = QPushButton("Kaydet…")
        self.save_button.setToolTip("tasarim_kontrolu.json, .md ve .xlsx dosyalarını seçilen klasöre yazar.")
        self.save_button.clicked.connect(lambda: self.save())
        row.addWidget(self.save_button)
        layout.addLayout(row)

        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.counts_label = QLabel()
        self.counts_label.setTextFormat(Qt.RichText)
        layout.addWidget(self.counts_label)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.ElideRight)
        header = self.table.horizontalHeader()
        for i, w in enumerate((48, 130, 420, 130, 90, 60)):
            header.setSectionResizeMode(i, QHeaderView.Interactive)
            self.table.setColumnWidth(i, w)
        header.setStretchLastSection(True)
        self.table.currentCellChanged.connect(lambda row, _c, _pr, _pc: self._show_detail(row))
        self.detail = QTextBrowser()
        self.detail.setOpenLinks(False)
        split = QSplitter(Qt.Vertical)
        split.addWidget(self.table)
        split.addWidget(self.detail)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        layout.addWidget(split, 1)

        self.state.production_finished.connect(self.load_from_production)
        self.state.board_changed.connect(lambda *_: self._update_board_label())
        self.refresh_models()
        self._update_board_label()
        self._render()

    # --- kaynak -------------------------------------------------------------------------------------------

    def load_document(self, doc: dict, source: str, out_dir: Path | None) -> None:
        if self._task is not None:
            self.stop()
            self._task = None
        self._run_id += 1                 # süren işin sonucu yeni belgeye yazılmasın
        self.doc, self.source, self.out_dir = doc, source, out_dir
        self.result, self.written = None, []
        meta = doc.get("meta") or {}
        self.source_label.setText(f"{meta.get('board_name') or 'kart'}: {len(doc.get('components') or [])} parça, "
                                  f"{len(doc.get('blocks') or [])} blok. {source}")
        self._update_board_label()
        writer = (doc.get("board_summary") or {}).get("written_by")
        if writer and self.model_combo.findData(writer) >= 0:
            self.model_combo.setCurrentIndex(self.model_combo.findData(writer))
        self.status.setText("Hazır. \"Kontrolü başlat\" ile sorular cevaplanır.")
        self._render()

    def load_from_production(self) -> None:
        prod = self.state.production or {}
        out = prod.get("out_dir")
        merged = (prod.get("final") or {}).get("merged")
        if merged:
            self.load_document(merged, f"Bu oturumun analizi (merged_best.json)", Path(out) if out else None)
        elif prod.get("single_doc"):
            self.load_document(prod["single_doc"], f"Bu oturumun analizi ({prod['single']}.json)", Path(out) if out else None)

    def open_file(self, path: str | None = None) -> bool:
        from ...chat import load_board_info
        if path is None:
            start = str((self.state.production or {}).get("out_dir") or Path.home())
            path, _ = QFileDialog.getOpenFileName(self, "Analiz dosyası", start, "Kart bilgi JSON (*.json)")
            if not path:
                return False
        try:
            doc = load_board_info(Path(path))
        except (OSError, ValueError) as exc:
            self.status.setText(f"Açılamadı: {exc}")
            return False
        self.load_document(doc, Path(path).name, Path(path).parent)
        return True

    # --- netlist + datasheet (isteğe bağlı) -----------------------------------------------------------------

    def active_board(self):
        """Kontrolde kullanılan kart: bu sayfada seçilen, yoksa Girdi ekranında yüklenen; yalnız aynı kartsa."""
        for board in (self.board, self.state.board):
            if self.doc is not None and dr.same_board(self.doc, board):
                return board
        return None

    def _update_board_label(self) -> None:
        parts = []
        if self.netlist_path:
            parts.append(Path(self.netlist_path).name)
        if self.datasheet_dir:
            parts.append(f"datasheet: {Path(self.datasheet_dir).name}")
        chosen = (", ".join(parts) + ". ") if parts else ""
        if self._load_task is not None:
            text = chosen + "Yükleniyor…"
        elif self.doc is None:
            text = chosen or "Seçilmedi (isteğe bağlı)."
        elif self.active_board() is not None:
            board = self.active_board()
            where = "bu sayfada seçilen" if board is self.board else "Girdi ekranında yüklenen"
            ds = sum(1 for m in (getattr(board, "matches", None) or {}).values() if m.datasheet is not None)
            text = (chosen + f"Kullanılıyor ({where} netlist, analiz dosyasıyla aynı kart; {ds} parçanın datasheet'i "
                    "eşleşti). Netlist uyarıları ve BOM parça numaraları da kontrol edilir.")
        elif self.board is not None:
            text = (chosen + "Seçilen netlist analiz dosyasının netlist'i değil (netlist özeti farklı); kullanılmıyor. "
                    "Analizde kullanılan netlist'i seçin.")
        else:
            text = chosen + "Yüklü değil (isteğe bağlı): kontrol analiz dosyasıyla yapılır."
        self.board_label.setText(text)

    def choose_netlist(self, path: str | None = None) -> bool:
        if path is None:
            start = str(Path(self.netlist_path).parent if self.netlist_path else
                        Path(self.config.last_netlist_path).parent if self.config.last_netlist_path else Path.home())
            path, _ = QFileDialog.getOpenFileName(self, "Netlist", start, "Netlist JSON (*.json)")
            if not path:
                return False
        self.netlist_path = path
        return self.load_board()

    def choose_datasheet_dir(self, path: str | None = None) -> bool:
        if path is None:
            start = self.datasheet_dir or self.config.last_datasheet_dir or str(Path.home())
            path = QFileDialog.getExistingDirectory(self, "Datasheet klasörü", start)
            if not path:
                return False
        self.datasheet_dir = path
        if not self.netlist_path:
            self.status.setText("Datasheet klasörü seçildi. Datasheet'lerin parçalarla eşleşmesi için netlist'i de seçin.")
            self._update_board_label()
            return True
        return self.load_board()

    def load_board(self) -> bool:
        from ...loading import load_board
        if not self.netlist_path or self._load_task is not None:
            return False
        netlist, ds_dir = self.netlist_path, self.datasheet_dir
        patterns = self.config.patterns
        no_pn_dnp = self.config.thresholds.dnp_without_part_number
        task = BackgroundTask(lambda report, _token: load_board(netlist, ds_dir, patterns, report,
                                                                dnp_without_part_number=no_pn_dnp))
        task.signals.progress.connect(lambda done, total, msg: self.status.setText(f"Netlist: {msg} ({done}/{total})"))
        task.signals.finished.connect(self._on_board_loaded)
        task.signals.failed.connect(self._on_board_failed)
        self._load_task = task.start()
        self._update_board_label()
        self._update_buttons()
        return True

    def _on_board_loaded(self, board) -> None:
        self._load_task = None
        self.board = board
        self.result, self.written = None, []      # kaynak değişti: eski sonuç geçersiz
        if self.doc is None:
            msg = "Netlist yüklendi. Kontrol için analiz dosyasını da açın."
        elif dr.same_board(self.doc, board):
            msg = "Netlist yüklendi; analiz dosyasıyla aynı kart. \"Kontrolü başlat\" ile sorular cevaplanır."
        else:
            msg = "Seçilen netlist analiz dosyasının netlist'i değil; kontrol yalnız analiz dosyasıyla yapılır."
        self.status.setText(msg)
        self._update_board_label()
        self._render()

    def _on_board_failed(self, message: str) -> None:
        self._load_task = None
        self.board = None
        self.status.setText(f"Netlist yüklenemedi: {message}")
        self._update_board_label()
        self._update_buttons()

    def refresh_models(self) -> None:
        from ...llm import usable_models
        current = self.model_combo.currentData()
        if current == NO_MODEL and self.model_combo.count() <= 1:
            current = None          # önceden model yoktu: "yalnız kod" kullanıcı seçimi değil, varsayılana dön
        self.model_combo.clear()
        models = usable_models(self.config)
        for m in sorted(models, key=lambda m: not m.role_summarizer):
            self.model_combo.addItem(m.display_name, m.model_id)
        self.model_combo.addItem("Yalnız kod (model yok)", NO_MODEL)
        if current is not None and self.model_combo.findData(current) >= 0:
            self.model_combo.setCurrentIndex(self.model_combo.findData(current))
        self._update_buttons()

    # --- çalıştırma ---------------------------------------------------------------------------------------

    def start(self, client=None) -> bool:
        """Kod soruları hemen cevaplanır; model soruları arka planda. ``client`` testler içindir."""
        from ...llm import make_client
        from ...tokens import PROMPT_RESERVE_TOKENS
        if self.doc is None or self._task is not None:
            return False
        if self._load_task is not None:
            return False
        settings = self.config.design_review
        board = self.active_board()
        model_id = self.model_combo.currentData()
        result = dr.code_result(self.doc, settings, board, self.source or "")
        use_model = client is not None or (model_id not in (None, NO_MODEL))
        if not use_model:
            dr.mark_unanswered(result.answers, "Model seçilmediği için değerlendirilmedi.")
        self.result = result
        self.written = []
        self._fill_table()
        if not use_model or not any(a.status == dr.PENDING for a in result.answers):
            self.status.setText("Kod kontrolleri tamamlandı." + ("" if use_model else " Model seçilmedi; değerlendirme "
                                                                 "isteyen sorular \"Değerlendirilemedi\" kaldı."))
            self._finish()
            return True
        model = self.config.model(model_id) if model_id not in (None, NO_MODEL) else None
        result.model = model.display_name if model else "test"
        client = client or make_client(model, self.config)
        window = model.context_window * model.input_budget_ratio if model else 40_000 + PROMPT_RESERVE_TOKENS
        budget = max(int(window) - PROMPT_RESERVE_TOKENS, 2_000)
        cpt = self.config.thresholds.chars_per_token
        rounds = max(1, self.config.thresholds.max_correction_rounds)
        view = dr.BoardView(dr.with_board_datasheets(self.doc, board)[0], board, settings)
        answers = copy.deepcopy(result.answers)
        n_pending = sum(1 for a in answers if a.status == dr.PENDING)

        self._stop = stop = threading.Event()
        self._run_id += 1
        run_id = self._run_id

        def work(report, token):
            calls, notes = dr.run_model_checks(view, answers, client, settings, budget, cpt, rounds, progress=report,
                                               cancelled=lambda: token.cancelled or stop.is_set())
            return run_id, answers, calls, notes

        self.status.setText(f"Kod kontrolleri tamamlandı. {n_pending} soru modele soruluyor…")
        task = BackgroundTask(work)
        task.signals.progress.connect(lambda done, total, msg: self.status.setText(
            f"Model değerlendiriyor ({done + 1 if done < total else done}/{total}): {msg}"))
        task.signals.finished.connect(self._on_model_done)
        task.signals.failed.connect(lambda message: self._on_model_failed(message, run_id))
        self._task = task.start()
        self._update_buttons()
        return True

    def stop(self) -> None:
        if self._task is not None:
            self._stop.set()
            self.status.setText("Durduruluyor: süren model çağrısı bitince kalan sorular bırakılır…")

    def _on_model_done(self, payload) -> None:
        run_id, answers, calls, notes = payload
        if run_id != self._run_id:
            return
        self._task = None
        dr.mark_unanswered(answers, "Kullanıcı durdurdu; değerlendirilmedi.")
        if self.result is not None:
            self.result.answers = answers
            self.result.calls = calls
            self.result.notes += notes
        msg = f"Tamamlandı: {calls} model çağrısı."
        if notes:
            msg += f" {len(notes)} not (dosyada ve aşağıda)."
        self.status.setText(msg)
        self._finish()

    def _on_model_failed(self, message: str, run_id: int) -> None:
        if run_id != self._run_id:
            return
        self._task = None
        if self.result is not None:
            dr.mark_unanswered(self.result.answers, "Model cevabı alınamadı.")
            self.result.notes.append(f"Model çağrısı başarısız: {message}")
        self.status.setText(f"Model değerlendirmesi başarısız: {message}")
        self._finish()

    def _finish(self) -> None:
        if self.result is not None and self.out_dir is not None:
            try:
                self.written = dr.write_outputs(self.result, self.out_dir)
                self.status.setText(self.status.text() + f" Kaydedildi: {self.out_dir / (dr.FILE_STEM + '.xlsx')} (.json, .md).")
            except OSError as exc:
                from ...outdir import explain_write_error
                self.status.setText(self.status.text() + " " + explain_write_error(f"Dosyalar yazılamadı: {exc}"))
        self._update_buttons()
        self._fill_table()

    def save(self, folder: str | None = None) -> list[Path]:
        if self.result is None:
            return []
        if folder is None:
            start = str(self.out_dir or Path.home())
            folder = QFileDialog.getExistingDirectory(self, "Tasarım kontrolü dosyalarının klasörü", start)
            if not folder:
                return []
        try:
            self.written = dr.write_outputs(self.result, Path(folder))
        except OSError as exc:
            from ...outdir import explain_write_error
            self.status.setText(explain_write_error(f"Dosyalar yazılamadı: {exc}"))
            return []
        self.status.setText(f"Kaydedildi: {Path(folder) / (dr.FILE_STEM + '.xlsx')} (.json, .md).")
        return self.written

    # --- görünüm ------------------------------------------------------------------------------------------

    def _update_buttons(self) -> None:
        running = self._task is not None
        loading = self._load_task is not None
        self.start_button.setEnabled(self.doc is not None and not running and not loading)
        self.stop_button.setEnabled(running)
        self.open_button.setEnabled(not running)
        self.netlist_button.setEnabled(not running and not loading)
        self.datasheet_button.setEnabled(not running and not loading)
        self.save_button.setEnabled(self.result is not None and not running)

    def on_theme_changed(self) -> None:
        self._fill_table()

    def _render(self) -> None:
        self._update_buttons()
        self._fill_table()

    def _fill_table(self) -> None:
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self._shown = []
        if self.result is None:
            self.counts_label.setText("")
            self.detail.setHtml(f"<p style='color:{theme.color('muted')}'>"
                                + ("Önce bir analiz gerekiyor: 5. adımı çalıştırın ya da <b>Analiz dosyası aç…</b> ile "
                                   "<code>merged_best.json</code> seçin." if self.doc is None else
                                   "<b>Kontrolü başlat</b> ile sorular cevaplanır.") + "</p>")
            self.table.blockSignals(False)
            return
        counts = self.result.counts()
        self.counts_label.setText("  ·  ".join(
            f"<span style='color:{theme.color(STATUS_COLORS[s])}'><b>{dr.STATUS_LABELS[s]}</b>: {counts.get(s, 0)}</span>"
            for s in (dr.BAD, dr.PARTIAL, dr.UNKNOWN, dr.OK, dr.PENDING) if s != dr.PENDING or counts.get(s)))
        wanted = self.filter_combo.currentData()
        self._shown = [a for a in self.result.answers if wanted is None or a.status == wanted]
        self.table.setRowCount(len(self._shown))
        for row, a in enumerate(self._shown):
            values = [a.qid, a.group, a.question, dr.STATUS_LABELS.get(a.status, a.status),
                      dr.SOURCE_LABELS.get(a.method, a.method), str(len(a.findings)), a.summary]
            for col, text in enumerate(values):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                if col == 3:
                    item.setForeground(theme.qcolor(STATUS_COLORS.get(a.status, "text")))
                self.table.setItem(row, col, item)
        line = self.table.fontMetrics().lineSpacing() + 12
        for row in range(len(self._shown)):
            self.table.setRowHeight(row, line)
        self.table.blockSignals(False)
        if self._shown:
            self.table.setCurrentCell(0, 0)
            self._show_detail(0)
        else:
            self.detail.setHtml("")

    def _show_detail(self, row: int) -> None:
        if not 0 <= row < len(self._shown):
            self.detail.setHtml("")
            return
        a = self._shown[row]
        color = theme.color(STATUS_COLORS.get(a.status, "text"))
        parts = [f"<p><b>{html.escape(a.qid)}. {html.escape(a.question)}</b></p>",
                 f"<p>Sonuç: <b style='color:{color}'>{html.escape(dr.STATUS_LABELS.get(a.status, a.status))}</b> "
                 f"· {html.escape(dr.SOURCE_LABELS.get(a.method, a.method))}</p>"]
        if a.summary:
            parts.append(f"<p>{html.escape(a.summary)}</p>")
        for note in a.model_notes:
            parts.append(f"<p><i>Model:</i> {html.escape(note)}</p>")
        if a.findings:
            items = []
            for f in a.findings:
                tag = "<i>[model]</i> " if f.source == "model" else ""
                where = f"<b>{html.escape(f.block_id)}</b>: " if f.block_id else ""
                refs = (f" <span style='color:{theme.color('faint')}'>({html.escape(', '.join(f.refs[:8]))})</span>"
                        if f.refs else "")
                items.append(f"<li>{tag}{where}{html.escape(f.text)}{refs}</li>")
            parts.append("<ul>" + "".join(items) + "</ul>")
        if self.result and self.result.notes and row == 0:
            parts.append(f"<p style='color:{theme.color('faint')}'>Notlar: " +
                         html.escape(" · ".join(self.result.notes)) + "</p>")
        self.detail.setHtml("".join(parts))
