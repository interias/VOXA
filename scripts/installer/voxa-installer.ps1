<#
.SYNOPSIS
  VOXA installer: sets up client, WSL and engine for the logged-on user.

.DESCRIPTION
  Started by VOXA-Installer.cmd in the unpacked release folder. Runs
  unelevated as the logged-on user; only the WSL steps that need admin rights
  ask for UAC in a separate process (voxa-admin.ps1). Every step checks its
  state first, so running the installer again is safe. When Windows has to
  restart, the installer registers itself in HKCU RunOnce and continues after
  the next logon. Log: %LOCALAPPDATA%\VOXA\install.log.

  For development in the repository use scripts\install-voxa.ps1 instead.

.PARAMETER DryRun
  Show every step and what it would do; change nothing, write no log.

.PARAMETER Check
  Report the state of the installation; change nothing.

.PARAMETER Uninstall
  Remove VOXA.

.PARAMETER Resume
  Set by the RunOnce entry after a restart.

.NOTES
  Exit codes: 0 done, 1 failed, 2 halted (pilot setup or wrong account),
  3 restart required.
#>
[CmdletBinding()]
param(
    [switch]$DryRun,
    [switch]$Check,
    [switch]$Uninstall,
    [switch]$Resume
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

. (Join-Path $PSScriptRoot 'load.ps1')
$report = Invoke-VoxaInstaller -DryRun:$DryRun -Check:$Check -Uninstall:$Uninstall -Resume:$Resume -ScriptPath $PSCommandPath
if ($Resume) {
    # Started by RunOnce without VOXA-Installer.cmd: keep the window open.
    Write-Host ''
    Read-Host '  Enter schliesst dieses Fenster' | Out-Null
}
exit $report.ExitCode
