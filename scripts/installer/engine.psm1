# Engine steps (package P3): WSL2, distribution Config.DistroName, Docker
# Engine, GPU (NVIDIA Container Toolkit), Compose project, wait for health at
# Config.EngineUrl. What needs admin rights runs through Invoke-VoxaElevated
# with a function Invoke-VoxaAdmin<Name> defined in this module; WSL
# distributions belong to the user who creates them, so creating the
# distribution stays in the unelevated part. Procedure: docs/adr/0007.
#
# Only the distribution Config.DistroName is ever changed: every wsl.exe call
# that changes something names it (-d, --import, --terminate); there is no
# --shutdown. Inside the distribution everything runs as root (no Linux user,
# no first-run dialog), one idempotent bash script per step.

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# ---------------------------------------------------------------- constants
# Ubuntu image for "wsl --import": entry Ubuntu-24.04 of the WSL distribution
# manifest (github.com/microsoft/WSL, distributions/DistributionInfo.json);
# the SHA256 is the same as in releases.ubuntu.com/24.04.5/SHA256SUMS.
$script:UbuntuImageUrl = 'https://releases.ubuntu.com/24.04.5/ubuntu-24.04.5-wsl-amd64.wsl'
$script:UbuntuImageSha256 = 'bb415d824822c4b878125729af451a5d18fb13d1cf5cbed9a7393ad64ac6039e'
# Tar-based distributions (.wsl) need WSL 2.4.4 or newer.
$script:MinWslVersion = [version]'2.4.4'
# speaches 0.8.3-cuda-12.6.3 needs a driver with CUDA 12.6 or newer.
$script:MinCudaVersion = [version]'12.6'
$script:CpuHint = 'VOXA nutzt die CPU-Variante; Diktate dauern damit deutlich laenger.'
# Waiting for /api/health while model-init downloads the model.
$script:HealthPollSeconds = 10
$script:HealthTimeoutSeconds = 1800
$script:ModelSizeMB = 1600
# Long running scripts in the distribution (apt, image pulls).
$script:AptTimeoutSeconds = 1800
$script:ComposeTimeoutSeconds = 3600

# GPU decision of the last Get-VoxaEngineSteps (the steps read it when they run).
$script:EngineGpu = $false

# ------------------------------------------------------------------- facade

Register-VoxaFacade -Name 'http.download' -Mutating -ScriptBlock {
    # Downloads Url to Path (system proxy with the user's credentials);
    # throws on any error. Prints progress every 10 percent.
    param([string]$Url, [string]$Path, [int]$TimeoutSeconds = 3600)
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $request = [System.Net.HttpWebRequest]::Create($Url)
    $request.Timeout = 60000
    $request.ReadWriteTimeout = $TimeoutSeconds * 1000
    if ($null -ne $request.Proxy) { $request.Proxy.Credentials = [System.Net.CredentialCache]::DefaultNetworkCredentials }
    $response = $request.GetResponse()
    try {
        $total = $response.ContentLength
        $in = $response.GetResponseStream()
        $out = [IO.File]::Create($Path)
        try {
            $buffer = New-Object byte[] 1048576
            $done = [long]0
            $next = 10
            while (($n = $in.Read($buffer, 0, $buffer.Length)) -gt 0) {
                $out.Write($buffer, 0, $n)
                $done += $n
                if ($total -gt 0 -and ($done * 100 / $total) -ge $next) {
                    Write-VoxaStatus -Result 'INFO' -Text ('{0} % von {1} MB' -f $next, [int]($total / 1MB))
                    $next += 10
                }
            }
        } finally {
            $out.Close()
        }
    } finally {
        $response.Close()
    }
}
Register-VoxaFacade -Name 'file.sha256' -ScriptBlock {
    # Lower-case SHA256 of a file, $null when it does not exist.
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}
Register-VoxaFacade -Name 'system.bootTime' -ScriptBlock {
    # Last boot of Windows (round-trip string); changes with every restart.
    return (Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToUniversalTime().ToString('o')
}
Register-VoxaFacade -Name 'windows.features' -ScriptBlock {
    # State of the optional features WSL needs (Enabled, EnablePending, ...).
    # Needs admin rights; only called by Invoke-VoxaAdminInstallWsl.
    $states = @{}
    foreach ($name in @('Microsoft-Windows-Subsystem-Linux', 'VirtualMachinePlatform')) {
        $states[$name] = [string](Get-WindowsOptionalFeature -Online -FeatureName $name).State
    }
    return $states
}
Register-VoxaFacade -Name 'time.now' -ScriptBlock { return [DateTime]::UtcNow }
Register-VoxaFacade -Name 'time.sleep' -ScriptBlock {
    param([int]$Seconds)
    Start-Sleep -Seconds $Seconds
}

# ------------------------------------------------------------------ helpers

function ConvertTo-VoxaBashLiteral {
    # Single-quoted bash word.
    param([string]$Text)
    return "'" + ($Text -replace "'", "'\''") + "'"
}

function Invoke-VoxaDistroScript {
    # Runs a bash script as root in Config.DistroName (wsl -d <distro> -u root
    # --exec bash -lc <script>; --exec keeps the script one argument instead of
    # joining it into a shell line). -Change for scripts that change the
    # distribution (blocked by -DryRun and -Check).
    param(
        [Parameter(Mandatory)][hashtable]$Config,
        [Parameter(Mandatory)][string]$Script,
        [switch]$Change,
        [int]$TimeoutSeconds = 0
    )
    $name = 'wsl'
    if ($Change) { $name = 'wsl.change' }
    $arguments = @{ ArgumentList = @('-d', $Config.DistroName, '-u', 'root', '--exec', 'bash', '-lc', ($Script -replace "`r", '')) }
    if ($TimeoutSeconds -gt 0) { $arguments.TimeoutSeconds = $TimeoutSeconds }
    return (Invoke-VoxaFacade -Name $name -Arguments $arguments)
}

function Get-VoxaComposeCommand {
    # Bash line that runs docker compose for the project in Config.InstallDir
    # (reached as /mnt/c/... via wslpath), with the GPU overlay when -Gpu.
    # Calls the Docker Engine's own binary, never a Docker Desktop shim.
    param([Parameter(Mandatory)][hashtable]$Config, [bool]$Gpu = $false, [Parameter(Mandatory)][string[]]$Arguments)
    $files = '-f compose.yml'
    if ($Gpu) { $files = '-f compose.yml -f compose.gpu.yml' }
    return ('cd "$(wslpath -u {0})" && /usr/bin/docker compose -p {1} {2} {3}' -f
        (ConvertTo-VoxaBashLiteral $Config.InstallDir), $Config.ComposeProject, $files, ($Arguments -join ' '))
}

function Get-VoxaUbuntuImage {
    # The pinned Ubuntu image: Url, Sha256 and its path in Config.DownloadDir.
    param([Parameter(Mandatory)][hashtable]$Config)
    return [pscustomobject]@{
        Url    = $script:UbuntuImageUrl
        Sha256 = $script:UbuntuImageSha256
        Path   = (Join-Path $Config.DownloadDir ($script:UbuntuImageUrl -split '/')[-1])
    }
}

function Get-VoxaWslVersion {
    # Version of the installed WSL ("wsl --version", first version number of
    # the localized output), $null when WSL is missing or too old to know
    # --version (the Windows inbox WSL).
    $r = Invoke-VoxaFacade -Name 'wsl' -Arguments @{ ArgumentList = @('--version') }
    if ($r.ExitCode -ne 0) { return $null }
    $m = [regex]::Match($r.Output, '(\d+\.\d+\.\d+)')
    if (-not $m.Success) { return $null }
    return [version]$m.Groups[1].Value
}

function Get-VoxaRebootMarkerPath {
    param([Parameter(Mandatory)][hashtable]$Config)
    return (Join-Path $Config.DataDir 'wsl-reboot-pending.txt')
}

function Test-VoxaWslRebootPending {
    # $true while the restart requested after installing WSL has not
    # happened yet: the marker holds the boot time of the requesting run.
    param([Parameter(Mandatory)][hashtable]$Config)
    $marker = Get-VoxaRebootMarkerPath -Config $Config
    if (-not (Test-Path -LiteralPath $marker)) { return $false }
    $boot = [string](Invoke-VoxaFacade -Name 'system.bootTime')
    return ([IO.File]::ReadAllText($marker).Trim() -eq $boot)
}

function Test-VoxaWslReady {
    # WSL is installed, new enough and usable (no restart pending).
    param([Parameter(Mandatory)][hashtable]$Config)
    $version = Get-VoxaWslVersion
    if ($null -eq $version -or $version -lt $script:MinWslVersion) { return $false }
    if (Test-VoxaWslRebootPending -Config $Config) { return $false }
    $status = Invoke-VoxaFacade -Name 'wsl' -Arguments @{ ArgumentList = @('--status') }
    return ($status.ExitCode -eq 0)
}

function Get-VoxaDistro {
    # The record of Config.DistroName from "wsl -l -v", or $null.
    param([Parameter(Mandatory)][hashtable]$Config)
    return (@(Get-VoxaWslDistributions) | Where-Object { $_.Name -eq $Config.DistroName } | Select-Object -First 1)
}

function Get-VoxaGpuDecision {
    # GPU or CPU from "nvidia-smi" under Windows: Gpu is $true when the driver
    # reports "CUDA Version: X.Y" of at least 12.6. Reason is for the log.
    param([Parameter(Mandatory)][hashtable]$Config)
    $r = Invoke-VoxaFacade -Name 'nvidia-smi'
    if ($r.ExitCode -ne 0) {
        return [pscustomobject]@{ Gpu = $false; CudaVersion = $null; Reason = 'Keine NVIDIA-GPU gefunden (nvidia-smi fehlt)' }
    }
    $m = [regex]::Match($r.Output, 'CUDA Version:\s*(\d+\.\d+)')
    if (-not $m.Success) {
        return [pscustomobject]@{ Gpu = $false; CudaVersion = $null; Reason = 'CUDA-Version in nvidia-smi nicht lesbar' }
    }
    $cuda = [version]$m.Groups[1].Value
    if ($cuda -lt $script:MinCudaVersion) {
        return [pscustomobject]@{ Gpu = $false; CudaVersion = "$cuda"
            Reason = "NVIDIA-Treiber zu alt (CUDA $cuda, noetig $($script:MinCudaVersion))" }
    }
    return [pscustomobject]@{ Gpu = $true; CudaVersion = "$cuda"; Reason = "NVIDIA-GPU mit CUDA $cuda" }
}

function Get-VoxaEngineHealth {
    # GET Config.EngineUrl/api/health: Ok when status is "ok"; Status is the
    # reported status or $null when the engine does not answer.
    param([Parameter(Mandatory)][hashtable]$Config)
    $r = Invoke-VoxaFacade -Name 'http.get' -Arguments @{ Url = "$($Config.EngineUrl)/api/health"; TimeoutSeconds = 5 }
    $status = $null
    if ($r.StatusCode -eq 200) {
        try { $status = [string](ConvertFrom-Json -InputObject $r.Body).status } catch { $status = $null }
    }
    return [pscustomobject]@{ Ok = ($status -eq 'ok'); Status = $status }
}

function Format-VoxaDuration {
    param([double]$Seconds)
    $s = [int][Math]::Floor($Seconds)
    return ('{0}:{1:00} min' -f [int][Math]::Floor($s / 60), ($s % 60))
}

function Wait-VoxaEngineHealth {
    # Polls /api/health until "ok" and shows how far model-init got (size of
    # the volume <project>_hf-hub-cache against the ~1.6 GB of the model) and
    # how long it took. Throws when model-init failed or after the time limit.
    param([Parameter(Mandatory)][hashtable]$Config, [bool]$Gpu = $false)
    $start = [DateTime](Invoke-VoxaFacade -Name 'time.now')
    $logsHint = "Grund: wsl -d $($Config.DistroName) -u root --exec bash -lc " +
        (ConvertTo-VoxaBashLiteral (Get-VoxaComposeCommand -Config $Config -Gpu $Gpu -Arguments @('logs', 'model-init'))) +
        ' (docs/setup-wsl2.md, Abschnitt 4).'
    $probe = "# voxa:health.progress`n" +
        "du -sb /var/lib/docker/volumes/$($Config.ComposeProject)_hf-hub-cache/_data 2>/dev/null | cut -f1`n" +
        "echo`n" +
        (Get-VoxaComposeCommand -Config $Config -Gpu $Gpu -Arguments @('ps', '-a', '--format', "'{{.State}} {{.ExitCode}}'", 'model-init')) +
        ' 2>/dev/null || true'
    Write-VoxaStatus -Result 'INFO' -Text 'Warte auf die Engine; beim ersten Start laedt sie das Modell (ca. 1,6 GB).'
    while ($true) {
        $elapsed = (([DateTime](Invoke-VoxaFacade -Name 'time.now')) - $start).TotalSeconds
        $health = Get-VoxaEngineHealth -Config $Config
        if ($health.Ok) {
            Write-VoxaStatus -Result 'INFO' -Text "Engine meldet ok nach $(Format-VoxaDuration $elapsed)."
            Write-VoxaLog -Step 'engine.health' -Result 'INFO' -Message "ok after $([int]$elapsed) s"
            return
        }
        $r = Invoke-VoxaDistroScript -Config $Config -Script $probe
        $lines = @($r.Output -split "`n" | ForEach-Object { $_.Trim() })
        $mb = 0
        if ($lines.Count -gt 0 -and $lines[0] -match '^\d+$') { $mb = [int]([long]$lines[0] / 1MB) }
        foreach ($line in $lines) {
            if ($line -match '^exited\s+(\d+)$' -and [int]$Matches[1] -ne 0) {
                throw "model-init endete mit Exit-Code $($Matches[1]); das Modell fehlt. $logsHint"
            }
        }
        if ($elapsed -ge $script:HealthTimeoutSeconds) {
            throw ("Die Engine meldet nach $(Format-VoxaDuration $elapsed) nicht 'ok' (zuletzt: $($health.Status)); " +
                "Modell bisher $mb MB. $logsHint")
        }
        $state = 'nicht erreichbar'
        if ($health.Status) { $state = $health.Status }
        Write-VoxaStatus -Result 'INFO' -Text ('Modell: {0} MB von ca. {1} MB, Engine: {2}, seit {3}' -f
            $mb, $script:ModelSizeMB, $state, (Format-VoxaDuration $elapsed))
        Invoke-VoxaFacade -Name 'time.sleep' -Arguments @{ Seconds = $script:HealthPollSeconds } | Out-Null
    }
}

# ------------------------------------------------------------ admin actions

function Invoke-VoxaAdminInstallWsl {
    # Elevated: installs WSL without a distribution (optional features, WSL
    # package) or, with Arguments.Mode = 'update', updates an old WSL.
    # Returns ExitCode, Output, Features and RestartNeeded (a feature waits
    # for the restart, or exit code 3010).
    param([hashtable]$Config, [hashtable]$Arguments)
    # "--update" only replaces the WSL package; a disabled feature needs
    # "--install", which enables the optional features.
    $before = Invoke-VoxaFacade -Name 'windows.features'
    $disabled = @($before.Keys | Where-Object { $before[$_] -notin @('Enabled', 'EnablePending') })
    $argumentList = @('--install', '--no-distribution', '--web-download')
    if ($Arguments.Mode -eq 'update' -and $disabled.Count -eq 0) { $argumentList = @('--update', '--web-download') }
    $r = Invoke-VoxaFacade -Name 'wsl.change' -Arguments @{ ArgumentList = $argumentList; TimeoutSeconds = 1800 }
    if ($r.ExitCode -ne 0 -and $r.ExitCode -ne 3010) {
        throw ('wsl {0} endete mit Exit-Code {1}: {2} {3}' -f ($argumentList -join ' '), $r.ExitCode, $r.Output, $r.Error).Trim()
    }
    $features = Invoke-VoxaFacade -Name 'windows.features'
    # Still disabled after wsl: a restart would not help.
    $off = @($features.Keys | Where-Object { $features[$_] -notin @('Enabled', 'EnablePending') })
    if ($off.Count -gt 0) {
        throw ('Windows-Features fuer WSL nicht aktiviert: {0}' -f (($off | ForEach-Object { "$_=$($features[$_])" }) -join ', '))
    }
    $pending = @($features.Keys | Where-Object { $features[$_] -ne 'Enabled' })
    return @{
        ExitCode      = $r.ExitCode
        Output        = $r.Output
        Features      = $features
        RestartNeeded = ($r.ExitCode -eq 3010 -or $pending.Count -gt 0)
    }
}

# -------------------------------------------------------------------- steps
# One bash script per step; the first line names it (also for the tests).

$script:SystemdTest = @'
# voxa:systemd.test
grep -qx 'systemd=true' /etc/wsl.conf && grep -qx 'default=root' /etc/wsl.conf && [ "$(ps -p 1 -o comm=)" = systemd ]
'@
$script:SystemdApply = @'
# voxa:systemd.apply
printf '[boot]\nsystemd=true\n\n[user]\ndefault=root\n' > /etc/wsl.conf
'@
# docs/setup-wsl2.md, section 2 (as root, so without sudo and usermod).
$script:DockerTest = @'
# voxa:docker.test
systemctl is-active --quiet docker && /usr/bin/docker compose version >/dev/null
'@
$script:DockerApply = @'
# voxa:docker.apply
set -eu
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y ca-certificates curl
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" > /etc/apt/sources.list.d/docker.list
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable --now docker.service containerd.service
'@
# docs/setup-wsl2.md, section 3.
$script:NvidiaTest = @'
# voxa:nvidia.test
command -v nvidia-ctk >/dev/null && grep -q '"nvidia"' /etc/docker/daemon.json
'@
$script:NvidiaApply = @'
# voxa:nvidia.apply
set -eu
export DEBIAN_FRONTEND=noninteractive
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | gpg --dearmor --yes -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' > /etc/apt/sources.list.d/nvidia-container-toolkit.list
apt-get update
apt-get install -y nvidia-container-toolkit
nvidia-ctk runtime configure --runtime=docker
systemctl restart docker
'@

function Get-VoxaEngineSteps {
    # Returns the engine steps in order (New-VoxaStep records). Decides GPU or
    # CPU once (read-only) and reports it on the console and in install.log.
    param([Parameter(Mandatory)][hashtable]$Config, [Parameter(Mandatory)]$State)
    $gpu = Get-VoxaGpuDecision -Config $Config
    $script:EngineGpu = [bool]$gpu.Gpu
    if ($gpu.Gpu) {
        Write-VoxaStatus -Result 'INFO' -Text "$($gpu.Reason): die Engine laeuft auf der GPU."
        Write-VoxaLog -Step 'engine.gpu' -Result 'INFO' -Message "gpu: $($gpu.Reason)"
    } else {
        Write-VoxaStatus -Result 'WARN' -Text "$($gpu.Reason). $($script:CpuHint)"
        Write-VoxaLog -Step 'engine.gpu' -Result 'INFO' -Message "cpu: $($gpu.Reason). $($script:CpuHint)"
    }
    $distro = $Config.DistroName
    $image = Get-VoxaUbuntuImage -Config $Config
    $variant = 'CPU'
    if ($gpu.Gpu) { $variant = 'GPU' }

    $steps = @(
        New-VoxaStep -Name 'engine.wsl' -Title "WSL2 (ab $($script:MinWslVersion))" `
            -Description 'WSL2 installieren bzw. aktualisieren (Admin-Rechte per UAC, ggf. Neustart von Windows)' `
            -Test { param($Context) Test-VoxaWslReady -Config $Context.Config } -Apply {
            param($Context)
            $config = $Context.Config
            $marker = Get-VoxaRebootMarkerPath -Config $config
            if (Test-VoxaWslRebootPending -Config $config) {
                Write-VoxaStatus -Result 'INFO' -Text 'WSL ist installiert, Windows wurde aber noch nicht neu gestartet.'
                return (Request-VoxaReboot)
            }
            # A marker of an earlier boot: the restart for WSL has happened.
            $afterReboot = Test-Path -LiteralPath $marker
            if ($afterReboot) { Remove-Item -LiteralPath $marker -Force }
            $mode = 'install'
            if ($null -ne (Get-VoxaWslVersion)) {
                $mode = 'update'
                Write-VoxaStatus -Result 'WARN' -Text 'WSL wird aktualisiert; laufende WSL-Distributionen (auch Docker Desktop) koennen dabei beendet werden.'
            }
            $r = Invoke-VoxaElevated -Action 'Invoke-VoxaAdminInstallWsl' -Arguments @{ Mode = $mode }
            if ($r.Cancelled) {
                throw 'Admin-Rechte wurden abgelehnt; ohne sie laesst sich WSL nicht einrichten. Installer erneut starten und UAC bestaetigen.'
            }
            if (-not $r.Ok) { throw "WSL einrichten fehlgeschlagen: $($r.Error)" }
            Write-VoxaLog -Step 'engine.wsl' -Result 'INFO' -Message "mode=$mode exit=$($r.Result.ExitCode) restart=$($r.Result.RestartNeeded)"
            $status = Invoke-VoxaFacade -Name 'wsl' -Arguments @{ ArgumentList = @('--status') }
            if ($status.ExitCode -eq 0 -and -not $r.Result.RestartNeeded) { return }
            if ($afterReboot) {
                throw "WSL ist nach dem Neustart nicht bereit: $($status.Output) $($status.Error)".Trim()
            }
            if (-not (Test-Path -LiteralPath $config.DataDir)) { New-Item -ItemType Directory -Force -Path $config.DataDir | Out-Null }
            [IO.File]::WriteAllText($marker, [string](Invoke-VoxaFacade -Name 'system.bootTime'), [Text.Encoding]::ASCII)
            return (Request-VoxaReboot)
        }

        New-VoxaStep -Name 'engine.image' -Title 'Ubuntu-Image fuer die Distribution' `
            -Description "Ubuntu-Image laden und Pruefsumme pruefen: $($image.Url)" -Test {
            param($Context)
            if ($null -ne (Get-VoxaDistro -Config $Context.Config)) { return $true }
            $img = Get-VoxaUbuntuImage -Config $Context.Config
            return ((Invoke-VoxaFacade -Name 'file.sha256' -Arguments @{ Path = $img.Path }) -eq $img.Sha256)
        } -Apply {
            param($Context)
            $img = Get-VoxaUbuntuImage -Config $Context.Config
            $dir = $Context.Config.DownloadDir
            if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
            $part = "$($img.Path).part"
            Write-VoxaStatus -Result 'INFO' -Text "Lade $($img.Url)"
            Invoke-VoxaFacade -Name 'http.download' -Arguments @{ Url = $img.Url; Path = $part } | Out-Null
            $hash = Invoke-VoxaFacade -Name 'file.sha256' -Arguments @{ Path = $part }
            if ($hash -ne $img.Sha256) {
                if (Test-Path -LiteralPath $part) { Remove-Item -LiteralPath $part -Force }
                throw "Pruefsumme des Ubuntu-Images stimmt nicht (erwartet $($img.Sha256), erhalten $hash)."
            }
            Move-Item -LiteralPath $part -Destination $img.Path -Force
            Write-VoxaLog -Step 'engine.image' -Result 'INFO' -Message "sha256 ok: $($img.Path)"
        }

        New-VoxaStep -Name 'engine.distro' -Title "WSL-Distribution $distro" `
            -Description "Distribution $distro aus dem Ubuntu-Image anlegen (wsl --import nach $($Config.DistroDir))" -Test {
            param($Context)
            $d = Get-VoxaDistro -Config $Context.Config
            return ($null -ne $d -and $d.Version -eq 2)
        } -Apply {
            param($Context)
            $config = $Context.Config
            $existing = Get-VoxaDistro -Config $config
            if ($null -ne $existing) {
                throw "Die Distribution $($config.DistroName) gibt es schon, aber als WSL $($existing.Version); bitte von Hand pruefen."
            }
            $img = Get-VoxaUbuntuImage -Config $config
            if (-not (Test-Path -LiteralPath $config.DistroDir)) { New-Item -ItemType Directory -Force -Path $config.DistroDir | Out-Null }
            $r = Invoke-VoxaFacade -Name 'wsl.change' -Arguments @{
                ArgumentList = @('--import', $config.DistroName, $config.DistroDir, $img.Path, '--version', '2'); TimeoutSeconds = 1800 }
            if ($r.ExitCode -ne 0) { throw "wsl --import $($config.DistroName) fehlgeschlagen: $($r.Output) $($r.Error)".Trim() }
            Remove-Item -LiteralPath $img.Path -Force -ErrorAction SilentlyContinue
            # Docker Desktop integrates its default distribution by default.
            $all = @(Get-VoxaWslDistributions)
            $ownDefault = @($all | Where-Object { $_.Name -eq $config.DistroName -and $_.Default }).Count -gt 0
            if ($ownDefault -and @($all | Where-Object { $_.Name -like 'docker-desktop*' }).Count -gt 0) {
                $text = "$($config.DistroName) ist jetzt die Standard-Distribution. In Docker Desktop unter Settings > Resources > " +
                    "WSL integration die Integration fuer $($config.DistroName) und fuer die Standard-Distribution ausgeschaltet lassen."
                Write-VoxaStatus -Result 'WARN' -Text $text
                Write-VoxaLog -Step 'engine.distro' -Result 'WARN' -Message $text
            }
        }

        New-VoxaStep -Name 'engine.systemd' -Title "systemd in $distro" `
            -Description "In $distro /etc/wsl.conf mit systemd=true und Standardbenutzer root schreiben, dann nur $distro neu starten" -Test {
            param($Context)
            (Invoke-VoxaDistroScript -Config $Context.Config -Script $script:SystemdTest).ExitCode -eq 0
        } -Apply {
            param($Context)
            $config = $Context.Config
            $r = Invoke-VoxaDistroScript -Config $config -Script $script:SystemdApply -Change
            if ($r.ExitCode -ne 0) { throw "wsl.conf schreiben fehlgeschlagen: $($r.Output) $($r.Error)".Trim() }
            # Restarts this distribution only; Windows and other distributions keep running.
            $r = Invoke-VoxaFacade -Name 'wsl.change' -Arguments @{ ArgumentList = @('--terminate', $config.DistroName) }
            if ($r.ExitCode -ne 0) { throw "wsl --terminate $($config.DistroName) fehlgeschlagen: $($r.Output) $($r.Error)".Trim() }
        }

        New-VoxaStep -Name 'engine.docker' -Title "Docker Engine in $distro" `
            -Description "Docker Engine und Compose-Plugin in $distro installieren (apt, docs/setup-wsl2.md Abschnitt 2)" -Test {
            param($Context)
            (Invoke-VoxaDistroScript -Config $Context.Config -Script $script:DockerTest).ExitCode -eq 0
        } -Apply {
            param($Context)
            $r = Invoke-VoxaDistroScript -Config $Context.Config -Script $script:DockerApply -Change -TimeoutSeconds $script:AptTimeoutSeconds
            if ($r.ExitCode -ne 0) { throw "Docker Engine installieren fehlgeschlagen (Exit-Code $($r.ExitCode)): $($r.Error)".Trim() }
        }
    )

    if ($gpu.Gpu) {
        $steps += New-VoxaStep -Name 'engine.nvidia' -Title "NVIDIA Container Toolkit in $distro" `
            -Description "NVIDIA Container Toolkit in $distro installieren und fuer Docker einrichten (docs/setup-wsl2.md Abschnitt 3)" -Test {
            param($Context)
            (Invoke-VoxaDistroScript -Config $Context.Config -Script $script:NvidiaTest).ExitCode -eq 0
        } -Apply {
            param($Context)
            $r = Invoke-VoxaDistroScript -Config $Context.Config -Script $script:NvidiaApply -Change -TimeoutSeconds $script:AptTimeoutSeconds
            if ($r.ExitCode -ne 0) { throw "NVIDIA Container Toolkit installieren fehlgeschlagen (Exit-Code $($r.ExitCode)): $($r.Error)".Trim() }
        }
    }

    $steps += New-VoxaStep -Name 'engine.compose' -Title "Engine starten ($variant)" `
        -Description "Compose-Projekt $($Config.ComposeProject) aus $($Config.InstallDir) starten ($variant): docker compose up -d --build" -Test {
        param($Context)
        $command = Get-VoxaComposeCommand -Config $Context.Config -Gpu $script:EngineGpu -Arguments @('ps', '--status', 'running', '--services')
        $r = Invoke-VoxaDistroScript -Config $Context.Config -Script ("# voxa:compose.test`n" + $command)
        $services = @($r.Output -split "`n" | ForEach-Object { $_.Trim() })
        return ($r.ExitCode -eq 0 -and $services -contains 'speaches' -and $services -contains 'engine')
    } -Apply {
        param($Context)
        $config = $Context.Config
        foreach ($file in @('compose.yml', 'compose.gpu.yml', 'engine')) {
            if (-not (Test-Path -LiteralPath (Join-Path $config.InstallDir $file))) {
                throw "$file fehlt in $($config.InstallDir); der Client-Schritt muss den Release-Inhalt dorthin kopieren."
            }
        }
        $command = Get-VoxaComposeCommand -Config $config -Gpu $script:EngineGpu -Arguments @('up', '-d', '--build')
        $r = Invoke-VoxaDistroScript -Config $config -Script ("# voxa:compose.up`n" + $command) -Change -TimeoutSeconds $script:ComposeTimeoutSeconds
        if ($r.ExitCode -ne 0 -and $r.Error -match 'port is already allocated|address already in use') {
            throw ("Port $(([uri]$config.EngineUrl).Port) ist schon belegt (laeuft noch der Pilot oder eine andere Engine?); " +
                "docker compose up fehlgeschlagen.")
        }
        # stderr also carries the build progress; the end holds the error.
        $tail = (@($r.Error -split "`n" | Where-Object { $_.Trim() }) | Select-Object -Last 5) -join ' '
        if ($r.ExitCode -ne 0) { throw "docker compose up fehlgeschlagen (Exit-Code $($r.ExitCode)): $tail".Trim() }
    }

    $steps += New-VoxaStep -Name 'engine.health' -Title "Engine bereit ($($Config.EngineUrl)/api/health)" `
        -Description "Warten, bis model-init das Modell (ca. 1,6 GB) geladen hat und $($Config.EngineUrl)/api/health ok meldet" -Test {
        param($Context)
        # Another engine on the same port (pilot) does not count.
        if ($null -eq (Get-VoxaDistro -Config $Context.Config)) { return $false }
        (Get-VoxaEngineHealth -Config $Context.Config).Ok
    } -Apply {
        param($Context)
        Wait-VoxaEngineHealth -Config $Context.Config -Gpu $script:EngineGpu
    }

    return $steps
}

Export-ModuleMember -Function *-Voxa*
