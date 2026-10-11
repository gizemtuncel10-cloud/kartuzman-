"""API anahtarı saklama (SPEC 2.4).

Sıra: işletim sistemi anahtar deposu (keyring) -> ortam değişkeni -> oturumluk bellek.
Anahtar hiçbir zaman ayar dosyasına veya loga yazılmaz.
"""
from __future__ import annotations

import os

SERVICE_NAME = "pcb_analyzer"
ENV_PREFIX = "PCB_ANALYZER_API_KEY_"

_session_keys: dict[str, str] = {}


def env_var_name(model_id: str) -> str:
    return ENV_PREFIX + model_id.upper()


def _keyring():
    try:
        import keyring
        from keyring.errors import KeyringError
    except ImportError:
        return None, Exception
    return keyring, KeyringError


def get_api_key(model_id: str) -> tuple[str | None, str]:
    """(anahtar, kaynak) döndürür. Kaynak: 'keyring' | 'env' | 'session' | 'none'."""
    kr, kr_error = _keyring()
    if kr is not None:
        try:
            value = kr.get_password(SERVICE_NAME, model_id)
        except kr_error:
            value = None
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
    kr, kr_error = _keyring()
    if kr is not None:
        try:
            kr.set_password(SERVICE_NAME, model_id, value)
            _session_keys.pop(model_id, None)
            return "keyring"
        except kr_error:
            pass
    _session_keys[model_id] = value
    return "session"


def delete_api_key(model_id: str) -> None:
    _session_keys.pop(model_id, None)
    kr, kr_error = _keyring()
    if kr is not None:
        try:
            kr.delete_password(SERVICE_NAME, model_id)
        except kr_error:
            pass
