# VOXA

VOXA ist eine lokale Windows-Diktier-App fuer die User-Session.

Der aktuelle Stand kombiniert:

- `ffmpeg` fuer die Audioaufnahme
- `faster-whisper`/CTranslate2 fuer die lokale Offline-Transkription
- einen lokalen Agenten mit globalem Hotkey
- eine lokale FastAPI-API
- ein lokales Dashboard fuer Status, Sessions, Metriken, Diagnostik und MP4-Transkriptionen
- Live-Updates im Dashboard per Server-Sent Events fuer Jobfortschritt
- SQLite fuer Persistenz von Sessions, Events und Konfigurationswerten

VOXA fuehrt keine Cloud-Aufrufe ein. Aufnahme, Transkription, Zwischenablage, Einfuegen, API und Dashboard laufen lokal.

## Architektur-Dokumente

- [AI Harness](docs/AI_HARNESS.md)
- [Specification](docs/SPECIFICATION.md)
- [Implementation Plan](docs/IMPLEMENTATION.md)
- [TODO Backlog](docs/TODO.md)

## Projektstruktur

- [app/main.py](app/main.py): App-Entry-Point und Uvicorn-Start
- [app/api/app.py](app/api/app.py): FastAPI-App, Service-Wiring und API-Endpunkte
- [app/core/config.py](app/core/config.py): Typed Runtime-Konfiguration
- [app/core/audio.py](app/core/audio.py): Aufnahme und `ffmpeg`-Steuerung
- [app/core/media.py](app/core/media.py): Medienlaenge, Audio-Chunks und MP4-Extraktion
- [app/core/transcription.py](app/core/transcription.py): Whisper-Aufruf und Textaufbereitung
- [app/core/injection.py](app/core/injection.py): Clipboard, Paste und Sound-Rueckmeldungen
- [app/services/agent_service.py](app/services/agent_service.py): Runtime-State, Recording-Flow und Persistenzverdrahtung
- [app/services/transcription_job_service.py](app/services/transcription_job_service.py): Hintergrund-Jobs fuer MP4-Transkriptionen mit Fortschritt
- [app/services/hotkey_service.py](app/services/hotkey_service.py): globaler Windows-Hotkey `Ctrl + Shift + Space`
- [app/services/metrics_service.py](app/services/metrics_service.py): Metrik-Aggregation fuer das Dashboard
- [app/diagnostics/health.py](app/diagnostics/health.py): lokale Diagnostik-Checks
- [app/db/database.py](app/db/database.py): SQLite-Bootstrap
- [app/db/models.py](app/db/models.py): Typed Persistenzmodelle
- [app/db/repository.py](app/db/repository.py): Repository-Schicht fuer Sessions, Events und Config
- [app/ui/dashboard.py](app/ui/dashboard.py): Dashboard-Seiten
- [app/ui/static/dashboard.css](app/ui/static/dashboard.css): lokales Dashboard-Styling
- [dictate.py](dictate.py): CLI- und Diagnosepfad fuer die lokale Dictation-Logik
- [start_dictation_hotkey.cmd](start_dictation_hotkey.cmd): Windows-Starter fuer den Hotkey-Pfad
- [scripts/install-voxa.ps1](scripts/install-voxa.ps1): PowerShell-Setup fuer neues Team-Checkout (venv, pip, `.env`, ffmpeg-Check)
- [scripts/validate-install-voxa.ps1](scripts/validate-install-voxa.ps1): lokale Syntax- und Dry-Run-Pruefung fuer das Setup
- [tests](tests): Testabdeckung fuer Core, Services, API, Dashboard und Persistenz

## Voraussetzungen

- Windows
- Python 3.11 oder neuer
- `ffmpeg.exe`
- `PyAudioWPatch` fuer optionale Meeting-Aufnahmen mit Windows-Systemaudio
- `faster-whisper` mit CTranslate2
- optional CUDA Runtime/cuBLAS/cuDNN fuer GPU-Betrieb

`whisper.cpp`/GGML bleibt als Legacy-Fallback verfuegbar, wird aber fuer die Standardkonfiguration nicht benoetigt.

## Lokale Einrichtung (Team-Checkout)

Fuer neue Klone kann die lokale Basisinstallation per PowerShell-Skript erfolgen:

- [scripts/install-voxa.ps1](scripts/install-voxa.ps1)

Das Skript installiert **kein** Python auf dem Rechner; es setzt voraus, dass **Python 3.11+** bereits verfuegbar ist (`python` oder Windows-Launcher `py`).

Aus dem Repository-Root in PowerShell:

```powershell
# Installer lokal validieren: Syntax pruefen und Dry-Run ausfuehren
.\scripts\validate-install-voxa.ps1

# Ablauf pruefen, ohne etwas zu aendern
.\scripts\install-voxa.ps1 -DryRun

# Normale Einrichtung: .venv anlegen (falls fehlend), pip-Upgrade, requirements.txt,
# .env aus .env.example (nur wenn .env fehlt), ffmpeg installieren/pruefen,
# DICTATE_FFMPEG in .env setzen und pruefen
.\scripts\install-voxa.ps1
```

Das Skript legt `.venv` im Projektordner an und installiert Abhaengigkeiten aus `requirements.txt`. Standardmaessig laeuft pip **leise** (`-q`); bei Bedarf volle pip-Ausgabe mit `-VerbosePip`. Eine bestehende `.env` wird **nicht** ueberschrieben; fehlt sie, wird sie aus `.env.example` kopiert. `DICTATE_FFMPEG` bleibt in `.env.example` bewusst leer; das Installationsskript setzt in der echten `.env` den erkannten oder per `winget` installierten `ffmpeg.exe`-Pfad, falls der Wert fehlt, leer oder ungueltig ist.

Weitere Parameter:

- **`-DryRun`**: Nur Pruefungen und geplante Schritte, keine venv-/pip-/Datei-Aenderungen (ffmpeg- und Python-Checks laufen trotzdem).
- **`-ForceRecreateVenv`**: Vorhandene `.venv` loeschen und neu anlegen (destruktiv; wird bei `-DryRun` ignoriert).
- **`-InstallFfmpeg`**: Kompatibilitaetsparameter; nicht mehr noetig, weil fehlendes `ffmpeg` bei der normalen Installation automatisch per `winget` installiert wird.

Vor dem Teilen oder Ausfuehren auf anderen Rechnern sollte `.\scripts\validate-install-voxa.ps1` laufen. Die Routine bricht bei PowerShell-Parserfehlern ab, nutzt optional `PSScriptAnalyzer` falls lokal installiert, und startet danach das Installationsskript mit `-DryRun` in einem frischen PowerShell-Prozess. Dieser Dry-Run zeigt auch, ob `ffmpeg` gefunden wurde oder per `winget` installiert wuerde und ob `DICTATE_FFMPEG` in `.env` gesetzt oder ersetzt wuerde.

Nach erfolgreichem Lauf empfiehlt sich die Nutzung der virtuellen Umgebung:

```powershell
.\.venv\Scripts\Activate.ps1
python -m app.main
```

Oder ohne Aktivierung:

```powershell
.\.venv\Scripts\python.exe -m app.main
```

## Konfiguration

Als Vorlage dient:

- [`.env.example`](.env.example)

Lege daraus eine lokale `.env` an und passe die Werte an.

Relevante Schluessel:

- `DICTATE_AUDIO_DEVICE`
- `DICTATE_AUDIO_CAPTURE_MODE` (`microphone` oder `meeting`)
- `DICTATE_SYSTEM_AUDIO_DEVICE` (`default` oder Name eines WASAPI-Loopback-Ausgangs)
- `DICTATE_MICROPHONE_GAIN`
- `DICTATE_SYSTEM_AUDIO_GAIN`
- `DICTATE_FFMPEG`
- `DICTATE_LANGUAGE`
- `DICTATE_TRANSCRIPTION_BACKEND` (`faster_whisper`, Legacy-Fallback `whisper_cpp_cli`)
- `DICTATE_TRANSCRIPTION_PROFILE` (`balanced`, `fast`, `quality`)
- `DICTATE_WHISPER_THREADS`
- `DICTATE_WHISPER_PROMPT`
- `DICTATE_MEDIA_VAD_ENABLED`
- `DICTATE_MEDIA_CHUNK_SECONDS`
- `DICTATE_MEDIA_CHUNK_OVERLAP_SECONDS`
- `DICTATE_FASTER_WHISPER_MODEL`
- `DICTATE_FASTER_WHISPER_DEVICE` (`auto`, `cuda`, `cpu`)
- `DICTATE_FASTER_WHISPER_COMPUTE_TYPE` (`auto`, `int8`, `int8_float16`, ...)
- `DICTATE_MEDIA_BATCH_SIZE`
- `DICTATE_PRELOAD_TRANSCRIPTION_MODEL`
- `DICTATE_TRANSCRIPTION_RUNTIME_MODE` (`cli`, `warm_process`, `server`)
- `DICTATE_WORKDIR`
- `VOXA_HOST`
- `VOXA_PORT`
- `VOXA_ENABLE_HOTKEY`

Legacy-Schluessel nur fuer `DICTATE_TRANSCRIPTION_BACKEND=whisper_cpp_cli`:

- `DICTATE_WHISPER_EXE`
- `DICTATE_MODEL_FILE`
- `DICTATE_WHISPER_VAD_MODEL_FILE`

Prioritaet:

1. echte Prozess-Umgebungsvariablen
2. `.env` im Projektordner
3. eingebaute Defaults

## Starten

Der normale Startweg fuer App, API, Dashboard und Hotkey ist:

```powershell
python -m app.main
```

Danach ist das Dashboard lokal erreichbar unter:

```text
http://127.0.0.1:8000/
```

Wenn du den Port geaendert hast, gilt entsprechend `VOXA_PORT`.

In VS Code gibt es zusaetzlich den Task:

- [`.vscode/tasks.json`](.vscode/tasks.json): `VOXA: Start Service`

## Bedienung

Der globale Hotkey ist:

- `Ctrl + Shift + Space`: Aufnahme starten
- `Ctrl + Shift + Space`: Aufnahme stoppen, transkribieren und einfuegen

Wichtig:

- Der Hotkey wird beim App-Start aktiviert, wenn `VOXA_ENABLE_HOTKEY=1`.
- Der Hotkey ist global und nicht auf VS Code beschraenkt.
- Wenn ein anderes Tool denselben Hotkey belegt, kann die Registrierung fehlschlagen.
- VOXA gibt dezente Sound-Rueckmeldungen fuer Start, Stop, laufende Transkription, Erfolg und Fehler.

### Meeting-Audio aufnehmen

Im Modus `meeting` mischt VOXA das konfigurierte Mikrofon mit dem Ton des
aktuellen Windows-Standardausgangs. Es ist weder ein aktiviertes "Stereo Mix"-Gerät
noch ein virtuelles Audiokabel erforderlich.

```dotenv
DICTATE_AUDIO_DEVICE=Headset Microphone (Jabra Link 390)
DICTATE_AUDIO_CAPTURE_MODE=meeting
DICTATE_SYSTEM_AUDIO_DEVICE=default
DICTATE_MICROPHONE_GAIN=1.0
DICTATE_SYSTEM_AUDIO_GAIN=0.7
```

`default` folgt dem beim Start jeder Aufnahme aktiven Windows-Wiedergabegerät. Die
Ausgabe ist eine gemischte Mono-WAV fuer die Transkription; Mikrofon und Gegenstelle
werden nicht als getrennte Spuren gespeichert.

Lange Aufnahmen werden blockweise direkt in die WAV-Datei geschrieben; die
Arbeitsspeichernutzung waechst daher nicht mit der Meetingdauer. Bei 44,1 bis 48 kHz
Mono/16 Bit benoetigt eine 30-Minuten-Aufnahme ungefaehr 160 bis 175 MB Speicherplatz.
Der WAV-Header wird waehrend der Aufnahme laufend aktualisiert, damit die bereits
geschriebenen Audiodaten auch nach einem unerwarteten Abbruch wiederherstellbar sind.

## Daten Und Persistenz

VOXA schreibt Laufzeitdaten in eine lokale SQLite-Datenbank:

- `voxa.sqlite3` im `DICTATE_WORKDIR`

Aktuell werden drei Datenbereiche genutzt:

- `sessions`: Diktat-Sessions mit Zeiten, Status, Sprache, Modell, Textmenge und Fehlerstatus
- `events`: Laufzeitereignisse wie Recording-Start, Recording-Stop, Transkriptionsabschluss und Fehler
- `config`: persistierte Konfigurations-Overrides fuer die App
- `transcription_jobs`: MP4-/Video-Importe mit Status, Fortschritt, Zeitstempeln und Zwischentext

Persistierte Session-Daten umfassen unter anderem:

- `started_at`
- `stopped_at`
- `transcribed_at`
- `status`
- `recording_duration_ms`
- `transcription_duration_ms`
- `end_to_end_duration_ms`
- `input_device`
- `language`
- `model_name`
- `injection_mode`
- `text`
- `char_count`
- `word_count`
- `error_message`

Diese Daten werden im Dashboard und in der API fuer folgende Ansichten genutzt:

- Overview
- Transkription
- Sessions
- Metrics
- Diagnostics
- Settings

Bereits vorhandene Altlaeufe aus frueheren Skript-Staenden werden nicht nachtraeglich importiert. Sichtbar sind nur Sessions und Events, die ueber den aktuellen App-Stand erzeugt wurden.

## API

Aktuell verfuegbare lokale Endpunkte:

- `GET /api/health`
- `GET /api/status`
- `GET /api/config`
- `PUT /api/config`
- `GET /api/sessions`
- `GET /api/sessions/{id}`
- `GET /api/metrics/summary`
- `POST /api/recording/start`
- `POST /api/recording/stop`
- `POST /api/recording/cancel`
- `GET /api/transcriptions`
- `GET /api/transcriptions/{id}`
- `POST /api/transcriptions`
- `POST /api/transcriptions/{id}/cancel`
- `GET /api/transcriptions/events`

## MP4-Transkription

VOXA kann im Dashboard auch Video- und Containerdateien transkribieren.

Der Ablauf ist:

1. Datei im Tab `Transkription` hochladen
2. optional eine Audio-Spur waehlen
3. Job im Hintergrund starten
4. Audio per `ffmpeg` in Chunks extrahieren
5. Chunks nacheinander mit Kontext-Prompt und optionalem VAD transkribieren
6. Fortschritt, Zwischenresultate und Abschluss im UI anzeigen

Wichtige Details:

- Das Feature ist fuer lange Dateien ausgelegt, auch mehrere Stunden.
- Standardmaessig werden Medien in kuerzere Chunks verarbeitet, damit Zwischenresultate schneller sichtbar sind.
- Standardmaessig nutzt VOXA fuer Medienjobs ein warm gecachtes CTranslate2-Modell und die batched Pipeline von `faster-whisper`.
- `DICTATE_FASTER_WHISPER_MODEL` ist bewusst getrennt vom Legacy-`DICTATE_MODEL_FILE`, weil CTranslate2-Modelle keine `ggml-*.bin`-Dateien sind.
- Wenn der Legacy-Backend `whisper_cpp_cli` aktiv ist und `DICTATE_WHISPER_VAD_MODEL_FILE` auf ein vorhandenes Silero-VAD-Modell zeigt, nutzt `whisper.cpp` VAD fuer Medienjobs.
- Der Fortschritt basiert auf der bereits verarbeiteten Mediendauer.
- Der finale Text wird als Job-Datensatz und als `transcript.txt` im Job-Ordner gespeichert.
- Der Dashboard-Stream nutzt Server-Sent Events, damit der Fortschritt ohne manuelles Neuladen aktualisiert wird.
- Die Audiospur ist standardmaessig `0` und kann im UI ueberschrieben werden.

## Dashboard

Das lokale Dashboard ist servergerendert und Teil derselben App.

Aktuelle Bereiche:

- Overview mit Status und Zusammenfassung
- Transkription mit Upload, Fortschrittsbalken, Jobliste und Audio-Spur-Auswahl
- Sessions mit gespeicherten Diktatlaeufen
- Metrics mit aggregierten Kennzahlen
- Diagnostics mit lokalen Gesundheitschecks
- Settings fuer sichtbare Konfigurationswerte

Der Transkriptionsbereich bietet Datei-Upload, Audio-Spur-Auswahl, Fortschrittsbalken, Jobliste und Abbruchoption.

## Diagnose Und CLI

Fuer Diagnose und Einzeltests bleibt `dictate.py` nutzbar:

```powershell
python .\dictate.py list-devices
python .\dictate.py list-system-devices
python .\dictate.py hotkey
python .\dictate.py reset
python .\dictate.py transcribe --skip-clipboard
python .\scripts\benchmark_transcription.py --audio .\recording.wav --repeat 3
```

Das Benchmark-Script kann optional ein JSON-Manifest mit mehreren Faellen lesen und schreibt p50/p95-Latenzen, Real-Time-Factor, Backend, Modell, Device, Compute-Type, Batch-Size und Key-Term-Hits aus.

Der produktive Pfad fuer die App ist trotzdem `python -m app.main`.

## Tests

Die Python-Tests laufen mit:

```powershell
python -m pytest tests
```

Zusatzpruefung:

```powershell
python -m compileall app tests dictate.py scripts
```

Abgedeckt sind unter anderem:

- Config- und Audio-Core
- Transkriptions- und Injection-Logik
- Agent-Runtime und Hotkey-Service
- SQLite-Repositories
- API-Endpunkte
- Dashboard-Smoke-Tests
- Metriken und Diagnostik

## Status

Der aktuelle Stand ist eine lokale Windows-App mit gemeinsam verdrahteter Runtime fuer:

- globalen Hotkey in der User-Session
- lokale Audioaufnahme
- Offline-Transkription ueber `faster-whisper`/CTranslate2
- lokales Einfuegen ueber Clipboard und Paste
- lokale API
- lokales Dashboard
- Persistenz fuer Sessions, Events und Config

Noch offen sind vor allem:

- Packaging und Autostart
