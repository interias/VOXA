<#
.SYNOPSIS
  VOXA developer setup: Python venv, dependencies, .env bootstrap, ffmpeg setup.

.DESCRIPTION
  Resolves the repository root from this script location, verifies Python 3.11+,
  creates .venv when missing, installs requirements.txt, ensures .env exists from
  .env.example, ensures ffmpeg is available, and writes a working DICTATE_FFMPEG
  value into .env when the value is missing, empty, or invalid. Use -DryRun to
  preview actions without changing the machine (checks still run).

.PARAMETER DryRun
  Print planned actions only; do not create venv, run pip, copy .env, winget, or edit .env.

.PARAMETER InstallFfmpeg
  Deprecated compatibility switch. ffmpeg is installed automatically via winget when missing.

.PARAMETER ForceRecreateVenv
  Remove and recreate .venv (destructive). Ignored in -DryRun.

.PARAMETER VerbosePip
  Show full pip download/install output. Default is quiet pip (-q).

.EXAMPLE
  .\scripts\install-voxa.ps1 -DryRun

.EXAMPLE
  .\scripts\install-voxa.ps1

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

function Read-DotEnvValue {
    param(
        [string]$Path,
        [string]$Name
    )
    if (-not (Test-Path $Path)) { return $null }
    $escapedName = [regex]::Escape($Name)
    foreach ($line in Get-Content -LiteralPath $Path) {
        if ($line -match "^\s*$escapedName\s*=(.*)$") {
            $value = $Matches[1].Trim()
            if (
                ($value.StartsWith('"') -and $value.EndsWith('"')) -or
                ($value.StartsWith("'") -and $value.EndsWith("'"))
            ) {
                return $value.Substring(1, $value.Length - 2)
            }
            return $value
        }
    }
    return $null
}

function Set-DotEnvValue {
    param(
        [string]$Path,
        [string]$Name,
        [string]$Value
    )
    $escapedName = [regex]::Escape($Name)
    $replacement = "$Name=$Value"
    $lines = @()
    $updated = $false
    if (Test-Path $Path) {
        foreach ($line in Get-Content -LiteralPath $Path) {
            if ($line -match "^\s*$escapedName\s*=") {
                $lines += $replacement
                $updated = $true
            } else {
                $lines += $line
            }
        }
    }
    if (-not $updated) {
        if ($lines.Count -gt 0 -and $lines[$lines.Count - 1].Trim() -ne '') {
            $lines += ''
        }
        $lines += $replacement
    }
    Set-Content -LiteralPath $Path -Value $lines -Encoding UTF8
}

function Test-FfmpegExecutable {
    param([string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path)) {
        return @{ Ok = $false; Path = $null; VersionLine = $null; Source = $null }
    }
    $expandedPath = [Environment]::ExpandEnvironmentVariables($Path)
    if (-not (Test-Path -LiteralPath $expandedPath -PathType Leaf)) {
        return @{ Ok = $false; Path = $expandedPath; VersionLine = $null; Source = 'configured' }
    }
    try {
        $line = (& $expandedPath -version 2>&1 | Select-Object -First 1)
        if ($LASTEXITCODE -ne 0) {
            return @{ Ok = $false; Path = $expandedPath; VersionLine = $null; Source = 'configured' }
        }
        return @{ Ok = $true; Path = $expandedPath; VersionLine = [string]$line; Source = 'configured' }
    } catch {
        return @{ Ok = $false; Path = $expandedPath; VersionLine = $null; Source = 'configured' }
    }
}

function Find-WingetFfmpegExecutable {
    if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) { return $null }
    $packageRoot = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages'
    if (-not (Test-Path $packageRoot)) { return $null }
    $packages = Get-ChildItem -LiteralPath $packageRoot -Directory -Filter 'Gyan.FFmpeg*' -ErrorAction SilentlyContinue
    foreach ($package in $packages) {
        $ffmpeg = Get-ChildItem -LiteralPath $package.FullName -Recurse -Filter 'ffmpeg.exe' -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -match '\\bin\\ffmpeg\.exe$' } |
            Select-Object -First 1
        if ($ffmpeg) { return $ffmpeg.FullName }
    }
    return $null
}

function Resolve-Ffmpeg {
    param([string]$ConfiguredPath)

    $configured = Test-FfmpegExecutable $ConfiguredPath
    if ($configured.Ok) {
        return $configured
    }

    try {
        $ff = Get-Command ffmpeg -ErrorAction Stop
        $line = (& ffmpeg -version 2>&1 | Select-Object -First 1)
        return @{ Ok = $true; Path = $ff.Source; VersionLine = [string]$line; Source = 'PATH' }
    } catch {
        $wingetFfmpeg = Find-WingetFfmpegExecutable
        if ($wingetFfmpeg) {
            $fromWinget = Test-FfmpegExecutable $wingetFfmpeg
            if ($fromWinget.Ok) {
                $fromWinget['Source'] = 'WinGet package'
                return $fromWinget
            }
        }
        return @{ Ok = $false; Path = $null; VersionLine = $null; Source = $null }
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
    Write-Info 'Would set DICTATE_FFMPEG after the ffmpeg check.'
} else {
    Copy-Item -LiteralPath $EnvExample -Destination $EnvFile
    Write-Ok 'Created .env from .env.example.'
}

# --- ffmpeg ---
Write-Step 'ffmpeg'
$envFfmpeg = Read-DotEnvValue -Path $EnvFile -Name 'DICTATE_FFMPEG'
$ff = Resolve-Ffmpeg -ConfiguredPath $envFfmpeg
$wingetLine = 'winget install --id Gyan.FFmpeg -e --accept-package-agreements --accept-source-agreements'
if ($ff.Ok) {
    Write-Ok "Found via $($ff.Source): $($ff.Path)"
    Write-Info $ff.VersionLine
} else {
    Write-Warn 'ffmpeg not found in .env, PATH, or known WinGet package locations.'
    if ($DryRun) {
        Write-Info "Would install ffmpeg with: $wingetLine"
        Write-Info 'Would set DICTATE_FFMPEG in .env after installation.'
    } else {
        if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
            Write-Fail 'winget not on PATH. Install ffmpeg manually or set DICTATE_FFMPEG in .env.'
            exit 1
        }
        Write-Info 'Installing ffmpeg with winget ...'
        try {
            winget install --id Gyan.FFmpeg -e --accept-package-agreements --accept-source-agreements
        } catch {
            Write-Fail "winget failed: $_"
            exit 1
        }
        if ($LASTEXITCODE -ne 0) {
            Write-Fail "winget failed with exit code $LASTEXITCODE."
            exit $LASTEXITCODE
        }
        $ff = Resolve-Ffmpeg -ConfiguredPath $null
        if ($ff.Ok) {
            Write-Ok "ffmpeg installed: $($ff.Path)"
            Write-Info $ff.VersionLine
        } else {
            Write-Fail 'ffmpeg still not found after winget. Open a new terminal, verify install, or set DICTATE_FFMPEG in .env.'
            exit 1
        }
    }
}

if ($ff.Ok) {
    $envAlreadyVerified = ($ff.Source -eq 'configured')
    if ($DryRun) {
        if ([string]::IsNullOrWhiteSpace($envFfmpeg)) {
            Write-Info "Would set DICTATE_FFMPEG=$($ff.Path) in .env."
        } elseif ($envAlreadyVerified) {
            Write-Ok 'DICTATE_FFMPEG in .env already points to a working ffmpeg.'
        } else {
            $configured = Test-FfmpegExecutable $envFfmpeg
            if ($configured.Ok) {
                Write-Ok 'DICTATE_FFMPEG in .env already points to a working ffmpeg.'
            } else {
                Write-Info "Would replace invalid DICTATE_FFMPEG with: $($ff.Path)"
            }
        }
    } else {
        if (-not (Test-Path $EnvFile)) {
            Write-Fail "Cannot set DICTATE_FFMPEG because .env does not exist: $EnvFile"
            exit 1
        }
        if ($envAlreadyVerified) {
            Write-Ok "DICTATE_FFMPEG verified in .env: $($ff.Path)"
        } else {
            $configured = Test-FfmpegExecutable $envFfmpeg
            if ($configured.Ok) {
                Write-Ok "DICTATE_FFMPEG verified in .env: $($configured.Path)"
            } else {
                Set-DotEnvValue -Path $EnvFile -Name 'DICTATE_FFMPEG' -Value $ff.Path
                $configured = Test-FfmpegExecutable (Read-DotEnvValue -Path $EnvFile -Name 'DICTATE_FFMPEG')
                if (-not $configured.Ok) {
                    Write-Fail 'Failed to write a working DICTATE_FFMPEG value to .env.'
                    exit 1
                }
                Write-Ok "Set DICTATE_FFMPEG in .env: $($configured.Path)"
            }
        }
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
