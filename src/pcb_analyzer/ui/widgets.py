"""Ekranlarda ortak kullanılan küçük bileşenler."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout, QWidget


class PageHeader(QWidget):
    def __init__(self, title: str, description: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 12)
        layout.setSpacing(6)
        title_label = QLabel(title)
        title_label.setObjectName("pageTitle")
        accent = QFrame()
        accent.setObjectName("pageAccent")
        accent.setFixedSize(56, 3)
        desc_label = QLabel(description)
        desc_label.setWordWrap(True)
        desc_label.setObjectName("pageDescription")
        layout.addWidget(title_label)
        layout.addWidget(accent)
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

