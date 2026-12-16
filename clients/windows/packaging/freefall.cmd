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
set "PY=%HERE%brain\python\python.exe"

echo Windows preview: Freefall plans each task and shows what it would do.
echo It does not click or type yet.
echo.

rem Is a brain answering? --fake: fake backends, so the check installs no
rem input hooks and captures nothing from the screen; without --text it only
rem connects, and exits 0 when the brain answers.
"%CLIENT%" --fake >nul 2>&1
if not errorlevel 1 goto ready

rem First launch: no key in the environment and none saved. Ask for one and
rem save it with Windows DPAPI (freefall.winkeys), or run the offline demo.
rem The key never passes through this script or a command line.
set "BRAIN_ARGS="
"%PY%" -I -B -m freefall.winkeys status >nul 2>&1
if not errorlevel 1 goto startbrain
"%PY%" -I -B -m freefall.winkeys setup
if errorlevel 4 goto nokey
if errorlevel 3 goto demo
if errorlevel 1 goto nokey
goto startbrain
:demo
echo The offline demo plans with a scripted model; nothing leaves this PC.
set "BRAIN_ARGS=--provider fake:demo"
:startbrain
echo.
echo Starting the Freefall brain in its own window...
start "Freefall brain" /min "%HERE%freefall-brain.cmd" %BRAIN_ARGS%
for /l %%i in (1,1,60) do (
  timeout /t 1 /nobreak >nul
  "%CLIENT%" --fake >nul 2>&1 && goto ready
)
echo The brain did not answer within a minute. Open the "Freefall brain"
echo window on the taskbar to see why.
pause
exit /b 1

:nokey
echo No key saved. Open Freefall from the Start menu again to set one up.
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
"!CLIENT!" --text "!TASK!"
endlocal
echo.
goto ask
