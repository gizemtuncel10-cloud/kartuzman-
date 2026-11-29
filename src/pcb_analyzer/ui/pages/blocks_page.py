"""Ekran 4: Blok önizleme ve uyumsuzluk raporu (SPEC 5 Adım 2-3, 9.4)."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QAbstractScrollArea, QFrame, QListView, QListWidget, QListWidgetItem, QPushButton, QScrollArea, QSplitter, QTableWidget, QTableWidgetItem, QTabWidget,
    QTextBrowser, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ...blocks import KIND_LABELS, BlockResult, anchor_of, apply_block_edits, describe_edit, split_blocks
from ...config import AppConfig
from ...discrepancy import KIND_LABELS as DISC_LABELS
from ...discrepancy import find_discrepancies
from ...netlist.classify import CATEGORY_LABELS
from ...tokens import block_budget
from ..state import AppState
from .. import theme
from ..widgets import PageHeader, summary_label
from ..workers import BackgroundTask

BLOCK_COLUMNS = ["Blok / parça", "Tür / sınıf", "Parça sayısı / değer", "Entegre", "Tahmini token",
                 "Uyumsuzluk", "Raylar", "Arayüz net'i", "Uyarı"]
DISC_COLUMNS = ["ID", "Blok", "Parça", "Tür", "Pinler", "Datasheet diyor", "Netlist'te"]


def _fmt(n: int) -> str:
    return f"{n:,}".replace(",", ".")


class BlocksPage(QWidget):
    def __init__(self, config: AppConfig, state: AppState | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.config = config
        self.state = state or AppState()
        self._task: BackgroundTask | None = None
        self._job = 0  # her hesaplamada artar; eski sonuçlar yok sayılır
        layout = QVBoxLayout(self)
        layout.addWidget(PageHeader(
            "4. Blok önizleme ve uyumsuzluklar",
            "Bloklar kodla, onaylanan raylar çıkarılarak bağlantı grafiğinden ayrılır. İsterseniz yapay zekâ "
            "kopan bağlam olup olmadığını kontrol edip öneri verir; öneriler ve elle düzenlemeler (taşıma, "
            "birleştirme, ad) sizin onayınızla uygulanır. Analizde üç model de aynı blokları görür. Datasheet ile "
            "netlist arasındaki farklar 'Uyumsuzluklar' sekmesindedir.",
        ))
        top = QHBoxLayout()
        self.info = QLabel()
        self.recompute = QPushButton("Yeniden hesapla")
        self.recompute.clicked.connect(self.start_split)
        self.save_md = QPushButton("Blokları kaydet (.md)…")
        self.save_md.setToolTip("Blok listesini (parçalar, raylar, arayüzler, blok dışı pinler, uyumsuzluklar, "
                                "düzenlemeler) seçilen klasöre her blok ayrı bir Markdown dosyası olacak şekilde "
                                "yazar (00_ozet.md + B01_….md). Analizde çıktı klasöründe bloklar/ altına da "
                                "kaydedilir.")
        self.save_md.clicked.connect(lambda: self.save_markdown())
        self.save_md.setEnabled(False)
        top.addWidget(self.info, 1)
        top.addWidget(self.save_md)
        top.addWidget(self.recompute)
        layout.addLayout(top)

        splitter = QSplitter(Qt.Horizontal)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(BLOCK_COLUMNS))
        self.tree.setHeaderLabels(BLOCK_COLUMNS)
        self.tree.header().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.tree.header().setStretchLastSection(True)
        self.tree.currentItemChanged.connect(self._show_detail)
        self.disc_table = QTableWidget(0, len(DISC_COLUMNS))
        self.disc_table.setHorizontalHeaderLabels(DISC_COLUMNS)
        self.disc_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.disc_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.disc_table.verticalHeader().setVisible(False)
        self.disc_table.setWordWrap(False)
        self.disc_table.setTextElideMode(Qt.ElideRight)
        # Uzun açıklamalar (kullanıcı bildirimi, 2026-11-29: dar panelde açıklama sütunları ekran dışına
        # itiliyor, satırlar çok uzuyordu): her uyumsuzluk tek satır, uzun metin "…" ile kısalır (sütun
        # genişliği elle değiştirilebilir); seçilen satırın bütün metni alttaki ayrıntı kutusunda okunur.
        header = self.disc_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        for col, width in ((4, 110), (5, 260), (6, 260)):
            header.setSectionResizeMode(col, QHeaderView.Interactive)
            self.disc_table.setColumnWidth(col, width)
        header.setStretchLastSection(True)
        self.disc_table.currentCellChanged.connect(lambda row, *_: self._show_disc_detail(row))
        self.disc_detail = QTextBrowser()
        self.disc_detail.setPlaceholderText("Bir uyumsuzluk satırı seçin; bütün açıklama burada görünür.")
        disc_split = QSplitter(Qt.Vertical)
        disc_split.addWidget(self.disc_table)
        disc_split.addWidget(self.disc_detail)
        disc_split.setStretchFactor(0, 3)
        disc_split.setStretchFactor(1, 1)
        self.tabs = QTabWidget()
        self.tabs.addTab(self.tree, "Bloklar")
        self.tabs.addTab(disc_split, "Uyumsuzluklar")
        splitter.addWidget(self.tabs)

        side = QWidget()
        side_layout = QVBoxLayout(side)
        budget_box = QGroupBox("Bütçe")
        form = QFormLayout(budget_box)
        self.block_count = summary_label()
        self.smallest_window = summary_label()
        self.block_budget = summary_label()
        self.largest_block = summary_label()
        form.addRow("Blok sayısı", self.block_count)
        form.addRow("Sınırlayan model", self.smallest_window)
        form.addRow("Blok girdi bütçesi", self.block_budget)
        form.addRow("En büyük blok", self.largest_block)
        side_layout.addWidget(budget_box)
        side_layout.addWidget(self._edit_box(), 3)
        side_layout.addWidget(QLabel("Seçili blok"))
        self.detail = QTextBrowser()
        self.detail.setMinimumHeight(140)
        side_layout.addWidget(self.detail, 2)
        side_layout.addWidget(QLabel("Ayırma notları"))
        self.notes = QListWidget()
        self.notes.setWordWrap(True)
        self.notes.setMaximumHeight(110)
        side_layout.addWidget(self.notes, 1)
        # Sağ panel pencereye sığmazsa öğeler sıkıştırılıp üst üste binmesin (düğme son öneriyi örtüyordu):
        # panel kaydırılabilir bir alanda durur.
        side_scroll = QScrollArea()
        side_scroll.setWidgetResizable(True)
        side_scroll.setFrameShape(QFrame.NoFrame)
        side_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        side_scroll.setWidget(side)
        splitter.addWidget(side_scroll)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        layout.addWidget(splitter, 1)

        self._auto: BlockResult | None = None      # kodun çıkardığı bloklar (düzenlemesiz)
        self._review_task = None
        self.state.rails_changed.connect(self.start_split)
        self.state.board_changed.connect(self.start_split)
        self.refresh_models()
        self.start_split()

    # --- düzenleme paneli ---
    def _edit_box(self) -> QGroupBox:
        box = QGroupBox("Blokları düzenle")
        lay = QVBoxLayout(box)
        row = QHBoxLayout()
        self.review_model = QComboBox()
        self.review_model.setToolTip("Kontrolde kullanılacak model")
        self.review_button = theme.mark(QPushButton("Yapay zekâyla kontrol et"))
        self.review_button.setToolTip("Modele blok özeti gider (entegreler, açıklamalar, arayüz net'leri; ham netlist "
                                      "gitmez). Kopan bağlam ve birleştirme/taşıma/ad önerileri gelir; uygulanmaz.")
        self.review_button.clicked.connect(self.start_review)
        row.addWidget(self.review_model, 1)
        row.addWidget(self.review_button)
        lay.addLayout(row)
        self.suggestion_list = QListWidget()
        self.suggestion_list.setWordWrap(True)
        self.suggestion_list.setMinimumHeight(160)
        # Uzun öneriler satır kaydırır; boyutlar genişlik değişince yeniden hesaplanır ve kaydırma piksel
        # piksel yapılır (son öneri yarım kalmasın).
        self.suggestion_list.setResizeMode(QListView.Adjust)
        self.suggestion_list.setUniformItemSizes(False)
        self.suggestion_list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.suggestion_list.setSizeAdjustPolicy(QAbstractScrollArea.AdjustToContents)
        self.suggestion_list.setMaximumHeight(420)
        self.suggestion_list.itemChanged.connect(lambda _i: self._update_edit_buttons())
        lay.addWidget(self.suggestion_list)
        self.apply_suggestions_button = QPushButton("Seçili önerileri uygula")
        self.apply_suggestions_button.clicked.connect(lambda: self.apply_suggestions())
        lay.addWidget(self.apply_suggestions_button)
        row2 = QHBoxLayout()
        row2.addWidget(QLabel("Hedef blok:"))
        self.target_block = QComboBox()
        self.target_block.currentIndexChanged.connect(lambda _i: self._update_edit_buttons())
        row2.addWidget(self.target_block, 1)
        lay.addLayout(row2)
        row3 = QHBoxLayout()
        self.move_button = QPushButton("Seçili parçayı taşı")
        self.move_button.clicked.connect(lambda: self.move_selected())
        self.new_block_button = QPushButton("Yeni bloğa taşı")
        self.new_block_button.clicked.connect(lambda: self.move_selected(new=True))
        self.merge_button = QPushButton("Seçili bloğu birleştir")
        self.merge_button.clicked.connect(lambda: self.merge_selected())
        for b in (self.move_button, self.new_block_button, self.merge_button):
            row3.addWidget(b)
        lay.addLayout(row3)
        row4 = QHBoxLayout()
        self.rename_edit = QLineEdit()
        self.rename_edit.setPlaceholderText("Yeni blok adı (ör. TIA ölçüm kanalı)")
        self.rename_button = QPushButton("Adı değiştir")
        self.rename_button.clicked.connect(lambda: self.rename_selected())
        row4.addWidget(self.rename_edit, 1)
        row4.addWidget(self.rename_button)
        lay.addLayout(row4)
        row5 = QHBoxLayout()
        self.edit_status = QLabel()
        self.edit_status.setWordWrap(True)
        self.undo_button = theme.mark(QPushButton("Düzenlemeleri geri al"), "danger")
        self.undo_button.clicked.connect(lambda: self.undo_edits())
        row5.addWidget(self.edit_status, 1)
        row5.addWidget(self.undo_button)
        lay.addLayout(row5)
        self._update_edit_buttons()
        return box

    def save_markdown(self, path: str | None = None) -> str | None:
        import re
        from pathlib import Path

        from PySide6.QtWidgets import QFileDialog

        from ...blocks_report import write_blocks_markdown
        board, result = self.state.board, self.state.blocks
        if board is None or result is None:
            return None
        if path is None:
            parent = QFileDialog.getExistingDirectory(self, "Blokların kaydedileceği klasör",
                                                      str(self.config.output_dir or Path.home()))
            if not parent:
                return None
            name = re.sub(r"[^\w-]+", "_", str(board.netlist.board.get("name") or "kart")).strip("_") or "kart"
            path = str(Path(parent) / f"{name}_bloklar")
        try:
            files = write_blocks_markdown(Path(path), board, result, self.state.discrepancies, self.state.block_edits,
                                          self.state.verified_rails)
        except OSError as exc:
            self.edit_status.setText(f"Kaydedilemedi: {exc}")
            return None
        self.edit_status.setText(f"{len(files) - 1} blok ayrı .md dosyası olarak kaydedildi: {path}")
        return path

    def refresh_models(self) -> None:
        from ...llm import usable_models
        current = self.review_model.currentData()
        self.review_model.clear()
        for m in usable_models(self.config):
            self.review_model.addItem(m.display_name, m.model_id)
        if current is not None and self.review_model.findData(current) >= 0:
            self.review_model.setCurrentIndex(self.review_model.findData(current))
        self._update_edit_buttons()

    def _selected(self) -> tuple[str | None, str | None]:
        """(blok kimliği, parça refdes'i — yalnız alt satır seçiliyse)."""
        item = self.tree.currentItem()
        if item is None:
            return None, None
        bid = item.data(0, Qt.UserRole)
        return bid, (item.text(0) if item.parent() is not None else None)

    def _update_edit_buttons(self) -> None:
        has = self.state.blocks is not None
        self.save_md.setEnabled(has)
        bid, ref = self._selected() if has else (None, None)
        target = self.target_block.currentData()
        self.review_button.setEnabled(has and self.review_model.count() > 0 and self._review_task is None)
        self.move_button.setEnabled(bool(ref and target and target != bid))
        self.new_block_button.setEnabled(bool(ref))
        self.merge_button.setEnabled(bool(bid and target and target != bid))
        self.rename_button.setEnabled(bool(bid))
        n = sum(1 for i in range(self.suggestion_list.count())
                if self.suggestion_list.item(i).checkState() == Qt.Checked)
        self.apply_suggestions_button.setEnabled(n > 0)
        self.apply_suggestions_button.setText(f"Seçili önerileri uygula ({n})" if n else "Seçili önerileri uygula")
        self.undo_button.setEnabled(bool(self.state.block_edits))

    def _fill_targets(self) -> None:
        current = self.target_block.currentData()
        self.target_block.blockSignals(True)
        self.target_block.clear()
        for b in (self.state.blocks.blocks if self.state.blocks else []):
            self.target_block.addItem(f"{b.block_id}  {b.name}", b.block_id)
        if current is not None and self.target_block.findData(current) >= 0:
            self.target_block.setCurrentIndex(self.target_block.findData(current))
        self.target_block.blockSignals(False)

    def _apply_edits(self, new_edits: list[dict]) -> bool:
        if self._auto is None or self.state.board is None:
            return False
        edits = list(self.state.block_edits) + new_edits
        result, applied, rejected = apply_block_edits(self.state.board, self.state.verified_rails, self._auto, edits,
                                                      self.config.thresholds.chars_per_token, self.state.discrepancies)
        self.state.block_edits = applied
        self.state.blocks = result
        self.show_result(result)
        self.show_discrepancies(self.state.discrepancies or [])
        done = [e for e in new_edits if e in applied]
        text = f"{len(done)} düzenleme uygulandı." if done else "Düzenleme uygulanmadı."
        bad = [(e, why) for e, why in rejected if e in new_edits]
        if bad:
            text += " Reddedilen: " + "; ".join(f"{describe_edit(e)} ({why})" for e, why in bad)
        self.edit_status.setText(text)
        self._update_edit_buttons()
        return bool(done)

    def move_selected(self, new: bool = False) -> bool:
        bid, ref = self._selected()
        if not ref:
            return False
        if new:
            edit = {"op": "move", "refdes": ref, "to": None, "new_name": self.rename_edit.text().strip() or None}
        else:
            edit = {"op": "move", "refdes": ref, "to": anchor_of(self.state.blocks, self.target_block.currentData())}
        return self._apply_edits([{**edit, "source": "user"}])

    def merge_selected(self) -> bool:
        bid, _ = self._selected()
        target = self.target_block.currentData()
        if not bid or not target or bid == target:
            return False
        anchors = [anchor_of(self.state.blocks, target), anchor_of(self.state.blocks, bid)]
        return self._apply_edits([{"op": "merge", "anchors": anchors, "source": "user"}])

    def rename_selected(self) -> bool:
        bid, _ = self._selected()
        name = self.rename_edit.text().strip()
        if not bid or not name:
            return False
        return self._apply_edits([{"op": "rename", "anchor": anchor_of(self.state.blocks, bid), "name": name,
                                   "source": "user"}])

    def undo_edits(self) -> None:
        self.state.block_edits = []
        if self._auto is not None:
            self._apply_edits([])
        self.edit_status.setText("Düzenlemeler geri alındı; kodun çıkardığı bloklar kullanılıyor.")

    def start_review(self) -> None:
        from ...block_review import run_block_review
        from ...llm import make_client
        board, result = self.state.board, self.state.blocks
        model_id = self.review_model.currentData()
        if board is None or result is None or model_id is None:
            return
        client = make_client(self.config.model(model_id), self.config)
        self.edit_status.setText("Yapay zekâ blokları kontrol ediyor…")
        task = BackgroundTask(lambda _r, _t: run_block_review(board, result, client))
        task.signals.finished.connect(self._on_review_done)
        task.signals.failed.connect(self._on_review_failed)
        self._review_task = task.start()
        self._update_edit_buttons()

    def _on_review_failed(self, message: str) -> None:
        self._review_task = None
        self.edit_status.setText(f"Kontrol başarısız: {message}")
        self._update_edit_buttons()

    def _on_review_done(self, review) -> None:
        from ...block_review import CONF_LABELS
        self._review_task = None
        self.suggestion_list.blockSignals(True)
        self.suggestion_list.clear()
        for bc in review.broken_context:
            text = f"⚠ Kopan bağlam ({', '.join(bc['blocks'])})"
            text += f" – {bc['note']}" if bc.get("note") else ""
            text += f" [{', '.join(bc['nets'][:5])}]" if bc.get("nets") else ""
            item = QListWidgetItem(text)
            item.setForeground(theme.qcolor("warning"))
            item.setFlags(Qt.ItemIsEnabled)
            self.suggestion_list.addItem(item)
        for s in review.suggestions:
            conf = f" ({CONF_LABELS.get(s.confidence)} güven)" if s.confidence else ""
            text = s.text + conf + (f" – {s.reason}" if s.reason else "")
            item = QListWidgetItem(text if s.valid else f"✗ {text} [geçersiz: {s.note}]")
            item.setToolTip(s.reason or "")
            if s.valid:
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Unchecked)
                item.setData(Qt.UserRole, s.edit)
            else:
                item.setFlags(Qt.ItemIsEnabled)
                item.setForeground(theme.qcolor("faint"))
            self.suggestion_list.addItem(item)
        self.suggestion_list.blockSignals(False)
        valid = sum(s.valid for s in review.suggestions)
        self.edit_status.setText(f"Yapay zekâ {len(review.broken_context)} kopan bağlam, {valid} geçerli öneri "
                                 "bildirdi. Uygulamak istediklerinizi işaretleyin." if review.suggestions or
                                 review.broken_context else "Yapay zekâ bir sorun bulmadı.")
        self._update_edit_buttons()

    def apply_suggestions(self) -> bool:
        edits = [self.suggestion_list.item(i).data(Qt.UserRole) for i in range(self.suggestion_list.count())
                 if self.suggestion_list.item(i).checkState() == Qt.Checked]
        edits = [e for e in edits if e]
        ok = self._apply_edits(edits)
        for i in range(self.suggestion_list.count()):
            item = self.suggestion_list.item(i)
            if item.checkState() == Qt.Checked:
                item.setCheckState(Qt.Unchecked)
                item.setFlags(Qt.ItemIsEnabled)
                item.setText("✓ " + item.text())
        self._update_edit_buttons()
        return ok

    def refresh_budget(self) -> int:
        budget, limiter = block_budget(self.config)
        if not budget:
            self.smallest_window.setText("Etkin model yok")
            self.block_budget.setText("-")
            return 0
        model = next(m for m in self.config.models if m.display_name == limiter)
        self.smallest_window.setText(f"{limiter} ({_fmt(model.context_window)} token × {model.input_budget_ratio:g})")
        from ...output_estimate import output_budget
        factor = self.config.thresholds.output_token_factor
        self.block_budget.setText(f"{_fmt(budget)} token girdi; cevap ≤ {_fmt(output_budget(self.config))} token"
                                  + (f" (ölçülen katsayı {factor:g})" if factor > 1 else ""))
        return budget

    def start_split(self) -> None:
        budget = self.refresh_budget()
        self._job += 1
        board, rails = self.state.board, self.state.verified_rails
        if board is None or rails is None:
            self.tree.clear()
            self.detail.clear()
            self.notes.clear()
            self.state.blocks = None
            self._auto = None
            self.state.discrepancies = None
            self.disc_table.setRowCount(0)
            self.disc_detail.clear()
            self.tabs.setTabText(1, "Uyumsuzluklar")
            self.block_count.setText("-")
            self.largest_block.setText("-")
            self.info.setText("Önce 2. adımda netlist'i yükleyin." if board is None else "Önce 3. adımda rayları onaylayın.")
            self.recompute.setEnabled(False)
            return
        if not budget:
            self.info.setText("Ayarlarda en az bir model etkin olmalı.")
            return
        t = self.config.thresholds
        from ...output_estimate import output_budget
        out_budget = output_budget(self.config)
        self.recompute.setEnabled(False)
        self.info.setText("Bloklar hesaplanıyor…")
        patterns = self.config.patterns

        def work(_report, _token):
            found = find_discrepancies(board, rails, patterns)
            result = split_blocks(board, rails, budget, t.chars_per_token, t.block_max_ics,
                                  t.block_min_components, discrepancies=found,
                                  hub_min_nets=t.hub_min_nets, hub_min_ics=t.hub_min_ics,
                                  output_budget=out_budget, output_factor=t.output_token_factor,
                                  local_rail_max=t.local_rail_max)
            return result, found

        task = BackgroundTask(work)
        job = self._job
        task.signals.finished.connect(lambda out: self._on_done(out[0], out[1], job))
        task.signals.failed.connect(lambda msg: (self.info.setText(f"Blok ayırma başarısız: {msg}"),
                                                 self.recompute.setEnabled(True)))
        self._task = task.start()

    def _on_done(self, result: BlockResult, found: list, job: int) -> None:
        if job != self._job:
            return  # bu arada raylar veya netlist değişti
        self.recompute.setEnabled(True)
        self._auto = result
        self.state.discrepancies = found
        self.suggestion_list.clear()
        if self.state.block_edits:
            self._apply_edits([])            # önceki onaylı düzenlemeler yeni hesaplamaya da uygulanır
            return
        self.state.blocks = result
        self.show_result(result)
        self.show_discrepancies(found)
        self._update_edit_buttons()

    def _fit_disc_rows(self) -> None:
        """Her uyumsuzluk tek satır (metin "…" ile kısalır; tamamı ayrıntı kutusunda)."""
        table = self.disc_table
        height = table.fontMetrics().lineSpacing() + 12
        for row in range(table.rowCount()):
            table.setRowHeight(row, height)

    def _show_disc_detail(self, row: int) -> None:
        import html
        table = self.disc_table
        if row < 0 or row >= table.rowCount() or table.item(row, 0) is None:
            self.disc_detail.clear()
            return
        val = [table.item(row, c).text() if table.item(row, c) else "" for c in range(len(DISC_COLUMNS))]
        esc = [html.escape(v) for v in val]
        self.disc_detail.setHtml(
            f"<b>{esc[0]}</b> · {esc[1]} · <b>{esc[2]}</b> · {esc[3]}<br><b>Pinler:</b> {esc[4]}"
            f"<p><b>Datasheet diyor:</b><br>{esc[5]}</p><p><b>Netlist'te:</b><br>{esc[6]}</p>")

    def show_discrepancies(self, found: list) -> None:
        self.disc_table.setSortingEnabled(False)
        self.disc_table.setRowCount(len(found))
        for row, d in enumerate(found):
            values = [d.id, d.block_id or "-", d.refdes, DISC_LABELS.get(d.kind, d.kind), ", ".join(d.pins) or "-",
                      d.datasheet_claim, d.netlist_evidence]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.disc_table.setItem(row, col, item)
        self._fit_disc_rows()
        self.disc_detail.clear()
        self.disc_table.horizontalHeader().setSortIndicator(-1, Qt.AscendingOrder)  # D001'den başlasın
        self.disc_table.setSortingEnabled(True)
        self.tabs.setTabText(1, f"Uyumsuzluklar ({len(found)})")

    def show_result(self, result: BlockResult) -> None:
        board = self.state.board
        # Ağaç temizlenirken Qt seçimi eski (artık olmayan) bloğun satırına taşıyabilir; yenileme bitene kadar
        # seçim sinyali kapalı, sonunda ilk blok seçilir.
        self.tree.blockSignals(True)
        self.tree.clear()
        disc_count: dict[str, int] = {}
        for d in self.state.discrepancies or []:
            if d.block_id:
                disc_count[d.block_id] = disc_count.get(d.block_id, 0) + 1
        for block in result.blocks:
            iface = sum(len(v) for v in block.interfaces.values())
            item = QTreeWidgetItem([
                f"{block.block_id}  {block.name}", KIND_LABELS[block.kind], str(len(block.components)),
                str(len(block.ics)),
                _fmt(block.est_tokens) + (f" ({block.est_calls} çağrı)" if block.est_calls > 1 else ""), str(disc_count.get(block.block_id, 0) or ""),
                ", ".join(block.supply_rails + block.ground),
                str(iface), "⚠ " + " ".join(block.warnings) if block.warnings else "",
            ])
            item.setData(0, Qt.UserRole, block.block_id)
            if block.warnings:
                item.setForeground(8, theme.qcolor("danger"))
            for refdes in block.components:
                comp = board.netlist.components[refdes]
                desc = (comp.value or comp.mpn) if board.category(refdes) == "passive" else (comp.mpn or comp.type)
                desc = desc or ""
                child = QTreeWidgetItem([refdes, CATEGORY_LABELS[board.category(refdes)], desc])
                child.setData(0, Qt.UserRole, block.block_id)
                item.addChild(child)
            self.tree.addTopLevelItem(item)
        self.tree.blockSignals(False)
        over = result.over_budget()
        biggest = max(result.blocks, key=lambda b: b.est_tokens, default=None)
        multi = sum(1 for b in result.blocks if b.est_calls > 1)
        self.block_count.setText(str(len(result.blocks)))
        self.largest_block.setText(f"{biggest.block_id}: {_fmt(biggest.est_tokens)} token" if biggest else "-")
        self.notes.clear()
        self.notes.addItems(result.notes or ["(not yok)"])
        self.info.setText(
            f"{len(result.blocks)} blok." + (f" {len(over)} blok bütçeyi aşıyor, kontrol edin." if over else
                                             " Tüm bloklar bütçe içinde.")
            + (f" {multi} blok tek çağrıya sığmadığı için birden çok çağrıda üretilecek (bloklar bölünmedi)."
               if multi else "")
        )
        if result.notes and self.state.block_edits:
            self.info.setText(self.info.text() + f" {len(self.state.block_edits)} düzenleme uygulanmış.")
        self._fill_targets()
        if self.tree.topLevelItemCount():
            self.tree.setCurrentItem(self.tree.topLevelItem(0))
        self._show_detail(self.tree.currentItem())

    def _show_detail(self, item: QTreeWidgetItem | None, _prev=None) -> None:
        self._update_edit_buttons()
        result = self.state.blocks
        if item is None or result is None:
            self.detail.clear()
            return
        # Düzenleme uygulanınca bloklar yeniden hesaplanır; ağaç yenilenmeden önce eski (artık olmayan)
        # bloğun satırı seçili olabilir (birleşen/silinen blok): ayrıntı boş kalır, ağaç yenilenince dolar.
        block = next((b for b in result.blocks if b.block_id == item.data(0, Qt.UserRole)), None)
        if block is None:
            self.detail.clear()
            return
        labels = {"inputs": "Girişler", "outputs": "Çıkışlar", "control": "Kontrol", "unknown": "Yönü belirsiz"}
        lines = [f"<b>{block.block_id} · {block.name}</b>",
                 f"Besleme: {', '.join(block.supply_rails) or '-'}<br>Ground: {', '.join(block.ground) or '-'}",
                 f"Entegreler: {', '.join(block.ics) or '-'}"]
        for key, title in labels.items():
            items = block.interfaces[key]
            if not items:
                continue
            rows = []
            for it in items:
                other = it.get("to_block") or it.get("from_block") or it.get("blocks") or []
                rows.append(f"{it['net']} ↔ {', '.join(other)}")
            lines.append(f"<b>{title}</b><br>" + "<br>".join(rows))
        found = [d for d in self.state.discrepancies or [] if d.block_id == block.block_id]
        if found:
            lines.append("<b>Uyumsuzluklar</b><br>" + "<br>".join(
                f"{d.id} {d.refdes}: {DISC_LABELS.get(d.kind, d.kind)}" for d in found))
        if block.est_calls > 1:
            lines.append(f"<b>Üretim</b><br>Tek çağrıya sığmıyor ({block.call_note}); blok bölünmeden "
                         f"~{block.est_calls} çağrıda üretilir. Her çağrıda bloğun tüm bağlantısı vardır, "
                         "datasheet'ler parça gruplarına dağıtılır.")
        if block.warnings:
            lines.append("<b>Uyarı</b><br>" + "<br>".join(block.warnings))
        self.detail.setHtml("<p>" + "</p><p>".join(lines) + "</p>")

    def showEvent(self, event) -> None:  # noqa: N802 - Qt adı
        self.refresh_budget()
        super().showEvent(event)
