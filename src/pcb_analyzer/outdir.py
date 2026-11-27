"""Çıktı klasörüne yazılabiliyor mu? (kullanıcı bildirimi, 2026-11-27: Masaüstü seçilince hiçbir dosya oluşmadı)

Windows'ta "Denetimli klasör erişimi" (fidye yazılımı koruması) tanımadığı programların Masaüstü / Belgeler
klasörlerine yazmasını engeller. Analiz başlamadan önce klasöre gerçekten bir deneme dosyası yazılır; yazılamazsa
analiz başlamaz ve kullanıcıya nedeni Türkçe olarak gösterilir.
"""
from __future__ import annotations

import errno
import os
from pathlib import Path

PROTECTION_HINT = ("Windows Güvenliği'ndeki 'Denetimli klasör erişimi' (fidye yazılımı koruması) programın Masaüstü "
                   "ve Belgeler klasörlerine yazmasını engelliyor olabilir. Windows Güvenliği → Virüs ve tehdit "
                   "koruması → Fidye yazılımı koruması → 'Denetimli klasör erişimi aracılığıyla bir uygulamaya izin "
                   "ver' bölümünden programı ekleyin ya da başka bir çıktı klasörü seçin.")


def _is_denied(exc: BaseException) -> bool:
    return (isinstance(exc, PermissionError) or getattr(exc, "winerror", None) == 5
            or getattr(exc, "errno", None) in (errno.EACCES, errno.EPERM))


def check_writable(path: str | Path) -> str | None:
    """Klasör yoksa oluşturur, içine bir deneme dosyası yazıp siler. Sorun yoksa ``None``, varsa Türkçe açıklama."""
    folder = Path(path)
    probe = folder / f".kartai_yazma_denemesi_{os.getpid()}.tmp"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe.write_text("ok", encoding="utf-8")
        if not probe.exists():
            raise OSError(f"deneme dosyası yazıldı ama klasörde görünmüyor: {probe.name}")
    except OSError as exc:
        hint = PROTECTION_HINT if _is_denied(exc) else "Başka bir çıktı klasörü seçin."
        return f"Çıktı klasörüne yazılamıyor: {folder} ({exc}). {hint}"
    finally:
        try:
            probe.unlink(missing_ok=True)
        except OSError:
            pass
    return None


def explain_write_error(message: str) -> str:
    """Çalıştırma sırasında yazma hatası çıkarsa hata metnine çözüm önerisi eklenir."""
    low = message.lower()
    if "permission denied" in low or "winerror 5" in low or "erişim engellendi" in low or "access is denied" in low:
        return f"{message} — {PROTECTION_HINT}"
    return message
