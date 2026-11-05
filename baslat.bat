@echo off
rem PCB Kart Analizi - cift tiklayarak baslatma (Windows).
rem Gereken kutuphaneler eksikse bir kez kurar, sonra programi bu klasordeki kaynaktan calistirir.
rem Yeni surum ZIP'i baska bir klasore acsaniz da o klasordeki kod kullanilir.
cd /d "%~dp0"
python -c "import PySide6, httpx, networkx, jsonschema, keyring, truststore" 2>nul
if errorlevel 1 (
    echo Gereken kutuphaneler kuruluyor, bu bir kez yapilir...
    python -m pip install -e .
    if errorlevel 1 (
        echo Kurulum basarisiz. Python 3.11+ kurulu ve PATH'te mi?
        pause
        exit /b 1
    )
)
set "PYTHONPATH=%~dp0src;%PYTHONPATH%"
python -m pcb_analyzer
if errorlevel 1 pause
