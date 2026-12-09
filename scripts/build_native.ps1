[CmdletBinding()]
param([string]$OutputDirectory = (Join-Path $PSScriptRoot '..\dist\native'))
$ErrorActionPreference = 'Stop'
$project = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$output = [IO.Path]::GetFullPath($OutputDirectory)
$scratch = Join-Path $project 'build\native-build'
$null = New-Item -Type Directory -Force -Path $scratch, $output
$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$sources = @(Get-ChildItem -LiteralPath (Join-Path $project 'native') -Filter '*.cs' -File | ForEach-Object FullName)
$bridge = Join-Path $project 'native\wtmd_dxgi.cpp'

Push-Location -LiteralPath $scratch
try {
    & $compiler /nologo /codepage:65001 /platform:x64 /optimize+ /target:exe /out:WTMapRecorderNative.exe /r:System.Drawing.dll /r:System.Windows.Forms.dll /r:System.Web.Extensions.dll @sources
    if ($LASTEXITCODE -ne 0) { throw 'C# compiler failed.' }
    if ($env:WTMD_ZIG) {
        & $env:WTMD_ZIG c++ -target x86_64-windows-gnu -Os -fno-exceptions -fno-rtti -shared -s $bridge -o wtmd_dxgi.dll -ld3d11 -ldxgi -luser32 -ldxguid
    } else {
        & cl.exe /nologo /std:c++17 /O1 /MT /EHsc /LD $bridge /link /machine:x64 /out:wtmd_dxgi.dll /opt:ref /opt:icf d3d11.lib dxgi.lib user32.lib dxguid.lib
    }
    if ($LASTEXITCODE -ne 0) { throw 'DXGI DLL compiler failed.' }
    foreach ($file in @('WTMapRecorderNative.exe', 'wtmd_dxgi.dll')) {
        Copy-Item -LiteralPath (Join-Path $scratch $file) -Destination (Join-Path $output $file) -Force
    }
} finally { Pop-Location }
Get-Item -LiteralPath (Join-Path $output 'WTMapRecorderNative.exe'), (Join-Path $output 'wtmd_dxgi.dll') | Select-Object Name, Length
