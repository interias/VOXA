# Client und Engine getrennt, Grenze ist die OpenAI-Transcription-API

VOXA besteht aus einem schlanken Windows-Client und einer Engine. Der Client übernimmt Hotkey, Aufnahme, Einfügen, Tray und lokale Einstellungen. Die Engine läuft als Docker Compose mit Spracherkennung, API und Web-UI. Die Spracherkennung übernimmt [speaches](https://github.com/speaches-ai/speaches) mit faster-whisper `large-v3-turbo`, nicht ein eigener Server. Die VOXA-Engine spricht nur `/v1/audio/transcriptions`.

Hotkey, Einfügen an der Cursorposition und Systemaudio können nicht im Container laufen. Die Engine soll zuerst auf `localhost` laufen und später ohne Umbau auf einen Server im Firmennetz umziehen, wo ein Modell im Server-RAM viele Clients bedient. Über die OpenAI-API lässt sich die Spracherkennung tauschen (z. B. gegen Parakeet), und Fremd-Clients können angeschlossen werden.

## Considered Options

- **Alles lokal pro Rechner:** Jeder Rechner bräuchte eine GPU und hielte eine eigene Modellkopie. Das wurde verworfen, weil der Client schlank und verteilbar sein soll.
- **Eigener Transkriptions-Server (Stand bis 2026-10):** Er hätte doppelte Pflege bedeutet, wo es fertige OpenAI-kompatible Server gibt.
- **Handy oder Meetily übernehmen:** Beide arbeiten nur lokal, ohne Server-Modus. Bei Meetily ist die Sprechertrennung kostenpflichtig.

## Consequences

Die Latenz eines Diktats enthält jetzt einen HTTP-Aufruf. STEFAN hat für faster-whisper turbo auf der GPU 176 ms gemessen, und zwar nativ unter Windows. Ob das im Container unter WSL2 auch so schnell ist, ist nicht verifiziert.

Nachtrag 2026-10-06 (#20): Für die Diagnose fragt die Engine zusätzlich `GET /v1/models` ab, ob das Modell vorhanden ist. Das Modell lädt nicht die Engine, sondern der einmalige Compose-Dienst `model-init` über `POST /v1/models/{id}` von speaches. Transkribiert wird weiterhin nur über `/v1/audio/transcriptions`.
