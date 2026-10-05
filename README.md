# VOXA

VOXA macht gesprochene Sprache lokal zu Text, ohne Cloud-Dienst:

- **Diktat**: Du hältst den Diktat-Hotkey, sprichst, und der Text landet an der Cursorposition der aktiven Anwendung. Diktate werden nicht gespeichert.
- **Besprechung**: VOXA nimmt eine Besprechung in zwei Spuren auf, der **Eigenen Spur** (Besprechungs-Mikrofon) und der **Gegenüber-Spur** (Besprechungs-App oder Wiedergabegerät), und erzeugt daraus ein **Transkript** mit Zeitstempeln und Zuordnung zur Spur. Eine vorhandene Aufnahme lässt sich hochladen; sie wird zu einer Besprechung mit einer **Gemischten Spur**.

Die Begriffe sind in [CONTEXT.md](CONTEXT.md) festgelegt.

## Architektur

VOXA besteht aus zwei Teilen, die über HTTP sprechen ([ADR 0001](docs/adr/0001-client-und-engine-ueber-openai-transcription-api.md)):

- **Client** (`client/`, Windows, Python): Diktat-Hotkey per Low-Level-Hook ([ADR 0003](docs/adr/0003-diktat-hotkey-per-low-level-hook.md)), Aufnahme, Einfügen, Tray-Symbol und Einstellungen. Die Besprechung nimmt der Aufnahme-Helfer `VoxaCapture.exe` auf, ein kleines C#-Programm auf dem .NET Framework 4.8 ([ADR 0004](docs/adr/0004-besprechung-in-zwei-spuren-per-nativem-aufnahme-helfer.md), [client/capture/README.md](client/capture/README.md)).
- **Engine** (`engine/`, Docker Compose): VOXA-Engine mit API und Web-UI sowie [speaches](https://github.com/speaches-ai/speaches) für die Spracherkennung (faster-whisper `large-v3-turbo`). Sie läuft unter der Docker Engine in WSL2 mit GPU ([ADR 0002](docs/adr/0002-docker-engine-in-wsl2.md)).

Das Audio einer Besprechung wird gelöscht, sobald ihr Transkript fertig ist.

## Engine einrichten

Die vollständige Anleitung (WSL2, Docker Engine, NVIDIA Container Toolkit) steht in [docs/setup-wsl2.md](docs/setup-wsl2.md). Danach im Repository in WSL:

```bash
docker compose -f compose.yml -f compose.gpu.yml up -d
```

Ohne GPU genügt `docker compose up -d` (deutlich langsamer). Die Engine ist nur von diesem Rechner aus erreichbar, die Web-UI unter <http://127.0.0.1:8080>. Die Einstellungen der Engine (`VOXA_STT_MODEL`, `VOXA_VOCABULARY`, `VOXA_ENGINE_PORT`) stehen in [.env.example](.env.example).

## Client installieren

Voraussetzungen: Windows 10/11, Python 3.12 oder neuer, .NET Framework 4.8 (in Windows enthalten). Die Gegenüber-Spur aus einer Besprechungs-App braucht Windows 10 2004 oder neuer.

Im Repository-Root in PowerShell:

```powershell
.\scripts\install-voxa.ps1 -DryRun     # nur prüfen, nichts ändern
.\scripts\install-voxa.ps1             # .venv, client\requirements.txt, VoxaCapture.exe bauen
.\scripts\install-voxa.ps1 -Autostart  # zusätzlich Verknüpfung im Autostart-Ordner
```

Weitere Schalter: `-ForceRecreateVenv` legt `.venv` neu an, `-VerbosePip` zeigt die volle pip-Ausgabe. `.\scripts\validate-install-voxa.ps1` prüft den Installer per Parser und Dry-Run.

Client starten (Arbeitsverzeichnis `client\`; den Helfer erwartet der Client unter `client\capture\bin\VoxaCapture.exe`):

```powershell
cd client
..\.venv\Scripts\pythonw.exe -m voxa_client
```

## Bedienung

### Diktat

- **Halten** des Diktat-Hotkeys (Standard `Ctrl+D`, mindestens 300 ms) startet ein Diktat. Beim Loslassen wird der Text an der Cursorposition eingefügt.
- **Kurzes Antippen** reicht die Tastenkombination unverändert an die Anwendung weiter.
- **Dauerdiktat**: Hältst du länger als 60 s, läuft das Diktat nach dem Loslassen weiter, bis du den Hotkey erneut antippst.
- **Ausnahmen**: In Anwendungen auf der Ausnahmeliste (Prozessname oder Teil des Fenstertitels) greift der Hotkey gar nicht.

### Besprechung

Im Tray-Menü **Besprechung starten…** wählen. Im Dialog wählst du das Besprechungs-Mikrofon (Standard: wie Diktat-Mikrofon) und die Quelle der Gegenüber-Spur (Besprechungs-App oder Wiedergabegerät) und bestätigst, dass alle Teilnehmenden über die Aufnahme informiert sind. Erst nach dieser Einwilligungsbestätigung beginnt die Aufnahme. **Besprechung beenden** im Tray-Menü stoppt sie; der Client überträgt die restlichen Abschnitte, die Engine erstellt das Transkript.

Ist die Engine während der Besprechung nicht erreichbar, läuft die Aufnahme weiter; die Abschnitte werden später übertragen, auch nach einem Neustart des Clients.

### Web-UI

**Web-UI öffnen** im Tray-Menü führt zu <http://127.0.0.1:8080>: Besprechungen mit Transkript und Export, **Hochladen** einer vorhandenen Aufnahme, Fachbegriffe und Diagnose.

## Einstellungen und Daten

| Was | Wo |
|---|---|
| Einstellungen des Clients (Diktat-Hotkey, Ausnahmen, Diktat-Mikrofon, Engine-URL) | `%APPDATA%\VOXA\client.json`, bearbeitbar über **Einstellungen** im Tray-Menü |
| Arbeitsverzeichnis laufender Besprechungen (Abschnitte bis zur Bestätigung durch die Engine) | `%LOCALAPPDATA%\VOXA\besprechungen\<id>` |
| Datenbank und Audio der Engine | Docker-Volume `voxa-data` |

## Entwicklung

Testumgebung für Engine und Client (ohne GPU, gegen eine Fake-Engine):

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest -q
```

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
| `docs/spikes/`, `spikes/` | Spike 0001 zur Besprechungs-Aufnahme mit Messwerten ([Bericht](docs/spikes/0001-besprechungs-aufnahme.md)) |
