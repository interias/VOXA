"""Tests for the client steps of the installer (scripts/installer/client.psm1).

Copy of the release to InstallDir, .venv, requirements, VoxaCapture.exe,
shortcuts, installed version. Runs against fakes (installer_harness.py): the
file copy is real but only inside tmp_path, python, pip, csc.exe and the
shortcuts are faked, so nothing touches the machine.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from installer_harness import call_names, config_paths, ps_quote, run_installer_ps

VERSION = "0.2.0"

# Release files as a synthetic unpacked folder; True = must end up in InstallDir.
SOURCE_FILES = {
    "client/voxa_client/__init__.py": (f'__version__ = "{VERSION}"\n', True),
    "client/voxa_client/__main__.py": ("print('voxa')\n", True),
    "client/voxa_client/__pycache__/app.cpython-312.pyc": ("x", False),
    "client/requirements.txt": ("httpx>=0.27.0\n", True),
    "client/conftest.py": ("# test setup\n", False),
    "client/tests/test_app.py": ("def test_x(): pass\n", False),
    "client/capture/Program.cs": ("class P {}\n", True),
    "client/capture/Track.cs": ("class T {}\n", True),
    "client/capture/build.ps1": ("# build\n", True),
    "client/capture/bin/old.exe": ("stale", False),
    "client/capture/tests/Driver.cs": ("class D {}\n", False),
    "engine/Dockerfile": ("FROM python\n", True),
    "engine/app.py": ("print('engine')\n", True),
    "engine/tests/test_engine.py": ("def test_y(): pass\n", False),
    "compose.yml": ("services: {}\n", True),
    "compose.gpu.yml": ("services: {}\n", True),
    "docs/readme.md": ("not needed at runtime\n", False),
}

FAKES = r"""
$global:VoxaFakeRuns = New-Object System.Collections.ArrayList
$global:VoxaFakePython = 'Python 3.12.4'
$global:VoxaFakeNetFx = 528049
Set-VoxaFake -Name 'dotnet.release' -ScriptBlock { $global:VoxaFakeNetFx }
Set-VoxaFake -Name 'files.sync' -ScriptBlock {
    param([string]$SourceDir, [string]$InstallDir)
    Sync-VoxaClientFiles -SourceDir $SourceDir -InstallDir $InstallDir
}
Set-VoxaFake -Name 'process.query' -ScriptBlock {
    param([string]$FilePath, [string[]]$ArgumentList = @(), [string]$WorkingDirectory = '', [hashtable]$Environment = @{}, [int]$TimeoutSeconds = 0)
    if ($FilePath -eq 'python' -and $global:VoxaFakePython) { return New-VoxaFakeProcessResult -Output $global:VoxaFakePython }
    New-VoxaFakeProcessResult -ExitCode -1 -ErrorText 'not found'
}
Set-VoxaFake -Name 'process.run' -ScriptBlock {
    param([string]$FilePath, [string[]]$ArgumentList = @(), [string]$WorkingDirectory = '', [hashtable]$Environment = @{}, [int]$TimeoutSeconds = 0)
    $line = $ArgumentList -join ' '
    [void]$global:VoxaFakeRuns.Add("$FilePath $line")
    if ($line -match '^-m venv (.+)$') {
        $scripts = Join-Path $Matches[1] 'Scripts'
        New-Item -ItemType Directory -Force -Path $scripts | Out-Null
        New-Item -ItemType File -Force -Path (Join-Path $scripts 'python.exe') | Out-Null
        New-Item -ItemType File -Force -Path (Join-Path $scripts 'pythonw.exe') | Out-Null
        [IO.File]::WriteAllText((Join-Path $Matches[1] 'pyvenv.cfg'), "home = C:\Python312`r`n")
    } elseif ($line -like '*build.ps1') {
        New-Item -ItemType File -Force -Path (Join-Path $WorkingDirectory 'bin\VoxaCapture.exe') | Out-Null
    }
    New-VoxaFakeProcessResult
}
"""


def make_source(tmp_path: Path) -> Path:
    source = tmp_path / "release"
    for rel, (content, _) in SOURCE_FILES.items():
        path = source / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return source


def body(source: Path, extra: str = "", dry_run: bool = False, once: bool = False) -> str:
    """Points the config at the synthetic release, runs the client steps twice (or
    once with -DryRun), and returns the results of each run."""
    flag = "-DryRun" if dry_run else ""
    return rf"""
$c = Get-VoxaConfig
$o = @{{}}
foreach ($k in 'InstallDir','DataDir','StartupDir','StartMenuDir','BackupDir') {{ $o[$k] = $c[$k] }}
$o.SourceDir = {ps_quote(source)}
Initialize-VoxaConfig -Overrides $o
$cfg = Get-VoxaConfig
$state = [pscustomobject]@{{ Kind = 'Install' }}
function Invoke-Run {{
    $run = Invoke-VoxaSteps -Steps (Get-VoxaClientSteps -Config $cfg -State $state) -Context @{{ Config = $cfg; State = $state }} {flag}
    [pscustomobject]@{{
        Outcome = $run.Outcome
        Results = @($run.Steps | ForEach-Object {{ "$($_.Name)=$($_.Result)" }})
        Messages = @($run.Steps | ForEach-Object {{ $_.Message }})
    }}
}}
{extra}
$first = Invoke-Run
$callsAfterFirst = @(Get-VoxaFacadeCalls).Count
$second = $null
if (-not {'$true' if dry_run or once else '$false'}) {{ $second = Invoke-Run }}
[pscustomobject]@{{
    First = $first
    Second = $second
    CallsAfterFirst = $callsAfterFirst
    Runs = @($global:VoxaFakeRuns)
    Shortcuts = @($global:VoxaFakeShortcuts.GetEnumerator() | ForEach-Object {{
        [pscustomobject]@{{ Path = $_.Key; Target = $_.Value.TargetPath; Arguments = $_.Value.Arguments; WorkingDirectory = $_.Value.WorkingDirectory }} }})
    InstalledVersion = Get-VoxaInstalledVersion -Config $cfg
}}
"""


def install_files(tmp_path: Path) -> set[str]:
    root = config_paths(tmp_path)["InstallDir"]
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


def expected_payload() -> set[str]:
    return {rel for rel, (_, copied) in SOURCE_FILES.items() if copied}


def test_first_install_does_the_calls(tmp_path: Path) -> None:
    source = make_source(tmp_path)
    paths = config_paths(tmp_path)
    install = paths["InstallDir"]
    result = run_installer_ps(tmp_path, body(source), FAKES)
    value = result["value"]

    assert value["First"]["Outcome"] == "Ok", value["First"]
    assert value["First"]["Results"] == [
        "client.python=Done", "client.dateien=Applied", "client.venv=Applied",
        "client.abhaengigkeiten=Applied", "client.dotnet=Done", "client.helfer=Applied",
        "client.startmenue=Applied", "client.autostart-verknuepfung=Applied", "client.version=Applied",
    ]
    first_calls = result["calls"][:value["CallsAfterFirst"]]
    mutating = [c["name"] for c in first_calls if c["mutating"]]
    assert mutating == ["files.sync"] + ["process.run"] * 4 + ["shortcut.create"] * 2
    runs = value["Runs"]
    assert runs[0] == f"python -m venv {install / '.venv'}"
    assert runs[1].endswith("-m pip install -q --disable-pip-version-check --upgrade pip")
    assert runs[2].endswith(f"-m pip install -q --disable-pip-version-check -r {install / 'client' / 'requirements.txt'}")
    assert runs[3].endswith(f"-File {install / 'client' / 'capture' / 'build.ps1'}")
    assert (install / ".venv" / "Scripts" / "python.exe").is_file()
    assert (install / "client" / "capture" / "bin" / "VoxaCapture.exe").is_file()


def test_only_what_the_install_folder_needs_is_copied(tmp_path: Path) -> None:
    source = make_source(tmp_path)
    run_installer_ps(tmp_path, body(source), FAKES)
    install = config_paths(tmp_path)["InstallDir"]
    copied = {f for f in install_files(tmp_path)
              if not f.startswith(".venv/") and f not in {"VERSION", "client/capture/bin/VoxaCapture.exe", "client/capture/bin/sources.sha256"}}
    assert copied == expected_payload()
    assert not (install / "client" / "capture" / "bin" / "old.exe").exists()


def test_second_run_changes_nothing(tmp_path: Path) -> None:
    source = make_source(tmp_path)
    result = run_installer_ps(tmp_path, body(source), FAKES)
    value = result["value"]
    assert value["Second"]["Outcome"] == "Ok"
    assert set(r.split("=")[1] for r in value["Second"]["Results"]) == {"Done"}
    assert [c["name"] for c in result["calls"][value["CallsAfterFirst"]:] if c["mutating"]] == []
    assert len(value["Runs"]) == 4


def test_dry_run_makes_no_mutating_calls(tmp_path: Path) -> None:
    source = make_source(tmp_path)
    result = run_installer_ps(tmp_path, body(source, dry_run=True), FAKES)
    value = result["value"]
    assert call_names(result, mutating=True) == []
    assert value["Runs"] == []
    assert not config_paths(tmp_path)["InstallDir"].exists()
    assert value["First"]["Results"] == [
        "client.python=Done", "client.dateien=WouldApply", "client.venv=WouldApply",
        "client.abhaengigkeiten=WouldApply", "client.dotnet=Done", "client.helfer=WouldApply",
        "client.startmenue=WouldApply", "client.autostart-verknuepfung=WouldApply", "client.version=WouldApply",
    ]


def test_shortcuts_point_into_install_dir(tmp_path: Path) -> None:
    source = make_source(tmp_path)
    paths = config_paths(tmp_path)
    value = run_installer_ps(tmp_path, body(source), FAKES)["value"]
    pythonw = str(paths["InstallDir"] / ".venv" / "Scripts" / "pythonw.exe")
    by_path = {s["Path"]: s for s in value["Shortcuts"]}
    assert set(by_path) == {str(paths["StartMenuDir"] / "VOXA.lnk"), str(paths["StartupDir"] / "VOXA.lnk")}
    for shortcut in by_path.values():
        assert shortcut["Target"] == pythonw
        assert shortcut["Arguments"] == "-m voxa_client"
        assert shortcut["WorkingDirectory"] == str(paths["InstallDir"] / "client")


def test_nothing_refers_to_source_dir(tmp_path: Path) -> None:
    source = make_source(tmp_path)
    value = run_installer_ps(tmp_path, body(source), FAKES)["value"]
    needle = str(source).lower()
    install = config_paths(tmp_path)["InstallDir"]
    texts = [value["Runs"], value["Shortcuts"]]
    assert not any(needle in str(t).lower() for t in texts)
    for path in install.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            assert needle.encode() not in data.lower(), path
            assert needle.encode("utf-16-le") not in data.lower(), path


def test_version_is_written(tmp_path: Path) -> None:
    source = make_source(tmp_path)
    value = run_installer_ps(tmp_path, body(source), FAKES)["value"]
    assert value["InstalledVersion"] == VERSION
    raw = (config_paths(tmp_path)["InstallDir"] / "VERSION").read_bytes()
    assert raw == f"{VERSION}\r\n".encode("ascii")


@pytest.mark.parametrize("python", ["$null", "'Python 3.11.9'"])
def test_missing_python_gives_clear_message(tmp_path: Path, python: str) -> None:
    source = make_source(tmp_path)
    extra = f"$global:VoxaFakePython = {python}"
    result = run_installer_ps(tmp_path, body(source, extra), FAKES)
    first = result["value"]["First"]
    assert first["Outcome"] == "Failed"
    assert first["Results"][0] == "client.python=Failed"
    assert all(r.endswith("=Skipped") for r in first["Results"][1:])
    message = first["Messages"][0]
    assert "Python 3.12" in message and "python.org" in message
    assert call_names(result, mutating=True) == []
    assert not config_paths(tmp_path)["InstallDir"].exists()


def test_missing_dotnet_gives_clear_message(tmp_path: Path) -> None:
    source = make_source(tmp_path)
    result = run_installer_ps(tmp_path, body(source, "$global:VoxaFakeNetFx = $null"), FAKES)
    first = result["value"]["First"]
    assert first["Outcome"] == "Failed"
    failed = [r for r in first["Results"] if r.endswith("=Failed")]
    assert failed == ["client.dotnet=Failed"]
    assert ".NET Framework 4.8" in first["Messages"][4]
    assert "client.helfer=Skipped" in first["Results"]


def test_locked_file_gives_clear_message(tmp_path: Path) -> None:
    source = make_source(tmp_path)
    run_installer_ps(tmp_path, body(source), FAKES)
    (source / "client/voxa_client/__init__.py").write_text('__version__ = "0.3.0"\n', encoding="utf-8")
    locked = config_paths(tmp_path)["InstallDir"] / "client" / "voxa_client" / "__init__.py"
    extra = f"$lock = [IO.File]::Open({ps_quote(locked)}, 'Open', 'ReadWrite', 'None')"
    # Release the lock after the run, before the body ends.
    text = body(source, extra, once=True).replace("$first = Invoke-Run", "$first = Invoke-Run; $lock.Dispose()")
    result = run_installer_ps(tmp_path, text, FAKES)
    first = result["value"]["First"]
    assert first["Outcome"] == "Failed"
    assert first["Results"][1] == "client.dateien=Failed"
    message = first["Messages"][1]
    assert "gesperrt" in message and "__init__.py" in message
    assert all(r.endswith("=Skipped") for r in first["Results"][2:])
    assert (config_paths(tmp_path)["InstallDir"] / "VERSION").read_text().strip() == VERSION


def test_update_replaces_files_removes_orphans_and_keeps_data(tmp_path: Path) -> None:
    source = make_source(tmp_path)
    paths = config_paths(tmp_path)
    install = paths["InstallDir"]
    run_installer_ps(tmp_path, body(source), FAKES)

    # State the installer must leave alone.
    paths["DataDir"].mkdir(parents=True, exist_ok=True)
    (paths["DataDir"] / "client.log").write_text("log", encoding="utf-8")
    appdata = tmp_path / "AppData" / "VOXA"
    appdata.mkdir(parents=True)
    (appdata / "settings.json").write_text("{}", encoding="utf-8")
    pyc = install / "client" / "voxa_client" / "__pycache__" / "app.cpython-312.pyc"
    pyc.parent.mkdir(parents=True, exist_ok=True)
    pyc.write_text("cache", encoding="utf-8")
    exe = install / "client" / "capture" / "bin" / "VoxaCapture.exe"
    exe_before = exe.read_bytes()

    # New release: changed file, removed file and folder, new file, new version.
    (source / "client/voxa_client/__init__.py").write_text('__version__ = "0.3.0"\n', encoding="utf-8")
    (source / "engine/app.py").unlink()
    (source / "client/voxa_client/neu.py").write_text("x = 1\n", encoding="utf-8")
    (source / "client/capture/Program.cs").write_text("class P2 {}\n", encoding="utf-8")
    (source / "client/requirements.txt").write_text("httpx>=0.28.0\n", encoding="utf-8")

    value = run_installer_ps(tmp_path, body(source), FAKES)["value"]
    assert value["First"]["Outcome"] == "Ok", value["First"]
    assert value["InstalledVersion"] == "0.3.0"
    assert (install / "client/voxa_client/__init__.py").read_text() == '__version__ = "0.3.0"\n'
    assert (install / "client/voxa_client/neu.py").is_file()
    assert not (install / "engine/app.py").exists()
    assert (install / "engine/Dockerfile").is_file()
    # Helper and pip run again (sources and requirements changed), the venv is kept.
    assert [r for r in value["Runs"] if "-m venv" in r] == []
    assert any("-r" in r for r in value["Runs"]) and any(r.endswith("build.ps1") or "build.ps1" in r for r in value["Runs"])
    assert exe.read_bytes() == exe_before
    assert pyc.is_file()
    assert (paths["DataDir"] / "client.log").read_text() == "log"
    assert (appdata / "settings.json").read_text() == "{}"


def test_update_removes_empty_folders_of_the_release(tmp_path: Path) -> None:
    source = make_source(tmp_path)
    install = config_paths(tmp_path)["InstallDir"]
    run_installer_ps(tmp_path, body(source), FAKES)
    for name in ("Dockerfile", "app.py"):
        (source / "engine" / name).unlink()
    (source / "engine" / "tests" / "test_engine.py").unlink()
    (source / "engine" / "tests").rmdir()
    (source / "engine").rmdir()
    run_installer_ps(tmp_path, body(source), FAKES)
    assert not (install / "engine").exists()
