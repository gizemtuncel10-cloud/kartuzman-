"""Çıktı klasörü yazma denemesi (kullanıcı bildirimi, 2026-11-27)."""
from pathlib import Path

from pcb_analyzer.outdir import PROTECTION_HINT, check_writable, explain_write_error


def test_writable_folder_is_created_and_left_clean(tmp_path):
    target = tmp_path / "yeni" / "cikti"
    assert check_writable(target) is None
    assert target.is_dir() and list(target.iterdir()) == []


def test_unwritable_folder_reports_path(tmp_path):
    blocker = tmp_path / "dosya"
    blocker.write_text("x", encoding="utf-8")
    msg = check_writable(blocker / "alt")
    assert msg and str(blocker / "alt") in msg and "Başka bir çıktı klasörü" in msg


def test_permission_denied_mentions_windows_protection(tmp_path, monkeypatch):
    def denied(self, *a, **k):
        raise PermissionError(13, "Permission denied", str(self))
    monkeypatch.setattr(Path, "write_text", denied)
    msg = check_writable(tmp_path)
    assert msg and "Denetimli klasör erişimi" in msg


def test_explain_write_error():
    assert PROTECTION_HINT in explain_write_error("[Errno 13] Permission denied: 'C:/Users/a/Desktop/x.json'")
    assert explain_write_error("başka hata") == "başka hata"
