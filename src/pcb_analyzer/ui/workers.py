"""Arka plan işleri: ağ çağrıları ve uzun hesaplar arayüzü dondurmasın diye (SPEC 9)."""
from __future__ import annotations

import threading
import traceback
from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal


class CancelToken:
    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()


class TaskSignals(QObject):
    progress = Signal(int, int, str)   # tamamlanan, toplam, mesaj
    finished = Signal(object)          # sonuç
    failed = Signal(str)               # Türkçe hata özeti
    cancelled = Signal()
    event = Signal(object)             # ayrıntılı ilerleme olayları (üretim aşaması)


class BackgroundTask(QRunnable):
    """``fn(report, token)`` fonksiyonunu iş parçacığı havuzunda çalıştırır.

    ``report(done, total, message)`` ilerleme bildirir; ``token.cancelled`` iptali kontrol eder.
    Sinyaller arayüz iş parçacığına kuyruklanarak iletilir.
    """

    def __init__(self, fn: Callable[[Callable[[int, int, str], None], CancelToken], Any]) -> None:
        super().__init__()
        self.fn = fn
        self.signals = TaskSignals()
        self.token = CancelToken()
        self.setAutoDelete(False)

    def run(self) -> None:
        try:
            result = self.fn(self.signals.progress.emit, self.token)
        except Exception as exc:  # noqa: BLE001 - hatayı arayüze taşıyoruz
            # Ham veri içerebileceği için traceback yalnızca hata ayıklama loguna gider.
            self.signals.failed.emit(f"{type(exc).__name__}: {exc}")
            self._last_traceback = traceback.format_exc()
            return
        if self.token.cancelled:
            self.signals.cancelled.emit()
        else:
            self.signals.finished.emit(result)

    def start(self, pool: QThreadPool | None = None) -> "BackgroundTask":
        (pool or QThreadPool.globalInstance()).start(self)
        return self
