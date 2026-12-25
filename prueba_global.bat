@echo off
setlocal
title Prueba global de JARVIS
chcp 65001 >nul
cd /d "%~dp0"

rem Doble clic. Busca el Python del proyecto y lanza scripts\prueba_global.py,
rem que explica en pantalla que hacer en cada paso.
set "PYCMD="
if exist "venv\Scripts\python.exe" set "PYCMD=venv\Scripts\python.exe"
if not defined PYCMD if exist ".venv\Scripts\python.exe" set "PYCMD=.venv\Scripts\python.exe"
if defined PYCMD goto python_ok

python -c "import sys; sys.exit(0 if sys.version_info >= (3,14) else 1)" >nul 2>nul
if not errorlevel 1 set "PYCMD=python"
if defined PYCMD goto python_ok

py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3,14) else 1)" >nul 2>nul
if not errorlevel 1 set "PYCMD=py -3"

:python_ok
if not defined PYCMD (
    echo No encuentro Python 3.14 o superior.
    echo Descargalo de https://www.python.org/downloads/ marcando "Add python.exe to PATH"
    echo y vuelve a abrir este fichero.
    pause
    exit /b 1
)

%PYCMD% scripts\prueba_global.py %*
echo.
pause
