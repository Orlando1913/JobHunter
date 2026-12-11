@echo off
setlocal
cd /d "%~dp0"

if exist "venv\Scripts\python.exe" goto use_venv
if exist ".venv\Scripts\python.exe" goto use_dotvenv

echo No se encontro el entorno virtual. Crea venv e instala requirements.txt primero.
exit /b 1

:use_venv
"%~dp0venv\Scripts\python.exe" "%~dp0scripts\run_services.py"
exit /b %ERRORLEVEL%

:use_dotvenv
"%~dp0.venv\Scripts\python.exe" "%~dp0scripts\run_services.py"
exit /b %ERRORLEVEL%
