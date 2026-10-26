# Aufnahme-Helfer (VoxaCapture)

Kleines C#-Konsolenprogramm, das eine **Besprechung** als zwei getrennte **Spuren** aufnimmt: die **Eigene Spur** vom **Besprechungs-Mikrofon** und die **Gegenüber-Spur** aus einer **Besprechungs-App** oder einem **Wiedergabegerät** (ADR 0004). Grundlage ist der gemessene Prototyp aus Spike 0001 (`spikes/audio-capture/c-dotnet-wasapi`, Commit `2189dbc`). Der Python-Client startet den Helfer als Unterprozess, steuert ihn über stdin und liest JSON-Zeilen von stdout.

Läuft auf dem .NET Framework 4.8, das in Windows 10/11 enthalten ist. Die Gegenüber-Spur aus einer Besprechungs-App braucht Windows 10 2004 (Build 19041) oder neuer.

## Build

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File client\capture\build.ps1
```

Das Skript nimmt `csc.exe` aus `%WINDIR%\Microsoft.NET\Framework64\v4.0.30319` (kein .NET SDK, kein NuGet), übersetzt alle `*.cs` neben dem Skript mit Warnungen als Fehler und schreibt `client/capture/bin/VoxaCapture.exe`. Bei einem Fehler endet es mit Exit-Code ≠ 0. `bin/` ist gitignored.

Dateien: `Program.cs` (Befehle, Argumente, JSON), `Track.cs` (Erfassung je Spur, Gerätewechsel), `TrackWriter.cs` (Zeitachse, Abschnitte, WAV), `Interop.cs` (WASAPI-COM-Schnittstellen).

## Aufruf

```text
VoxaCapture.exe record --out DIR --gegenueber app --pid PID [--mic ID|default] [--section-seconds N]
VoxaCapture.exe record --out DIR --gegenueber device [--device ID|default] [--mic ID|default] [--section-seconds N]
VoxaCapture.exe devices
VoxaCapture.exe repair DATEI [DATEI ...]
```

| Argument | Bedeutung |
|---|---|
| `--out DIR` | Pflicht. Verzeichnis der Abschnitte; wird angelegt. Ein eigenes Verzeichnis je Besprechung. |
| `--gegenueber app\|device` | Pflicht. Quelle der Gegenüber-Spur. |
| `--pid PID` | Pflicht bei `app`, sonst verboten. Prozess der Besprechungs-App; aufgenommen wird der ganze Prozessbaum (für das neue Teams die PID von `ms-teams.exe`). |
| `--device ID\|default` | Nur bei `device`, Standard `default`. Wiedergabegerät per Geräte-ID aus `devices`; `default` folgt dem Windows-Standard. |
| `--mic ID\|default` | Standard `default`. Besprechungs-Mikrofon per Geräte-ID; `default` folgt dem Windows-Standard. |
| `--section-seconds N` | Standard `60`. Ziellänge eines Abschnitts in Sekunden (`0` oder Zahl ≥ 1, auch Dezimalzahl); geschnitten wird in einer Sprechpause zwischen `N-10` und `N+10` s (siehe unten). `0` schreibt einen einzigen Abschnitt für die ganze Aufnahme. |

Die Reihenfolge der Optionen ist beliebig. Geräte-IDs sind die WASAPI-Endpoint-IDs (`IMMDevice::GetId`), z. B. `{0.0.1.00000000}.{4674ede1-8c14-4138-adfa-923747ffbc62}`.

**stdin:** Eine Zeile `stop` oder das Ende von stdin (EOF) beendet die Aufnahme sauber: offene Abschnitte werden abgeschlossen, das letzte Ereignis ist `beendet`. Leere Zeilen werden ignoriert, andere Zeilen melden ein nicht fatales `fehler`-Ereignis (`code: "befehl"`).

**stdout:** ausschließlich JSON-Objekte, eines pro Zeile, UTF-8 ohne BOM, sofort geflusht. **stderr:** Diagnose in Textform, nicht maschinenlesbar.

## Spuren und Abschnitte

- Jede Spur wird im nativen Mix-Format ihres Geräts geöffnet und als **Mono, 16 Bit PCM, in der Abtastrate des Geräts** geschrieben. Es wird nicht resampelt. Die Besprechungs-App wird immer mit 48 kHz geöffnet (Windows konvertiert).
- Beide Spuren teilen eine Zeitachse ab `t0` (QueryPerformanceCounter). Pausen des Gegenübers werden über diese Uhr mit Stille gefüllt; das Mikrofon läuft lückenlos weiter. Die Länge jeder Spur entspricht der Wanduhr von `t0` bis zum Stopp.
- **Pausenschnitt:** Jede Spur wird für sich in einer Sprechpause geschnitten, zwischen `N-M` und `N+M` Sekunden nach dem Beginn des Abschnitts, mit `M = 10` (bei `N < 20`: `M = N/2`, damit der früheste Schnitt positiv und nahe `N` bleibt; bei `N = 1` also zwischen 0,5 und 1,5 s). Geschnitten wird in der Mitte des 300-ms-Fensters mit dem niedrigsten RMS; die Fenstermitten liegen auf einem 10-ms-Raster, das bei `N+M` endet. Bei gleichem RMS gewinnt das späteste Fenster, Stille und Dauerton werden also bei `N+M` geschnitten (bei `N = 60`: 70 s). Alle Proben werden sofort geschrieben; ist der Abschnitt bei `N+M` plus einem halben Fenster angekommen, liest der Helfer die Proben hinter der Schnittstelle zurück und schreibt sie zuerst in die `.part`-Datei des nächsten Abschnitts; erst danach kürzt er die alte Datei und schließt sie ab. Scheitert dabei das Schreiben (Exit 4) oder wird der Prozess genau in diesem Moment beendet, geht nichts verloren: Die Proben hinter dem Schnitt stehen dann höchstens doppelt in beiden `.part`-Dateien (bis zu `2·M` plus 0,15 s Überlappung), nie in keiner.
- Die Abschnitte einer Spur sind lückenlos: `start_seconds` ist die Zahl der Proben aller früheren Abschnitte (seit dem letzten Ratenwechsel) durch die Abtastrate, sample-genau. Der Dateiindex ist eine laufende Nummer je Spur; maßgeblich für die Lage ist `start_seconds`. Dateinamen: `eigene-00000.wav`, `gegenueber-00000.wav`, … (fünfstellig, Spurnamen wie in der Engine). Die gerade offene Datei heißt `<name>.wav.part`; ist sie vollständig, wird sie in `<name>.wav` umbenannt und als `abschnitt` gemeldet. Nur gemeldete `.wav`-Dateien sind fertig.
- Der WAV-Header der offenen Datei wird jede Sekunde aktualisiert. Nach einem harten Abbruch bleibt eine `.part`-Datei, die `repair` vollständig lesbar macht.
- Liegen in `--out` schon Abschnitte oder `.part`-Dateien (abgestürzter Lauf), werden sie nicht angerührt: `.part`-Dateien stehen in `gestartet.leftover_parts`, und die Nummerierung beginnt hinter dem höchsten vorhandenen Index (`gestartet.first_index`). `start_seconds` bezieht sich immer auf `t0` des laufenden Aufrufs.

## Gerätewechsel

- Der Helfer registriert `IMMNotificationClient`. Folgt eine Spur dem Windows-Standard und ändert sich dieser (Rolle Console), wechselt die Spur auf das neue Gerät (`reason: "standard_geaendert"`).
- Verschwindet das benutzte Gerät (`OnDeviceStateChanged`/`OnDeviceRemoved` → `geraet_entfernt`, oder `AUDCLNT_E_DEVICE_INVALIDATED` beim Lesen → `geraet_ungueltig`), wechselt die Spur auf den Windows-Standard und folgt ihm danach. Kehrt ein fest gewähltes Gerät zurück, wird nicht zurückgewechselt.
- Die Lücke wird über die gemeinsame Uhr mit Stille gefüllt. Gibt es gerade keinen Windows-Standard, bleibt die Spur still (`fehler`, nicht fatal) und der Wechsel wird jede Sekunde erneut versucht.
- Hat das neue Gerät eine andere Abtastrate, wird der laufende Abschnitt an der Wechselstelle abgeschlossen und ein neuer mit der neuen Rate begonnen (`new_section: true`); er wird wieder per Pausenschnitt `N-M` bis `N+M` s nach seinem Beginn geschnitten.
- Fehlt ein per ID gewähltes Gerät schon beim Start, nimmt der Helfer den Windows-Standard und meldet direkt nach `gestartet` ein `geraet_gewechselt` mit `reason: "geraet_fehlt"`.
- Die Gegenüber-Spur aus einer Besprechungs-App hängt am Prozess, nicht an einem Gerät. Sie folgt einem Wechsel des Ausgabegeräts laut Spike von selbst (nicht verifiziert) und meldet keine Gerätewechsel. Bricht sie mit einem Fehler ab, bleibt sie bis zum Stopp still (`fehler`, `code: "spur"`).

## Schreibfehler während der Aufnahme

Scheitert das Schreiben einer Spur (Platte voll, Ausgabeverzeichnis weg, Umbenennen von `.part` abgelehnt), ist das kein Gerätefehler: Der Helfer meldet **einmal** je Spur ein fatales `fehler` mit `code: "ausgabe"` und `track` und beendet die ganze Aufnahme geordnet. Beide Spuren stoppen, die andere Spur schließt ihren offenen Abschnitt noch ab (sofern ihr Schreiben klappt), die betroffene `.part`-Datei bleibt liegen (`repair`). Letztes Ereignis ist `beendet` mit `exit_code: 4`, der Prozess endet mit 4. Das gilt auch, wenn der Fehler erst beim Abschließen nach `stop` auftritt.

## JSON-Ereignisse

Feldnamen sind englisch, Ereignisnamen und Werte folgen dem Glossar. Zahlen ohne Einheit im Namen sind Sekunden.

**`gestartet`** – einmal, nachdem beide Spuren offen sind.

```json
{"event": "gestartet", "t0_qpc": 51234.567891, "out_dir": "C:\\Users\\me\\AppData\\Local\\VOXA\\b-42", "section_seconds": 60.0, "first_index": 0, "leftover_parts": [], "tracks": {"eigene": {"source": "device", "device_id": "{0.0.1.00000000}.{4674ede1-8c14-4138-adfa-923747ffbc62}", "name": "Mikrofon (HD Pro Webcam C920)", "follows_default": true, "sample_rate": 48000, "channels": 2}, "gegenueber": {"source": "app", "pid": 1234, "process_name": "ms-teams", "sample_rate": 48000, "channels": 2}}}
```

`t0_qpc`: Startzeit in Sekunden auf der QueryPerformanceCounter-Uhr (`time.perf_counter()` in Python). Bei `source: "device"` hat die Gegenüber-Spur dieselben Felder wie `eigene`. `channels` gehört zum Mix-Format des Geräts (2 = Stereo); die Dateien sind immer mono.

**`pegel`** – zehnmal pro Sekunde, RMS und Spitze des seit dem letzten `pegel` aufgenommenen Audios (0..1, aufgefüllte Stille zählt nicht).

```json
{"event": "pegel", "seconds": 12.3, "eigene": {"rms": 0.0213, "peak": 0.18}, "gegenueber": {"rms": 0.0, "peak": 0.0}}
```

**`abschnitt`** – je abgeschlossenem Abschnitt einer Spur. `file` ist der absolute Pfad der fertigen `.wav`. Für den Upload: `PUT /api/besprechungen/{id}/spuren/{track}/abschnitte/{index}` mit `file` und `start_seconds`.

```json
{"event": "abschnitt", "track": "eigene", "index": 0, "file": "C:\\...\\b-42\\eigene-00000.wav", "start_seconds": 0.0, "duration_seconds": 60.0, "sample_rate": 48000, "frames": 2880000}
```

**`geraet_gewechselt`** – eine Spur ist auf ein anderes Gerät gewechselt. `reason`: `standard_geaendert`, `geraet_entfernt`, `geraet_ungueltig` oder `geraet_fehlt` (beim Start). `at_seconds`: Beginn der Lücke auf der Zeitachse. `gap_seconds`: Zeit ohne Gerät bis zum Start des neuen Geräts (die geschriebene Stille kann länger sein, wenn das neue Gerät erst später Pakete liefert). `old_name` ist bei `geraet_fehlt` `null`.

```json
{"event": "geraet_gewechselt", "track": "eigene", "reason": "geraet_entfernt", "old_id": "{0.0.1.00000000}.{aaa...}", "old_name": "Headset-Mikrofon (Jabra)", "new_id": "{0.0.1.00000000}.{4674ede1-...}", "new_name": "Mikrofon (HD Pro Webcam C920)", "at_seconds": 734.52, "gap_seconds": 0.41, "sample_rate": 48000, "new_section": false}
```

**`fehler`** – `code`: `argumente`, `geraet`, `ausgabe`, `spur`, `befehl`, `wav` oder `intern`. `fatal: true` heißt, der Prozess endet gleich mit dem passenden Exit-Code. Optional `track` und `hresult` (z. B. `"0x88890004"`).

```json
{"event": "fehler", "code": "argumente", "message": "--gegenueber app needs --pid PID", "fatal": true}
```

**`beendet`** – letztes Ereignis nach `stop`/EOF. Je Spur: geschriebene Sekunden (= Summe der Abschnitte), davon mit Stille gefüllt, Zahl der Abschnitte und Gerätewechsel.

```json
{"event": "beendet", "wall_seconds": 3605.2, "exit_code": 0, "tracks": {"eigene": {"seconds": 3605.2, "padded_seconds": 0.21, "sections": 61, "device_switches": 0}, "gegenueber": {"seconds": 3605.2, "padded_seconds": 812.4, "sections": 61, "device_switches": 0}}}
```

Scheitert der Start (Argumente, Gerät, Verzeichnis), gibt es nur ein `fehler`-Ereignis und kein `gestartet`/`beendet`.

## `devices`

Gibt eine JSON-Zeile aus: aktive Eingabe- und Wiedergabegeräte mit Mix-Format, der Windows-Standard (Rolle Console) ist mit `is_default` markiert. `sample_rate`/`channels` sind `null`, wenn das Mix-Format nicht lesbar ist. `apps` listet Prozesse mit einer Audiositzung auf einem aktiven Wiedergabegerät (`active`: Sitzung spielt gerade). Achtung: Bei Apps mit Kindprozessen (Teams/WebView2) gehört die Sitzung oft dem Kindprozess; für `--pid` braucht es den Hauptprozess, den der Client selbst wählt.

```json
{"event": "geraete", "inputs": [{"id": "{0.0.1.00000000}.{4674ede1-8c14-4138-adfa-923747ffbc62}", "name": "Mikrofon (5- HD Pro Webcam C920)", "is_default": true, "sample_rate": 48000, "channels": 2}], "outputs": [{"id": "{0.0.0.00000000}.{315d263b-81a4-43fe-a0a9-64c7535bb96b}", "name": "PL3070WQ (NVIDIA High Definition Audio)", "is_default": true, "sample_rate": 48000, "channels": 2}, {"id": "{0.0.0.00000000}.{925dd3bf-9fbe-429b-83c5-cb918cc25ed7}", "name": "Lautsprecher (Realtek(R) Audio)", "is_default": false, "sample_rate": 48000, "channels": 2}], "apps": [{"pid": 4711, "name": "ms-teams", "active": true}]}
```

## `repair`

`VoxaCapture.exe repair DATEI [DATEI ...]` setzt RIFF- und data-Größe aus der Dateigröße (Spike-Designregel 4, wie `spikes/audio-capture/common/trackwriter.py:repair_wav` in Commit `2189dbc`, aber mit Chunk-Suche und Rundung auf ganze Frames). Geschrieben werden nur die beiden Größenfelder, die Audiodaten bleiben unverändert; ein zweiter Aufruf ändert nichts. Funktioniert auch mit `.part`-Dateien; der Name bleibt, umbenennen entscheidet der Client. Je Datei eine Zeile:

```json
{"event": "repariert", "file": "C:\\...\\b-42\\eigene-00003.wav.part", "old_data_bytes": 1824000, "data_bytes": 1920000, "seconds": 20.0, "changed": true}
```

## Exit-Codes

| Code | Bedeutung |
|---|---|
| 0 | Erfolg (Aufnahme sauber gestoppt, Geräteliste ausgegeben, alle Dateien repariert). Nicht fatale `fehler` während der Aufnahme ändern das nicht. |
| 1 | Interner Fehler, oder eine Spur hat sich beim Stopp nicht beendet (ihre `.part`-Datei bleibt, `repair` hilft). |
| 2 | Argumentfehler. |
| 3 | Gerät: Mikrofon, Wiedergabegerät oder Besprechungs-App nicht zu öffnen, Prozess `--pid` läuft nicht, Geräteliste nicht lesbar. |
| 4 | Datei/Verzeichnis: `--out` nicht nutzbar, Abschnitt nicht anlegbar, Schreibfehler während der Aufnahme oder beim Abschließen (dann mit `beendet`), `repair`-Datei nicht zu öffnen. |
| 5 | `repair`: keine reparierbare WAV-Datei. Bei mehreren Dateien gilt der höchste Code. |

## Tests

`client/capture/tests/test_capture_helper.py` baut per `build.ps1`, prüft `devices` (nur lesend), `repair` an synthetischen WAVs und Argumentfehler. Außerdem baut er mit `tests/SilentTracksDriver.cs` (per `csc /main:`, nur für den Test) eine Variante, die die echte Aufnahmeschleife (`Program.RunRecording`) mit zwei Spuren ohne Gerät fährt: Der Watchdog schreibt nur Stille. Damit sind lückenlose Abschnitte, Stopp und Schreibfehler (Exit 4) automatisch geprüft. `tests/SyntheticTrackDriver.cs` füttert einen `TrackWriter` ohne Gerät mit einem synthetischen Ton und prüft den Pausenschnitt: Schnitt in einer Pause bei 55 s, Dauerton bei 70 s, Abschnitte zusammen = Aufnahme; scheitert der Schnitt (neue `.part` nicht anlegbar, alte nicht umbenennbar), halten die liegen gebliebenen `.part`-Dateien alle Proben. Es wird kein Gerät aufgenommen und nichts abgespielt. Die Spurlogik (Lücken, Länge = Wanduhr, Gerätewechsel) ist nur mit echtem Audio prüfbar: Mess-Harness und Testprotokoll unten.

## Mess-Harness (manuell)

Das Harness aus Spike 0001 spielt ein Testsignal ab und misst Spurlänge, Platzierung und Ausrichtung. Es ist zusammen mit `harness_join.py` nicht mehr im Repository. Für eine Messung beides aus Commit `2189dbc` holen und der Anleitung im Abschnitt „Mess-Harness" der dortigen Fassung dieser Datei folgen:

```bash
git restore --source 2189dbc -- spikes/audio-capture client/capture/harness_join.py
```

Danach beides wieder entfernen (`git restore --staged --worktree spikes client/capture/harness_join.py`).

## Manuelles Testprotokoll

Angepasst aus Spike 0001. Nach jedem Test die Ereignisse (stdout in eine Datei umleiten) prüfen: `beendet.tracks.*.seconds` ≈ `wall_seconds`, `padded_seconds`, `geraet_gewechselt`, `fehler`; die Abschnitte anhören. Geräte-IDs aus `VoxaCapture.exe devices`. Stoppen mit `stop` + Enter.

1. **Teams-Testanruf, Headset**: Windows-Standard, 5 min Echo-Testanruf, `record --out T1 --gegenueber device`. Erwartet: Die Gegenüber-Spur enthält die Ansage, die Eigene Spur nur die eigene Stimme, beide gleich lang, Abschnitte 50–70 s lang und in Sprechpausen geschnitten (keine zerrissenen Sätze).
2. **Teams auf anderem Gerät als dem Windows-Standard**: In Teams einen anderen Lautsprecher wählen. Nacheinander `--gegenueber device`, `--gegenueber device --device <Teams-Gerät-ID>`, `--gegenueber app --pid <ms-teams.exe-PID>`. Erwartet: Variante 1 bleibt still, Varianten 2 und 3 nehmen das Gegenüber auf.
3. **Besprechungs-App isoliert**: Während eines Teams-Calls parallel Musik im Browser abspielen und einen Windows-Benachrichtigungston auslösen. Mit `--gegenueber app` darf nur Teams in der Gegenüber-Spur sein.
4. **Headset abziehen** während der Aufnahme (Mikrofon und Ausgabe, beide auf `default`). Erwartet: je Spur ein `geraet_gewechselt` (`geraet_entfernt` oder `geraet_ungueltig`) mit dem neuen Windows-Standard und kurzer `gap_seconds`; die Spuren laufen weiter und sind bis zum Stopp so lang wie die Wanduhr. Mit fest gewählter `--mic <ID>` dasselbe. Notieren: Lückendauer, ob die andere Spur ungestört weiterläuft.
5. **Windows-Standard der Ausgabe umschalten** (Taskleiste → Lautsprecher wechseln) mitten in der Aufnahme. Erwartet: mit `--gegenueber device` ein `geraet_gewechselt` (`standard_geaendert`) und Ton vom neuen Gerät; mit `--gegenueber app` kein Ereignis und die Spur läuft weiter (Spike: nicht verifiziert).
6. **Bluetooth-Headset**: Call starten, damit das Headset ins Hands-Free-Profil wechselt. Prüfen: `sample_rate` in `gestartet`/`geraet_gewechselt`, bei Ratenwechsel `new_section: true` und ein kürzerer Abschnitt mit neuer Rate; alle Abschnitte lesbar.
7. **Lange Aufnahme**: 60–90 min Call. Prüfen: konstanter Speicher im Task-Manager, Summe der Abschnitte = Wanduhr, eine Silbe am Ende liegt in beiden Spuren zeitgleich (Drift), Abschnittsgrenzen ohne Knacken/Lücke.
8. **Absturz**: Prozess per Task-Manager beenden, danach `VoxaCapture.exe repair <DIR>\*.part`. Die `.part`-Dateien müssen bis kurz vor dem Kill vollständig sein. Trifft der Kill genau einen Pausenschnitt, darf die neue `.part`-Datei den Schluss der alten noch einmal enthalten (Überlappung, kein Verlust). Ein Neustart im selben Verzeichnis meldet sie in `leftover_parts` und nummeriert weiter.
9. **Schreibfehler**: Aufnahme mit `--out` auf einem fast vollen USB-Stick starten (oder den Stick während der Aufnahme abziehen). Erwartet: genau ein fatales `fehler` mit `code: "ausgabe"` je betroffener Spur, danach `beendet` mit `exit_code: 4`, Prozess-Exit 4, keine Flut von Fehlerereignissen, kein Absturz ohne `beendet`. Die liegen gebliebene `.part`-Datei lässt sich (sofern noch erreichbar) mit `repair` lesbar machen.
10. **Anderer Firmen-PC ohne Adminrechte**: EXE kopieren, `devices` und eine kurze Aufnahme starten. Prüfen: SmartScreen, AV-Meldung, .NET Framework 4.8 vorhanden.
