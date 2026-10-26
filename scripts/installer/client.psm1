# Client steps (package P2): copy the client to Config.InstallDir, create
# .venv, install client requirements, build VoxaCapture.exe with csc.exe,
# start menu shortcut. Runs as the logged-on user, never elevated.
# Placeholder until P2 replaces the body of Get-VoxaClientSteps.

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Get-VoxaClientSteps {
    # Returns the client steps in order (New-VoxaStep records).
    param([Parameter(Mandatory)][hashtable]$Config, [Parameter(Mandatory)]$State)
    return @(
        New-VoxaPlaceholderStep -Name 'client' -Title "Client nach $($Config.InstallDir) einrichten" -Package 'P2'
    )
}

Export-ModuleMember -Function *-Voxa*
