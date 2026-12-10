@echo off
setlocal
set "compiler=%SystemRoot%\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if not exist "%compiler%" (
    echo Cannot find the .NET Framework 4 x64 compiler.
    exit /b 1
)
set "output=%~dp0..\wtmd\wtmd_map_http.exe"
if not "%~1"=="" set "output=%~f1"
"%compiler%" /nologo /optimize+ /target:exe /platform:x64 /out:"%output%" "%~dp0MapHttp.cs"
exit /b %errorlevel%
