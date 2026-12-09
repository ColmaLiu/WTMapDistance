@echo off
setlocal
cd /d "%~dp0"
set "RECORDER=%~dp0WTMapRecorderNative.exe"
if not exist "%RECORDER%" set "RECORDER=%~dp0dist\native\WTMapRecorderNative.exe"
if not exist "%RECORDER%" (
    echo Extract the full native recorder ZIP, or build scripts\build_native.ps1 first.
    pause
    exit /b 1
)
"%RECORDER%" %*
if errorlevel 1 (
    echo Recording stopped with an error. See the message above.
    pause
    exit /b 1
)
