"""Fare tekerleği açılır kutuları ve sayı kutularını değiştirmesin (kullanıcı isteği, 2026-11-29).

Qt'de imleç bir açılır kutunun (ray türü, malzeme türü…) ya da sayı kutusunun üzerindeyken tekerlek
çevrilince değer değişir; sayfa ya da tablo kaydırılırken seçimler yanlışlıkla değişiyordu. Uygulama
genelinde bu kutulara gelen tekerlek olayı kutuya verilmez, kutunun içinde bulunduğu sayfaya / tabloya
iletilir (kaydırma çalışmaya devam eder). Değer yalnız tıklayıp seçerek, yazarak ya da oklarla değişir.
Açık bir açılır listenin kendi kaydırması etkilenmez.
"""
from __future__ import annotations

from PySide6.QtCore import QCoreApplication, QEvent, QObject
from PySide6.QtWidgets import QAbstractSpinBox, QComboBox, QWidget


def _guarded(obj) -> QWidget | None:
    """Olay bir kutuya (ya da kutunun içindeki yazı alanına) geldiyse o kutu."""
    w = obj if isinstance(obj, QWidget) else None
    for _ in range(2):
        if w is None:
            return None
        if isinstance(w, (QComboBox, QAbstractSpinBox)):
            return w
        w = w.parentWidget()
    return None


class WheelGuard(QObject):
    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt adı
        if event.type() != QEvent.Wheel:
            return False
        box = _guarded(obj)
        if box is None:
            return False
        parent = box.parentWidget()
        while parent is not None and _guarded(parent) is not None:
            parent = parent.parentWidget()
        if parent is not None:
            QCoreApplication.sendEvent(parent, event)
        return True


_GUARD: WheelGuard | None = None


def install(app) -> WheelGuard:
    """Uygulamaya bir kez kurulur (tekrar çağrılması zararsızdır)."""
    global _GUARD
    if _GUARD is None:
        _GUARD = WheelGuard()
        app.installEventFilter(_GUARD)
    return _GUARD
