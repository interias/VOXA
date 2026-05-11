<#
.SYNOPSIS
  Validate the VOXA installer locally before using it elsewhere.

.DESCRIPTION
  Parses scripts/install-voxa.ps1 with PowerShell's parser, optionally runs
  PSScriptAnalyzer when it is installed, then executes the installer in -DryRun
  mode in a fresh PowerShell process. The script exits non-zero on validation
  errors so it can be used locally or optional automation.

.PARAMETER InstallerPath
  Path to the installer script to validate. Defaults to install-voxa.ps1 next to
  this validator.

.PARAMETER SkipDryRun
  Only run parser/static checks; do not invoke the installer -DryRun.

.EXAMPLE
  .\scripts\validate-install-voxa.ps1

.EXAMPLE
  .\scripts\validate-install-voxa.ps1 -SkipDryRun
#>
[CmdletBinding()]
param(
    [string]$InstallerPath,
    [switch]$SkipDryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

function Write-Step {
    param([string]$Message)
    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Write-Ok {
    param([string]$Message)
    Write-Host "OK: $Message" -ForegroundColor Green
}

function Write-Info {
    param([string]$Message)
    Write-Host "INFO: $Message" -ForegroundColor DarkGray
}

function Write-Fail {
    param([string]$Message)
    Write-Host "ERROR: $Message" -ForegroundColor Red
}

function Get-CurrentPowerShellPath {
    $currentProcess = Get-Process -Id $PID
    if ($currentProcess.Path) {
        return $currentProcess.Path
    }

    $pwsh = Get-Command pwsh -ErrorAction SilentlyContinue
    if ($pwsh) {
        return $pwsh.Source
    }

    return (Get-Command powershell -ErrorAction Stop).Source
}

if ([string]::IsNullOrWhiteSpace($InstallerPath)) {
    $InstallerPath = Join-Path $PSScriptRoot 'install-voxa.ps1'
}

try {
    $resolvedInstallerPath = (Resolve-Path -LiteralPath $InstallerPath).Path
} catch {
    Write-Fail "Installer not found: $InstallerPath"
    exit 1
}

Write-Step 'PowerShell parse check'
$tokens = $null
$parseErrors = $null
[void][System.Management.Automation.Language.Parser]::ParseFile(
    $resolvedInstallerPath,
    [ref]$tokens,
    [ref]$parseErrors
)

if ($parseErrors.Count -gt 0) {
    foreach ($parseError in $parseErrors) {
        $location = "{0}:{1}" -f $parseError.Extent.StartLineNumber, $parseError.Extent.StartColumnNumber
        Write-Fail "$location $($parseError.Message)"
    }
    exit 1
}
Write-Ok "No parser errors in $resolvedInstallerPath"

Write-Step 'Optional PSScriptAnalyzer check'
$scriptAnalyzer = Get-Command Invoke-ScriptAnalyzer -ErrorAction SilentlyContinue
if ($scriptAnalyzer) {
    $analysisResults = Invoke-ScriptAnalyzer -Path $resolvedInstallerPath -Severity Error
    if ($analysisResults.Count -gt 0) {
        foreach ($result in $analysisResults) {
            $location = "{0}:{1}" -f $result.Line, $result.Column
            Write-Fail "$location [$($result.RuleName)] $($result.Message)"
        }
        exit 1
    }
    Write-Ok 'No PSScriptAnalyzer errors.'
} else {
    Write-Info 'PSScriptAnalyzer is not installed; skipping optional static lint.'
}

if ($SkipDryRun) {
    Write-Info 'Skipping installer dry run because -SkipDryRun was supplied.'
    exit 0
}

Write-Step 'Installer dry run'
$powerShellPath = Get-CurrentPowerShellPath
$powerShellArgs = @(
    '-NoLogo',
    '-NoProfile',
    '-NonInteractive',
    '-ExecutionPolicy',
    'Bypass',
    '-File',
    $resolvedInstallerPath,
    '-DryRun'
)

Write-Info "Running: $powerShellPath $($powerShellArgs -join ' ')"
& $powerShellPath @powerShellArgs
if ($LASTEXITCODE -ne 0) {
    Write-Fail "Installer dry run failed with exit code $LASTEXITCODE."
    exit $LASTEXITCODE
}

Write-Ok 'Installer validation completed.'
