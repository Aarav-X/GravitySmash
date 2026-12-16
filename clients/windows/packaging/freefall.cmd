@echo off
rem Freefall (the Start menu entry): start the bundled brain in its own window
rem unless one already answers, then ask for tasks and run each one with the
rem Windows client in its default mode, dry-run: nothing is clicked or typed.
rem No program of its own: cmd.exe runs this, and the brain runs through
rem freefall-brain.cmd (python.exe -I -B).
setlocal EnableExtensions DisableDelayedExpansion
title Freefall
set "HERE=%~dp0"
set "CLIENT=%HERE%bin\freefall-windows.exe"

echo Freefall for Windows
echo Modes: [1] dry-run (default)  [2] background (--private APP)  [3] drive (mouse/keyboard)  [4] guide
set "MODE_FLAGS="
set /p "MODE_CHOICE=Pick mode [1-4, Enter for 1]: "
if "%MODE_CHOICE%"=="2" (
  set /p "TARGET_APP=Target app executable name (e.g. notepad): "
  set "MODE_FLAGS=--mode background --private %TARGET_APP%"
) else if "%MODE_CHOICE%"=="3" (
  echo Drive mode controls your mouse and keyboard. Esc twice stops everything.
  set /p "DRIVE_OK=Type YES to allow Drive mode: "
  if /I "%DRIVE_OK%"=="YES" (
    set "MODE_FLAGS=--mode drive --allow-drive"
  ) else (
    echo Drive consent not given. Staying in dry-run mode.
  )
) else if "%MODE_CHOICE%"=="4" (
  set "MODE_FLAGS=--mode guide"
)
echo.

rem Is a brain answering? --fake: fake backends, so the check installs no
rem input hooks and captures nothing from the screen; without --text it only
rem connects, and exits 0 when the brain answers.
"%CLIENT%" --fake >nul 2>&1
if not errorlevel 1 goto ready
echo Starting the Freefall brain in its own window...
start "Freefall brain" /min "%HERE%freefall-brain.cmd"
for /l %%i in (1,1,60) do (
  timeout /t 1 /nobreak >nul
  "%CLIENT%" --fake >nul 2>&1 && goto ready
)
echo The brain did not answer within a minute. Open the "Freefall brain"
echo window on the taskbar to see why.
pause
exit /b 1

:ready
echo Freefall is ready. Esc twice stops a task.
echo The brain keeps running in its own window; close that window to stop it.
echo.

:ask
set "TASK="
set /p "TASK=What should Freefall do? "
if not defined TASK goto ask
rem Delayed expansion keeps & | < > ^ in the task as text; quotes are dropped
rem so the task stays one argument.
setlocal EnableDelayedExpansion
set "TASK=!TASK:"=!"
"!CLIENT!" %MODE_FLAGS% --text "!TASK!"
endlocal
echo.
goto ask
