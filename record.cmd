@echo off
setlocal
cd /d "%~dp0"
set "RECORDER_PYTHON=python"
if not defined VIRTUAL_ENV if exist "%~dp0..\.venv\Scripts\python.exe" set "RECORDER_PYTHON=%~dp0..\.venv\Scripts\python.exe"
if exist "%~dp0.venv\Scripts\python.exe" set "RECORDER_PYTHON=%~dp0.venv\Scripts\python.exe"
if exist "%~dp0WTMapRecorder.exe" (
    "%~dp0WTMapRecorder.exe" %*
) else if exist "%~dp0dist\WTMapRecorder.exe" (
    "%~dp0dist\WTMapRecorder.exe" %*
) else (
    "%RECORDER_PYTHON%" -m wtmd.recorder %*
)
if errorlevel 1 (
    echo Recording stopped with an error. See the message above.
    pause
    exit /b 1
)
