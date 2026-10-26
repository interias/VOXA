# Client steps (package P2): copy the release to Config.InstallDir, create
# .venv, install client requirements, build VoxaCapture.exe with csc.exe,
# start menu and Startup shortcut. Runs as the logged-on user, never elevated.
# Nothing in InstallDir may point back to Config.SourceDir (the unpacked
# folder can be deleted afterwards).

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# Python 3.12+ (ADR 0005: the installer does not install Python) and the
# release value of .NET Framework 4.8 (registry NDP\v4\Full).
$script:MinPython = [version]'3.12.0'
$script:MinNetFxRelease = 528040

# ---------------------------------------------------------------- payload
# The one place that says what goes into the install folder: the client and
# what the engine steps (P3) need for Compose, taken from there so updates
# never point at an unpacked folder, and the installer itself (start menu
# entries "VOXA Status" and "VOXA deinstallieren" of P5 run this copy after
# the unpacked folder is deleted). Items are relative to the release root;
# missing ones are skipped. Excluded names (anywhere in the path) and paths
# are neither copied, compared nor removed: tests, caches, and capture\bin,
# which is built in the install folder.

$script:ClientPayload = @{
    Items        = @('client', 'engine', 'docker', 'compose.yml', 'compose.gpu.yml', 'scripts\installer')
    ExcludeNames = @('tests', '__pycache__', 'conftest.py', '*.pyc')
    ExcludePaths = @('client\capture\bin')
}

function Get-VoxaClientPayload {
    # The payload definition (Items, ExcludeNames, ExcludePaths); read-only use.
    return $script:ClientPayload
}

function Test-VoxaPayloadExcluded {
    param([Parameter(Mandatory)][string]$RelativePath)
    foreach ($segment in $RelativePath.Split('\')) {
        foreach ($pattern in $script:ClientPayload.ExcludeNames) {
            if ($segment -like $pattern) { return $true }
        }
    }
    foreach ($path in $script:ClientPayload.ExcludePaths) {
        if ($RelativePath -ieq $path -or $RelativePath.StartsWith($path + '\', [StringComparison]::OrdinalIgnoreCase)) { return $true }
    }
    return $false
}

function Get-VoxaPayloadFiles {
    # Relative paths of the payload files below Root (source or install folder).
    param([Parameter(Mandatory)][string]$Root)
    $prefixLength = $Root.TrimEnd('\').Length + 1
    $found = New-Object System.Collections.ArrayList
    foreach ($item in $script:ClientPayload.Items) {
        $path = Join-Path $Root $item
        if (Test-Path -LiteralPath $path -PathType Leaf) {
            if (-not (Test-VoxaPayloadExcluded $item)) { [void]$found.Add($item) }
        } elseif (Test-Path -LiteralPath $path -PathType Container) {
            foreach ($file in (Get-ChildItem -LiteralPath $path -Recurse -File -Force)) {
                $relative = $file.FullName.Substring($prefixLength)
                if (-not (Test-VoxaPayloadExcluded $relative)) { [void]$found.Add($relative) }
            }
        }
    }
    return $found.ToArray()
}

function Test-VoxaSameFile {
    param([string]$Source, [string]$Target)
    if (-not (Test-Path -LiteralPath $Target -PathType Leaf)) { return $false }
    if ((Get-Item -LiteralPath $Source).Length -ne (Get-Item -LiteralPath $Target).Length) { return $false }
    try {
        return ((Get-FileHash -LiteralPath $Source -Algorithm SHA256).Hash -eq (Get-FileHash -LiteralPath $Target -Algorithm SHA256).Hash)
    } catch {
        # Unreadable (locked) target: treat as different; the copy then reports the lock.
        return $false
    }
}

function Get-VoxaPayloadDiff {
    # Copy: files missing or different in InstallDir. Remove: files in the
    # payload area of InstallDir that the release no longer has.
    param([Parameter(Mandatory)][string]$SourceDir, [Parameter(Mandatory)][string]$InstallDir)
    $source = @(Get-VoxaPayloadFiles -Root $SourceDir)
    $target = @(Get-VoxaPayloadFiles -Root $InstallDir)
    $known = @{}
    foreach ($relative in $source) { $known[$relative.ToLowerInvariant()] = $true }
    $copy = @($source | Where-Object { -not (Test-VoxaSameFile (Join-Path $SourceDir $_) (Join-Path $InstallDir $_)) })
    $remove = @($target | Where-Object { -not $known.ContainsKey($_.ToLowerInvariant()) })
    return [pscustomobject]@{ Copy = $copy; Remove = $remove }
}

function Test-VoxaClientFilesCurrent {
    param([Parameter(Mandatory)][hashtable]$Config)
    if (-not (Test-Path -LiteralPath $Config.InstallDir)) { return $false }
    $diff = Get-VoxaPayloadDiff -SourceDir $Config.SourceDir -InstallDir $Config.InstallDir
    return (@($diff.Copy).Count -eq 0 -and @($diff.Remove).Count -eq 0)
}

function Stop-VoxaLockedFile {
    param([string]$Path, $ErrorRecord)
    $ex = $ErrorRecord.Exception
    if ($ex -is [IO.IOException] -or $ex -is [UnauthorizedAccessException]) {
        throw "Die Datei ist gesperrt oder nicht beschreibbar: $Path`nVOXA beenden (Tray-Symbol, Beenden) und den Installer erneut starten. ($($ex.Message))"
    }
    throw $ErrorRecord
}

function Sync-VoxaClientFiles {
    # Makes the payload area of InstallDir equal to the release: copies new
    # and changed files, removes orphans. Touches nothing outside the payload
    # (.venv, VERSION, capture\bin, DataDir, %APPDATA%\VOXA stay as they are).
    param([Parameter(Mandatory)][string]$SourceDir, [Parameter(Mandatory)][string]$InstallDir)
    $diff = Get-VoxaPayloadDiff -SourceDir $SourceDir -InstallDir $InstallDir
    foreach ($relative in $diff.Copy) {
        $to = Join-Path $InstallDir $relative
        try {
            $dir = Split-Path -Parent $to
            if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
            Copy-Item -LiteralPath (Join-Path $SourceDir $relative) -Destination $to -Force
        } catch {
            Stop-VoxaLockedFile -Path $to -ErrorRecord $_
        }
    }
    foreach ($relative in $diff.Remove) {
        $path = Join-Path $InstallDir $relative
        try { Remove-Item -LiteralPath $path -Force } catch { Stop-VoxaLockedFile -Path $path -ErrorRecord $_ }
    }
    # Folders the release no longer has, deepest first, only when empty.
    foreach ($item in $script:ClientPayload.Items) {
        $root = Join-Path $InstallDir $item
        if (-not (Test-Path -LiteralPath $root -PathType Container)) { continue }
        $dirs = @(Get-Item -LiteralPath $root) + @(Get-ChildItem -LiteralPath $root -Recurse -Directory -Force)
        foreach ($d in ($dirs | Sort-Object { $_.FullName.Length } -Descending)) {
            if (@(Get-ChildItem -LiteralPath $d.FullName -Force).Count -eq 0) { Remove-Item -LiteralPath $d.FullName -Force }
        }
    }
}

# ----------------------------------------------------- facade entries (P2)
# Copying is its own entry (not robocopy): it compares content, keeps the
# exclusions of the payload in one place and reports a locked file clearly.

Register-VoxaFacade -Name 'files.sync' -Mutating -ScriptBlock {
    param([string]$SourceDir, [string]$InstallDir)
    Sync-VoxaClientFiles -SourceDir $SourceDir -InstallDir $InstallDir
}
Register-VoxaFacade -Name 'dotnet.release' -ScriptBlock {
    # Release value of .NET Framework 4.x (registry NDP\v4\Full), $null when missing.
    try {
        $key = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full' -ErrorAction Stop
        return [int]$key.Release
    } catch {
        return $null
    }
}

# ------------------------------------------------------------------ helpers

function ConvertTo-VoxaPythonVersion {
    param([string]$Text)
    $m = [regex]::Match($Text, '(\d+)\.(\d+)\.(\d+)')
    if (-not $m.Success) { return $null }
    return [version]"$($m.Groups[1].Value).$($m.Groups[2].Value).$($m.Groups[3].Value)"
}

function Find-VoxaPython {
    # First Python 3.12+ of python, py -3.12, py -3; $null when none.
    $tries = @(
        @{ FilePath = 'python'; Prefix = @() },
        @{ FilePath = 'py'; Prefix = @('-3.12') },
        @{ FilePath = 'py'; Prefix = @('-3') }
    )
    foreach ($t in $tries) {
        $r = Invoke-VoxaFacade -Name 'process.query' -Arguments @{ FilePath = $t.FilePath; ArgumentList = @($t.Prefix + '--version'); TimeoutSeconds = 30 }
        if ($r.ExitCode -ne 0) { continue }
        $version = ConvertTo-VoxaPythonVersion ("$($r.Output) $($r.Error)")
        if ($null -eq $version -or $version -lt $script:MinPython) { continue }
        return [pscustomobject]@{ FilePath = $t.FilePath; Prefix = @($t.Prefix); Version = $version }
    }
    return $null
}

function Get-VoxaClientPaths {
    param([Parameter(Mandatory)][hashtable]$Config)
    $venv = Join-Path $Config.InstallDir '.venv'
    $capture = Join-Path $Config.InstallDir 'client\capture'
    return @{
        Venv               = $venv
        VenvPython         = Join-Path $venv 'Scripts\python.exe'
        VenvPythonw        = Join-Path $venv 'Scripts\pythonw.exe'
        ClientDir          = Join-Path $Config.InstallDir 'client'
        Requirements       = Join-Path $Config.InstallDir 'client\requirements.txt'
        RequirementsMarker = Join-Path $venv 'voxa-requirements.sha256'
        CaptureDir         = $capture
        BuildScript        = Join-Path $capture 'build.ps1'
        HelperExe          = Join-Path $capture 'bin\VoxaCapture.exe'
        HelperMarker       = Join-Path $capture 'bin\sources.sha256'
    }
}

function Get-VoxaRequirementsHash {
    # Hash of the release's requirements; identical to the copied file after the copy step.
    param([hashtable]$Config)
    return (Get-FileHash -LiteralPath (Join-Path $Config.SourceDir 'client\requirements.txt') -Algorithm SHA256).Hash
}

function Get-VoxaCaptureSourcesHash {
    # Hash over names and contents of the C# sources of the helper.
    param([hashtable]$Config)
    $lines = foreach ($f in (Get-ChildItem -LiteralPath (Join-Path $Config.SourceDir 'client\capture') -Filter '*.cs' -File | Sort-Object Name)) {
        '{0}:{1}' -f $f.Name, (Get-FileHash -LiteralPath $f.FullName -Algorithm SHA256).Hash
    }
    $sha = [Security.Cryptography.SHA256]::Create()
    $bytes = $sha.ComputeHash([Text.Encoding]::ASCII.GetBytes(($lines -join "`n")))
    return ([BitConverter]::ToString($bytes) -replace '-', '')
}

function Test-VoxaMarker {
    param([string]$Path, [string]$Value)
    if (-not (Test-Path -LiteralPath $Path)) { return $false }
    return ([IO.File]::ReadAllText($Path).Trim() -eq $Value)
}

function Set-VoxaMarker {
    param([string]$Path, [string]$Value)
    $dir = Split-Path -Parent $Path
    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    [IO.File]::WriteAllText($Path, "$Value`r`n", [Text.Encoding]::ASCII)
}

function Get-VoxaProcessTail {
    param($Result)
    $text = ("$($Result.Output)`n$($Result.Error)").Trim()
    return (@($text -split "`n" | Select-Object -Last 15) -join "`n")
}

function Test-VoxaShortcutAt {
    param([string]$Path, [string]$Target)
    $actual = Invoke-VoxaFacade -Name 'shortcut.target' -Arguments @{ Path = $Path }
    return ($null -ne $actual -and ([string]$actual) -ieq $Target)
}

function New-VoxaClientShortcut {
    param([Parameter(Mandatory)][hashtable]$Config, [Parameter(Mandatory)][string]$Folder)
    $p = Get-VoxaClientPaths $Config
    Invoke-VoxaFacade -Name 'shortcut.create' -Arguments @{
        Path = (Join-Path $Folder $Config.ShortcutName); TargetPath = $p.VenvPythonw
        Arguments = '-m voxa_client'; WorkingDirectory = $p.ClientDir; Description = 'VOXA client'
    } | Out-Null
}

# -------------------------------------------------------------------- steps

function Get-VoxaClientSteps {
    # Returns the client steps in order (New-VoxaStep records).
    param([Parameter(Mandatory)][hashtable]$Config, [Parameter(Mandatory)]$State)
    $p = Get-VoxaClientPaths $Config
    $target = "$($p.VenvPythonw) -m voxa_client"
    $steps = @()

    $steps += New-VoxaStep -Name 'client.python' -Title 'Python 3.12 oder neuer pruefen' `
        -Description 'Python 3.12 oder neuer suchen (python, py -3.12, py -3); fehlt es, bricht der Installer ab' `
        -Test { param($Context) $null -ne (Find-VoxaPython) } `
        -Apply {
            param($Context)
            throw ("Python 3.12 oder neuer nicht gefunden (geprueft: python, py -3.12, py -3).`n" +
                'Python von https://www.python.org/downloads/windows/ installieren (der VOXA-Installer installiert es nicht) und den Installer erneut starten.')
        }

    $steps += New-VoxaStep -Name 'client.dateien' -Title "Client nach $($Config.InstallDir) kopieren" `
        -Description "Client und Engine-Quellen nach $($Config.InstallDir) kopieren, Verwaistes dort entfernen (Daten und Einstellungen bleiben)" `
        -Test { param($Context) Test-VoxaClientFilesCurrent -Config $Context.Config } `
        -Apply {
            param($Context)
            Invoke-VoxaFacade -Name 'files.sync' -Arguments @{ SourceDir = $Context.Config.SourceDir; InstallDir = $Context.Config.InstallDir } | Out-Null
        }

    $steps += New-VoxaStep -Name 'client.venv' -Title 'Virtuelle Umgebung (.venv) anlegen' `
        -Description "Virtuelle Umgebung in $($p.Venv) anlegen" `
        -Test { param($Context) $q = Get-VoxaClientPaths $Context.Config; (Test-Path -LiteralPath $q.VenvPython) -and (Test-Path -LiteralPath $q.VenvPythonw) } `
        -Apply {
            param($Context)
            $q = Get-VoxaClientPaths $Context.Config
            $py = Find-VoxaPython
            if ($null -eq $py) { throw 'Python 3.12 oder neuer nicht gefunden.' }
            $r = Invoke-VoxaFacade -Name 'process.run' -Arguments @{ FilePath = $py.FilePath; ArgumentList = @($py.Prefix + @('-m', 'venv', $q.Venv)); TimeoutSeconds = 600 }
            if ($r.ExitCode -ne 0) { throw "Die virtuelle Umgebung konnte nicht angelegt werden (Exit-Code $($r.ExitCode)).`n$(Get-VoxaProcessTail $r)" }
        }

    $steps += New-VoxaStep -Name 'client.abhaengigkeiten' -Title 'Client-Abhaengigkeiten installieren' `
        -Description 'pip aktualisieren und client\requirements.txt in .venv installieren' `
        -Test {
            param($Context)
            $q = Get-VoxaClientPaths $Context.Config
            Test-VoxaMarker -Path $q.RequirementsMarker -Value (Get-VoxaRequirementsHash $Context.Config)
        } `
        -Apply {
            param($Context)
            $q = Get-VoxaClientPaths $Context.Config
            $r = Invoke-VoxaFacade -Name 'process.run' -Arguments @{ FilePath = $q.VenvPython; ArgumentList = @('-m', 'pip', 'install', '-q', '--disable-pip-version-check', '--upgrade', 'pip'); WorkingDirectory = $q.ClientDir; TimeoutSeconds = 1800 }
            if ($r.ExitCode -ne 0) { throw "pip konnte nicht aktualisiert werden (Exit-Code $($r.ExitCode)).`n$(Get-VoxaProcessTail $r)" }
            $r = Invoke-VoxaFacade -Name 'process.run' -Arguments @{ FilePath = $q.VenvPython; ArgumentList = @('-m', 'pip', 'install', '-q', '--disable-pip-version-check', '-r', $q.Requirements); WorkingDirectory = $q.ClientDir; TimeoutSeconds = 1800 }
            if ($r.ExitCode -ne 0) { throw "pip install schlug fehl (Exit-Code $($r.ExitCode)).`n$(Get-VoxaProcessTail $r)" }
            Set-VoxaMarker -Path $q.RequirementsMarker -Value (Get-VoxaRequirementsHash $Context.Config)
        }

    $steps += New-VoxaStep -Name 'client.dotnet' -Title '.NET Framework 4.8 pruefen' `
        -Description '.NET Framework 4.8 suchen (wird fuer VoxaCapture.exe gebraucht); fehlt es, bricht der Installer ab' `
        -Test {
            param($Context)
            $release = Invoke-VoxaFacade -Name 'dotnet.release'
            ($null -ne $release) -and ([int]$release -ge $script:MinNetFxRelease)
        } `
        -Apply {
            param($Context)
            throw (".NET Framework 4.8 nicht gefunden (Registry NDP\v4\Full, Release >= $script:MinNetFxRelease).`n" +
                'Es gehoert zu Windows 10 ab 1903 und Windows 11; ohne es kann keine Besprechung aufgenommen werden.')
        }

    $steps += New-VoxaStep -Name 'client.helfer' -Title 'Aufnahme-Helfer VoxaCapture.exe bauen' `
        -Description "VoxaCapture.exe mit csc.exe in $($p.CaptureDir)\bin bauen" `
        -Test {
            param($Context)
            $q = Get-VoxaClientPaths $Context.Config
            (Test-Path -LiteralPath $q.HelperExe) -and (Test-VoxaMarker -Path $q.HelperMarker -Value (Get-VoxaCaptureSourcesHash $Context.Config))
        } `
        -Apply {
            param($Context)
            $q = Get-VoxaClientPaths $Context.Config
            $r = Invoke-VoxaFacade -Name 'process.run' -Arguments @{
                FilePath = (Get-VoxaPowerShellPath); ArgumentList = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $q.BuildScript)
                WorkingDirectory = $q.CaptureDir; TimeoutSeconds = 300 }
            if ($r.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $q.HelperExe)) {
                throw "Der Aufnahme-Helfer konnte nicht gebaut werden (Exit-Code $($r.ExitCode)). Zum Nachlesen build.ps1 in $($q.CaptureDir) direkt ausfuehren.`n$(Get-VoxaProcessTail $r)"
            }
            Set-VoxaMarker -Path $q.HelperMarker -Value (Get-VoxaCaptureSourcesHash $Context.Config)
        }

    $steps += New-VoxaStep -Name 'client.startmenue' -Title 'Startmenue-Verknuepfung anlegen' `
        -Description "$(Join-Path $Config.StartMenuDir $Config.ShortcutName) anlegen (Ziel: $target)" `
        -Test { param($Context) $q = Get-VoxaClientPaths $Context.Config; Test-VoxaShortcutAt -Path (Join-Path $Context.Config.StartMenuDir $Context.Config.ShortcutName) -Target $q.VenvPythonw } `
        -Apply { param($Context) New-VoxaClientShortcut -Config $Context.Config -Folder $Context.Config.StartMenuDir }

    $steps += New-VoxaStep -Name 'client.autostart-verknuepfung' -Title 'Autostart-Verknuepfung anlegen' `
        -Description "$(Join-Path $Config.StartupDir $Config.ShortcutName) anlegen (Ziel: $target)" `
        -Test { param($Context) $q = Get-VoxaClientPaths $Context.Config; Test-VoxaShortcutAt -Path (Join-Path $Context.Config.StartupDir $Context.Config.ShortcutName) -Target $q.VenvPythonw } `
        -Apply { param($Context) New-VoxaClientShortcut -Config $Context.Config -Folder $Context.Config.StartupDir }

    $steps += New-VoxaStep -Name 'client.version' -Title 'Installierte Version vermerken' `
        -Description "Version des Release in $($Config.VersionFile) eintragen" `
        -Test {
            param($Context)
            (Get-VoxaInstalledVersion -Config $Context.Config) -eq (Get-VoxaSourceVersion -Config $Context.Config)
        } `
        -Apply {
            param($Context)
            Set-VoxaInstalledVersion -Config $Context.Config -Version (Get-VoxaSourceVersion -Config $Context.Config)
        }

    return $steps
}

Export-ModuleMember -Function *-Voxa*
