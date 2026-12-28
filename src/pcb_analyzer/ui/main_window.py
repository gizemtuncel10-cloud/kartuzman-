"""Ana pencere: soldaki adım listesi ve adım adım ilerleyen ekranlar (SPEC 9)."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QPushButton, QStackedWidget,
    QVBoxLayout, QWidget,
)

from .. import __version__
from ..config import AppConfig
from .pages.blocks_page import BlocksPage
from .pages.chat_page import ChatPage
from .pages.input_page import InputPage
from .pages.rails_page import RailsPage
from .pages.results_page import ResultsPage
from .pages.review_page import ReviewPage
from .pages.run_page import RunPage
from .pages.settings_page import SettingsPage
from .state import AppState
from . import theme

STEP_TITLES = [
    "1. Ayarlar",
    "2. Girdi",
    "3. Ray onayı",
    "4. Blok önizleme",
    "5. Çalıştırma",
    "6. Sonuç",
    "7. Tasarım kontrolü",
    "8. Soru-cevap",
]


# Arayüzde görünen ad (kullanıcı isteği 2026-11-15). Ayar/QSettings adları değişmez (kayıtlı tercihler korunur).
APP_NAME = "KARTAI"
APP_SUBTITLE = "Şematik Analiz Asistanı"
APP_TITLE = f"{APP_NAME} {APP_SUBTITLE}"

class MainWindow(QMainWindow):
    def __init__(self, config: AppConfig) -> None:
        super().__init__()
        self.config = config
        self.state = AppState()
        self.setWindowTitle(f"{APP_TITLE} {__version__}")
        self.resize(1280, 820)
        theme.apply_theme()
        from PySide6.QtWidgets import QApplication
        from . import wheel_guard
        wheel_guard.install(QApplication.instance())   # tekerlek kutuları değiştirmesin (2026-11-29)
        self.setWindowIcon(theme.app_icon())

        self.settings_page = SettingsPage(config)
        self.input_page = InputPage(config, self.state)
        self.rails_page = RailsPage(config, self.state)
        self.blocks_page = BlocksPage(config, self.state)
        self.run_page = RunPage(config, self.state)
        self.results_page = ResultsPage(config, self.state)
        self.review_page = ReviewPage(config, self.state)
        self.chat_page = ChatPage(config, self.state)
        # Analiz bitince tasarım kontrolü (2026-12-28): review_page analiz dosyasını kendi bağlantısıyla önce yükler.
        self.state.production_finished.connect(self._auto_review)
        self.pages = [
            self.settings_page, self.input_page, self.rails_page,
            self.blocks_page, self.run_page, self.results_page, self.review_page, self.chat_page,
        ]

        self.step_list = QListWidget()
        self.step_list.setObjectName("stepList")
        for title in STEP_TITLES:
            item = QListWidgetItem(title)
            item.setSizeHint(QSize(0, 42))
            self.step_list.addItem(item)
        self.step_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        sidebar = self._sidebar()

        self.stack = QStackedWidget()
        for page in self.pages:
            self.stack.addWidget(page)

        self.back_button = QPushButton("← Geri")
        self.next_button = theme.mark(QPushButton("İleri →"))
        self.back_button.clicked.connect(lambda: self.go_to(self.stack.currentIndex() - 1))
        self.next_button.clicked.connect(lambda: self.go_to(self.stack.currentIndex() + 1))
        nav = QHBoxLayout()
        nav.addWidget(self.back_button)
        nav.addStretch(1)
        nav.addWidget(self.next_button)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(24, 18, 24, 14)
        right_layout.addWidget(self.stack, 1)
        right_layout.addLayout(nav)

        central = QWidget()
        row = QHBoxLayout(central)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(sidebar)
        row.addWidget(right, 1)
        self.setCentralWidget(central)

        self.step_list.currentRowChanged.connect(self._on_step_changed)
        self.settings_page.config_saved.connect(self._on_config_saved)
        self.state.open_review_item.connect(self._open_review_item)
        self.step_list.setCurrentRow(0)
        self.statusBar().showMessage("Hazır. Veri yalnızca ayarlarda girilen şirket içi API'lere gönderilir.")

    def _sidebar(self) -> QWidget:
        side = QWidget()
        side.setObjectName("sidebar")
        side.setAttribute(Qt.WA_StyledBackground, True)
        side.setFixedWidth(250)
        lay = QVBoxLayout(side)
        lay.setContentsMargins(14, 20, 14, 14)
        lay.setSpacing(4)
        brand = QHBoxLayout()
        mark = QLabel()
        mark.setObjectName("brandMark")
        mark.setPixmap(theme.app_icon().pixmap(40, 40))
        names = QVBoxLayout()
        names.setSpacing(0)
        title = QLabel(APP_NAME)
        title.setObjectName("brandTitle")
        subtitle = QLabel(APP_SUBTITLE)
        subtitle.setObjectName("brandName")
        sub = QLabel("YAPAY ZEKÂ DESTEKLİ")
        sub.setObjectName("brandSub")
        # Üç satır arası görünen boşluk eşit olsun (kullanıcı isteği 2026-11-15): büyük yazı tipinin alt payı
        # kırpılır, ikinci ve üçüncü satır arasına aynı boşluk eklenir.
        title.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        title.setFixedHeight(title.sizeHint().height() - 4)
        names.addWidget(title)
        names.addWidget(subtitle)
        names.addSpacing(2)
        names.addWidget(sub)
        names.addStretch(1)
        # İkon ortadaki satırın ("Şematik Analiz Asistanı") ortasına hizalanır (kullanıcı isteği 2026-11-15).
        middle = title.height() + names.spacing() + subtitle.sizeHint().height() / 2
        offset = int(round(middle - mark.sizeHint().height() / 2))
        icon_col = QVBoxLayout()
        icon_col.setContentsMargins(0, max(offset, 0), 0, 0)
        icon_col.addWidget(mark, 0, Qt.AlignTop)
        icon_col.addStretch(1)
        names.setContentsMargins(0, max(-offset, 0), 0, 0)
        brand.addLayout(icon_col)
        brand.addSpacing(6)
        brand.addLayout(names, 1)
        lay.addLayout(brand)
        lay.addSpacing(18)
        lay.addWidget(self.step_list, 1)
        self.theme_button = QPushButton()
        self.theme_button.setToolTip("Koyu / açık tema")
        self.theme_button.clicked.connect(self.toggle_theme)
        self._update_theme_button()
        lay.addWidget(self.theme_button)
        footer = QLabel(f"🔒 Veri yalnız şirket içi API'lere gider\nSürüm {__version__}")
        footer.setObjectName("sidebarFooter")
        footer.setWordWrap(True)
        lay.addSpacing(6)
        lay.addWidget(footer)
        return side

    def _update_theme_button(self) -> None:
        self.theme_button.setText("☀  Açık tema" if theme.mode() == "dark" else "☾  Koyu tema")

    def toggle_theme(self) -> None:
        new = "light" if theme.mode() == "dark" else "dark"
        theme.save_mode(new)
        theme.apply_theme(value=new)
        self._update_theme_button()
        for page in self.pages:
            refresh = getattr(page, "on_theme_changed", None)
            if refresh:
                refresh()

    def _open_review_item(self, item_id: str) -> None:
        """Tasarım kontrolündeki bulguyu Soru-cevap ekranında açar (2026-12-17)."""
        if self.chat_page.focus_review_item(item_id):
            self.go_to(self.pages.index(self.chat_page))

    def go_to(self, index: int) -> None:
        if 0 <= index < len(self.pages):
            self.step_list.setCurrentRow(index)

    def _on_step_changed(self, index: int) -> None:
        if index < 0:
            return
        self.stack.setCurrentIndex(index)
        self.back_button.setEnabled(index > 0)
        self.next_button.setEnabled(index < len(self.pages) - 1)

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt adı
        """Zamanlı başlatma bekliyorsa kapatmadan önce sorulur (kapanınca çalıştırma başlamaz)."""
        when = getattr(self.run_page, "_scheduled_at", None)
        if when is not None:
            answer = QMessageBox.question(
                self, "Zamanlı başlatma bekliyor",
                f"Çalıştırma {when:%d.%m %H:%M} için zamanlandı. Uygulama kapanırsa başlamaz. Yine de kapatılsın mı?")
            if answer != QMessageBox.Yes:
                event.ignore()
                return
            self.run_page.unschedule(None)
        super().closeEvent(event)

    def _auto_review(self) -> None:
        if self.config.design_review.start_after_analysis:
            self.run_page._log(self.review_page.auto_start())

    def _on_config_saved(self) -> None:
        self.run_page.refresh_models()
        self.input_page.refresh_models()
        self.chat_page.refresh_models()
        self.review_page.refresh_models()
        self.rails_page.refresh_models()
        self.blocks_page.refresh_models()
        self.blocks_page.start_split()
        self.statusBar().showMessage("Ayarlar kaydedildi.", 5000)
