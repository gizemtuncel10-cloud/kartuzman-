"""Ekranlarda ortak kullanılan küçük bileşenler."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout, QWidget


class PageHeader(QWidget):
    def __init__(self, title: str, description: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 8)
        title_label = QLabel(title)
        font = title_label.font()
        font.setPointSizeF(font.pointSizeF() * 1.4)
        font.setBold(True)
        title_label.setFont(font)
        desc_label = QLabel(description)
        desc_label.setWordWrap(True)
        desc_label.setObjectName("pageDescription")
        layout.addWidget(title_label)
        layout.addWidget(desc_label)


class StageNotice(QFrame):
    """Henüz bağlanmamış işlevler için bilgi şeridi."""

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("stageNotice")
        self.setFrameShape(QFrame.StyledPanel)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        label = QLabel(text)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(label)


def summary_label(text: str = "-") -> QLabel:
    label = QLabel(text)
    label.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return label


APP_STYLE = """
#stageNotice { background: palette(alternate-base); border: 1px solid #c9a227; border-radius: 4px; }
#pageDescription { color: palette(placeholder-text); }
#stepList::item { padding: 8px 6px; }
#statusOk { color: #2e7d32; }
#statusError { color: #c62828; }
"""
