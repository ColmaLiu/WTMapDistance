@echo off
setlocal
call "%~dp0record.cmd" --check %*
if errorlevel 1 exit /b 1
echo Open the new recordings\check-* folder to inspect game-2.png and roi-2.png.
pause
