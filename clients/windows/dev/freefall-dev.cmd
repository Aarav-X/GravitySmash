@echo off
rem Dev launcher: start the brain from this checkout unless one answers, pick
rem a mode once, then run each task with the client built from this checkout.
rem Client: %FREEFALL_CLIENT%, else <target>\release\freefall-windows.exe
rem (target: %CARGO_TARGET_DIR% or clients\target).
setlocal EnableExtensions DisableDelayedExpansion
title Freefall (dev)
for %%i in ("%~dp0..\..\..") do set "REPO=%%~fi"
set "CLIENT=%FREEFALL_CLIENT%"
if not defined CLIENT if defined CARGO_TARGET_DIR set "CLIENT=%CARGO_TARGET_DIR%\release\freefall-windows.exe"
if not defined CLIENT set "CLIENT=%REPO%\clients\target\release\freefall-windows.exe"
if not exist "%CLIENT%" (
  echo No client at "%CLIENT%". Build it:
  echo   cargo build --release --manifest-path clients\Cargo.toml -p freefall-windows
  pause
  exit /b 1
)
if not defined FREEFALL_SECONDS set "FREEFALL_SECONDS=600"

"%CLIENT%" --fake >nul 2>&1
if not errorlevel 1 goto ready
echo Starting the Freefall brain in its own window...
start "Freefall brain" /min "%~dp0freefall-dev-brain.cmd"
for /l %%i in (1,1,60) do (
  timeout /t 1 /nobreak >nul
  "%CLIENT%" --fake >nul 2>&1 && goto ready
)
echo The brain did not answer within a minute. See %REPO%\logs\brain.log.
pause
exit /b 1

:ready
echo Freefall is ready. Brain log: %REPO%\logs\brain.log
echo.
echo Modes: dry-run plans and posts nothing. drive clicks and types for real,
echo and asks you to type yes before every task.
set "MODE="
set /p "MODE=Mode [dry-run/drive] (Enter for dry-run): "
if not defined MODE set "MODE=dry-run"
if /i not "%MODE%"=="dry-run" if /i not "%MODE%"=="drive" (
  echo Unknown mode "%MODE%", using dry-run.
  set "MODE=dry-run"
)
echo Mode: %MODE%. Esc twice stops a task. Hands off the mouse and keyboard while it runs.
echo.

:ask
set "TASK="
set /p "TASK=What should Freefall do? "
if not defined TASK goto ask
rem Delayed expansion keeps & | < > ^ in the task as text; quotes are dropped
rem so the task stays one argument.
setlocal EnableDelayedExpansion
set "TASK=!TASK:"=!"
"!CLIENT!" --mode !MODE! --seconds !FREEFALL_SECONDS! --text "!TASK!"
endlocal
echo.
goto ask
