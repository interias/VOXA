# Operation (package P5): detect an existing installation (new or update),
# update, uninstall, check, and the start menu entries of the installer copy
# in Config.InstallDir (scripts\installer, part of the client payload of P2),
# so -Check and -Uninstall still work after the unpacked folder is deleted.
#
# Update: the update steps run before the client steps (installer.psm1), so
# they cannot rebuild the engine themselves (the new files are not copied
# yet). They stop the client (locked files) and the containers of the
# Compose project; engine.compose (P3) then finds the engine stopped and runs
# "up -d --build" with the new files and the current GPU decision. Volumes
# are never removed (no "down -v", no "volume rm").
#
# Uninstall: questions first, then client, backup (guard: a failed backup
# removes nothing), task, distribution Config.DistroName (never another),
# shortcuts, folders. install.log stays and records the run itself;
# %APPDATA%\VOXA (settings) stays.

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# ---------------------------------------------------------------- constants

$script:StatusShortcutName = 'VOXA Status.lnk'
$script:UninstallShortcutName = 'VOXA deinstallieren.lnk'
$script:BackupPrefix = 'VOXA-Sicherung-'
# Stopping a process is asynchronous; wait at most this long for it to go.
$script:StopWaitSeconds = 10

# Answer of -Backup / -NoBackup (voxa-installer.ps1): 'Backup', 'NoBackup' or
# $null (ask on the console).
$script:BackupOption = $null

# ------------------------------------------------------------------- facade

Register-VoxaFacade -Name 'console.ask' -ScriptBlock {
    # One line from the console; $null when there is no console (e.g. -NonInteractive).
    param([string]$Prompt)
    try { return (Read-Host -Prompt $Prompt) } catch { return $null }
}
Register-VoxaFacade -Name 'files.remove' -Mutating -ScriptBlock {
    # Removes a file or a folder with everything in it.
    param([string]$Path)
    if (Test-Path -LiteralPath $Path) { Remove-Item -LiteralPath $Path -Recurse -Force }
}

# ------------------------------------------------------------------ options

function Set-VoxaUninstallOptions {
    # Called by voxa-installer.ps1 with its switches. Returns $null or the
    # reason why the switches do not fit together.
    param([switch]$Backup, [switch]$NoBackup)
    if ($Backup -and $NoBackup) { return '-Backup und -NoBackup schliessen sich aus.' }
    $script:BackupOption = $null
    if ($Backup) { $script:BackupOption = 'Backup' }
    if ($NoBackup) { $script:BackupOption = 'NoBackup' }
    return $null
}

# ------------------------------------------------------------------- state

function Get-VoxaInstallState {
    # Read-only. Kind is 'Install' (nothing installed yet) or 'Update' (the
    # install folder exists, also after a half run). NeedsRefresh: the
    # release differs from what is installed (version or payload files), so
    # the update steps stop client and engine. A release without __version__
    # gives SourceError instead of an exception; Get-VoxaUpdateSteps reports it.
    # BackupChoice, PendingChoice and BackupPath are filled by the uninstall steps.
    param([Parameter(Mandatory)][hashtable]$Config)
    $state = [pscustomobject]@{
        Kind             = 'Install'
        InstalledVersion = (Get-VoxaInstalledVersion -Config $Config)
        SourceVersion    = $null
        SourceError      = $null
        NeedsRefresh     = $false
        BackupChoice     = $script:BackupOption
        PendingChoice    = $null
        BackupPath       = $null
    }
    try {
        $state.SourceVersion = Get-VoxaSourceVersion -Config $Config
    } catch {
        $state.SourceError = $_.Exception.Message
    }
    if (Test-Path -LiteralPath $Config.InstallDir) { $state.Kind = 'Update' }
    if ($state.Kind -eq 'Update' -and $null -ne $state.SourceVersion -and -not (Test-VoxaSameDir $Config.SourceDir $Config.InstallDir)) {
        $state.NeedsRefresh = ($state.InstalledVersion -ne $state.SourceVersion) -or -not (Test-VoxaClientFilesCurrent -Config $Config)
    }
    return $state
}

# ------------------------------------------------------------------ helpers

function Test-VoxaSameDir {
    param([string]$A, [string]$B)
    return ($A.TrimEnd('\') -ieq $B.TrimEnd('\'))
}

function Test-VoxaBelow {
    # $true when Path lies below Dir (not Dir itself).
    param([string]$Path, [string]$Dir)
    return $Path.StartsWith($Dir.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)
}

function Test-VoxaInDir {
    # $true when Path is Dir or lies below it.
    param([string]$Path, [string]$Dir)
    return ((Test-VoxaSameDir $Path $Dir) -or (Test-VoxaBelow $Path $Dir))
}

function Get-VoxaOwnProcesses {
    # Processes started from the install folder (client pythonw, helper VoxaCapture).
    param([Parameter(Mandatory)][hashtable]$Config)
    return @(Invoke-VoxaFacade -Name 'process.list' -Arguments @{ Directory = $Config.InstallDir })
}

function Stop-VoxaOwnProcesses {
    # Stops everything running from the install folder. Refuses while the
    # helper records a Besprechung: stopping it would cut the recording.
    param([Parameter(Mandatory)][hashtable]$Config)
    $running = @(Get-VoxaOwnProcesses -Config $Config)
    if (@($running | Where-Object { $_.Name -like 'VoxaCapture*' }).Count -gt 0) {
        throw ('Eine Besprechung wird gerade aufgenommen. Bitte die Besprechung im Tray-Menue beenden ' +
            'und den Installer danach erneut starten.')
    }
    foreach ($p in $running) {
        Write-VoxaLog -Step 'betrieb.client' -Result 'INFO' -Message "stop $($p.Name) $($p.Id)"
        Invoke-VoxaFacade -Name 'process.stop' -Arguments @{ Id = [int]$p.Id } | Out-Null
    }
    for ($i = 0; $i -lt $script:StopWaitSeconds; $i++) {
        if (@(Get-VoxaOwnProcesses -Config $Config).Count -eq 0) { return }
        Invoke-VoxaFacade -Name 'time.sleep' -Arguments @{ Seconds = 1 } | Out-Null
    }
}

function Get-VoxaVolumeDataPath {
    param([Parameter(Mandatory)][hashtable]$Config)
    return "/var/lib/docker/volumes/$($Config.ComposeProject)_voxa-data/_data"
}

function Get-VoxaRunningContainersCommand {
    # Bash command that lists the running containers of the Compose project.
    param([Parameter(Mandatory)][hashtable]$Config)
    return "/usr/bin/docker ps -q --filter label=com.docker.compose.project=$($Config.ComposeProject) 2>/dev/null"
}

function Test-VoxaEngineContainersRunning {
    # $true when a container of the Compose project runs in Config.DistroName.
    param([Parameter(Mandatory)][hashtable]$Config)
    if ($null -eq (Get-VoxaDistro -Config $Config)) { return $false }
    $script = "# voxa:betrieb.engine-laeuft`n" + '[ -n "$(' + (Get-VoxaRunningContainersCommand $Config) + ')" ]'
    return ((Invoke-VoxaDistroScript -Config $Config -Script $script).ExitCode -eq 0)
}

function Test-VoxaEngineData {
    # $true when the distribution holds the volume with the transcripts.
    # Throws when the distribution exists but does not answer: "no data"
    # would skip the backup and let the uninstall remove the transcripts.
    param([Parameter(Mandatory)][hashtable]$Config)
    if ($null -eq (Get-VoxaDistro -Config $Config)) { return $false }
    $script = "# voxa:betrieb.daten`nif [ -d $(Get-VoxaVolumeDataPath $Config) ]; then echo voxa-data:yes; else echo voxa-data:no; fi"
    $r = Invoke-VoxaDistroScript -Config $Config -Script $script
    if ($r.ExitCode -eq 0 -and "$($r.Output)" -match 'voxa-data:yes') { return $true }
    if ($r.ExitCode -eq 0 -and "$($r.Output)" -match 'voxa-data:no') { return $false }
    throw ("Die Distribution $($Config.DistroName) antwortet nicht (Exit-Code $($r.ExitCode)) $($r.Error)".Trim() +
        '. Ob Transkripte da sind, ist unklar; es wurde nichts entfernt. Ohne Sicherung entfernen: Installer mit ' +
        '-Uninstall -NoBackup starten.')
}

function Get-VoxaPendingMeetings {
    # Folders below DataDir\besprechungen that still hold audio the engine
    # has not confirmed (Abschnitte not yet transferred).
    param([Parameter(Mandatory)][hashtable]$Config)
    $root = Join-Path $Config.DataDir 'besprechungen'
    if (-not (Test-Path -LiteralPath $root)) { return @() }
    $found = foreach ($dir in (Get-ChildItem -LiteralPath $root -Directory -Force)) {
        $audio = @(Get-ChildItem -LiteralPath $dir.FullName -Recurse -File -Force |
            Where-Object { $_.Name -like '*.wav' -or $_.Name -like '*.wav.part' })
        if ($audio.Count -gt 0) { $dir.FullName }
    }
    return @($found)
}

function Get-VoxaBackupPattern {
    # The backup file as shown before it exists.
    param([Parameter(Mandatory)][hashtable]$Config)
    return (Join-Path $Config.BackupDir "$($script:BackupPrefix)<Datum>.tar.gz")
}

function Get-VoxaBackupTarget {
    # BackupDir\VOXA-Sicherung-<yyyy-MM-dd>.tar.gz; an existing file of that
    # name is never overwritten, the new one gets the time as well.
    param([Parameter(Mandatory)][hashtable]$Config)
    $now = Get-Date
    $path = Join-Path $Config.BackupDir ($script:BackupPrefix + $now.ToString('yyyy-MM-dd') + '.tar.gz')
    if (Test-Path -LiteralPath $path) {
        $path = Join-Path $Config.BackupDir ($script:BackupPrefix + $now.ToString('yyyy-MM-dd-HHmmss') + '.tar.gz')
    }
    return $path
}

function Test-VoxaBackupFile {
    # The backup exists and is not empty.
    param([string]$Path)
    if (-not $Path -or -not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $false }
    return ((Get-Item -LiteralPath $Path).Length -gt 0)
}

function Test-VoxaOwnTask {
    # The task Config.TaskName exists and starts Config.DistroName (same rule
    # as Find-VoxaPilotSetup); a task of a pilot is never touched.
    param([Parameter(Mandatory)][hashtable]$Config)
    $task = Invoke-VoxaFacade -Name 'scheduledtask.get' -Arguments @{ TaskName = $Config.TaskName }
    if ($null -eq $task) { return $false }
    $arguments = @($task.Actions | ForEach-Object { '{0} {1}' -f $_.Execute, $_.Arguments }) -join '; '
    $ownPattern = '(^|\s)(-d|--distribution)\s+"?' + [regex]::Escape($Config.DistroName) + '"?(\s|$)'
    return ($arguments -match $ownPattern)
}

function Get-VoxaOwnShortcuts {
    # Shortcuts of this installation that exist: VOXA.lnk in the start menu
    # and the Startup folder only when they point into InstallDir, and the
    # entries "VOXA Status" and "VOXA deinstallieren".
    param([Parameter(Mandatory)][hashtable]$Config)
    $found = New-Object System.Collections.ArrayList
    foreach ($dir in @($Config.StartMenuDir, $Config.StartupDir)) {
        $path = Join-Path $dir $Config.ShortcutName
        if (-not (Test-Path -LiteralPath $path)) { continue }
        $target = [string](Invoke-VoxaFacade -Name 'shortcut.target' -Arguments @{ Path = $path })
        if (Test-VoxaBelow $target $Config.InstallDir) { [void]$found.Add($path) }
    }
    foreach ($name in @($script:StatusShortcutName, $script:UninstallShortcutName)) {
        $path = Join-Path $Config.StartMenuDir $name
        if (Test-Path -LiteralPath $path) { [void]$found.Add($path) }
    }
    return $found.ToArray()
}

function Get-VoxaLeftovers {
    # What the folder step still has to remove: InstallDir and everything in
    # DataDir except install.log (the record of this run) and, unless the
    # user agreed to delete them, the not yet transferred Besprechungen.
    param([Parameter(Mandatory)][hashtable]$Config, $State)
    $left = New-Object System.Collections.ArrayList
    if (Test-Path -LiteralPath $Config.InstallDir) { [void]$left.Add($Config.InstallDir) }
    if (Test-Path -LiteralPath $Config.DataDir) {
        $keepPending = ($State.PendingChoice -ne 'Delete') -and @(Get-VoxaPendingMeetings -Config $Config).Count -gt 0
        foreach ($item in (Get-ChildItem -LiteralPath $Config.DataDir -Force)) {
            if ($item.FullName -ieq $Config.LogPath) { continue }
            if ($keepPending -and $item.Name -ieq 'besprechungen') { continue }
            [void]$left.Add($item.FullName)
        }
    }
    return $left.ToArray()
}

function Remove-VoxaOwnPath {
    # Removes InstallDir or something below DataDir; refuses anything else.
    param([Parameter(Mandatory)][hashtable]$Config, [Parameter(Mandatory)][string]$Path)
    if (-not ((Test-VoxaSameDir $Path $Config.InstallDir) -or (Test-VoxaBelow $Path $Config.DataDir))) {
        throw "Refusing to remove $Path (outside of InstallDir and DataDir)"
    }
    try {
        Invoke-VoxaFacade -Name 'files.remove' -Arguments @{ Path = $Path } | Out-Null
    } catch {
        throw "$Path laesst sich nicht entfernen (Datei gesperrt?): $($_.Exception.Message)"
    }
}

function Get-VoxaInstallerScriptPath {
    # The copy of voxa-installer.ps1 in the install folder (client payload).
    param([Parameter(Mandatory)][hashtable]$Config)
    return (Join-Path $Config.InstallDir 'scripts\installer\voxa-installer.ps1')
}

function Get-VoxaInstallerShortcuts {
    # Start menu entries that run the installer copy in InstallDir. Target
    # is powershell.exe, not VOXA-Installer.cmd: cmd.exe reads a batch file
    # line by line and would fail once -Uninstall removed it. -Pause keeps
    # the window open; the working folder is BackupDir, never InstallDir, so
    # the folder can be removed while the window is open.
    param([Parameter(Mandatory)][hashtable]$Config)
    $script = Get-VoxaInstallerScriptPath $Config
    $entries = @(
        @{ Step = 'betrieb.startmenue-status'; Name = $script:StatusShortcutName; Switch = '-Check'; Description = 'VOXA pruefen (Zustand fuer den Support)' },
        @{ Step = 'betrieb.startmenue-deinstallieren'; Name = $script:UninstallShortcutName; Switch = '-Uninstall'; Description = 'VOXA entfernen' }
    )
    foreach ($e in $entries) {
        [pscustomobject]@{
            Step = $e.Step
            Title = $e.Name -replace '\.lnk$', ''
            Path = (Join-Path $Config.StartMenuDir $e.Name)
            TargetPath = (Get-VoxaPowerShellPath)
            Arguments = ('-NoProfile -ExecutionPolicy Bypass -File "{0}" {1} -Pause' -f $script, $e.Switch)
            WorkingDirectory = $Config.BackupDir
            Description = $e.Description
        }
    }
}

# -------------------------------------------------------------------- steps

function New-VoxaClientStopStep {
    # -Always (uninstall): stop whatever runs from InstallDir. Otherwise
    # (update) only when the release differs, so a second run changes nothing.
    param([switch]$Always)
    $step = New-VoxaStep -Name 'betrieb.client' -Title 'VOXA-Client beenden' `
        -Description 'VOXA-Client (und alles andere aus dem Programmordner) beenden, damit keine Datei gesperrt ist' `
        -Test {
            param($Context)
            if (-not $Context.Step.StopAlways -and -not $Context.State.NeedsRefresh) { return $true }
            return (@(Get-VoxaOwnProcesses -Config $Context.Config).Count -eq 0)
        } `
        -Apply { param($Context) Stop-VoxaOwnProcesses -Config $Context.Config }
    $step | Add-Member -NotePropertyName StopAlways -NotePropertyValue ([bool]$Always)
    return $step
}

function Get-VoxaUpdateSteps {
    # Steps before the client steps: a release without readable version
    # stops here; on update client and engine stop when the release differs;
    # every run keeps the start menu entries of the installer copy.
    param([Parameter(Mandatory)][hashtable]$Config, [Parameter(Mandatory)]$State)
    $steps = @()
    if ($State.SourceError) {
        $steps += New-VoxaStep -Name 'betrieb.release' -Title 'Version des Release lesen' `
            -Description 'Version des entpackten Release lesen' `
            -Test { param($Context) $false } `
            -Apply {
                param($Context)
                throw ("Die Version des Release ist nicht lesbar ($($Context.State.SourceError)). Das Release-ZIP neu " +
                    'herunterladen, entpacken und den Installer erneut starten.')
            }
    }
    if ($State.Kind -eq 'Update') {
        $steps += New-VoxaClientStopStep
        $steps += New-VoxaStep -Name 'betrieb.engine' -Title 'Engine fuer den Neubau anhalten' `
            -Description ("Container des Compose-Projekts $($Config.ComposeProject) in $($Config.DistroName) anhalten; " +
                'der Engine-Schritt baut sie danach mit dem neuen Release neu (Transkripte und Modell bleiben)') `
            -Test {
                param($Context)
                if (-not $Context.State.NeedsRefresh) { return $true }
                return (-not (Test-VoxaEngineContainersRunning -Config $Context.Config))
            } `
            -Apply {
                param($Context)
                $c = $Context.Config
                $script = "# voxa:betrieb.engine-stop`n" + 'ids="$(' + (Get-VoxaRunningContainersCommand $c) + ')"' + "`n" +
                    '[ -z "$ids" ] || /usr/bin/docker stop $ids >/dev/null'
                $r = Invoke-VoxaDistroScript -Config $c -Script $script -Change
                if ($r.ExitCode -ne 0) { throw "Engine anhalten fehlgeschlagen (Exit-Code $($r.ExitCode)): $($r.Error)".Trim() }
                # Stopped containers stay stopped (restart: unless-stopped), also after a restart of Windows.
                Write-VoxaStatus -Result 'WARN' -Text ('Die Engine ist angehalten, bis dieser Lauf fertig ist; bis dahin geht kein Diktat. ' +
                    'Bricht der Lauf ab, den Installer erneut starten.')
            }
    }
    foreach ($s in (Get-VoxaInstallerShortcuts -Config $Config)) {
        $step = New-VoxaStep -Name $s.Step -Title "Startmenue-Eintrag '$($s.Title)'" `
            -Description "$($s.Path) anlegen ($($s.Description))" `
            -Test {
                param($Context)
                $e = @(Get-VoxaInstallerShortcuts -Config $Context.Config | Where-Object { $_.Step -eq $Context.Step.Name })[0]
                Test-VoxaShortcutAt -Path $e.Path -Target $e.TargetPath
            } `
            -Apply {
                param($Context)
                $e = @(Get-VoxaInstallerShortcuts -Config $Context.Config | Where-Object { $_.Step -eq $Context.Step.Name })[0]
                Invoke-VoxaFacade -Name 'shortcut.create' -Arguments @{
                    Path = $e.Path; TargetPath = $e.TargetPath; Arguments = $e.Arguments
                    WorkingDirectory = $e.WorkingDirectory; Description = $e.Description
                } | Out-Null
            }
        $steps += $step
    }
    return $steps
}

function Get-VoxaUninstallSteps {
    # Steps of -Uninstall in order. The backup comes before anything is
    # removed: when it fails, the run stops and VOXA is still complete.
    param([Parameter(Mandatory)][hashtable]$Config, [Parameter(Mandatory)]$State)
    $steps = @()

    $steps += New-VoxaStep -Name 'betrieb.fragen' -Title 'Sicherung und offene Besprechungen klaeren' `
        -Description ("Fragen, ob die Transkripte nach $(Get-VoxaBackupPattern $Config) gesichert werden " +
            'und ob noch nicht uebertragene Abschnitte geloescht werden duerfen') `
        -Test {
            param($Context)
            $c = $Context.Config
            $s = $Context.State
            $pending = ($null -eq $s.PendingChoice) -and @(Get-VoxaPendingMeetings -Config $c).Count -gt 0
            $backup = ($null -eq $s.BackupChoice) -and (Test-VoxaEngineData -Config $c)
            return (-not $pending -and -not $backup)
        } `
        -Apply {
            param($Context)
            $c = $Context.Config
            $s = $Context.State
            if ($null -eq $s.BackupChoice -and (Test-VoxaEngineData -Config $c)) {
                $answer = Invoke-VoxaFacade -Name 'console.ask' -Arguments @{
                    Prompt = "  Transkripte vorher sichern nach $(Get-VoxaBackupPattern $c)? [J/n]" }
                # Only an explicit "n" skips the backup; no answer means backup.
                $s.BackupChoice = 'Backup'
                if ("$answer".Trim() -match '^(n|nein|no)$') { $s.BackupChoice = 'NoBackup' }
                Write-VoxaLog -Step 'betrieb.fragen' -Result 'INFO' -Message "backup: $($s.BackupChoice)"
            }
            $pending = @(Get-VoxaPendingMeetings -Config $c)
            if ($null -eq $s.PendingChoice -and $pending.Count -gt 0) {
                Write-VoxaStatus -Result 'WARN' -Text ("$($pending.Count) Besprechung(en) mit noch nicht uebertragenen Abschnitten in " +
                    "$(Join-Path $c.DataDir 'besprechungen'). Ohne Engine lassen sie sich nicht mehr uebertragen. " +
                    'Zum Uebertragen jetzt mit Strg+C abbrechen, VOXA laufen lassen und danach erneut deinstallieren.')
                $answer = Invoke-VoxaFacade -Name 'console.ask' -Arguments @{ Prompt = '  Diese Abschnitte loeschen? [j/N]' }
                # Only an explicit "j" deletes; otherwise the folder stays.
                $s.PendingChoice = 'Keep'
                if ("$answer".Trim() -match '^(j|ja|y|yes)$') { $s.PendingChoice = 'Delete' }
                Write-VoxaLog -Step 'betrieb.fragen' -Result 'INFO' -Message "pending: $($pending.Count) $($s.PendingChoice)"
            }
        }

    $steps += New-VoxaClientStopStep -Always

    $steps += New-VoxaStep -Name 'betrieb.sicherung' -Title 'Transkripte sichern' `
        -Description ("Engine anhalten und Volume $($Config.ComposeProject)_voxa-data nach $(Get-VoxaBackupPattern $Config) sichern " +
            '(scheitert die Sicherung, wird nichts entfernt)') `
        -Test {
            param($Context)
            $s = $Context.State
            if ($s.BackupChoice -eq 'NoBackup') { return $true }
            if (Test-VoxaBackupFile $s.BackupPath) { return $true }
            return (-not (Test-VoxaEngineData -Config $Context.Config))
        } `
        -Apply {
            param($Context)
            $c = $Context.Config
            $s = $Context.State
            if (-not (Test-Path -LiteralPath $c.BackupDir)) { New-Item -ItemType Directory -Force -Path $c.BackupDir | Out-Null }
            $target = Get-VoxaBackupTarget -Config $c
            # Engine stopped for a consistent database; on failure the
            # containers start again and the partial file is removed.
            $script = @(
                '# voxa:betrieb.sicherung'
                'set -u'
                ('dst="$(wslpath -u ' + (ConvertTo-VoxaBashLiteral $target) + ')"')
                ('src=' + (Get-VoxaVolumeDataPath $c))
                ('ids="$(' + (Get-VoxaRunningContainersCommand $c) + ')"')
                '[ -z "$ids" ] || /usr/bin/docker stop $ids >/dev/null'
                'if tar czf "$dst.part" -C "$src" . && gzip -t "$dst.part" && mv "$dst.part" "$dst"; then exit 0; fi'
                'rm -f "$dst.part"'
                '[ -z "$ids" ] || /usr/bin/docker start $ids >/dev/null'
                'exit 1'
            ) -join "`n"
            Write-VoxaStatus -Result 'INFO' -Text "Sichere die Transkripte nach $target"
            $r = Invoke-VoxaDistroScript -Config $c -Script $script -Change
            if ($r.ExitCode -ne 0 -or -not (Test-VoxaBackupFile $target)) {
                throw ("Die Sicherung ist fehlgeschlagen (Exit-Code $($r.ExitCode)) $($r.Error)".Trim() +
                    '. Es wurde nichts entfernt; VOXA ueber das Startmenue wieder starten.')
            }
            $s.BackupPath = $target
            Write-VoxaLog -Step 'betrieb.sicherung' -Result 'INFO' -Message "backup: $target"
            Write-VoxaStatus -Result 'INFO' -Text "Sicherung: $target"
        }

    $steps += New-VoxaStep -Name 'betrieb.aufgabe' -Title "Aufgabe '$($Config.TaskName)' entfernen" `
        -Description "Aufgabe '$($Config.TaskName)' entfernen (nur die eigene, die $($Config.DistroName) startet)" `
        -Test { param($Context) -not (Test-VoxaOwnTask -Config $Context.Config) } `
        -Apply { param($Context) Invoke-VoxaFacade -Name 'scheduledtask.unregister' -Arguments @{ TaskName = $Context.Config.TaskName } | Out-Null }

    $steps += New-VoxaStep -Name 'betrieb.distribution' -Title "WSL-Distribution $($Config.DistroName) entfernen" `
        -Description ("wsl --terminate $($Config.DistroName) und wsl --unregister $($Config.DistroName) " +
            '(Engine, Transkripte, Modell; andere Distributionen bleiben)') `
        -Test { param($Context) $null -eq (Get-VoxaDistro -Config $Context.Config) } `
        -Apply {
            param($Context)
            $name = $Context.Config.DistroName
            # Ends the "sleep infinity" of the task; fails harmlessly when it is not running.
            Invoke-VoxaFacade -Name 'wsl.change' -Arguments @{ ArgumentList = @('--terminate', $name) } | Out-Null
            $r = Invoke-VoxaFacade -Name 'wsl.change' -Arguments @{ ArgumentList = @('--unregister', $name); TimeoutSeconds = 600 }
            if ($r.ExitCode -ne 0) { throw "wsl --unregister $name fehlgeschlagen: $($r.Output) $($r.Error)".Trim() }
        }

    $steps += New-VoxaStep -Name 'betrieb.verknuepfungen' -Title 'Verknuepfungen entfernen' `
        -Description "VOXA.lnk im Startmenue und im Autostart-Ordner sowie die Startmenue-Eintraege 'VOXA Status' und 'VOXA deinstallieren' entfernen" `
        -Test { param($Context) @(Get-VoxaOwnShortcuts -Config $Context.Config).Count -eq 0 } `
        -Apply {
            param($Context)
            foreach ($path in @(Get-VoxaOwnShortcuts -Config $Context.Config)) {
                Invoke-VoxaFacade -Name 'shortcut.remove' -Arguments @{ Path = $path } | Out-Null
            }
        }

    $steps += New-VoxaStep -Name 'betrieb.ordner' -Title 'Programm- und Datenordner entfernen' `
        -Description ("$($Config.InstallDir) und den Inhalt von $($Config.DataDir) entfernen " +
            '(install.log bleibt, die Einstellungen in %APPDATA%\VOXA bleiben)') `
        -Test { param($Context) @(Get-VoxaLeftovers -Config $Context.Config -State $Context.State).Count -eq 0 } `
        -Apply {
            param($Context)
            $c = $Context.Config
            # The installer may run from its copy in InstallDir: leave the folder first.
            $outside = Split-Path -Parent $c.InstallDir
            if (Test-VoxaInDir (Get-Location).ProviderPath $c.InstallDir) { Set-Location -LiteralPath $outside }
            if (Test-VoxaInDir ([Environment]::CurrentDirectory) $c.InstallDir) { [Environment]::CurrentDirectory = $outside }
            foreach ($path in @(Get-VoxaLeftovers -Config $c -State $Context.State)) { Remove-VoxaOwnPath -Config $c -Path $path }
            if (@(Get-VoxaPendingMeetings -Config $c).Count -gt 0) {
                Write-VoxaStatus -Result 'WARN' -Text "Noch nicht uebertragene Abschnitte bleiben in $(Join-Path $c.DataDir 'besprechungen')."
            }
            Write-VoxaStatus -Result 'INFO' -Text ("Protokoll dieser Deinstallation: $($c.LogPath). " +
                'Die Einstellungen bleiben in %APPDATA%\VOXA; wer sie nicht mehr braucht, loescht den Ordner von Hand.')
        }

    return $steps
}

# -------------------------------------------------------------------- check

function Write-VoxaCheckLine {
    # One line of -Check: [OK], [WARN] or [FEHLER] and an ASCII text.
    param([string]$Result, [string]$Text, [System.Collections.ArrayList]$Results)
    $color = @{ OK = 'Green'; WARN = 'Yellow'; FEHLER = 'Red' }[$Result]
    Write-Host ("  [{0}] {1}" -f $Result, $Text) -ForegroundColor $color
    [void]$Results.Add($Result)
}

function Invoke-VoxaCheck {
    # -Check: read-only report for the support on the phone; returns the exit
    # code: 0 when no line is FEHLER (WARN lines are states that work, e.g.
    # the CPU variant or a client that is not running), otherwise 1.
    param([Parameter(Mandatory)][hashtable]$Config, [Parameter(Mandatory)]$State)
    $r = New-Object System.Collections.ArrayList
    Write-Host ''
    Write-Host '  Zustand von VOXA' -ForegroundColor Cyan

    $wsl = Get-VoxaWslVersion
    if ($null -eq $wsl) {
        Write-VoxaCheckLine FEHLER 'WSL: nicht installiert (oder zu alt fuer "wsl --version")' $r
    } elseif (Test-VoxaWslRebootPending -Config $Config) {
        Write-VoxaCheckLine WARN "WSL $($wsl): Neustart von Windows steht noch aus" $r
    } elseif (Test-VoxaWslReady -Config $Config) {
        Write-VoxaCheckLine OK "WSL $($wsl): bereit" $r
    } else {
        Write-VoxaCheckLine FEHLER "WSL $($wsl): nicht bereit (zu alt oder wsl --status meldet einen Fehler)" $r
    }

    $distro = Get-VoxaDistro -Config $Config
    if ($null -eq $distro) {
        Write-VoxaCheckLine FEHLER "Distribution $($Config.DistroName): fehlt" $r
    } elseif ($distro.Version -ne 2) {
        Write-VoxaCheckLine FEHLER "Distribution $($Config.DistroName): laeuft als WSL $($distro.Version) statt WSL 2" $r
    } else {
        Write-VoxaCheckLine OK "Distribution $($Config.DistroName): vorhanden (WSL 2)" $r
    }

    $gpu = Get-VoxaGpuDecision -Config $Config
    $smi = Invoke-VoxaFacade -Name 'nvidia-smi'
    $driver = [regex]::Match("$($smi.Output)", 'Driver Version:\s*([\d.]+)')
    $driverText = ''
    if ($driver.Success) { $driverText = ", Treiber $($driver.Groups[1].Value)" }
    if ($gpu.Gpu) {
        Write-VoxaCheckLine OK "GPU: $($gpu.Reason)$driverText" $r
    } else {
        Write-VoxaCheckLine WARN "GPU: $($gpu.Reason)$driverText; die Engine laeuft auf der CPU (langsamer)" $r
    }

    # The engine health of P4 (Ready, ModelMissing, Unreachable).
    $health = autostart\Get-VoxaEngineHealth -Config $Config
    if ($null -eq $distro -and $health -ne 'Unreachable') {
        Write-VoxaCheckLine WARN "Engine: unter $($Config.EngineUrl) antwortet eine andere Engine (Pilot?), nicht die von VOXA" $r
    } elseif ($health -eq 'Ready') {
        Write-VoxaCheckLine OK "Engine: erreichbar ($($Config.EngineUrl))" $r
    } elseif ($health -eq 'ModelMissing') {
        Write-VoxaCheckLine WARN 'Engine: erreichbar, das Sprachmodell fehlt noch (wird beim ersten Start geladen)' $r
    } else {
        Write-VoxaCheckLine FEHLER "Engine: unter $($Config.EngineUrl) nicht erreichbar" $r
    }

    $task = Invoke-VoxaFacade -Name 'scheduledtask.get' -Arguments @{ TaskName = $Config.TaskName }
    if ($null -eq $task) {
        Write-VoxaCheckLine FEHLER "Aufgabe '$($Config.TaskName)': fehlt" $r
    } elseif (-not (Test-VoxaAutostartTask -Config $Config)) {
        Write-VoxaCheckLine FEHLER "Aufgabe '$($Config.TaskName)': vorhanden, startet aber nicht wie erwartet die Distribution $($Config.DistroName)" $r
    } else {
        Write-VoxaCheckLine OK "Aufgabe '$($Config.TaskName)': vorhanden ($($task.State))" $r
    }

    $installed = $State.InstalledVersion
    if ($null -eq $installed) {
        Write-VoxaCheckLine FEHLER "Client: nicht installiert in $($Config.InstallDir)" $r
    } else {
        Write-VoxaCheckLine OK "Client: Version $installed in $($Config.InstallDir)" $r
        if ($State.SourceVersion -and $State.SourceVersion -ne $installed -and -not (Test-VoxaSameDir $Config.SourceDir $Config.InstallDir)) {
            Write-VoxaCheckLine WARN "Client: das entpackte Release hat Version $($State.SourceVersion); zum Aktualisieren den Installer ohne Schalter starten" $r
        }
    }
    if (Test-VoxaClientRunning -Config $Config) {
        Write-VoxaCheckLine OK 'Client: laeuft' $r
    } else {
        Write-VoxaCheckLine WARN 'Client: laeuft nicht (starten im Startmenue mit VOXA)' $r
    }

    $pending = @(Get-VoxaPendingMeetings -Config $Config)
    if ($pending.Count -gt 0) {
        Write-VoxaCheckLine WARN "Besprechungen: $($pending.Count) mit noch nicht uebertragenen Abschnitten in $(Join-Path $Config.DataDir 'besprechungen')" $r
    }

    foreach ($log in @($Config.LogPath, (Join-Path $Config.DataDir 'client.log'))) {
        $name = Split-Path -Leaf $log
        if (Test-Path -LiteralPath $log) {
            Write-VoxaCheckLine OK "$($name): $log" $r
        } else {
            Write-VoxaCheckLine WARN "$($name): fehlt ($log)" $r
        }
    }

    $errors = @($r | Where-Object { $_ -eq 'FEHLER' }).Count
    $warnings = @($r | Where-Object { $_ -eq 'WARN' }).Count
    Write-Host ''
    if ($errors -gt 0) {
        Write-VoxaCheckLine FEHLER "Ergebnis: $errors Fehler, $warnings Hinweis(e)" $r
        return 1
    }
    if ($warnings -gt 0) {
        Write-VoxaCheckLine WARN "Ergebnis: kein Fehler, $warnings Hinweis(e)" $r
        return 0
    }
    Write-VoxaCheckLine OK 'Ergebnis: alles in Ordnung' $r
    return 0
}

Export-ModuleMember -Function *-Voxa*
