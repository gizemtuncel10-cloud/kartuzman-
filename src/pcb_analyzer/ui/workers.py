"""Arka plan işleri: ağ çağrıları ve uzun hesaplar arayüzü dondurmasın diye (SPEC 9)."""
from __future__ import annotations

import threading
import traceback
from collections import deque
from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal, Slot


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


# Çalışan işler bitene kadar burada tutulur; sonuçlar her işin kendi sinyal nesnesi yerine uygulama
# boyunca yaşayan tek bir aktarıcıyla (ana iş parçacığında) iletilir. Böylece ekran işi yeniden başlatıp
# eskisini bıraksa, iş çok hızlı bitse (sorulacak parça kalmadığında tür tamamlama anında döner) ya da
# pencere kapansa bile "Signal source has been deleted" ile program çökmez (kullanıcı bildirimi 2026-11-02).
_RUNNING: set["BackgroundTask"] = set()
# Biten işler bir süre daha tutulur: "done" bildirimi işin run() metodu henüz dönmeden gelir; son başvuru o an
# bırakılırsa nesne (QRunnable + sinyal nesnesi) iş parçacığı hâlâ içindeyken ya da o iş parçacığında silinebilir.
_FINISHED: deque["BackgroundTask"] = deque(maxlen=16)


class _Dispatcher(QObject):
    relay = Signal(object, str, object)

    @Slot(object, str, object)
    def deliver(self, task: "BackgroundTask", name: str, args: tuple) -> None:
        if name == "done":
            _RUNNING.discard(task)
            _FINISHED.append(task)
            return
        try:
            getattr(task.signals, name).emit(*args)
        except RuntimeError:     # ekran ve sinyal nesnesi kapanmış: sonuç atılır
            pass


_dispatcher: _Dispatcher | None = None


def _get_dispatcher() -> _Dispatcher:
    """İlk iş oluşturulurken (ana iş parçacığında) kurulur."""
    global _dispatcher
    if _dispatcher is None:
        _dispatcher = _Dispatcher()
        _dispatcher.relay.connect(_dispatcher.deliver, Qt.QueuedConnection)
    return _dispatcher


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
        self._dispatcher = _get_dispatcher()

    def _emit(self, name: str, *args) -> None:
        try:
            self._dispatcher.relay.emit(self, name, args)
        except RuntimeError:     # uygulama kapanıyor
            pass

    def emit_event(self, payload) -> None:
        """Ayrıntılı ilerleme olayı (üretim aşaması), iş parçacığından güvenle."""
        self._emit("event", payload)

    def run(self) -> None:
        try:
            try:
                result = self.fn(lambda *a: self._emit("progress", *a), self.token)
            except Exception as exc:  # noqa: BLE001 - hatayı arayüze taşıyoruz
                # Ham veri içerebileceği için traceback yalnızca hata ayıklama loguna gider.
                self._last_traceback = traceback.format_exc()
                self._emit("failed", f"{type(exc).__name__}: {exc}")
                return
            if self.token.cancelled:
                self._emit("cancelled")
            else:
                self._emit("finished", result)
        finally:
            self._emit("done")

    def start(self, pool: QThreadPool | None = None) -> "BackgroundTask":
        _RUNNING.add(self)
        (pool or QThreadPool.globalInstance()).start(self)
        return self


def shutdown(wait_ms: int = 3000) -> None:
    """Uygulama kapanırken: süren işler iptal edilir ve kısa süre beklenir (ağ çağrısı sürüyorsa beklemeden
    çıkılır; geç gelen sonuçlar sessizce atılır)."""
    for task in list(_RUNNING):
        task.token.cancel()
    QThreadPool.globalInstance().waitForDone(wait_ms)
