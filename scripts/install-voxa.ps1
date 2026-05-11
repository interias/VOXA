<#
.SYNOPSIS
  VOXA developer setup: Python venv, dependencies, optional .env bootstrap, ffmpeg checks.

.DESCRIPTION
  Resolves the repository root from this script location, verifies Python 3.11+,
  creates .venv when missing, installs requirements.txt, ensures .env exists from
  .env.example, and checks ffmpeg. Use -DryRun to preview actions without changing
  the machine (checks still run). Use -InstallFfmpeg to attempt a silent winget
  install when ffmpeg is missing (not implied by -DryRun).

.PARAMETER DryRun
  Print planned actions only; do not create venv, run pip, copy .env, or winget.

.PARAMETER InstallFfmpeg
  If ffmpeg is not on PATH, run: winget install --id Gyan.FFmpeg -e --accept-package-agreements --accept-source-agreements
  Ignored when -DryRun is set (dry run only shows the command).

.PARAMETER ForceRecreateVenv
  Remove and recreate .venv (destructive). Ignored in -DryRun.

.PARAMETER VerbosePip
  Show full pip download/install output. Default is quiet pip (-q).

.EXAMPLE
  .\scripts\install-voxa.ps1 -DryRun

.EXAMPLE
  .\scripts\install-voxa.ps1

.EXAMPLE
  .\scripts\install-voxa.ps1 -InstallFfmpeg
#>
[CmdletBinding()]
param(
    [switch]$DryRun,
    [switch]$InstallFfmpeg,
    [switch]$ForceRecreateVenv,
    [switch]$VerbosePip
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = (Resolve-Path (Join-Path $ScriptDir '..')).Path
$VenvPath = Join-Path $RepoRoot '.venv'
$ReqFile = Join-Path $RepoRoot 'requirements.txt'
$EnvExample = Join-Path $RepoRoot '.env.example'
$EnvFile = Join-Path $RepoRoot '.env'

$MinPython = [version]'3.11.0'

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
    Write-Host "  Setup  $mode" -ForegroundColor $(if ($DryRun) { 'Yellow' } else { 'Green' })
    Write-Host "  Repo   $RepoRoot" -ForegroundColor DarkGray
    Write-Host ''
}

function Write-Step {
    param([string]$Title)
    Write-Host ''
    Write-Host "  ▶ $Title" -ForegroundColor Cyan
    Write-Host ("  " + ('─' * [Math]::Min(58, [Math]::Max(20, $Title.Length + 4)))) -ForegroundColor DarkGray
}

function Write-Ok { param([string]$Message) Write-Host "    ✓ $Message" -ForegroundColor Green }
function Write-Warn { param([string]$Message) Write-Host "    ! $Message" -ForegroundColor Yellow }
function Write-Info { param([string]$Message) Write-Host "    · $Message" -ForegroundColor DarkGray }
function Write-Fail { param([string]$Message) Write-Host "    ✗ $Message" -ForegroundColor Red }

function Parse-PythonVersionLine {
    param([string]$Text)
    $m = [regex]::Match($Text, '(\d+)\.(\d+)\.(\d+)')
    if (-not $m.Success) { return $null }
    return [version]"$($m.Groups[1].Value).$($m.Groups[2].Value).$($m.Groups[3].Value)"
}

function Resolve-PythonCommand {
    $tries = @(
        @{ ExeName = 'python'; PrefixArgs = @() },
        @{ ExeName = 'py'; PrefixArgs = @('-3.11') },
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

function Test-FfmpegOnPath {
    try {
        $ff = Get-Command ffmpeg -ErrorAction Stop
        $line = (& ffmpeg -version 2>&1 | Select-Object -First 1)
        return @{ Ok = $true; Path = $ff.Source; VersionLine = [string]$line }
    } catch {
        return @{ Ok = $false; Path = $null; VersionLine = $null }
    }
}

Write-VoxaBanner -DryRun:$DryRun

# --- Python ---
Write-Step 'Python 3.11+'
$py = Resolve-PythonCommand
if (-not $py) {
    Write-Fail "No Python $($MinPython) or newer found (tried: python, py -3.11, py -3)."
    Write-Info 'Install Python 3.11+ from https://www.python.org/downloads/windows/ and re-run.'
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
$venvPip = Join-Path $VenvPath 'Scripts\pip.exe'

if (Test-Path $venvPython) {
    Write-Ok '.venv already exists.'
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
Write-Step 'Python dependencies (requirements.txt)'
if (-not (Test-Path $ReqFile)) {
    Write-Fail "Missing file: $ReqFile"
    exit 1
}

if ($DryRun) {
    Write-Info "Would upgrade pip, then install from: $ReqFile"
    $pipFlags = if ($VerbosePip) { '-r requirements.txt' } else { '-q --disable-pip-version-check -r requirements.txt' }
    Write-Info "Would run: .venv\Scripts\python.exe -m pip install $pipFlags"
} else {
    if (-not (Test-Path $venvPip)) {
        Write-Fail '.venv\Scripts\pip.exe not found; cannot install requirements.'
        exit 1
    }
    Write-Info 'Upgrading pip ...'
    & $venvPython -m pip install -q --disable-pip-version-check --upgrade pip
    if ($LASTEXITCODE -ne 0) {
        Write-Fail 'pip upgrade failed.'
        exit 1
    }
    Write-Info 'Installing requirements (this may take a while) ...'
    $pipArgs = @('install', '--disable-pip-version-check', '-r', $ReqFile)
    if (-not $VerbosePip) { $pipArgs = @('install', '-q', '--disable-pip-version-check', '-r', $ReqFile) }
    & $venvPython -m pip @pipArgs
    if ($LASTEXITCODE -ne 0) {
        Write-Fail 'pip install failed.'
        exit 1
    }
    Write-Ok 'requirements.txt installed.'
}

# --- .env ---
Write-Step 'Environment file (.env)'
if (Test-Path $EnvFile) {
    Write-Ok ".env already present: $EnvFile"
} elseif (-not (Test-Path $EnvExample)) {
    Write-Warn ".env missing and no .env.example at: $EnvExample"
} elseif ($DryRun) {
    Write-Info "Would copy: $EnvExample -> $EnvFile"
    Write-Info 'Edit DICTATE_AUDIO_DEVICE, DICTATE_FFMPEG, and other keys after copy.'
} else {
    Copy-Item -LiteralPath $EnvExample -Destination $EnvFile
    Write-Ok 'Created .env from .env.example; adjust paths for your machine.'
}

# --- ffmpeg ---
Write-Step 'ffmpeg'
$ff = Test-FfmpegOnPath
if ($ff.Ok) {
    Write-Ok "On PATH: $($ff.Path)"
    Write-Info $ff.VersionLine
} else {
    Write-Warn 'ffmpeg not found on PATH.'
    $wingetLine = 'winget install --id Gyan.FFmpeg -e --accept-package-agreements --accept-source-agreements'
    if ($DryRun) {
        Write-Info "Would optionally run (with -InstallFfmpeg): $wingetLine"
        Write-Info 'Or install ffmpeg manually and/or set DICTATE_FFMPEG in .env.'
    } elseif ($InstallFfmpeg) {
        if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
            Write-Fail 'winget not on PATH. Install ffmpeg manually or set DICTATE_FFMPEG in .env.'
            exit 1
        }
        Write-Info 'Running winget (silent) ...'
        try {
            winget install --id Gyan.FFmpeg -e --accept-package-agreements --accept-source-agreements
        } catch {
            Write-Fail "winget failed: $_"
            exit 1
        }
        $ff2 = Test-FfmpegOnPath
        if ($ff2.Ok) {
            Write-Ok "ffmpeg now on PATH: $($ff2.Path)"
        } else {
            Write-Fail 'ffmpeg still not on PATH after winget. Open a new terminal, verify install, or set DICTATE_FFMPEG in .env.'
            exit 1
        }
    } else {
        Write-Info "Re-run with -InstallFfmpeg to try winget, or install manually."
        Write-Info "Example: $wingetLine"
    }
}

# --- summary ---
Write-Step 'Next steps'
if ($DryRun) {
    Write-Info 'Dry run complete; no changes were made.'
    Write-Info 'Run without -DryRun to apply: venv, pip, .env copy.'
} else {
    Write-Ok 'Setup finished.'
    $pyRel = '.\.venv\Scripts\python.exe'
    Write-Info "Activate venv:  .\.venv\Scripts\Activate.ps1"
    Write-Info "Start VOXA:     $pyRel -m app.main"
    Write-Info "Run tests:      $pyRel -m pytest tests"
}
Write-Host ''
