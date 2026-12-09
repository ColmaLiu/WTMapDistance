@echo off
setlocal
cd /d "%~dp0"
set "RECORDER=%~dp0WTMapRecorder.exe"
if not exist "%RECORDER%" set "RECORDER=%~dp0dist\WTMapRecorder.exe"
if not exist "%RECORDER%" (
    echo Extract the full recorder ZIP, or build scripts\build.ps1 first.
    pause
    exit /b 1
)
"%RECORDER%" %*
if errorlevel 1 (
    echo Recording stopped with an error. See the message above.
    pause
    exit /b 1
)
