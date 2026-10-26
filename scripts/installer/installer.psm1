# Run of the VOXA installer: mode switch, preflight, steps in fixed order,
# resume after restart. Called by voxa-installer.ps1; runs unelevated.

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# Exit codes of voxa-installer.ps1.
$script:ExitOk = 0
$script:ExitFailed = 1
$script:ExitHalted = 2
$script:ExitReboot = 3

function Get-VoxaInstallSteps {
    # Fixed order of a normal run: update preparation (P5, only on update),
    # client (P2), engine (P3), autostart (P4).
    param([Parameter(Mandatory)][hashtable]$Config, [Parameter(Mandatory)]$State)
    $steps = @()
    $steps += @(Get-VoxaUpdateSteps -Config $Config -State $State)
    $steps += @(Get-VoxaClientSteps -Config $Config -State $State)
    $steps += @(Get-VoxaEngineSteps -Config $Config -State $State)
    $steps += @(Get-VoxaAutostartSteps -Config $Config -State $State)
    return , $steps
}

function Invoke-VoxaInstaller {
    # Returns ExitCode, Mode, Halted, Findings and Steps (records of
    # Invoke-VoxaSteps). -DryRun and -Check write nothing, not even install.log.
    param(
        [switch]$DryRun,
        [switch]$Check,
        [switch]$Uninstall,
        [switch]$Resume,
        [string]$ScriptPath = ''
    )
    $mode = 'Install'
    if ($Uninstall) { $mode = 'Uninstall' }
    if ($Check) { $mode = 'Check' }
    $label = $mode
    if ($DryRun) { $label = "$mode (DryRun)" }
    $report = [pscustomobject]@{ ExitCode = $script:ExitOk; Mode = $mode; Halted = $false; Findings = @(); Steps = @() }
    if ($Check -and $Uninstall) {
        Write-VoxaStatus -Result 'FAILED' -Text '-Check und -Uninstall schliessen sich aus.'
        $report.ExitCode = $script:ExitFailed
        return $report
    }

    $config = Get-VoxaConfig
    Set-VoxaReadOnly ($DryRun -or $Check)
    try {
        Write-VoxaBanner -Mode $label
        if (Test-VoxaReadOnly) {
            Write-VoxaStatus -Result 'INFO' -Text ("Nur lesen: keine Aenderung, kein Eintrag in install.log.`n" +
                'Zum Pruefen werden andere WSL-Distributionen kurz gestartet; ihre Daten aendern sich dabei nicht.')
        }
        $identity = Invoke-VoxaFacade -Name 'identity.current'
        Write-VoxaLog -Step 'run' -Result 'START' -Message ("mode=$label resume=$([bool]$Resume) user=$($identity.User) " +
            "elevated=$($identity.IsElevated) source=$($config.SourceDir) ps=$($PSVersionTable.PSVersion)")

        # A manual start while a resume entry is pending must not run twice.
        if (-not (Test-VoxaReadOnly)) {
            if (Unregister-VoxaResume) { Write-VoxaStatus -Result 'INFO' -Text 'Ausstehende Fortsetzung nach Neustart entfernt.' }
        }

        $userProblem = Test-VoxaUserContext
        if ($null -ne $userProblem) {
            Write-VoxaStatus -Result 'HALT' -Text $userProblem
            Write-VoxaLog -Step 'preflight.user' -Result 'HALT' -Message $userProblem
            $report.Halted = $true
        }

        $findings = @(Find-VoxaPilotSetup -Config $config)
        $report.Findings = $findings
        if ($findings.Count -gt 0) {
            $message = Get-VoxaPilotMessage -Config $config -Findings $findings -NoHalt:$Check
            if ($Check) {
                Write-VoxaStatus -Result 'WARN' -Text $message
            } else {
                Write-VoxaStatus -Result 'HALT' -Text $message
                Write-VoxaLog -Step 'preflight.pilot' -Result 'HALT' -Message $message
                $report.Halted = $true
            }
        }

        # A halt stops a real run here; a dry run still lists the steps.
        if ($report.Halted -and -not $DryRun) {
            $report.ExitCode = $script:ExitHalted
            return $report
        }

        $state = Get-VoxaInstallState -Config $config
        if ($Check) {
            $report.ExitCode = [int](Invoke-VoxaCheck -Config $config -State $state)
            return $report
        }
        Write-VoxaStatus -Result 'INFO' -Text "Art des Laufs: $($state.Kind)"
        if ($Uninstall) {
            $steps = @(Get-VoxaUninstallSteps -Config $config -State $state)
        } else {
            $steps = Get-VoxaInstallSteps -Config $config -State $state
        }
        $run = Invoke-VoxaSteps -Steps $steps -Context @{ Config = $config; State = $state } -DryRun:$DryRun
        $report.Steps = $run.Steps

        if ($DryRun) {
            if ($report.Halted) {
                $report.ExitCode = $script:ExitHalted
                Write-VoxaStatus -Result 'HALT' -Text 'Ein echter Lauf wuerde vor diesen Schritten anhalten (siehe oben).'
            }
            Write-VoxaStatus -Result 'INFO' -Text 'DryRun beendet; nichts wurde geaendert.'
        } elseif ($run.Outcome -eq 'Reboot') {
            $resumeArgs = @('-Resume')
            if ($Uninstall) { $resumeArgs += '-Uninstall' }
            Register-VoxaResume -ScriptPath $ScriptPath -ArgumentList $resumeArgs | Out-Null
            Write-VoxaStatus -Result 'REBOOT' -Text ('Windows muss neu gestartet werden. Nach der Anmeldung laeuft der Installer ' +
                'von selbst weiter; den entpackten Ordner bis dahin nicht loeschen.')
            $report.ExitCode = $script:ExitReboot
        } elseif ($run.Outcome -eq 'Failed') {
            Write-VoxaStatus -Result 'FAILED' -Text "Abgebrochen. Details stehen in $($config.LogPath)."
            $report.ExitCode = $script:ExitFailed
        } else {
            Write-VoxaStatus -Result 'OK' -Text 'Fertig.'
        }
        return $report
    } catch {
        Write-VoxaStatus -Result 'FAILED' -Text $_.Exception.Message
        Write-VoxaLog -Step 'run' -Result 'FAILED' -Message $_.Exception.Message
        $report.ExitCode = $script:ExitFailed
        return $report
    } finally {
        Write-VoxaLog -Step 'run' -Result 'END' -Message "exit code $($report.ExitCode)"
        Set-VoxaReadOnly $false
    }
}

Export-ModuleMember -Function *-Voxa*
