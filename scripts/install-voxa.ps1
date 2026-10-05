<#
.SYNOPSIS
  VOXA client setup: Python venv, client dependencies, capture helper build.

.DESCRIPTION
  Resolves the repository root from this script location, verifies Python 3.12+,
  creates .venv when missing, installs client\requirements.txt, checks for
  .NET Framework 4.8 and builds the capture helper client\capture\bin\VoxaCapture.exe
  with client\capture\build.ps1. With -Autostart it also places a shortcut in the
  user's Startup folder that runs "pythonw -m voxa_client" in client\.
  The engine is not set up here; see docs\setup-wsl2.md.
  Use -DryRun to preview actions without changing the machine (checks still run).

.PARAMETER DryRun
  Print planned actions only; do not create venv, run pip, build, or create shortcuts.

.PARAMETER ForceRecreateVenv
  Remove and recreate .venv (destructive). Ignored in -DryRun.

.PARAMETER VerbosePip
  Show full pip download/install output. Default is quiet pip (-q).

.PARAMETER Autostart
  Create a shortcut in the user's Startup folder that starts the client at logon.

.EXAMPLE
  .\scripts\install-voxa.ps1 -DryRun

.EXAMPLE
  .\scripts\install-voxa.ps1 -Autostart

#>
[CmdletBinding()]
param(
    [switch]$DryRun,
    [switch]$ForceRecreateVenv,
    [switch]$VerbosePip,
    [switch]$Autostart
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = (Resolve-Path (Join-Path $ScriptDir '..')).Path
$VenvPath = Join-Path $RepoRoot '.venv'
$ClientDir = Join-Path $RepoRoot 'client'
$ReqFile = Join-Path $ClientDir 'requirements.txt'
$BuildScript = Join-Path $ClientDir 'capture\build.ps1'
$HelperExe = Join-Path $ClientDir 'capture\bin\VoxaCapture.exe'

$MinPython = [version]'3.12.0'
# Release value of .NET Framework 4.8 (registry NDP\v4\Full).
$MinNetFxRelease = 528040

function Write-VoxaBanner {
    param([switch]$DryRun)
    $mode = if ($DryRun) { 'DRY RUN' } else { 'LIVE' }
    Write-Host ''
    Write-Host '  __   _____  __   __   _____   ' -ForegroundColor Cyan
    Write-Host '  \ \ / / _ \ \ \ / /  / ____|  ' -ForegroundColor Cyan
    Write-Host '   \ V / |_| | \ V /  | (___    ' -ForegroundColor Cyan
    Write-Host '    > < \__, |  > <    \___ \   ' -ForegroundColor Cyan
    Write-Host '   / . \  / /  / . \   ____) |  ' -ForegroundColor Cyan
    Write-Host '  /_/ \_\/_/  /_/ \_\ |_____/   ' -ForegroundColor Cyan
    Write-Host ''
    Write-Host "  Client setup  $mode" -ForegroundColor $(if ($DryRun) { 'Yellow' } else { 'Green' })
    Write-Host "  Repo          $RepoRoot" -ForegroundColor DarkGray
    Write-Host ''
}

function Write-Step {
    param([string]$Title)
    Write-Host ''
    Write-Host "  > $Title" -ForegroundColor Cyan
    Write-Host ("  " + ('-' * [Math]::Min(58, [Math]::Max(20, $Title.Length + 4)))) -ForegroundColor DarkGray
}

function Write-Ok { param([string]$Message) Write-Host "    [OK] $Message" -ForegroundColor Green }
function Write-Warn { param([string]$Message) Write-Host "    ! $Message" -ForegroundColor Yellow }
function Write-Info { param([string]$Message) Write-Host "    - $Message" -ForegroundColor DarkGray }
function Write-Fail { param([string]$Message) Write-Host "    [FAIL] $Message" -ForegroundColor Red }

function Parse-PythonVersionLine {
    param([string]$Text)
    $m = [regex]::Match($Text, '(\d+)\.(\d+)\.(\d+)')
    if (-not $m.Success) { return $null }
    return [version]"$($m.Groups[1].Value).$($m.Groups[2].Value).$($m.Groups[3].Value)"
}

function Resolve-PythonCommand {
    $tries = @(
        @{ ExeName = 'python'; PrefixArgs = @() },
        @{ ExeName = 'py'; PrefixArgs = @('-3.12') },
        @{ ExeName = 'py'; PrefixArgs = @('-3') }
    )
    foreach ($t in $tries) {
        try {
            $cmd = Get-Command $t.ExeName -ErrorAction Stop
            $verLine = & $cmd.Source @($t.PrefixArgs + @('--version')) 2>&1 | Out-String
            if ($LASTEXITCODE -ne 0 -and $null -ne $LASTEXITCODE) { continue }
            $v = Parse-PythonVersionLine $verLine
            if (-not $v -or $v -lt $MinPython) { continue }
            $firstLine = ($verLine.Trim() -split "`n")[0].Trim()
            return @{
                Command = $cmd.Source
                PrefixArgs = $t.PrefixArgs
                Version = $v
                Display = $firstLine
            }
        } catch {
            continue
        }
    }
    return $null
}

function Get-NetFxRelease {
    try {
        $key = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full' -ErrorAction Stop
        return [int]$key.Release
    } catch {
        return $null
    }
}

Write-VoxaBanner -DryRun:$DryRun

# --- Python ---
Write-Step 'Python 3.12+'
$py = Resolve-PythonCommand
if (-not $py) {
    Write-Fail "No Python $($MinPython) or newer found (tried: python, py -3.12, py -3)."
    Write-Info 'Install Python 3.12+ from https://www.python.org/downloads/windows/ and re-run.'
    exit 1
}
Write-Ok "Found $($py.Display)"
Write-Info "Interpreter: $($py.Command)"

# --- venv ---
Write-Step 'Virtual environment (.venv)'
if ($ForceRecreateVenv -and -not $DryRun) {
    if (Test-Path $VenvPath) {
        Write-Warn "Removing existing .venv (ForceRecreateVenv)."
        Remove-Item -LiteralPath $VenvPath -Recurse -Force
    }
}

$venvPython = Join-Path $VenvPath 'Scripts\python.exe'
$venvPythonw = Join-Path $VenvPath 'Scripts\pythonw.exe'

if (Test-Path $venvPython) {
    $venvVersion = Parse-PythonVersionLine (& $venvPython --version 2>&1 | Out-String)
    if (-not $venvVersion -or $venvVersion -lt $MinPython) {
        Write-Fail "Existing .venv uses Python $venvVersion; the client needs $($MinPython) or newer."
        Write-Info 'Re-run with -ForceRecreateVenv to rebuild it.'
        exit 1
    }
    Write-Ok ".venv already exists (Python $venvVersion)."
} elseif ($DryRun) {
    Write-Info "Would create: $VenvPath"
    $venvCmd = if ($py.PrefixArgs.Count -gt 0) {
        "& `"$($py.Command)`" $($py.PrefixArgs -join ' ') -m venv .venv"
    } else {
        "& `"$($py.Command)`" -m venv .venv"
    }
    Write-Info "Would run: $venvCmd"
} else {
    Write-Info "Creating venv at $VenvPath ..."
    & $py.Command @($py.PrefixArgs + @('-m', 'venv', $VenvPath))
    if (-not (Test-Path $venvPython)) {
        Write-Fail 'venv creation failed (python.exe missing under .venv\Scripts).'
        exit 1
    }
    Write-Ok 'Created .venv.'
}

# --- requirements ---
Write-Step 'Client dependencies (client\requirements.txt)'
if (-not (Test-Path $ReqFile)) {
    Write-Fail "Missing file: $ReqFile"
    exit 1
}

if ($DryRun) {
    Write-Info "Would upgrade pip, then install from: $ReqFile"
    $pipFlags = if ($VerbosePip) { '-r client\requirements.txt' } else { '-q --disable-pip-version-check -r client\requirements.txt' }
    Write-Info "Would run: .venv\Scripts\python.exe -m pip install $pipFlags"
} else {
    Write-Info 'Upgrading pip ...'
    & $venvPython -m pip install -q --disable-pip-version-check --upgrade pip
    if ($LASTEXITCODE -ne 0) {
        Write-Fail 'pip upgrade failed.'
        exit 1
    }
    Write-Info 'Installing client requirements ...'
    $pipArgs = @('install', '--disable-pip-version-check', '-r', $ReqFile)
    if (-not $VerbosePip) { $pipArgs = @('install', '-q', '--disable-pip-version-check', '-r', $ReqFile) }
    & $venvPython -m pip @pipArgs
    if ($LASTEXITCODE -ne 0) {
        Write-Fail 'pip install failed.'
        exit 1
    }
    Write-Ok 'client\requirements.txt installed.'
}

# --- capture helper ---
Write-Step 'Capture helper (VoxaCapture.exe)'
$netFx = Get-NetFxRelease
if ($null -eq $netFx -or $netFx -lt $MinNetFxRelease) {
    Write-Fail '.NET Framework 4.8 not found (registry NDP\v4\Full, Release >= 528040).'
    Write-Info 'It ships with Windows 10 1903+ and Windows 11; without it no Besprechung can be recorded.'
    exit 1
}
Write-Ok ".NET Framework 4.8 present (Release $netFx)."
if (-not (Test-Path $BuildScript)) {
    Write-Fail "Missing file: $BuildScript"
    exit 1
}
if ($DryRun) {
    Write-Info 'Would run: powershell -NoProfile -ExecutionPolicy Bypass -File client\capture\build.ps1'
    Write-Info "Would produce: $HelperExe"
} else {
    Write-Info 'Building with csc.exe ...'
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $BuildScript | Out-Null
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $HelperExe)) {
        Write-Fail "Helper build failed (exit code $LASTEXITCODE). Run client\capture\build.ps1 directly to see the compiler output."
        exit 1
    }
    Write-Ok "Built $HelperExe"
}

# --- autostart ---
if ($Autostart) {
    Write-Step 'Autostart shortcut'
    $startupDir = [Environment]::GetFolderPath('Startup')
    $shortcutPath = Join-Path $startupDir 'VOXA.lnk'
    if ($DryRun) {
        Write-Info "Would create: $shortcutPath"
        Write-Info "Target: $venvPythonw -m voxa_client (working directory: $ClientDir)"
    } else {
        $shell = New-Object -ComObject WScript.Shell
        $shortcut = $shell.CreateShortcut($shortcutPath)
        $shortcut.TargetPath = $venvPythonw
        $shortcut.Arguments = '-m voxa_client'
        $shortcut.WorkingDirectory = $ClientDir
        $shortcut.Description = 'VOXA client'
        $shortcut.Save()
        Write-Ok "Created $shortcutPath"
    }
}

# --- summary ---
Write-Step 'Next steps'
if ($DryRun) {
    Write-Info 'Dry run complete; no changes were made.'
    Write-Info 'Run without -DryRun to apply: venv, pip, helper build.'
} else {
    Write-Ok 'Client setup finished.'
    Write-Info 'Start VOXA:     cd client; ..\.venv\Scripts\pythonw.exe -m voxa_client'
    Write-Info 'Engine:         docs\setup-wsl2.md (expected at http://127.0.0.1:8080)'
}
Write-Host ''
