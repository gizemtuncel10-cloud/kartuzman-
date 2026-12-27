"""Ekran 6: Sonuç (SPEC 5 Adım 5-8, 9.6)."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFileDialog, QFormLayout, QMessageBox, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QListWidget,
    QPushButton, QTableWidget, QTableWidgetItem, QTabWidget, QTextBrowser, QVBoxLayout, QWidget,
)

from ...config import AppConfig
from ..state import AppState
from .. import theme
from ..widgets import PageHeader, summary_label
from ..workers import BackgroundTask

SUMMARY_TITLES = [("executive", "Yönetici özeti"), ("technical", "Teknik açıklama"),
                  ("power_architecture", "Güç mimarisi"), ("signal_chain", "Sinyal zinciri"),
                  ("interfaces", "Arayüzler"), ("test_considerations", "Test değerlendirmesi"), ("risks", "Riskler")]

OUTPUT_FILES = [
    "KARTNO_<model adı>_analiz.json", "KARTNO_merged_analiz.json",
    "KARTNO_scoring_log.md/.json", "KARTNO_test_plan.xlsx/.csv", "bloklar/ (blok başına .md)",
    "KARTNO_schematic_analysis.pdf", "KARTNO_design_control.*",
]
PLAN_COLUMNS = ["id", "category", "block_id", "net", "point", "access", "expected_text", "min", "max",
                "condition", "source", "note"]


class ResultsPage(QWidget):
    def __init__(self, config: AppConfig, state: AppState | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.config = config
        self.state = state or AppState()
        layout = QVBoxLayout(self)
        layout.addWidget(PageHeader(
            "6. Sonuç",
            "Blok skorları, tartışmalı bloklar ve kazanan. Birleştirilmiş JSON ile tek model "
            "kazananı arasındaki farka bakarak hangisine güveneceğinize siz karar verin.",
        ))

        decision = QGroupBox("Karar")
        form = QFormLayout(decision)
        self.overall_winner = summary_label()
        self.merged_score = summary_label()
        self.best_single_score = summary_label()
        self.score_diff = summary_label()
        self.comment = summary_label()
        self.comment.setWordWrap(True)
        form.addRow("Genel kazanan (tüm JSON)", self.overall_winner)
        form.addRow("Birleştirilmiş JSON skoru", self.merged_score)
        form.addRow("Tek model kazananı skoru", self.best_single_score)
        form.addRow("Fark", self.score_diff)
        form.addRow("Yorum", self.comment)
        layout.addWidget(decision)

        tabs = QTabWidget()
        self.score_table = QTableWidget(0, 0)
        self.score_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.score_table.verticalHeader().setVisible(False)
        tabs.addTab(self.score_table, "Skor tablosu")
        self.disputed_list = QListWidget()
        self.disputed_list.setWordWrap(True)
        tabs.addTab(self.disputed_list, "Tartışmalı bloklar")
        self.log_browser = QTextBrowser()
        self.log_browser.setPlaceholderText("scoring_log.md burada görüntülenecek.")
        tabs.addTab(self.log_browser, "Skor logu")
        summary_tab = QWidget()
        st = QVBoxLayout(summary_tab)
        row = QHBoxLayout()
        row.addWidget(QLabel("Özeti yazan model:"))
        self.writer_combo = QComboBox()
        self.rewrite_button = QPushButton("Özeti yeniden yaz")
        self.rewrite_button.clicked.connect(self.rewrite_summary)
        self.rewrite_status = QLabel()
        row.addWidget(self.writer_combo)
        row.addWidget(self.rewrite_button)
        row.addWidget(self.rewrite_status, 1)
        st.addLayout(row)
        self.summary_browser = QTextBrowser()
        st.addWidget(self.summary_browser, 1)
        tabs.addTab(summary_tab, "Kart özeti")
        self.plan_table = QTableWidget(0, 0)
        self.plan_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.plan_table.verticalHeader().setVisible(False)
        self.plan_table.setToolTip("Birleştirilmiş JSON'daki test_knowledge.test_plan. Aynısı çıktı klasöründe "
                                   "test_plan.xlsx ve test_plan.csv olarak yazılır.")
        tabs.addTab(self.plan_table, "Test planı")
        self._task = None
        self.tabs = tabs
        layout.addWidget(tabs, 1)

        buttons = QHBoxLayout()
        self.action_status = QLabel()
        self.clear_cache = theme.mark(QPushButton("Çalışma kayıtlarını sil"), "danger")
        self.clear_cache.setToolTip("Çıktı klasöründeki .pcb_run klasörünü (ilerleme kaydı ve modellerin ham "
                                    "cevapları) siler. Çıktı JSON'ları ve loglar kalır.")
        self.open_folder = QPushButton("Çıktı klasörünü aç")
        self.export_button = theme.mark(QPushButton("Dışa aktar…"))
        # Şematik analiz PDF'i (kullanıcı isteği, 2026-12-24): analiz bitince kendiliğinden, düğmeyle yeniden.
        self.analysis_pdf_button = QPushButton("Şematik analiz PDF'i")
        self.analysis_pdf_button.setToolTip("Analiz dosyasını (KARTNO_merged_analiz.json ya da tek modelde KARTNO_<model adı>_analiz.json) "
                                            "çıktı klasörüne KARTNO_schematic_analysis.pdf olarak yazar: kart özeti, "
                                            "raylar, bloklar ve parçalar. Dil: Ayarlar → Tasarım kontrolü → Rapor dili.")
        self.analysis_pdf_button.clicked.connect(lambda: self.write_analysis_pdf())
        self.export_button.setToolTip("Dosyalar: " + ", ".join(OUTPUT_FILES) + ". Ham cevaplar kopyalanmaz.")
        # Qt düğmesinin clicked(checked) değeri parametre sanılmasın (kullanıcı bildirimi, 2026-11-27: "Dışa aktar…"
        # 'bool' yolu hatası verdi; aynı nedenle "Çalışma kayıtlarını sil" onay sormadan siliyordu).
        self.clear_cache.clicked.connect(lambda: self.clear_run_cache())
        self.open_folder.clicked.connect(lambda: self.open_output_folder())
        self.export_button.clicked.connect(lambda: self.export())
        buttons.addWidget(self.action_status, 1)
        buttons.addWidget(self.clear_cache)
        buttons.addWidget(self.analysis_pdf_button)
        buttons.addWidget(self.open_folder)
        buttons.addWidget(self.export_button)
        layout.addLayout(buttons)

        self.state.production_finished.connect(self.refresh)
        self.state.production_finished.connect(lambda *_a: self.write_analysis_pdf(auto=True))
        self.refresh()

    def refresh(self) -> None:
        prod = self.state.production
        log = prod.get("log") if prod else None
        labels = (self.overall_winner, self.merged_score, self.best_single_score, self.score_diff, self.comment)
        has_out = bool(prod and prod.get("out_dir"))
        self.analysis_pdf_button.setEnabled(has_out and self.analysis_doc() is not None)
        for b in (self.open_folder, self.export_button, self.clear_cache):
            b.setEnabled(has_out)
        if not log:
            for lbl in labels:
                lbl.setText("-")
            self.score_table.setRowCount(0)
            self.disputed_list.clear()
            self.log_browser.clear()
            self.summary_browser.clear()
            self.plan_table.setRowCount(0)
            self.writer_combo.clear()
            self.rewrite_button.setEnabled(False)
            if prod and prod.get("single"):
                lead = (f"Tek model ({prod['single']}) çalıştırıldı." if prod.get("single_reason") == "selected"
                        else f"Bitenlerle bitirildi: yalnız {prod['single']} tamamlandı.")
                self.comment.setText(f"{lead} Tek modelle çapraz skorlama ve birleştirme yapılmaz; sonuç "
                                     f"{prod['single']} analiz JSON'u (<kart>_<model adı>_analiz.json), test planı ve blok dosyalarıdır.")
                self._show_plan((prod.get("single_doc") or {}).get("test_knowledge", {}).get("test_plan", []))
            return
        mv = log["merged_vs_best_single"]
        winner = log["overall_winner"]
        self.overall_winner.setText(f"{winner} ({log['models'].get(winner, '')}), ortalama {log['model_averages'][winner]:.2f}")
        self.merged_score.setText(f"{mv['merged_score']:.2f}")
        self.best_single_score.setText(f"{mv['best_single_score']:.2f} ({mv['best_single_model']})")
        self.score_diff.setText(f"{mv['difference']:+.2f}")
        self.comment.setText(log["decision_comment"])

        models = list(log["models"])
        headers = ["Blok"] + [f"{m} (hakem / kod / nihai)" for m in models] + ["Kazanan", "Tartışmalı"]
        self.score_table.setColumnCount(len(headers))
        self.score_table.setHorizontalHeaderLabels(headers)
        self.score_table.setRowCount(len(log["block_results"]))
        for row, b in enumerate(log["block_results"]):
            cells = [b["block_id"]]
            for m in models:
                c = b["candidates"][m]
                cells.append("başarısız" if c["status"] != "ok" else
                             f"{c['judge_avg'] if c['judge_avg'] is not None else '-'} / {c['code_score']:.1f} / {c['final']:.2f}")
            cells += [b["winner"] or "-", "evet" if b["disputed"] else ""]
            for col, value in enumerate(cells):
                item = QTableWidgetItem(value)
                if b["disputed"] and col == len(cells) - 1:
                    item.setForeground(theme.qcolor("danger"))
                if col > 0 and col <= len(models) and models[col - 1] == b["winner"]:
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                self.score_table.setItem(row, col, item)
        self.score_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.score_table.horizontalHeader().setStretchLastSection(True)

        self.disputed_list.clear()
        for b in log["block_results"]:
            if b["disputed"]:
                spread = ", ".join(f"{m}: {v:.1f} puan fark" for m, v in b["judge_spread"].items())
                self.disputed_list.addItem(f"{b['block_id']}: hakemler ayrıştı ({spread})")
        if not self.disputed_list.count():
            self.disputed_list.addItem("(tartışmalı blok yok)")
        self.tabs.setTabText(1, f"Tartışmalı bloklar ({sum(b['disputed'] for b in log['block_results'])})")
        paths = prod.get("log_paths")
        if paths:
            self.log_browser.setMarkdown(paths[1].read_text(encoding="utf-8"))
        self._show_summary(prod)
        self._show_plan(((prod.get("final") or {}).get("merged") or {}).get("test_knowledge", {}).get("test_plan", []))

    def _show_plan(self, rows: list[dict]) -> None:
        from ...pipeline.test_plan import COLUMNS, _cell_text
        labels = dict(COLUMNS)
        self.plan_table.setColumnCount(len(PLAN_COLUMNS))
        self.plan_table.setHorizontalHeaderLabels([labels[k] for k in PLAN_COLUMNS])
        self.plan_table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, key in enumerate(PLAN_COLUMNS):
                item = QTableWidgetItem(_cell_text(row, key, False))
                if key == "access" and row.get("access") == "none":
                    item.setForeground(theme.qcolor("danger"))
                self.plan_table.setItem(r, c, item)
        self.plan_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.plan_table.horizontalHeader().setStretchLastSection(True)
        idx = self.tabs.indexOf(self.plan_table)
        self.tabs.setTabText(idx, f"Test planı ({len(rows)})")

    def _show_summary(self, prod: dict) -> None:
        final = prod.get("final")
        self.writer_combo.blockSignals(True)
        self.writer_combo.clear()
        for m in prod["model_ids"]:
            self.writer_combo.addItem(m, m)
        if final:
            self.writer_combo.setCurrentIndex(max(0, self.writer_combo.findData(final["writer"])))
        self.writer_combo.blockSignals(False)
        self.rewrite_button.setEnabled(final is not None and self._task is None)
        if not final:
            self.summary_browser.setMarkdown("Birleştirme yapılmadı (çalıştırma iptal edilmiş olabilir).")
            return
        doc = final["merged"]
        bs = doc["board_summary"]
        cv = bs["code_validation"]
        lines = [f"**Yazan:** {bs['written_by']} · **Kod doğrulaması:** " + ("geçti" if cv["passed"] else "geçmedi")]
        if cv.get("unknown_refdes"):
            lines.append(f"Kartta olmayan refdes: {', '.join(cv['unknown_refdes'])}")
        if cv.get("unknown_blocks"):
            lines.append(f"Olmayan blok: {', '.join(cv['unknown_blocks'])}")
        if bs.get("error"):
            lines.append(f"**Özet yazılamadı:** {bs['error']}")
        for key, title in SUMMARY_TITLES:
            if bs.get(key):
                lines += [f"### {title}", bs[key]]
        lines.append("### Birleştirilmiş JSON")
        lines.append(f"`{final['merged_path']}` · blok kaynakları: " +
                     ", ".join(f"{b}←{m or 'yok'}" for b, m in doc["meta"]["source_model_map"].items()))
        if final["issues"]:
            lines.append("Tutarlılık sorunları:")
            lines += [f"- {i['message']}" for i in final["issues"]]
        self.summary_browser.setMarkdown("\n\n".join(lines))

    def out_dir(self) -> Path | None:
        prod = self.state.production
        return Path(prod["out_dir"]) if prod and prod.get("out_dir") else None

    def analysis_doc(self) -> dict | None:
        """PDF'e yazılacak analiz belgesi: birleştirilmiş JSON, tek modelde o modelin JSON'u."""
        prod = self.state.production or {}
        return ((prod.get("final") or {}).get("merged") or prod.get("single_doc")) or None

    def write_analysis_pdf(self, auto: bool = False) -> Path | None:
        from ...analysis_report import FILE_NAME, write_analysis_pdf
        from ...lang import settings_lang
        doc, out = self.analysis_doc(), self.out_dir()
        if doc is None or out is None:
            if not auto:
                self.action_status.setText("Şematik analiz PDF'i için önce analiz tamamlanmalı.")
            return None
        try:
            from ...outnames import doc_tag, prefixed
            path = write_analysis_pdf(doc, out / prefixed(doc_tag(doc), FILE_NAME),
                                      settings_lang(self.config.design_review))
        except Exception as exc:  # noqa: BLE001 - PDF yazılamazsa analiz sonucu yine kullanılır
            self.action_status.setText(f"Şematik analiz PDF'i yazılamadı: {exc}")
            return None
        self.action_status.setText(f"Şematik analiz PDF'i yazıldı: {path}")
        return path

    def open_output_folder(self) -> None:
        if self.out_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.out_dir())))

    def export(self, target: str | None = None, split: bool | None = None) -> list:
        from ...pipeline.export import export_outputs
        src = self.out_dir()
        if src is None:
            return []
        if target is None:
            target = QFileDialog.getExistingDirectory(self, "Dışa aktarılacak klasör", str(src.parent))
            if not target:
                return []
        if split is None:
            split = QMessageBox.question(
                self, "Blok bazında dosyalar",
                "Birleştirilmiş analiz (KARTNO_merged_analiz.json) blok başına ayrı dosyalara da bölünsün mü? (Arıza analizi aracı yalnız "
                "ilgili bloğu yükleyebilir.)") == QMessageBox.Yes
        try:
            copied = export_outputs(src, Path(target), split)
        except (OSError, ValueError) as exc:
            self.action_status.setText(f"Dışa aktarılamadı: {exc}")
            return []
        self.action_status.setText(f"{len(copied)} dosya dışa aktarıldı: {target}")
        return copied

    def clear_run_cache(self, confirm: bool = True) -> int:
        from ...pipeline.export import clear_run_cache
        src = self.out_dir()
        if src is None:
            return 0
        if confirm and QMessageBox.question(
                self, "Çalışma kayıtlarını sil",
                "İlerleme kaydı ve modellerin ham cevapları silinsin mi? Sonra aynı kartı yeniden çalıştırırsanız "
                "her şey baştan yapılır.") != QMessageBox.Yes:
            return 0
        n = clear_run_cache(src)
        self.action_status.setText(f"Çalışma kayıtları silindi ({n} dosya).")
        return n

    def rewrite_summary(self) -> None:
        from ...pipeline.finalize import finalize
        prod = self.state.production
        writer = self.writer_combo.currentData()
        if not prod or not prod.get("final") or writer is None:
            return
        run, results, score = prod["run"], prod["results"], prod["score"]
        edits = list(self.state.rail_edits)
        self.rewrite_button.setEnabled(False)
        self.rewrite_status.setText(f"{writer} özeti yazıyor…")
        task = BackgroundTask(lambda _r, token: finalize(run, results, score, edits, writer, token))
        task.signals.finished.connect(self._on_rewritten)
        task.signals.failed.connect(lambda msg: (self.rewrite_status.setText(f"Başarısız: {msg}"),
                                                 setattr(self, "_task", None), self.rewrite_button.setEnabled(True)))
        self._task = task.start()

    def _on_rewritten(self, final: dict) -> None:
        self._task = None
        prod = self.state.production
        prod.update(final=final, log=final["log"], log_paths=final["log_paths"])
        rec = final["summary_record"]
        self.rewrite_status.setText("Özet güncellendi." if rec["status"] == "ok" else f"Yazılamadı: {rec['error']}")
        self.refresh()
        if rec["status"] == "ok":
            self.write_analysis_pdf(auto=True)      # özet değişti: PDF de güncellensin
