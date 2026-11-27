# Fakes for the installer tests (dot-sourced by installer_harness.py after
# load.ps1). Set-VoxaCleanMachineFakes describes a machine without WSL,
# without VOXA and with an unelevated user; tests override single entries.
# State a fake changes lives in $global:VoxaFake* so the test can read it.

function New-VoxaFakeProcessResult {
    param([int]$ExitCode = 0, [string]$Output = '', [string]$ErrorText = '')
    return [pscustomobject]@{ ExitCode = $ExitCode; Output = $Output; Error = $ErrorText }
}

function Set-VoxaCleanMachineFakes {
    $global:VoxaFakeRunOnce = @{}
    Set-VoxaFake -Name 'identity.current' -ScriptBlock { [pscustomobject]@{ User = 'TEST\kollegin'; IsElevated = $false } }
    Set-VoxaFake -Name 'identity.sessionUser' -ScriptBlock { 'TEST\kollegin' }
    Set-VoxaFake -Name 'wsl' -ScriptBlock {
        param([string[]]$ArgumentList, [int]$TimeoutSeconds)
        New-VoxaFakeProcessResult -ExitCode -1 -ErrorText 'wsl.exe not found'
    }
    Set-VoxaFake -Name 'nvidia-smi' -ScriptBlock {
        param([string[]]$ArgumentList)
        New-VoxaFakeProcessResult -ExitCode -1 -ErrorText 'nvidia-smi.exe not found'
    }
    # Task scheduler: $global:VoxaFakeTasks maps a task name to a task object
    # shaped like Get-ScheduledTask (Actions with Execute and Arguments).
    $global:VoxaFakeTasks = @{}
    Set-VoxaFake -Name 'scheduledtask.get' -ScriptBlock {
        param([string]$TaskName)
        if ($global:VoxaFakeTasks.ContainsKey($TaskName)) { return $global:VoxaFakeTasks[$TaskName] }
        return $null
    }
    Set-VoxaFake -Name 'scheduledtask.register' -ScriptBlock {
        param([string]$TaskName, [string]$Execute, [string]$Arguments = '', [string]$WorkingDirectory = '',
            [string]$Description = '', [bool]$Hidden = $true)
        $global:VoxaFakeTasks[$TaskName] = [pscustomobject]@{
            TaskName = $TaskName; State = 'Ready'; Description = $Description; Hidden = $Hidden
            Actions = @([pscustomobject]@{ Execute = $Execute; Arguments = $Arguments; WorkingDirectory = $WorkingDirectory })
        }
    }
    Set-VoxaFake -Name 'scheduledtask.start' -ScriptBlock {
        param([string]$TaskName)
        if (-not $global:VoxaFakeTasks.ContainsKey($TaskName)) { throw "No task $TaskName" }
        $global:VoxaFakeTasks[$TaskName].State = 'Running'
    }
    Set-VoxaFake -Name 'scheduledtask.unregister' -ScriptBlock { param([string]$TaskName) $global:VoxaFakeTasks.Remove($TaskName) }

    # Shortcuts: $global:VoxaFakeShortcuts maps a path to its properties;
    # create also writes an empty file there (paths point into tmp_path), so
    # Test-Path sees it.
    $global:VoxaFakeShortcuts = @{}
    Set-VoxaFake -Name 'shortcut.create' -ScriptBlock {
        param([string]$Path, [string]$TargetPath, [string]$Arguments = '', [string]$WorkingDirectory = '',
            [string]$IconLocation = '', [string]$Description = '')
        New-Item -ItemType File -Force -Path $Path | Out-Null
        $global:VoxaFakeShortcuts[$Path] = [pscustomobject]@{
            TargetPath = $TargetPath; Arguments = $Arguments; WorkingDirectory = $WorkingDirectory
            IconLocation = $IconLocation; Description = $Description
        }
    }
    Set-VoxaFake -Name 'shortcut.remove' -ScriptBlock {
        param([string]$Path)
        if (Test-Path -LiteralPath $Path) { Remove-Item -LiteralPath $Path -Force }
        $global:VoxaFakeShortcuts.Remove($Path)
    }
    Set-VoxaFake -Name 'shortcut.target' -ScriptBlock {
        param([string]$Path)
        if ($global:VoxaFakeShortcuts.ContainsKey($Path)) { return $global:VoxaFakeShortcuts[$Path].TargetPath }
        return $null
    }

    # Processes: $global:VoxaFakeProcesses holds what runs (Name, Id, Path,
    # CommandLine); start adds, stop removes.
    $global:VoxaFakeProcesses = New-Object System.Collections.ArrayList
    $global:VoxaFakeNextId = 1000
    Set-VoxaFake -Name 'process.start' -ScriptBlock {
        param([string]$FilePath, [string[]]$ArgumentList = @(), [string]$WorkingDirectory = '', [string]$WindowStyle = 'Normal')
        $global:VoxaFakeNextId++
        [void]$global:VoxaFakeProcesses.Add([pscustomobject]@{
            Name = (Split-Path -Leaf $FilePath); Id = $global:VoxaFakeNextId; Path = $FilePath
            CommandLine = ('"{0}" {1}' -f $FilePath, (ConvertTo-VoxaArgumentString $ArgumentList)).Trim()
        })
        return $global:VoxaFakeNextId
    }
    Set-VoxaFake -Name 'process.list' -ScriptBlock {
        param([string]$Directory = '')
        $prefix = ''
        if ($Directory) { $prefix = $Directory.TrimEnd('\') + '\' }
        @($global:VoxaFakeProcesses | Where-Object { -not $prefix -or $_.Path.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase) })
    }
    Set-VoxaFake -Name 'process.stop' -ScriptBlock {
        param([int]$Id)
        foreach ($p in @($global:VoxaFakeProcesses | Where-Object { $_.Id -eq $Id })) { $global:VoxaFakeProcesses.Remove($p) }
    }

    # HTTP: $global:VoxaFakeHttp maps a URL to @{ StatusCode; Body }; any
    # other URL is not reachable (the engine is not running).
    $global:VoxaFakeHttp = @{}
    Set-VoxaFake -Name 'http.get' -ScriptBlock {
        param([string]$Url, [int]$TimeoutSeconds = 5)
        if ($global:VoxaFakeHttp.ContainsKey($Url)) {
            $r = $global:VoxaFakeHttp[$Url]
            return [pscustomobject]@{ StatusCode = $r.StatusCode; Body = $r.Body; Error = $null }
        }
        return [pscustomobject]@{ StatusCode = 0; Body = ''; Error = 'not reachable' }
    }
    Set-VoxaFake -Name 'registry.runonce.get' -ScriptBlock {
        param([string]$Name)
        if ($global:VoxaFakeRunOnce.ContainsKey($Name)) { return $global:VoxaFakeRunOnce[$Name] }
        return $null
    }
    Set-VoxaFake -Name 'registry.runonce.set' -ScriptBlock { param([string]$Name, [string]$Value) $global:VoxaFakeRunOnce[$Name] = $Value }
    Set-VoxaFake -Name 'registry.runonce.remove' -ScriptBlock { param([string]$Name) $global:VoxaFakeRunOnce.Remove($Name) }
}

function Set-VoxaFakeWsl {
    # Fakes wsl.exe with the given distributions; Distributions maps a name
    # to the Compose projects in it, e.g. @{ Ubuntu = @('voxa') }, Volumes a
    # name to Docker volumes with their Compose project, e.g.
    # @{ Ubuntu = @{ 'voxa_voxa-data' = 'voxa' } } (left after "compose down").
    param([hashtable]$Distributions, [hashtable]$Volumes = @{})
    $global:VoxaFakeDistributions = $Distributions
    $global:VoxaFakeVolumes = $Volumes
    Set-VoxaFake -Name 'wsl' -ScriptBlock {
        param([string[]]$ArgumentList, [int]$TimeoutSeconds)
        $line = $ArgumentList -join ' '
        if ($line -eq '-l -v') {
            $rows = @('  NAME      STATE           VERSION')
            $first = $true
            foreach ($name in $global:VoxaFakeDistributions.Keys) {
                $mark = ' '
                if ($first) { $mark = '*' }
                $rows += ('{0} {1,-9} {2,-15} 2' -f $mark, $name, 'Running')
                $first = $false
            }
            return New-VoxaFakeProcessResult -Output ($rows -join "`n")
        }
        $m = [regex]::Match($line, '^-d (\S+) --exec docker compose ls -a --format json$')
        if ($m.Success -and $global:VoxaFakeDistributions.ContainsKey($m.Groups[1].Value)) {
            $projects = @($global:VoxaFakeDistributions[$m.Groups[1].Value] | ForEach-Object {
                [pscustomobject]@{ Name = $_; Status = 'running(3)'; ConfigFiles = '/mnt/c/x/compose.yml' }
            })
            return New-VoxaFakeProcessResult -Output (ConvertTo-Json -InputObject $projects -Compress)
        }
        $m = [regex]::Match($line, '^-d (\S+) --exec docker volume ls -q --filter label=com\.docker\.compose\.project=(\S+)$')
        if ($m.Success -and $global:VoxaFakeDistributions.ContainsKey($m.Groups[1].Value)) {
            $names = @()
            if ($global:VoxaFakeVolumes.ContainsKey($m.Groups[1].Value)) {
                $own = $global:VoxaFakeVolumes[$m.Groups[1].Value]
                $names = @($own.Keys | Where-Object { $own[$_] -eq $m.Groups[2].Value } | Sort-Object)
            }
            return New-VoxaFakeProcessResult -Output (($names | ForEach-Object { "$_`n" }) -join '')
        }
        return New-VoxaFakeProcessResult -ExitCode 1 -ErrorText "unexpected: wsl $line"
    }
}

function Set-VoxaFakeElevated {
    # Runs the admin action of Invoke-VoxaElevated in this process instead of
    # an elevated child, so it sees the fakes and strict mode (a real child
    # running voxa-admin.ps1 would run unfaked). Actions are recorded in
    # $global:VoxaFakeElevatedActions.
    $global:VoxaFakeElevatedActions = New-Object System.Collections.ArrayList
    Set-VoxaFake -Name 'process.elevated' -ScriptBlock {
        param([string]$FilePath, [string[]]$ArgumentList)
        $named = @{}
        for ($i = 0; $i -lt $ArgumentList.Count - 1; $i++) {
            if ($ArgumentList[$i] -like '-*') { $named[$ArgumentList[$i]] = $ArgumentList[$i + 1].Trim('"') }
        }
        [void]$global:VoxaFakeElevatedActions.Add($named['-Action'])
        $outcome = Invoke-VoxaAdminAction -Action $named['-Action'] -Arguments (ConvertFrom-VoxaBase64Json $named['-ArgumentsB64'])
        [IO.File]::WriteAllText($named['-ResultPath'], (ConvertTo-Json -InputObject $outcome -Depth 8 -Compress))
        if ($outcome.Ok) { return 0 }
        return 1
    }
}
