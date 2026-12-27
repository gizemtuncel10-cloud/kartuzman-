"""Ekran 8: Soru-cevap. Analiz sonucuna (kart bilgi JSON'u) dayanarak kart hakkında soru sorulur."""
from __future__ import annotations

import html
from pathlib import Path

from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTextBrowser, QVBoxLayout, QWidget,
)

from ...chat import BoardKnowledge, ChatSession, ChatTurn, load_board_info
from ...config import AppConfig
from ..state import AppState
from .. import theme
from ..widgets import PageHeader
from ..workers import BackgroundTask

EXAMPLES = "Örn: U11 nereye bağlı? · Görevi ne? · Kartın besleme rayları neler? · Kartın genel işlevi ne?"
REVIEW_EXAMPLES = ("Tasarım kontrolü: Q12 neden uygun değil? · M005'i açıkla · U5 ile ilgili bulgular neler? · "
                   "Kartın işlevini etkileyen bulgular neler?")


class ChatPage(QWidget):
    def __init__(self, config: AppConfig, state: AppState | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.config = config
        self.state = state or AppState()
        self.session: ChatSession | None = None
        self.source: str | None = None
        self._task = None
        self._pending: str | None = None
        self.review: dict | None = None          # tasarım kontrolü sonucu (2026-12-17)
        self.review_source: str | None = None
        self.review_warning: str | None = None

        layout = QVBoxLayout(self)
        layout.addWidget(PageHeader(
            "8. Soru-cevap",
            "Kart hakkında soru sorun. Cevaplar analiz sonucuna dayanır: bağlantılar netlist'ten (kesin), "
            "görev ve işlev açıklamaları modellerin analizinden gelir (hatalı olabilir).",
        ))

        top = QHBoxLayout()
        top.addWidget(QLabel("Kaynak:"))
        self.source_label = QLabel("Analiz yok. 5. adımı çalıştırın veya bir analiz dosyası açın.")
        self.source_label.setWordWrap(True)
        top.addWidget(self.source_label, 1)
        self.open_button = QPushButton("Analiz dosyası aç…")
        self.open_button.setToolTip("KARTNO_merged_analiz.json veya KARTNO_<model adı>_analiz.json (eski adlı merged_best.json / modelN.json da açılır)")
        self.open_button.clicked.connect(lambda: self.open_file())
        top.addWidget(self.open_button)
        layout.addLayout(top)

        review_row = QHBoxLayout()
        review_row.addWidget(QLabel("Tasarım kontrolü:"))
        self.review_label = QLabel("Yüklü değil (tasarım kontrolü bitince kendiliğinden yüklenir).")
        self.review_label.setWordWrap(True)
        review_row.addWidget(self.review_label, 1)
        self.review_button = QPushButton("Tasarım kontrolü aç…")
        self.review_button.setToolTip("design_control.json")
        self.review_button.clicked.connect(lambda _checked=False: self.open_review_file())
        review_row.addWidget(self.review_button)
        layout.addLayout(review_row)

        row = QHBoxLayout()
        row.addWidget(QLabel("Cevaplayan model:"))
        self.model_combo = QComboBox()
        row.addWidget(self.model_combo)
        row.addStretch(1)
        self.save_button = QPushButton("Sohbeti kaydet…")
        self.save_button.clicked.connect(lambda: self.save_transcript())
        self.clear_button = QPushButton("Sohbeti temizle")
        self.clear_button.clicked.connect(self.clear)
        row.addWidget(self.save_button)
        row.addWidget(self.clear_button)
        layout.addLayout(row)

        self.view = QTextBrowser()
        self.view.setOpenLinks(False)
        layout.addWidget(self.view, 1)

        ask_row = QHBoxLayout()
        self.input = QLineEdit()
        self.input.setPlaceholderText(EXAMPLES)
        # Qt düğmesi "clicked(checked)" ile False gönderir; soru metni sanılmasın (kullanıcı bildirimi 2026-11-10).
        self.input.returnPressed.connect(lambda: self.ask())
        self.ask_button = theme.mark(QPushButton("Sor"))
        self.ask_button.clicked.connect(lambda _checked=False: self.ask())
        ask_row.addWidget(self.input, 1)
        ask_row.addWidget(self.ask_button)
        layout.addLayout(ask_row)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        self.state.production_finished.connect(self.load_from_production)
        self.state.review_finished.connect(self.load_from_review)
        self.refresh_models()
        self._render()

    # --- kaynak ---------------------------------------------------------------------

    def load_document(self, doc: dict, source: str) -> None:
        board = self.state.board
        knowledge = BoardKnowledge(doc, board)
        self.session = ChatSession(knowledge, self.config.thresholds.chars_per_token)
        self.source = source
        ds = "datasheet'ler dahil" if knowledge.board is not None else "datasheet'siz (aynı kartın netlist'i yüklü değil)"
        self.source_label.setText(f"{knowledge.name}: {len(knowledge.comps)} parça, "
                                  f"{len(knowledge.blocks)} blok. {source}; {ds}.")
        self.refresh_models()
        self._attach_review()
        writer = (doc.get("board_summary") or {}).get("written_by")
        if writer and self.model_combo.findData(writer) >= 0:
            self.model_combo.setCurrentIndex(self.model_combo.findData(writer))
        self.status.setText("")
        self._render()

    def load_from_production(self) -> None:
        prod = self.state.production or {}
        merged = (prod.get("final") or {}).get("merged")
        out = prod.get("out_dir")
        if merged:
            mpath = (prod.get("final") or {}).get("merged_path")
            self.load_document(merged, f"Bu oturumun analizi ({mpath or 'merged'})")
        elif prod.get("single_doc"):
            path = ((prod.get("outputs") or {}).get(prod["single"]) or {}).get("path")
            name = path.name if path else f"{prod['single']}.json"
            self.load_document(prod["single_doc"], f"Bu oturumun analizi (tek model: {Path(out) / name if out else name})")

    def open_file(self, path: str | None = None) -> bool:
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
        self.load_document(doc, Path(path).name)
        return True

    # --- tasarım kontrolü (kullanıcı isteği, 2026-12-17) ------------------------------------------

    def set_review(self, review: dict | None, source: str | None) -> None:
        self.review, self.review_source = review, source
        self._attach_review()

    def _attach_review(self) -> None:
        self.review_warning = None
        if self.session is not None:
            self.review_warning = self.session.knowledge.attach_review(self.review)
        if self.review is None:
            self.review_label.setText("Yüklü değil (tasarım kontrolü bitince kendiliğinden yüklenir).")
        else:
            counts = self.review.get("counts") or {}
            text = (f"{self.review_source}: {len(self.review.get('answers') or [])} soru "
                    f"({counts.get('uygun_degil', 0)} uygun değil, {counts.get('kismen', 0)} kısmen), "
                    f"{len(self.review.get('other_issues') or [])} sorular dışı uyumsuzluk.")
            if self.session is None:
                text += " Kullanmak için bir analiz dosyası açın."
            if self.review_warning:
                text += " ⚠ " + self.review_warning
            self.review_label.setText(text)
        self._render()

    def load_from_review(self) -> None:
        rv = self.state.review or {}
        if not rv.get("result"):
            return
        # Analiz dosyası yoksa (kontrol netlist'ten kurulan belgeyle yapıldıysa) o belge kaynak olur.
        if self.session is None and rv.get("doc"):
            self.load_document(rv["doc"], "Tasarım kontrolünde kullanılan belge (analiz dosyası yok)")
        self.set_review(rv["result"], "Bu oturumun tasarım kontrolü")

    def open_review_file(self, path: str | None = None) -> bool:
        import json
        if path is None:
            start = str((self.state.production or {}).get("out_dir") or Path.home())
            path, _ = QFileDialog.getOpenFileName(self, "Tasarım kontrolü", start, "Tasarım kontrolü (*.json)")
            if not path:
                return False
        try:
            review = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            self.status.setText(f"Açılamadı: {exc}")
            return False
        if not isinstance(review, dict) or "answers" not in review or "other_issues" not in review:
            self.status.setText("Bu dosya tasarım kontrolü sonucu değil (design_control.json seçin).")
            return False
        self.set_review(review, Path(path).name)
        return True

    def focus_review_item(self, item_id: str) -> bool:
        """Tasarım kontrolü ekranındaki "Soru-cevapta aç"."""
        if self.review is None and self.state.review:
            self.load_from_review()
        if self.session is None or not self.session.focus_review_item(item_id):
            self.status.setText(f"{item_id} soru-cevapta açılamadı: tasarım kontrolü sonucu yüklü değil.")
            return False
        self.input.setText(f"{item_id.upper()} bulgusunu açıkla: neden sorun, kanıt ne, nasıl düzeltilir?")
        self.input.setFocus()
        self.status.setText(f"{item_id.upper()} seçildi. Soruyu düzenleyip \"Sor\"a basın; devam soruları "
                            "(ör. \"bence uygun, R5 var\") bu kayda dayanır.")
        self._render()
        return True

    def refresh_models(self) -> None:
        from ...llm import usable_models
        current = self.model_combo.currentData()
        self.model_combo.clear()
        for m in usable_models(self.config):
            self.model_combo.addItem(m.display_name, m.model_id)
        if current is not None and self.model_combo.findData(current) >= 0:
            self.model_combo.setCurrentIndex(self.model_combo.findData(current))
        self._update_buttons()

    # --- soru -----------------------------------------------------------------------

    def ask(self, question: str | None = None, client=None) -> bool:
        from ...llm import make_client
        question = (question if isinstance(question, str) else self.input.text()).strip()
        model_id = self.model_combo.currentData()
        if not question or self.session is None or self._task is not None:
            return False
        if model_id is None and client is None:
            self.status.setText("Ayarlarda kullanılabilir model yok.")
            return False
        model = self.config.model(model_id) if model_id else None
        client = client or make_client(model, self.config)
        window = model.context_window if model else 128_000
        session = self.session
        self._pending = question
        self.input.clear()
        self.status.setText("Model cevaplıyor…")
        task = BackgroundTask(lambda _r, _t: session.ask(question, client, window))
        task.signals.finished.connect(self._on_answer)
        task.signals.failed.connect(self._on_failed)
        self._task = task.start()
        self._update_buttons()
        self._render()
        return True

    def _on_answer(self, turn: ChatTurn) -> None:
        self._task, self._pending = None, None
        tokens = (f" ({turn.prompt_tokens} + {turn.completion_tokens} token)"
                  if turn.prompt_tokens is not None else "")
        self.status.setText(f"Cevaplandı{tokens}.")
        self._update_buttons()
        self._render()

    def _on_failed(self, message: str) -> None:
        question = self._pending or ""
        self._task, self._pending = None, None
        self.input.setText(question)   # soru kaybolmasın
        self.status.setText(f"Cevap alınamadı: {message}")
        self._update_buttons()
        self._render()

    def clear(self) -> None:
        if self.session is not None and self._task is None:
            self.session.clear()
            self.status.setText("")
            self._render()

    def save_transcript(self, path: str | None = None) -> Path | None:
        if self.session is None or not self.session.turns:
            return None
        if path is None:
            start = str((self.state.production or {}).get("out_dir") or Path.home())
            path, _ = QFileDialog.getSaveFileName(self, "Sohbeti kaydet", str(Path(start) / "soru_cevap.md"),
                                                  "Markdown (*.md)")
            if not path:
                return None
        target = Path(path)
        target.write_text(self.session.transcript_markdown(), encoding="utf-8")
        self.status.setText(f"Sohbet kaydedildi: {target}")
        return target

    # --- görünüm --------------------------------------------------------------------

    def _update_buttons(self) -> None:
        ready = self.session is not None and self._task is None
        self.ask_button.setEnabled(ready and self.model_combo.count() > 0)
        self.input.setEnabled(self.session is not None)
        has_turns = bool(self.session and self.session.turns)
        self.clear_button.setEnabled(ready and has_turns)
        self.save_button.setEnabled(has_turns)

    def on_theme_changed(self) -> None:
        self._render()

    def _render(self) -> None:
        self._update_buttons()
        if self.session is None:
            self.view.setHtml(f"<p style='color:{theme.color("muted")}'>Önce bir analiz gerekiyor: 5. adımı çalıştırın ya da "
                              "<b>Analiz dosyası aç…</b> ile daha önce üretilmiş <code>KARTNO_merged_analiz.json</code> "
                              "dosyasını seçin.</p>")
            return
        parts = []
        if not self.session.turns and not self._pending:
            parts.append(f"<p style='color:{theme.color("muted")}'>{html.escape(EXAMPLES)}</p>")
            if self.session.knowledge.review is not None:
                parts.append(f"<p style='color:{theme.color("muted")}'>{html.escape(REVIEW_EXAMPLES)}</p>")
        for t in self.session.turns:
            parts.append(_bubble_question(t.question))
            parts.append(f"<div style='margin:4px 0 2px 0'>{_markdown_html(t.answer)}</div>")
            for w in t.warnings:
                parts.append(f"<p style='color:{theme.color("warning")};margin:2px 0'>⚠ {html.escape(w)}</p>")
            parts.append(f"<p style='color:{theme.color("faint")};font-size:small;margin:0 0 10px 0'>Kullanılan veri: "
                         f"{html.escape(t.mentions.describe())}</p>")
        if self._pending:
            parts.append(_bubble_question(self._pending))
            parts.append(f"<p style='color:{theme.color("accent_text")}'>Yapay zekâ yanıtlıyor…</p>")
        self.view.setHtml("".join(parts))
        bar = self.view.verticalScrollBar()
        bar.setValue(bar.maximum())


def _bubble_question(text: str) -> str:
    return (f"<table width='100%' cellpadding='8' style='margin:10px 0 4px 0'><tr><td "
            f"style='background:{theme.color("question_bg")};border-left:3px solid {theme.color("accent")}'>"
            f"<b style='color:{theme.color("accent_text")}'>Soru</b><br>"
            f"{html.escape(text)}</td></tr></table>")


def _markdown_html(text: str) -> str:
    """Model cevabındaki basit Markdown'ı (liste, kalın) güvenle HTML'e çevirir."""
    from PySide6.QtGui import QTextDocument
    doc = QTextDocument()
    features = QTextDocument.MarkdownFeature
    doc.setMarkdown(text, features.MarkdownDialectGitHub | features.MarkdownNoHTML)   # ham HTML yok
    body = doc.toHtml()
    start, end = body.find("<body"), body.rfind("</body>")
    if start < 0 or end < 0:
        return html.escape(text)
    return body[body.find(">", start) + 1:end]
