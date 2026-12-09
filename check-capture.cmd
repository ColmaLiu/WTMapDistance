@echo off
setlocal
call "%~dp0record.cmd" --check %*
if errorlevel 1 exit /b 1
echo Inspect the two game images in the check folder printed above.
pause
