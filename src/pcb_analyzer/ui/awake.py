"""Uzun işler sürerken Windows'un kendiliğinden uykuya geçmesini engeller (kullanıcı bildirimi, 2026-12-31:
60 saniyelik bekleme gece 4,5 saate uzadı). Ekran kapanabilir; kapağı kapatmak ya da elle uyutmak engellenmez."""
from __future__ import annotations

import sys
from contextlib import contextmanager

_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001


def _set_state(flags: int) -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes
        fn = ctypes.windll.kernel32.SetThreadExecutionState
        fn.argtypes, fn.restype = [ctypes.c_uint], ctypes.c_uint
        fn(flags)
    except Exception:  # noqa: BLE001 - uyku engellenemezse iş yine sürer
        pass


@contextmanager
def keep_awake():
    """İstek iş parçacığına bağlıdır: işin çalıştığı iş parçacığında kullanılır, iş bitince kalkar."""
    _set_state(_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED)
    try:
        yield
    finally:
        _set_state(_ES_CONTINUOUS)
