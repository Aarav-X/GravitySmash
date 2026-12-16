@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "PY=.venv\Scripts\python.exe"
if exist "%PY%" goto check
py -3.12 -m venv .venv || python -m venv .venv || goto failed
:check
"%PY%" -c "import sys, tkinter; sys.exit(sys.version_info < (3,11))" || goto failed
if exist ".venv\freefall-voice-ready" goto launch
echo Installing Freefall dependencies for this folder...
"%PY%" -m pip install --disable-pip-version-check -e ".[voice]" || goto failed
echo ready>".venv\freefall-voice-ready"
:launch
"%PY%" clients\windows\desktop.py
if errorlevel 1 goto failed
exit /b 0
:failed
echo Freefall could not start. Check the error above.
echo Install 64-bit Python 3.12 with Tcl/Tk and pip from python.org.
pause
exit /b 1
