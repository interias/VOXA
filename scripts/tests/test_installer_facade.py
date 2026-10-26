"""Tests for the shared contract of the installer packages (common.psm1).

The facade entries with their mutating flags, the fakes of a clean machine,
read-only runs blocking every mutating entry, the config constants, the
version file and the quoting of process arguments. The few tests that use a
real implementation stay in tmp_path, on 127.0.0.1 or with a child process
they start and stop themselves.
"""

from __future__ import annotations

import http.server
import re
import socket
import sys
import threading
from pathlib import Path

import pytest

from installer_harness import REPO, config_paths, ps_quote, run_installer_ps

# The facade of P1: entry -> mutating. Packages add their own entries in
# their modules; these may not change.
CONTRACT = {
    "process.query": False, "process.run": True, "process.start": True, "process.list": False,
    "process.stop": True, "process.elevated": True,
    "wsl": False, "wsl.change": True, "nvidia-smi": False, "http.get": False,
    "scheduledtask.get": False, "scheduledtask.register": True, "scheduledtask.start": True,
    "scheduledtask.unregister": True,
    "shortcut.target": False, "shortcut.create": True, "shortcut.remove": True,
    "registry.runonce.get": False, "registry.runonce.set": True, "registry.runonce.remove": True,
    "identity.current": False, "identity.sessionUser": False,
}


def test_facade_entries_have_the_contracted_mutating_flags(tmp_path: Path) -> None:
    entries = run_installer_ps(tmp_path, "[pscustomobject](Get-VoxaFacadeEntries)")["value"]
    assert {k: v for k, v in entries.items() if k in CONTRACT} == CONTRACT


def test_read_only_run_blocks_every_mutating_entry(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, """
$out = @{}
$entries = Get-VoxaFacadeEntries
Set-VoxaReadOnly $true
foreach ($name in $entries.Keys) {
    if (-not $entries[$name]) { continue }
    try { Invoke-VoxaFacade -Name $name | Out-Null; $out[$name] = 'ran' } catch { $out[$name] = $_.Exception.Message }
}
$out['process.list'] = @(Invoke-VoxaFacade -Name 'process.list').Count
$out['http.get'] = (Invoke-VoxaFacade -Name 'http.get' -Arguments @{ Url = 'http://127.0.0.1:8080/api/health' }).StatusCode
Set-VoxaReadOnly $false
[pscustomobject]$out
""")
    value = result["value"]
    for name, mutating in CONTRACT.items():
        if mutating:
            assert value[name] == f"Read-only run: '{name}' is not allowed"
    assert value["process.list"] == 0
    assert value["http.get"] == 0


def test_clean_machine_fakes_keep_state_for_shortcut_task_process_and_http(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, r"""
$config = Get-VoxaConfig
$out = @{}
$lnk = Join-Path $config.StartupDir 'VOXA.lnk'
$pythonw = Join-Path $config.InstallDir '.venv\Scripts\pythonw.exe'
Invoke-VoxaFacade -Name 'shortcut.create' -Arguments @{ Path = $lnk; TargetPath = $pythonw; Arguments = '-m voxa_client'; WorkingDirectory = $config.InstallDir }
$out.LnkTarget = Invoke-VoxaFacade -Name 'shortcut.target' -Arguments @{ Path = $lnk }
$out.LnkExists = Test-Path -LiteralPath $lnk
Invoke-VoxaFacade -Name 'shortcut.remove' -Arguments @{ Path = $lnk }
$out.LnkAfter = @((Test-Path -LiteralPath $lnk), (Invoke-VoxaFacade -Name 'shortcut.target' -Arguments @{ Path = $lnk }))

Invoke-VoxaFacade -Name 'scheduledtask.register' -Arguments @{ TaskName = $config.TaskName; Execute = 'wsl.exe'; Arguments = "-d $($config.DistroName) --exec sleep infinity"; Hidden = $true }
Invoke-VoxaFacade -Name 'scheduledtask.start' -Arguments @{ TaskName = $config.TaskName }
$task = Invoke-VoxaFacade -Name 'scheduledtask.get' -Arguments @{ TaskName = $config.TaskName }
$out.Task = @($task.State, $task.Hidden, $task.Actions[0].Execute, $task.Actions[0].Arguments)
$out.TaskIsPilot = @(Find-VoxaPilotSetup -Config $config).Count
Invoke-VoxaFacade -Name 'scheduledtask.unregister' -Arguments @{ TaskName = $config.TaskName }
$out.TaskAfter = $null -eq (Invoke-VoxaFacade -Name 'scheduledtask.get' -Arguments @{ TaskName = $config.TaskName })

$id = Invoke-VoxaFacade -Name 'process.start' -Arguments @{ FilePath = $pythonw; ArgumentList = @('-m', 'voxa_client') }
$out.Listed = @(Invoke-VoxaFacade -Name 'process.list' -Arguments @{ Directory = $config.InstallDir } | ForEach-Object { $_.Id })
$out.Elsewhere = @(Invoke-VoxaFacade -Name 'process.list' -Arguments @{ Directory = 'C:\Other' }).Count
Invoke-VoxaFacade -Name 'process.stop' -Arguments @{ Id = $id }
$out.ListedAfter = @(Invoke-VoxaFacade -Name 'process.list').Count
$out.StartedId = $id

$out.HttpDown = (Invoke-VoxaFacade -Name 'http.get' -Arguments @{ Url = "$($config.EngineUrl)/api/health" }).StatusCode
$global:VoxaFakeHttp["$($config.EngineUrl)/api/health"] = @{ StatusCode = 200; Body = '{"status":"ok"}' }
$up = Invoke-VoxaFacade -Name 'http.get' -Arguments @{ Url = "$($config.EngineUrl)/api/health" }
$out.HttpUp = @($up.StatusCode, $up.Body)
[pscustomobject]$out
""")
    v = result["value"]
    install = config_paths(tmp_path)["InstallDir"]
    assert v["LnkTarget"] == str(install / ".venv" / "Scripts" / "pythonw.exe")
    assert v["LnkExists"] is True and v["LnkAfter"] == [False, None]
    assert v["Task"] == ["Running", True, "wsl.exe", "-d VOXA --exec sleep infinity"]
    assert v["TaskIsPilot"] == 0  # the installer's own task is no pilot sign
    assert v["TaskAfter"] is True
    assert v["Listed"] == [v["StartedId"]] and v["Elsewhere"] == 0 and v["ListedAfter"] == 0
    assert v["HttpDown"] == 0
    assert v["HttpUp"] == [200, '{"status":"ok"}']


# ------------------------------------------------------- real implementations

class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        status = 200 if self.path == "/api/health" else 404
        body = b'{"status":"ok"}' if status == 200 else b"missing"
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


@pytest.fixture()
def http_server():
    server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_real_http_get_reports_status_body_and_unreachable(tmp_path: Path, http_server: str) -> None:
    result = run_installer_ps(tmp_path, f"""
Reset-VoxaFakes
Set-VoxaFacadeStrict $false
$ok = Invoke-VoxaFacade -Name 'http.get' -Arguments @{{ Url = '{http_server}/api/health' }}
$missing = Invoke-VoxaFacade -Name 'http.get' -Arguments @{{ Url = '{http_server}/nope' }}
$down = Invoke-VoxaFacade -Name 'http.get' -Arguments @{{ Url = 'http://127.0.0.1:{free_port()}/api/health'; TimeoutSeconds = 3 }}
$bad = Invoke-VoxaFacade -Name 'http.get' -Arguments @{{ Url = 'not a url' }}
[pscustomobject]@{{ Ok = @($ok.StatusCode, $ok.Body); Missing = @($missing.StatusCode, $missing.Body); Down = $down.StatusCode; Bad = $bad.StatusCode }}
""")
    value = result["value"]
    assert value["Ok"] == [200, '{"status":"ok"}']
    assert value["Missing"] == [404, "missing"]
    assert value["Down"] == 0
    assert value["Bad"] == 0


def test_real_shortcut_and_process_entries_in_tmp_path(tmp_path: Path) -> None:
    # A .lnk below tmp_path and a hidden powershell child that the test stops.
    result = run_installer_ps(tmp_path, r"""
Reset-VoxaFakes
Set-VoxaFacadeStrict $false
$out = @{}
$lnk = Join-Path (Get-VoxaConfig).StartMenuDir 'VOXA.lnk'
Invoke-VoxaFacade -Name 'shortcut.create' -Arguments @{ Path = $lnk; TargetPath = (Get-VoxaPowerShellPath); Arguments = '-NoProfile'; WorkingDirectory = $env:TEMP }
$out.Target = Invoke-VoxaFacade -Name 'shortcut.target' -Arguments @{ Path = $lnk }
Invoke-VoxaFacade -Name 'shortcut.remove' -Arguments @{ Path = $lnk }
$out.Removed = -not (Test-Path -LiteralPath $lnk)

$id = Invoke-VoxaFacade -Name 'process.start' -Arguments @{ FilePath = (Get-VoxaPowerShellPath); ArgumentList = @('-NoProfile', '-Command', 'Start-Sleep -Seconds 60'); WindowStyle = 'Hidden' }
try {
    $listed = @(Invoke-VoxaFacade -Name 'process.list' -Arguments @{ Directory = $PSHOME } | Where-Object { $_.Id -eq $id })
    $out.Listed = @($listed | ForEach-Object { $_.Name })
    $out.Outside = @(Invoke-VoxaFacade -Name 'process.list' -Arguments @{ Directory = (Get-VoxaConfig).InstallDir }).Count
    Invoke-VoxaFacade -Name 'process.stop' -Arguments @{ Id = $id }
    Start-Sleep -Milliseconds 500
    $out.Stopped = $null -eq (Get-Process -Id $id -ErrorAction SilentlyContinue)
} finally {
    # never leave the child running, also when a call above throws
    Stop-Process -Id $id -Force -ErrorAction SilentlyContinue
}
[pscustomobject]$out
""")
    value = result["value"]
    assert value["Target"].lower().endswith("windowspowershell\\v1.0\\powershell.exe")
    assert value["Removed"] is True
    assert value["Listed"] == ["powershell.exe"]
    assert value["Outside"] == 0
    assert value["Stopped"] is True


# ---------------------------------------------------------- argument quoting

ARGS = ["plain", "", "with space", r"C:\Program Files\VOXA" + "\\", r"tail\\", 'a"b', r'x\"y z', r"C:\a\b", "end\\ "]


def test_argument_string_round_trips_through_a_real_process(tmp_path: Path) -> None:
    items = ", ".join(ps_quote(a) for a in ARGS)
    result = run_installer_ps(tmp_path, f"""
$voxaArgs = @({items})
$r = Invoke-VoxaProcess -FilePath {ps_quote(sys.executable)} -ArgumentList (@('-c', 'import json,sys; print(json.dumps(sys.argv[1:]))') + $voxaArgs)
[pscustomobject]@{{ Line = (ConvertTo-VoxaArgumentString @('C:\\a b\\')); Out = $r.Output.Trim(); Exit = $r.ExitCode }}
""")
    value = result["value"]
    assert value["Exit"] == 0
    assert __import__("json").loads(value["Out"]) == ARGS
    assert value["Line"] == '"C:\\a b\\\\"'


# ------------------------------------------------------- config and version

def test_config_constants_and_derived_paths(tmp_path: Path) -> None:
    result = run_installer_ps(tmp_path, """
$test = Get-VoxaConfig
Initialize-VoxaConfig
$default = Get-VoxaConfig
[pscustomobject]@{ Test = [pscustomobject]$test; Default = [pscustomobject]$default;
    LocalAppData = [Environment]::GetFolderPath('LocalApplicationData'); Documents = [Environment]::GetFolderPath('MyDocuments') }
""")
    value = result["value"]
    paths = config_paths(tmp_path)
    test = value["Test"]
    assert test["DistroDir"] == str(paths["DataDir"] / "wsl")
    assert test["DownloadDir"] == str(paths["DataDir"] / "downloads")
    assert test["LogPath"] == str(paths["DataDir"] / "install.log")
    assert test["VersionFile"] == str(paths["InstallDir"] / "VERSION")
    assert test["BackupDir"] == str(paths["BackupDir"])
    default = value["Default"]
    local = value["LocalAppData"]
    assert default["DistroDir"] == local + "\\VOXA\\wsl"
    assert default["DownloadDir"] == local + "\\VOXA\\downloads"
    assert default["VersionFile"] == local + "\\Programs\\VOXA\\VERSION"
    assert default["BackupDir"] == value["Documents"]
    assert default["DistroName"] == "VOXA" and default["EngineUrl"] == "http://127.0.0.1:8080"
    assert "UbuntuImageUrl" not in default  # belongs to P3 (ADR 0007)


def test_version_comes_from_the_client_and_round_trips_through_the_version_file(tmp_path: Path) -> None:
    init = (REPO / "client" / "voxa_client" / "__init__.py").read_text(encoding="utf-8")
    expected = re.search(r'^__version__\s*=\s*"([^"]+)"', init, re.M).group(1)
    result = run_installer_ps(tmp_path, """
$config = Get-VoxaConfig
$source = Get-VoxaSourceVersion -Config $config
$before = Get-VoxaInstalledVersion -Config $config
Set-VoxaInstalledVersion -Config $config -Version $source
[pscustomobject]@{ Source = $source; Before = $before; After = (Get-VoxaInstalledVersion -Config $config) }
""")
    value = result["value"]
    assert value["Source"] == expected
    assert value["Before"] is None and value["After"] == expected
    assert (config_paths(tmp_path)["InstallDir"] / "VERSION").read_bytes() == expected.encode("ascii") + b"\r\n"
