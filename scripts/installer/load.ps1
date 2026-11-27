# Loads the installer modules in a fixed order. Dot-sourced by
# voxa-installer.ps1, voxa-admin.ps1 and the tests (scripts/tests).
# common.psm1 first: the other modules use its functions and register their
# facade entries with it when they load.
foreach ($voxaModule in @('common', 'preflight', 'betrieb', 'client', 'engine', 'autostart', 'installer')) {
    Import-Module (Join-Path $PSScriptRoot "$voxaModule.psm1") -Force
}
