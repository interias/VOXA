# Builds the AEC spike bench with the C# compiler that ships with .NET Framework 4.x
# (no .NET SDK, no NuGet, nothing downloaded), like client/capture/build.ps1.
# Output: docs/spikes/0002-echounterdrueckung/bin/AecBench.exe
$ErrorActionPreference = 'Stop'
$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path $csc)) {
    Write-Error "csc.exe not found at $csc (.NET Framework 4.x, 64 bit)"
    exit 1
}
$here = $PSScriptRoot
$bin = Join-Path $here 'bin'
New-Item -ItemType Directory -Force -Path $bin | Out-Null
$sources = Get-ChildItem -Path $here -Filter '*.cs' | ForEach-Object { $_.FullName }
& $csc -nologo -optimize+ -platform:x64 -warnaserror+ "-out:$(Join-Path $bin 'AecBench.exe')" $sources
if ($LASTEXITCODE -ne 0) {
    Write-Error "csc.exe failed with exit code $LASTEXITCODE"
    exit $LASTEXITCODE
}
Get-Item (Join-Path $bin 'AecBench.exe') | Select-Object FullName, Length | Format-List
