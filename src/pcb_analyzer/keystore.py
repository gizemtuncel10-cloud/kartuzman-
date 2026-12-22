"""API anahtarı saklama (SPEC 2.4).

Sıra: işletim sistemi anahtar deposu (keyring) -> Windows DPAPI ile şifreli dosya -> ortam değişkeni ->
oturumluk bellek. Anahtar hiçbir zaman düz metin olarak ayar dosyasına veya loga yazılmaz.

Şifreli dosya (kullanıcı isteği, 2026-12-22: "API anahtarı bir kere girildikten sonra kaydetsin"): anahtar deposu
kullanılamayan bilgisayarda (CredRead 1312) anahtar her açılışta yeniden isteniyordu. Depo yoksa anahtar Windows
DPAPI (CryptProtectData, kullanıcı kapsamı) ile şifrelenip ayar klasöründe `api_keys.dat` dosyasına yazılır; dosyayı
yalnız aynı Windows kullanıcısı aynı bilgisayarda çözebilir. Windows dışında bu yol kullanılmaz.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import sys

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
    log.warning("İşletim sistemi anahtar deposu kullanılamıyor (%s); anahtar şifreli dosyada ya da yalnız bu oturumda tutulacak.",
                _unavailable)


KEY_FILE_NAME = "api_keys.dat"
_ENTROPY = b"pcb_analyzer api key"


def _dpapi(data: bytes, encrypt: bool) -> bytes | None:
    """Windows DPAPI ile şifreler/çözer; Windows dışında ya da hata olursa None."""
    if not sys.platform.startswith("win"):
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class BLOB(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        def blob(b: bytes) -> BLOB:
            buf = ctypes.create_string_buffer(b, len(b))
            return BLOB(len(b), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))

        crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
        src, ent, out = blob(data), blob(_ENTROPY), BLOB()
        fn = crypt32.CryptProtectData if encrypt else crypt32.CryptUnprotectData
        ok = fn(ctypes.byref(src), None, ctypes.byref(ent), None, None, 0x1, ctypes.byref(out))  # UI_FORBIDDEN
        if not ok:
            return None
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            kernel32.LocalFree(out.pbData)
    except Exception as exc:  # noqa: BLE001 - şifreli dosya yalnız yedek yol; hata açılışı düşürmesin
        log.warning("DPAPI kullanılamadı: %s", exc)
        return None


def _protect(data: bytes) -> bytes | None:
    return _dpapi(data, True)


def _unprotect(data: bytes) -> bytes | None:
    return _dpapi(data, False)


def _key_file():
    from .config import config_dir
    return config_dir() / KEY_FILE_NAME


def _read_file() -> dict[str, str]:
    try:
        data = json.loads(_key_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_file(data: dict[str, str]) -> bool:
    path = _key_file()
    try:
        if not data:
            path.unlink(missing_ok=True)
            return True
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError as exc:
        log.warning("Şifreli anahtar dosyası yazılamadı: %s", exc)
        return False


def _file_get(model_id: str) -> str | None:
    enc = _read_file().get(model_id)
    if not enc:
        return None
    try:
        raw = _unprotect(base64.b64decode(enc))
    except ValueError:
        return None
    return raw.decode("utf-8") if raw else None


def _file_set(model_id: str, value: str) -> bool:
    enc = _protect(value.encode("utf-8"))
    if not enc:
        return False
    data = _read_file()
    data[model_id] = base64.b64encode(enc).decode("ascii")
    return _write_file(data)


def _file_delete(model_id: str) -> None:
    data = _read_file()
    if model_id in data:
        data.pop(model_id)
        _write_file(data)


def get_api_key(model_id: str) -> tuple[str | None, str]:
    """(anahtar, kaynak) döndürür. Kaynak: 'keyring' | 'file' | 'env' | 'session' | 'none'."""
    kr = _keyring()
    value = None
    if kr is not None:
        try:
            value = kr.get_password(SERVICE_NAME, model_id)
        except Exception as exc:  # noqa: BLE001 - Windows CredRead hatası keyring hatası değil; açılış çökmesin
            _disable(exc)
        if value:
            return value, "keyring"
    value = _file_get(model_id)
    if value:
        return value, "file"
    value = os.environ.get(env_var_name(model_id))
    if value:
        return value, "env"
    value = _session_keys.get(model_id)
    if value:
        return value, "session"
    return None, "none"


def set_api_key(model_id: str, value: str) -> str:
    """Anahtarı keyring'e, olmazsa DPAPI ile şifreli dosyaya yazar, o da olmazsa oturum belleğinde tutar.
    Kaynağı döndürür."""
    kr = _keyring()
    if kr is not None:
        try:
            kr.set_password(SERVICE_NAME, model_id, value)
            _session_keys.pop(model_id, None)
            _file_delete(model_id)
            return "keyring"
        except Exception as exc:  # noqa: BLE001
            _disable(exc)
    if _file_set(model_id, value):
        _session_keys.pop(model_id, None)
        return "file"
    _session_keys[model_id] = value
    return "session"


def delete_api_key(model_id: str) -> None:
    _session_keys.pop(model_id, None)
    _file_delete(model_id)
    kr = _keyring()
    if kr is not None:
        try:
            kr.delete_password(SERVICE_NAME, model_id)
        except Exception as exc:  # noqa: BLE001 - kayıt yoksa da hata verir; depo çalışıyorsa kapatılmaz
            if exc.__class__.__name__ != "PasswordDeleteError":
                _disable(exc)
