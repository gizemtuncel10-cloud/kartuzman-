"""Ortak pytest ayarları.

Windows'ta Qt (PySide6) testlerden sonra süreç kapanırken ara sıra çöküyor (0xC0000005): bütün
testler geçtiği hâlde süreç hata koduyla bitiyor. Bu yüzden Windows'ta (veya
``PCB_TEST_HARD_EXIT=1`` ile) özet ve raporlar yazılır yazılmaz süreç pytest'in kendi çıkış
koduyla, Qt'yi temizlemeden sonlandırılır. CI ayrıca sonucu JUnit raporundan okur.
"""
import os
import sys

import pytest

_HARD_EXIT = sys.platform == "win32" or os.environ.get("PCB_TEST_HARD_EXIT") == "1"


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_sessionfinish(session, exitstatus):
    yield   # diğer eklentiler (özet, JUnit raporu, fixture kapanışları) önce çalışır
    if _HARD_EXIT:
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(int(session.exitstatus))
