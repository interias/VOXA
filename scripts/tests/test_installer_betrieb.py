"""Tests for operation (scripts/installer/betrieb.psm1, package P5): detection of
an existing installation, update, -Uninstall with backup, -Check, and the
start menu entries of the installer copy in the install folder.

A fake machine ($global:VoxaFakeVm) answers wsl.exe for the distributions
Ubuntu, docker-desktop and VOXA, the scripts in VOXA (told apart by their
first line, # voxa:<name>), /api/health and nvidia-smi. The update runs
through Get-VoxaInstallSteps with the real engine steps (P3) and a stand-in
for the client steps that copies the release like P2. Files are only
written below tmp_path; nothing touches WSL, the task scheduler or processes.
"""

from __future__ import annotations

import datetime
import re
from pathlib import Path

from installer_harness import INSTALLER, PLACEHOLDER_PACKAGES, call_names, config_paths, ps_quote, run_installer_ps

OLD = "0.1.0"
NEW = "0.2.0"
VOLUME = "/var/lib/docker/volumes/voxa_voxa-data/_data"


def write_release(root: Path, version: str) -> None:
    files = {
        "client/voxa_client/__init__.py": f'__version__ = "{version}"\n',
        "client/requirements.txt": "httpx\n",
        "engine/Dockerfile": f"FROM python # {version}\n",
        "compose.yml": "services: {}\n",
        "compose.gpu.yml": "services: {}\n",
    }
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def setup(tmp_path: Path, source: str | None = NEW, installed: str | None = OLD) -> Path:
    """Release `source` unpacked below tmp_path, release `installed` in InstallDir."""
    release = tmp_path / "release"
    if source is not None:
        write_release(release, source)
    else:
        write_release(release, "x")
        (release / "client/voxa_client/__init__.py").write_text("# no version\n", encoding="utf-8")
    if installed is not None:
        install = config_paths(tmp_path)["InstallDir"]
        write_release(install, installed)
        (install / "VERSION").write_bytes(f"{installed}\r\n".encode("ascii"))
    return release


def machine(release: Path, distros: str = "'Ubuntu','docker-desktop','VOXA'", running: bool = True,
            data: bool = True, cuda: str | None = None, backup: str = "ok", compose_fails: int = 0) -> str:
    """Config pointing at `release`, plus the fake machine. backup: 'ok', 'fail' (script exits 1),
    'empty' (script succeeds, file empty) or 'missing' (script succeeds, no file); compose_fails:
    how often compose up fails."""
    smi = "$null" if cuda is None else f"'| NVIDIA-SMI 596.72   Driver Version: 596.72   CUDA Version: {cuda}     |'"
    return r"""
$c = Get-VoxaConfig
$o = @{}
foreach ($k in 'InstallDir','DataDir','StartupDir','StartMenuDir','BackupDir') { $o[$k] = $c[$k] }
$o.SourceDir = __RELEASE__
Initialize-VoxaConfig -Overrides $o
$global:VoxaFakeVm = @{
    Distros = (New-Object System.Collections.ArrayList); Running = $__RUNNING__; Data = $__DATA__; DataBroken = $false; Gpu = $null
    Ups = 0; Backup = '__BACKUP__'; ComposeFails = __COMPOSEFAILS__; Smi = __SMI__; Clock = 0
}
foreach ($n in @(__DISTROS__)) { [void]$global:VoxaFakeVm.Distros.Add($n) }
$global:VoxaFakeAnswers = New-Object System.Collections.ArrayList
$global:VoxaFakePrompts = New-Object System.Collections.ArrayList

function global:Get-FakeScript([string[]]$ArgumentList) {
    # '-d <distro> -u root --exec bash -lc <script>' -> @(distro, name, script)
    if ($ArgumentList.Count -eq 8 -and $ArgumentList[0] -eq '-d' -and $ArgumentList[4] -eq '--exec') {
        $m = [regex]::Match($ArgumentList[7], '^# voxa:(\S+)')
        if ($m.Success) { return @($ArgumentList[1], $m.Groups[1].Value, $ArgumentList[7]) }
    }
    return $null
}
Set-VoxaFake -Name 'wsl' -ScriptBlock {
    param([string[]]$ArgumentList, [int]$TimeoutSeconds)
    $M = $global:VoxaFakeVm
    $line = $ArgumentList -join ' '
    if ($line -eq '--version') { return New-VoxaFakeProcessResult -Output 'WSL-Version: 2.7.13.0' }
    if ($line -eq '--status') { return New-VoxaFakeProcessResult -Output 'Standardversion: 2' }
    if ($line -eq '-l -v') {
        if ($M.Distros.Count -eq 0) { return New-VoxaFakeProcessResult -ExitCode -1 -Output 'Keine Distributionen installiert.' }
        $rows = @('  NAME      STATE           VERSION')
        foreach ($n in $M.Distros) { $rows += ('  {0,-15} {1,-15} 2' -f $n, 'Running') }
        return New-VoxaFakeProcessResult -Output ($rows -join "`n")
    }
    $s = Get-FakeScript $ArgumentList
    if ($null -eq $s -or $s[0] -ne 'VOXA' -or -not ($M.Distros -contains 'VOXA')) {
        return New-VoxaFakeProcessResult -ExitCode -1 -ErrorText "unexpected: wsl $line"
    }
    switch ($s[1]) {
        'betrieb.engine-laeuft' { if ($M.Running) { return New-VoxaFakeProcessResult }; return New-VoxaFakeProcessResult -ExitCode 1 }
        'betrieb.daten' {
            if ($M.DataBroken) { return New-VoxaFakeProcessResult -ExitCode -1 -ErrorText 'Wsl/Service/CreateInstance/E_FAIL' }
            if ($M.Data) { return New-VoxaFakeProcessResult -Output 'voxa-data:yes' }; return New-VoxaFakeProcessResult -Output 'voxa-data:no'
        }
        'compose.test' { if ($M.Running) { return New-VoxaFakeProcessResult -Output "speaches`nengine`n" }; return New-VoxaFakeProcessResult }
        'health.progress' { return New-VoxaFakeProcessResult -Output "1677721600`nexited 0`n" }
        default { if ($s[1] -like '*.test') { return New-VoxaFakeProcessResult } }
    }
    return New-VoxaFakeProcessResult -ExitCode 1 -ErrorText "unexpected script $($s[1])"
}
Set-VoxaFake -Name 'wsl.change' -ScriptBlock {
    param([string[]]$ArgumentList, [int]$TimeoutSeconds)
    $M = $global:VoxaFakeVm
    if ($ArgumentList[0] -eq '--terminate') { $M.Running = $false; return New-VoxaFakeProcessResult }
    if ($ArgumentList[0] -eq '--unregister') {
        if (-not ($M.Distros -contains $ArgumentList[1])) { return New-VoxaFakeProcessResult -ExitCode 1 -ErrorText 'no such distribution' }
        $M.Distros.Remove($ArgumentList[1]); $M.Data = $false; $M.Running = $false
        return New-VoxaFakeProcessResult
    }
    $s = Get-FakeScript $ArgumentList
    if ($null -eq $s -or $s[0] -ne 'VOXA') { return New-VoxaFakeProcessResult -ExitCode 1 -ErrorText "unexpected: wsl $($ArgumentList -join ' ')" }
    switch ($s[1]) {
        'betrieb.engine-stop' { $M.Running = $false; return New-VoxaFakeProcessResult }
        'compose.up' {
            if ($M.ComposeFails -gt 0) { $M.ComposeFails--; return New-VoxaFakeProcessResult -ExitCode 1 -ErrorText 'network down' }
            $M.Running = $true; $M.Ups++; $M.Gpu = ($s[2] -match 'compose\.gpu\.yml')
            return New-VoxaFakeProcessResult
        }
        'betrieb.sicherung' {
            $target = [regex]::Match($s[2], "wslpath -u '([^']+)'").Groups[1].Value
            $M.BackupTarget = $target
            if ($M.Backup -eq 'fail') { return New-VoxaFakeProcessResult -ExitCode 1 -ErrorText 'tar: No space left on device' }
            if ($M.Backup -eq 'missing') { return New-VoxaFakeProcessResult }
            $M.Running = $false
            if ($M.Backup -eq 'empty') { [IO.File]::WriteAllText($target, '') } else { [IO.File]::WriteAllText($target, 'tar-of-voxa-data') }
            return New-VoxaFakeProcessResult
        }
    }
    return New-VoxaFakeProcessResult -ExitCode 1 -ErrorText "unexpected script $($s[1])"
}
Set-VoxaFake -Name 'http.get' -ScriptBlock {
    param([string]$Url, [int]$TimeoutSeconds)
    if ($global:VoxaFakeVm.Running) { return [pscustomobject]@{ StatusCode = 200; Body = '{"status":"ok"}'; Error = $null } }
    [pscustomobject]@{ StatusCode = 0; Body = ''; Error = 'not reachable' }
}
Set-VoxaFake -Name 'nvidia-smi' -ScriptBlock {
    param([string[]]$ArgumentList)
    if ($null -eq $global:VoxaFakeVm.Smi) { return New-VoxaFakeProcessResult -ExitCode -1 -ErrorText 'not found' }
    New-VoxaFakeProcessResult -Output $global:VoxaFakeVm.Smi
}
Set-VoxaFake -Name 'time.now' -ScriptBlock { ([DateTime]'2026-10-26T08:00:00').AddSeconds($global:VoxaFakeVm.Clock) }
Set-VoxaFake -Name 'time.sleep' -ScriptBlock { param([int]$Seconds) $global:VoxaFakeVm.Clock += $Seconds }
Set-VoxaFake -Name 'console.ask' -ScriptBlock {
    param([string]$Prompt)
    [void]$global:VoxaFakePrompts.Add($Prompt)
    if ($global:VoxaFakeAnswers.Count -eq 0) { return $null }
    $a = $global:VoxaFakeAnswers[0]; $global:VoxaFakeAnswers.RemoveAt(0); return $a
}
Set-VoxaFake -Name 'files.remove' -ScriptBlock {
    param([string]$Path)
    if (Test-Path -LiteralPath $Path) { Remove-Item -LiteralPath $Path -Recurse -Force }
}
""".replace("__RELEASE__", ps_quote(release)).replace("__RUNNING__", str(running).lower()) \
        .replace("__DATA__", str(data).lower()).replace("__BACKUP__", backup) \
        .replace("__COMPOSEFAILS__", str(compose_fails)).replace("__SMI__", smi).replace("__DISTROS__", distros)


# Client steps as P2 does them for this purpose (copy, VERSION last), no autostart.
CLIENT_STAND_IN = """
New-Module -Name 'VoxaTestClient' -ScriptBlock {
    function Get-VoxaClientSteps {
        param([hashtable]$Config, $State)
        New-VoxaStep -Name 'client' -Title 'Client kopieren' -Test {
            param($Context)
            (Test-VoxaClientFilesCurrent -Config $Context.Config) -and
                ((Get-VoxaInstalledVersion -Config $Context.Config) -eq (Get-VoxaSourceVersion -Config $Context.Config))
        } -Apply {
            param($Context)
            Sync-VoxaClientFiles -SourceDir $Context.Config.SourceDir -InstallDir $Context.Config.InstallDir
            Set-VoxaInstalledVersion -Config $Context.Config -Version (Get-VoxaSourceVersion -Config $Context.Config)
        }
    }
    function Get-VoxaAutostartSteps { param([hashtable]$Config, $State) @() }
    Export-ModuleMember -Function *-Voxa*
} | Import-Module -Force
"""

PROCESSES = r"""
$cfg = Get-VoxaConfig
$exe = Join-Path $cfg.InstallDir '.venv\Scripts\pythonw.exe'
[void]$global:VoxaFakeProcesses.Add([pscustomobject]@{ Name = 'pythonw.exe'; Id = 7; Path = $exe; CommandLine = '"x" -m voxa_client' })
[void]$global:VoxaFakeProcesses.Add([pscustomobject]@{ Name = 'pythonw.exe'; Id = 8; Path = 'C:\Tools\pythonw.exe'; CommandLine = 'other' })
"""

RECORDING = r"""
$cap = Join-Path (Get-VoxaConfig).InstallDir 'client\capture\bin\VoxaCapture.exe'
[void]$global:VoxaFakeProcesses.Add([pscustomobject]@{ Name = 'VoxaCapture.exe'; Id = 9; Path = $cap; CommandLine = 'record' })
"""

# Runs the normal install steps (update, client stand-in, real engine steps).
INSTALL_RUN = """
function global:Invoke-Run {
    $before = @(Get-VoxaFacadeCalls).Count
    $cfg = Get-VoxaConfig
    $state = Get-VoxaInstallState -Config $cfg
    $steps = Get-VoxaInstallSteps -Config $cfg -State $state
    $run = Invoke-VoxaSteps -Steps $steps -Context @{ Config = $cfg; State = $state }
    $calls = @(Get-VoxaFacadeCalls | Select-Object -Skip $before)
    [pscustomobject]@{
        Kind = $state.Kind; NeedsRefresh = $state.NeedsRefresh; Outcome = $run.Outcome
        Steps = @($run.Steps | ForEach-Object { "$($_.Name)=$($_.Result)" })
        Messages = @($run.Steps | Where-Object { $_.Message } | ForEach-Object { "$($_.Name): $($_.Message)" })
        Mutating = @($calls | Where-Object { $_.Mutating } | ForEach-Object {
            if ($_.Name -like 'wsl*') { "$($_.Name) $(@($_.Arguments.ArgumentList)[-1] -replace '(?s)\\n.*$', '')" } else { $_.Name } })
        Version = Get-VoxaInstalledVersion -Config $cfg
        Ups = $global:VoxaFakeVm.Ups; Gpu = $global:VoxaFakeVm.Gpu
        Processes = @($global:VoxaFakeProcesses | ForEach-Object { $_.Id })
    }
}
"""

UNINSTALL_RUN = """
function global:Invoke-Uninstall {
    $before = @(Get-VoxaFacadeCalls).Count
    $cfg = Get-VoxaConfig
    $state = Get-VoxaInstallState -Config $cfg
    $run = Invoke-VoxaSteps -Steps @(Get-VoxaUninstallSteps -Config $cfg -State $state) -Context @{ Config = $cfg; State = $state }
    $calls = @(Get-VoxaFacadeCalls | Select-Object -Skip $before)
    [pscustomobject]@{
        Outcome = $run.Outcome
        Steps = @($run.Steps | ForEach-Object { "$($_.Name)=$($_.Result)" })
        Messages = @($run.Steps | Where-Object { $_.Message } | ForEach-Object { "$($_.Name): $($_.Message)" })
        Mutating = @($calls | Where-Object { $_.Mutating } | ForEach-Object {
            if ($_.Name -like 'wsl*') { "$($_.Name) $(@($_.Arguments.ArgumentList)[-1] -replace '(?s)\\n.*$', '')" }
            elseif ($_.Name -eq 'wsl.change') { $_.Name } else { $_.Name } })
        WslArgs = @($calls | Where-Object { $_.Name -like 'wsl*' } | ForEach-Object { @($_.Arguments.ArgumentList)[0..1] -join ' ' })
        BackupPath = $state.BackupPath; BackupChoice = $state.BackupChoice; PendingChoice = $state.PendingChoice
        Prompts = @($global:VoxaFakePrompts)
        Distros = @($global:VoxaFakeVm.Distros)
        Tasks = @($global:VoxaFakeTasks.Keys)
        Shortcuts = @($global:VoxaFakeShortcuts.Keys | Sort-Object)
        Processes = @($global:VoxaFakeProcesses | ForEach-Object { $_.Id })
    }
}
"""

# An installed VOXA: task, shortcuts of P2 and P5, running client, data in DataDir.
INSTALLED = r"""
$cfg = Get-VoxaConfig
$global:VoxaFakeTasks['VOXA Engine'] = [pscustomobject]@{ TaskName = 'VOXA Engine'; State = 'Running'
    Actions = @([pscustomobject]@{ Execute = 'C:\Windows\System32\conhost.exe'; Arguments = '--headless wsl.exe -d VOXA --exec sleep infinity' }) }
$pythonw = Join-Path $cfg.InstallDir '.venv\Scripts\pythonw.exe'
foreach ($dir in @($cfg.StartMenuDir, $cfg.StartupDir)) {
    Invoke-VoxaFacade -Name 'shortcut.create' -Arguments @{ Path = (Join-Path $dir 'VOXA.lnk'); TargetPath = $pythonw } | Out-Null
}
Invoke-VoxaSteps -Steps @(Get-VoxaUpdateSteps -Config $cfg -State ([pscustomobject]@{ Kind = 'Install'; SourceError = $null })) -Context @{ Config = $cfg } | Out-Null
foreach ($f in @('client.log', 'wsl\ext4.vhdx', 'downloads\x.part', 'wsl-reboot-pending.txt')) {
    $p = Join-Path $cfg.DataDir $f
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $p) | Out-Null
    [IO.File]::WriteAllText($p, 'x')
}
""" + PROCESSES


def pending(tmp_path: Path, audio: bool = True) -> Path:
    folder = config_paths(tmp_path)["DataDir"] / "besprechungen" / "b-123"
    folder.mkdir(parents=True)
    (folder / "besprechung.json").write_text("{}", encoding="utf-8")
    if audio:
        (folder / "eigene-00003.wav").write_bytes(b"RIFF")
    return folder


def answers(*values: str) -> str:
    return "\n".join(f"[void]$global:VoxaFakeAnswers.Add({ps_quote(v)})" for v in values)


def today_backup(tmp_path: Path) -> Path:
    return config_paths(tmp_path)["BackupDir"] / f"VOXA-Sicherung-{datetime.date.today():%Y-%m-%d}.tar.gz"


# ------------------------------------------------------------ install state

def test_install_state_detects_new_existing_and_same_installation(tmp_path: Path) -> None:
    release = setup(tmp_path, source=NEW, installed=None)
    result = run_installer_ps(tmp_path, r"""
$out = @{}
$cfg = Get-VoxaConfig
$out.New = Get-VoxaInstallState -Config $cfg
$out.NewSteps = @(Get-VoxaUpdateSteps -Config $cfg -State $out.New | ForEach-Object { $_.Name })
Sync-VoxaClientFiles -SourceDir $cfg.SourceDir -InstallDir $cfg.InstallDir
Set-VoxaInstalledVersion -Config $cfg -Version '0.1.0'
$out.Older = Get-VoxaInstallState -Config $cfg
$out.UpdateSteps = @(Get-VoxaUpdateSteps -Config $cfg -State $out.Older | ForEach-Object { $_.Name })
Set-VoxaInstalledVersion -Config $cfg -Version '0.2.0'
$out.Same = Get-VoxaInstallState -Config $cfg
[IO.File]::WriteAllText((Join-Path $cfg.SourceDir 'engine\Dockerfile'), 'FROM python:3.13')
$out.SameVersionOtherFiles = Get-VoxaInstallState -Config $cfg
[pscustomobject]$out
""", fakes=machine(release))
    value = result["value"]
    assert value["New"]["Kind"] == "Install" and value["New"]["NeedsRefresh"] is False
    assert value["New"]["InstalledVersion"] is None and value["New"]["SourceVersion"] == NEW
    assert value["NewSteps"] == ["betrieb.startmenue-status", "betrieb.startmenue-deinstallieren"]
    assert value["Older"]["Kind"] == "Update" and value["Older"]["NeedsRefresh"] is True
    assert value["Older"]["InstalledVersion"] == OLD
    assert value["UpdateSteps"] == ["betrieb.client", "betrieb.engine", "betrieb.startmenue-status",
                                    "betrieb.startmenue-deinstallieren"]
    # same version: an update run, but nothing to stop; the normal steps still run
    assert value["Same"]["Kind"] == "Update" and value["Same"]["NeedsRefresh"] is False
    assert value["SameVersionOtherFiles"]["NeedsRefresh"] is True
    assert call_names(result, mutating=True) == []


def test_release_without_version_is_reported_not_a_crash(tmp_path: Path) -> None:
    release = setup(tmp_path, source=None, installed=OLD)
    result = run_installer_ps(tmp_path, INSTALL_RUN + CLIENT_STAND_IN + PROCESSES + "Invoke-Run", fakes=machine(release))
    value = result["value"]
    assert value["Kind"] == "Update" and value["NeedsRefresh"] is False
    assert value["Outcome"] == "Failed"
    assert value["Steps"][0] == "betrieb.release=Failed"
    assert all(s.endswith("=Skipped") for s in value["Steps"][1:])
    assert "Die Version des Release ist nicht lesbar (No __version__ in" in value["Messages"][0]
    assert value["Mutating"] == [] and value["Processes"] == [7, 8]


# ------------------------------------------------------------------ update

def test_update_stops_client_rebuilds_engine_and_keeps_volumes(tmp_path: Path) -> None:
    release = setup(tmp_path)
    result = run_installer_ps(tmp_path, INSTALL_RUN + CLIENT_STAND_IN + PROCESSES + "Invoke-Run", fakes=machine(release))
    value = result["value"]
    assert value["Kind"] == "Update" and value["NeedsRefresh"] is True
    assert value["Outcome"] == "Ok", value
    assert value["Version"] == NEW
    # only the client from the install folder is stopped
    assert value["Processes"] == [8]
    mutating = value["Mutating"]
    # client stopped before the copy, engine stopped, then rebuilt with the new files
    assert mutating[:2] == ["process.stop", "wsl.change # voxa:betrieb.engine-stop"]
    assert mutating[-1] == "wsl.change # voxa:compose.up"
    assert value["Ups"] == 1
    up = [c for c in result["calls"] if c["name"] == "wsl.change" and "compose.up" in c["arguments"]["ArgumentList"][-1]][0]
    assert "up -d --build" in up["arguments"]["ArgumentList"][-1]
    assert "engine.compose=Applied" in value["Steps"] and "engine.health=Done" in value["Steps"]
    # transcripts and model stay: nothing removes containers' volumes or the distribution
    for c in result["calls"]:
        if c["name"].startswith("wsl"):
            args = c["arguments"]["ArgumentList"]
            text = " ".join(args)
            assert " down" not in text and "volume rm" not in text and "--unregister" not in text
            if args[0] == "-d":
                assert "-v" not in args[-1].split() and "--volumes" not in args[-1]
    assert "files.remove" not in call_names(result)
    # a run that breaks off after the stop leaves the engine stopped: the console says so
    assert "Die Engine ist angehalten, bis dieser Lauf fertig ist" in result["stdout"]


def test_update_switches_the_gpu_overlay_both_ways(tmp_path: Path) -> None:
    release = setup(tmp_path)
    result = run_installer_ps(tmp_path, INSTALL_RUN + CLIENT_STAND_IN + r"""
$toGpu = Invoke-Run
# next release, driver gone: back to the CPU variant
[IO.File]::WriteAllText((Join-Path (Get-VoxaConfig).SourceDir 'client\voxa_client\__init__.py'), '__version__ = "0.3.0"')
$global:VoxaFakeVm.Smi = $null
$toCpu = Invoke-Run
[pscustomobject]@{ ToGpu = $toGpu; ToCpu = $toCpu }
""", fakes=machine(release, cuda="13.2"))
    value = result["value"]
    assert value["ToGpu"]["Outcome"] == "Ok" and value["ToGpu"]["Gpu"] is True
    assert value["ToCpu"]["Outcome"] == "Ok" and value["ToCpu"]["Gpu"] is False
    assert value["ToCpu"]["Ups"] == 2 and value["ToCpu"]["Version"] == "0.3.0"
    ups = [c["arguments"]["ArgumentList"][-1] for c in result["calls"]
           if c["name"] == "wsl.change" and "compose.up" in c["arguments"]["ArgumentList"][-1]]
    assert "-f compose.yml -f compose.gpu.yml up -d --build" in ups[0]
    assert "-f compose.yml up -d --build" in ups[1] and "compose.gpu.yml" not in ups[1]


def test_second_run_changes_nothing(tmp_path: Path) -> None:
    release = setup(tmp_path)
    result = run_installer_ps(tmp_path, INSTALL_RUN + CLIENT_STAND_IN + PROCESSES + r"""
$first = Invoke-Run
# the client runs again (autostart of P4)
[void]$global:VoxaFakeProcesses.Add([pscustomobject]@{ Name = 'pythonw.exe'; Id = 17; Path = (Join-Path (Get-VoxaConfig).InstallDir '.venv\Scripts\pythonw.exe'); CommandLine = '' })
$second = Invoke-Run
[pscustomobject]@{ First = $first; Second = $second }
""", fakes=machine(release))
    first, second = result["value"]["First"], result["value"]["Second"]
    assert first["Outcome"] == "Ok"
    assert second["NeedsRefresh"] is False and second["Outcome"] == "Ok"
    assert all(s.endswith("=Done") for s in second["Steps"]), second["Steps"]
    assert second["Mutating"] == [] and second["Ups"] == 1
    assert 17 in second["Processes"]


def test_half_run_is_completed_by_the_next_run(tmp_path: Path) -> None:
    release = setup(tmp_path)
    result = run_installer_ps(tmp_path, INSTALL_RUN + CLIENT_STAND_IN + r"""
$first = Invoke-Run
$second = Invoke-Run
[pscustomobject]@{ First = $first; Second = $second }
""", fakes=machine(release, compose_fails=1))
    first, second = result["value"]["First"], result["value"]["Second"]
    # VERSION is already new, the engine is stopped and the build failed
    assert first["Outcome"] == "Failed" and "engine.compose=Failed" in first["Steps"]
    assert first["Version"] == NEW and first["Ups"] == 0
    # same version now: no new stop, but the engine step builds and starts the engine
    assert second["NeedsRefresh"] is False
    assert second["Outcome"] == "Ok", second
    assert "betrieb.engine=Done" in second["Steps"] and "engine.compose=Applied" in second["Steps"]
    assert second["Mutating"] == ["wsl.change # voxa:compose.up"] and second["Ups"] == 1


def test_running_besprechung_stops_the_update_before_any_change(tmp_path: Path) -> None:
    release = setup(tmp_path)
    result = run_installer_ps(tmp_path, INSTALL_RUN + CLIENT_STAND_IN + PROCESSES + RECORDING + "Invoke-Run",
                              fakes=machine(release))
    value = result["value"]
    assert value["Outcome"] == "Failed"
    assert value["Steps"][0] == "betrieb.client=Failed"
    assert "Eine Besprechung wird gerade aufgenommen" in value["Messages"][0]
    assert value["Mutating"] == [] and value["Processes"] == [7, 8, 9]
    assert value["Version"] == OLD


def test_dry_run_of_an_update_lists_the_steps_and_changes_nothing(tmp_path: Path) -> None:
    release = setup(tmp_path)
    result = run_installer_ps(tmp_path, CLIENT_STAND_IN + PROCESSES + r"""
Set-VoxaReadOnly $true
$cfg = Get-VoxaConfig
$state = Get-VoxaInstallState -Config $cfg
$run = Invoke-VoxaSteps -Steps (Get-VoxaInstallSteps -Config $cfg -State $state) -Context @{ Config = $cfg; State = $state } -DryRun
Set-VoxaReadOnly $false
@($run.Steps | ForEach-Object { "$($_.Name)=$($_.Result)" })
""", fakes=machine(release))
    steps = result["value"]
    assert steps[:5] == ["betrieb.client=WouldApply", "betrieb.engine=WouldApply", "betrieb.startmenue-status=WouldApply",
                         "betrieb.startmenue-deinstallieren=WouldApply", "client=WouldApply"]
    assert call_names(result, mutating=True) == []
    assert "[WOULD] Container des Compose-Projekts voxa in VOXA anhalten" in result["stdout"]


# ------------------------------------------------- start menu, payload

def test_start_menu_entries_run_the_installer_copy(tmp_path: Path) -> None:
    release = setup(tmp_path, installed=None)
    paths = config_paths(tmp_path)
    result = run_installer_ps(tmp_path, r"""
$cfg = Get-VoxaConfig
$steps = @(Get-VoxaUpdateSteps -Config $cfg -State (Get-VoxaInstallState -Config $cfg))
$first = Invoke-VoxaSteps -Steps $steps -Context @{ Config = $cfg }
$second = Invoke-VoxaSteps -Steps $steps -Context @{ Config = $cfg }
[pscustomobject]@{
    First = @($first.Steps | ForEach-Object { $_.Result }); Second = @($second.Steps | ForEach-Object { $_.Result })
    Shortcuts = @($global:VoxaFakeShortcuts.GetEnumerator() | Sort-Object Key | ForEach-Object {
        [pscustomobject]@{ Path = $_.Key; Target = $_.Value.TargetPath; Arguments = $_.Value.Arguments; WorkingDirectory = $_.Value.WorkingDirectory } })
    PowerShell = Get-VoxaPowerShellPath
}
""", fakes=machine(release))
    value = result["value"]
    assert value["First"] == ["Applied", "Applied"] and value["Second"] == ["Done", "Done"]
    script = paths["InstallDir"] / "scripts" / "installer" / "voxa-installer.ps1"
    by_name = {Path(s["Path"]).name: s for s in value["Shortcuts"]}
    assert set(by_name) == {"VOXA Status.lnk", "VOXA deinstallieren.lnk"}
    for name, switch in (("VOXA Status.lnk", "-Check"), ("VOXA deinstallieren.lnk", "-Uninstall")):
        s = by_name[name]
        assert Path(s["Path"]).parent == paths["StartMenuDir"]
        assert s["Target"] == value["PowerShell"]
        assert s["Arguments"] == f'-NoProfile -ExecutionPolicy Bypass -File "{script}" {switch} -Pause'
        # never inside the install folder, which -Uninstall removes
        assert s["WorkingDirectory"] == str(paths["BackupDir"])
    assert call_names(result, mutating=True) == ["shortcut.create", "shortcut.create"]


def test_payload_carries_the_installer_but_not_its_tests(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, r"""
$repo = (Get-VoxaConfig).SourceDir
@(Get-VoxaPayloadFiles -Root $repo | Where-Object { $_ -like 'scripts\*' -or $_ -like '*.cmd' })
""")
    files = set(result["value"])
    expected = {f"scripts\\installer\\{p.name}" for p in INSTALLER.iterdir() if p.is_file()}
    assert files == expected
    assert "scripts\\installer\\voxa-installer.ps1" in files and "scripts\\installer\\voxa-admin.ps1" in files


def test_installer_copy_run_from_install_dir_copies_nothing(tmp_path: Path) -> None:
    # "VOXA Status" runs the copy: SourceDir is InstallDir, nothing to copy or refresh
    setup(tmp_path, source=NEW, installed=NEW)
    install = config_paths(tmp_path)["InstallDir"]
    result = run_installer_ps(tmp_path, r"""
$c = Get-VoxaConfig
$o = @{}
foreach ($k in 'InstallDir','DataDir','StartupDir','StartMenuDir','BackupDir') { $o[$k] = $c[$k] }
$o.SourceDir = $c.InstallDir
Initialize-VoxaConfig -Overrides $o
$cfg = Get-VoxaConfig
$d = Get-VoxaPayloadDiff -SourceDir $cfg.SourceDir -InstallDir $cfg.InstallDir
$s = Get-VoxaInstallState -Config $cfg
[pscustomobject]@{ Copy = @($d.Copy).Count; Remove = @($d.Remove).Count; Kind = $s.Kind; Refresh = $s.NeedsRefresh }
""")
    assert result["value"] == {"Copy": 0, "Remove": 0, "Kind": "Update", "Refresh": False}
    assert install.is_dir()


# --------------------------------------------------------------- uninstall

def uninstall(tmp_path: Path, release: Path, extra: str = "", twice: bool = False, **kw) -> dict:
    body = UNINSTALL_RUN + INSTALLED + extra + "\n$first = Invoke-Uninstall\n"
    body += "$second = Invoke-Uninstall\n" if twice else "$second = $null\n"
    body += "[pscustomobject]@{ First = $first; Second = $second }"
    return run_installer_ps(tmp_path, body, fakes=machine(release, **kw))


ALL_UNINSTALL = ["betrieb.fragen", "betrieb.client", "betrieb.sicherung", "betrieb.aufgabe",
                 "betrieb.distribution", "betrieb.verknuepfungen", "betrieb.ordner"]


def test_uninstall_with_backup_removes_everything_of_voxa_only(tmp_path: Path) -> None:
    release = setup(tmp_path, installed=NEW)
    paths = config_paths(tmp_path)
    result = uninstall(tmp_path, release, answers(""))  # Enter: default is backup
    value = result["value"]["First"]
    assert value["Outcome"] == "Ok", value
    assert value["Steps"] == [f"{n}=Applied" for n in ALL_UNINSTALL]
    assert value["BackupChoice"] == "Backup" and len(value["Prompts"]) == 1
    assert "Transkripte vorher sichern nach" in value["Prompts"][0] and "VOXA-Sicherung-<Datum>.tar.gz" in value["Prompts"][0]
    # order: client, backup, task, distribution, shortcuts, folders
    assert value["Mutating"] == [
        "process.stop", "wsl.change # voxa:betrieb.sicherung", "scheduledtask.unregister",
        "wsl.change VOXA", "wsl.change VOXA",
        "shortcut.remove", "shortcut.remove", "shortcut.remove", "shortcut.remove",
        "files.remove", "files.remove", "files.remove", "files.remove", "files.remove"]
    backup = Path(value["BackupPath"])
    assert backup == today_backup(tmp_path) and backup.read_text() == "tar-of-voxa-data"
    sicherung = [c for c in result["calls"] if c["name"] == "wsl.change" and "betrieb.sicherung" in c["arguments"]["ArgumentList"][-1]][0]
    script = sicherung["arguments"]["ArgumentList"][-1]
    assert f"src={VOLUME}" in script and "docker stop $ids" in script and "gzip -t" in script
    # only VOXA: other distributions are listed, never addressed
    assert value["Distros"] == ["Ubuntu", "docker-desktop"]
    for args in value["WslArgs"]:
        assert "Ubuntu" not in args and "docker-desktop" not in args
    assert [a for a in value["WslArgs"] if a.startswith("--")] == ["--terminate VOXA", "--unregister VOXA"]
    assert value["Tasks"] == [] and value["Shortcuts"] == [] and value["Processes"] == [8]
    assert not paths["InstallDir"].exists()
    # install.log stays and holds this run; nothing else in DataDir
    assert [p.name for p in paths["DataDir"].iterdir()] == ["install.log"]
    log = (paths["DataDir"] / "install.log").read_text(encoding="utf-8")
    assert "APPLIED\tbetrieb.ordner" in log and f"backup: {backup}" in log
    assert "%APPDATA%\\VOXA" in result["stdout"]


def test_uninstall_without_backup_does_not_ask(tmp_path: Path) -> None:
    release = setup(tmp_path, installed=NEW)
    result = uninstall(tmp_path, release, "Set-VoxaUninstallOptions -NoBackup | Out-Null")
    value = result["value"]["First"]
    assert value["Outcome"] == "Ok"
    assert value["Prompts"] == [] and value["BackupChoice"] == "NoBackup"
    assert value["Steps"][0] == "betrieb.fragen=Done" and value["Steps"][2] == "betrieb.sicherung=Done"
    assert not any("sicherung" in m for m in value["Mutating"])
    assert value["BackupPath"] is None and not list(config_paths(tmp_path)["BackupDir"].glob("*.tar.gz"))
    assert value["Distros"] == ["Ubuntu", "docker-desktop"]


def test_answer_no_skips_the_backup(tmp_path: Path) -> None:
    release = setup(tmp_path, installed=NEW)
    value = uninstall(tmp_path, release, answers("n"))["value"]["First"]
    assert value["Outcome"] == "Ok" and value["BackupChoice"] == "NoBackup"
    assert not any("sicherung" in m for m in value["Mutating"])


def test_backup_switch_does_not_ask_and_switches_exclude_each_other(tmp_path: Path) -> None:
    release = setup(tmp_path, installed=NEW)
    result = uninstall(tmp_path, release, "$conflict = Set-VoxaUninstallOptions -Backup -NoBackup\n"
                                          "Set-VoxaUninstallOptions -Backup | Out-Null")
    value = result["value"]["First"]
    assert value["Prompts"] == [] and value["BackupChoice"] == "Backup"
    assert Path(value["BackupPath"]).is_file()
    conflict = run_installer_ps(tmp_path, "Set-VoxaUninstallOptions -Backup -NoBackup")["value"]
    assert conflict == "-Backup und -NoBackup schliessen sich aus."


def test_failed_backup_removes_nothing(tmp_path: Path) -> None:
    for mode in ("fail", "empty", "missing"):
        sub = tmp_path / mode
        sub.mkdir()
        release = setup(sub, installed=NEW)
        paths = config_paths(sub)
        value = uninstall(sub, release, answers("j"), backup=mode)["value"]["First"]
        assert value["Outcome"] == "Failed"
        assert value["Steps"][2] == "betrieb.sicherung=Failed"
        assert all(s.endswith("=Skipped") for s in value["Steps"][3:])
        assert "Die Sicherung ist fehlgeschlagen" in value["Messages"][0]
        assert "Es wurde nichts entfernt" in value["Messages"][0]
        # still complete: distribution, task, shortcuts, folders
        assert "VOXA" in value["Distros"] and value["Tasks"] == ["VOXA Engine"]
        assert len(value["Shortcuts"]) == 4 and paths["InstallDir"].is_dir()
        assert (paths["DataDir"] / "wsl" / "ext4.vhdx").is_file()
        assert not any(m.startswith(("scheduledtask", "shortcut.remove", "files.remove")) or m == "wsl.change VOXA"
                       for m in value["Mutating"])


def test_unanswered_data_probe_removes_nothing(tmp_path: Path) -> None:
    # VOXA exists but does not answer: unclear whether transcripts are there, so neither
    # the question nor -Backup may be skipped silently; -NoBackup still removes VOXA
    for name, option in (("ask", ""), ("backup", "Set-VoxaUninstallOptions -Backup | Out-Null"),
                         ("nobackup", "Set-VoxaUninstallOptions -NoBackup | Out-Null")):
        sub = tmp_path / name
        sub.mkdir()
        release = setup(sub, installed=NEW)
        value = uninstall(sub, release, option + "\n$global:VoxaFakeVm.DataBroken = $true")["value"]["First"]
        if name == "nobackup":
            assert value["Outcome"] == "Ok" and "VOXA" not in value["Distros"]
            continue
        assert value["Outcome"] == "Failed" and value["Prompts"] == []
        failed = "betrieb.fragen" if name == "ask" else "betrieb.sicherung"
        assert f"{failed}=Failed" in value["Steps"], value["Steps"]
        assert "Die Distribution VOXA antwortet nicht" in value["Messages"][0]
        assert "-Uninstall -NoBackup" in value["Messages"][0]
        assert "VOXA" in value["Distros"] and value["Tasks"] == ["VOXA Engine"]
        assert not any(m.startswith(("scheduledtask", "shortcut.remove", "files.remove", "wsl.change"))
                       for m in value["Mutating"])


def test_existing_backup_of_the_day_is_not_overwritten(tmp_path: Path) -> None:
    release = setup(tmp_path, installed=NEW)
    old = today_backup(tmp_path)
    old.parent.mkdir(parents=True)
    old.write_text("yesterday's run", encoding="utf-8")
    value = uninstall(tmp_path, release, answers("ja"))["value"]["First"]
    assert value["Outcome"] == "Ok"
    new = Path(value["BackupPath"])
    assert new != old and re.fullmatch(r"VOXA-Sicherung-\d{4}-\d{2}-\d{2}-\d{6}\.tar\.gz", new.name)
    assert old.read_text(encoding="utf-8") == "yesterday's run"
    assert new.read_text() == "tar-of-voxa-data"


def test_pending_sections_are_asked_for_and_kept_by_default(tmp_path: Path) -> None:
    release = setup(tmp_path, installed=NEW)
    folder = pending(tmp_path)
    result = uninstall(tmp_path, release, answers("n", ""))
    value = result["value"]["First"]
    assert value["Outcome"] == "Ok" and value["PendingChoice"] == "Keep"
    assert len(value["Prompts"]) == 2 and "Diese Abschnitte loeschen? [j/N]" in value["Prompts"][1]
    assert "1 Besprechung(en) mit noch nicht uebertragenen Abschnitten" in result["stdout"]
    assert (folder / "eigene-00003.wav").is_file()
    assert sorted(p.name for p in config_paths(tmp_path)["DataDir"].iterdir()) == ["besprechungen", "install.log"]
    assert "Noch nicht uebertragene Abschnitte bleiben in" in result["stdout"]


def test_pending_sections_are_deleted_only_after_yes(tmp_path: Path) -> None:
    release = setup(tmp_path, installed=NEW)
    pending(tmp_path)
    value = uninstall(tmp_path, release, answers("n", "j"))["value"]["First"]
    assert value["Outcome"] == "Ok" and value["PendingChoice"] == "Delete"
    assert [p.name for p in config_paths(tmp_path)["DataDir"].iterdir()] == ["install.log"]


def test_meeting_folder_without_audio_needs_no_question(tmp_path: Path) -> None:
    release = setup(tmp_path, installed=NEW)
    pending(tmp_path, audio=False)
    value = uninstall(tmp_path, release, "Set-VoxaUninstallOptions -NoBackup | Out-Null")["value"]["First"]
    assert value["Outcome"] == "Ok" and value["Prompts"] == []
    assert [p.name for p in config_paths(tmp_path)["DataDir"].iterdir()] == ["install.log"]


def test_second_uninstall_is_harmless(tmp_path: Path) -> None:
    release = setup(tmp_path, installed=NEW)
    result = uninstall(tmp_path, release, answers(""), twice=True)
    second = result["value"]["Second"]
    assert second["Outcome"] == "Ok"
    assert second["Steps"] == [f"{n}=Done" for n in ALL_UNINSTALL]
    assert second["Mutating"] == [] and second["Prompts"] == result["value"]["First"]["Prompts"]


def test_recording_besprechung_stops_the_uninstall(tmp_path: Path) -> None:
    release = setup(tmp_path, installed=NEW)
    value = uninstall(tmp_path, release, "Set-VoxaUninstallOptions -Backup | Out-Null\n" + RECORDING)["value"]["First"]
    assert value["Outcome"] == "Failed" and value["Steps"][1] == "betrieb.client=Failed"
    assert value["Mutating"] == [] and "VOXA" in value["Distros"]


def test_foreign_task_and_shortcuts_are_left_alone(tmp_path: Path) -> None:
    release = setup(tmp_path, installed=NEW)
    foreign = r"""
$global:VoxaFakeTasks['VOXA Engine'].Actions = @([pscustomobject]@{ Execute = 'wsl.exe'; Arguments = '-d Ubuntu --exec sleep infinity' })
$lnk = Join-Path (Get-VoxaConfig).StartupDir 'VOXA.lnk'
$global:VoxaFakeShortcuts[$lnk].TargetPath = 'C:\Users\k\VOXA\.venv\Scripts\pythonw.exe'
Set-VoxaUninstallOptions -NoBackup | Out-Null
"""
    value = uninstall(tmp_path, release, foreign)["value"]["First"]
    assert value["Outcome"] == "Ok"
    assert "betrieb.aufgabe=Done" in value["Steps"] and value["Tasks"] == ["VOXA Engine"]
    assert value["Shortcuts"] == [str(config_paths(tmp_path)["StartupDir"] / "VOXA.lnk")]


def test_uninstall_dry_run_lists_every_step_and_asks_nothing(tmp_path: Path) -> None:
    release = setup(tmp_path, installed=NEW)
    pending(tmp_path)
    result = run_installer_ps(tmp_path, INSTALLED + r"""
Set-VoxaReadOnly $true
$cfg = Get-VoxaConfig
$state = Get-VoxaInstallState -Config $cfg
$run = Invoke-VoxaSteps -Steps @(Get-VoxaUninstallSteps -Config $cfg -State $state) -Context @{ Config = $cfg; State = $state } -DryRun
Set-VoxaReadOnly $false
[pscustomobject]@{ Steps = @($run.Steps | ForEach-Object { "$($_.Name)=$($_.Result)" }); Prompts = @($global:VoxaFakePrompts) }
""", fakes=machine(release))
    value = result["value"]
    assert value["Steps"] == [f"{n}=WouldApply" for n in ALL_UNINSTALL]
    assert value["Prompts"] == []
    before = len([c for c in result["calls"] if c["mutating"]])
    assert before == 4  # the shortcuts of the INSTALLED setup, before read-only
    assert "[WOULD] wsl --terminate VOXA und wsl --unregister VOXA" in result["stdout"]
    assert config_paths(tmp_path)["InstallDir"].is_dir()


def test_uninstall_halts_on_a_pilot_before_any_step(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, r"""
Invoke-VoxaInstaller -Uninstall -ScriptPath 'C:\x\voxa-installer.ps1'
""", fakes="Set-VoxaFakeWsl -Distributions @{ Ubuntu = @('voxa'); VOXA = @('voxa') }")
    value = result["value"]
    assert value["ExitCode"] == 2 and value["Halted"] is True and value["Steps"] == []
    assert call_names(result, mutating=True) == []
    assert "Der Installer haelt hier an und aendert nichts." in result["stdout"]


def test_folder_removal_refuses_paths_outside_its_folders(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, r"""
Set-VoxaFake -Name 'files.remove' -ScriptBlock { param([string]$Path) 'removed' }
try { Remove-VoxaOwnPath -Config (Get-VoxaConfig) -Path 'C:\Users'; 'removed' } catch { $_.Exception.Message }
""")
    assert result["value"].startswith("Refusing to remove C:\\Users")
    assert "files.remove" not in call_names(result)


# ------------------------------------------------------------------- check

CHECK = r"""
Set-VoxaReadOnly $true
$cfg = Get-VoxaConfig
$code = Invoke-VoxaCheck -Config $cfg -State (Get-VoxaInstallState -Config $cfg)
Set-VoxaReadOnly $false
$code
"""

TASK = r"""
$global:VoxaFakeTasks['VOXA Engine'] = [pscustomobject]@{ TaskName = 'VOXA Engine'; State = 'Running'
    Actions = @([pscustomobject]@{ Execute = (Get-VoxaSystemPath 'conhost.exe'); Arguments = '--headless wsl.exe -d VOXA --exec sleep infinity' }) }
"""

LOGS = r"""
foreach ($f in 'install.log', 'client.log') {
    New-Item -ItemType Directory -Force -Path (Get-VoxaConfig).DataDir | Out-Null
    [IO.File]::WriteAllText((Join-Path (Get-VoxaConfig).DataDir $f), 'x')
}
"""


def check_lines(result: dict) -> list[str]:
    return [line.strip() for line in result["stdout"].splitlines() if re.match(r"\s+\[(OK|WARN|FEHLER)\]", line)]


def test_check_all_fine(tmp_path: Path) -> None:
    release = setup(tmp_path, installed=NEW)
    result = run_installer_ps(tmp_path, TASK + LOGS + PROCESSES + CHECK, fakes=machine(release, cuda="13.2"))
    lines = check_lines(result)
    assert result["value"] == 0
    assert lines == [
        "[OK] WSL 2.7.13: bereit",
        "[OK] Distribution VOXA: vorhanden (WSL 2)",
        "[OK] GPU: NVIDIA-GPU mit CUDA 13.2, Treiber 596.72",
        "[OK] Engine: erreichbar (http://127.0.0.1:8080)",
        "[OK] Aufgabe 'VOXA Engine': vorhanden (Running)",
        f"[OK] Client: Version {NEW} in {config_paths(tmp_path)['InstallDir']}",
        "[OK] Client: laeuft",
        f"[OK] install.log: {config_paths(tmp_path)['DataDir'] / 'install.log'}",
        f"[OK] client.log: {config_paths(tmp_path)['DataDir'] / 'client.log'}",
        "[OK] Ergebnis: alles in Ordnung",
    ]
    assert call_names(result, mutating=True) == []
    result["stdout"].encode("ascii")


def test_check_nothing_installed(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, CHECK)  # clean machine: no WSL, no GPU
    lines = check_lines(result)
    assert result["value"] == 1
    assert lines[0].startswith("[FEHLER] WSL: nicht installiert")
    assert "[FEHLER] Distribution VOXA: fehlt" in lines
    assert "[WARN] GPU: Keine NVIDIA-GPU gefunden (nvidia-smi fehlt); die Engine laeuft auf der CPU (langsamer)" in lines
    assert "[FEHLER] Engine: unter http://127.0.0.1:8080 nicht erreichbar" in lines
    assert "[FEHLER] Aufgabe 'VOXA Engine': fehlt" in lines
    assert any(line.startswith("[FEHLER] Client: nicht installiert") for line in lines)
    assert "[WARN] Client: laeuft nicht (starten im Startmenue mit VOXA)" in lines
    assert lines[-1] == "[FEHLER] Ergebnis: 5 Fehler, 4 Hinweis(e)"
    assert call_names(result, mutating=True) == []
    assert not config_paths(tmp_path)["DataDir"].exists()


def test_check_warnings_only_exit_zero(tmp_path: Path) -> None:
    # CPU, model still loading, client not running, pending sections, newer release unpacked
    release = setup(tmp_path, source=NEW, installed=OLD)
    pending(tmp_path)
    fakes = machine(release) + r"""
Set-VoxaFake -Name 'http.get' -ScriptBlock { param([string]$Url, [int]$TimeoutSeconds)
    [pscustomobject]@{ StatusCode = 200; Body = '{"status":"degraded","speaches":{"reachable":true,"model_available":false}}'; Error = $null } }
"""
    result = run_installer_ps(tmp_path, TASK + LOGS + CHECK, fakes=fakes)
    lines = check_lines(result)
    assert result["value"] == 0
    assert "[WARN] Engine: erreichbar, das Sprachmodell fehlt noch (wird beim ersten Start geladen)" in lines
    assert f"[WARN] Client: das entpackte Release hat Version {NEW}; zum Aktualisieren den Installer ohne Schalter starten" in lines
    assert any(line.startswith("[WARN] Besprechungen: 1 mit noch nicht uebertragenen Abschnitten") for line in lines)
    assert lines[-1] == "[WARN] Ergebnis: kein Fehler, 5 Hinweis(e)"
    assert not any(line.startswith("[FEHLER]") for line in lines)


def test_check_reboot_pending_foreign_engine_and_foreign_task(tmp_path: Path) -> None:
    release = setup(tmp_path, installed=NEW)
    fakes = machine(release, distros="'Ubuntu'") + r"""
Set-VoxaFake -Name 'system.bootTime' -ScriptBlock { 'boot-1' }
New-Item -ItemType Directory -Force -Path (Get-VoxaConfig).DataDir | Out-Null
[IO.File]::WriteAllText((Join-Path (Get-VoxaConfig).DataDir 'wsl-reboot-pending.txt'), 'boot-1')
$global:VoxaFakeTasks['VOXA Engine'] = [pscustomobject]@{ TaskName = 'VOXA Engine'; State = 'Ready'
    Actions = @([pscustomobject]@{ Execute = 'wsl.exe'; Arguments = '-d Ubuntu --exec sleep infinity' }) }
"""
    lines = check_lines(run_installer_ps(tmp_path, CHECK, fakes=fakes))
    assert lines[0] == "[WARN] WSL 2.7.13: Neustart von Windows steht noch aus"
    # the pilot answers on the port, but there is no distribution VOXA
    assert "[WARN] Engine: unter http://127.0.0.1:8080 antwortet eine andere Engine (Pilot?), nicht die von VOXA" in lines
    assert "[FEHLER] Aufgabe 'VOXA Engine': vorhanden, startet aber nicht wie erwartet die Distribution VOXA" in lines


def test_check_through_the_installer_returns_its_exit_code_and_writes_nothing(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, r"""
Invoke-VoxaInstaller -Check -ScriptPath 'C:\x\voxa-installer.ps1'
""")
    value = result["value"]
    assert value["Mode"] == "Check" and value["ExitCode"] == 1
    assert call_names(result, mutating=True) == []
    assert "Zustand von VOXA" in result["stdout"]
    assert not config_paths(tmp_path)["DataDir"].exists()


def test_installer_script_knows_the_new_switches() -> None:
    text = (INSTALLER / "voxa-installer.ps1").read_text(encoding="ascii")
    for switch in ("[switch]$Backup", "[switch]$NoBackup", "[switch]$Pause"):
        assert switch in text
    assert "Set-VoxaUninstallOptions -Backup:$Backup -NoBackup:$NoBackup" in text
    assert "if ($Resume -or $Pause)" in text


def test_placeholders_still_cover_the_package_functions() -> None:
    # tests of the run itself replace P5 with PLACEHOLDER_PACKAGES
    for name in ("Get-VoxaInstallState", "Get-VoxaUpdateSteps", "Get-VoxaUninstallSteps", "Invoke-VoxaCheck"):
        assert f"function {name}" in PLACEHOLDER_PACKAGES
