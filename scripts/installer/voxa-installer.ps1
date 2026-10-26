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

  Started from a newer release over an existing installation, it updates:
  stops the client, replaces client and engine (docker compose up -d
  --build) and keeps transcripts, settings and model. A copy of the
  installer stays in %LOCALAPPDATA%\Programs\VOXA; the start menu entries
  "VOXA Status" (-Check) and "VOXA deinstallieren" (-Uninstall) run it.

  For development in the repository use scripts\install-voxa.ps1 instead.

.PARAMETER DryRun
  Show every step and what it would do; change nothing, write no log.

.PARAMETER Check
  Report the state of the installation; change nothing. Exit code 1 when a
  line says FEHLER.

.PARAMETER Uninstall
  Remove VOXA: client, task, distribution VOXA, shortcuts, program folder and
  the data in %LOCALAPPDATA%\VOXA (install.log stays, settings in
  %APPDATA%\VOXA stay). Asks first whether to back up the transcripts to
  Documents\VOXA-Sicherung-<date>.tar.gz; a failed backup removes nothing.

.PARAMETER Backup
  With -Uninstall: back up the transcripts without asking.

.PARAMETER NoBackup
  With -Uninstall: no backup, without asking.

.PARAMETER Pause
  Wait for Enter before the window closes (start menu entries).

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
    [switch]$Backup,
    [switch]$NoBackup,
    [switch]$Pause,
    [switch]$Resume
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

. (Join-Path $PSScriptRoot 'load.ps1')
$exitCode = 1
$problem = Set-VoxaUninstallOptions -Backup:$Backup -NoBackup:$NoBackup
if ($problem) {
    Write-VoxaStatus -Result 'FAILED' -Text $problem
} else {
    $report = Invoke-VoxaInstaller -DryRun:$DryRun -Check:$Check -Uninstall:$Uninstall -Resume:$Resume -ScriptPath $PSCommandPath
    $exitCode = $report.ExitCode
}
if ($Resume -or $Pause) {
    # Started by RunOnce or a start menu entry without VOXA-Installer.cmd: keep the window open.
    Write-Host ''
    Read-Host '  Enter schliesst dieses Fenster' | Out-Null
}
exit $exitCode
