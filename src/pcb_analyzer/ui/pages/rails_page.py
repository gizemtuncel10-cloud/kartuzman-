"""Ekran 3: Besleme ve ground onayı (SPEC 5 Adım 1, 9.3)."""
from __future__ import annotations

import copy

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel,
    QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ...config import AppConfig
from ...rails import (
    GROUND, GROUND_KIND_LABELS, GROUND_KINDS, KIND_LABELS, MAIN, RAIL_KINDS, REJECTED, SOURCE_LABELS,
    RailCandidate, detect_rails, diff_rails, manual_candidate, verified_rails,
)
from ..state import AppState
from .. import theme
from ..widgets import PageHeader
from ..workers import BackgroundTask

COL_CHECK, COL_NET, COL_ICS, COL_PINS, COL_KIND, COL_GROUND, COL_VOLT, COL_LINK, COL_SOURCE, COL_WARN = range(10)
RAIL_COLUMNS = [
    "Onay", "Net adı", "Entegre", "Bağlı IC pinleri", "Tür", "Ground türü",
    "Gerilim (V)", "Bloklarda bağlantı", "Tespit kaynağı", "Uyarı / model notu",
]
LINK_TOOLTIP = ("İşaretliyse bu ray blok ayırmada bağlantı sayılır: rayı üreten devre (regülatör, ferrit, yük "
                "anahtarı) ile beslediği parçalar aynı blokta kalır. Ortak raylar (GND, birçok parçayı besleyen, "
                "kart dışından gelen) işaretsiz olmalı, yoksa kart tek bloğa yapışır.")
WARNING_MARK = "⚠ "


def parse_voltage_text(text: str) -> tuple[bool, float | None]:
    """'5', '-5', '3,3', '' -> (geçerli mi, değer)."""
    text = text.strip().replace(",", ".").rstrip("Vv").strip()
    if not text:
        return True, None
    try:
        return True, float(text)
    except ValueError:
        return False, None


def _format_voltage(value: float | None) -> str:
    return "" if value is None else f"{value:g}"


def _ro_item(text: str, tooltip: str | None = None) -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    item.setFlags(item.flags() & ~Qt.ItemIsEditable)
    if tooltip:
        item.setToolTip(tooltip)
    return item


class RailTable(QTableWidget):
    """Ray adaylarını düzenlenebilir satırlar olarak gösterir."""

    edited = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(0, len(RAIL_COLUMNS), parent)
        self.setHorizontalHeaderLabels(RAIL_COLUMNS)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.verticalHeader().setVisible(False)
        header = self.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        for col, width in ((COL_PINS, 160), (COL_SOURCE, 150)):
            header.setSectionResizeMode(col, QHeaderView.Interactive)
            self.setColumnWidth(col, width)
        header.setSectionResizeMode(COL_WARN, QHeaderView.Stretch)
        self.setWordWrap(True)
        self._rows: list[RailCandidate] = []
        self._loading = False
        self._link_info: dict = {}
        self.itemChanged.connect(self._on_item_changed)
        # Net adları kopyalanabilir (kullanıcı isteği, 2026-12-01): Ctrl+C seçili satırların net adlarını,
        # sağ tık menüsü tıklanan ya da seçili satırların net adlarını panoya yazar ("(olası)" eki olmadan).
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._context_menu)

    def selected_nets(self) -> list[str]:
        rows = sorted({i.row() for i in self.selectedIndexes()})
        return [self._rows[r].net for r in rows if 0 <= r < len(self._rows)]

    def copy_nets(self, nets: list[str]) -> str:
        from PySide6.QtWidgets import QApplication, QToolTip
        from PySide6.QtGui import QCursor
        text = "\n".join(nets)
        if text:
            QApplication.clipboard().setText(text)
            QToolTip.showText(QCursor.pos(), f"Kopyalandı: {nets[0]}" if len(nets) == 1
                              else f"{len(nets)} net adı kopyalandı", self)
        return text

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt adı
        from PySide6.QtGui import QKeySequence
        if event.matches(QKeySequence.Copy):
            self.copy_nets(self.selected_nets())
            return
        super().keyPressEvent(event)

    def _context_menu(self, pos) -> None:
        from PySide6.QtWidgets import QMenu
        row = self.rowAt(pos.y())
        menu = QMenu(self)
        if 0 <= row < len(self._rows):
            net = self._rows[row].net
            menu.addAction(f"Net adını kopyala: {net}", lambda: self.copy_nets([net]))
        selected = self.selected_nets()
        if len(selected) > 1:
            menu.addAction(f"Seçili {len(selected)} net adını kopyala", lambda: self.copy_nets(selected))
        if not menu.isEmpty():
            menu.exec(self.viewport().mapToGlobal(pos))

    def set_candidates(self, candidates: list[RailCandidate]) -> None:
        self._loading = True
        self._rows = [copy.deepcopy(c) for c in candidates]
        self.setRowCount(0)
        for cand in self._rows:
            self._append_row(cand)
        self.resizeRowsToContents()
        self._loading = False

    def add_candidate(self, cand: RailCandidate) -> None:
        self._loading = True
        self._rows.append(copy.deepcopy(cand))
        self._append_row(self._rows[-1])
        self.resizeRowsToContents()
        self._loading = False
        self.edited.emit()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt adı
        super().resizeEvent(event)
        self.resizeRowsToContents()   # sarılan uyarı metni genişliğe göre yeniden ölçülür

    def candidates(self) -> list[RailCandidate]:
        return [copy.deepcopy(c) for c in self._rows]

    def invalid_voltages(self) -> list[str]:
        bad = []
        for row, cand in enumerate(self._rows):
            ok, _ = parse_voltage_text(self.item(row, COL_VOLT).text())
            if not ok:
                bad.append(cand.net)
        return bad

    def _append_row(self, cand: RailCandidate) -> None:
        row = self.rowCount()
        self.insertRow(row)

        check = QTableWidgetItem()
        check.setFlags((check.flags() | Qt.ItemIsUserCheckable) & ~Qt.ItemIsEditable)
        check.setCheckState(Qt.Checked if cand.checked else Qt.Unchecked)
        self.setItem(row, COL_CHECK, check)

        net_text = cand.net + ("  (olası)" if cand.possible else "")
        self.setItem(row, COL_NET, _ro_item(net_text, f"{cand.net}\nKopyalamak için satırı seçip Ctrl+C ya da sağ tık."))
        self.setItem(row, COL_ICS, _ro_item(str(cand.ic_count)))
        pins = ", ".join(cand.ic_pins)
        evidence = "\n".join(f"{KIND_LABELS[k]}: {', '.join(v)}" for k, v in cand.pin_evidence.items())
        self.setItem(row, COL_PINS, _ro_item(pins or "-", (pins + ("\n\nDatasheet pinleri:\n" + evidence if evidence else "")) or None))

        kind_box = QComboBox()
        for kind in RAIL_KINDS:
            kind_box.addItem(KIND_LABELS[kind], kind)
        kind_box.setCurrentIndex(RAIL_KINDS.index(cand.kind))
        kind_box.currentIndexChanged.connect(lambda _i, c=cand, b=kind_box: self._on_kind(c, b))
        self.setCellWidget(row, COL_KIND, kind_box)

        ground_box = QComboBox()
        for gk in (None, *GROUND_KINDS):
            ground_box.addItem(GROUND_KIND_LABELS[gk], gk)
        ground_box.setCurrentIndex(ground_box.findData(cand.ground_kind) if cand.ground_kind else 0)
        ground_box.setEnabled(cand.kind == GROUND)
        ground_box.currentIndexChanged.connect(lambda _i, c=cand, b=ground_box: self._on_ground(c, b))
        self.setCellWidget(row, COL_GROUND, ground_box)

        volt = QTableWidgetItem(_format_voltage(cand.nominal_voltage))
        volt.setToolTip("Boş bırakılabilir. Ondalık için nokta veya virgül kullanın.")
        self.setItem(row, COL_VOLT, volt)

        link = QTableWidgetItem()
        link.setFlags((link.flags() | Qt.ItemIsUserCheckable) & ~Qt.ItemIsEditable)
        self.setItem(row, COL_LINK, link)
        self._show_link(row, cand)

        sources = ", ".join(SOURCE_LABELS.get(s, s) for s in cand.detected_by)
        self.setItem(row, COL_SOURCE, _ro_item(sources))
        lines = ([WARNING_MARK + cand.warning] if cand.warning else []) + ([cand.model_note] if cand.model_note else [])
        warn = _ro_item("\n".join(lines), "\n".join(lines) or None)
        if cand.warning:
            warn.setForeground(theme.qcolor("danger"))
        self.setItem(row, COL_WARN, warn)

    def set_link_info(self, info: dict) -> None:
        """Koddaki yerel ray önerisi (local_rails.analyse_local_rails): kullanıcı seçmediyse kutu buna göre."""
        self._link_info = info
        self._loading = True
        for row, cand in enumerate(self._rows):
            self._show_link(row, cand)
        self._loading = False

    def _show_link(self, row: int, cand: RailCandidate) -> None:
        item = self.item(row, COL_LINK)
        if item is None:
            return
        info = self._link_info.get(cand.net)
        suggested = bool(info and info.local)
        on = cand.block_link if cand.block_link is not None else suggested
        item.setCheckState(Qt.Checked if on else Qt.Unchecked)
        enabled = cand.kind not in (GROUND, "not_rail")
        flags = item.flags()
        item.setFlags(flags | Qt.ItemIsEnabled if enabled else flags & ~Qt.ItemIsEnabled)
        text = ("Öneri: yerel ray. " if suggested else "Öneri: ortak ray. ") + (info.reason if info else "")
        if cand.block_link is not None and cand.block_link != suggested:
            text += " (sizin seçiminiz)"
        item.setText("yerel" if on else "ortak")
        item.setToolTip(text.strip() + "\n\n" + LINK_TOOLTIP)

    def _row_of(self, cand: RailCandidate) -> int:
        return next(i for i, c in enumerate(self._rows) if c is cand)

    def _on_kind(self, cand: RailCandidate, box: QComboBox) -> None:
        cand.kind = box.currentData()
        ground_box = self.cellWidget(self._row_of(cand), COL_GROUND)
        ground_box.setEnabled(cand.kind == GROUND)
        if cand.kind != GROUND:
            ground_box.setCurrentIndex(0)
        elif cand.nominal_voltage is None:
            cand.nominal_voltage = 0.0
            self.item(self._row_of(cand), COL_VOLT).setText("0")
        self.edited.emit()

    def _on_ground(self, cand: RailCandidate, box: QComboBox) -> None:
        cand.ground_kind = box.currentData()
        self.edited.emit()

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading:
            return
        cand = self._rows[item.row()]
        if item.column() == COL_CHECK:
            cand.checked = item.checkState() == Qt.Checked
        elif item.column() == COL_LINK:
            on = item.checkState() == Qt.Checked
            info = self._link_info.get(cand.net)
            cand.block_link = None if on == bool(info and info.local) else on
            self._loading = True
            self._show_link(item.row(), cand)
            self._loading = False
        elif item.column() == COL_VOLT:
            ok, value = parse_voltage_text(item.text())
            item.setBackground(Qt.transparent if ok else _bad_bg())
            if ok:
                cand.nominal_voltage = value
        else:
            return
        self.edited.emit()

    # Testler ve arayüz için yardımcılar
    def set_checked(self, net: str, checked: bool) -> None:
        row = next(i for i, c in enumerate(self._rows) if c.net == net)
        self.item(row, COL_CHECK).setCheckState(Qt.Checked if checked else Qt.Unchecked)

    def set_kind(self, net: str, kind: str) -> None:
        row = next(i for i, c in enumerate(self._rows) if c.net == net)
        box: QComboBox = self.cellWidget(row, COL_KIND)
        box.setCurrentIndex(RAIL_KINDS.index(kind))

    def set_block_link(self, net: str, on: bool) -> None:
        row = next(i for i, c in enumerate(self._rows) if c.net == net)
        self.item(row, COL_LINK).setCheckState(Qt.Checked if on else Qt.Unchecked)

    def link_state(self, net: str) -> bool:
        row = next(i for i, c in enumerate(self._rows) if c.net == net)
        return self.item(row, COL_LINK).checkState() == Qt.Checked

    def set_voltage_text(self, net: str, text: str) -> None:
        row = next(i for i, c in enumerate(self._rows) if c.net == net)
        self.item(row, COL_VOLT).setText(text)


class RailsPage(QWidget):
    def __init__(self, config: AppConfig, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.config = config
        self.state = state
        layout = QVBoxLayout(self)
        layout.addWidget(PageHeader(
            "3. Besleme ve ground onayı",
            "Analiz başlamadan önce besleme ve ground net'lerini onaylayın. İşaretli satırlar "
            "'kullanıcı doğrulamış gerçek' olarak tüm modellere verilir. Tür, ground türü ve gerilim "
            "düzenlenebilir. Uyarılı satırlarda ad ile bağlı entegre pinleri çelişiyor. İsterseniz "
            "'Yapay zekâya sor' ile modelin önerdiği net'leri de ekleyebilirsiniz (işaretsiz gelir).",
        ))

        self.info = QLabel("Önce 2. adımda netlist'i yükleyin.")
        layout.addWidget(self.info)

        self.table = RailTable()
        layout.addWidget(self.table, 3)

        self.rejected_toggle = QCheckBox("Elenenler (bir entegrenin besleme/ground pinine bağlı, kurala uymayan net'ler)")
        layout.addWidget(self.rejected_toggle)
        self.rejected_table = RailTable()
        self.rejected_table.setVisible(False)
        layout.addWidget(self.rejected_table, 0)
        self.rejected_toggle.toggled.connect(self._toggle_rejected)
        self._layout = layout

        ai_row = QHBoxLayout()
        ai_row.addWidget(QLabel("Yapay zekâ önerisi:"))
        self.ai_model = QComboBox()
        self.ai_button = QPushButton("Yapay zekâya sor")
        self.ai_button.setToolTip(
            "Ad deseni ve net sınıfının kaçırdığı besleme/ground net'lerini modele sorar. Modele her net için ad, "
            "bağlı entegre pinleri ve pasif sayıları gider. Öneriler işaretsiz eklenir; kararı siz verirsiniz.")
        self.ai_button.clicked.connect(lambda: self.ask_model())
        self.ai_status = QLabel()
        self.ai_status.setWordWrap(True)
        ai_row.addWidget(self.ai_model)
        ai_row.addWidget(self.ai_button)
        ai_row.addWidget(self.ai_status, 1)
        layout.addLayout(ai_row)
        self._ai_task = None

        buttons = QHBoxLayout()
        self.add_net = QPushButton("Listede olmayan net ekle…")
        self.add_net.clicked.connect(self._add_net)
        self.redetect = QPushButton("Yeniden tespit et")
        self.redetect.setToolTip("Ayarlardaki desen ve eşiklerle listeyi baştan oluşturur; yaptığınız değişiklikler silinir.")
        self.redetect.clicked.connect(self.refresh)
        self.status = QLabel()
        self.confirm = theme.mark(QPushButton("Rayları onayla"))
        self.confirm.clicked.connect(self.confirm_rails)
        buttons.addWidget(self.add_net)
        buttons.addWidget(self.redetect)
        buttons.addWidget(self.status, 1)
        buttons.addWidget(self.confirm)
        layout.addLayout(buttons)

        self.table.edited.connect(self._on_edited)
        self.rejected_table.edited.connect(self._on_edited)
        state.board_changed.connect(self.refresh)
        self.refresh_models()
        self.refresh()

    def refresh_models(self) -> None:
        from ...llm import usable_models
        current = self.ai_model.currentData()
        self.ai_model.clear()
        for m in usable_models(self.config):
            self.ai_model.addItem(m.display_name, m.model_id)
        if current is not None and self.ai_model.findData(current) >= 0:
            self.ai_model.setCurrentIndex(self.ai_model.findData(current))
        self._update_ai_button()

    def _update_ai_button(self) -> None:
        self.ai_button.setEnabled(self.state.board is not None and self.ai_model.count() > 0
                                  and self._ai_task is None)

    def ask_model(self, client=None) -> bool:
        """Seçili modele ray önerisi sorar (arka planda). ``client`` testler içindir."""
        from ...llm import make_client
        from ...rail_inference import run_rail_inference
        board = self.state.board
        model_id = self.ai_model.currentData()
        if board is None or self._ai_task is not None or (client is None and model_id is None):
            return False
        client = client or make_client(self.config.model(model_id), self.config)
        current = self.all_candidates()
        self.ai_status.setText("Model net'leri inceliyor…")
        task = BackgroundTask(lambda report, token: run_rail_inference(board, current, client, report=report,
                                                                       token=token))
        task.signals.progress.connect(lambda done, total, msg: self.ai_status.setText(msg))
        task.signals.finished.connect(self._on_suggestions)
        task.signals.failed.connect(self._on_ai_failed)
        self._ai_task = task.start()
        self._update_ai_button()
        return True

    def _on_suggestions(self, result) -> None:
        from ...rail_inference import apply_suggestions
        self._ai_task = None
        suggestions, errors = result
        board = self.state.board
        current = self.all_candidates()
        listed = {c.net for c in current}
        accepted = [s for s in suggestions if s.accepted]
        updated = apply_suggestions(board, current, suggestions)
        # Değişiklik logu için başlangıç listesi de önerilerle güncellenir: modelin eklediği satırları
        # kullanıcı işaretlerse bu "elle eklendi" değil "işaretlendi" olarak kaydedilir.
        self.state.rail_candidates = apply_suggestions(board, self.state.rail_candidates, suggestions)
        self.table.set_candidates([c for c in updated if c.section == MAIN])
        self.rejected_table.set_candidates([c for c in updated if c.section != MAIN])
        self._update_info(updated)
        new = sum(1 for s in accepted if s.net not in listed)
        rejected = len(suggestions) - len(accepted)
        parts = [f"Model {len(accepted)} net önerdi ({new} yeni, {len(accepted) - new} listede vardı)."]
        if rejected:
            parts.append(f"{rejected} öneri geçersiz olduğu için alınmadı.")
        if errors:
            parts.append("Hatalar: " + "; ".join(errors))
        if accepted:
            parts.append("Yeni öneriler işaretsiz; kontrol edip işaretleyin.")
        parts.append("Otomatik adlı net'ler ($N…) sorulmaz.")
        self.ai_status.setText(" ".join(parts))
        self._update_ai_button()
        self._on_edited()

    def _on_ai_failed(self, message: str) -> None:
        self._ai_task = None
        self.ai_status.setText(f"Model önerisi alınamadı: {message}")
        self._update_ai_button()

    def _toggle_rejected(self, on: bool) -> None:
        self.rejected_table.setVisible(on)
        self._layout.setStretchFactor(self.rejected_table, 1 if on else 0)

    def refresh(self) -> None:
        board = self.state.board
        has_board = board is not None
        for w in (self.add_net, self.redetect, self.confirm):
            w.setEnabled(has_board)
        self._update_ai_button()
        self.ai_status.clear()
        if not has_board:
            self.table.set_candidates([])
            self.rejected_table.set_candidates([])
            self.info.setText("Önce 2. adımda netlist'i yükleyin.")
            self.status.clear()
            return
        candidates = detect_rails(board, self.config.patterns, self.config.thresholds.rail_ic_count)
        self.state.rail_candidates = candidates
        main = [c for c in candidates if c.section == MAIN]
        rejected = [c for c in candidates if c.section == REJECTED]
        self.table.set_candidates(main)
        self.rejected_table.set_candidates(rejected)
        self._update_link_info()
        self._update_info(candidates)
        self.state.set_verified_rails(None, [])
        self._set_status("Henüz onaylanmadı.", ok=None)

    def _update_info(self, candidates: list[RailCandidate]) -> None:
        main = [c for c in candidates if c.section == MAIN]
        rejected = len(candidates) - len(main)
        self.rejected_toggle.setText(
            f"Elenenler ({rejected}): bir entegrenin besleme/ground pinine bağlı, kurala uymayan net'ler")
        warned = sum(1 for c in candidates if c.warning)
        self.info.setText(
            f"{len(main)} aday, {sum(c.checked for c in main)} tanesi işaretli"
            + (f". {warned} satırda uyarı var, kontrol edin." if warned else ".")
        )

    def all_candidates(self) -> list[RailCandidate]:
        return self.table.candidates() + self.rejected_table.candidates()

    def _add_net(self) -> None:
        board = self.state.board
        listed = {c.net for c in self.all_candidates()}
        options = sorted(n for n in board.netlist.nets if n not in listed)
        if not options:
            return
        name, ok = QInputDialog.getItem(self, "Net ekle", "Net adı:", options, 0, True)
        if ok and name in board.netlist.nets and name not in listed:
            self.table.add_candidate(manual_candidate(board, name))

    def _update_link_info(self) -> None:
        """Yerel ray önerisini güncel (işaretli) satırlarla yeniden hesaplar."""
        board = self.state.board
        limit = self.config.thresholds.local_rail_max
        if board is None or limit <= 0:
            info = {}
        else:
            from ...local_rails import analyse_local_rails
            rails = [c.to_verified(False) for c in self.all_candidates() if c.checked and c.kind != "not_rail"]
            try:
                info = analyse_local_rails(board, rails, limit)
            except Exception:   # noqa: BLE001 - öneri yalnız yardımcı; hata ekranı durdurmasın
                info = {}
        self.table.set_link_info(info)
        self.rejected_table.set_link_info(info)

    def _on_edited(self) -> None:
        self._update_link_info()
        if self.state.verified_rails is not None:
            self.state.set_verified_rails(None, [])
        self._set_status("Değişiklik var, onaylamayı unutmayın.", ok=None)

    def confirm_rails(self) -> bool:
        bad = self.table.invalid_voltages() + self.rejected_table.invalid_voltages()
        if bad:
            QMessageBox.warning(self, "Geçersiz gerilim", "Şu satırlarda gerilim sayı değil:\n" + "\n".join(bad))
            return False
        final = self.all_candidates()
        rails = verified_rails(self.state.rail_candidates, final)
        if not any(r["type"] == GROUND for r in rails):
            answer = QMessageBox.question(
                self, "Ground yok", "Onaylanan listede hiç ground yok. Yine de devam edilsin mi?"
            )
            if answer != QMessageBox.Yes:
                return False
        edits = diff_rails(self.state.rail_candidates, final)
        self.state.set_verified_rails(rails, edits)
        self._set_status(f"{len(rails)} ray onaylandı, {len(edits)} değişiklik kaydedildi.", ok=True)
        return True

    def _set_status(self, text: str, ok: bool | None) -> None:
        color = {True: theme.color("success"), False: theme.color("danger"), None: ""}[ok]
        self.status.setStyleSheet(f"color: {color};" if color else "")
        self.status.setText(text)


def _bad_bg():
    c = theme.qcolor("danger")
    c.setAlpha(90)
    return c
