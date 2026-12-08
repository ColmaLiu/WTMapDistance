@echo off
setlocal
cd /d "%~dp0"
if exist "%~dp0dist\WTMapRecorder.exe" (
    "%~dp0dist\WTMapRecorder.exe" %*
) else if exist "%~dp0.venv\Scripts\python.exe" (
    "%~dp0.venv\Scripts\python.exe" -m wtmd.recorder %*
) else (
    python -m wtmd.recorder %*
)
if errorlevel 1 (
    echo Recording stopped with an error. See the message above.
    pause
    exit /b 1
)
