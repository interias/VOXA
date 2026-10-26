# Checks before any step runs: the installer runs as the logged-on user, and
# VOXA is not already set up by hand (pilot). Read-only.

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Test-VoxaUserContext {
    # Returns $null when the installer may continue, otherwise the reason.
    # %LOCALAPPDATA%, start menu, Startup folder and HKCU belong to the user
    # at the desktop. Started with "Als Administrator ausfuehren" and another
    # account, everything would land in that account's profile.
    $identity = Invoke-VoxaFacade -Name 'identity.current'
    if (-not $identity.IsElevated) { return $null }
    $sessionUser = Invoke-VoxaFacade -Name 'identity.sessionUser'
    if ($null -eq $sessionUser -or $sessionUser -eq $identity.User) { return $null }
    return ("Der Installer laeuft als {0}, angemeldet ist aber {1}. Bitte VOXA-Installer.cmd per Doppelklick starten, " +
        "nicht mit 'Als Administrator ausfuehren'; die Admin-Rechte fragt er selbst an.") -f $identity.User, $sessionUser
}

function Get-VoxaWslDistributions {
    # Parses "wsl -l -v". Returns Name, State, Version, Default per
    # distribution; nothing when WSL or a distribution is missing. The header
    # line (localized) never matches because its last column is not a number;
    # a localized state may contain spaces (e.g. "Wird ausgefuehrt").
    $r = Invoke-VoxaFacade -Name 'wsl' -Arguments @{ ArgumentList = @('-l', '-v') }
    if ($r.ExitCode -ne 0) { return @() }
    $list = foreach ($line in ($r.Output -split "`n")) {
        $m = [regex]::Match($line, '^\s*(\*)?\s*(\S+)\s+(\S.*?)\s+(\d+)\s*$')
        if ($m.Success) {
            [pscustomobject]@{
                Name    = $m.Groups[2].Value
                State   = $m.Groups[3].Value
                Version = [int]$m.Groups[4].Value
                Default = $m.Groups[1].Success
            }
        }
    }
    return @($list)
}

function Get-VoxaComposeProjects {
    # Names of the Compose projects (also stopped ones) in a distribution;
    # nothing when Docker is missing there.
    param([Parameter(Mandatory)][string]$Distribution)
    $r = Invoke-VoxaFacade -Name 'wsl' -Arguments @{ ArgumentList = @('-d', $Distribution, '--exec', 'docker', 'compose', 'ls', '-a', '--format', 'json') }
    if ($r.ExitCode -ne 0 -or -not $r.Output.Trim()) { return @() }
    try {
        $names = foreach ($p in (ConvertFrom-Json -InputObject $r.Output)) { [string]$p.Name }
        return @($names)
    } catch {
        return @()
    }
}

function Get-VoxaComposeVolumes {
    # Names of the Docker volumes of a Compose project in a distribution; they
    # remain after "docker compose down". Nothing when Docker is missing.
    param([Parameter(Mandatory)][string]$Distribution, [Parameter(Mandatory)][string]$Project)
    $r = Invoke-VoxaFacade -Name 'wsl' -Arguments @{ ArgumentList = @('-d', $Distribution, '--exec', 'docker', 'volume', 'ls', '-q',
        '--filter', "label=com.docker.compose.project=$Project") }
    if ($r.ExitCode -ne 0) { return @() }
    return @($r.Output -split "`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ })
}

function Find-VoxaPilotSetup {
    # Finds a VOXA set up by hand (pilot, docs/setup-wsl2.md): a distribution
    # other than the installer's with a Compose project 'voxa' or, after
    # "docker compose down", with its volumes; a task
    # 'VOXA Engine' that does not start the installer's distribution, or a
    # VOXA.lnk in the Startup folder that does not point into the install
    # folder. Returns one record (Kind, Detail) per finding.
    param([Parameter(Mandatory)][hashtable]$Config)
    $findings = New-Object System.Collections.ArrayList

    foreach ($d in (Get-VoxaWslDistributions)) {
        if ($d.Name -eq $Config.DistroName -or $d.Name -like 'docker-desktop*') { continue }
        if ((Get-VoxaComposeProjects -Distribution $d.Name) -contains $Config.ComposeProject) {
            [void]$findings.Add([pscustomobject]@{
                Kind   = 'Distribution'
                Detail = "WSL-Distribution '$($d.Name)' mit Compose-Projekt '$($Config.ComposeProject)'"
            })
            continue
        }
        $volumes = @(Get-VoxaComposeVolumes -Distribution $d.Name -Project $Config.ComposeProject)
        if ($volumes.Count -gt 0) {
            [void]$findings.Add([pscustomobject]@{
                Kind   = 'Distribution'
                Detail = "WSL-Distribution '$($d.Name)' mit Docker-Volumes des Compose-Projekts '$($Config.ComposeProject)' ($($volumes -join ', '))"
            })
        }
    }

    $task = Invoke-VoxaFacade -Name 'scheduledtask.get' -Arguments @{ TaskName = $Config.TaskName }
    if ($null -ne $task) {
        $arguments = @($task.Actions | ForEach-Object { '{0} {1}' -f $_.Execute, $_.Arguments }) -join '; '
        $ownPattern = '(^|\s)(-d|--distribution)\s+"?' + [regex]::Escape($Config.DistroName) + '"?(\s|$)'
        if ($arguments -notmatch $ownPattern) {
            [void]$findings.Add([pscustomobject]@{
                Kind   = 'Task'
                Detail = "Aufgabe '$($Config.TaskName)' ($arguments)"
            })
        }
    }

    $shortcut = Join-Path $Config.StartupDir $Config.ShortcutName
    if (Test-Path -LiteralPath $shortcut) {
        $target = [string](Invoke-VoxaFacade -Name 'shortcut.target' -Arguments @{ Path = $shortcut })
        $ownPrefix = $Config.InstallDir.TrimEnd('\') + '\'
        if (-not $target.StartsWith($ownPrefix, [StringComparison]::OrdinalIgnoreCase)) {
            [void]$findings.Add([pscustomobject]@{
                Kind   = 'Shortcut'
                Detail = "$($Config.ShortcutName) im Autostart-Ordner (Ziel: $target)"
            })
        }
    }
    return $findings.ToArray()
}

function Get-VoxaPilotMessage {
    # -NoHalt for -Check, which reports the findings and goes on.
    param([Parameter(Mandatory)][hashtable]$Config, [Parameter(Mandatory)][object[]]$Findings, [switch]$NoHalt)
    $lines = @('VOXA ist auf diesem Rechner schon von Hand eingerichtet:')
    foreach ($f in $Findings) { $lines += "  - $($f.Detail)" }
    if (-not $NoHalt) { $lines += 'Der Installer haelt hier an und aendert nichts.' }
    $lines += "Wie die Einrichtung umzieht, steht in $($Config.PilotDocRef)."
    return ($lines -join "`n")
}

Export-ModuleMember -Function *-Voxa*
