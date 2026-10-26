# Shared core of the VOXA installer: constants, install.log, facade for every
# outside command, step framework (Test/Apply), resume after restart (RunOnce)
# and the elevated child process. Windows PowerShell 5.1, ASCII only.

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# ------------------------------------------------------------------ config
# All constants of the installer live here and nowhere else.

$script:Config = $null

function New-VoxaDefaultConfig {
    $localAppData = [Environment]::GetFolderPath('LocalApplicationData')
    $dataDir = Join-Path $localAppData 'VOXA'
    return @{
        # Unpacked release (Gitea source archive) or repository root.
        SourceDir      = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
        InstallDir     = (Join-Path $localAppData 'Programs\VOXA')
        DataDir        = $dataDir
        LogPath        = (Join-Path $dataDir 'install.log')
        StartupDir     = [Environment]::GetFolderPath('Startup')
        StartMenuDir   = [Environment]::GetFolderPath('Programs')
        ShortcutName   = 'VOXA.lnk'
        DistroName     = 'VOXA'
        ComposeProject = 'voxa'
        TaskName       = 'VOXA Engine'
        EngineUrl      = 'http://127.0.0.1:8080'
        ResumeValueName = 'VOXA-Installer'
        PilotDocRef    = 'docs/setup-wsl2.md#umzug-einer-manuellen-einrichtung'
        # Files of the WSL distribution (ext4.vhdx) and downloads (e.g. the
        # Ubuntu image) of the installer.
        DistroDir      = (Join-Path $dataDir 'wsl')
        DownloadDir    = (Join-Path $dataDir 'downloads')
        # Target of the backup of the engine data before uninstalling.
        BackupDir      = [Environment]::GetFolderPath('MyDocuments')
        # Installed version: one line, the release version (see
        # Get-VoxaSourceVersion), written by the client step, read on update.
        VersionFile    = (Join-Path $localAppData 'Programs\VOXA\VERSION')
    }
}

# Paths derived from another key; they follow an override of that key unless
# they are overridden themselves.
$script:DerivedConfig = @{
    LogPath     = { param($c) Join-Path $c.DataDir 'install.log' }
    DistroDir   = { param($c) Join-Path $c.DataDir 'wsl' }
    DownloadDir = { param($c) Join-Path $c.DataDir 'downloads' }
    VersionFile = { param($c) Join-Path $c.InstallDir 'VERSION' }
}

function Initialize-VoxaConfig {
    # Overrides replace single defaults (tests point all paths into a temp
    # folder, the elevated child receives the user's config).
    param([hashtable]$Overrides = @{})
    $config = New-VoxaDefaultConfig
    foreach ($key in $Overrides.Keys) {
        if (-not $config.ContainsKey($key)) { throw "Unknown config key: $key" }
        $config[$key] = $Overrides[$key]
    }
    foreach ($key in $script:DerivedConfig.Keys) {
        if (-not $Overrides.ContainsKey($key)) { $config[$key] = & $script:DerivedConfig[$key] $config }
    }
    $script:Config = $config
}

function Get-VoxaConfig {
    if ($null -eq $script:Config) { Initialize-VoxaConfig }
    return $script:Config.Clone()
}

# ----------------------------------------------------------------- version
# The Gitea source archive has no .git, so the release version is the
# client's __version__ (client\voxa_client\__init__.py); a release tag is
# "v" + this version. Config.VersionFile holds exactly this string.

function Get-VoxaSourceVersion {
    # Version of the unpacked release in Config.SourceDir, e.g. '0.1.0'.
    param([Parameter(Mandatory)][hashtable]$Config)
    $init = Join-Path $Config.SourceDir 'client\voxa_client\__init__.py'
    $m = [regex]::Match([IO.File]::ReadAllText($init), '(?m)^__version__\s*=\s*["'']([^"'']+)["'']')
    if (-not $m.Success) { throw "No __version__ in $init" }
    return $m.Groups[1].Value
}

function Get-VoxaInstalledVersion {
    # Content of Config.VersionFile, or $null when nothing is installed.
    param([Parameter(Mandatory)][hashtable]$Config)
    if (-not (Test-Path -LiteralPath $Config.VersionFile)) { return $null }
    $text = [IO.File]::ReadAllText($Config.VersionFile).Trim()
    if (-not $text) { return $null }
    return $text
}

function Set-VoxaInstalledVersion {
    # Writes Config.VersionFile: the version, CRLF, ASCII without BOM.
    param([Parameter(Mandatory)][hashtable]$Config, [Parameter(Mandatory)][string]$Version)
    $dir = Split-Path -Parent $Config.VersionFile
    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    [IO.File]::WriteAllText($Config.VersionFile, "$Version`r`n", [Text.Encoding]::ASCII)
}

# ---------------------------------------------------------------- read-only
# While read-only (-DryRun, -Check) nothing is written: no install.log, no
# facade entry registered as mutating, no elevated child.

$script:ReadOnly = $false

function Set-VoxaReadOnly { param([bool]$Enabled) $script:ReadOnly = $Enabled }
function Test-VoxaReadOnly { return $script:ReadOnly }

# ----------------------------------------------------------------- console

function Write-VoxaBanner {
    param([string]$Mode)
    Write-Host ''
    Write-Host '  __     _____  __  __    _     ' -ForegroundColor Cyan
    Write-Host '  \ \   / / _ \ \ \/ /   / \    ' -ForegroundColor Cyan
    Write-Host '   \ \ / / | | | \  /   / _ \   ' -ForegroundColor Cyan
    Write-Host '    \ V /| |_| | /  \  / ___ \  ' -ForegroundColor Cyan
    Write-Host '     \_/  \___/ /_/\_\/_/   \_\ ' -ForegroundColor Cyan
    Write-Host ''
    Write-Host "  Installer  $Mode" -ForegroundColor Green
    Write-Host ''
}

function Write-VoxaStatus {
    # One console line per event; ASCII only.
    param([string]$Result, [string]$Text)
    $color = 'Gray'
    switch ($Result) {
        'OK'      { $color = 'Green' }
        'APPLIED' { $color = 'Green' }
        'WOULD'   { $color = 'Yellow' }
        'WARN'    { $color = 'Yellow' }
        'REBOOT'  { $color = 'Yellow' }
        'HALT'    { $color = 'Red' }
        'FAILED'  { $color = 'Red' }
        'SKIPPED' { $color = 'DarkGray' }
    }
    Write-Host ("  [{0}] {1}" -f $Result, ($Text -replace "`n", "`n      ")) -ForegroundColor $color
}

# ------------------------------------------------------------- install.log

function Write-VoxaLog {
    # One line per event: timestamp, result, step, message (tab separated,
    # UTF-8 without BOM). Does nothing while read-only.
    param([string]$Step, [string]$Result, [string]$Message = '')
    if ($script:ReadOnly) { return }
    $config = Get-VoxaConfig
    $dir = Split-Path -Parent $config.LogPath
    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    $line = "{0}`t{1}`t{2}`t{3}`r`n" -f (Get-Date).ToString('yyyy-MM-ddTHH:mm:sszzz'), $Result, $Step, ($Message -replace '[\r\n]+', ' ')
    [IO.File]::AppendAllText($config.LogPath, $line, (New-Object System.Text.UTF8Encoding($false)))
}

# ------------------------------------------------------------------ facade
# Every outside command goes through Invoke-VoxaFacade -Name <entry>. Modules
# register the real implementation with Register-VoxaFacade (mutating entries
# with -Mutating); tests replace entries with Set-VoxaFake. In strict mode
# (tests) an entry without a fake throws instead of touching the machine.

$script:FacadeReal = @{}
$script:FacadeMutating = @{}
$script:FacadeFakes = @{}
$script:FacadeCalls = New-Object System.Collections.ArrayList
$script:FacadeStrict = $false

function Register-VoxaFacade {
    param([Parameter(Mandatory)][string]$Name, [Parameter(Mandatory)][scriptblock]$ScriptBlock, [switch]$Mutating)
    $script:FacadeReal[$Name] = $ScriptBlock
    $script:FacadeMutating[$Name] = [bool]$Mutating
}

function Set-VoxaFake {
    param([Parameter(Mandatory)][string]$Name, [Parameter(Mandatory)][scriptblock]$ScriptBlock)
    if (-not $script:FacadeReal.ContainsKey($Name)) { throw "Unknown facade entry: $Name" }
    $script:FacadeFakes[$Name] = $ScriptBlock
}

function Reset-VoxaFakes {
    $script:FacadeFakes = @{}
    $script:FacadeCalls.Clear()
}

function Set-VoxaFacadeStrict { param([bool]$Enabled) $script:FacadeStrict = $Enabled }

function Get-VoxaFacadeCalls { return $script:FacadeCalls.ToArray() }

function Get-VoxaFacadeEntries {
    # Registered entries: name -> $true when mutating.
    return $script:FacadeMutating.Clone()
}

function Invoke-VoxaFacade {
    param([Parameter(Mandatory)][string]$Name, [hashtable]$Arguments = @{})
    if (-not $script:FacadeReal.ContainsKey($Name)) { throw "Unknown facade entry: $Name" }
    $mutating = $script:FacadeMutating[$Name]
    [void]$script:FacadeCalls.Add([pscustomobject]@{ Name = $Name; Arguments = $Arguments; Mutating = $mutating })
    if ($mutating -and $script:ReadOnly) { throw "Read-only run: '$Name' is not allowed" }
    if ($script:FacadeFakes.ContainsKey($Name)) { return & $script:FacadeFakes[$Name] @Arguments }
    if ($script:FacadeStrict) { throw "Facade entry '$Name' is not faked (strict mode)" }
    return & $script:FacadeReal[$Name] @Arguments
}

# ----------------------------------------------------- process and decoding

function ConvertFrom-VoxaProcessBytes {
    # wsl.exe writes its own messages as UTF-16LE (with or without BOM), the
    # commands it runs inside a distribution write UTF-8. Detect and decode.
    param([byte[]]$Bytes)
    if ($null -eq $Bytes -or $Bytes.Length -eq 0) { return '' }
    $text = $null
    if ($Bytes.Length -ge 2 -and $Bytes[0] -eq 0xFF -and $Bytes[1] -eq 0xFE) {
        $text = [Text.Encoding]::Unicode.GetString($Bytes, 2, $Bytes.Length - 2)
    } else {
        $pairs = [Math]::Floor($Bytes.Length / 2)
        $oddZeros = 0
        for ($i = 1; $i -lt $Bytes.Length; $i += 2) { if ($Bytes[$i] -eq 0) { $oddZeros++ } }
        if ($pairs -gt 0 -and $oddZeros -ge ($pairs / 2)) {
            $text = [Text.Encoding]::Unicode.GetString($Bytes)
        } else {
            $text = [Text.Encoding]::UTF8.GetString($Bytes)
        }
    }
    return ($text -replace "`0", '' -replace "`r`n", "`n")
}

function ConvertTo-VoxaArgumentString {
    param([string[]]$ArgumentList)
    # Quoting rules of CommandLineToArgvW: inside quotes, backslashes before a
    # quote and before the closing quote are doubled, a quote becomes \".
    $parts = foreach ($a in $ArgumentList) {
        if ($a -eq '' -or $a -match '[\s"]') {
            $escaped = [regex]::Replace($a, '(\\*)"', { param($m) ($m.Groups[1].Value * 2) + '\"' })
            $escaped = [regex]::Replace($escaped, '(\\+)$', { param($m) $m.Groups[1].Value * 2 })
            '"' + $escaped + '"'
        } else { $a }
    }
    return ($parts -join ' ')
}

function Invoke-VoxaProcess {
    # Runs a program, waits (with timeout) and returns ExitCode, Output and
    # Error as decoded text. A missing program gives ExitCode -1.
    param(
        [Parameter(Mandatory)][string]$FilePath,
        [string[]]$ArgumentList = @(),
        [string]$WorkingDirectory = '',
        [hashtable]$Environment = @{},
        [int]$TimeoutSeconds = 600
    )
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $FilePath
    $psi.Arguments = ConvertTo-VoxaArgumentString $ArgumentList
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    if ($WorkingDirectory) { $psi.WorkingDirectory = $WorkingDirectory }
    foreach ($key in $Environment.Keys) { $psi.EnvironmentVariables[$key] = [string]$Environment[$key] }
    try {
        $p = [System.Diagnostics.Process]::Start($psi)
    } catch {
        return [pscustomobject]@{ ExitCode = -1; Output = ''; Error = $_.Exception.Message }
    }
    $out = New-Object System.IO.MemoryStream
    $err = New-Object System.IO.MemoryStream
    $tasks = @($p.StandardOutput.BaseStream.CopyToAsync($out), $p.StandardError.BaseStream.CopyToAsync($err))
    if (-not $p.WaitForExit($TimeoutSeconds * 1000)) {
        try { $p.Kill() } catch { }
        return [pscustomobject]@{ ExitCode = -1; Output = ''; Error = "Timeout after $TimeoutSeconds s: $FilePath" }
    }
    [void][System.Threading.Tasks.Task]::WaitAll([System.Threading.Tasks.Task[]]$tasks, 10000)
    return [pscustomobject]@{
        ExitCode = $p.ExitCode
        Output   = ConvertFrom-VoxaProcessBytes $out.ToArray()
        Error    = ConvertFrom-VoxaProcessBytes $err.ToArray()
    }
}

function Get-VoxaSystemPath {
    # System32 of the native architecture, also from a 32-bit PowerShell.
    param([string]$Child)
    $dir = Join-Path $env:SystemRoot 'System32'
    if ($env:PROCESSOR_ARCHITEW6432) { $dir = Join-Path $env:SystemRoot 'Sysnative' }
    return (Join-Path $dir $Child)
}

function Get-VoxaPowerShellPath { return (Get-VoxaSystemPath 'WindowsPowerShell\v1.0\powershell.exe') }

# Real facade entries of the core. Arguments are named parameters.
Register-VoxaFacade -Name 'process.query' -ScriptBlock {
    param([string]$FilePath, [string[]]$ArgumentList = @(), [string]$WorkingDirectory = '', [hashtable]$Environment = @{}, [int]$TimeoutSeconds = 600)
    Invoke-VoxaProcess -FilePath $FilePath -ArgumentList $ArgumentList -WorkingDirectory $WorkingDirectory -Environment $Environment -TimeoutSeconds $TimeoutSeconds
}
Register-VoxaFacade -Name 'process.run' -Mutating -ScriptBlock {
    param([string]$FilePath, [string[]]$ArgumentList = @(), [string]$WorkingDirectory = '', [hashtable]$Environment = @{}, [int]$TimeoutSeconds = 600)
    Invoke-VoxaProcess -FilePath $FilePath -ArgumentList $ArgumentList -WorkingDirectory $WorkingDirectory -Environment $Environment -TimeoutSeconds $TimeoutSeconds
}
# wsl.exe: 'wsl' for reading (-l -v, docker compose ls), 'wsl.change' for
# everything that changes WSL or a distribution.
Register-VoxaFacade -Name 'wsl' -ScriptBlock {
    param([string[]]$ArgumentList, [int]$TimeoutSeconds = 120)
    Invoke-VoxaProcess -FilePath (Get-VoxaSystemPath 'wsl.exe') -ArgumentList $ArgumentList -Environment @{ WSL_UTF8 = '1' } -TimeoutSeconds $TimeoutSeconds
}
Register-VoxaFacade -Name 'wsl.change' -Mutating -ScriptBlock {
    param([string[]]$ArgumentList, [int]$TimeoutSeconds = 3600)
    Invoke-VoxaProcess -FilePath (Get-VoxaSystemPath 'wsl.exe') -ArgumentList $ArgumentList -Environment @{ WSL_UTF8 = '1' } -TimeoutSeconds $TimeoutSeconds
}
Register-VoxaFacade -Name 'nvidia-smi' -ScriptBlock {
    param([string[]]$ArgumentList = @())
    Invoke-VoxaProcess -FilePath 'nvidia-smi.exe' -ArgumentList $ArgumentList -TimeoutSeconds 60
}
Register-VoxaFacade -Name 'scheduledtask.get' -ScriptBlock {
    param([string]$TaskName)
    Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue | Select-Object -First 1
}
Register-VoxaFacade -Name 'shortcut.target' -ScriptBlock {
    # Reads the target of an existing .lnk; nothing is saved.
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    $shell = New-Object -ComObject WScript.Shell
    return $shell.CreateShortcut($Path).TargetPath
}
$script:RunOnceKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\RunOnce'
Register-VoxaFacade -Name 'registry.runonce.get' -ScriptBlock {
    param([string]$Name)
    $item = Get-ItemProperty -LiteralPath $script:RunOnceKey -Name $Name -ErrorAction SilentlyContinue
    if ($null -eq $item) { return $null }
    return [string]$item.$Name
}
Register-VoxaFacade -Name 'registry.runonce.set' -Mutating -ScriptBlock {
    param([string]$Name, [string]$Value)
    if (-not (Test-Path -LiteralPath $script:RunOnceKey)) { New-Item -Path $script:RunOnceKey -Force | Out-Null }
    New-ItemProperty -LiteralPath $script:RunOnceKey -Name $Name -Value $Value -PropertyType String -Force | Out-Null
}
Register-VoxaFacade -Name 'registry.runonce.remove' -Mutating -ScriptBlock {
    param([string]$Name)
    Remove-ItemProperty -LiteralPath $script:RunOnceKey -Name $Name -ErrorAction SilentlyContinue
}
Register-VoxaFacade -Name 'identity.current' -ScriptBlock {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($id)
    [pscustomobject]@{
        User       = $id.Name
        IsElevated = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    }
}
Register-VoxaFacade -Name 'identity.sessionUser' -ScriptBlock {
    # Owner of explorer.exe in this logon session: the user sitting at the
    # desktop, also when this process was elevated with another account.
    $session = (Get-Process -Id $PID).SessionId
    $explorer = Get-CimInstance Win32_Process -Filter "Name='explorer.exe' AND SessionId=$session" | Select-Object -First 1
    if ($null -eq $explorer) { return $null }
    $owner = Invoke-CimMethod -InputObject $explorer -MethodName GetOwner
    if ($owner.ReturnValue -ne 0) { return $null }
    return ('{0}\{1}' -f $owner.Domain, $owner.User)
}
Register-VoxaFacade -Name 'process.elevated' -Mutating -ScriptBlock {
    # UAC prompt; returns the exit code. Cancelling UAC throws (Win32 1223).
    param([string]$FilePath, [string[]]$ArgumentList)
    $p = Start-Process -FilePath $FilePath -ArgumentList $ArgumentList -Verb RunAs -Wait -PassThru
    return $p.ExitCode
}

# Shortcuts (.lnk) in the start menu and the Startup folder.
Register-VoxaFacade -Name 'shortcut.create' -Mutating -ScriptBlock {
    # Creates or replaces the shortcut; creates its folder when missing.
    param([string]$Path, [string]$TargetPath, [string]$Arguments = '', [string]$WorkingDirectory = '',
        [string]$IconLocation = '', [string]$Description = '')
    $dir = Split-Path -Parent $Path
    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($Path)
    $shortcut.TargetPath = $TargetPath
    $shortcut.Arguments = $Arguments
    $shortcut.WorkingDirectory = $WorkingDirectory
    if ($IconLocation) { $shortcut.IconLocation = $IconLocation }
    $shortcut.Description = $Description
    $shortcut.Save()
}
Register-VoxaFacade -Name 'shortcut.remove' -Mutating -ScriptBlock {
    param([string]$Path)
    if (Test-Path -LiteralPath $Path) { Remove-Item -LiteralPath $Path -Force }
}

# Processes: start without waiting, list, stop.
Register-VoxaFacade -Name 'process.start' -Mutating -ScriptBlock {
    # Starts a program and returns at once with its process id.
    # WindowStyle: Normal, Hidden, Minimized or Maximized.
    param([string]$FilePath, [string[]]$ArgumentList = @(), [string]$WorkingDirectory = '', [string]$WindowStyle = 'Normal')
    $start = @{ FilePath = $FilePath; PassThru = $true; WindowStyle = $WindowStyle }
    if ($ArgumentList.Count -gt 0) { $start.ArgumentList = ConvertTo-VoxaArgumentString $ArgumentList }
    if ($WorkingDirectory) { $start.WorkingDirectory = $WorkingDirectory }
    return (Start-Process @start).Id
}
Register-VoxaFacade -Name 'process.list' -ScriptBlock {
    # Processes (Name, Id, Path, CommandLine); with -Directory only those whose
    # executable lies below that folder. Path is empty when not readable.
    param([string]$Directory = '')
    $prefix = ''
    if ($Directory) { $prefix = $Directory.TrimEnd('\') + '\' }
    foreach ($p in (Get-CimInstance Win32_Process)) {
        $path = [string]$p.ExecutablePath
        if ($prefix -and -not $path.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) { continue }
        [pscustomobject]@{ Name = $p.Name; Id = [int]$p.ProcessId; Path = $path; CommandLine = [string]$p.CommandLine }
    }
}
Register-VoxaFacade -Name 'process.stop' -Mutating -ScriptBlock {
    param([int]$Id)
    Stop-Process -Id $Id -Force -ErrorAction SilentlyContinue
}

Register-VoxaFacade -Name 'http.get' -ScriptBlock {
    # GET without throwing: StatusCode (0 when not reachable), Body, Error.
    # Loopback addresses never go through a proxy.
    param([string]$Url, [int]$TimeoutSeconds = 5)
    $response = $null
    try {
        $request = [System.Net.HttpWebRequest]::Create($Url)
        $request.Method = 'GET'
        $request.Timeout = $TimeoutSeconds * 1000
        $request.ReadWriteTimeout = $TimeoutSeconds * 1000
        if ($request.RequestUri.IsLoopback) { $request.Proxy = $null }
        $response = $request.GetResponse()
    } catch [System.Net.WebException] {
        $response = $_.Exception.Response
        if ($null -eq $response) { return [pscustomobject]@{ StatusCode = 0; Body = ''; Error = $_.Exception.Message } }
    } catch {
        return [pscustomobject]@{ StatusCode = 0; Body = ''; Error = $_.Exception.Message }
    }
    try {
        $reader = New-Object System.IO.StreamReader($response.GetResponseStream(), [Text.Encoding]::UTF8)
        $body = $reader.ReadToEnd()
        return [pscustomobject]@{ StatusCode = [int]$response.StatusCode; Body = $body; Error = $null }
    } finally {
        $response.Close()
    }
}

# Task scheduler. Tasks of the installer run as the logged-on user, at its
# logon, with limited rights; registering them needs no admin rights.
Register-VoxaFacade -Name 'scheduledtask.register' -Mutating -ScriptBlock {
    # Creates or replaces a task "Bei Anmeldung" of the current user that runs
    # Execute with Arguments, without time limit, also on battery, one
    # instance at a time. -Hidden hides it in the task scheduler UI.
    param([string]$TaskName, [string]$Execute, [string]$Arguments = '', [string]$WorkingDirectory = '',
        [string]$Description = '', [bool]$Hidden = $true)
    $user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $actionArgs = @{ Execute = $Execute }
    if ($Arguments) { $actionArgs.Argument = $Arguments }
    if ($WorkingDirectory) { $actionArgs.WorkingDirectory = $WorkingDirectory }
    $action = New-ScheduledTaskAction @actionArgs
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -Hidden:$Hidden
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal `
        -Settings $settings -Description $Description -Force | Out-Null
}
Register-VoxaFacade -Name 'scheduledtask.start' -Mutating -ScriptBlock {
    param([string]$TaskName)
    Start-ScheduledTask -TaskName $TaskName
}
Register-VoxaFacade -Name 'scheduledtask.unregister' -Mutating -ScriptBlock {
    param([string]$TaskName)
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    }
}

# ---------------------------------------------------------- step framework
# A step is a pair of script blocks, both called with one argument $Context
# (hashtable: Config, State, DryRun, Step):
#   Test  -> $true when the step is already done (must not change anything)
#   Apply -> does the work; output is ignored except a Request-VoxaReboot
# After Apply the framework calls Test again (unless -NoVerify); a step that
# still reports "not done" fails. -DryRun calls only Test.

function New-VoxaStep {
    param(
        [Parameter(Mandatory)][string]$Name,
        [Parameter(Mandatory)][string]$Title,
        [Parameter(Mandatory)][scriptblock]$Test,
        [Parameter(Mandatory)][scriptblock]$Apply,
        [string]$Description = '',
        [switch]$NoVerify
    )
    if (-not $Description) { $Description = $Title }
    return [pscustomobject]@{
        PSTypeName  = 'Voxa.Step'
        Name        = $Name
        Title       = $Title
        Description = $Description
        Test        = $Test
        Apply       = $Apply
        NoVerify    = [bool]$NoVerify
    }
}

function New-VoxaPlaceholderStep {
    # Stand-in for a step another package builds; visible in -DryRun.
    param([Parameter(Mandatory)][string]$Name, [Parameter(Mandatory)][string]$Title, [Parameter(Mandatory)][string]$Package)
    $description = "$Title (Platzhalter $Package, noch ohne Wirkung)"
    return New-VoxaStep -Name $Name -Title $Title -Description $description -NoVerify -Test { param($Context) $false } -Apply {
        param($Context)
        Write-VoxaLog -Step $Context.Step.Name -Result 'INFO' -Message 'placeholder, nothing done'
    }
}

function Request-VoxaReboot {
    # Returned from Apply: Windows must restart before the next step.
    return [pscustomobject]@{ PSTypeName = 'Voxa.RebootRequest' }
}

function Test-VoxaStepDone {
    param($Step, [hashtable]$Context)
    $out = @(& $Step.Test $Context)
    return ($out.Count -gt 0 -and [bool]$out[-1])
}

function Invoke-VoxaSteps {
    # Runs the steps in order. Returns Outcome ('Ok', 'Failed', 'Reboot') and
    # one record per step (Name, Title, Result, Message). After a failure or a
    # reboot request the remaining steps are 'Skipped'; -DryRun never stops.
    param([object[]]$Steps, [hashtable]$Context = @{}, [switch]$DryRun)
    $results = New-Object System.Collections.ArrayList
    $outcome = 'Ok'
    foreach ($step in $Steps) {
        $ctx = $Context.Clone()
        $ctx.Step = $step
        $ctx.DryRun = [bool]$DryRun
        $result = $null
        $message = ''
        if ($outcome -ne 'Ok') {
            $result = 'Skipped'
        } else {
            try {
                if (Test-VoxaStepDone $step $ctx) {
                    $result = 'Done'
                } elseif ($DryRun) {
                    $result = 'WouldApply'
                    $message = $step.Description
                } else {
                    $out = @(& $step.Apply $ctx)
                    $reboot = @($out | Where-Object { $null -ne $_ -and $_.PSObject.TypeNames -contains 'Voxa.RebootRequest' })
                    if ($reboot.Count -gt 0) {
                        $result = 'Reboot'
                        $outcome = 'Reboot'
                    } elseif (-not $step.NoVerify -and -not (Test-VoxaStepDone $step $ctx)) {
                        $result = 'Failed'
                        $message = 'Schritt ist nach der Ausfuehrung nicht erledigt.'
                        $outcome = 'Failed'
                    } else {
                        $result = 'Applied'
                    }
                }
            } catch {
                $result = 'Failed'
                $message = $_.Exception.Message
                if (-not $DryRun) { $outcome = 'Failed' }
            }
        }
        $logResult = @{ Done = 'OK'; WouldApply = 'WOULD'; Applied = 'APPLIED'; Failed = 'FAILED'; Reboot = 'REBOOT'; Skipped = 'SKIPPED' }[$result]
        $text = $step.Title
        if ($result -eq 'WouldApply') { $text = $message } elseif ($message) { $text = "$text - $message" }
        Write-VoxaStatus -Result $logResult -Text $text
        Write-VoxaLog -Step $step.Name -Result $logResult -Message $message
        [void]$results.Add([pscustomobject]@{ Name = $step.Name; Title = $step.Title; Result = $result; Message = $message })
    }
    return [pscustomobject]@{ Outcome = $outcome; Steps = $results.ToArray() }
}

# ---------------------------------------------- resume after restart (RunOnce)
# HKCU RunOnce runs the command once at the next logon of this user,
# unelevated; Windows deletes the value before it runs it.

function Get-VoxaResumeCommand {
    param([Parameter(Mandatory)][string]$ScriptPath, [string[]]$ArgumentList = @())
    $command = '"{0}" -NoProfile -ExecutionPolicy Bypass -File "{1}"' -f (Get-VoxaPowerShellPath), $ScriptPath
    if ($ArgumentList.Count -gt 0) { $command = "$command $($ArgumentList -join ' ')" }
    return $command
}

function Register-VoxaResume {
    # Registers ScriptPath to run again after the next logon. Microsoft
    # documents 260 characters as the limit for a RunOnce command.
    param([Parameter(Mandatory)][string]$ScriptPath, [string[]]$ArgumentList = @('-Resume'))
    $config = Get-VoxaConfig
    $command = Get-VoxaResumeCommand -ScriptPath $ScriptPath -ArgumentList $ArgumentList
    if ($command.Length -gt 260) {
        throw "Fortsetzungsbefehl ist laenger als 260 Zeichen; bitte den Installer aus einem kuerzeren Pfad starten: $ScriptPath"
    }
    Invoke-VoxaFacade -Name 'registry.runonce.set' -Arguments @{ Name = $config.ResumeValueName; Value = $command } | Out-Null
    Write-VoxaLog -Step 'resume' -Result 'REGISTERED' -Message $command
    return $command
}

function Get-VoxaResume {
    $config = Get-VoxaConfig
    return (Invoke-VoxaFacade -Name 'registry.runonce.get' -Arguments @{ Name = $config.ResumeValueName })
}

function Unregister-VoxaResume {
    # Removes a pending resume entry; returns $true when one was there.
    $config = Get-VoxaConfig
    $existing = Get-VoxaResume
    if ($null -eq $existing) { return $false }
    Invoke-VoxaFacade -Name 'registry.runonce.remove' -Arguments @{ Name = $config.ResumeValueName } | Out-Null
    Write-VoxaLog -Step 'resume' -Result 'REMOVED' -Message $existing
    return $true
}

# ------------------------------------------------------ elevated child process
# Only what needs admin rights runs elevated: Invoke-VoxaElevated starts
# voxa-admin.ps1 with UAC, which calls one function named Invoke-VoxaAdmin*
# with the user's config (paths of the logged-on user, not of the account
# that confirmed UAC), and waits for its JSON result.

function ConvertTo-VoxaHashtable {
    param($InputObject)
    if ($null -eq $InputObject) { return $null }
    if ($InputObject -is [System.Management.Automation.PSCustomObject]) {
        $h = @{}
        foreach ($p in $InputObject.PSObject.Properties) { $h[$p.Name] = ConvertTo-VoxaHashtable $p.Value }
        return $h
    }
    if ($InputObject -is [array]) { return , @($InputObject | ForEach-Object { ConvertTo-VoxaHashtable $_ }) }
    return $InputObject
}

function ConvertTo-VoxaBase64Json {
    param($InputObject)
    $json = ConvertTo-Json -InputObject $InputObject -Depth 8 -Compress
    return [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json))
}

function ConvertFrom-VoxaBase64Json {
    param([string]$Text)
    if (-not $Text) { return @{} }
    $json = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($Text))
    return (ConvertTo-VoxaHashtable (ConvertFrom-Json -InputObject $json))
}

function Invoke-VoxaAdminAction {
    # Runs inside the elevated child. Returns Ok, Result, Error.
    param([Parameter(Mandatory)][string]$Action, [hashtable]$Arguments = @{})
    if ($Action -notmatch '^Invoke-VoxaAdmin[A-Za-z0-9]+$' -or -not (Get-Command $Action -ErrorAction SilentlyContinue)) {
        Write-VoxaLog -Step "admin:$Action" -Result 'FAILED' -Message 'unknown admin action'
        return [pscustomobject]@{ Ok = $false; Result = $null; Error = "Unknown admin action: $Action" }
    }
    Write-VoxaLog -Step "admin:$Action" -Result 'START'
    try {
        $result = & $Action -Config (Get-VoxaConfig) -Arguments $Arguments
        Write-VoxaLog -Step "admin:$Action" -Result 'OK'
        return [pscustomobject]@{ Ok = $true; Result = $result; Error = $null }
    } catch {
        Write-VoxaLog -Step "admin:$Action" -Result 'FAILED' -Message $_.Exception.Message
        return [pscustomobject]@{ Ok = $false; Result = $null; Error = $_.Exception.Message }
    }
}

function Invoke-VoxaAdminProbe {
    # Admin action without effect: reports who runs the elevated child.
    param([hashtable]$Config, [hashtable]$Arguments)
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($id)
    return @{ User = $id.Name; IsElevated = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator); Echo = $Arguments }
}

function Invoke-VoxaElevated {
    # Runs Invoke-VoxaAdmin<Name> elevated (UAC) and waits. Returns Ok,
    # Cancelled (UAC declined), ExitCode, Result (hashtable) and Error.
    param([Parameter(Mandatory)][string]$Action, [hashtable]$Arguments = @{})
    if ($script:ReadOnly) { throw "Read-only run: elevated action '$Action' is not allowed" }
    $config = Get-VoxaConfig
    if (-not (Test-Path -LiteralPath $config.DataDir)) { New-Item -ItemType Directory -Force -Path $config.DataDir | Out-Null }
    $resultPath = Join-Path $config.DataDir ("installer-elevated-{0}.json" -f [guid]::NewGuid().ToString('N'))
    $adminScript = Join-Path $PSScriptRoot 'voxa-admin.ps1'
    $argumentList = @(
        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', ('"{0}"' -f $adminScript),
        '-Action', $Action,
        '-ConfigB64', (ConvertTo-VoxaBase64Json $config),
        '-ArgumentsB64', (ConvertTo-VoxaBase64Json $Arguments),
        '-ResultPath', ('"{0}"' -f $resultPath)
    )
    Write-VoxaLog -Step "elevated:$Action" -Result 'REQUEST'
    try {
        $exitCode = Invoke-VoxaFacade -Name 'process.elevated' -Arguments @{ FilePath = (Get-VoxaPowerShellPath); ArgumentList = $argumentList }
    } catch {
        $cancelled = $false
        $inner = $_.Exception
        while ($null -ne $inner) {
            if ($inner -is [System.ComponentModel.Win32Exception] -and $inner.NativeErrorCode -eq 1223) { $cancelled = $true }
            $inner = $inner.InnerException
        }
        $result = 'FAILED'
        if ($cancelled) { $result = 'CANCELLED' }
        Write-VoxaLog -Step "elevated:$Action" -Result $result -Message $_.Exception.Message
        return [pscustomobject]@{ Ok = $false; Cancelled = $cancelled; ExitCode = $null; Result = $null; Error = $_.Exception.Message }
    }
    $payload = $null
    if (Test-Path -LiteralPath $resultPath) {
        $payload = ConvertTo-VoxaHashtable (ConvertFrom-Json -InputObject ([IO.File]::ReadAllText($resultPath)))
        Remove-Item -LiteralPath $resultPath -Force
    }
    $ok = ($exitCode -eq 0 -and $null -ne $payload -and $payload.Ok)
    $errorText = $null
    if ($null -ne $payload) { $errorText = $payload.Error }
    if ($null -eq $payload) { $errorText = "Elevated child wrote no result (exit code $exitCode)" }
    $resultValue = $null
    if ($null -ne $payload) { $resultValue = $payload.Result }
    $logResult = 'FAILED'
    if ($ok) { $logResult = 'OK' }
    Write-VoxaLog -Step "elevated:$Action" -Result $logResult -Message ("exit code $exitCode " + $errorText).Trim()
    return [pscustomobject]@{ Ok = $ok; Cancelled = $false; ExitCode = $exitCode; Result = $resultValue; Error = $errorText }
}

Export-ModuleMember -Function *-Voxa*
