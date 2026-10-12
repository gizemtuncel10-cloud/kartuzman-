"""Ekranlar arasında paylaşılan oturum durumu."""
from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from ..loading import LoadedBoard


class AppState(QObject):
    board_changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.board: LoadedBoard | None = None

    def set_board(self, board: LoadedBoard | None) -> None:
        self.board = board
        self.board_changed.emit()
