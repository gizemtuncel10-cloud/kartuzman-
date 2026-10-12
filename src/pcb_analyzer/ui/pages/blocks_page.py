"""Ekran 4: Blok önizleme (SPEC 5 Adım 2, 9.4)."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QListWidget, QPushButton, QSplitter,
    QTextBrowser, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ...blocks import KIND_LABELS, BlockResult, split_blocks
from ...config import AppConfig
from ...netlist.classify import CATEGORY_LABELS
from ...tokens import block_budget
from ..state import AppState
from ..widgets import PageHeader, summary_label
from ..workers import BackgroundTask

BLOCK_COLUMNS = ["Blok / parça", "Tür / sınıf", "Parça sayısı / değer", "Entegre", "Tahmini token", "Raylar", "Arayüz net'i", "Uyarı"]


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
            "4. Blok önizleme",
            "Bloklar kodla, onaylanan raylar çıkarılarak bağlantı grafiğinden ayrılır. Modeller blok "
            "sınırlarını değiştirmez. Blok sınırlarını mühendis gözüyle kontrol edin.",
        ))
        top = QHBoxLayout()
        self.info = QLabel()
        self.recompute = QPushButton("Yeniden hesapla")
        self.recompute.clicked.connect(self.start_split)
        top.addWidget(self.info, 1)
        top.addWidget(self.recompute)
        layout.addLayout(top)

        splitter = QSplitter(Qt.Horizontal)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(BLOCK_COLUMNS))
        self.tree.setHeaderLabels(BLOCK_COLUMNS)
        self.tree.header().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.tree.header().setStretchLastSection(True)
        self.tree.currentItemChanged.connect(self._show_detail)
        splitter.addWidget(self.tree)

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
        side_layout.addWidget(QLabel("Seçili blok"))
        self.detail = QTextBrowser()
        side_layout.addWidget(self.detail, 2)
        side_layout.addWidget(QLabel("Ayırma notları"))
        self.notes = QListWidget()
        self.notes.setWordWrap(True)
        side_layout.addWidget(self.notes, 1)
        splitter.addWidget(side)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        layout.addWidget(splitter, 1)

        self.state.rails_changed.connect(self.start_split)
        self.state.board_changed.connect(self.start_split)
        self.start_split()

    def refresh_budget(self) -> int:
        budget, limiter = block_budget(self.config)
        if not budget:
            self.smallest_window.setText("Etkin model yok")
            self.block_budget.setText("-")
            return 0
        model = next(m for m in self.config.models if m.display_name == limiter)
        self.smallest_window.setText(f"{limiter} ({_fmt(model.context_window)} token × {model.input_budget_ratio:g})")
        self.block_budget.setText(f"{_fmt(budget)} token")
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
            self.block_count.setText("-")
            self.largest_block.setText("-")
            self.info.setText("Önce 2. adımda netlist'i yükleyin." if board is None else "Önce 3. adımda rayları onaylayın.")
            self.recompute.setEnabled(False)
            return
        if not budget:
            self.info.setText("Ayarlarda en az bir model etkin olmalı.")
            return
        t = self.config.thresholds
        self.recompute.setEnabled(False)
        self.info.setText("Bloklar hesaplanıyor…")
        task = BackgroundTask(lambda _r, _t: split_blocks(
            board, rails, budget, t.chars_per_token, t.block_max_ics, t.block_min_components))
        job = self._job
        task.signals.finished.connect(lambda result: self._on_done(result, job))
        task.signals.failed.connect(lambda msg: (self.info.setText(f"Blok ayırma başarısız: {msg}"),
                                                 self.recompute.setEnabled(True)))
        self._task = task.start()

    def _on_done(self, result: BlockResult, job: int) -> None:
        if job != self._job:
            return  # bu arada raylar veya netlist değişti
        self.recompute.setEnabled(True)
        self.state.blocks = result
        self.show_result(result)

    def show_result(self, result: BlockResult) -> None:
        board = self.state.board
        self.tree.clear()
        for block in result.blocks:
            iface = sum(len(v) for v in block.interfaces.values())
            item = QTreeWidgetItem([
                f"{block.block_id}  {block.name}", KIND_LABELS[block.kind], str(len(block.components)),
                str(len(block.ics)), _fmt(block.est_tokens), ", ".join(block.supply_rails + block.ground),
                str(iface), "⚠ " + " ".join(block.warnings) if block.warnings else "",
            ])
            item.setData(0, Qt.UserRole, block.block_id)
            if block.warnings:
                item.setForeground(7, Qt.darkRed)
            for refdes in block.components:
                comp = board.netlist.components[refdes]
                desc = (comp.value or comp.mpn) if board.category(refdes) == "passive" else (comp.mpn or comp.type)
                desc = desc or ""
                child = QTreeWidgetItem([refdes, CATEGORY_LABELS[board.category(refdes)], desc])
                child.setData(0, Qt.UserRole, block.block_id)
                item.addChild(child)
            self.tree.addTopLevelItem(item)
        over = result.over_budget()
        biggest = max(result.blocks, key=lambda b: b.est_tokens, default=None)
        self.block_count.setText(str(len(result.blocks)))
        self.largest_block.setText(f"{biggest.block_id}: {_fmt(biggest.est_tokens)} token" if biggest else "-")
        self.notes.clear()
        self.notes.addItems(result.notes or ["(not yok)"])
        self.info.setText(
            f"{len(result.blocks)} blok." + (f" {len(over)} blok bütçeyi aşıyor, kontrol edin." if over else
                                             " Tüm bloklar bütçe içinde.")
        )
        if self.tree.topLevelItemCount():
            self.tree.setCurrentItem(self.tree.topLevelItem(0))

    def _show_detail(self, item: QTreeWidgetItem | None, _prev=None) -> None:
        result = self.state.blocks
        if item is None or result is None:
            self.detail.clear()
            return
        block = next(b for b in result.blocks if b.block_id == item.data(0, Qt.UserRole))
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
        if block.warnings:
            lines.append("<b>Uyarı</b><br>" + "<br>".join(block.warnings))
        self.detail.setHtml("<p>" + "</p><p>".join(lines) + "</p>")

    def showEvent(self, event) -> None:  # noqa: N802 - Qt adı
        self.refresh_budget()
        super().showEvent(event)
