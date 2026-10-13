"""Ana pencere: soldaki adım listesi ve adım adım ilerleyen ekranlar (SPEC 9)."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QHBoxLayout, QListWidget, QMainWindow, QPushButton, QSplitter, QStackedWidget, QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..config import AppConfig
from .pages.blocks_page import BlocksPage
from .pages.chat_page import ChatPage
from .pages.input_page import InputPage
from .pages.rails_page import RailsPage
from .pages.results_page import ResultsPage
from .pages.run_page import RunPage
from .pages.settings_page import SettingsPage
from .state import AppState
from .widgets import APP_STYLE

STEP_TITLES = [
    "1. Ayarlar",
    "2. Girdi",
    "3. Ray onayı",
    "4. Blok önizleme",
    "5. Çalıştırma",
    "6. Sonuç",
    "7. Soru-cevap",
]


class MainWindow(QMainWindow):
    def __init__(self, config: AppConfig) -> None:
        super().__init__()
        self.config = config
        self.state = AppState()
        self.setWindowTitle(f"PCB Kart Analizi {__version__}")
        self.resize(1200, 800)
        self.setStyleSheet(APP_STYLE)

        self.settings_page = SettingsPage(config)
        self.input_page = InputPage(config, self.state)
        self.rails_page = RailsPage(config, self.state)
        self.blocks_page = BlocksPage(config, self.state)
        self.run_page = RunPage(config, self.state)
        self.results_page = ResultsPage(config, self.state)
        self.chat_page = ChatPage(config, self.state)
        self.pages = [
            self.settings_page, self.input_page, self.rails_page,
            self.blocks_page, self.run_page, self.results_page, self.chat_page,
        ]

        self.step_list = QListWidget()
        self.step_list.setObjectName("stepList")
        self.step_list.addItems(STEP_TITLES)
        self.step_list.setMaximumWidth(220)

        self.stack = QStackedWidget()
        for page in self.pages:
            self.stack.addWidget(page)

        self.back_button = QPushButton("← Geri")
        self.next_button = QPushButton("İleri →")
        self.back_button.clicked.connect(lambda: self.go_to(self.stack.currentIndex() - 1))
        self.next_button.clicked.connect(lambda: self.go_to(self.stack.currentIndex() + 1))
        nav = QHBoxLayout()
        nav.addWidget(self.back_button)
        nav.addStretch(1)
        nav.addWidget(self.next_button)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.addWidget(self.stack, 1)
        right_layout.addLayout(nav)

        splitter = QSplitter()
        splitter.addWidget(self.step_list)
        splitter.addWidget(right)
        splitter.setStretchFactor(1, 1)
        self.setCentralWidget(splitter)

        self.step_list.currentRowChanged.connect(self._on_step_changed)
        self.settings_page.config_saved.connect(self._on_config_saved)
        self.step_list.setCurrentRow(0)
        self.statusBar().showMessage("Hazır. Veri yalnızca ayarlarda girilen şirket içi API'lere gönderilir.")

    def go_to(self, index: int) -> None:
        if 0 <= index < len(self.pages):
            self.step_list.setCurrentRow(index)

    def _on_step_changed(self, index: int) -> None:
        if index < 0:
            return
        self.stack.setCurrentIndex(index)
        self.back_button.setEnabled(index > 0)
        self.next_button.setEnabled(index < len(self.pages) - 1)

    def _on_config_saved(self) -> None:
        self.run_page.refresh_models()
        self.input_page.refresh_models()
        self.chat_page.refresh_models()
        self.rails_page.refresh_models()
        self.blocks_page.start_split()
        self.statusBar().showMessage("Ayarlar kaydedildi.", 5000)
