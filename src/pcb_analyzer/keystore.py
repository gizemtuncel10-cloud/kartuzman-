"""API anahtarı saklama (SPEC 2.4).

Sıra: işletim sistemi anahtar deposu (keyring) -> ortam değişkeni -> oturumluk bellek.
Anahtar hiçbir zaman ayar dosyasına veya loga yazılmaz.
"""
from __future__ import annotations

import logging
import os

log = logging.getLogger(__name__)

SERVICE_NAME = "pcb_analyzer"
ENV_PREFIX = "PCB_ANALYZER_API_KEY_"

_session_keys: dict[str, str] = {}
# Anahtar deposu bu oturumda çalışmıyorsa nedeni (kullanıcı bildirimi 2026-11-10: başka bilgisayarda .exe
# açılışta "CredRead 1312: A specified logon session does not exist" ile çöktü; Windows kimlik bilgisi
# yöneticisi o oturumda kullanılamıyordu). Hata keyring'in kendi hata sınıfı olmadığı için yakalanmıyordu.
_unavailable: str | None = None


def keyring_unavailable() -> str | None:
    """Anahtar deposu kullanılamıyorsa Türkçe neden, kullanılabiliyorsa None."""
    return _unavailable


def env_var_name(model_id: str) -> str:
    return ENV_PREFIX + model_id.upper()


def _keyring():
    if _unavailable:
        return None
    try:
        import keyring
    except ImportError:
        return None
    return keyring


def _disable(exc: Exception) -> None:
    """Depo hata verdi: bu oturumda bir daha denenmez, anahtarlar ortam değişkeni / oturum belleğinden okunur."""
    global _unavailable
    _unavailable = f"{exc.__class__.__name__}: {exc}"
    log.warning("İşletim sistemi anahtar deposu kullanılamıyor (%s); anahtar yalnız bu oturumda tutulacak.",
                _unavailable)


def get_api_key(model_id: str) -> tuple[str | None, str]:
    """(anahtar, kaynak) döndürür. Kaynak: 'keyring' | 'env' | 'session' | 'none'."""
    kr = _keyring()
    value = None
    if kr is not None:
        try:
            value = kr.get_password(SERVICE_NAME, model_id)
        except Exception as exc:  # noqa: BLE001 - Windows CredRead hatası keyring hatası değil; açılış çökmesin
            _disable(exc)
        if value:
            return value, "keyring"
    value = os.environ.get(env_var_name(model_id))
    if value:
        return value, "env"
    value = _session_keys.get(model_id)
    if value:
        return value, "session"
    return None, "none"


def set_api_key(model_id: str, value: str) -> str:
    """Anahtarı keyring'e yazmayı dener, olmazsa oturum belleğinde tutar. Kaynağı döndürür."""
    kr = _keyring()
    if kr is not None:
        try:
            kr.set_password(SERVICE_NAME, model_id, value)
            _session_keys.pop(model_id, None)
            return "keyring"
        except Exception as exc:  # noqa: BLE001
            _disable(exc)
    _session_keys[model_id] = value
    return "session"


def delete_api_key(model_id: str) -> None:
    _session_keys.pop(model_id, None)
    kr = _keyring()
    if kr is not None:
        try:
            kr.delete_password(SERVICE_NAME, model_id)
        except Exception as exc:  # noqa: BLE001 - kayıt yoksa da hata verir; depo çalışıyorsa kapatılmaz
            if exc.__class__.__name__ != "PasswordDeleteError":
                _disable(exc)
