"""Üretim kimliği — JSON'u HANGİ kodun ürettiğini damgalar.

``__version__`` elle artırılır ve pratikte hep "1.0.0" kaldı: her yeni exe
farklı analiz kuralları taşısa da ürettiği JSON aynı sürümü söylüyordu.
Doğrulayıcı bu yüzden bayat bir JSON'u tanıyamıyor, sürüm farkından doğan
round-trip / yeniden hesap farklarını kartın HATASI sayıyordu.

Kimlik iki kaynaktan gelir:
* ``pcbai/_build.py`` (exe derlenirken yazılır: git commit + tarih),
* yoksa JSON üreten kaynak dosyaların özeti (geliştirme ortamı).
Doğrulama/arayüz kodu özete girmez: onlar değişince JSON bayatlamaz.
"""
from __future__ import annotations

import hashlib
import os

_ATLA_DIZIN = {"verify", "__pycache__"}
_ATLA_DOSYA = {"gui.py", "kontrol_gui.py", "cli.py", "server.py", "web.py",
               "_build.py", "surum.py", "kontrol.py"}

_onbellek: str | None = None


def _kaynak_ozeti() -> str:
    kok = os.path.dirname(os.path.abspath(__file__))
    h = hashlib.sha256()
    bulundu = False
    for dizin, alt, dosyalar in os.walk(kok):
        alt[:] = sorted(d for d in alt if d not in _ATLA_DIZIN)
        for ad in sorted(dosyalar):
            if not ad.endswith(".py") or ad in _ATLA_DOSYA:
                continue
            yol = os.path.join(dizin, ad)
            try:
                with open(yol, "rb") as fh:
                    veri = fh.read()
            except OSError:
                continue
            h.update(os.path.relpath(yol, kok).replace(os.sep, "/").encode())
            h.update(veri)
            bulundu = True
    return h.hexdigest()[:12] if bulundu else ""


def uretim_kimligi() -> str:
    """'1.0.0+3f2a9c1d7e4b' biçiminde kimlik (bulunamazsa yalnız sürüm)."""
    global _onbellek
    if _onbellek is None:
        from . import __version__
        build = ""
        try:
            from ._build import BUILD  # type: ignore[import-not-found]
            build = str(BUILD or "")
        except ImportError:
            build = _kaynak_ozeti()
        _onbellek = f"{__version__}+{build}" if build else __version__
    return _onbellek
