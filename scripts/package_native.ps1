[CmdletBinding()]
param(
    [string]$BinaryDirectory = (Join-Path $PSScriptRoot '..\dist\native'),
    [string]$Destination = (Join-Path $PSScriptRoot '..\dist\WTMapRecorderNative-Windows-x64.zip')
)
$ErrorActionPreference = 'Stop'
$project = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$archivePath = [IO.Path]::GetFullPath($Destination)
$null = New-Item -Type Directory -Force -Path (Split-Path -Parent $archivePath)
$temporary = "$archivePath.$([Guid]::NewGuid().ToString('N')).tmp"
$sources = [ordered]@{
    'WTMapRecorderNative.exe' = Join-Path $BinaryDirectory 'WTMapRecorderNative.exe'
    'wtmd_dxgi.dll' = Join-Path $BinaryDirectory 'wtmd_dxgi.dll'
    'record.cmd' = Join-Path $project 'record.cmd'
    'record-with-map.cmd' = Join-Path $project 'record-with-map.cmd'
    'check-capture.cmd' = Join-Path $project 'check-capture.cmd'
    'LICENSE' = Join-Path $project 'LICENSE'
    'README-zh-CN.txt' = Join-Path $project 'docs\native-quickstart.txt'
}
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
try {
    $zip = [IO.Compression.ZipFile]::Open($temporary, [IO.Compression.ZipArchiveMode]::Create)
    try {
        foreach ($name in $sources.Keys) {
            $path = (Get-Item -LiteralPath $sources[$name]).FullName
            $null = [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $path, $name, [IO.Compression.CompressionLevel]::Optimal)
        }
    } finally { $zip.Dispose() }
    Move-Item -LiteralPath $temporary -Destination $archivePath -Force
} finally { if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary -Force } }
Get-Item -LiteralPath $archivePath | Select-Object FullName, Length
