"""Arka plan işleri: iş sürerken sinyal nesnesi silinse de (ekran işi yeniden başlattı, pencere
kapandı) program çökmez. Kullanıcı bildirimi 2026-11-02: ui/workers.py run, satır 56
``finished.emit`` -> "RuntimeError: Signal source has been deleted"."""
import gc
import os
import sys
import threading
import time

import pytest


@pytest.fixture
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _wait(app):
    from PySide6.QtCore import QThreadPool
    QThreadPool.globalInstance().waitForDone(5000)
    for _ in range(20):
        app.processEvents()


def test_deleted_signal_source_does_not_crash(app, monkeypatch):
    import shiboken6
    from pcb_analyzer.ui.workers import _RUNNING, BackgroundTask
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda *a: errors.append(a))
    monkeypatch.setattr(threading, "excepthook", lambda a: errors.append(a))
    started = threading.Event()

    def work(_r, _t):
        started.set()
        time.sleep(0.2)
        return "sonuç"
    task = BackgroundTask(work).start()
    started.wait(2)
    shiboken6.delete(task.signals)                 # iş sürerken sinyal nesnesi Qt tarafında silindi
    _wait(app)
    assert errors == []
    assert task not in _RUNNING or not shiboken6.isValid(task.signals)


def test_superseded_task_is_kept_until_it_finishes(app, monkeypatch):
    from pcb_analyzer.ui.workers import _RUNNING, BackgroundTask
    errors, results = [], []
    monkeypatch.setattr(sys, "excepthook", lambda *a: errors.append(a))

    class Page:                                    # ekran gibi: yalnız son işi tutar
        task = None

        def start(self, value):
            task = BackgroundTask(lambda _r, _t: (time.sleep(0.2), value)[1])
            task.signals.finished.connect(results.append)
            self.task = task.start()

    page = Page()
    page.start("eski")
    page.start("yeni")                             # eski işin kaydı bırakıldı
    gc.collect()
    assert len(_RUNNING) >= 2                      # bitene kadar tutulur
    _wait(app)
    assert errors == [] and sorted(results) == ["eski", "yeni"]
    assert not _RUNNING                            # bitince bırakılır


def test_shutdown_cancels_running_tasks(app):
    from pcb_analyzer.ui.workers import BackgroundTask, shutdown
    seen = []

    def work(_r, token):
        for _ in range(100):
            if token.cancelled:
                seen.append("iptal")
                return None
            time.sleep(0.02)
    BackgroundTask(work).start()
    time.sleep(0.05)
    shutdown(wait_ms=3000)
    assert seen == ["iptal"]
    _wait(app)
