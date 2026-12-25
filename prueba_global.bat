@echo off
setlocal
title Prueba global de JARVIS
chcp 65001 >nul
cd /d "%~dp0"

rem Doble clic y nada mas: scripts\prueba_global.py lo hace todo solo y sube el
rem resultado a GitHub. Aqui solo se busca el Python del proyecto.
set PYCMD=
call :buscar
if not defined PYCMD (
    echo Falta Python 3.14: lo instalo.
    winget install -e --id Python.Python.3.14 --source winget --silent --accept-package-agreements --accept-source-agreements
    call :buscar
)
if not defined PYCMD (
    echo No he podido instalar Python 3.14. Descargalo de https://www.python.org/downloads/
    timeout /t 60 /nobreak >nul
    exit /b 1
)

rem En una sola linea: la prueba puede bajar una version nueva de este fichero, y Windows
rem lo va leyendo del disco segun lo ejecuta.
%PYCMD% scripts\prueba_global.py %* & timeout /t 60 /nobreak >nul & exit /b

:buscar
if exist "venv\Scripts\python.exe" set PYCMD="venv\Scripts\python.exe"
if not defined PYCMD if exist ".venv\Scripts\python.exe" set PYCMD=".venv\Scripts\python.exe"
if defined PYCMD exit /b
python -c "import sys; sys.exit(0 if sys.version_info >= (3,14) else 1)" >nul 2>nul
if not errorlevel 1 set PYCMD=python
if defined PYCMD exit /b
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3,14) else 1)" >nul 2>nul
if not errorlevel 1 set PYCMD=py -3
if defined PYCMD exit /b
rem Recien instalado, esta ventana no lo ve todavia en el PATH.
if exist "%LOCALAPPDATA%\Programs\Python\Python314\python.exe" set PYCMD="%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
exit /b
