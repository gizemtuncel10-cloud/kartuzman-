@echo off
rem PCB Kart Analizi - cift tiklayarak baslatma (Windows).
rem Bu klasorde .venv veya venv sanal ortami varsa onun Python'u kullanilir (kutuphaneler oradadir).
rem Yoksa bilgisayardaki Python kullanilir; eksik kutuphaneler bir kez kurulur.
rem Paket kurulumu (pip install -e .) GEREKMEZ: program bu klasordeki kaynaktan (src) calisir.
cd /d "%~dp0"
set "PY="
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if not defined PY if exist "venv\Scripts\python.exe" set "PY=venv\Scripts\python.exe"
if not defined PY (
    set "PY=python"
    where python >nul 2>nul || set "PY=py"
)
echo Kullanilan Python: %PY%
"%PY%" --version >nul 2>nul
if errorlevel 1 (
    echo Python bulunamadi. Python 3.11 veya ustunu kurun ^(kurulumda "Add python.exe to PATH" isaretli olsun^).
    pause
    exit /b 1
)
"%PY%" -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)"
if errorlevel 1 (
    echo Python 3.11 veya ustu gerekli. Kurulu surum:
    "%PY%" --version
    pause
    exit /b 1
)
"%PY%" -c "import PySide6, httpx, networkx, jsonschema, keyring, truststore" 2>nul
if errorlevel 1 (
    echo Gereken kutuphaneler kuruluyor, bu bir kez yapilir...
    "%PY%" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo.
        echo Kutuphaneler kurulamadi. Yukaridaki hata satirlarini kopyalayip gonderin.
        echo Sirket agi pypi.org'a cikisi engelliyorsa exe surumunu kullanin.
        pause
        exit /b 1
    )
)
set "PYTHONPATH=%~dp0src;%PYTHONPATH%"
"%PY%" -m pcb_analyzer
if errorlevel 1 pause
