# Autostart steps (package P4): task Config.TaskName that keeps the
# distribution running after logon (its action must contain
# "-d <Config.DistroName>", otherwise Find-VoxaPilotSetup takes it for a pilot
# task), Startup shortcut Config.ShortcutName into Config.InstallDir, start
# the client.
# Placeholder until P4 replaces the body of Get-VoxaAutostartSteps.

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Get-VoxaAutostartSteps {
    # Returns the autostart steps in order (New-VoxaStep records).
    param([Parameter(Mandatory)][hashtable]$Config, [Parameter(Mandatory)]$State)
    return @(
        New-VoxaPlaceholderStep -Name 'autostart' -Title "Aufgabe '$($Config.TaskName)', Autostart und Client-Start" -Package 'P4'
    )
}

Export-ModuleMember -Function *-Voxa*
