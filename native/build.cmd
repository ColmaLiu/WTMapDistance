@echo off
setlocal
pushd "%~dp0.."
if not exist build\native mkdir build\native
where cl.exe >nul 2>nul
if not errorlevel 1 goto msvc
where zig.exe >nul 2>nul
if not errorlevel 1 goto zig
set "VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
if not exist "%VSWHERE%" goto missing
for /f "usebackq delims=" %%v in (`call "%VSWHERE%" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "WTMD_VS=%%v"
if not defined WTMD_VS goto missing
call "%WTMD_VS%\VC\Auxiliary\Build\vcvars64.bat"
if errorlevel 1 goto missing
:msvc
cl /nologo /std:c++17 /O2 /MT /EHsc /LD native\wtmd_dxgi.cpp /Fobuild\native\wtmd_dxgi.obj /link /OUT:wtmd\wtmd_dxgi.dll /IMPLIB:build\native\wtmd_dxgi.lib d3d11.lib dxgi.lib dxguid.lib user32.lib
goto done
:zig
zig c++ -target x86_64-windows-gnu -std=c++17 -O2 -s -shared native\wtmd_dxgi.cpp -o wtmd\wtmd_dxgi.dll -ld3d11 -ldxgi -ldxguid -luser32
:done
set "result=%errorlevel%"
popd
exit /b %result%
:missing
echo Install Visual Studio x64 C++ Build Tools or add Zig to PATH.
popd
exit /b 1
