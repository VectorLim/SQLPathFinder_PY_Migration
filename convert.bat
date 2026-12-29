@echo off
setlocal
set "PYTHONPATH=%~dp0src"
set "PYTHON=python"
if exist "%~dp0.venv\Scripts\python.exe" set "PYTHON=%~dp0.venv\Scripts\python.exe"
"%PYTHON%" -m vg2c %*
set "rc=%errorlevel%"
if not "%rc%"=="0" pause
exit /b %rc%
