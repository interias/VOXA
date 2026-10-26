# Operation (package P5): detect an existing installation (new or update),
# update, uninstall, check.
# Placeholders until P5 replaces the function bodies; signatures are fixed.

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Get-VoxaInstallState {
    # Read-only. Kind is 'Install' (nothing installed yet) or 'Update'.
    # Placeholder: only looks whether the install folder exists.
    param([Parameter(Mandatory)][hashtable]$Config)
    $kind = 'Install'
    if (Test-Path -LiteralPath $Config.InstallDir) { $kind = 'Update' }
    return [pscustomobject]@{ Kind = $kind }
}

function Get-VoxaUpdateSteps {
    # Steps that run before the client steps when State.Kind is 'Update'.
    param([Parameter(Mandatory)][hashtable]$Config, [Parameter(Mandatory)]$State)
    if ($State.Kind -ne 'Update') { return @() }
    return @(
        New-VoxaPlaceholderStep -Name 'betrieb.update' -Title 'Bestehende Installation fuer die Aktualisierung vorbereiten' -Package 'P5'
    )
}

function Get-VoxaUninstallSteps {
    # Steps of -Uninstall in order.
    param([Parameter(Mandatory)][hashtable]$Config, [Parameter(Mandatory)]$State)
    return @(
        New-VoxaPlaceholderStep -Name 'betrieb.uninstall' -Title 'VOXA entfernen' -Package 'P5'
    )
}

function Invoke-VoxaCheck {
    # -Check: read-only report on the console; returns the exit code
    # (0 everything fine, 1 something is missing or broken).
    param([Parameter(Mandatory)][hashtable]$Config, [Parameter(Mandatory)]$State)
    Write-VoxaStatus -Result 'INFO' -Text 'Pruefung (Platzhalter P5, noch ohne Wirkung)'
    return 0
}

Export-ModuleMember -Function *-Voxa*
