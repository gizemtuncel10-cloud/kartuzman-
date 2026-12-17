"""Ekranlar arasında paylaşılan oturum durumu."""
from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from ..loading import LoadedBoard
from ..rails import RailCandidate, RailEdit


class AppState(QObject):
    board_changed = Signal()
    rails_changed = Signal()
    production_finished = Signal()
    review_finished = Signal()          # tasarım kontrolü bitti (soru-cevap kullanır, 2026-12-17)
    open_review_item = Signal(str)      # "Soru-cevapta aç": Q12 / M005 / D003

    def __init__(self) -> None:
        super().__init__()
        self.board: LoadedBoard | None = None
        # Ray onayı (SPEC 5 Adım 1): tespit edilen ilk liste, onaylanan kayıtlar ve kullanıcı değişiklikleri.
        self.rail_candidates: list[RailCandidate] = []
        self.verified_rails: list[dict] | None = None
        self.rail_edits: list[RailEdit] = []
        self.blocks = None  # BlockResult (SPEC 5 Adım 2)
        self.block_edits: list[dict] = []   # blok önizlemede onaylanan düzenlemeler (çapa refdes'le)
        self.discrepancies = None  # list[Discrepancy] (SPEC 5 Adım 3)
        self.production = None     # {"results", "outputs", "out_dir", "model_ids"} (SPEC 5 Adım 4)
        self.review = None         # {"result": ReviewResult.to_dict(), "doc": kontrol edilen belge, "source": str}

    def set_review(self, result: dict, doc: dict | None, source: str) -> None:
        self.review = {"result": result, "doc": doc, "source": source}
        self.review_finished.emit()

    def set_board(self, board: LoadedBoard | None) -> None:
        if board is not self.board:
            self.block_edits = []
        self.board = board
        self.rail_candidates = []
        self.set_verified_rails(None, [])
        self.board_changed.emit()

    def set_verified_rails(self, rails: list[dict] | None, edits: list[RailEdit]) -> None:
        self.verified_rails = rails
        self.rail_edits = edits
        self.rails_changed.emit()
