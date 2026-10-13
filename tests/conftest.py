"""Ortak pytest ayarları.

Windows'ta Qt (PySide6) testlerden sonra yorumlayıcı kapanırken ara sıra çöküyor (0xC0000005):
bütün testler geçtiği hâlde süreç hata koduyla bitiyor ve gerçek sonuç kayboluyor. Bu yüzden
Windows'ta (veya ``PCB_TEST_HARD_EXIT=1`` ile) özet yazıldıktan sonra süreç pytest'in kendi
çıkış koduyla, Qt'yi temizlemeden sonlandırılır.
"""
import os
import sys

import pytest

_HARD_EXIT = sys.platform == "win32" or os.environ.get("PCB_TEST_HARD_EXIT") == "1"


def pytest_sessionfinish(session, exitstatus):
    session.config._pcb_exitstatus = int(exitstatus)


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config):
    status = getattr(config, "_pcb_exitstatus", None)
    if _HARD_EXIT and status is not None:
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(status)
