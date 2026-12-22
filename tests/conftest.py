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


@pytest.fixture(autouse=True)
def _no_real_dpapi(monkeypatch):
    """Testler gerçek Windows DPAPI ile kullanıcının ayar klasörüne şifreli anahtar dosyası yazmasın
    (2026-12-22); şifreli dosya yolu kendi testinde sahte şifrelemeyle denenir."""
    from pcb_analyzer import keystore
    monkeypatch.setattr(keystore, "_protect", lambda data: None)
    monkeypatch.setattr(keystore, "_unprotect", lambda data: None)
