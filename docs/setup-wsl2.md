# Engine einrichten: Docker Engine und NVIDIA Container Toolkit in WSL2

Der Normalweg ist der Installer (`VOXA-Installer.cmd`, siehe [README](../README.md#installation)). Diese Anleitung gilt für die manuelle Einrichtung und die Fehlersuche. Der Installer führt die Abschnitte 2 und 3 selbst aus, in seiner eigenen Distribution `VOXA` als `root` (ohne `sudo`, ohne Linux-Benutzer).

Die VOXA-Engine läuft unter der Docker Engine in einer WSL2-Distribution (Ubuntu), nicht unter Docker Desktop. Docker Desktop ist für Firmen ab 250 Mitarbeitern oder 10 Mio. $ Umsatz lizenzpflichtig (ADR 0002). Die GPU wird über das NVIDIA Container Toolkit durchgereicht.

Die Engine besteht aus drei Diensten:

- `speaches`: Spracherkennung mit faster-whisper `large-v3-turbo`, ohne Host-Port. Das Image ist auf eine feste Version gepinnt (`0.8.3-cpu`, mit GPU `0.8.3-cuda-12.6.3`).
- `model-init`: lädt beim Start einmal das Modell in speaches und beendet sich.
- `engine`: VOXA-Engine-API, nur auf `127.0.0.1:8080` erreichbar, ohne Anmeldung.

## 1. WSL2 und Ubuntu

In PowerShell (als Administrator, einmalig):

```powershell
wsl --install -d Ubuntu
wsl -l -v   # Ubuntu muss VERSION 2 zeigen
```

Den NVIDIA-Treiber installiert man nur unter **Windows**. In Ubuntu wird kein Grafiktreiber installiert. Prüfen in Ubuntu:

```bash
nvidia-smi
```

## 2. Docker Engine in Ubuntu

Nach der offiziellen Anleitung für Ubuntu (docs.docker.com/engine/install/ubuntu):

```bash
sudo apt-get update
sudo apt-get install -y ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
  https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo usermod -aG docker "$USER"   # danach WSL neu starten: wsl --shutdown
```

Falls systemd in WSL nicht aktiv ist, in `/etc/wsl.conf` eintragen und WSL neu starten:

```ini
[boot]
systemd=true
```

Prüfen:

```bash
docker run --rm hello-world
docker compose version
```

## 3. NVIDIA Container Toolkit

Nach docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html:

```bash
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey \
  | sudo gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
curl -s -L https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
  | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
  | sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list
sudo apt-get update
sudo apt-get install -y nvidia-container-toolkit
sudo nvidia-ctk runtime configure --runtime=docker
sudo systemctl restart docker
```

GPU im Container prüfen:

```bash
docker run --rm --gpus all ubuntu nvidia-smi
```

Die Ausgabe muss dieselbe GPU zeigen wie `nvidia-smi` unter Windows. Das Image `speaches:0.8.3-cuda-12.6.3` baut auf CUDA 12.6 auf (`NVIDIA_REQUIRE_CUDA=cuda>=12.6`): `nvidia-smi` sollte rechts oben `CUDA Version: 12.6` oder höher zeigen; bei einem älteren Treiber kann das NVIDIA Container Toolkit den Start mit `unsatisfied condition: cuda>=12.6` ablehnen. Dann den NVIDIA-Treiber unter Windows aktualisieren.

## 4. Engine starten

Im Repository (in WSL z. B. unter `/mnt/c/Users/<name>/git/VOXA`):

```bash
docker compose -f compose.yml -f compose.gpu.yml up -d
docker compose logs -f model-init   # erster Start: lädt das Modell (ca. 1,6 GB)
```

Ohne GPU genügt `docker compose up -d` (speaches läuft dann auf der CPU, deutlich langsamer).

Ablauf beim Start: speaches meldet sich über seinen Healthcheck gesund (`/health` alle 10 s; Fehlversuche in den ersten 120 s zählen nicht). Erst dann startet `model-init` und ruft einmal `POST /v1/models/<Modell>` an speaches auf, mit dem Modell aus `VOXA_STT_MODEL` (dieselbe Einstellung wie für die Engine). Beim ersten Start lädt speaches dabei das Modell von Hugging Face in das Volume `voxa_hf-hub-cache`: für das Standardmodell ca. 1,6 GB, bei 100 Mbit/s gut zwei Minuten. Der Aufruf kehrt erst nach dem Download zurück; das Log von `model-init` zeigt dann `Model '…' downloaded`, bei späteren Starts sofort `Model '…' already exists`. Danach ist `model-init` beendet (`docker compose ps -a` zeigt `Exited (0)`).

Bis das Modell da ist, meldet `/api/health` `"degraded"` mit `speaches.detail` „Modell fehlt oder wird noch geladen (erster Start)“, und ein Diktat bekommt 503 „Modell fehlt“. Der Client zeigt „Modell fehlt“, behält die Aufnahme (**Letztes Diktat erneut senden** im Tray-Menü), und der Tooltip zeigt „VOXA – Engine erreichbar, Modell fehlt“.

Endet `model-init` mit einem Exit-Code ungleich 0, steht der Grund in `docker compose logs model-init` (z. B. kein Internet oder ein unbekanntes Modell, dann 404). Danach die Engine erneut starten (`docker compose -f compose.yml -f compose.gpu.yml up -d`); das startet `model-init` noch einmal. speaches fragt beim Aufruf immer Hugging Face nach der Modellliste; ohne Internet endet `model-init` deshalb auch dann mit einem Fehler, wenn das Modell schon im Volume liegt. Maßgeblich ist `/api/health`.

Einstellungen über Umgebungsvariablen oder eine `.env` neben `compose.yml`:

| Variable | Standard | Bedeutung |
|---|---|---|
| `VOXA_STT_MODEL` | `deepdml/faster-whisper-large-v3-turbo-ct2` | Modell in speaches |
| `VOXA_VOCABULARY` | leer | Fachbegriffe, durch Komma getrennt; belegt beim ersten Start die Fachbegriff-Liste vor (danach `GET/PUT /api/fachbegriffe`), die als Prompt an speaches geht |
| `VOXA_ENGINE_PORT` | `8080` | Port der Engine auf `127.0.0.1`; bei einem anderen Port im Client unter **Einstellungen** die Engine-URL anpassen (z. B. `http://127.0.0.1:8090`) |
| `VOXA_SPEACHES_TIMEOUT` | `120` | Wartezeit der Engine auf eine Antwort von speaches, in Sekunden |
| `VOXA_AUDIO_AUFBEWAHRUNG_TAGE` | `7` | Tage, die das Audio nach dem fertigen Transkript erhalten bleibt; `0` = sofort löschen |
| `VOXA_WORK_DIR` | leer (`/data/audio`) | Pfad im Container für das Audio der Besprechungen; muss in einem Volume liegen, sonst geht das Audio beim Neuanlegen des Containers verloren |
| `VOXA_ALLOWED_HOSTS` | leer | Weitere Hostnamen der Engine neben `127.0.0.1` und `localhost`, durch Komma getrennt |
| `TZ` | `Europe/Berlin` | Zeitzone für Datum und Uhrzeit im Export |

Die Sprache ist fest `de`. Das Modell bleibt nach dem ersten Gebrauch geladen (`STT_MODEL_TTL=-1` in `compose.yml`). Die Datenbank der Engine und das Audio der Besprechungen (`/data/audio`) liegen im Volume `voxa_voxa-data`, das Modell im Volume `voxa_hf-hub-cache`. Transkripte bleiben, bis die Besprechung in der Web-UI gelöscht wird. Die Container-Logs rotieren (je Dienst höchstens drei Dateien zu 10 MB).

Die Engine hat keine eigene Anmeldung; die Bindung an `127.0.0.1` bleibt. Für den Betrieb auf einem Server gehört sie hinter einen Reverse-Proxy mit Anmeldung auf demselben Rechner, und der Hostname, unter dem der Proxy sie anbietet, kommt in `VOXA_ALLOWED_HOSTS`. Anfragen an andere Hostnamen beantwortet die Engine mit 400, schreibende Anfragen (`POST`, `PUT`, `PATCH`, `DELETE`) von einer Seite mit anderer Herkunft (`Origin`) mit 403.

## 5. Prüfen

Zustand von Engine und speaches:

```bash
curl -s http://127.0.0.1:8080/api/health
```

`"status": "ok"` heißt: speaches ist erreichbar und das Modell liegt bereit. `"degraded"` nennt den Grund unter `speaches.detail`. `/api/health` antwortet spätestens nach etwa 3 s, auch wenn speaches hängt. Dieselben Angaben zeigt die Web-UI unter **Diagnose**.

Ein Diktat schicken (eine beliebige kurze Aufnahme `recording.wav`). Der erste Aufruf lädt das Modell auf die GPU und ist langsamer; gemessen wird ab dem zweiten:

```bash
curl -s -F "file=@recording.wav" http://127.0.0.1:8080/api/diktat
curl -s -o /dev/null -w "%{time_total}\n" -F "file=@recording.wav" http://127.0.0.1:8080/api/diktat
```

Die Antwort enthält `text` und `elapsed_ms` (Zeit der Spracherkennung in der Engine). Bitte beide Werte und `time_total` notieren. Vergleichswert: STEFAN misst für faster-whisper turbo auf der GPU 176 ms, nativ unter Windows (ADR 0001). Ob der Container unter WSL2 so schnell ist, ist noch nicht gemessen.

## 6. Autostart

Mit systemd (Abschnitt 2) startet die Docker Engine zusammen mit der Distribution. Falls nicht, nach docs.docker.com/engine/install/linux-postinstall einschalten:

```bash
sudo systemctl enable docker.service containerd.service
```

Die Dienste `speaches` und `engine` startet die Docker Engine dann selbst wieder (`restart: unless-stopped` in `compose.yml`), außer sie wurden mit `docker compose stop` angehalten. `model-init` startet sie nicht wieder (`restart: "no"`); das Modell liegt dann schon im Volume.

Die Distribution selbst startet erst, wenn sie aufgerufen wird. Damit die Engine nach der Anmeldung an Windows bereitsteht, in der Aufgabenplanung eine Aufgabe anlegen: Trigger „Bei Anmeldung“, Aktion „Programm starten“ mit `wsl.exe` und den Argumenten `-d Ubuntu --exec sleep infinity`. Der Aufruf läuft weiter und hält die Distribution in Betrieb. Er öffnet dabei ein Konsolenfenster; wer es schließt, beendet ihn, und die Distribution kann sich im Leerlauf beenden. Nach der nächsten Anmeldung zeigt der Tooltip des VOXA-Tray-Symbols „VOXA – Engine erreichbar“.

Der Installer legt dieselbe Aufgabe an, nennt sie „VOXA Engine“ und versteckt sie: Aktion `conhost.exe` mit den Argumenten `--headless wsl.exe -d VOXA --exec sleep infinity`, also ohne Konsolenfenster. Wer sie von Hand anlegt und den Namen „VOXA Engine“ beibehält, löst beim Installer den Halt für eine manuelle Einrichtung aus (siehe unten).

Aktualisieren, Backup und Deinstallation der manuellen Einrichtung stehen im [README](../README.md#betrieb-der-manuellen-einrichtung).

## 7. Fehlersuche

Mit dem Installer eingerichtet:

- **`install.log`** (`%LOCALAPPDATA%\VOXA\install.log`): Protokoll jedes Installer-Laufs, Schritt für Schritt mit Ergebnis. Es bleibt auch nach dem Deinstallieren.
- **„VOXA Status“** im Startmenü (oder `VOXA-Installer.cmd -Check`): je eine Zeile `[OK]`, `[WARN]` oder `[FEHLER]` zu WSL, Distribution, GPU, Engine, Aufgabe und Client. Es ändert nichts.
- **`model-init`** (Modell wird nicht geladen, siehe Abschnitt 4): das Log in der Distribution `VOXA` lesen, in PowerShell (`<name>` anpassen):

  ```powershell
  wsl -d VOXA -u root --exec bash -lc 'cd /mnt/c/Users/<name>/AppData/Local/Programs/VOXA && docker compose -p voxa logs model-init'
  ```

  Mit `engine` oder `speaches` statt `model-init` zeigt derselbe Befehl die Logs der anderen Dienste, mit `ps -a` statt `logs model-init` den Zustand der Container.

Bei manueller Einrichtung gelten die Befehle aus den Abschnitten 4 und 5 im Repository; der Zustand der Engine steht in `/api/health`.

## Umzug einer manuellen Einrichtung

Der Installer erkennt eine manuelle Einrichtung (Pilot), hält an und ändert nichts, wenn er eines davon findet:

- eine WSL-Distribution außer `VOXA` und `docker-desktop*` mit dem Compose-Projekt `voxa`, auch gestoppt, oder nach `docker compose down` mit den Docker-Volumes dieses Projekts (z. B. `voxa_voxa-data`);
- eine Aufgabe „VOXA Engine“, deren Aktion nicht `-d VOXA` startet;
- eine `VOXA.lnk` im Autostart-Ordner, deren Ziel nicht unter `%LOCALAPPDATA%\Programs\VOXA` liegt.

`VOXA-Installer.cmd -Check` meldet dieselben Funde als Hinweis, ohne anzuhalten. Der Umzug ist ein Handschritt:

1. **Transkripte sichern**, wie im [README unter „Backup“](../README.md#backup): Volume `voxa_voxa-data` als `voxa-data.tar.gz`. Liegt die Datei im Dateisystem der alten Distribution, nach `C:\Users\<name>\Documents` kopieren (in der Distribution z. B. `cp voxa-data.tar.gz /mnt/c/Users/<name>/Documents/`). **Die Sicherung prüfen, bevor etwas gelöscht wird:** `tar tzf voxa-data.tar.gz` muss `voxa-engine.sqlite3` auflisten, und die kopierte Datei in `Documents` darf nicht leer sein. Ohne geprüfte Sicherung nicht weitermachen: Schritt 2 löscht die Volumes mit allen Transkripten.
2. **Alte Einrichtung stoppen und entfernen:** den Client über **Beenden** im Tray-Menü schließen. In der alten Distribution `docker compose down` (ohne `-v`) ausführen und danach die Volumes entfernen, denn der Installer hält auch an ihnen an: `docker volume rm voxa_voxa-data voxa_hf-hub-cache` (oder gleich `docker compose down -v`, aber erst nach der geprüften Sicherung aus Schritt 1). Die Aufgabe „VOXA Engine“ in der Aufgabenplanung löschen und `VOXA.lnk` aus dem Autostart-Ordner (`shell:startup`) entfernen. Die alte Distribution selbst darf bleiben.
3. **Installer starten** (`VOXA-Installer.cmd`, siehe [README](../README.md#installation)).
4. **Backup in die Distribution VOXA zurückspielen**, mit dem Befehl aus dem [README](../README.md#transkripte-sichern-und-wiederherstellen). Statt `VOXA-Sicherung-<Datum>.tar.gz` den Namen der Sicherung einsetzen (hier `voxa-data.tar.gz`).
5. **Prüfen** mit „VOXA Status“ im Startmenü: keine Zeile `[FEHLER]`, und die Web-UI unter <http://127.0.0.1:8080> zeigt die Besprechungen.
