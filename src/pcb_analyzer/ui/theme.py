"""Görünüm: renk paleti, yazı tipleri ve uygulama geneli stil (koyu ve açık tema).

Tüm renkler buradaki tokenlardan gelir; ekranlar sabit renk yazmaz (``color("danger")`` kullanır).
Tema seçimi QSettings'te saklanır (kart verisi değil, yalnız görünüm tercihi).
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSettings, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QPushButton, QWidget

UI_FONTS = ["Segoe UI Variable Text", "Segoe UI", "Inter", "SF Pro Text", "Noto Sans", "DejaVu Sans"]
MONO_FONTS = ["Cascadia Mono", "Cascadia Code", "Consolas", "JetBrains Mono", "DejaVu Sans Mono"]

THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "bg": "#0E1120", "sidebar": "#0A0D1A", "surface": "#151A2E", "surface2": "#1C2240",
        "input": "#11152A", "border": "#272E52", "border_strong": "#3A4375",
        "text": "#E7E9F5", "muted": "#9AA3C7", "faint": "#636C93",
        "accent": "#8B6CFF", "accent2": "#22D3EE", "accent_text": "#B9A8FF",
        "success": "#34D399", "warning": "#FBBF24", "danger": "#F87171",
        "selection": "#3B2F7A", "question_bg": "#1E2147", "notice_bg": "#2A2414",
    },
    "light": {
        "bg": "#F5F6FB", "sidebar": "#ECEEF8", "surface": "#FFFFFF", "surface2": "#F0F1F9",
        "input": "#FFFFFF", "border": "#DADDEE", "border_strong": "#BFC4E0",
        "text": "#171A2E", "muted": "#5B6285", "faint": "#8D93B0",
        "accent": "#6D4AFF", "accent2": "#0EA5C6", "accent_text": "#5B3BE6",
        "success": "#15936A", "warning": "#B7791F", "danger": "#D93A3A",
        "selection": "#DCD3FF", "question_bg": "#EEEBFF", "notice_bg": "#FFF7E0",
    },
}

_CHECK = (Path(__file__).parent / "assets" / "check.svg").as_posix()


def _arrow(direction: str, c: dict[str, str]) -> str:
    """Kaydırma çubuğu oku (kullanıcı isteği 2026-11-10: adım adım kaydırmak için çubuğun uçlarında ok)."""
    variant = "dark" if c.get("bg") == THEMES["dark"]["bg"] else "light"
    return (Path(__file__).parent / "assets" / f"arrow_{direction}_{variant}.svg").as_posix()
_mode = "dark"
_applied: tuple | None = None
_SETTINGS = ("PCB Kart Analizi", "arayuz")


def mode() -> str:
    return _mode


def color(name: str) -> str:
    return THEMES[_mode][name]


def qcolor(name: str) -> QColor:
    return QColor(color(name))


def saved_mode() -> str:
    try:
        value = QSettings(*_SETTINGS).value("tema", "dark")
    except Exception:  # noqa: BLE001 - görünüm tercihi okunamazsa varsayılan
        value = "dark"
    return value if value in THEMES else "dark"


def save_mode(value: str) -> None:
    try:
        QSettings(*_SETTINGS).setValue("tema", value)
    except Exception:  # noqa: BLE001
        pass


def ui_font(point_size: float = 10.0) -> QFont:
    font = QFont()
    font.setFamilies(UI_FONTS)
    font.setPointSizeF(point_size)
    font.setStyleStrategy(QFont.PreferAntialias)
    return font


def mono_font(point_size: float = 9.5) -> QFont:
    font = QFont()
    font.setFamilies(MONO_FONTS)
    font.setStyleHint(QFont.Monospace)
    font.setPointSizeF(point_size)
    return font


def mark(button: QPushButton, kind: str = "primary") -> QPushButton:
    """Düğme türü: "primary" (ana eylem, renkli), "danger" (geri alınamaz eylem)."""
    button.setProperty(kind, True)
    return button


def _palette(c: dict[str, str]) -> QPalette:
    p = QPalette()
    roles = {
        QPalette.Window: c["bg"], QPalette.WindowText: c["text"], QPalette.Base: c["input"],
        QPalette.AlternateBase: c["surface2"], QPalette.ToolTipBase: c["surface2"], QPalette.ToolTipText: c["text"],
        QPalette.Text: c["text"], QPalette.Button: c["surface2"], QPalette.ButtonText: c["text"],
        QPalette.BrightText: c["danger"], QPalette.Highlight: c["accent"], QPalette.HighlightedText: "#FFFFFF",
        QPalette.Link: c["accent2"], QPalette.PlaceholderText: c["faint"], QPalette.Mid: c["border"],
        QPalette.Midlight: c["border"], QPalette.Dark: c["sidebar"], QPalette.Light: c["surface2"],
    }
    for role, value in roles.items():
        p.setColor(role, QColor(value))
    for role in (QPalette.Text, QPalette.WindowText, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, QColor(c["faint"]))
    return p


def stylesheet(c: dict[str, str]) -> str:
    grad = f"qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {c['accent']}, stop:1 {c['accent2']})"
    return f"""
QWidget {{ color: {c['text']}; }}
QMainWindow, QStackedWidget > QWidget, QDialog {{ background: {c['bg']}; }}
QToolTip {{ background: {c['surface2']}; color: {c['text']}; border: 1px solid {c['border_strong']};
            border-radius: 6px; padding: 6px 8px; }}

#sidebar {{ background: {c['sidebar']}; border-right: 1px solid {c['border']}; }}
#brandMark {{ background: transparent; }}
#brandTitle {{ font-size: 15pt; font-weight: 700; color: {c['text']}; }}
#brandName {{ font-size: 10pt; font-weight: 600; color: {c['text']}; }}
#brandSub {{ color: {c['accent_text']}; font-size: 8.5pt; letter-spacing: 1px; }}
#sidebarFooter {{ color: {c['faint']}; font-size: 8.5pt; }}
#stepList {{ background: transparent; border: none; outline: 0; font-size: 10.5pt; }}
#stepList::item {{ color: {c['muted']}; padding: 10px 12px; margin: 2px 8px; border-radius: 8px;
                   border-left: 3px solid transparent; }}
#stepList::item:hover {{ background: {c['surface']}; color: {c['text']}; }}
#stepList::item:selected {{ color: {c['text']}; border-left: 3px solid {c['accent']};
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {c['selection']}, stop:1 {c['sidebar']}); }}

#pageTitle {{ font-size: 19pt; font-weight: 700; }}
#pageAccent {{ background: {grad}; border-radius: 2px; }}
#pageDescription {{ color: {c['muted']}; font-size: 10pt; }}
#stageNotice {{ background: {c['notice_bg']}; border: 1px solid {c['warning']}; border-radius: 8px; }}
#statusOk {{ color: {c['success']}; }}
#statusError {{ color: {c['danger']}; }}

QGroupBox {{ background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 12px;
             margin-top: 16px; padding: 14px 12px 10px 12px; font-weight: 600; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 14px; padding: 0 6px; color: {c['accent_text']}; }}
QLabel {{ background: transparent; }}

QPushButton {{ background: {c['surface2']}; color: {c['text']}; border: 1px solid {c['border']};
               border-radius: 8px; padding: 7px 16px; font-weight: 600; }}
QPushButton:hover {{ border: 1px solid {c['accent']}; }}
QPushButton:pressed {{ background: {c['selection']}; }}
QPushButton:disabled {{ color: {c['faint']}; background: {c['surface']}; border: 1px solid {c['border']}; }}
QPushButton[primary="true"] {{ background: {grad}; color: #FFFFFF; border: none; padding: 8px 18px; }}
QPushButton[primary="true"]:hover {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                                     stop:0 {c['accent_text']}, stop:1 {c['accent2']}); }}
QPushButton[primary="true"]:disabled {{ background: {c['surface2']}; color: {c['faint']}; }}
QPushButton[danger="true"] {{ color: {c['danger']}; border: 1px solid {c['danger']}; background: transparent; }}

QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextEdit, QTextBrowser {{
    background: {c['input']}; border: 1px solid {c['border']}; border-radius: 8px; padding: 6px 8px;
    selection-background-color: {c['accent']}; selection-color: #FFFFFF; }}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QPlainTextEdit:focus, QTextEdit:focus {{
    border: 1px solid {c['accent']}; }}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{ color: {c['faint']}; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox QLineEdit {{ border: none; padding: 0; margin: 0; background: transparent; }}
QComboBox#cellCombo {{ padding: 2px 6px; border-radius: 6px; }}
QComboBox QAbstractItemView {{ background: {c['surface']}; border: 1px solid {c['border_strong']};
    selection-background-color: {c['selection']}; selection-color: {c['text']}; outline: 0; }}
QSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{
    width: 16px; border: none; background: transparent; }}

QTableWidget, QTableView, QTreeWidget, QTreeView, QListWidget {{
    background: {c['surface']}; alternate-background-color: {c['surface2']}; border: 1px solid {c['border']};
    border-radius: 10px; gridline-color: {c['border']}; selection-background-color: {c['selection']};
    selection-color: {c['text']}; outline: 0; }}
QTableWidget::item, QTreeWidget::item {{ padding: 4px; }}
QHeaderView {{ background: transparent; }}
QHeaderView::section {{ background: {c['surface2']}; color: {c['muted']}; padding: 7px 8px; border: none;
    border-bottom: 1px solid {c['border_strong']}; border-right: 1px solid {c['border']}; font-weight: 600; }}
QTableCornerButton::section {{ background: {c['surface2']}; border: none; }}

QTabWidget::pane {{ border: 1px solid {c['border']}; border-radius: 10px; top: -1px; background: {c['surface']}; }}
QTabBar::tab {{ background: transparent; color: {c['muted']}; padding: 8px 16px; margin-right: 2px;
                border-bottom: 2px solid transparent; font-weight: 600; }}
QTabBar::tab:hover {{ color: {c['text']}; }}
QTabBar::tab:selected {{ color: {c['text']}; border-bottom: 2px solid {c['accent']}; }}

QProgressBar {{ background: {c['surface2']}; border: 1px solid {c['border']}; border-radius: 7px;
                text-align: center; color: {c['text']}; min-height: 16px; }}
QProgressBar::chunk {{ border-radius: 6px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {c['accent']}, stop:1 {c['accent2']}); }}

QCheckBox, QRadioButton {{ spacing: 8px; background: transparent; }}
QCheckBox::indicator, QGroupBox::indicator, QTableView::indicator, QTreeView::indicator, QListView::indicator {{
    width: 16px; height: 16px; border: 1px solid {c['border_strong']}; border-radius: 4px; background: {c['input']}; }}
QRadioButton::indicator {{ width: 16px; height: 16px; border: 1px solid {c['border_strong']}; border-radius: 8px;
    background: {c['input']}; }}
QCheckBox::indicator:hover, QRadioButton::indicator:hover, QTableView::indicator:hover {{ border: 1px solid {c['accent']}; }}
QCheckBox::indicator:checked, QGroupBox::indicator:checked, QTableView::indicator:checked,
QTreeView::indicator:checked, QListView::indicator:checked {{
    background: {c['accent']}; border: 1px solid {c['accent']}; image: url({_CHECK}); }}
QRadioButton::indicator:checked {{ background: {c['input']}; border: 5px solid {c['accent']}; }}
QCheckBox::indicator:disabled, QTableView::indicator:disabled {{ background: {c['surface']}; border: 1px solid {c['border']}; }}
QScrollBar:vertical {{ background: {c['surface2']}; width: 16px; margin: 17px 0 17px 0; border-radius: 4px; }}
QScrollBar:horizontal {{ background: {c['surface2']}; height: 16px; margin: 0 17px 0 17px; border-radius: 4px; }}
QScrollBar::handle {{ background: {c['border_strong']}; border-radius: 4px; min-height: 24px; min-width: 24px; }}
QScrollBar::handle:vertical {{ margin: 0 2px; }}
QScrollBar::handle:horizontal {{ margin: 2px 0; }}
QScrollBar::handle:hover {{ background: {c['accent']}; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}
QScrollBar::sub-line:vertical {{ subcontrol-origin: margin; subcontrol-position: top; height: 16px; width: 16px;
    background: {c['surface2']}; border: 1px solid {c['border']}; border-radius: 4px; }}
QScrollBar::add-line:vertical {{ subcontrol-origin: margin; subcontrol-position: bottom; height: 16px; width: 16px;
    background: {c['surface2']}; border: 1px solid {c['border']}; border-radius: 4px; }}
QScrollBar::sub-line:horizontal {{ subcontrol-origin: margin; subcontrol-position: left; width: 16px; height: 16px;
    background: {c['surface2']}; border: 1px solid {c['border']}; border-radius: 4px; }}
QScrollBar::add-line:horizontal {{ subcontrol-origin: margin; subcontrol-position: right; width: 16px; height: 16px;
    background: {c['surface2']}; border: 1px solid {c['border']}; border-radius: 4px; }}
QScrollBar::sub-line:hover, QScrollBar::add-line:hover {{ border: 1px solid {c['accent']}; }}
QScrollBar::sub-line:pressed, QScrollBar::add-line:pressed {{ background: {c['selection']}; }}
QScrollBar::up-arrow:vertical {{ image: url({_arrow('up', c)}); width: 10px; height: 10px; }}
QScrollBar::down-arrow:vertical {{ image: url({_arrow('down', c)}); width: 10px; height: 10px; }}
QScrollBar::left-arrow:horizontal {{ image: url({_arrow('left', c)}); width: 10px; height: 10px; }}
QScrollBar::right-arrow:horizontal {{ image: url({_arrow('right', c)}); width: 10px; height: 10px; }}
QSplitter::handle {{ background: {c['border']}; }}
QStatusBar {{ background: {c['sidebar']}; color: {c['muted']}; border-top: 1px solid {c['border']}; }}
QStatusBar QLabel {{ color: {c['muted']}; }}
QMenu {{ background: {c['surface']}; border: 1px solid {c['border_strong']}; padding: 4px; }}
QMenu::item:selected {{ background: {c['selection']}; border-radius: 4px; }}
QMessageBox {{ background: {c['bg']}; }}
"""


def apply_theme(target: QWidget | None = None, value: str | None = None) -> str:
    """Temayı uygular. ``target`` verilmezse uygulamanın tamamına (palet + stil + yazı tipi)."""
    global _mode, _applied
    _mode = value if value in THEMES else saved_mode()
    c = THEMES[_mode]
    app = QApplication.instance()
    if target is None and _applied == (id(app), _mode):
        return _mode          # aynı tema zaten uygulanmış: tüm pencereleri yeniden boyamaya gerek yok
    if app is not None:
        app.setStyle("Fusion")
        app.setPalette(_palette(c))
        app.setFont(ui_font())
        app.setWindowIcon(app_icon())
    (target or app).setStyleSheet(stylesheet(c))
    if target is None:
        _applied = (id(app), _mode)
    return _mode


def app_icon(size: int = 256) -> QIcon:
    """Kod ile çizilen simge: degrade zeminde devre izleri ve parlayan merkez düğüm."""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    g = QLinearGradient(0, 0, size, size)
    g.setColorAt(0, QColor("#8B6CFF"))
    g.setColorAt(1, QColor("#22D3EE"))
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, size, size), size * 0.22, size * 0.22)
    p.fillPath(path, g)
    s = size / 256
    p.setPen(QPen(QColor(255, 255, 255, 230), 12 * s, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    for pts in (((48, 80), (96, 80), (128, 112)), ((48, 176), (96, 176), (128, 144)),
                ((208, 80), (160, 80), (128, 112)), ((208, 176), (160, 176), (128, 144))):
        p.drawPolyline([QPointF(x * s, y * s) for x, y in pts])
    p.setBrush(QColor("#FFFFFF"))
    p.setPen(Qt.NoPen)
    for x, y in ((48, 80), (48, 176), (208, 80), (208, 176)):
        p.drawEllipse(QPointF(x * s, y * s), 14 * s, 14 * s)
    p.setBrush(QColor(255, 255, 255, 70))
    p.drawEllipse(QPointF(128 * s, 128 * s), 46 * s, 46 * s)
    p.setBrush(QColor("#FFFFFF"))
    p.drawRoundedRect(QRectF(100 * s, 100 * s, 56 * s, 56 * s), 12 * s, 12 * s)
    p.end()
    return QIcon(pm)
