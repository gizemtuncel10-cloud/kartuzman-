"""Ekran 5: Çalıştırma (SPEC 5 Adım 4, 9.5)."""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPlainTextEdit,
    QProgressBar, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ...config import AppConfig, save_config
from ...llm import make_client, usable_models
from ...pipeline.finalize import finalize
from ...pipeline.judge import ScoringRun
from ...pipeline.produce import ProductionRun, write_outputs
from ...pipeline.scoring_log import build_scoring_log, write_scoring_log
from ..state import AppState
from .. import theme
from ..widgets import PageHeader
from ..workers import BackgroundTask

TOKEN_COLUMNS = ["Model", "Tahmini girdi", "Gerçek girdi", "Gerçek çıktı", "Çağrı", "Tamam / başarısız blok"]


def _fmt(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def default_output_dir(config: AppConfig, board_name: str | None) -> Path:
    if config.output_dir:
        return Path(config.output_dir)
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in (board_name or "kart"))
    return Path.home() / "pcb_analyzer_cikti" / safe


class RunPage(QWidget):
    def __init__(self, config: AppConfig, state: AppState | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.config = config
        self.state = state or AppState()
        self._task: BackgroundTask | None = None
        self._run: ProductionRun | None = None
        layout = QVBoxLayout(self)
        layout.addWidget(PageHeader(
            "5. Çalıştırma",
            "Çalışacak modelleri seçin (1, 2 veya 3). Seçilmeyen model hiç çağrılmaz; tek modelde çapraz skorlama "
            "ve birleştirme yapılmaz. "
            "Her cevap anında diske yazılır; durdurup yeniden başlatınca yalnız eksik bloklar çalışır.",
        ))

        select = QGroupBox("Modeller")
        slayout = QVBoxLayout(select)
        self.model_checks: dict[str, QCheckBox] = {}
        row = QHBoxLayout()
        for m in config.models:
            box = QCheckBox()
            box.toggled.connect(self._update_mode)
            self.model_checks[m.model_id] = box
            row.addWidget(box)
        row.addStretch(1)
        slayout.addLayout(row)
        self.mode_label = QLabel()
        self.plan_label = QLabel()
        self.plan_label.setWordWrap(True)
        slayout.addWidget(self.mode_label)
        slayout.addWidget(self.plan_label)
        layout.addWidget(select)

        progress = QGroupBox("İlerleme")
        grid = QGridLayout(progress)
        self.stage_label = QLabel("Bekliyor")
        grid.addWidget(QLabel("Durum:"), 0, 0)
        grid.addWidget(self.stage_label, 0, 1)
        self.model_bars: dict[str, QProgressBar] = {}
        for i, m in enumerate(config.models, start=1):
            bar = QProgressBar()
            bar.setRange(0, 1)
            bar.setValue(0)
            bar.setFormat("Başlamadı")
            self.model_bars[m.model_id] = bar
            grid.addWidget(QLabel(m.model_id), i, 0)
            grid.addWidget(bar, i, 1)
        layout.addWidget(progress)

        self.token_table = QTableWidget(0, len(TOKEN_COLUMNS))
        self.token_table.setHorizontalHeaderLabels(TOKEN_COLUMNS)
        self.token_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.token_table.verticalHeader().setVisible(False)
        self.token_table.setMaximumHeight(130)
        layout.addWidget(self.token_table)

        self.log_view = QPlainTextEdit()
        self.log_view.setFont(theme.mono_font())
        self.log_view.setReadOnly(True)
        self.log_view.setPlaceholderText("Çalışma günlüğü burada görünecek.")
        layout.addWidget(self.log_view, 1)

        buttons = QHBoxLayout()
        self.start_button = theme.mark(QPushButton("Başlat / devam et"))
        self.restart_button = QPushButton("Baştan başlat")
        self.cancel_button = QPushButton("İptal")
        self.finish_button = QPushButton("Bitenlerle bitir")
        self.finish_button.setToolTip("Tüm bloklarını bitiren modellerle sonuçlandırır, diğerlerini durdurur. "
                                      "En az 2 model bittiyse skorlama ve birleştirme yapılır; 1 model bittiyse "
                                      "o modelin JSON'u ve test planı yazılır. Durdurulan modeller kaldığı yerden "
                                      "'Başlat / devam et' ile sürdürülebilir.")
        self.finish_button.setEnabled(False)
        self.finish_button.clicked.connect(lambda: self.finish_early())
        self._finished_models: list[str] = []
        self._stop = None
        self.start_button.clicked.connect(lambda: self.start(restart=False))
        self.restart_button.clicked.connect(self._confirm_restart)
        self.cancel_button.clicked.connect(self.cancel)
        self.cancel_button.setEnabled(False)
        buttons.addStretch(1)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.finish_button)
        buttons.addWidget(self.restart_button)
        buttons.addWidget(self.start_button)
        layout.addLayout(buttons)

        for sig in (self.state.board_changed, self.state.rails_changed):
            sig.connect(self._update_mode)
        self.refresh_models()

    # --- seçim ---
    def refresh_models(self) -> None:
        usable = {m.model_id for m in usable_models(self.config)}
        for m in self.config.models:
            box = self.model_checks[m.model_id]
            box.blockSignals(True)
            box.setText(m.display_name if m.display_name == m.model_id else f"{m.display_name} ({m.model_id})")
            ok = m.model_id in usable
            box.setEnabled(ok and self._task is None)
            box.setChecked(ok and m.role_producer)
            box.setToolTip("" if ok else "Ayarlarda etkin değil ya da adres/model adı eksik.")
            box.blockSignals(False)
        self._update_mode()

    def selected_models(self) -> list[str]:
        return [mid for mid, box in self.model_checks.items() if box.isChecked()]

    def _ready_reason(self) -> str | None:
        if self.state.board is None:
            return "Önce 2. adımda netlist'i yükleyin."
        if self.state.verified_rails is None:
            return "Önce 3. adımda rayları onaylayın."
        if self.state.blocks is None or self.state.discrepancies is None:
            return "Bloklar henüz hesaplanmadı (4. adım)."
        if not 1 <= len(self.selected_models()) <= 3:
            return "En az 1 model seçmelisiniz."
        return None

    def _update_mode(self) -> None:
        n = len(self.selected_models())
        if n == 3:
            text = "Mod: 3 model. Her model diğer ikisini skorlar."
        elif n == 2:
            text = "Mod: 2 model. Modeller birbirini skorlar; skorlar düşük güvenli işaretlenir."
        elif n == 1:
            text = ("Mod: 1 model. Çapraz skorlama ve birleştirme yapılmaz (karşılaştırılacak ikinci model yok); "
                    "sonuç bu modelin JSON'u, test planı ve blok dosyalarıdır.")
        else:
            text = "En az 1 model seçmelisiniz."
        self.mode_label.setText(text)
        reason = self._ready_reason()
        blocks = self.state.blocks
        if reason:
            self.plan_label.setText(reason)
        elif blocks is not None:
            total = sum(b.est_tokens for b in blocks.blocks)
            self.plan_label.setText(
                f"{len(blocks.blocks)} blok × {n} model = en az {len(blocks.blocks) * n} çağrı (+ model başına kart özeti). "
                f"Model başına tahmini girdi ~{_fmt(total)} token.")
        running = self._task is not None
        self.start_button.setEnabled(reason is None and not running)
        self.restart_button.setEnabled(reason is None and not running)

    # --- çalıştırma ---
    def _confirm_restart(self) -> None:
        answer = QMessageBox.question(self, "Baştan başlat",
                                      "Bu girdiye ait kayıtlı ilerleme silinip her şey yeniden çalıştırılsın mı?")
        if answer == QMessageBox.Yes:
            self.start(restart=True)

    def start(self, restart: bool = False) -> bool:
        reason = self._ready_reason()
        if reason:
            self._log(reason)
            return False
        s = self.state
        out_dir = default_output_dir(self.config, s.board.netlist.board.get("name"))
        run = ProductionRun(s.board, s.verified_rails, s.blocks, s.discrepancies, self.config,
                            self.selected_models(), out_dir, lambda m: make_client(m, self.config))
        if restart:
            run.store.clear()
            self._log("Kayıtlı ilerleme silindi.")
        self._run = run
        total = len(s.blocks.blocks)
        for mid, bar in self.model_bars.items():
            active = mid in run.model_ids
            bar.setRange(0, total if active else 1)
            bar.setValue(0)
            bar.setFormat("%v / %m blok" if active else "Seçilmedi")
        self._fill_tokens()
        self._log(f"Başladı. Çıktı klasörü: {out_dir}")
        self.stage_label.setText("Bloklar analiz ediliyor…")

        rail_edits = list(self.state.rail_edits)
        from ..workers import CancelToken
        stop = self._stop = CancelToken()
        self._finished_models = []
        self._single = None
        self._single_reason = None

        def work(_report, token):
            results = run.run(task.emit_event, token, stop)
            if token.cancelled:
                return results, None, None
            if len(run.model_ids) == 1:                # tek model: skorlama/birleştirme yok
                self._single = run.model_ids[0]
                self._single_reason = "selected"
                return results, None, None
            if stop.cancelled:
                finished = [m for m in run.model_ids if results.get(m, {}).get("complete")]
                write_outputs(run, results)            # durdurulanların yarım JSON'ları da yazılsın
                if len(finished) < 2:
                    self._single = finished[0] if finished else None
                    self._single_reason = "finished_early"
                    return {m: results[m] for m in finished}, None, None
                stopped = [m for m in run.model_ids if m not in finished]
                task.emit_event({"type": "phase", "message": f"Bitenlerle devam: {', '.join(finished)} "
                                                                    f"(durdurulan: {', '.join(stopped)})."})
                run.restrict_models(finished)
                results = {m: results[m] for m in finished}
            task.emit_event({"type": "phase", "message": "Çapraz skorlama başladı."})
            score = ScoringRun(run, results).run(task.emit_event, token)
            if token.cancelled:
                return results, score, None
            task.emit_event({"type": "phase", "message": "Birleştirme ve kart özeti…"})
            final = finalize(run, results, score, list(rail_edits), None, token)
            return results, score, final

        task = BackgroundTask(work)
        task.signals.event.connect(self._on_event)
        task.signals.finished.connect(self._on_finished)
        task.signals.cancelled.connect(self._on_cancelled)
        task.signals.failed.connect(self._on_failed)
        self._task = task
        task.start()
        self.cancel_button.setEnabled(True)
        for box in self.model_checks.values():
            box.setEnabled(False)
        self._update_mode()
        return True

    def finish_early(self, confirm: bool = True) -> bool:
        if self._task is None or self._stop is None or not self._finished_models:
            return False
        done = ", ".join(self._finished_models)
        if len(self._finished_models) >= 2:
            text = f"{done} tamamlandı. Diğer modeller durdurulup skorlama ve birleştirme bu modellerle yapılsın mı?"
        else:
            text = (f"Yalnız {done} tamamlandı. Tek modelle çapraz skorlama ve birleştirme yapılamaz; {done}.json ve "
                    "test planı yazılır. Diğer modeller durdurulsun mu?")
        if confirm and QMessageBox.question(self, "Bitenlerle bitir", text) != QMessageBox.Yes:
            return False
        self._stop.cancel()
        self.finish_button.setEnabled(False)
        self.stage_label.setText("Bitmeyen modeller durduruluyor (süren çağrı bitince)…")
        self._log("Bitenlerle bitir istendi: " + done)
        return True

    def cancel(self) -> None:
        if self._task is not None:
            self._task.token.cancel()
            self.cancel_button.setEnabled(False)
            self.stage_label.setText("İptal ediliyor (süren çağrı bitince duracak)…")

    def _on_event(self, event: dict) -> None:
        kind = event.get("type")
        model = event.get("model")
        if kind in ("block", "judge"):
            bar = self.model_bars.get(model)
            if bar is not None:
                if kind == "judge" and bar.format() != "hakem %v / %m":
                    bar.setRange(0, event["total"])
                    bar.setFormat("hakem %v / %m")
                bar.setValue(event["done"])
            self._log(f"[{model}] {event['message']}")
        elif kind == "phase":
            self.stage_label.setText(event["message"])
            self._log(event["message"])
        elif kind == "usage":
            self._fill_tokens()
        elif kind == "model_done" and not event.get("cancelled"):
            if model not in self._finished_models:
                self._finished_models.append(model)
                self._log(f"[{model}] tüm bloklar bitti.")
            running = self._run is not None and len(self._finished_models) < len(self._run.model_ids)
            self.finish_button.setEnabled(self._task is not None and running and not self._stop.cancelled)
        elif kind in ("log", "model_done") and event.get("message"):
            self._log(f"[{model}] {event['message']}" if model else event["message"])

    def _finish_common(self) -> None:
        self._task = None
        try:
            save_config(self.config)          # üretimde ölçülen çıktı tahmin katsayısı saklansın
        except OSError:
            pass
        self.cancel_button.setEnabled(False)
        self.finish_button.setEnabled(False)
        self.refresh_models()
        self._fill_tokens()

    def _on_finished(self, out) -> None:
        results, score, final = out
        run = self._run
        outputs = write_outputs(run, results)
        log = paths = None
        if final is not None:
            log, paths = final["log"], final["log_paths"]
        elif score is not None:
            log = build_scoring_log(run, results, score, self.state.rail_edits)
            paths = write_scoring_log(run.out_dir, log)
        single = getattr(self, "_single", None) if final is None and score is None else None
        self.state.production = {"results": results, "outputs": outputs, "out_dir": run.out_dir,
                                 "model_ids": run.model_ids, "run": run, "score": score, "log": log,
                                 "log_paths": paths, "final": final, "single": single,
                                 "single_reason": getattr(self, "_single_reason", None) if single else None}
        self._finish_common()
        if single:
            import json
            from ...pipeline.test_plan import write_test_plan
            doc = json.loads(outputs[single]["path"].read_text(encoding="utf-8"))
            plan_paths = write_test_plan(doc, run.out_dir, run.config.thresholds.make_test_plan)
            self.state.production["single_doc"] = doc
            self._log(f"Tek model sonucu: {outputs[single]['path']}"
                      + (f"; test planı: {', '.join(p.name for p in plan_paths)}" if plan_paths
                         else " (test planı ayardan kapalı)"))
        if final is not None:
            self._log(f"Birleştirilmiş JSON yazıldı: {final['merged_path']}"
                      + (f" (ŞEMA HATASI: {final['schema_errors'][0]})" if final["schema_errors"] else ""))
            if final["issues"]:
                self._log(f"Tutarlılık kontrolü: {len(final['issues'])} sorun (skor logunda).")
            plan = final["merged"]["test_knowledge"].get("test_plan", [])
            if final["test_plan_paths"]:
                self._log(f"Test planı yazıldı: {len(plan)} satır ({', '.join(p.name for p in final['test_plan_paths'])})")
            rec = final["summary_record"]
            self._log(f"Kart özeti ({final['writer']}): " + ("yazıldı" if rec["status"] == "ok" else f"yazılamadı – {rec['error']}"))
        if paths:
            self._log(f"Skor logu yazıldı: {paths[1]}")
            self._log(log["decision_comment"])
        for mid, info in outputs.items():
            note = f"{info['blocks_ok']}/{info['blocks_total']} blok"
            if info["schema_errors"]:
                note += f", ŞEMA HATASI: {info['schema_errors'][0]}"
            self._log(f"[{mid}] yazıldı: {info['path']} ({note})")
        failed = sum(info["blocks_total"] - info["blocks_ok"] for info in outputs.values())
        done = ("Tamamlandı: üretim, skorlama, birleştirme ve kart özeti." if final is not None else
                "Üretim ve skorlama tamamlandı." if score is not None else
                f"Tamamlandı (tek model: {single}): {single}.json, test planı ve blok dosyaları yazıldı; çapraz "
                "skorlama ve birleştirme tek modelde yapılmaz." if single and self._single_reason == "selected" else
                f"Bitenlerle bitirildi: yalnız {single} tamamlandı; skorlama/birleştirme yapılmadı. Diğer modeller "
                "'Başlat / devam et' ile kaldığı yerden sürdürülebilir." if single else "Üretim tamamlandı.")
        self.stage_label.setText(done + (f" {failed} başarısız blok var; "
                                         "'Başlat / devam et' ile yeniden denenebilir." if failed else ""))
        self.state.production_finished.emit()

    def _on_cancelled(self) -> None:
        self._finish_common()
        self.stage_label.setText("İptal edildi. Tamamlanan bloklar kayıtlı; 'Başlat / devam et' ile sürdürülebilir.")
        self._log("İptal edildi.")

    def _on_failed(self, message: str) -> None:
        self._finish_common()
        self.stage_label.setText("Hata ile durdu.")
        self._log(f"HATA: {message}")

    # --- yardımcılar ---
    def _fill_tokens(self) -> None:
        run = self._run
        if run is None:
            self.token_table.setRowCount(0)
            return
        self.token_table.setRowCount(len(run.model_ids))
        for row, mid in enumerate(run.model_ids):
            st = run.stats[mid]
            values = [mid, _fmt(st.estimated_prompt_tokens), _fmt(st.prompt_tokens), _fmt(st.completion_tokens),
                      str(st.calls), f"{st.blocks_done} / {st.blocks_failed}"]
            for col, value in enumerate(values):
                self.token_table.setItem(row, col, QTableWidgetItem(value))

    def _log(self, text: str) -> None:
        self.log_view.appendPlainText(f"{time.strftime('%H:%M:%S')}  {text}")

    def showEvent(self, event) -> None:  # noqa: N802 - Qt adı
        if self._task is None:
            self.refresh_models()
        super().showEvent(event)
