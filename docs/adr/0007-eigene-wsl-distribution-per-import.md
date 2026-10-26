# Eigene WSL-Distribution „VOXA“ per `wsl --import` aus einem gepinnten Ubuntu-Image

Der Installer legt die Engine in eine eigene WSL2-Distribution `VOXA`, nicht in eine vorhandene Ubuntu. Er lädt dafür das offizielle Ubuntu-24.04-WSL-Image von Canonical, prüft die SHA256 und legt die Distribution mit `wsl --import VOXA <DistroDir> <Image> --version 2` an. In der Distribution läuft alles als `root`, einen Linux-Benutzer gibt es nicht. Erhöht läuft nur, was die ganze Maschine betrifft: `wsl --install --no-distribution --web-download` bzw. `wsl --update --web-download` (`Invoke-VoxaAdminInstallWsl`). Verlangt das einen Neustart von Windows, fordert der Schritt ihn an und läuft nach der Anmeldung per RunOnce weiter. Umgesetzt ist das in `scripts/installer/engine.psm1`.

Eine eigene Distribution kollidiert nicht mit Docker Desktop oder einer vorhandenen Ubuntu mit eigenem Stack, und die Deinstallation ist ein `wsl --unregister VOXA`. Der Mehrplatz von 1–2 GB ist in #29 akzeptiert.

## Verfahren im Einzelnen

| Schritt | Befehl | Rechte |
|---|---|---|
| `engine.wsl` | fehlt WSL: `wsl --install --no-distribution --web-download`; ist es älter als 2.4.4: `wsl --update --web-download` | Admin (UAC) |
| `engine.image` | Download von `UbuntuImageUrl`, SHA256 gegen `UbuntuImageSha256` | Benutzer |
| `engine.distro` | `wsl --import VOXA %LOCALAPPDATA%\VOXA\wsl <Image> --version 2`, danach das Image löschen | Benutzer |
| `engine.systemd` | `/etc/wsl.conf` mit `[boot] systemd=true` und `[user] default=root`, dann `wsl --terminate VOXA` | Benutzer |
| `engine.docker` | `docs/setup-wsl2.md` Abschnitt 2 als root | Benutzer (root in VOXA) |
| `engine.nvidia` | nur bei GPU: `docs/setup-wsl2.md` Abschnitt 3 | Benutzer (root in VOXA) |
| `engine.compose` | `docker compose -p voxa -f compose.yml [-f compose.gpu.yml] up -d --build` im Installationsordner (`/mnt/c/…` per `wslpath`) | Benutzer (root in VOXA) |
| `engine.health` | `/api/health` abfragen, bis `ok` | Benutzer |

Jeder Schritt prüft vorher seinen Zustand, ein zweiter Lauf ändert nichts. Befehle in der Distribution laufen als `wsl -d VOXA -u root --exec bash -lc '<Skript>'`. Mit `--exec` bleibt das Skript ein einziges Argument. Mit `--` würde `wsl.exe` die Argumente zu einer Shell-Zeile zusammenfügen und die Quotierung verlieren. Jeder Aufruf, der etwas ändert, nennt `VOXA` (`-d`, `--import`, `--terminate`). `--shutdown` und `--set-default` kommen nicht vor.

**Neustart.** Nach dem Admin-Schritt liest der Installer den Zustand der optionalen Features `Microsoft-Windows-Subsystem-Linux` und `VirtualMachinePlatform`. Steht eines nicht auf `Enabled`, endet `wsl` mit 3010 oder meldet `wsl --status` einen Fehler, schreibt der Installer die Bootzeit von Windows nach `%LOCALAPPDATA%\VOXA\wsl-reboot-pending.txt` und gibt `Request-VoxaReboot` zurück. Startet die Kollegin den Installer vor dem Neustart erneut, erkennt er an der unveränderten Bootzeit, dass der Neustart aussteht, und fordert ihn wieder an, ohne erneute UAC-Abfrage. Ist WSL nach dem Neustart immer noch nicht bereit, bricht er mit der Meldung von `wsl --status` ab, statt endlos neu zu starten. Ist WSL schon installiert, aber eines der Features abgeschaltet, ruft die Admin-Aktion `--install --no-distribution` statt `--update` auf, denn nur das schaltet Features ein. Steht ein Feature danach weder auf `Enabled` noch auf `EnablePending`, bricht sie ab; ein Neustart hülfe nicht. Jeder Neustart zählt, auch einer aus anderem Grund. Der Marker bleibt nach dem erfolgreichen Neustart liegen. Geht WSL später kaputt, meldet der nächste Lauf deshalb einmal „nicht bereit“ statt einen Neustart anzufordern; der Lauf danach fordert ihn regulär an.

**Andere Distributionen beim Update.** `wsl --update` tauscht das WSL-Paket aus und beendet dabei vermutlich alle laufenden Distributionen, auch `docker-desktop` (nicht geprüft). Der Installer warnt davor auf der Konsole. Der Fall tritt nur bei WSL unter 2.4.4 ein; der Pilot ist durch die Vorprüfung schon vorher angehalten.

**Image.** `UbuntuImageUrl = https://releases.ubuntu.com/24.04.5/ubuntu-24.04.5-wsl-amd64.wsl`, `UbuntuImageSha256 = bb415d824822c4b878125729af451a5d18fb13d1cf5cbed9a7393ad64ac6039e`. Die URL ist der Eintrag `Ubuntu-24.04` im WSL-Manifest (`github.com/microsoft/WSL`, `distributions/DistributionInfo.json`), aus dem auch `wsl --list --online` liest. Die Prüfsumme steht dort gleichlautend wie in `releases.ubuntu.com/24.04.5/SHA256SUMS`. Gepinnt ist 24.04 LTS, nicht der Name `Ubuntu`, denn der zeigt inzwischen auf 26.04. Für 24.04 sind die Repositories von Docker und NVIDIA aus `docs/setup-wsl2.md` belegt.

**Offline.** Liegt die Datei mit passender Prüfsumme schon in `%LOCALAPPDATA%\VOXA\downloads`, lädt der Installer nichts. Docker, das NVIDIA Container Toolkit, die Images und das Modell brauchen trotzdem Internet.

## Considered Options

- **`wsl --install Ubuntu-24.04 --name VOXA --location <DistroDir> --no-launch --web-download`** (WSL ≥ 2.4.4). WSL lädt hier selbst und prüft die Prüfsumme aus dem Manifest. Dagegen spricht vor allem: Der Installer kann weder Version noch Prüfsumme selbst festhalten, und eine vorab abgelegte Datei geht nur über einen zweiten Weg (`--from-file`). Laut Microsoft-Doku legt die Installation zudem einen Startmenü-Eintrag und ein Terminal-Profil an (`shortcut.enabled` und `windowsterminal.enabled`, beide standardmäßig an). Ob `--import` das auch tut, ist nicht geprüft. Ein Klick darauf öffnet die interaktive Shell und damit den OOBE-Dialog „Create a default UNIX user account“. Der Name `VOXA` kollidiert dank `--name` nicht mit einer vorhandenen Store-Ubuntu. Verworfen.
- **Vorhandene Ubuntu mitbenutzen:** verworfen (#29). Sie kollidiert mit vorhandenen Stacks und mit der Integration von Docker Desktop, und die Deinstallation wäre nicht sauber.
- **Linux-Benutzer automatisch anlegen** (`useradd`, `wsl --manage VOXA --set-default-user`): Das bringt nichts, denn die Distribution dient nur der Engine, und die Kollegin meldet sich dort nie an. `root` als Standardbenutzer erspart `sudo`, `usermod -aG docker` und den Neustart der Distribution dafür. Sicherheitlich ändert das nichts: Die Distribution gehört allein dem Windows-Konto, Mitglied der Gruppe `docker` zu sein ist ohnehin gleichwertig zu `root`, und die Engine ist nur auf `127.0.0.1` gebunden (`compose.yml`).

## Docker Desktop

Docker Desktop integriert sich standardmäßig nur in die Standard-Distribution von WSL, weitere Distributionen nur nach eigenem Schalter. `wsl --import` macht `VOXA` nur dann zur Standard-Distribution, wenn es keine andere gibt. Passiert das neben `docker-desktop`, gibt der Installer eine Warnung aus und schreibt sie ins Protokoll: Die Integration für `VOXA` soll ausgeschaltet bleiben. Die Skripte rufen `/usr/bin/docker` mit vollem Pfad auf. Den Docker-Dienst prüft der Installer über `systemctl is-active docker`, damit ein CLI-Shim von Docker Desktop nicht als Docker Engine durchgeht. Das Risiko bleibt klein, ist aber nicht am echten Rechner geprüft.

## GPU

`nvidia-smi` unter Windows: Fehlt es, oder ist die CUDA-Version des Treibers unter 12.6, läuft die Engine auf der CPU (`compose.yml`), mit dem Hinweis „VOXA nutzt die CPU-Variante; Diktate dauern damit deutlich laenger.“ auf der Konsole und in `install.log`. Ab 12.6 kommen das NVIDIA Container Toolkit und `compose.gpu.yml` (`0.8.3-cuda-12.6.3`) dazu. Eine Probe `docker run --rm --gpus all … nvidia-smi` entfällt. Sie zöge ein zusätzliches Image. Ein Fehler der GPU-Durchreichung zeigt sich ohnehin beim Start von `speaches` und damit an `/api/health`.

## Gelesen und belegt (2026-10-26, auf dem Entwicklungsrechner)

- `wsl --version`: WSL 2.7.13.0, Kernel 6.18.33.2-2, Windows 10.0.26200.
- `wsl --help`: `--install` kennt `--from-file`, `--location`, `--name`, `--no-distribution`, `--no-launch`, `--version`, `--web-download`. `--import <Distro> <InstallLocation> <FileName> [--version]` ist vorhanden, dazu `--manage <Distro> --set-default-user` und `--terminate <Distro>`.
- `wsl --list --online`: `Ubuntu`, `Ubuntu-26.04`, `Ubuntu-24.04` und `Ubuntu-22.04` werden angeboten.
- Microsoft-Doku „Build a Custom Linux Distro for WSL“: `.wsl` ist ein gzip-komprimiertes Tar und gilt ab WSL 2.4.4. `oobe.command` läuft, wenn der Benutzer zum ersten Mal eine **interaktive** Shell öffnet.
- `nvidia-smi`: Treiber 596.72, „CUDA Version: 13.2“, ergibt GPU.

## Nicht verifiziert (offen für den manuellen Prüfablauf)

- Ob `wsl --import` die `.wsl`-Datei von Canonical (gzip-Tar mit `/etc/wsl-distribution.conf`) ohne OOBE anlegt und ob ein nicht interaktives `wsl -d VOXA -u root --exec …` den OOBE-Dialog nie auslöst. Belegt ist nur die Doku-Aussage „interaktive Shell“.
- Ob `wsl --install --no-distribution --web-download` auf einem Rechner mit dem alten, in Windows enthaltenen `wsl.exe` angenommen wird. Ebenso offen: welcher Exit-Code dabei kommt, ob 0 oder 3010 bei ausstehendem Neustart. Die Erkennung stützt sich deshalb auf den Zustand der Features und auf `wsl --status`.
- Ob `wsl --update` ohne Admin-Rechte liefe. Der Installer ruft es erhöht auf.
- Ob `wsl --install --no-distribution` auf einem Rechner mit aktuellem WSL ein abgeschaltetes Feature wieder einschaltet.
- Verhalten mit einer echten Docker-Desktop-Installation.
- Nichts davon wurde auf diesem Rechner ausgeführt: kein `--install`, `--import`, `--terminate`, kein Download, kein apt, kein Compose. Hier läuft der Pilot in `Ubuntu`.

## Consequences

Der erste Lauf auf einem Rechner ohne WSL braucht eine UAC-Bestätigung und einen Neustart. Alles Weitere läuft als angemeldeter Benutzer. Ein neues Ubuntu-Image heißt: URL und Prüfsumme in `engine.psm1` gemeinsam ändern. Wer `VOXA` interaktiv öffnet, kann den Ubuntu-Dialog zur Benutzeranlage sehen. Für die Engine ist er ohne Bedeutung.
