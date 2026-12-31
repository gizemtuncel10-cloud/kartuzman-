"""Ekran 7: Tasarım kontrolü (kullanıcı isteği ve kararları 2026-12-07).

Tasarım gözden geçirme listesindeki bütün sorular seçilen modelle, blok blok cevaplanır (kullanıcı kararı,
2026-12-07: "Kod + model" yöntemi kaldırıldı). Kaynak analiz dosyasıdır (kart bilgi JSON'u; 2026-12-17'den beri netlist
seçilmez, isteğe bağlı datasheet klasörü MPN'lerle eşleşir); kod yalnız modele gidecek veriyi hazırlar. Sonuç
``design_control.json/.md/.xlsx`` olarak analiz dosyasının klasörüne yazılır (dışa aktarmaya dahildir).
PDF raporu (kullanıcı kararları, 2026-12-13, 2026-12-14): Hata/Yüksek, Hata/Orta, Tavsiye/Yüksek sorular ve türe göre gruplu bütün uyumsuzluklar; bulgu başına netlist,
datasheet JSON'u, datasheet PDF'inden ve şematik PDF'inden vurgulu kesitler (``pdf_report.py``).
"""
from __future__ import annotations

import html
import threading
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QPushButton, QSplitter, QTableWidget,
    QTableWidgetItem, QTextBrowser, QVBoxLayout, QWidget,
)

from ... import design_review as dr
from ... import pdf_report as pr
from ...config import AppConfig
from ..state import AppState
from .. import theme
from ..widgets import PageHeader
from ..awake import keep_awake
from ..workers import BackgroundTask

COLUMNS = ["No", "Grup", "Soru", "Kritiklik", "BRS", "Sonuç", "Kaynak", "Bulgu", "Özet"]
RESULT_COL = 5
NO_QUESTIONS = ("Soru listesi yok: Ayarlar → Tasarım kontrolü → 'Excel'den yükle…' ile soru listesini yükleyin "
                "(şablon aynı yerden kaydedilebilir).")
STATUS_COLORS = {dr.OK: "success", dr.BAD: "danger", dr.PARTIAL: "warning", dr.UNKNOWN: "faint", dr.PENDING: "accent_text"}
FILTERS = [("Tümü", None), ("Uygun değil", dr.BAD), ("Kısmen", dr.PARTIAL), ("Değerlendirilemedi", dr.UNKNOWN),
           ("Uygun", dr.OK), ("Model bekliyor", dr.PENDING), ("Sorular dışı uyumsuzluklar", "issues"),
           ("Kartın işlevini etkileyenler", "impact")] + [
    (f"Uygunsuz: {label}", "class:" + label) for label in dr.CLASS_ORDER + [dr.UNCLASSIFIED]]
SEVERITY_COLORS = {"high": "danger", "medium": "warning", "low": "muted", None: "faint"}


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
        self._shown: list = []          # dr.Answer ya da dr.Issue
        # Bu sayfaya özel datasheet klasörü (netlist'siz; kullanıcı kararı, 2026-12-17: "Netlist aç…" kalktı).
        # Datasheet'ler analiz dosyasının MPN'leriyle eşleşir (dr.DatasheetFolder); Girdi ekranının kartına dokunmaz.
        self.board = None
        self.datasheet_dir: str | None = None
        self._load_task = None
        self._auto_pending = None         # analiz sonrası kendiliğinden başlatma, datasheet eşleşmesini bekliyor
        self._pdf_task = None
        self._pdf_prefix = ""
        self.review_doc: dict | None = None     # kontrolde kullanılan belge (analiz dosyası + eklenen datasheet.ler)
        self.review_board = None
        self.pdf_path: Path | None = None

        layout = QVBoxLayout(self)
        layout.addWidget(PageHeader(
            "7. Tasarım kontrolü",
            "Tasarım gözden geçirme sorularının hepsini seçilen model blok blok cevaplar. Kaynak analiz dosyasıdır "
            "(analiz bitince kendiliğinden yüklenir, sonradan \"Analiz dosyası aç…\" ile açılır); modele bağlantılar "
            "ve datasheet'ler gider. Model soruların dışında gördüğü uyumsuzlukları da listeler. Veri yetmeyen sorular "
            "\"Değerlendirilemedi\" olur.",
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

        files = QHBoxLayout()
        files.addWidget(QLabel("Datasheet:"))
        self.board_label = QLabel()
        self.board_label.setWordWrap(True)
        files.addWidget(self.board_label, 1)
        self.datasheet_button = QPushButton("Datasheet klasörü…")
        self.datasheet_button.setToolTip("İsteğe bağlı: datasheet JSON klasörü. Analiz dosyasındaki MPN'lerle eşleşir; "
                                         "analizde datasheet'i olmayan parçalara eklenir, netlist'te olmayan datasheet "
                                         "pinleri bulunur.")
        self.datasheet_button.clicked.connect(lambda: self.choose_datasheet_dir())
        files.addWidget(self.datasheet_button)
        layout.addLayout(files)

        # BRS (kullanıcı kararı, 2026-12-25): "BRS Bağımlı Kurallar: Evet" olan sorular BRS ile değerlendirilir.
        brs_row = QHBoxLayout()
        brs_row.addWidget(QLabel("BRS:"))
        self.brs_label = QLabel()
        self.brs_label.setWordWrap(True)
        brs_row.addWidget(self.brs_label, 1)
        self.brs_button = QPushButton("BRS dosyası…")
        self.brs_button.setToolTip("DOORS'tan dışa aktarılan BRS (.htm/.html). Arayüz ve fonksiyonel gereksinimler "
                                   "(kimlikleriyle) okunur; Excel'de \"BRS Bağımlı Kurallar: Evet\" olan sorular kartın "
                                   "tamamı ve bu maddelerle değerlendirilir. Resim tablolar modele görsel olarak gider.")
        self.brs_button.clicked.connect(lambda: self.choose_brs())
        brs_row.addWidget(self.brs_button)
        self.brs_clear = QPushButton("Kaldır")
        self.brs_clear.setToolTip("BRS dosyasını kullanma (BRS'ye bağımlı sorular değerlendirilmez).")
        self.brs_clear.clicked.connect(lambda: self.choose_brs(""))
        brs_row.addWidget(self.brs_clear)
        layout.addLayout(brs_row)

        pdfs = QHBoxLayout()
        pdfs.addWidget(QLabel("PDF raporu:"))
        self.pdf_label = QLabel()
        self.pdf_label.setWordWrap(True)
        pdfs.addWidget(self.pdf_label, 1)
        self.ds_pdf_button = QPushButton("Datasheet PDF klasörü…")
        self.ds_pdf_button.setToolTip("Datasheet PDF'leri (dosya adları datasheet JSON'larıyla aynı: X.json → X.pdf). "
                                      "Raporda bulgunun dayandığı yer vurgulanarak gösterilir.")
        self.ds_pdf_button.clicked.connect(lambda: self.choose_datasheet_pdf_dir())
        pdfs.addWidget(self.ds_pdf_button)
        self.sch_button = QPushButton("Şematik PDF…")
        self.sch_button.setToolTip("Kartın şematiği (metni aranabilir PDF). Raporda parçanın şematikteki yeri gösterilir.")
        self.sch_button.clicked.connect(lambda: self.choose_schematic())
        pdfs.addWidget(self.sch_button)
        self.pdf_button = QPushButton("PDF raporu oluştur")
        self.pdf_button.setToolTip("Yalnız kartın işlevini etkileyen bulgular (sorular ve türe göre gruplu uyumsuzluklar); kanıtlarıyla "
                                   f"KARTNO_{pr.PDF_NAME} olarak yazılır (kontrol bitince kendiliğinden de oluşturulur).")
        self.pdf_button.clicked.connect(lambda: self.make_pdf())
        pdfs.addWidget(self.pdf_button)
        layout.addLayout(pdfs)

        row = QHBoxLayout()
        row.addWidget(QLabel("Model:"))
        self.model_combo = QComboBox()
        self.model_combo.setToolTip("Soruları cevaplayacak model (varsayılan özet yazarı).")
        self.model_combo.currentIndexChanged.connect(lambda _i: self._update_buttons())
        row.addWidget(self.model_combo)
        self.start_button = theme.mark(QPushButton("Kontrolü başlat"))
        self.start_button.clicked.connect(lambda: self.start())
        # Yüklenen sorular olmadan yalnız sorular dışı uyumsuzluklar (kullanıcı isteği, 2026-12-16)
        self.issues_button = QPushButton("Yalnız uyumsuzluk kontrolü")
        self.issues_button.setToolTip("Excel'deki sorular sorulmaz: model her blokta datasheet ile netlist'i "
                                      "karşılaştırıp yalnız uyumsuzlukları listeler (analiz dosyasının uyumsuzlukları "
                                      "da eklenir).")
        self.issues_button.clicked.connect(lambda: self.start(issues_only=True))
        self.stop_button = QPushButton("Durdur")
        self.stop_button.clicked.connect(lambda: self.stop())
        row.addWidget(self.start_button)
        row.addWidget(self.issues_button)
        row.addWidget(self.stop_button)
        row.addStretch(1)
        row.addWidget(QLabel("Göster:"))
        self.filter_combo = QComboBox()
        for label, value in FILTERS:
            self.filter_combo.addItem(label, value)
        self.filter_combo.currentIndexChanged.connect(lambda _i: self._fill_table())
        row.addWidget(self.filter_combo)
        self.save_button = QPushButton("Kaydet…")
        self.save_button.setToolTip("design_control.json, .md ve .xlsx dosyalarını seçilen klasöre yazar.")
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
        for i, w in enumerate((48, 130, 420, 70, 50, 130, 90, 60)):
            header.setSectionResizeMode(i, QHeaderView.Interactive)
            self.table.setColumnWidth(i, w)
        header.setStretchLastSection(True)
        self.table.currentCellChanged.connect(lambda row, _c, _pr, _pc: self._show_detail(row))
        self.detail = QTextBrowser()
        self.detail.setOpenLinks(False)
        # Bulgu için Kabul / Reddet (kullanıcı isteği, 2026-12-16: şimdilik işlevsiz; ileride RAG verisi için)
        detail_box = QWidget()
        detail_layout = QVBoxLayout(detail_box)
        detail_layout.setContentsMargins(0, 0, 0, 0)
        verdict_row = QHBoxLayout()
        verdict_row.addWidget(QLabel("Seçili bulgu:"))
        self.accept_button = QPushButton("Kabul et")
        self.reject_button = QPushButton("Reddet")
        for b in (self.accept_button, self.reject_button):
            b.setToolTip("Şimdilik işlevi yok")
            verdict_row.addWidget(b)
        verdict_row.addStretch(1)
        # Seçili soru/uyumsuzluk soru-cevap ekranında devam sorularıyla incelenir (kullanıcı isteği, 2026-12-17)
        self.chat_button = QPushButton("Soru-cevapta aç")
        self.chat_button.setToolTip("Seçili bulguyu Soru-cevap ekranında açar; neden sorun, kanıt, düzeltme ya da "
                                    "itiraz sorulabilir (kontrol sonucu değişmez).")
        self.chat_button.setEnabled(False)
        self.chat_button.clicked.connect(lambda _checked=False: self.open_in_chat())
        verdict_row.addWidget(self.chat_button)
        detail_layout.addLayout(verdict_row)
        detail_layout.addWidget(self.detail, 1)
        split = QSplitter(Qt.Vertical)
        split.addWidget(self.table)
        split.addWidget(detail_box)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        layout.addWidget(split, 1)

        self.state.production_finished.connect(self.load_from_production)
        self.state.board_changed.connect(lambda *_: (self._update_board_label(), self._update_buttons()))
        self.refresh_models()
        self._update_board_label()
        self._update_pdf_label()
        self._update_brs_label()
        self._render()

    # --- kaynak -------------------------------------------------------------------------------------------

    def load_document(self, doc: dict, source: str, out_dir: Path | None) -> None:
        if self._task is not None:
            self.stop()
            self._task = None
        self._run_id += 1                 # süren işin sonucu yeni belgeye yazılmasın
        self.doc, self.source, self.out_dir = doc, source, out_dir
        self.result, self.written = None, []
        self.pdf_path = None
        meta = doc.get("meta") or {}
        self.source_label.setText(f"{meta.get('board_name') or 'kart'}: {len(doc.get('components') or [])} parça, "
                                  f"{len(doc.get('blocks') or [])} blok. {source}")
        self.board = None                 # datasheet eşleşmesi analiz dosyasına bağlı: yeniden eşleştirilir
        if self.datasheet_dir:
            self.load_board()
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
            from ...outnames import doc_tag, merged_name
            self.load_document(merged, f"Bu oturumun analizi ({merged_name(doc_tag(merged))})", Path(out) if out else None)
        elif prod.get("single_doc"):
            path = ((prod.get("outputs") or {}).get(prod["single"]) or {}).get("path")
            name = path.name if path else f"{prod['single']}.json"
            self.load_document(prod["single_doc"], f"Bu oturumun analizi ({name})", Path(out) if out else None)

    def auto_start(self, client=None) -> str:
        """Analiz bitince çağrılır (Çalıştırma ekranındaki kutu işaretliyse): tam kontrolü başlatır. Datasheet
        klasörü eşleştiriliyorsa eşleştirme bitince başlar. Dönen metin Çalıştırma günlüğüne yazılır."""
        if self._task is not None:
            return "Tasarım kontrolü başlatılmadı: süren bir kontrol var."
        if self.doc is None:
            return "Tasarım kontrolü başlatılmadı: analiz dosyası yazılamadı (yalnız skorlama yapıldı)."
        self.refresh_models()
        if self._load_task is not None:
            self._auto_pending = client or True
            return "Tasarım kontrolü datasheet klasörü eşleştirilince başlayacak (Tasarım kontrolü ekranı)."
        return self._auto_go(client)

    def _auto_go(self, client=None) -> str:
        self._auto_pending = None
        if self.start(client=client):
            name = self.model_combo.currentText() or "test"
            return f"Tasarım kontrolü başladı (model: {name}); ilerleme Tasarım kontrolü ekranında."
        return f"Tasarım kontrolü başlatılamadı: {self.status.text()}"

    def _auto_resume(self) -> None:
        pending = getattr(self, "_auto_pending", None)
        if pending:
            msg = self._auto_go(None if pending is True else pending)
            if not self._task:
                self.status.setText(msg)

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

    # --- datasheet klasörü (isteğe bağlı) --------------------------------------------------------------------

    def active_board(self):
        """Kontrolde kullanılan datasheet kaynağı: bu sayfada seçilen klasör, yoksa Girdi ekranında yüklenen kart;
        yalnız analiz dosyasıyla aynı kartsa."""
        for board in (self.board, self.state.board):
            if self.doc is not None and dr.same_board(self.doc, board):
                return board
        return None

    def _update_board_label(self) -> None:
        chosen = f"{Path(self.datasheet_dir).name}. " if self.datasheet_dir else ""
        if self._load_task is not None:
            text = chosen + "Yükleniyor…"
        elif self.doc is None:
            text = chosen + "Önce analiz dosyası gerekiyor."
        elif self.board is not None:
            text = (chosen + f"{self.board.file_count} datasheet, {len(self.board.matches)} parça analiz dosyasının "
                    "MPN'leriyle eşleşti.")
        elif self.datasheet_dir and not (self.doc.get("meta") or {}).get("netlist_hash"):
            text = chosen + "Analiz dosyasında netlist özeti yok; datasheet klasörü kullanılamıyor."
        elif self.active_board() is not None:
            text = "Girdi ekranında yüklenen kartın datasheet'leri kullanılıyor (aynı kart)."
        else:
            text = "Seçilmedi (isteğe bağlı): kontrol analiz dosyasındaki datasheet bilgisiyle yapılır."
        self.board_label.setText(text)

    def choose_datasheet_dir(self, path: str | None = None) -> bool:
        if path is None:
            start = self.datasheet_dir or self.config.last_datasheet_dir or str(Path.home())
            path = QFileDialog.getExistingDirectory(self, "Datasheet klasörü", start)
            if not path:
                return False
        self.datasheet_dir = path
        if self.doc is None:
            self.status.setText("Datasheet klasörü seçildi; analiz dosyası açılınca eşleştirilir.")
            self._update_board_label()
            return True
        return self.load_board()

    def load_board(self) -> bool:
        """Datasheet klasörünü arka planda tarar ve analiz dosyasının parçalarıyla eşleştirir."""
        if not self.datasheet_dir or self.doc is None or self._load_task is not None:
            return False
        if not (self.doc.get("meta") or {}).get("netlist_hash"):
            self.board = None
            self._update_board_label()
            return False
        doc, folder = self.doc, self.datasheet_dir
        self._loading_doc = doc
        task = BackgroundTask(lambda report, _token: dr.DatasheetFolder(doc, folder, report))
        task.signals.progress.connect(lambda done, total, msg: self.status.setText(f"Datasheet: {msg} ({done}/{total})"))
        task.signals.finished.connect(self._on_board_loaded)
        task.signals.failed.connect(self._on_board_failed)
        self._load_task = task.start()
        self._update_board_label()
        self._update_buttons()
        return True

    def _on_board_loaded(self, board) -> None:
        self._load_task = None
        if self.doc is not getattr(self, "_loading_doc", None):    # yüklenirken başka analiz açıldı
            self.load_board()
            return
        self.board = board
        self.result, self.written = None, []      # kaynak değişti: eski sonuç geçersiz
        self.status.setText(f"Datasheet klasörü yüklendi: {len(board.matches)} parça eşleşti. \"Kontrolü başlat\" "
                            "ile sorular cevaplanır.")
        self._update_board_label()
        self._render()
        self._auto_resume()

    def _on_board_failed(self, message: str) -> None:
        self._load_task = None
        self.board = None
        self.status.setText(f"Datasheet klasörü yüklenemedi: {message}")
        self._update_board_label()
        self._update_buttons()
        self._auto_resume()

    def refresh_models(self) -> None:
        from ...llm import usable_models
        current = self.model_combo.currentData()
        self.model_combo.clear()
        models = usable_models(self.config)
        for m in sorted(models, key=lambda m: not m.role_summarizer):
            self.model_combo.addItem(m.display_name, m.model_id)
        if current is not None and self.model_combo.findData(current) >= 0:
            self.model_combo.setCurrentIndex(self.model_combo.findData(current))
        self._update_buttons()

    # --- çalıştırma ---------------------------------------------------------------------------------------

    def start(self, client=None, issues_only: bool = False) -> bool:
        """Bütün sorular modelle: belge (analiz dosyası yoksa netlist'ten) ve değerlendirme arka planda; sonuç
        bitince gösterilir. ``issues_only``: sorular sorulmaz, yalnız uyumsuzluklar. ``client`` testler içindir."""
        from ...llm import make_client
        from ...tokens import PROMPT_RESERVE_TOKENS
        if self._task is not None or self._load_task is not None:
            return False
        settings = self.config.design_review
        model_id = self.model_combo.currentData()
        model = self.config.model(model_id) if model_id is not None else None
        if model is None and client is None:
            self.status.setText("Model yok: Ayarlar'da kullanılabilir bir model tanımlayın ve seçin.")
            return False
        if not issues_only and not settings.question_list:     # Excel tek kaynak (kullanıcı kararı, 2026-12-08)
            self.status.setText(NO_QUESTIONS)
            return False
        if not issues_only and not dr.excel_questions(settings):
            self.status.setText("Bütün soruların işareti kaldırılmış: Ayarlar → Tasarım kontrolü'nde en az bir soru "
                                "işaretleyin.")
            return False
        doc = self.doc
        if doc is None:                   # analiz dosyası şart (kullanıcı kararı, 2026-12-17)
            self.status.setText("Önce analiz dosyası gerekiyor: analizi çalıştırın ya da \"Analiz dosyası aç…\".")
            return False
        board, source = self.active_board(), self.source or ""
        if client is None and model is not None:
            client = make_client(model, self.config)
        window = model.context_window * model.input_budget_ratio if model else 40_000 + PROMPT_RESERVE_TOKENS
        budget = max(int(window) - PROMPT_RESERVE_TOKENS, 2_000)
        max_out = model.max_output_tokens if model else 8192
        cpt = self.config.thresholds.chars_per_token
        rounds = max(1, self.config.thresholds.max_correction_rounds)
        config = self.config
        name = model.display_name if model else ("test" if client is not None else None)

        self._stop = stop = threading.Event()
        self._run_id += 1
        run_id = self._run_id

        def work(report, token):
            cancelled = lambda: token.cancelled or stop.is_set()      # noqa: E731
            notes = []
            d = doc
            run = dr.run_issues_review if issues_only else dr.run_all_model_review
            with keep_awake():
                res = run(d, settings, board, client, budget, cpt, rounds, max_out, report, cancelled, source, name,
                          notes)
            return run_id, res, d, board

        self.result, self.written = None, []
        self.pdf_path = None
        self._fill_table()
        self.status.setText("Uyumsuzluklar modelle aranıyor…" if issues_only else "Sorular modele soruluyor…")
        task = BackgroundTask(work)
        task.signals.progress.connect(lambda done, total, msg: self.status.setText(
            f"Çalışıyor ({done + 1 if done < total else done}/{total}): {msg}"))
        task.signals.finished.connect(self._on_full_done)
        task.signals.failed.connect(lambda message: self._on_full_failed(message, run_id))
        self._task = task.start()
        self._update_buttons()
        return True

    def _on_full_done(self, payload) -> None:
        run_id, res, used_doc, used_board = payload
        if run_id != self._run_id:
            return
        self._task = None
        self.result = res
        self.review_doc, self.review_board = used_doc, used_board
        self.state.set_review(res.to_dict(), used_doc, self.source or "tasarım kontrolü")
        msg = f"Tamamlandı: {res.calls} model çağrısı."
        if res.notes:
            msg += f" {len(res.notes)} not (dosyada ve aşağıda)."
        self.status.setText(msg)
        self._finish()

    def _on_full_failed(self, message: str, run_id: int) -> None:
        if run_id != self._run_id:
            return
        self._task = None
        self.status.setText(f"Kontrol yapılamadı: {message}")
        self._finish()

    def stop(self) -> None:
        if self._pdf_task is not None:
            self._stop.set()
            self.status.setText("PDF raporu durduruluyor: hazırlananlarla yazılacak…")
        if self._task is not None:
            self._stop.set()
            self.status.setText("Durduruluyor: süren model çağrısı bitince kalan sorular bırakılır…")

    def _finish(self) -> None:
        if self.result is not None and self.out_dir is not None:
            try:
                self.written = dr.write_outputs(self.result, self.out_dir)
                self.status.setText(self.status.text() + f" Kaydedildi: {self.out_dir / (dr.file_stem(self.result) + '.xlsx')} (.json, .md).")
            except OSError as exc:
                from ...outdir import explain_write_error
                self.status.setText(self.status.text() + " " + explain_write_error(f"Dosyalar yazılamadı: {exc}"))
        self._update_buttons()
        self._fill_table()
        if self.result is not None and self.out_dir is not None and self.review_doc is not None:
            self.make_pdf(prefix=self.status.text())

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
        msg = f"Kaydedildi: {Path(folder) / (dr.file_stem(self.result) + '.xlsx')} (.json, .md)."
        if self.pdf_path is not None and self.pdf_path.exists():
            import shutil
            target = Path(folder) / pr.pdf_name(self.result)
            try:
                if target.resolve() != self.pdf_path.resolve():
                    shutil.copyfile(self.pdf_path, target)
                self.written.append(target)
                msg = msg[:-2] + ", .pdf)."
            except OSError as exc:
                msg += f" PDF kopyalanamadı: {exc}"
        self.status.setText(msg)
        return self.written

    # --- PDF raporu ---------------------------------------------------------------------------------------

    def _update_pdf_label(self) -> None:
        s = self.config.design_review
        ds = Path(s.datasheet_pdf_dir).name if s.datasheet_pdf_dir else "seçilmedi"
        sch = Path(s.schematic_pdf).name if s.schematic_pdf else "seçilmedi"
        text = f"datasheet PDF klasörü: {ds} · şematik: {sch}"
        if self._pdf_task is not None:
            text += " · oluşturuluyor…"
        elif self.pdf_path is not None:
            text += f" · yazıldı: {self.pdf_path}"
        self.pdf_label.setText(text)

    def choose_datasheet_pdf_dir(self, path: str | None = None) -> bool:
        if path is None:
            start = self.config.design_review.datasheet_pdf_dir or self.datasheet_dir or str(Path.home())
            path = QFileDialog.getExistingDirectory(self, "Datasheet PDF klasörü", start)
            if not path:
                return False
        self.config.design_review.datasheet_pdf_dir = path
        self._save_config()
        self._update_pdf_label()
        return True

    def _update_brs_label(self) -> None:
        path = self.config.design_review.brs_file
        if not path:
            self.brs_label.setText("seçilmedi (BRS'ye bağımlı sorular \"Değerlendirilemedi\" kalır)")
            return
        if not Path(path).is_file():
            self.brs_label.setText(f"bulunamadı: {path}")
            return
        from ...brs import parse_brs
        try:
            doc = parse_brs(path)
            text = doc.notes[0] if doc.notes else Path(path).name
            warn = [n for n in doc.notes[1:] if "kontrol edin" in n or "bulunamadı" in n or "okunamadı" in n]
            self.brs_label.setText(text.removeprefix("BRS: ") + (f" · ⚠ {len(warn)} uyarı (sonuç notlarında)"
                                                                 if warn else ""))
            self.brs_label.setToolTip("\n".join(doc.notes))
        except Exception as exc:  # noqa: BLE001
            self.brs_label.setText(f"okunamadı: {exc}")

    def choose_brs(self, path: str | None = None) -> bool:
        if path is None:
            s = self.config.design_review.brs_file
            start = str(Path(s).parent) if s else str(Path.home())
            path, _ = QFileDialog.getOpenFileName(self, "BRS dosyası", start, "HTML (*.htm *.html);;Tümü (*)")
            if not path:
                return False
        self.config.design_review.brs_file = path
        self._save_config()
        self._update_brs_label()
        return True

    def choose_schematic(self, path: str | None = None) -> bool:
        if path is None:
            s = self.config.design_review.schematic_pdf
            start = str(Path(s).parent) if s else str(Path.home())
            path, _ = QFileDialog.getOpenFileName(self, "Şematik PDF", start, "PDF (*.pdf)")
            if not path:
                return False
        self.config.design_review.schematic_pdf = path
        self._save_config()
        self._update_pdf_label()
        return True

    def _save_config(self) -> None:
        from ...config import save_config
        try:
            save_config(self.config)
        except OSError:
            pass

    def make_pdf(self, folder: str | None = None, client=None, prefix: str = "") -> bool:
        """PDF raporu arka planda hazırlanır (arama, kesitler; gerekirse model yer bulur), bitince yazılır.
        ``client`` testler içindir; verilmezse seçili model kullanılır."""
        from ...llm import make_client
        if self.result is None or self.review_doc is None or self._pdf_task is not None or self._task is not None:
            return False
        out = Path(folder) if folder else self.out_dir
        if out is None:
            start = str(Path.home())
            chosen = QFileDialog.getExistingDirectory(self, "PDF raporunun klasörü", start)
            if not chosen:
                return False
            out = Path(chosen)
        if client is None:
            model_id = self.model_combo.currentData()
            model = self.config.model(model_id) if model_id is not None else None
            client = make_client(model, self.config) if model is not None else None
        model_id = self.model_combo.currentData()
        sel = self.config.model(model_id) if model_id is not None else None
        user_name = getattr(sel, "user_name", "") or next((m.user_name for m in self.config.models if m.user_name), "")
        s = self.config.design_review
        result, doc, board, settings = self.result, self.review_doc, self.review_board, s
        ds_dir = s.datasheet_pdf_dir if s.datasheet_pdf_dir and Path(s.datasheet_pdf_dir).is_dir() else None
        sch = s.schematic_pdf if s.schematic_pdf and Path(s.schematic_pdf).is_file() else None
        stop = self._stop = threading.Event()

        def work(report, token):
            cancelled = lambda: token.cancelled or stop.is_set()      # noqa: E731
            return out, pr.build_report(result, doc, board, settings, ds_dir, sch, client, report, cancelled,
                                        user_name=user_name)

        task = BackgroundTask(work)
        self._pdf_prefix = (prefix + " ") if prefix else ""
        task.signals.progress.connect(lambda done, total, msg: self.status.setText(
            f"{self._pdf_prefix}PDF raporu hazırlanıyor ({done}/{total}): {msg}"))
        task.signals.finished.connect(self._on_pdf_built)
        task.signals.failed.connect(self._on_pdf_failed)
        self._pdf_task = task.start()
        self.status.setText(f"{self._pdf_prefix}PDF raporu hazırlanıyor…")
        self._update_pdf_label()
        self._update_buttons()
        return True

    def _on_pdf_built(self, payload) -> None:
        out, data = payload
        self._pdf_task = None
        try:
            self.pdf_path = pr.write_report(data, out / pr.pdf_name(self.result))
            found = sum(len(d.snippets) for it in data.questions + data.issues for _t, ev in it.findings if ev
                        for d in ev.datasheets)
            sch = sum(len(ev.schematic) for it in data.questions + data.issues for _t, ev in it.findings if ev)
            self.status.setText(f"{self._pdf_prefix}PDF raporu yazıldı: {self.pdf_path} (işlevi etkileyen {len(data.questions)} soru, "
                                f"{len(data.issues)} uyumsuzluk; {found} datasheet, {sch} şematik "
                                "kesiti).")
        except OSError as exc:
            from ...outdir import explain_write_error
            self.status.setText(self._pdf_prefix + explain_write_error(f"PDF raporu yazılamadı: {exc}"))
        self._update_pdf_label()
        self._update_buttons()

    def _on_pdf_failed(self, message: str) -> None:
        self._pdf_task = None
        self.status.setText(f"{self._pdf_prefix}PDF raporu oluşturulamadı: {message}")
        self._update_pdf_label()
        self._update_buttons()

    # --- görünüm ------------------------------------------------------------------------------------------

    def _update_buttons(self) -> None:
        running = self._task is not None
        loading = self._load_task is not None
        has_input = self.doc is not None
        has_model = self.model_combo.currentData() is not None
        has_questions = bool(dr.excel_questions(self.config.design_review))
        self.start_button.setEnabled(has_input and has_model and has_questions and not running and not loading)
        self.start_button.setToolTip("" if has_questions else NO_QUESTIONS)
        self.issues_button.setEnabled(has_input and has_model and not running and not loading)
        self.stop_button.setEnabled(running or self._pdf_task is not None)
        self.open_button.setEnabled(not running)
        self.datasheet_button.setEnabled(not running and not loading)
        self.save_button.setEnabled(self.result is not None and not running)
        pdf_busy = self._pdf_task is not None
        self.pdf_button.setEnabled(self.result is not None and self.review_doc is not None and not running
                                   and not pdf_busy)
        self.ds_pdf_button.setEnabled(not pdf_busy)
        self.sch_button.setEnabled(not pdf_busy)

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
                                + ("Analizi çalıştırın ya da <b>Analiz dosyası aç…</b> ile daha önce üretilmiş "
                                   "<code>KARTNO_merged_analiz.json</code> / <code>KARTNO_<code>merged_best.json</code> / <code>modelN.json</code>lt;model adı<code>merged_best.json</code> / <code>modelN.json</code>gt;_analiz.json</code> dosyasını seçin."
                                   if self.doc is None else
                                   "<b>Kontrolü başlat</b> ile sorular cevaplanır.") + "</p>")
            self.table.blockSignals(False)
            return
        counts = self.result.counts()
        self.counts_label.setText("  ·  ".join(
            f"<span style='color:{theme.color(STATUS_COLORS[s])}'><b>{dr.STATUS_LABELS[s]}</b>: {counts.get(s, 0)}</span>"
            for s in (dr.BAD, dr.PARTIAL, dr.UNKNOWN, dr.OK, dr.PENDING) if s != dr.PENDING or counts.get(s))
            + (f"  ·  <b>Sorular dışı uyumsuzluk</b>: {len(self.result.issues)}" if self.result.issues else "")
            + (f"  ·  <b>Kartın işlevini etkileyen bulgu</b>: {len(self.result.functional_impacts())}"
               if self.result.functional_impacts() else "")
            + ("<br>Kritikliğe göre: " + "  ·  ".join(f"<b>{html.escape(label)}</b>: {len(items)}"
                                                    for label, items in self.result.classified())
               if self.result.classified() else ""))
        wanted = self.filter_combo.currentData()
        if wanted == "issues":
            self._shown = list(self.result.issues)
        elif wanted == "impact":
            self._shown = [a for a in self.result.answers if a.status in (dr.BAD, dr.PARTIAL)
                           and any(f.affects_function for f in a.findings)]
            self._shown += [i for i in self.result.issues if i.affects_function]
        elif isinstance(wanted, str) and wanted.startswith("class:"):
            self._shown = dict(self.result.classified()).get(wanted[6:], [])
        else:
            self._shown = [a for a in self.result.answers if wanted is None or a.status == wanted]
            if wanted is None:
                self._shown += self.result.issues
        self.table.setRowCount(len(self._shown))
        for row, a in enumerate(self._shown):
            if isinstance(a, dr.Issue):
                values = [a.iid, dr.ISSUE_GROUP, a.kind, "", "", f"Önem: {dr.SEVERITY_LABELS.get(a.severity, a.severity)}",
                          "Model" if a.source == "model" else "Analiz", str(len(a.refs)), a.text]
                color = SEVERITY_COLORS.get(a.severity, "text")
            else:
                values = [a.qid, a.group, a.question, a.criticality, "Evet" if a.brs else "Hayır", dr.STATUS_LABELS.get(a.status, a.status),
                          dr.SOURCE_LABELS.get(a.method, a.method), str(len(a.findings)), a.summary]
                color = STATUS_COLORS.get(a.status, "text")
            for col, text in enumerate(values):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                if col == RESULT_COL:
                    item.setForeground(theme.qcolor(color))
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

    def selected_item_id(self) -> str | None:
        row = self.table.currentRow()
        if not 0 <= row < len(self._shown):
            return None
        a = self._shown[row]
        return a.iid if isinstance(a, dr.Issue) else a.qid

    def open_in_chat(self) -> bool:
        item = self.selected_item_id()
        if item is None or self.result is None:
            return False
        self.state.open_review_item.emit(item)
        return True

    def _show_detail(self, row: int) -> None:
        self.chat_button.setEnabled(0 <= row < len(self._shown) and self.result is not None)
        if not 0 <= row < len(self._shown):
            self.detail.setHtml("")
            return
        a = self._shown[row]
        if isinstance(a, dr.Issue):
            color = theme.color(SEVERITY_COLORS.get(a.severity, "text"))
            parts = [f"<p><b>{html.escape(a.iid)}. {html.escape(a.text)}</b></p>",
                     f"<p>Önem: <b style='color:{color}'>{html.escape(dr.SEVERITY_LABELS.get(a.severity, a.severity))}"
                     f"</b> · {'Model' if a.source == 'model' else 'Analiz dosyası'} · tür: {html.escape(a.kind)}"
                     + (f" · blok <b>{html.escape(a.block_id)}</b>" if a.block_id else "") + "</p>"]
            for label, text in (("Datasheet", a.datasheet_claim), ("Netlist", a.netlist_evidence),
                                ("Gerekçe", a.reasoning), ("Parçalar", ", ".join(a.refs)),
                                ("Kartın işlevini etkiler", dr.impact_label(a.affects_function, a.impact))):
                if text:
                    parts.append(f"<p><i>{label}:</i> {html.escape(text)}</p>")
            self.detail.setHtml("".join(parts))
            return
        color = theme.color(STATUS_COLORS.get(a.status, "text"))
        parts = [f"<p><b>{html.escape(a.qid)}. {html.escape(a.question)}</b></p>",
                 f"<p>Sonuç: <b style='color:{color}'>{html.escape(dr.STATUS_LABELS.get(a.status, a.status))}</b> "
                 f"· {html.escape(dr.SOURCE_LABELS.get(a.method, a.method))}"
                 + (f" · Kritiklik: <b>{html.escape(a.criticality)}</b>" if a.criticality else "")
                 + (" · BRS'ye bağımlı" if a.brs else "") + "</p>"]
        if a.summary:
            parts.append(f"<p>{html.escape(a.summary)}</p>")
        for note in a.model_notes:
            parts.append(f"<p><i>Model:</i> {html.escape(note)}</p>")
        if a.how_to_check:
            parts.append(f"<p style='color:{theme.color('muted')}'><i>Nasıl doğrulanır:</i> "
                         f"{html.escape(a.how_to_check)}</p>")
        brs_lines = self.result.brs_lines(a) if self.result is not None else []
        if brs_lines:
            parts.append("<p><i>İlgili BRS maddeleri:</i><br>" + "<br>".join(html.escape(x) for x in brs_lines)
                         + "</p>")
        if a.findings:
            items = []
            for f in a.findings:
                tag = "<i>[model]</i> " if f.source == "model" else ""
                where = f"<b>{html.escape(f.block_id)}</b>: " if f.block_id else ""
                refs = (f" <span style='color:{theme.color('faint')}'>({html.escape(', '.join(f.refs[:8]))})</span>"
                        if f.refs else "")
                impact = (f"<br><span style='color:{theme.color('accent_text')}'><b>İşlevi etkiler:</b> "
                          f"{html.escape(f.impact or '-')}</span>" if f.affects_function else "")
                items.append(f"<li>{tag}{where}{html.escape(f.text)}{refs}{impact}</li>")
            parts.append("<ul>" + "".join(items) + "</ul>")
        if self.result and self.result.notes and row == 0:
            parts.append(f"<p style='color:{theme.color('faint')}'>Notlar: " +
                         html.escape(" · ".join(self.result.notes)) + "</p>")
        self.detail.setHtml("".join(parts))
