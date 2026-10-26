<#
.SYNOPSIS
  Elevated part of the VOXA installer. Do not start it by hand.

.DESCRIPTION
  Started by Invoke-VoxaElevated (common.psm1) with UAC. Runs exactly one
  function Invoke-VoxaAdmin<Name> with the config of the user who started the
  installer (passed as -ConfigB64, so paths never resolve to the profile of
  the account that confirmed UAC) and writes Ok, Result and Error as JSON to
  -ResultPath. Exit code 0 when the action succeeded, otherwise 1.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Action,
    [string]$ConfigB64 = '',
    [string]$ArgumentsB64 = '',
    [Parameter(Mandatory)][string]$ResultPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

try {
    . (Join-Path $PSScriptRoot 'load.ps1')
    Initialize-VoxaConfig -Overrides (ConvertFrom-VoxaBase64Json $ConfigB64)
    $outcome = Invoke-VoxaAdminAction -Action $Action -Arguments (ConvertFrom-VoxaBase64Json $ArgumentsB64)
} catch {
    $outcome = [pscustomobject]@{ Ok = $false; Result = $null; Error = $_.Exception.Message }
}
$json = ConvertTo-Json -InputObject $outcome -Depth 8 -Compress
[IO.File]::WriteAllText($ResultPath, $json, (New-Object System.Text.UTF8Encoding($false)))
if ($outcome.Ok) { exit 0 }
exit 1
