# VOXA

VOXA macht gesprochene Sprache lokal zu Text, ohne Cloud-Dienst:

- **Diktat**: Du hältst den Diktat-Hotkey, sprichst, und der Text landet an der Cursorposition der aktiven Anwendung. Diktate werden nicht gespeichert.
- **Besprechung**: VOXA nimmt eine Besprechung in zwei Spuren auf, der **Eigenen Spur** (Besprechungs-Mikrofon) und der **Gegenüber-Spur** (Besprechungs-App oder Wiedergabegerät), und erzeugt daraus ein **Transkript** mit Zeitstempeln und Zuordnung zur Spur. Eine vorhandene Aufnahme lässt sich hochladen; sie wird zu einer Besprechung mit einer **Gemischten Spur**.

Die Begriffe sind in [CONTEXT.md](CONTEXT.md) festgelegt.

## Architektur

VOXA besteht aus zwei Teilen, die über HTTP sprechen ([ADR 0001](docs/adr/0001-client-und-engine-ueber-openai-transcription-api.md)):

- **Client** (`client/`, Windows, Python): Diktat-Hotkey per Low-Level-Hook ([ADR 0003](docs/adr/0003-diktat-hotkey-per-low-level-hook.md)), Aufnahme, Einfügen, Tray-Symbol und Einstellungen. Die Besprechung nimmt der Aufnahme-Helfer `VoxaCapture.exe` auf, ein kleines C#-Programm auf dem .NET Framework 4.8 ([ADR 0004](docs/adr/0004-besprechung-in-zwei-spuren-per-nativem-aufnahme-helfer.md), [client/capture/README.md](client/capture/README.md)).
- **Engine** (`engine/`, Docker Compose): VOXA-Engine mit API und Web-UI sowie [speaches](https://github.com/speaches-ai/speaches) für die Spracherkennung (faster-whisper `large-v3-turbo`). Sie läuft unter der Docker Engine in WSL2 mit GPU ([ADR 0002](docs/adr/0002-docker-engine-in-wsl2.md)).

Das Audio einer Besprechung bleibt nach dem fertigen Transkript 7 Tage erhalten (`VOXA_AUDIO_AUFBEWAHRUNG_TAGE`, `0` = sofort löschen); danach löscht die Engine es selbst.

## Repository holen

```bash
git clone http://mb-vsv-cast:3003/Breuckmann/VOXA.git
cd VOXA
```

Engine und Client werden aus diesem Ordner eingerichtet. Unter Windows liegt er z. B. in `C:\Users\<name>\VOXA`, in WSL ist das `/mnt/c/Users/<name>/VOXA`.

## Engine einrichten

Die vollständige Anleitung (WSL2, Docker Engine, NVIDIA Container Toolkit) steht in [docs/setup-wsl2.md](docs/setup-wsl2.md). Danach im Repository in WSL:

```bash
docker compose -f compose.yml -f compose.gpu.yml up -d
```

Ohne GPU genügt `docker compose up -d` (deutlich langsamer). Die Engine ist nur von diesem Rechner aus erreichbar, die Web-UI unter <http://127.0.0.1:8080>. Die Einstellungen der Engine (`VOXA_STT_MODEL`, `VOXA_VOCABULARY`, `VOXA_ENGINE_PORT`, `VOXA_SPEACHES_TIMEOUT`, `VOXA_AUDIO_AUFBEWAHRUNG_TAGE`, `VOXA_WORK_DIR`, `VOXA_ALLOWED_HOSTS`, `TZ`) stehen in [.env.example](.env.example) und in [docs/setup-wsl2.md](docs/setup-wsl2.md#4-engine-starten). Wer `VOXA_ENGINE_PORT` ändert, trägt im Client unter **Einstellungen** die passende Engine-URL ein (z. B. `http://127.0.0.1:8090`); **Web-UI öffnen** folgt dieser URL.

Die Engine hat keine eigene Anmeldung und ist nur über `127.0.0.1` erreichbar. Auf einem Server gehört sie hinter einen Reverse-Proxy mit Anmeldung; dessen Hostname kommt in `VOXA_ALLOWED_HOSTS`. Andere Hostnamen weist die Engine mit 400 ab, schreibende Anfragen von Seiten fremder Herkunft (Origin) mit 403.

## Client installieren

Voraussetzungen: Windows 10/11, Python 3.12 oder neuer, .NET Framework 4.8 (in Windows enthalten). Die Gegenüber-Spur aus einer Besprechungs-App braucht Windows 10 2004 oder neuer.

Im Repository-Root in PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install-voxa.ps1 -DryRun     # nur prüfen, nichts ändern
powershell -ExecutionPolicy Bypass -File .\scripts\install-voxa.ps1             # .venv, client\requirements.txt, VoxaCapture.exe bauen
powershell -ExecutionPolicy Bypass -File .\scripts\install-voxa.ps1 -Autostart  # zusätzlich Verknüpfung VOXA.lnk im Autostart-Ordner
```

Weitere Schalter: `-ForceRecreateVenv` legt `.venv` neu an, `-VerbosePip` zeigt die volle pip-Ausgabe.

Client starten (Arbeitsverzeichnis `client\`; den Helfer erwartet der Client unter `client\capture\bin\VoxaCapture.exe`):

```powershell
cd client
..\.venv\Scripts\pythonw.exe -m voxa_client
```

## Bedienung

### Diktat

- **Halten** des Diktat-Hotkeys (Standard Strg+D, mindestens 300 ms) startet ein Diktat. Beim Loslassen wird der Text an der Cursorposition eingefügt.
- **Kurzes Antippen** reicht die Tastenkombination unverändert an die Anwendung weiter.
- **Dauerdiktat**: Hältst du länger als 60 s, läuft das Diktat nach dem Loslassen weiter, bis du den Hotkey erneut antippst.
- **Ausnahmen**: In Anwendungen auf der Ausnahmeliste (Prozessname oder Teil des Fenstertitels) greift der Hotkey gar nicht.
- **Esc** verwirft ein laufendes Diktat; scheitert es an der Engine, legt **Letztes Diktat erneut senden** im Tray-Menü den Text in die Zwischenablage.
- **Mikrofonwechsel**: Stellst du in Windows ein anderes Standardmikrofon ein, nutzt VOXA es ab dem nächsten Öffnen der **Einstellungen** (oder nach einem Gerätefehler).

### Besprechung

Im Tray-Menü **Besprechung starten…** wählen. Im Dialog wählst du das Besprechungs-Mikrofon (Standard: wie Diktat-Mikrofon) und die Quelle der Gegenüber-Spur (Besprechungs-App oder Wiedergabegerät) und bestätigst: „Alle Teilnehmenden sind mit der Aufnahme einverstanden.“ Erst nach dieser Einwilligungsbestätigung beginnt die Aufnahme. Ohne Headset nimmt das Mikrofon auch den Ton des Wiedergabegeräts auf; doppelte Texte blendet die Web-UI aus. **Besprechung beenden** im Tray-Menü stoppt sie; der Client überträgt die restlichen Abschnitte, die Engine erstellt das Transkript.

Ist die Engine während der Besprechung nicht erreichbar, läuft die Aufnahme weiter; die Abschnitte werden später übertragen, auch nach einem Neustart des Clients.

Ist die Engine schon beim Start nicht erreichbar, beginnt die Aufnahme trotzdem; der Client legt die Besprechung an, sobald die Engine erreichbar ist, und überträgt dann alle Abschnitte. Nimmt eine Besprechung nach einem Absturz des Clients keine Abschnitte mehr an (z. B. weil sie in der Web-UI beendet wurde) oder kennt die Engine sie nicht mehr, landen die restlichen Abschnitte in einer neuen Besprechung „… (wiederhergestellt)“. Wurde sie in der Web-UI verworfen, entfernt der Client die lokalen Dateien und meldet das einmal. Eine Besprechung ganz ohne Ton wird verworfen.

Nach dem Beenden meldet der Client „Transkript fertig“ bzw. „Transkript fehlgeschlagen“ (er fragt höchstens 30 Minuten lang nach). **Letzte Besprechung öffnen** im Tray-Menü zeigt die Besprechung in der Web-UI.

### Web-UI

**Web-UI öffnen** im Tray-Menü führt zu <http://127.0.0.1:8080>: Besprechungen mit Transkript und Export, **Hochladen** einer vorhandenen Aufnahme, Fachbegriffe und Diagnose. Die Liste aktualisiert sich selbst (neue Besprechungen und Statuswechsel erscheinen ohne Neuladen, eine laufende Suche bleibt); ihre Suche findet Besprechungen über Titel und Transkript; den Titel änderst du mit dem Stift-Knopf neben der Überschrift. Hat das Besprechungs-Mikrofon ohne Headset das Gegenüber mit aufgenommen, blendet die Detailansicht diese doppelten Ich-Segmente aus; der Hinweis darüber zeigt sie auf Wunsch wieder an. Ebenso blendet sie unsichere Segmente aus, die die Erkennung vermutlich erfunden hat (Schleifen, Text ohne Sprache), und fasst zusammengehörige Segmente einer Spur zu Äußerungen zusammen. Solange das Audio aufbewahrt ist, transkribiert **Neu transkribieren** die Besprechung mit den aktuellen Fachbegriffen noch einmal. Kopieren und Herunterladen folgen der Anzeige: Ausgeblendetes lassen sie weg. Läuft eine Besprechung noch, zeigt die Detailansicht das bisher transkribierte Transkript mit dem Hinweis „Live“ und ergänzt es selbst, sobald ein weiterer Abschnitt fertig ist (etwa ein bis zwei Minuten nach dem Gesprochenen); „Stand bis HH:MM kopieren“ kopiert den bisherigen Stand, Herunterladen gibt es erst beim fertigen Transkript.

Transkripte bleiben in der Engine, bis du die Besprechung löschst. Gelöscht wird mit dem Löschknopf in der Detailansicht der Besprechung; das Löschen ist endgültig und entfernt Transkript, Wellenform und noch vorhandenes Audio sofort.

Der Tooltip des Tray-Symbols zeigt, ob die Engine erreichbar ist („VOXA – Engine erreichbar“ bzw. „VOXA – Engine nicht erreichbar“). „VOXA – Engine erreichbar, Modell fehlt“ heißt: speaches lädt das Modell noch (erster Start, siehe [docs/setup-wsl2.md](docs/setup-wsl2.md#4-engine-starten)).

## Einstellungen und Daten

| Was | Wo |
|---|---|
| Einstellungen des Clients (Diktat-Hotkey, Ausnahmen, Diktat-Mikrofon, Engine-URL) | `%APPDATA%\VOXA\client.json`, bearbeitbar über **Einstellungen** im Tray-Menü |
| Arbeitsverzeichnis laufender Besprechungen (Abschnitte bis zur Bestätigung durch die Engine) | `%LOCALAPPDATA%\VOXA\besprechungen\<id>` |
| Logdatei des Clients (höchstens 1 MB, dazu drei ältere Dateien `client.log.1` bis `.3`; nie mit Text eines Diktats) | `%LOCALAPPDATA%\VOXA\client.log`, Ordner über **Log-Ordner öffnen** im Tray-Menü |
| Datenbank und Audio der Engine | Docker-Volume `voxa_voxa-data` |
| Modell der Spracherkennung | Docker-Volume `voxa_hf-hub-cache` |

## Betrieb

Die Docker-Befehle laufen in WSL im Repository. Ohne GPU entfällt jeweils `-f compose.yml -f compose.gpu.yml`.

### Aktualisieren

```bash
git pull
docker compose -f compose.yml -f compose.gpu.yml up -d --build
```

`--build` baut das Engine-Image neu; die Daten in den Volumes bleiben erhalten. speaches ist auf eine feste Version gepinnt (`0.8.3-cpu` in `compose.yml`, `0.8.3-cuda-12.6.3` in `compose.gpu.yml`); eine neue Version kommt erst, wenn der Tag dort angehoben wird. Danach den Client über **Beenden** im Tray-Menü schließen, `powershell -ExecutionPolicy Bypass -File .\scripts\install-voxa.ps1` erneut ausführen (neue Abhängigkeiten, Aufnahme-Helfer) und den Client wieder starten.

### Backup

Zu sichern ist nur das Volume `voxa_voxa-data` (Datenbank mit allen Transkripten); das Modell in `voxa_hf-hub-cache` lädt der Dienst `model-init` beim nächsten Start neu herunter. Die Engine dafür kurz anhalten, damit die Datenbank in sich stimmig ist:

```bash
docker compose stop engine
docker run --rm -v voxa_voxa-data:/data:ro -v "$PWD":/backup ubuntu tar czf /backup/voxa-data.tar.gz -C /data .
docker compose start engine
```

Zurückspielen mit gestoppter Engine: `docker run --rm -v voxa_voxa-data:/data -v "$PWD":/backup ubuntu tar xzf /backup/voxa-data.tar.gz -C /data`.

### Autostart

Den Client startet die Verknüpfung aus `install-voxa.ps1 -Autostart`. Für die Engine siehe [docs/setup-wsl2.md](docs/setup-wsl2.md#6-autostart).

### Deinstallation

1. Client über **Beenden** im Tray-Menü schließen.
2. Autostart-Verknüpfung, `.venv` und die Daten des Clients entfernen (PowerShell, im Repository-Root):

   ```powershell
   Remove-Item "$([Environment]::GetFolderPath('Startup'))\VOXA.lnk" -ErrorAction SilentlyContinue
   Remove-Item -Recurse -Force .venv, "$env:APPDATA\VOXA", "$env:LOCALAPPDATA\VOXA"
   ```

   `%LOCALAPPDATA%\VOXA` enthält auch noch nicht übertragene Abschnitte laufender Besprechungen.
3. Engine mit Images und Volumes entfernen (WSL). Die Volumes enthalten alle Transkripte; vorher ein Backup ziehen, falls sie noch gebraucht werden.

   ```bash
   docker compose -f compose.yml -f compose.gpu.yml down --rmi all
   docker volume rm voxa_voxa-data voxa_hf-hub-cache
   ```

4. Das Repository-Verzeichnis löschen.

## Entwicklung

Testumgebung für Engine und Client (ohne GPU, gegen eine Fake-Engine):

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest -q
```

Die Tests des Live-Transkripts und der selbst aktualisierten Liste lassen `static/voxa.js` mit Node.js laufen; ist `node` nicht installiert, werden sie übersprungen (`pytest -rs` zeigt das).

Den Aufnahme-Helfer einzeln bauen:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File client\capture\build.ps1
```

| Ordner | Inhalt |
|---|---|
| `client/voxa_client/` | Client: Hotkey, Diktat, Besprechung, Tray, Einstellungen |
| `client/capture/` | Aufnahme-Helfer `VoxaCapture.exe` (C#) |
| `engine/voxa_engine/` | Engine: API, Besprechungs-Pipeline, Hochladen, Web-UI |
| `docs/adr/` | Architekturentscheidungen |
| `docs/spikes/` | Spike 0001 zur Besprechungs-Aufnahme mit Messwerten ([Bericht](docs/spikes/0001-besprechungs-aufnahme.md)); die Prototypen liegen in Commit `2189dbc` unter `spikes/` |
