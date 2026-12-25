@echo off
rem Lanza las pruebas pendientes en Windows (scripts\cerrar_unidad_windows.ps1)
rem y sube la salida a GitHub. Ejecutar con doble clic o desde la raiz.
cd /d "%~dp0"
rem Se actualiza antes de abrir PowerShell: si no, correria el script de antes. Y todo
rem entre parentesis, que cmd lee de una vez: este mismo fichero puede cambiar al actualizar.
(
    git pull
    if errorlevel 1 (
        echo git pull ha fallado: revisalo antes de seguir. Nunca push forzado.
        pause
        exit /b 1
    )
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\cerrar_unidad_windows.ps1"
    exit /b
)
