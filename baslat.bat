@echo off
rem PCB Kart Analizi - cift tiklayarak baslatma (Windows).
rem Paket kurulumu (pip install -e .) GEREKMEZ: yalniz eksik kutuphaneler bir kez kurulur,
rem program bu klasordeki kaynaktan (src) calisir. Yeni surumu baska klasore acsaniz da o klasorun kodu calisir.
cd /d "%~dp0"
set "PY=python"
where python >nul 2>nul || set "PY=py"
%PY% --version >nul 2>nul
if errorlevel 1 (
    echo Python bulunamadi. Python 3.11 veya ustunu kurun ^(kurulumda "Add python.exe to PATH" isaretli olsun^).
    pause
    exit /b 1
)
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)"
if errorlevel 1 (
    echo Python 3.11 veya ustu gerekli. Kurulu surum:
    %PY% --version
    pause
    exit /b 1
)
%PY% -c "import PySide6, httpx, networkx, jsonschema, keyring, truststore" 2>nul
if errorlevel 1 (
    echo Gereken kutuphaneler kuruluyor, bu bir kez yapilir...
    %PY% -m pip install -r requirements.txt
    if errorlevel 1 (
        echo.
        echo Kutuphaneler kurulamadi. Yukaridaki hata satirlarini kopyalayip gonderin.
        echo Sirket agi pypi.org'a cikisi engelliyorsa exe surumunu kullanin.
        pause
        exit /b 1
    )
)
set "PYTHONPATH=%~dp0src;%PYTHONPATH%"
%PY% -m pcb_analyzer
if errorlevel 1 pause
