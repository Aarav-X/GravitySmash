@echo off
rem The brain for the dev launcher, from this checkout's .venv, on loopback.
rem Config: %FREEFALL_CONFIG%, else config.toml next to this file.
rem Output: logs\brain.log; one JSONL record per session in runs\.
setlocal EnableExtensions
title Freefall brain
for %%i in ("%~dp0..\..\..") do set "REPO=%%~fi"
set "CONFIG=%FREEFALL_CONFIG%"
if not defined CONFIG set "CONFIG=%~dp0config.toml"
if not exist "%CONFIG%" (
  echo No brain config at "%CONFIG%".
  echo Copy "%~dp0config.example.toml" to "%~dp0config.toml" and edit it.
  pause
  exit /b 1
)
if not exist "%REPO%\.venv\Scripts\freefall.exe" (
  echo No brain in "%REPO%\.venv". Run: py -3.12 -m venv .venv ^&^& .venv\Scripts\pip install -e .
  pause
  exit /b 1
)
if not exist "%REPO%\logs" mkdir "%REPO%\logs"
cd /d "%REPO%"
set PYTHONUNBUFFERED=1
echo Brain log: %REPO%\logs\brain.log
"%REPO%\.venv\Scripts\freefall.exe" serve --host 127.0.0.1 --port 8765 --config "%CONFIG%" --runs-dir "%REPO%\runs" >> "%REPO%\logs\brain.log" 2>&1
