@echo off
rem Run the bundled CLI from any terminal, including paths containing spaces.
"%~dp0..\brain\python\python.exe" -I -B -X utf8 -m freefall.cli %*
exit /b %errorlevel%
