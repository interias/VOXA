"""Tests for the engine steps of the installer (scripts/installer/engine.psm1, package P3).

A fake machine ($global:VoxaFakeMachine) answers wsl.exe, the admin action,
the image download, nvidia-smi and /api/health; the bash scripts in the
distribution are told apart by their first line (# voxa:<name>). Covered: GPU
detected / not detected / driver too old, WSL missing (restart via RunOnce,
second run continues) / present / too old, distribution present / missing,
image checksum and offline image, other distributions untouched, waiting for
health with progress, time limit and a failed model-init, -DryRun and
idempotence. Nothing here touches WSL, UAC or the network.
"""

from __future__ import annotations

from pathlib import Path

from installer_harness import call_names, config_paths, run_installer_ps

SHA = "bb415d824822c4b878125729af451a5d18fb13d1cf5cbed9a7393ad64ac6039e"
IMAGE = "ubuntu-24.04.5-wsl-amd64.wsl"
CPU_HINT = "VOXA nutzt die CPU-Variante; Diktate dauern damit deutlich laenger."


def nvidia(cuda: str | None) -> str:
    """nvidia-smi fake: None = not installed, otherwise the CUDA version of the driver."""
    if cuda is None:
        return ""  # clean machine: nvidia-smi.exe not found
    return f"""
Set-VoxaFake -Name 'nvidia-smi' -ScriptBlock {{
    param([string[]]$ArgumentList)
    New-VoxaFakeProcessResult -Output '| NVIDIA-SMI 596.72   Driver Version: 596.72   CUDA Version: {cuda}     |'
}}
"""


def machine(wsl: str | None = None, distros: str = "", reboot: bool = False, cuda: str | None = None,
            image: str = "good", health_after: int = 30, model_init: str = "running 0") -> str:
    """Fakes of a machine. wsl: installed WSL version or None; distros: PowerShell list of
    names already there (e.g. "'Ubuntu','docker-desktop'"); reboot: installing WSL needs a
    restart; image: content the download writes ('good' has the pinned SHA256);
    health_after: seconds after compose up until /api/health says ok."""
    wsl_ps = "$null" if wsl is None else f"'{wsl}'"
    return f"""
Set-VoxaFakeElevated
$global:VoxaFakeMachine = @{{
    Wsl = {wsl_ps}; StatusOk = ($null -ne {wsl_ps}); NeedsReboot = ${str(reboot).lower()}; Pending = $false; Boot = 'boot-1'
    Distros = (New-Object System.Collections.ArrayList); Conf = $false; Systemd = $false; Docker = $false; Nvidia = $false
    Compose = $false; ComposeGpu = $null; ComposeAt = 0; Clock = 0; HealthAfter = {health_after}; ModelInit = '{model_init}'
    Image = '{image}'; Sleeps = 0
}}
foreach ($n in @({distros})) {{ [void]$global:VoxaFakeMachine.Distros.Add($n) }}

function global:Get-VoxaFakeScriptName([string[]]$ArgumentList) {{
    # '-d <distro> -u root --exec bash -lc <script>' -> 'systemd.test' etc.
    if ($ArgumentList.Count -eq 8 -and $ArgumentList[0] -eq '-d' -and $ArgumentList[4] -eq '--exec') {{
        $m = [regex]::Match($ArgumentList[7], '^# voxa:(\\S+)')
        if ($m.Success) {{ return @($ArgumentList[1], $m.Groups[1].Value) }}
    }}
    return $null
}}

Set-VoxaFake -Name 'wsl' -ScriptBlock {{
    param([string[]]$ArgumentList, [int]$TimeoutSeconds)
    $M = $global:VoxaFakeMachine
    $line = $ArgumentList -join ' '
    if ($null -eq $M.Wsl) {{ return New-VoxaFakeProcessResult -ExitCode -1 -ErrorText 'wsl.exe not found' }}
    if ($line -eq '--version') {{ return New-VoxaFakeProcessResult -Output "WSL-Version: $($M.Wsl).0`nKernelversion: 6.6.87.2-1" }}
    if ($line -eq '--status') {{
        if ($M.StatusOk) {{ return New-VoxaFakeProcessResult -Output 'Standardversion: 2' }}
        return New-VoxaFakeProcessResult -ExitCode 1 -Output 'Bitte Computer neu starten.'
    }}
    if ($line -eq '-l -v') {{
        if ($M.Distros.Count -eq 0) {{ return New-VoxaFakeProcessResult -ExitCode -1 -Output 'Keine Distributionen installiert.' }}
        $rows = @('  NAME      STATE           VERSION')
        $first = $true
        foreach ($n in $M.Distros) {{
            $mark = ' '
            if ($first) {{ $mark = '*' }}
            $rows += ('{{0}} {{1,-15}} {{2,-15}} 2' -f $mark, $n, 'Stopped')
            $first = $false
        }}
        return New-VoxaFakeProcessResult -Output ($rows -join "`n")
    }}
    $s = Get-VoxaFakeScriptName $ArgumentList
    if ($null -eq $s -or -not ($M.Distros -contains $s[0])) {{ return New-VoxaFakeProcessResult -ExitCode -1 -ErrorText "unexpected: wsl $line" }}
    $ok = $false
    switch ($s[1]) {{
        'systemd.test' {{ $ok = ($M.Conf -and $M.Systemd) }}
        'docker.test' {{ $ok = $M.Docker }}
        'nvidia.test' {{ $ok = $M.Nvidia }}
        'compose.test' {{ if ($M.Compose) {{ return New-VoxaFakeProcessResult -Output "speaches`nengine`n" }} }}
        'health.progress' {{
            $bytes = [Math]::Min([long]1600MB, [long]($M.Clock - $M.ComposeAt) * 80MB)
            return New-VoxaFakeProcessResult -Output "$bytes`n$($M.ModelInit)`n"
        }}
    }}
    if ($ok) {{ return New-VoxaFakeProcessResult }}
    return New-VoxaFakeProcessResult -ExitCode 1
}}

Set-VoxaFake -Name 'wsl.change' -ScriptBlock {{
    param([string[]]$ArgumentList, [int]$TimeoutSeconds)
    $M = $global:VoxaFakeMachine
    $line = $ArgumentList -join ' '
    if ($line -eq '--install --no-distribution --web-download') {{
        $M.Wsl = '2.7.13'
        $M.Pending = $M.NeedsReboot
        $M.StatusOk = -not $M.NeedsReboot
        return New-VoxaFakeProcessResult -Output 'Vorgang erfolgreich.'
    }}
    if ($line -eq '--update --web-download') {{ $M.Wsl = '2.7.13'; return New-VoxaFakeProcessResult }}
    if ($ArgumentList[0] -eq '--import') {{
        if (-not (Test-Path -LiteralPath $ArgumentList[3])) {{ return New-VoxaFakeProcessResult -ExitCode 1 -ErrorText 'no image' }}
        [void]$M.Distros.Add($ArgumentList[1])
        return New-VoxaFakeProcessResult
    }}
    if ($ArgumentList[0] -eq '--terminate') {{ if ($M.Conf) {{ $M.Systemd = $true }}; return New-VoxaFakeProcessResult }}
    $s = Get-VoxaFakeScriptName $ArgumentList
    if ($null -eq $s -or -not ($M.Distros -contains $s[0])) {{ return New-VoxaFakeProcessResult -ExitCode -1 -ErrorText "unexpected: wsl $line" }}
    switch ($s[1]) {{
        'systemd.apply' {{ $M.Conf = $true }}
        'docker.apply' {{ $M.Docker = $true }}
        'nvidia.apply' {{ $M.Nvidia = $true }}
        'compose.up' {{ $M.Compose = $true; $M.ComposeAt = $M.Clock; $M.ComposeGpu = ($ArgumentList[7] -match 'compose\\.gpu\\.yml') }}
        default {{ return New-VoxaFakeProcessResult -ExitCode 1 -ErrorText "unexpected script $($s[1])" }}
    }}
    return New-VoxaFakeProcessResult
}}

Set-VoxaFake -Name 'windows.features' -ScriptBlock {{
    $state = 'Enabled'
    if ($global:VoxaFakeMachine.Pending) {{ $state = 'EnablePending' }}
    @{{ 'Microsoft-Windows-Subsystem-Linux' = 'Enabled'; VirtualMachinePlatform = $state }}
}}
Set-VoxaFake -Name 'system.bootTime' -ScriptBlock {{ $global:VoxaFakeMachine.Boot }}
Set-VoxaFake -Name 'http.download' -ScriptBlock {{
    param([string]$Url, [string]$Path, [int]$TimeoutSeconds)
    [IO.File]::WriteAllText($Path, $global:VoxaFakeMachine.Image)
}}
Set-VoxaFake -Name 'file.sha256' -ScriptBlock {{
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) {{ return $null }}
    if ([IO.File]::ReadAllText($Path) -eq 'good') {{ return '{SHA}' }}
    return 'deadbeef'
}}
Set-VoxaFake -Name 'time.now' -ScriptBlock {{ ([DateTime]'2026-10-26T08:00:00').AddSeconds($global:VoxaFakeMachine.Clock) }}
Set-VoxaFake -Name 'time.sleep' -ScriptBlock {{
    param([int]$Seconds)
    $global:VoxaFakeMachine.Clock += $Seconds
    $global:VoxaFakeMachine.Sleeps++
}}
Set-VoxaFake -Name 'http.get' -ScriptBlock {{
    param([string]$Url, [int]$TimeoutSeconds)
    $M = $global:VoxaFakeMachine
    if (-not $M.Compose) {{ return [pscustomobject]@{{ StatusCode = 0; Body = ''; Error = 'not reachable' }} }}
    $status = 'degraded'
    if ($M.Clock - $M.ComposeAt -ge $M.HealthAfter) {{ $status = 'ok' }}
    [pscustomobject]@{{ StatusCode = 200; Body = ('{{"status":"' + $status + '"}}'); Error = $null }}
}}
""" + nvidia(cuda)


# Builds the engine steps, runs them and returns the run, the facade calls of
# this run and the machine. Release content in the install folder (P2).
RUN = """
$config = Get-VoxaConfig
New-Item -ItemType Directory -Force -Path (Join-Path $config.InstallDir 'engine') | Out-Null
foreach ($f in @('compose.yml', 'compose.gpu.yml')) { Set-Content -LiteralPath (Join-Path $config.InstallDir $f) -Value '' }
function global:Invoke-EngineRun {
    $before = @(Get-VoxaFacadeCalls).Count
    $steps = @(Get-VoxaEngineSteps -Config (Get-VoxaConfig) -State ([pscustomobject]@{ Kind = 'Install' }))
    $run = Invoke-VoxaSteps -Steps $steps -Context @{ Config = (Get-VoxaConfig); State = [pscustomobject]@{ Kind = 'Install' } }
    $calls = @(Get-VoxaFacadeCalls | Select-Object -Skip $before)
    [pscustomobject]@{
        Outcome = $run.Outcome
        Steps = @($run.Steps | ForEach-Object { "$($_.Name)=$($_.Result)" })
        Messages = @($run.Steps | Where-Object { $_.Message } | ForEach-Object { "$($_.Name): $($_.Message)" })
        Mutating = @($calls | Where-Object { $_.Mutating } | ForEach-Object {
            if ($_.Name -like 'wsl*') { "$($_.Name) $(@($_.Arguments.ArgumentList) -join ' ')" } else { $_.Name } })
    }
}
"""

ALL_CPU = ["engine.wsl", "engine.image", "engine.distro", "engine.systemd", "engine.docker", "engine.compose", "engine.health"]


def steps_with(run: dict, result: str) -> list[str]:
    return [s.split("=")[0] for s in run["Steps"] if s.endswith("=" + result)]


def log_text(tmp_path: Path) -> str:
    return (config_paths(tmp_path)["DataDir"] / "install.log").read_text(encoding="utf-8")


# ------------------------------------------------------------------- GPU

def test_gpu_decision_detected_missing_and_driver_too_old(tmp_path: Path) -> None:
    cases = {"Missing": None, "TooOld": "12.4", "Exact": "12.6", "New": "13.2"}
    body = ["$out = @{}"]
    for name, cuda in cases.items():
        body.append(nvidia(cuda) if cuda else
                     "Set-VoxaFake -Name 'nvidia-smi' -ScriptBlock { param([string[]]$ArgumentList) New-VoxaFakeProcessResult -ExitCode -1 }")
        body.append(f"$d = Get-VoxaGpuDecision -Config (Get-VoxaConfig)")
        body.append(f"$out.{name} = @($d.Gpu, $d.CudaVersion, $d.Reason)")
        body.append(f"$out.{name}Steps = @(Get-VoxaEngineSteps -Config (Get-VoxaConfig) -State ([pscustomobject]@{{ Kind = 'Install' }}) | ForEach-Object {{ $_.Name }})")
    body.append("[pscustomobject]$out")
    result = run_installer_ps(tmp_path, "\n".join(body))
    value = result["value"]
    assert value["Missing"][0] is False and "nvidia-smi fehlt" in value["Missing"][2]
    assert value["TooOld"][:2] == [False, "12.4"] and "Treiber zu alt" in value["TooOld"][2]
    assert value["Exact"][:2] == [True, "12.6"]
    assert value["New"][:2] == [True, "13.2"]
    assert value["MissingSteps"] == ALL_CPU and value["TooOldSteps"] == ALL_CPU
    assert value["NewSteps"] == ALL_CPU[:5] + ["engine.nvidia"] + ALL_CPU[5:]
    # the CPU hint word for word on the console and in install.log
    assert result["stdout"].count(CPU_HINT) == 2
    log = log_text(tmp_path)
    assert log.count(CPU_HINT) == 2 and "cpu: NVIDIA-Treiber zu alt (CUDA 12.4" in log
    assert "gpu: NVIDIA-GPU mit CUDA 13.2" in log
    assert call_names(result, mutating=True) == []


def test_gpu_machine_installs_toolkit_and_starts_with_overlay(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, RUN + """
$r = Invoke-EngineRun
[pscustomobject]@{ Run = $r; Gpu = $global:VoxaFakeMachine.ComposeGpu; Nvidia = $global:VoxaFakeMachine.Nvidia }
""", fakes=machine(wsl="2.7.13", distros="'Ubuntu'", cuda="13.2"))
    value = result["value"]
    assert value["Run"]["Outcome"] == "Ok", value["Run"]
    assert value["Gpu"] is True and value["Nvidia"] is True
    up = [m for m in value["Run"]["Mutating"] if "compose.up" in m][0]
    assert "-f compose.yml -f compose.gpu.yml up -d --build" in up
    assert "/usr/bin/docker compose -p voxa" in up


# --------------------------------------------------- fresh machine, reboot

def test_fresh_machine_restarts_once_then_continues_and_third_run_changes_nothing(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, RUN + """
$out = @{}
$out.First = Invoke-EngineRun
$out.FirstActions = @($global:VoxaFakeElevatedActions)
# started again before the restart: no second UAC prompt, still waiting
$out.Again = Invoke-EngineRun
$out.AgainActions = @($global:VoxaFakeElevatedActions).Count
# Windows restarted: features active, WSL usable
$global:VoxaFakeMachine.Boot = 'boot-2'; $global:VoxaFakeMachine.Pending = $false; $global:VoxaFakeMachine.StatusOk = $true
$out.Second = Invoke-EngineRun
$out.Image = Test-Path (Join-Path (Get-VoxaConfig).DownloadDir 'ubuntu-24.04.5-wsl-amd64.wsl')
$out.Third = Invoke-EngineRun
$out.ElevatedTotal = @($global:VoxaFakeElevatedActions).Count
[pscustomobject]$out
""", fakes=machine(wsl=None, reboot=True))
    value = result["value"]
    first = value["First"]
    assert first["Outcome"] == "Reboot"
    assert first["Steps"][0] == "engine.wsl=Reboot" and steps_with(first, "Skipped") == ALL_CPU[1:]
    assert value["FirstActions"] == ["Invoke-VoxaAdminInstallWsl"]
    assert "wsl.change --install --no-distribution --web-download" in first["Mutating"]
    again = value["Again"]
    assert again["Outcome"] == "Reboot" and again["Mutating"] == []
    assert value["AgainActions"] == 1
    second = value["Second"]
    assert second["Outcome"] == "Ok", second
    # the restart counted: no new admin action, WSL ready
    assert second["Steps"][0] == "engine.wsl=Done"
    assert steps_with(second, "Applied") == ALL_CPU[1:]
    assert value["Image"] is False  # image removed after import
    third = value["Third"]
    assert steps_with(third, "Done") == ALL_CPU and third["Mutating"] == []
    assert value["ElevatedTotal"] == 1
    # health was waited for with visible progress and duration
    assert "Modell: 800 MB von ca. 1600 MB, Engine: degraded, seit 0:10 min" in result["stdout"]
    assert "Engine meldet ok nach 0:30 min." in result["stdout"]
    assert "Warte auf die Engine; beim ersten Start laedt sie das Modell (ca. 1,6 GB)." in result["stdout"]


def test_still_not_ready_after_restart_fails_instead_of_looping(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, RUN + """
$first = Invoke-EngineRun
$global:VoxaFakeMachine.Boot = 'boot-2'   # restarted, but WSL still not usable
$second = Invoke-EngineRun
[pscustomobject]@{ First = $first.Outcome; Second = $second }
""", fakes=machine(wsl=None, reboot=True))
    value = result["value"]
    assert value["First"] == "Reboot"
    assert value["Second"]["Outcome"] == "Failed"
    assert "WSL ist nach dem Neustart nicht bereit" in value["Second"]["Messages"][0]


def test_uac_declined_fails_with_a_clear_message(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, RUN + "Invoke-EngineRun", fakes=machine(wsl=None) + """
Set-VoxaFake -Name 'process.elevated' -ScriptBlock {
    param([string]$FilePath, [string[]]$ArgumentList)
    throw (New-Object System.ComponentModel.Win32Exception 1223)
}
""")
    value = result["value"]
    assert value["Outcome"] == "Failed"
    assert "Admin-Rechte wurden abgelehnt" in value["Messages"][0]
    assert value["Mutating"] == ["process.elevated"]


def test_old_wsl_is_updated_without_restart(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, RUN + "Invoke-EngineRun", fakes=machine(wsl="2.0.14"))
    value = result["value"]
    assert value["Outcome"] == "Ok", value
    assert value["Steps"][0] == "engine.wsl=Applied"
    assert value["Mutating"][:2] == ["process.elevated", "wsl.change --update --web-download"]
    assert "WSL wird aktualisiert; laufende WSL-Distributionen (auch Docker Desktop)" in result["stdout"]


DISABLED_FEATURE = """
$global:VoxaFakeMachine.StatusOk = $false
$global:VoxaFakeMachine.Disabled = $true
Set-VoxaFake -Name 'windows.features' -ScriptBlock {
    $state = 'Enabled'
    if ($global:VoxaFakeMachine.Pending) { $state = 'EnablePending' } elseif ($global:VoxaFakeMachine.Disabled) { $state = 'Disabled' }
    @{ 'Microsoft-Windows-Subsystem-Linux' = 'Enabled'; VirtualMachinePlatform = $state }
}
"""


def test_installed_wsl_with_a_disabled_feature_is_installed_not_updated(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, RUN + "Invoke-EngineRun",
                              fakes=machine(wsl="2.7.13", reboot=True) + DISABLED_FEATURE)
    value = result["value"]
    assert value["Outcome"] == "Reboot", value
    assert "wsl.change --install --no-distribution --web-download" in value["Mutating"]
    assert "wsl.change --update --web-download" not in value["Mutating"]


def test_feature_still_disabled_after_wsl_fails_instead_of_restarting(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, RUN + "Invoke-EngineRun",
                              fakes=machine(wsl="2.7.13", reboot=False) + DISABLED_FEATURE)
    value = result["value"]
    assert value["Outcome"] == "Failed", value
    assert "Windows-Features fuer WSL nicht aktiviert: VirtualMachinePlatform=Disabled" in value["Messages"][0]


# ------------------------------------------- distributions, image, Docker Desktop

def test_existing_distributions_and_docker_desktop_stay_untouched(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, RUN + "Invoke-EngineRun",
                              fakes=machine(wsl="2.7.13", distros="'Ubuntu','docker-desktop'"))
    value = result["value"]
    assert value["Outcome"] == "Ok", value
    assert steps_with(value, "Applied") == ALL_CPU[1:]
    changes = [m for m in value["Mutating"] if m.startswith("wsl.change")]
    assert changes and all(" VOXA " in m + " " for m in changes)
    assert all(not m.startswith("process.elevated") for m in value["Mutating"])
    for m in value["Mutating"]:
        assert "Ubuntu" not in m and "docker-desktop" not in m
        assert "--shutdown" not in m and "--unregister" not in m and "--set-default" not in m
    assert any(m.startswith("wsl.change --terminate VOXA") for m in changes)
    # reading other distributions only happens via "wsl -l -v"
    reads = [c for c in result["calls"] if c["name"] == "wsl"]
    for c in reads:
        args = c["arguments"]["ArgumentList"]
        assert args[:2] != ["-d", "Ubuntu"] and args[:2] != ["-d", "docker-desktop"]


def test_docker_desktop_warning_when_voxa_becomes_the_default(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, RUN + """
# import puts VOXA first, so it is the default distribution
Set-VoxaFake -Name 'wsl.change' -ScriptBlock {
    param([string[]]$ArgumentList, [int]$TimeoutSeconds)
    if ($ArgumentList[0] -eq '--import') { $global:VoxaFakeMachine.Distros.Insert(0, $ArgumentList[1]); return New-VoxaFakeProcessResult }
    New-VoxaFakeProcessResult -ExitCode 1
}
$steps = @(Get-VoxaEngineSteps -Config (Get-VoxaConfig) -State ([pscustomobject]@{ Kind = 'Install' }))
Invoke-VoxaSteps -Steps $steps[1..2] -Context @{ Config = (Get-VoxaConfig) }
""", fakes=machine(wsl="2.7.13", distros="'docker-desktop'"))
    assert result["value"]["Outcome"] == "Ok"
    assert "VOXA ist jetzt die Standard-Distribution. In Docker Desktop" in result["stdout"]
    assert "WARN\tengine.distro" in log_text(tmp_path)


def test_existing_voxa_distribution_skips_download_and_import(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, RUN + "Invoke-EngineRun", fakes=machine(wsl="2.7.13", distros="'VOXA'"))
    value = result["value"]
    assert value["Steps"][:3] == ["engine.wsl=Done", "engine.image=Done", "engine.distro=Done"]
    assert "http.download" not in call_names(result)
    assert not any("--import" in m for m in value["Mutating"])


def test_offline_image_in_download_folder_is_used(tmp_path: Path) -> None:
    downloads = config_paths(tmp_path)["DataDir"] / "downloads"
    downloads.mkdir(parents=True)
    (downloads / IMAGE).write_text("good", encoding="ascii")
    result = run_installer_ps(tmp_path, RUN + "Invoke-EngineRun", fakes=machine(wsl="2.7.13"))
    value = result["value"]
    assert value["Outcome"] == "Ok" and value["Steps"][1] == "engine.image=Done"
    assert "http.download" not in call_names(result)
    assert any(m.startswith("wsl.change --import VOXA ") and m.endswith(f"{IMAGE} --version 2") for m in value["Mutating"])


def test_wrong_checksum_stops_before_import(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, RUN + "Invoke-EngineRun", fakes=machine(wsl="2.7.13", image="tampered"))
    value = result["value"]
    assert value["Outcome"] == "Failed"
    assert value["Steps"][1] == "engine.image=Failed"
    assert f"erwartet {SHA}, erhalten deadbeef" in value["Messages"][0]
    assert not any("--import" in m for m in value["Mutating"])
    assert list((config_paths(tmp_path)["DataDir"] / "downloads").iterdir()) == []


def test_download_url_is_the_pinned_ubuntu_image(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, RUN + "Invoke-EngineRun", fakes=machine(wsl="2.7.13"))
    downloads = [c for c in result["calls"] if c["name"] == "http.download"]
    assert [d["arguments"]["Url"] for d in downloads] == [f"https://releases.ubuntu.com/24.04.5/{IMAGE}"]


def test_port_conflict_on_compose_up_names_the_port(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, RUN + """
Set-VoxaFake -Name 'wsl.change' -ScriptBlock {
    param([string[]]$ArgumentList, [int]$TimeoutSeconds)
    New-VoxaFakeProcessResult -ExitCode 1 -ErrorText "#12 DONE 3.1s`nError response from daemon: Bind for 127.0.0.1:8080 failed: port is already allocated"
}
$steps = @(Get-VoxaEngineSteps -Config (Get-VoxaConfig) -State ([pscustomobject]@{ Kind = 'Install' }))
Invoke-VoxaSteps -Steps @($steps | Where-Object { $_.Name -eq 'engine.compose' }) -Context @{ Config = (Get-VoxaConfig) }
""", fakes=machine(wsl="2.7.13", distros="'VOXA'"))
    value = result["value"]
    assert value["Outcome"] == "Failed"
    assert "Port 8080 ist schon belegt (laeuft noch der Pilot" in value["Steps"][0]["Message"]


# ------------------------------------------------------------ health wait

def test_health_wait_times_out_with_hint_to_model_init_logs(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, """
$global:VoxaFakeMachine.Compose = $true
try { Wait-VoxaEngineHealth -Config (Get-VoxaConfig); 'returned' } catch { $_.Exception.Message }
""", fakes=machine(wsl="2.7.13", distros="'VOXA'", health_after=999999))
    message = result["value"]
    assert message.startswith("Die Engine meldet nach 30:00 min nicht 'ok' (zuletzt: degraded); Modell bisher 1600 MB.")
    assert "logs model-init" in message and "docs/setup-wsl2.md, Abschnitt 4" in message
    assert "wsl -d VOXA -u root --exec bash -lc" in message
    # 1800 s at 10 s per poll, no real sleeping
    assert call_names(result).count("time.sleep") == 180


def test_health_wait_stops_when_model_init_failed(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, """
$global:VoxaFakeMachine.Compose = $true
try { Wait-VoxaEngineHealth -Config (Get-VoxaConfig) -Gpu $true; 'returned' } catch { $_.Exception.Message }
""", fakes=machine(wsl="2.7.13", distros="'VOXA'", health_after=999999, model_init="exited 22"))
    message = result["value"]
    assert message.startswith("model-init endete mit Exit-Code 22; das Modell fehlt.")
    assert "-f compose.yml -f compose.gpu.yml logs model-init" in message
    assert "time.sleep" not in call_names(result)


def test_health_wait_returns_at_once_when_ok(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, """
$global:VoxaFakeMachine.Compose = $true
Wait-VoxaEngineHealth -Config (Get-VoxaConfig)
'returned'
""", fakes=machine(wsl="2.7.13", distros="'VOXA'", health_after=0))
    assert result["value"] == "returned"
    assert "Engine meldet ok nach 0:00 min." in result["stdout"]
    assert "time.sleep" not in call_names(result)


# ------------------------------------------------------- dry run, helpers

def test_dry_run_shows_every_engine_step_and_changes_nothing(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, """
Set-VoxaReadOnly $true
$steps = @(Get-VoxaEngineSteps -Config (Get-VoxaConfig) -State ([pscustomobject]@{ Kind = 'Install' }))
$run = Invoke-VoxaSteps -Steps $steps -Context @{ Config = (Get-VoxaConfig) } -DryRun
Set-VoxaReadOnly $false
$run
""", fakes=machine(wsl=None, cuda="13.2"))
    value = result["value"]
    assert [s["Name"] for s in value["Steps"]] == ALL_CPU[:5] + ["engine.nvidia"] + ALL_CPU[5:]
    assert {s["Result"] for s in value["Steps"]} == {"WouldApply"}
    assert "[WOULD] WSL2 installieren bzw. aktualisieren" in result["stdout"]
    assert f"Ubuntu-Image laden und Pruefsumme pruefen: https://releases.ubuntu.com/24.04.5/{IMAGE}" in result["stdout"]
    assert "starten (GPU): docker compose up -d --build" in result["stdout"]
    assert call_names(result, mutating=True) == []
    assert not tmp_path.joinpath("VOXA").exists()


def test_health_of_another_engine_on_the_port_does_not_count(tmp_path: Path) -> None:
    # e.g. the pilot answers on 127.0.0.1:8080, but there is no distribution VOXA yet
    result = run_installer_ps(tmp_path, """
Set-VoxaFake -Name 'http.get' -ScriptBlock { param([string]$Url, [int]$TimeoutSeconds) [pscustomobject]@{ StatusCode = 200; Body = '{"status":"ok"}'; Error = $null } }
$steps = @(Get-VoxaEngineSteps -Config (Get-VoxaConfig) -State ([pscustomobject]@{ Kind = 'Install' }))
& $steps[-1].Test @{ Config = (Get-VoxaConfig) }
""", fakes=machine(wsl="2.7.13", distros="'Ubuntu'"))
    assert result["value"] is False


def test_compose_command_quotes_the_install_dir_for_bash(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, r"""
$c = Get-VoxaConfig
$c.InstallDir = "C:\Users\O'Neil\AppData\Local\Programs\VOXA"
@((Get-VoxaComposeCommand -Config $c -Arguments @('up', '-d')), (Get-VoxaComposeCommand -Config $c -Gpu $true -Arguments @('ps')))
""")
    cpu, gpu = result["value"]
    assert cpu == ("cd \"$(wslpath -u 'C:\\Users\\O'\\''Neil\\AppData\\Local\\Programs\\VOXA')\" && "
                   "/usr/bin/docker compose -p voxa -f compose.yml up -d")
    assert gpu.endswith("/usr/bin/docker compose -p voxa -f compose.yml -f compose.gpu.yml ps")


def test_engine_facade_entries_and_admin_action(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, """
$e = Get-VoxaFacadeEntries
[pscustomobject]@{
    Entries = @('http.download', 'file.sha256', 'system.bootTime', 'windows.features', 'time.now', 'time.sleep' | ForEach-Object { "$_=$($e[$_])" })
    Admin = [bool](Get-Command Invoke-VoxaAdminInstallWsl -ErrorAction SilentlyContinue)
}
""")
    assert result["value"]["Entries"] == [
        "http.download=True", "file.sha256=False", "system.bootTime=False", "windows.features=False",
        "time.now=False", "time.sleep=False"]
    assert result["value"]["Admin"] is True
