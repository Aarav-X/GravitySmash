@echo off
setlocal EnableExtensions DisableDelayedExpansion
rem Double-click from Explorer. Keep this name distinct from the freefall CLI.
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -File "%~dp0scripts\install-windows.ps1" %*
set "result=%errorlevel%"
if not "%result%"=="0" if "%~1"=="" pause
exit /b %result%
