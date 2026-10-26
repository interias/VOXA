"""Runs installer PowerShell code against fakes and returns its result as JSON.

Shared by all scripts/tests/test_installer_*.py. run_installer_ps writes a
test script that loads scripts/installer/load.ps1, points every path of the
config into tmp_path, switches the facade to strict mode (an entry without a
fake throws instead of touching the machine), sets the fakes of a clean
machine (Set-VoxaCleanMachineFakes in fakes.ps1), then the test's own `fakes`
snippet, runs `body` and prints body's value and all facade calls as JSON.

Adding a fake:
1. The real outside call belongs in a facade entry of your module:
   Register-VoxaFacade -Name 'area.verb' [-Mutating] -ScriptBlock { param(...) ... }
   (-Mutating for anything that changes the machine; read-only runs block it).
2. In a test, replace it in `fakes`:
   Set-VoxaFake -Name 'area.verb' -ScriptBlock { param(...) ... }
   Keep state a fake changes in a $global:VoxaFake* variable and return it from `body`.
3. When most tests need the fake, add it to Set-VoxaCleanMachineFakes.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
INSTALLER = REPO / "scripts" / "installer"
FAKES = Path(__file__).resolve().parent / "fakes.ps1"
MARKER = "@@VOXA-JSON@@"

# Replaces the step functions of P2-P5 with the placeholders of P1, so tests
# of the run itself (order, -DryRun, resume) do not change when a package
# fills in its module. Pass it in `fakes`.
PLACEHOLDER_PACKAGES = """
New-Module -Name 'VoxaTestPlaceholders' -ScriptBlock {
    function Get-VoxaInstallState {
        param([hashtable]$Config)
        $kind = 'Install'
        if (Test-Path -LiteralPath $Config.InstallDir) { $kind = 'Update' }
        [pscustomobject]@{ Kind = $kind }
    }
    function Get-VoxaUpdateSteps {
        param([hashtable]$Config, $State)
        if ($State.Kind -eq 'Update') { New-VoxaPlaceholderStep -Name 'betrieb.update' -Title 'Aktualisierung vorbereiten' -Package 'P5' }
    }
    function Get-VoxaUninstallSteps { param([hashtable]$Config, $State) New-VoxaPlaceholderStep -Name 'betrieb.uninstall' -Title 'VOXA entfernen' -Package 'P5' }
    function Invoke-VoxaCheck { param([hashtable]$Config, $State) 0 }
    function Get-VoxaClientSteps { param([hashtable]$Config, $State) New-VoxaPlaceholderStep -Name 'client' -Title 'Client' -Package 'P2' }
    function Get-VoxaEngineSteps { param([hashtable]$Config, $State) New-VoxaPlaceholderStep -Name 'engine' -Title 'Engine' -Package 'P3' }
    function Get-VoxaAutostartSteps { param([hashtable]$Config, $State) New-VoxaPlaceholderStep -Name 'autostart' -Title 'Autostart' -Package 'P4' }
    Export-ModuleMember -Function *-Voxa*
} | Import-Module -Force
"""


def require_powershell() -> str:
    exe = shutil.which("powershell")
    if sys.platform != "win32" or exe is None:
        pytest.skip("needs Windows PowerShell 5.1")
    return exe


def ps_quote(value: str | Path) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def config_paths(tmp_path: Path) -> dict[str, Path]:
    """The config paths of a test run, all below tmp_path (created by the code when needed)."""
    return {
        "InstallDir": tmp_path / "Programs" / "VOXA",
        "DataDir": tmp_path / "VOXA",
        "StartupDir": tmp_path / "Startup",
        "StartMenuDir": tmp_path / "StartMenu",
        "BackupDir": tmp_path / "Documents",
    }


def run_installer_ps(tmp_path: Path, body: str, fakes: str = "") -> dict:
    """Run `body` with the installer modules loaded; returns {"value", "calls", "stdout"}.

    `value` is what body outputs, `calls` every facade call (name, mutating,
    arguments) in order. A PowerShell error fails the test with the full output.
    """
    exe = require_powershell()
    overrides = "; ".join(f"{k} = {ps_quote(v)}" for k, v in config_paths(tmp_path).items())
    script = "\n".join([
        "$ErrorActionPreference = 'Stop'",
        "Set-StrictMode -Version Latest",
        "[Console]::OutputEncoding = [Text.Encoding]::UTF8",
        f". {ps_quote(INSTALLER / 'load.ps1')}",
        f". {ps_quote(FAKES)}",
        f"Initialize-VoxaConfig -Overrides @{{ {overrides} }}",
        "Set-VoxaFacadeStrict $true",
        "Reset-VoxaFakes",
        "Set-VoxaCleanMachineFakes",
        fakes,
        "$voxaValue = & {",
        body,
        "}",
        "$voxaCalls = @(Get-VoxaFacadeCalls | ForEach-Object {",
        "    [pscustomobject]@{ name = $_.Name; mutating = $_.Mutating; arguments = $_.Arguments } })",
        "$voxaOut = [pscustomobject]@{ value = $voxaValue; calls = $voxaCalls }",
        f"[Console]::Out.WriteLine('{MARKER}' + (ConvertTo-Json -InputObject $voxaOut -Depth 10 -Compress))",
    ])
    path = tmp_path / "voxa-test.ps1"
    path.write_text(script, encoding="utf-8-sig")
    result = subprocess.run(
        [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(path)],
        capture_output=True, timeout=180, stdin=subprocess.DEVNULL)
    stdout = result.stdout.decode("utf-8", errors="replace")
    stderr = result.stderr.decode("utf-8", errors="replace")
    lines = [line for line in stdout.splitlines() if line.startswith(MARKER)]
    assert result.returncode == 0 and lines, f"exit {result.returncode}\n{stdout}\n{stderr}"
    out = json.loads(lines[-1][len(MARKER):])
    calls = out["calls"] or []
    if isinstance(calls, dict):
        calls = [calls]
    return {"value": out["value"], "calls": calls, "stdout": stdout}


def call_names(result: dict, mutating: bool | None = None) -> list[str]:
    """Names of the facade calls of a run, optionally only the (non-)mutating ones."""
    return [c["name"] for c in result["calls"] if mutating is None or c["mutating"] == mutating]
