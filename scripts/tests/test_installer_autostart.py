"""Tests for the autostart steps (P4): task "VOXA Engine", its start, the wait
for the engine and the start of the client. Run against fakes
(installer_harness.py): no task scheduler, no WSL, no real client.
"""

from __future__ import annotations

from pathlib import Path

from installer_harness import call_names, run_installer_ps

HEALTH_OK = r"""
$global:VoxaFakeHttp['http://127.0.0.1:8080/api/health'] = @{ StatusCode = 200; Body = '{"status":"ok"}' }
"""

HEALTH_NO_MODEL = r"""
$global:VoxaFakeHttp['http://127.0.0.1:8080/api/health'] = @{ StatusCode = 200;
    Body = '{"status":"degraded","speaches":{"reachable":true,"model_available":false}}' }
"""

# One health attempt instead of waiting minutes for an engine that never comes.
NO_WAIT = "& (Get-Module autostart) { $script:EngineWaitSeconds = 0 }"

RUN = """
$config = Get-VoxaConfig
$steps = @(Get-VoxaAutostartSteps -Config $config -State ([pscustomobject]@{ Kind = 'Install' }))
$run = Invoke-VoxaSteps -Steps $steps -Context @{ Config = $config; State = $null } %s
$run2 = $null
%s
[pscustomobject]@{
    Results = @($run.Steps | ForEach-Object { $_.Result })
    Messages = @($run.Steps | ForEach-Object { $_.Message })
    Outcome = $run.Outcome
    Results2 = if ($run2) { @($run2.Steps | ForEach-Object { $_.Result }) } else { @() }
    Tasks = @($global:VoxaFakeTasks.Values | ForEach-Object { [pscustomobject]@{ Name = $_.TaskName; State = $_.State; Hidden = $_.Hidden; Action = $_.Actions[0] } })
    Processes = @($global:VoxaFakeProcesses | ForEach-Object { $_.CommandLine })
    Pilot = @(Find-VoxaPilotSetup -Config $config | ForEach-Object { $_.Kind })
}
"""
TWICE = "$run2 = Invoke-VoxaSteps -Steps $steps -Context @{ Config = $config; State = $null }"


def run(tmp_path: Path, fakes: str = HEALTH_OK, second: bool = False, dry: bool = False) -> dict:
    body = RUN % ("-DryRun" if dry else "", TWICE if second else "")
    return run_installer_ps(tmp_path, body, NO_WAIT + "\n" + fakes)


def test_task_is_created_with_distro_and_started(tmp_path: Path) -> None:
    result = run(tmp_path)
    value = result["value"]
    assert value["Results"] == ["Applied", "Applied", "Done", "Applied"]
    (task,) = value["Tasks"]
    assert task["Name"] == "VOXA Engine"
    assert task["State"] == "Running"
    assert task["Hidden"] is True
    assert task["Action"]["Execute"].lower().endswith("conhost.exe")
    assert task["Action"]["Arguments"] == "--headless wsl.exe -d VOXA --exec sleep infinity"
    assert call_names(result, mutating=True) == ["scheduledtask.register", "scheduledtask.start", "process.start"]


def test_own_task_is_not_a_pilot(tmp_path: Path) -> None:
    assert run(tmp_path)["value"]["Pilot"] == []


def test_second_run_changes_nothing(tmp_path: Path) -> None:
    result = run(tmp_path, second=True)
    value = result["value"]
    assert value["Results2"] == ["Done", "Done", "Done", "Done"]
    assert call_names(result, mutating=True) == ["scheduledtask.register", "scheduledtask.start", "process.start"]
    assert len(value["Processes"]) == 1


def test_different_own_task_is_replaced(tmp_path: Path) -> None:
    fakes = HEALTH_OK + r"""
$global:VoxaFakeTasks['VOXA Engine'] = [pscustomobject]@{ TaskName = 'VOXA Engine'; State = 'Ready'; Hidden = $true
    Actions = @([pscustomobject]@{ Execute = 'wsl.exe'; Arguments = '-d VOXA --exec sleep 10' }) }
"""
    result = run(tmp_path, fakes)
    assert call_names(result, mutating=True)[0] == "scheduledtask.register"
    (task,) = result["value"]["Tasks"]
    assert task["Action"]["Arguments"] == "--headless wsl.exe -d VOXA --exec sleep infinity"


def test_running_client_is_not_started_twice(tmp_path: Path) -> None:
    fakes = HEALTH_OK + r"""
$exe = Join-Path (Get-VoxaConfig).InstallDir '.venv\Scripts\pythonw.exe'
[void]$global:VoxaFakeProcesses.Add([pscustomobject]@{ Name = 'pythonw.exe'; Id = 7; Path = $exe; CommandLine = '"x" -m voxa_client' })
"""
    result = run(tmp_path, fakes)
    assert result["value"]["Results"][3] == "Done"
    assert "process.start" not in call_names(result)


def test_client_start_runs_from_client_dir(tmp_path: Path) -> None:
    result = run(tmp_path)
    (start,) = [c for c in result["calls"] if c["name"] == "process.start"]
    args = start["arguments"]
    install = str(tmp_path / "Programs" / "VOXA")
    assert args["FilePath"] == install + r"\.venv\Scripts\pythonw.exe"
    assert args["WorkingDirectory"] == install + r"\client"
    assert list(args["ArgumentList"]) == ["-m", "voxa_client"]


def test_unreachable_engine_fails_clearly_and_skips_client(tmp_path: Path) -> None:
    result = run(tmp_path, fakes="")
    value = result["value"]
    assert value["Outcome"] == "Failed"
    assert value["Results"] == ["Applied", "Applied", "Failed", "Skipped"]
    assert "nicht erreichbar" in value["Messages"][2]
    assert "-Check" in value["Messages"][2]
    assert "process.start" not in call_names(result)


def test_missing_model_is_reported(tmp_path: Path) -> None:
    value = run(tmp_path, HEALTH_NO_MODEL)["value"]
    assert value["Results"][2] == "Failed"
    assert "Sprachmodell fehlt" in value["Messages"][2]


def test_dry_run_changes_nothing(tmp_path: Path) -> None:
    result = run(tmp_path, dry=True)
    assert call_names(result, mutating=True) == []
    value = result["value"]
    assert value["Results"] == ["WouldApply", "WouldApply", "Done", "WouldApply"]
    assert value["Tasks"] == []
