# Engine steps (package P3): WSL2, distribution Config.DistroName, Docker
# Engine, GPU (NVIDIA Container Toolkit), Compose project, wait for health at
# Config.EngineUrl. What needs admin rights runs through Invoke-VoxaElevated
# with a function Invoke-VoxaAdmin<Name> defined in this module; WSL
# distributions belong to the user who creates them, so creating the
# distribution stays in the unelevated part.
# Placeholder until P3 replaces the body of Get-VoxaEngineSteps.

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Get-VoxaEngineSteps {
    # Returns the engine steps in order (New-VoxaStep records).
    param([Parameter(Mandatory)][hashtable]$Config, [Parameter(Mandatory)]$State)
    return @(
        New-VoxaPlaceholderStep -Name 'engine' -Title "Engine in WSL-Distribution $($Config.DistroName) bis $($Config.EngineUrl)/api/health" -Package 'P3'
    )
}

Export-ModuleMember -Function *-Voxa*
