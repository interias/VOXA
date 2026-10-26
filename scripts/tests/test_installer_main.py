"""Tests for the installer run (installer.psm1, voxa-installer.ps1, VOXA-Installer.cmd).

-DryRun lists every step including the placeholders of the other packages and
changes nothing; a real run against fakes logs every step, is idempotent,
and continues after a restart via RunOnce. Plus static checks that keep the
files readable for Windows PowerShell 5.1.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from installer_harness import INSTALLER, PLACEHOLDER_PACKAGES, REPO, call_names, config_paths, require_powershell, run_installer_ps

SCRIPT = r"C:\Users\k\Downloads\VOXA\scripts\installer\voxa-installer.ps1"

ALL_STEPS = ["client", "engine", "autostart"]


def run(tmp_path: Path, args: str = "", fakes: str = "", before: str = "") -> dict:
    return run_installer_ps(tmp_path, before + f"\nInvoke-VoxaInstaller {args} -ScriptPath '{SCRIPT}'",
                            fakes=PLACEHOLDER_PACKAGES + fakes)


def files_below(tmp_path: Path) -> list[str]:
    return sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*") if p.name != "voxa-test.ps1")


def test_dry_run_lists_all_steps_and_changes_nothing(tmp_path: Path) -> None:
    result = run(tmp_path, "-DryRun")
    value = result["value"]
    assert value["ExitCode"] == 0 and value["Mode"] == "Install"
    assert [s["Name"] for s in value["Steps"]] == ALL_STEPS
    assert {s["Result"] for s in value["Steps"]} == {"WouldApply"}
    for package in ("P2", "P3", "P4"):
        assert f"(Platzhalter {package}, noch ohne Wirkung)" in result["stdout"]
    assert "DryRun beendet; nichts wurde geaendert." in result["stdout"]
    assert "Zum Pruefen werden andere WSL-Distributionen kurz gestartet; ihre Daten aendern sich dabei nicht." in result["stdout"]
    assert call_names(result, mutating=True) == []
    assert "registry.runonce.get" not in call_names(result)
    assert files_below(tmp_path) == []  # no install.log, no install folder


def test_dry_run_on_update_lists_the_update_step_first(tmp_path: Path) -> None:
    config_paths(tmp_path)["InstallDir"].mkdir(parents=True)
    value = run(tmp_path, "-DryRun")["value"]
    assert [s["Name"] for s in value["Steps"]] == ["betrieb.update", *ALL_STEPS]


def test_dry_run_with_pilot_shows_halt_and_still_lists_steps(tmp_path: Path) -> None:
    result = run(tmp_path, "-DryRun", fakes="Set-VoxaFakeWsl -Distributions @{ Ubuntu = @('voxa') }")
    value = result["value"]
    assert value["ExitCode"] == 2 and value["Halted"] is True
    assert [s["Name"] for s in value["Steps"]] == ALL_STEPS
    assert "Ein echter Lauf wuerde vor diesen Schritten anhalten" in result["stdout"]
    assert files_below(tmp_path) == []


def test_real_run_logs_every_step_and_second_run_is_the_same(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, f"""
$first = Invoke-VoxaInstaller -ScriptPath '{SCRIPT}'
$second = Invoke-VoxaInstaller -ScriptPath '{SCRIPT}'
[pscustomobject]@{{ First = $first; Second = $second; RunOnce = $global:VoxaFakeRunOnce.Count }}
""", fakes=PLACEHOLDER_PACKAGES)
    value = result["value"]
    for run_ in (value["First"], value["Second"]):
        assert run_["ExitCode"] == 0
        assert [(s["Name"], s["Result"]) for s in run_["Steps"]] == [(n, "Applied") for n in ALL_STEPS]
    assert value["RunOnce"] == 0
    assert call_names(result, mutating=True) == []
    log = (config_paths(tmp_path)["DataDir"] / "install.log").read_text(encoding="utf-8")
    entries = [line.split("\t")[1:3] for line in log.splitlines()]
    one_run = [["START", "run"],
               ["INFO", "client"], ["APPLIED", "client"],
               ["INFO", "engine"], ["APPLIED", "engine"],
               ["INFO", "autostart"], ["APPLIED", "autostart"],
               ["END", "run"]]
    assert entries == one_run + one_run
    assert "user=TEST\\kollegin elevated=False" in log


REBOOT_ENGINE = """
New-Module -Name 'VoxaTestEngine' -ScriptBlock {
    function Get-VoxaEngineSteps {
        param([hashtable]$Config, $State)
        New-VoxaStep -Name 'engine.wsl' -Title 'WSL2 installieren' -Test { param($Context) $global:VoxaFakeWslReady } -Apply {
            param($Context)
            $global:VoxaFakeWslReady = $true
            Request-VoxaReboot
        }
    }
    Export-ModuleMember -Function Get-VoxaEngineSteps
} | Import-Module -Force
$global:VoxaFakeWslReady = $false
"""


def test_reboot_registers_resume_and_resumed_run_continues(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, REBOOT_ENGINE + f"""
$first = Invoke-VoxaInstaller -ScriptPath '{SCRIPT}'
$pending = $global:VoxaFakeRunOnce.Clone()
$global:VoxaFakeRunOnce.Clear()  # Windows deletes a RunOnce value before it runs it
$resumed = Invoke-VoxaInstaller -Resume -ScriptPath '{SCRIPT}'
[pscustomobject]@{{ First = $first; Pending = $pending; Resumed = $resumed; After = $global:VoxaFakeRunOnce.Count }}
""", fakes=PLACEHOLDER_PACKAGES)
    value = result["value"]
    first = value["First"]
    assert first["ExitCode"] == 3
    assert [(s["Name"], s["Result"]) for s in first["Steps"]] == [
        ("client", "Applied"), ("engine.wsl", "Reboot"), ("autostart", "Skipped")]
    command = value["Pending"]["VOXA-Installer"]
    assert command.endswith(f'-File "{SCRIPT}" -Resume')
    resumed = value["Resumed"]
    assert resumed["ExitCode"] == 0
    assert [(s["Name"], s["Result"]) for s in resumed["Steps"]] == [
        ("client", "Applied"), ("engine.wsl", "Done"), ("autostart", "Applied")]
    assert value["After"] == 0
    assert "Nach der Anmeldung laeuft der Installer von selbst weiter" in result["stdout"]
    assert call_names(result, mutating=True) == ["registry.runonce.set"]


def test_manual_start_removes_a_pending_resume_entry(tmp_path: Path) -> None:
    result = run(tmp_path, before="$global:VoxaFakeRunOnce['VOXA-Installer'] = 'old command'")
    assert result["value"]["ExitCode"] == 0
    assert call_names(result, mutating=True) == ["registry.runonce.remove"]


def test_wrong_account_halts_before_any_step(tmp_path: Path) -> None:
    fakes = r"""
Set-VoxaFake -Name 'identity.current' -ScriptBlock { [pscustomobject]@{ User = 'TEST\it-admin'; IsElevated = $true } }
"""
    result = run(tmp_path, fakes=fakes)
    value = result["value"]
    assert value["ExitCode"] == 2 and value["Steps"] == []
    assert "nicht mit 'Als Administrator ausfuehren'" in result["stdout"]


def test_check_and_uninstall_switches(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, f"""
$check = Invoke-VoxaInstaller -Check -ScriptPath '{SCRIPT}'
$uninstall = Invoke-VoxaInstaller -Uninstall -DryRun -ScriptPath '{SCRIPT}'
$both = Invoke-VoxaInstaller -Check -Uninstall -ScriptPath '{SCRIPT}'
[pscustomobject]@{{ Check = $check; Uninstall = $uninstall; Both = $both }}
""", fakes=PLACEHOLDER_PACKAGES)
    value = result["value"]
    assert value["Check"]["ExitCode"] == 0 and value["Check"]["Mode"] == "Check"
    assert value["Check"]["Steps"] == []
    assert [(s["Name"], s["Result"]) for s in value["Uninstall"]["Steps"]] == [("betrieb.uninstall", "WouldApply")]
    assert value["Both"]["ExitCode"] == 1
    assert call_names(result, mutating=True) == []
    assert files_below(tmp_path) == []


def test_check_reports_pilot_without_halting(tmp_path: Path) -> None:
    result = run(tmp_path, "-Check", fakes="Set-VoxaFakeWsl -Distributions @{ Ubuntu = @('voxa') }")
    value = result["value"]
    assert value["ExitCode"] == 0 and value["Halted"] is False
    assert [f["Kind"] for f in value["Findings"]] == ["Distribution"]
    assert "[WARN] VOXA ist auf diesem Rechner schon von Hand eingerichtet" in result["stdout"]
    assert "haelt hier an" not in result["stdout"]


# ------------------------------------------------------------ static checks

def installer_files() -> list[Path]:
    return sorted(INSTALLER.glob("*.ps*1")) + [REPO / "VOXA-Installer.cmd"]


def test_installer_files_are_ascii() -> None:
    # Windows PowerShell 5.1 reads BOM-less files as ANSI; ASCII is safe.
    for path in installer_files():
        path.read_bytes().decode("ascii")


def test_installer_scripts_parse_in_windows_powershell(tmp_path: Path) -> None:
    exe = require_powershell()
    files = ",".join("'" + str(p) + "'" for p in installer_files() if p.suffix != ".cmd")
    script = tmp_path / "parse.ps1"
    script.write_text(
        f"foreach ($f in @({files})) {{\n"
        "  $errors = $null\n"
        "  [void][System.Management.Automation.Language.Parser]::ParseFile($f, [ref]$null, [ref]$errors)\n"
        "  foreach ($e in $errors) { Write-Output \"$f $($e.Extent.StartLineNumber): $($e.Message)\" }\n"
        "}\n", encoding="utf-8-sig")
    result = subprocess.run([exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0 and result.stdout.strip() == "", result.stdout + result.stderr


def test_entry_cmd_starts_the_installer_script_with_powershell_51() -> None:
    cmd = (REPO / "VOXA-Installer.cmd").read_bytes()
    assert b"\r\n" in cmd and b"\n" not in cmd.replace(b"\r\n", b"")
    text = cmd.decode("ascii")
    assert (r'"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass '
            r'-File "%~dp0scripts\installer\voxa-installer.ps1" %*') in text
    assert (INSTALLER / "voxa-installer.ps1").is_file()
