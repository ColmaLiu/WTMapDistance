[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$project = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$folder = Join-Path $project 'build\native-tests'
$null = New-Item -Type Directory -Force -Path $folder
$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
Push-Location -LiteralPath $project
try {
    $writer = Join-Path $folder 'RecordingCheck.exe'
    $map = Join-Path $folder 'TelemetryTest.exe'
    $options = @('/nologo', '/codepage:65001', '/platform:x64', '/optimize+', '/r:System.Drawing.dll', '/r:System.Web.Extensions.dll')
    & $compiler @options /r:System.IO.Compression.dll /r:System.IO.Compression.FileSystem.dll "/out:$writer" native\Recording.cs tests\native\RecordingCheck.cs
    if ($LASTEXITCODE -ne 0) { throw 'RecordingCheck compiler failed.' }
    & $writer --self-test (Join-Path $folder ([Guid]::NewGuid().ToString('N')))
    if ($LASTEXITCODE -ne 0) { throw 'Recording self-test failed.' }
    & $compiler @options "/out:$map" native\Telemetry.cs tests\native\TelemetryTest.cs
    if ($LASTEXITCODE -ne 0) { throw 'TelemetryTest compiler failed.' }
    & $map
    if ($LASTEXITCODE -ne 0) { throw 'Loopback telemetry test failed.' }
} finally { Pop-Location }
