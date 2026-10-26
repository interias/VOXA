# Autostart steps (package P4): the hidden task Config.TaskName that keeps the
# distribution running after every logon (its action contains
# "-d <Config.DistroName>", otherwise Find-VoxaPilotSetup takes it for a pilot
# task), start of that task once, wait for the engine, start the client.
# Docker starts the containers itself via systemd (restart: unless-stopped,
# set up by P3); the task only starts the distribution and keeps it awake.
# The Startup shortcut belongs to P2.

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# How long the engine may need after the task has started (WSL boot, Docker,
# containers). Tests set it to 0 for a single attempt.
$script:EngineWaitSeconds = 180
$script:EnginePollSeconds = 3

function Get-VoxaAutostartAction {
    # Action of the task: conhost --headless gives a start without a console
    # window (-Hidden of the task only hides it in the task scheduler).
    param([Parameter(Mandatory)][hashtable]$Config)
    return [pscustomobject]@{
        Execute   = Get-VoxaSystemPath 'conhost.exe'
        Arguments = "--headless wsl.exe -d $($Config.DistroName) --exec sleep infinity"
    }
}

function Test-VoxaAutostartTask {
    # $true when the task exists with exactly the action of Get-VoxaAutostartAction.
    param([Parameter(Mandatory)][hashtable]$Config)
    $task = Invoke-VoxaFacade -Name 'scheduledtask.get' -Arguments @{ TaskName = $Config.TaskName }
    if ($null -eq $task) { return $false }
    $wanted = Get-VoxaAutostartAction -Config $Config
    $actions = @($task.Actions)
    if ($actions.Count -ne 1) { return $false }
    return ($actions[0].Execute -ieq $wanted.Execute) -and ($actions[0].Arguments -ceq $wanted.Arguments)
}

function Get-VoxaEngineHealth {
    # 'Ready', 'ModelMissing' or 'Unreachable', judged like the client's tooltip
    # (engine_status.py): reachable = /api/health answers 200; degraded with a
    # reachable speaches without the model is "Modell fehlt".
    param([Parameter(Mandatory)][hashtable]$Config)
    $response = Invoke-VoxaFacade -Name 'http.get' -Arguments @{ Url = "$($Config.EngineUrl)/api/health"; TimeoutSeconds = 3 }
    if ($response.StatusCode -ne 200) { return 'Unreachable' }
    try {
        $health = $response.Body | ConvertFrom-Json
        if ($health.status -eq 'degraded' -and $null -ne $health.speaches -and
            $health.speaches.reachable -eq $true -and $health.speaches.model_available -eq $false) {
            return 'ModelMissing'
        }
    } catch { }
    return 'Ready'
}

function Test-VoxaClientRunning {
    param([Parameter(Mandatory)][hashtable]$Config)
    $running = @(Invoke-VoxaFacade -Name 'process.list' -Arguments @{ Directory = $Config.InstallDir } |
        Where-Object { $_.Name -like 'pythonw*' })
    return ($running.Count -gt 0)
}

function Get-VoxaAutostartSteps {
    # Returns the autostart steps in order (New-VoxaStep records).
    param([Parameter(Mandatory)][hashtable]$Config, [Parameter(Mandatory)]$State)
    $taskName = $Config.TaskName
    return @(
        New-VoxaStep -Name 'autostart.task' -Title "Aufgabe '$taskName' (Engine nach der Anmeldung)" `
            -Description "Aufgabe '$taskName' anlegen: bei Anmeldung startet die Distribution $($Config.DistroName) ohne Fenster und bleibt wach" `
            -Test { param($Context) Test-VoxaAutostartTask -Config $Context.Config } `
            -Apply {
                param($Context)
                $config = $Context.Config
                $action = Get-VoxaAutostartAction -Config $config
                Invoke-VoxaFacade -Name 'scheduledtask.register' -Arguments @{
                    TaskName    = $config.TaskName
                    Execute     = $action.Execute
                    Arguments   = $action.Arguments
                    Description = "Haelt die WSL-Distribution $($config.DistroName) wach, damit die VOXA-Engine nach der Anmeldung laeuft."
                    Hidden      = $true
                } | Out-Null
            }

        New-VoxaStep -Name 'autostart.taskstart' -Title "Aufgabe '$taskName' starten" -NoVerify `
            -Description "Aufgabe '$taskName' einmal starten, damit die Engine ohne neue Anmeldung laeuft" `
            -Test {
                param($Context)
                $task = Invoke-VoxaFacade -Name 'scheduledtask.get' -Arguments @{ TaskName = $Context.Config.TaskName }
                return ($null -ne $task) -and ("$($task.State)" -eq 'Running')
            } `
            -Apply {
                param($Context)
                Invoke-VoxaFacade -Name 'scheduledtask.start' -Arguments @{ TaskName = $Context.Config.TaskName } | Out-Null
            }

        New-VoxaStep -Name 'autostart.engine' -Title 'Engine erreichbar' -NoVerify `
            -Description "Warten, bis die Engine unter $($Config.EngineUrl) antwortet" `
            -Test { param($Context) (Get-VoxaEngineHealth -Config $Context.Config) -eq 'Ready' } `
            -Apply {
                param($Context)
                $config = $Context.Config
                $deadline = [DateTime]::UtcNow.AddSeconds($script:EngineWaitSeconds)
                while ($true) {
                    $health = Get-VoxaEngineHealth -Config $config
                    if ($health -eq 'Ready') { return }
                    if ([DateTime]::UtcNow -ge $deadline) { break }
                    Start-Sleep -Seconds $script:EnginePollSeconds
                }
                if ($health -eq 'ModelMissing') {
                    throw ("Die Engine unter $($config.EngineUrl) antwortet, aber das Sprachmodell fehlt noch. " +
                        'Der Client wurde nicht gestartet. Mit -Check pruefen und den Installer dann erneut starten.')
                }
                throw ("Die Engine unter $($config.EngineUrl) ist nicht erreichbar. Der Client wurde nicht gestartet. " +
                    'Mit -Check pruefen und den Installer dann erneut starten.')
            }

        New-VoxaStep -Name 'autostart.client' -Title 'VOXA-Client starten' `
            -Description "VOXA-Client aus $($Config.InstallDir) starten" `
            -Test { param($Context) Test-VoxaClientRunning -Config $Context.Config } `
            -Apply {
                param($Context)
                $config = $Context.Config
                Invoke-VoxaFacade -Name 'process.start' -Arguments @{
                    FilePath         = Join-Path $config.InstallDir '.venv\Scripts\pythonw.exe'
                    ArgumentList     = @('-m', 'voxa_client')
                    WorkingDirectory = Join-Path $config.InstallDir 'client'   # voxa_client is not installed, it is found from here
                    WindowStyle      = 'Normal'
                } | Out-Null
                Write-VoxaStatus -Result 'OK' -Text 'Fertig: Engine erreichbar, Client gestartet. Der Tray-Tooltip zeigt "VOXA - Engine erreichbar".'
            }
    )
}

Export-ModuleMember -Function *-Voxa*
