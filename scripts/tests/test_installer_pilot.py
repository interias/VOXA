"""Tests for the detection of a VOXA set up by hand (pilot) before installing.

Each pilot sign alone halts the installer with a message that names it and
points to the manual move in docs; none of them lets it continue. Runs
against fakes (installer_harness.py): no WSL, no task scheduler, no real
Startup folder.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from installer_harness import PLACEHOLDER_PACKAGES, call_names, config_paths, run_installer_ps

PILOT_TASK = r"""
Set-VoxaFake -Name 'scheduledtask.get' -ScriptBlock {
    param([string]$TaskName)
    if ($TaskName -ne 'VOXA Engine') { return $null }
    [pscustomobject]@{ TaskName = $TaskName; Actions = @([pscustomobject]@{ Execute = 'wsl.exe'; Arguments = '-d Ubuntu --exec sleep infinity' }) }
}
"""

OWN_TASK = PILOT_TASK.replace("-d Ubuntu", "-d VOXA")

PILOT_SHORTCUT = r"""
Set-VoxaFake -Name 'shortcut.target' -ScriptBlock { param([string]$Path) 'C:\Users\k\VOXA\.venv\Scripts\pythonw.exe' }
"""

OWN_SHORTCUT = r"""
Set-VoxaFake -Name 'shortcut.target' -ScriptBlock { param([string]$Path) Join-Path (Get-VoxaConfig).InstallDir '.venv\Scripts\pythonw.exe' }
"""

PILOT_DISTRIBUTION = "Set-VoxaFakeWsl -Distributions @{ Ubuntu = @('voxa') }"

DETECT = """
$config = Get-VoxaConfig
$findings = @(Find-VoxaPilotSetup -Config $config)
$message = $null
if ($findings.Count -gt 0) { $message = Get-VoxaPilotMessage -Config $config -Findings $findings }
$run = Invoke-VoxaInstaller -ScriptPath 'C:\\x\\voxa-installer.ps1'
[pscustomobject]@{ Kinds = @($findings | ForEach-Object { $_.Kind }); Message = $message; Run = $run }
"""


def place_shortcut(tmp_path: Path) -> None:
    startup = config_paths(tmp_path)["StartupDir"]
    startup.mkdir(parents=True)
    (startup / "VOXA.lnk").write_bytes(b"")


@pytest.mark.parametrize("kind, fakes, shortcut, expected", [
    ("Distribution", PILOT_DISTRIBUTION, False, "WSL-Distribution 'Ubuntu' mit Compose-Projekt 'voxa'"),
    ("Task", PILOT_TASK, False, "Aufgabe 'VOXA Engine' (wsl.exe -d Ubuntu --exec sleep infinity)"),
    ("Shortcut", PILOT_SHORTCUT, True, r"VOXA.lnk im Autostart-Ordner (Ziel: C:\Users\k\VOXA\.venv\Scripts\pythonw.exe)"),
])
def test_each_pilot_sign_alone_halts_with_message(
        tmp_path: Path, kind: str, fakes: str, shortcut: bool, expected: str) -> None:
    if shortcut:
        place_shortcut(tmp_path)
    result = run_installer_ps(tmp_path, DETECT, fakes=PLACEHOLDER_PACKAGES + fakes)
    value = result["value"]
    assert value["Kinds"] == [kind]
    assert expected in value["Message"]
    assert "docs/setup-wsl2.md#umzug-einer-manuellen-einrichtung" in value["Message"]
    run = value["Run"]
    assert run["ExitCode"] == 2 and run["Halted"] is True
    assert run["Steps"] == []
    # halted before any step: only the resume lookup may touch the registry
    assert call_names(result, mutating=True) == []
    assert "[HALT] VOXA ist auf diesem Rechner schon von Hand eingerichtet" in result["stdout"]
    log = (config_paths(tmp_path)["DataDir"] / "install.log").read_text(encoding="utf-8")
    assert "HALT\tpreflight.pilot" in log


def test_no_pilot_sign_lets_the_installer_continue(tmp_path: Path) -> None:
    # VOXA's own distribution, task and shortcut, and a foreign distribution
    # without a voxa project, are no pilot signs.
    place_shortcut(tmp_path)
    fakes = ("Set-VoxaFakeWsl -Distributions @{ VOXA = @('voxa'); Debian = @('other') } "
             "-Volumes @{ Debian = @{ 'other_data' = 'other' } }\n" + OWN_TASK + OWN_SHORTCUT)
    result = run_installer_ps(tmp_path, DETECT, fakes=PLACEHOLDER_PACKAGES + fakes)
    value = result["value"]
    assert value["Kinds"] == []
    assert value["Run"]["ExitCode"] == 0 and value["Run"]["Halted"] is False
    assert [s["Result"] for s in value["Run"]["Steps"]] == ["Applied", "Applied", "Applied"]
    # the own distribution is not even asked for its Compose projects or volumes
    # (DETECT runs the detection twice: directly and inside the installer)
    wsl_calls = [c["arguments"]["ArgumentList"] for c in result["calls"] if c["name"] == "wsl"]
    assert wsl_calls[:3] == wsl_calls[3:] == [
        ["-l", "-v"],
        ["-d", "Debian", "--exec", "docker", "compose", "ls", "-a", "--format", "json"],
        ["-d", "Debian", "--exec", "docker", "volume", "ls", "-q", "--filter", "label=com.docker.compose.project=voxa"]]


def test_volumes_left_after_compose_down_are_a_pilot_sign(tmp_path: Path) -> None:
    fakes = ("Set-VoxaFakeWsl -Distributions @{ Ubuntu = @() } "
             "-Volumes @{ Ubuntu = @{ 'voxa_voxa-data' = 'voxa'; 'voxa_hf-hub-cache' = 'voxa'; 'other_data' = 'other' } }")
    result = run_installer_ps(tmp_path, DETECT, fakes=PLACEHOLDER_PACKAGES + fakes)
    value = result["value"]
    assert value["Kinds"] == ["Distribution"]
    assert ("WSL-Distribution 'Ubuntu' mit Docker-Volumes des Compose-Projekts 'voxa' "
            "(voxa_hf-hub-cache, voxa_voxa-data)") in value["Message"]
    assert value["Run"]["ExitCode"] == 2


def test_all_signs_together_are_listed(tmp_path: Path) -> None:
    place_shortcut(tmp_path)
    result = run_installer_ps(tmp_path, DETECT, fakes=PLACEHOLDER_PACKAGES + PILOT_DISTRIBUTION + PILOT_TASK + PILOT_SHORTCUT)
    assert result["value"]["Kinds"] == ["Distribution", "Task", "Shortcut"]


def test_localized_wsl_list_with_spaces_in_the_state_is_parsed(tmp_path: Path) -> None:
    fakes = """
Set-VoxaFake -Name 'wsl' -ScriptBlock {
    param([string[]]$ArgumentList, [int]$TimeoutSeconds)
    New-VoxaFakeProcessResult -Output "  NAME      STATUS            VERSION`n* Ubuntu    Wird ausgefuehrt  2`n  VOXA      Beendet           2"
}
"""
    result = run_installer_ps(tmp_path, """
, @(Get-VoxaWslDistributions | ForEach-Object { '{0}|{1}|{2}|{3}' -f $_.Name, $_.State, $_.Version, $_.Default })
""", fakes=fakes)
    assert result["value"] == ["Ubuntu|Wird ausgefuehrt|2|True", "VOXA|Beendet|2|False"]


def test_wsl_without_distributions_or_docker_is_no_pilot(tmp_path: Path) -> None:
    fakes = """
Set-VoxaFake -Name 'wsl' -ScriptBlock {
    param([string[]]$ArgumentList, [int]$TimeoutSeconds)
    if (($ArgumentList -join ' ') -eq '-l -v') { return New-VoxaFakeProcessResult -Output "  NAME    STATE    VERSION`n* Ubuntu  Stopped  2" }
    New-VoxaFakeProcessResult -ExitCode 127 -ErrorText 'docker: not found'
}
"""
    result = run_installer_ps(tmp_path, DETECT, fakes=PLACEHOLDER_PACKAGES + fakes)
    assert result["value"]["Kinds"] == []
