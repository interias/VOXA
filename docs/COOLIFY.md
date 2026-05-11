# VOXA auf Coolify

VOXA laeuft als Container mit FastAPI/Uvicorn. Fuer reine Server-Nutzung (Medien-Upload-Transkription ohne Windows-Hotkey) werden Standard-Umgebungsvariablen im [Dockerfile](../Dockerfile) gesetzt.

## Volume

Persistent speichern:

- SQLite: `voxa.sqlite3` unter `DICTATE_WORKDIR`
- Temporaere Uploads und Job-Artefakte: ebenfalls unter `DICTATE_WORKDIR`

In Coolify einen Volume-Mount auf den gewaehlten Arbeitsordner legen, z. B. Host-Pfad oder Named Volume nach `/data`, dann:

```text
DICTATE_WORKDIR=/data
```

Optional Modelldownloads cachen (weniger wiederholter Download):

```text
HF_HOME=/data/huggingface
XDG_CACHE_HOME=/data/cache
```

## Pflicht- oder empfohlene Variablen

| Variable | Bedeutung |
|----------|-----------|
| `VOXA_SERVER_MODE` | `1`: ohne lokales Mikrofon; Standard-Geraet `server` |
| `VOXA_ENABLE_HOTKEY` | `0` im Container |
| `DICTATE_TRANSCRIPTION_BACKEND` | `faster_whisper` (empfohlen im Linux-Image) |
| `DICTATE_FASTER_WHISPER_DEVICE` | `cpu` oder `cuda` wenn GPU verfuegbar |
| `DICTATE_WORKDIR` | Persistenter Pfad (siehe Volume) |

## Ollama-Nachbearbeitung

Setze mindestens:

```text
VOXA_REFINE_ENABLED=1
VOXA_OLLAMA_MODEL=<modellname-auf-dem-server>
VOXA_OLLAMA_BASE_URL=https://ollama.breuckmann.app
```

Optional: `VOXA_OLLAMA_API_KEY`, `VOXA_OLLAMA_TIMEOUT_SECONDS`, `VOXA_OLLAMA_NUM_PREDICT`, `VOXA_REFINE_SYSTEM_PROMPT`.

Der Dienst nutzt die native Ollama-API `POST /api/chat` (ohne Streaming).

## Healthcheck

Coolify kann `GET /api/health` pruefen (Port wie `8000` oder der konfigurierte `VOXA_PORT`).

## Netzwerk

Der Container braucht ausgehend HTTPS zu `VOXA_OLLAMA_BASE_URL`, wenn Refine aktiv ist.
