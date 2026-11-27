"""Tests for the installer core (scripts/installer/common.psm1, preflight.psm1).

Step framework, install.log, facade, decoding of wsl.exe output, resume after
restart (RunOnce) and the elevated child process, all against fakes
(installer_harness.py). Nothing here touches the registry, UAC or WSL.
"""

from __future__ import annotations

import base64
from pathlib import Path

from installer_harness import call_names, config_paths, run_installer_ps

# A step whose Test looks for a marker file and whose Apply creates it; every
# Test and Apply call is counted in $global:VoxaFakeCounts.
MARKER_STEP = """
$global:VoxaFakeCounts = @{ Test = 0; Apply = 0 }
$global:VoxaMarker = Join-Path (Get-VoxaConfig).DataDir 'marker.txt'
$step = New-VoxaStep -Name 'demo.marker' -Title 'Marker anlegen' -Test {
    param($Context)
    $global:VoxaFakeCounts.Test++
    Test-Path -LiteralPath $global:VoxaMarker
} -Apply {
    param($Context)
    $global:VoxaFakeCounts.Apply++
    New-Item -ItemType File -Force -Path $global:VoxaMarker | Out-Null
}
"""


def log_lines(tmp_path: Path) -> list[list[str]]:
    log = config_paths(tmp_path)["DataDir"] / "install.log"
    raw = log.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), "install.log must not start with a BOM"
    return [line.split("\t") for line in raw.decode("utf-8").splitlines()]


# ------------------------------------------------------------ step framework

def test_step_applies_once_and_second_run_changes_nothing(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, MARKER_STEP + """
$first = Invoke-VoxaSteps -Steps @($step)
$second = Invoke-VoxaSteps -Steps @($step)
[pscustomobject]@{ First = $first; Second = $second; Counts = $global:VoxaFakeCounts }
""")
    value = result["value"]
    assert value["First"]["Outcome"] == "Ok"
    assert value["First"]["Steps"][0]["Result"] == "Applied"
    assert value["Second"]["Steps"][0]["Result"] == "Done"
    # first run: Test, Apply, Test again (verify); second run: Test only
    assert value["Counts"] == {"Test": 3, "Apply": 1}
    entries = log_lines(tmp_path)
    assert [(e[1], e[2]) for e in entries] == [("APPLIED", "demo.marker"), ("OK", "demo.marker")]
    assert entries[0][0][:4].isdigit() and "T" in entries[0][0]  # ISO timestamp


def test_dry_run_calls_only_test_and_writes_nothing(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, MARKER_STEP + """
Set-VoxaReadOnly $true
$run = Invoke-VoxaSteps -Steps @($step) -DryRun
Set-VoxaReadOnly $false
[pscustomobject]@{ Run = $run; Counts = $global:VoxaFakeCounts }
""")
    value = result["value"]
    assert value["Run"]["Steps"][0]["Result"] == "WouldApply"
    assert value["Run"]["Steps"][0]["Message"] == "Marker anlegen"
    assert value["Counts"] == {"Test": 1, "Apply": 0}
    assert not config_paths(tmp_path)["DataDir"].exists()
    assert "[WOULD] Marker anlegen" in result["stdout"]


def test_failure_stops_the_run_and_skips_the_rest(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, MARKER_STEP + """
$broken = New-VoxaStep -Name 'demo.broken' -Title 'Kaputt' -Test { param($Context) $false } -Apply { param($Context) throw 'kein Netz' }
$lazy = New-VoxaStep -Name 'demo.lazy' -Title 'Tut nichts' -Test { param($Context) $false } -Apply { param($Context) }
$a = Invoke-VoxaSteps -Steps @($broken, $step)
$b = Invoke-VoxaSteps -Steps @($lazy)
[pscustomobject]@{ A = $a; B = $b; Counts = $global:VoxaFakeCounts }
""")
    value = result["value"]
    assert value["A"]["Outcome"] == "Failed"
    assert [s["Result"] for s in value["A"]["Steps"]] == ["Failed", "Skipped"]
    assert value["A"]["Steps"][0]["Message"] == "kein Netz"
    assert value["Counts"] == {"Test": 0, "Apply": 0}
    # Apply that leaves the step undone fails the verification
    assert value["B"]["Outcome"] == "Failed"
    assert "nicht erledigt" in value["B"]["Steps"][0]["Message"]
    results = [(e[1], e[2]) for e in log_lines(tmp_path)]
    assert results == [("FAILED", "demo.broken"), ("SKIPPED", "demo.marker"), ("FAILED", "demo.lazy")]


def test_reboot_request_stops_the_run(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, """
$wsl = New-VoxaStep -Name 'demo.wsl' -Title 'WSL' -Test { param($Context) $false } -Apply { param($Context) 'noise'; Request-VoxaReboot }
$next = New-VoxaStep -Name 'demo.next' -Title 'Danach' -Test { param($Context) $false } -Apply { param($Context) }
Invoke-VoxaSteps -Steps @($wsl, $next)
""")
    value = result["value"]
    assert value["Outcome"] == "Reboot"
    assert [s["Result"] for s in value["Steps"]] == ["Reboot", "Skipped"]


def test_placeholder_step_is_listed_and_only_logs(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, """
$p = New-VoxaPlaceholderStep -Name 'client' -Title 'Client einrichten' -Package 'P2'
Invoke-VoxaSteps -Steps @($p)
""")
    assert result["value"]["Steps"][0]["Result"] == "Applied"
    assert [(e[1], e[2], e[3]) for e in log_lines(tmp_path)] == [
        ("INFO", "client", "placeholder, nothing done"), ("APPLIED", "client", "")]
    assert result["calls"] == []


# ----------------------------------------------------------------- facade

def test_strict_facade_refuses_unfaked_and_read_only_blocks_mutating(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, """
$out = @{}
try { Invoke-VoxaFacade -Name 'process.run' -Arguments @{ FilePath = 'x.exe' } | Out-Null; $out.Strict = 'ran' } catch { $out.Strict = $_.Exception.Message }
Set-VoxaFake -Name 'process.run' -ScriptBlock { param($FilePath) 'faked' }
$out.Faked = Invoke-VoxaFacade -Name 'process.run' -Arguments @{ FilePath = 'x.exe' }
Set-VoxaReadOnly $true
try { Invoke-VoxaFacade -Name 'process.run' -Arguments @{ FilePath = 'x.exe' } | Out-Null; $out.ReadOnly = 'ran' } catch { $out.ReadOnly = $_.Exception.Message }
try { Invoke-VoxaElevated -Action 'Invoke-VoxaAdminProbe' | Out-Null; $out.Elevated = 'ran' } catch { $out.Elevated = $_.Exception.Message }
Set-VoxaReadOnly $false
try { Set-VoxaFake -Name 'no.such' -ScriptBlock { } ; $out.Unknown = 'ran' } catch { $out.Unknown = $_.Exception.Message }
[pscustomobject]$out
""")
    value = result["value"]
    assert "not faked" in value["Strict"]
    assert value["Faked"] == "faked"
    assert "Read-only" in value["ReadOnly"]
    assert "Read-only" in value["Elevated"]
    assert "Unknown facade entry" in value["Unknown"]


def test_wsl_output_is_decoded_from_utf16_and_utf8(tmp_path: Path) -> None:
    text = "  NAME      STATE           VERSION\r\n* Ubuntu    Running         2\r\n"
    samples = {
        "Utf16Bom": b"\xff\xfe" + text.encode("utf-16-le"),
        "Utf16": text.encode("utf-16-le"),
        "Utf8": "[{\"Name\":\"voxa\",\"Status\":\"läuft\"}]\n".encode("utf-8"),
        "Empty": b"",
    }
    lines = "\n".join(
        f"$out.{k} = ConvertFrom-VoxaProcessBytes ([Convert]::FromBase64String('{base64.b64encode(v).decode()}'))"
        for k, v in samples.items())
    result = run_installer_ps(tmp_path, "$out = @{}\n" + lines + "\n[pscustomobject]$out")
    value = result["value"]
    expected = text.replace("\r\n", "\n")
    assert value["Utf16Bom"] == expected
    assert value["Utf16"] == expected
    assert value["Utf8"] == "[{\"Name\":\"voxa\",\"Status\":\"läuft\"}]\n"
    assert value["Empty"] == ""


# --------------------------------------------------------- resume (RunOnce)

def test_resume_registers_and_unregisters_in_fake_runonce(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, r"""
$out = @{}
$out.Command = Register-VoxaResume -ScriptPath 'C:\Users\k\Downloads\VOXA\scripts\installer\voxa-installer.ps1'
$out.Registry = $global:VoxaFakeRunOnce.Clone()
$out.Pending = Get-VoxaResume
$out.FirstRemove = Unregister-VoxaResume
$out.SecondRemove = Unregister-VoxaResume
$out.After = $global:VoxaFakeRunOnce.Count
try { Register-VoxaResume -ScriptPath ('C:\' + ('x' * 250) + '\voxa-installer.ps1') | Out-Null; $out.TooLong = 'ran' } catch { $out.TooLong = $_.Exception.Message }
[pscustomobject]$out
""")
    value = result["value"]
    command = value["Command"]
    assert command.endswith(
        '-NoProfile -ExecutionPolicy Bypass -File "C:\\Users\\k\\Downloads\\VOXA\\scripts\\installer\\voxa-installer.ps1" -Resume')
    assert command.startswith('"') and "WindowsPowerShell\\v1.0\\powershell.exe" in command
    assert value["Registry"] == {"VOXA-Installer": command}
    assert value["Pending"] == command
    assert value["FirstRemove"] is True and value["SecondRemove"] is False
    assert value["After"] == 0
    assert "260" in value["TooLong"]
    assert call_names(result, mutating=True) == ["registry.runonce.set", "registry.runonce.remove"]
    assert [(e[1], e[2]) for e in log_lines(tmp_path)] == [("REGISTERED", "resume"), ("REMOVED", "resume")]


# ------------------------------------------------------- elevated child

# Runs the real voxa-admin.ps1 in an ordinary (unelevated) child process
# instead of Start-Process -Verb RunAs: same arguments, no UAC. The child has
# no fakes and no strict mode, so only for Invoke-VoxaAdminProbe; admin
# actions of the packages are tested with Set-VoxaFakeElevated (fakes.ps1).
FAKE_ELEVATED = """
Set-VoxaFake -Name 'process.elevated' -ScriptBlock {
    param([string]$FilePath, [string[]]$ArgumentList)
    $global:VoxaFakeElevatedArgs = $ArgumentList
    $p = Start-Process -FilePath $FilePath -ArgumentList $ArgumentList -Wait -PassThru -NoNewWindow
    return $p.ExitCode
}
"""


def test_elevated_round_trip_runs_admin_action_with_user_config(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, """
$ok = Invoke-VoxaElevated -Action 'Invoke-VoxaAdminProbe' -Arguments @{ Distro = 'VOXA' }
$unknown = Invoke-VoxaElevated -Action 'Remove-Item'
[pscustomobject]@{ Ok = $ok; Unknown = $unknown; Leftovers = @(Get-ChildItem (Get-VoxaConfig).DataDir -Filter '*.json').Count }
""", fakes=FAKE_ELEVATED)
    value = result["value"]
    assert value["Ok"]["Ok"] is True and value["Ok"]["ExitCode"] == 0
    assert value["Ok"]["Result"]["Echo"] == {"Distro": "VOXA"}
    assert value["Unknown"]["Ok"] is False and value["Unknown"]["ExitCode"] == 1
    assert "Unknown admin action" in value["Unknown"]["Error"]
    assert value["Leftovers"] == 0
    steps = [(e[1], e[2]) for e in log_lines(tmp_path)]
    # the child logs into the user's install.log (config passed, not its own %LOCALAPPDATA%)
    assert steps == [
        ("REQUEST", "elevated:Invoke-VoxaAdminProbe"), ("START", "admin:Invoke-VoxaAdminProbe"),
        ("OK", "admin:Invoke-VoxaAdminProbe"), ("OK", "elevated:Invoke-VoxaAdminProbe"),
        ("REQUEST", "elevated:Remove-Item"), ("FAILED", "admin:Remove-Item"), ("FAILED", "elevated:Remove-Item")]


def test_elevated_cancelled_uac_is_reported(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, """
Invoke-VoxaElevated -Action 'Invoke-VoxaAdminProbe'
""", fakes="""
Set-VoxaFake -Name 'process.elevated' -ScriptBlock {
    param([string]$FilePath, [string[]]$ArgumentList)
    throw (New-Object System.ComponentModel.Win32Exception 1223)
}
""")
    value = result["value"]
    assert value["Ok"] is False and value["Cancelled"] is True
    assert [(e[1], e[2]) for e in log_lines(tmp_path)] == [
        ("REQUEST", "elevated:Invoke-VoxaAdminProbe"), ("CANCELLED", "elevated:Invoke-VoxaAdminProbe")]


def test_fake_elevated_runs_admin_action_in_process_against_fakes(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, """
New-Module -Name 'VoxaTestAdmin' -ScriptBlock {
    function Invoke-VoxaAdminDemo {
        param([hashtable]$Config, [hashtable]$Arguments)
        $r = Invoke-VoxaFacade -Name 'wsl.change' -Arguments @{ ArgumentList = @('--install', '--no-distribution') }
        @{ ExitCode = $r.ExitCode; Distro = $Arguments.Distro }
    }
    Export-ModuleMember -Function Invoke-VoxaAdminDemo
} | Import-Module -Force
$r = Invoke-VoxaElevated -Action 'Invoke-VoxaAdminDemo' -Arguments @{ Distro = 'VOXA' }
[pscustomobject]@{ Run = $r; Actions = @($global:VoxaFakeElevatedActions) }
""", fakes="""
Set-VoxaFakeElevated
Set-VoxaFake -Name 'wsl.change' -ScriptBlock { param([string[]]$ArgumentList, [int]$TimeoutSeconds) New-VoxaFakeProcessResult }
""")
    value = result["value"]
    assert value["Run"]["Ok"] is True and value["Run"]["ExitCode"] == 0
    assert value["Run"]["Result"] == {"ExitCode": 0, "Distro": "VOXA"}
    assert value["Actions"] == ["Invoke-VoxaAdminDemo"]
    assert call_names(result, mutating=True) == ["process.elevated", "wsl.change"]


# ------------------------------------------------------------ user context

def test_user_context_halts_only_for_another_elevated_account(tmp_path: Path) -> None:
    # name: (current user, elevated, user at the desktop)
    cases = {
        "Unelevated": (r"TEST\kollegin", "$false", r"'TEST\kollegin'"),
        "ElevatedSameUser": (r"TEST\kollegin", "$true", r"'TEST\kollegin'"),
        "ElevatedOtherAccount": (r"TEST\it-admin", "$true", r"'TEST\kollegin'"),
        "SessionUnknown": (r"TEST\it-admin", "$true", "$null"),
    }
    body = ["$out = @{}"]
    for name, (user, elevated, session) in cases.items():
        body += [
            f"Set-VoxaFake -Name 'identity.current' -ScriptBlock {{ [pscustomobject]@{{ User = '{user}'; IsElevated = {elevated} }} }}",
            f"Set-VoxaFake -Name 'identity.sessionUser' -ScriptBlock {{ {session} }}",
            f"$out.{name} = Test-VoxaUserContext",
        ]
    body.append("[pscustomobject]$out")
    value = run_installer_ps(tmp_path, "\n".join(body))["value"]
    assert value["Unelevated"] is None
    assert value["ElevatedSameUser"] is None
    assert r"TEST\it-admin" in value["ElevatedOtherAccount"] and r"TEST\kollegin" in value["ElevatedOtherAccount"]
    assert value["SessionUnknown"] is None
