# Spike 0001: Besprechungs-Aufnahme in zwei Spuren

Stand: 2026-10-05 · Prototypen: `spikes/audio-capture/` in Commit `2189dbc` · Rohaufnahmen gelöscht, Messwerte in `spikes/audio-capture/out/*/analysis.json` (lokal, gitignored)

## Frage

Wie nimmt ein leichter Windows-Client eine **Besprechung** als zwei getrennte, zeitlich ausgerichtete **Spuren** auf – **Eigene Spur** (Mikrofon) und **Gegenüber-Spur** (WASAPI-Loopback des Systemaudios)? Anforderungen: Stille auf einer Seite darf die andere Spur nicht anhalten oder kürzen, unterschiedliche Raten/Kanäle je Gerät, RAM unabhängig von der Dauer, Absturz hinterlässt eine lesbare Datei, wenig CPU/RAM, später auf andere Firmen-PCs verteilbar (ohne Adminrechte, ohne virtuelle Treiber, ohne OBS).

## Kandidaten

| | Ansatz | Prototyp |
|---|---|---|
| A | PyAudioWPatch, zwei unabhängige Callback-Streams, je eine WAV, Lücken per QPC-Uhr mit Stille gefüllt | `a-pyaudiowpatch/` |
| B | `soundcard` (`include_loopback=True`), gleiches Zwei-Spur-Design | `b-soundcard/` |
| C | C#-Helper, WASAPI direkt per COM-Interop, Geräte-QPC-Zeitstempel je Paket | `c-dotnet-wasapi/` |
| D | Process Loopback (`AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK`), nur Audio eines Prozessbaums | gleiche EXE wie C, `--pid` |
| E | ffmpeg | nur Prüfung, `e-ffmpeg/` |
| M | Markus' Recorder (`origin/fix/install-script`), unverändert per `git show` geladen | `markus-repro/` |

Für C/D war **kein .NET SDK** installiert (nur Runtime 6.0). Statt NAudio habe ich die WASAPI-Interop deshalb selbst geschrieben (eine Datei, C# 5) und mit dem `csc.exe` gebaut, der mit .NET Framework 4.x in Windows liegt. Das ist kein Nachteil: NAudio kapselt dieselbe API, reicht aber nach meinem Kenntnisstand die QPC-Zeitstempel in `DataAvailable` nicht durch (nicht verifiziert).

Gemeinsames Spurdesign (A, B, C, D): Jede Spur wird in ihrem nativen Mix-Format geöffnet, auf Mono 16 Bit heruntergemischt und direkt als WAV auf die Platte gestreamt. Alle Spuren teilen eine Zeitachse ab `t0` auf der QueryPerformanceCounter-Uhr: Ein Paket mit Zeitstempel `ts` gehört an Sample `(ts − t0) · rate`. Erstes Paket und Paket nach einer Lieferpause werden exakt dort platziert (Lücke = Stille), ein Watchdog füllt während der Pause nach. Solange Pakete fließen, wird lückenlos geschrieben (Toleranz 200 ms). Daten werden nie verworfen. Der WAV-Header wird jede Sekunde aktualisiert.

## Messaufbau

- **Testsignal** (selbst erzeugt): 4-s-Segmente mit vier 200-ms-Chirps (3→9 kHz, −12 dBFS) plus ein Segment mit deutschem TTS-Satz. Zeitplan von 140 s: 9 Segmente, dazwischen jeweils 12–16 s echte Stille. **Zwischen den Segmenten ist kein Render-Stream offen**, Loopback liefert dort also keine Pakete.
- **Ausgabegerät**: Hauptszenario auf dem sonst ungenutzten „Lautsprecher (Realtek)“, der im Raum hörbar ist. So bleibt die Stille deterministisch. Auf dem Default-Gerät hielt `claude.exe` zeitweise einen Render-Stream offen, und dann liefert Loopback durchgehend Pakete. Zusätzlich gab es einen Kontrolllauf auf dem Default-Gerät mit `PlaySound`.
- **Mikrofon**: Logitech C920 (Mix-Format 48 kHz Stereo Float, Hardware 16 kHz). Es nimmt den Raum auf und hört die Chirps aus dem Lautsprecher.
- **Metriken** (`harness/analyze.py`):
  - Spurlänge gegenüber der Wanduhr.
  - Chirp-Position in der Loopback-Spur gegenüber dem QPC-Zeitpunkt des Abspielens. Das prüft die Lückenfüllung: Jedes Segment folgt auf eine Pause.
  - **Mikro − Loopback** je Chirp (Matched Filter): Das ist die eigentliche Ausrichtung beider Spuren. Der Wert enthält eine konstante akustische und Treiberlatenz. Entscheidend sind Streuung und Steigung über die Zeit.
  - CPU (% eines Kerns) und RSS des Capture-Prozesses inklusive Kindprozessen, jede Sekunde abgetastet.
  - Crash-Test: harter Kill nach 20 s.
- **Dauer**: je 150 s, die Kurzläufe 30 s.

## Ergebnisse

| | A PyAudioWPatch | B soundcard | C C#/WASAPI | D Process Loopback | M Markus |
|---|---|---|---|---|---|
| Funktioniert | ja | **nein** – C920-Mikro lässt sich nicht öffnen (`assert wFormatTag == 0xFFFE`) | ja | ja (Win10 2004+) | **nein** – verliert 67 % der Zeit |
| Stille-Behandlung (Loopback ohne Pakete) | Watchdog + Resync, Spur = Wanduhr ±0 ms | eigene Nullfüllung der Lib, Platzierung −13…−50 ms schwankend | Watchdog + Resync, Spur = Wanduhr ±0 ms | liefert meist Pakete, aber auch hier Pausen bis 200 ms → Watchdog nötig | Mixer wartet auf beide Queues → Datei 50,0 s statt 152,6 s |
| Loopback-Platzierung gegenüber Abspielzeit (Streuung über 33 Marker) | ±1,9 ms | ±12 ms | ±2,4 ms (±0,65 ms mit enger Toleranz) | ±0,16 ms | Segment-Versatz wächst auf −29 s, danach keine Zuordnung mehr |
| Mikro − Loopback (Mittel ± Streuung, 150 s) | 121,6 ± 2,0 ms | – | 85,2 ± 1,0 ms (Default-Gerät, 30 s: 96,7 ± 0,1 ms) | 72,1 ± 0,8 ms | – |
| Drift Mikro gegenüber Loopback | ≈ 1,1 ms/min | – | ≈ 1 ms/min | ≈ 0,9 ms/min | – |
| Mikro-Lücken während Loopback-Stille | keine (nur Start-Latenz 0,19 s aufgefüllt) | – | keine | keine | ja: Mikro-Audio der Pausen verworfen |
| CPU (Mittel, % eines Kerns) | 1,5 % | 4,2 % (Polling) | 0,4 % | 0,7 % | 1,0 % |
| RSS | 43 MB, konstant | 45 MB | 21 → 26 MB, dann konstant | 24 → 28 MB | 45 MB |
| Crash (Kill nach 20 s) | Header 0,16–0,24 s hinter den Daten; soundfile/ffprobe lesen bis zum Header, Header-Reparatur stellt alles her | – | dto., 0,7 s | wie C | – |
| Abhängigkeiten / Größe | Python + numpy (22 MB) + PyAudioWPatch (0,1 MB) | Python + numpy + cffi | **eine EXE, 19 KB**, .NET Framework 4.8 (in Windows 10/11 enthalten) | wie C | wie A |
| Python-Version | PyAudioWPatch 0.2.12.8 hat cp314-Wheels; Import und Geräteliste unter 3.14.7 geprüft | reines Python | – | – | wie A |
| Verteilung | Python-Laufzeit mitliefern (oder im Backend-Prozess) | – | unsignierte EXE → SmartScreen/AV-Risiko, signieren | wie C | – |

Weitere Befunde:

- **Loopback liefert bei Stille keine Pakete** (3-s-Probe: 0 Callbacks). Das betrifft alle Endpoint-Loopback-Varianten. Sobald irgendeine App einen Render-Stream offen hält (hier `claude.exe`, typischerweise auch Teams im Call), kommen durchgehend Pakete mit Stille-Flag.
- **Sample-Raten**: PortAudio im WASAPI-Shared-Modus lehnt jede nicht-native Rate ab (`[Errno -9997] Invalid sample rate` für 44,1 und 16 kHz am Mikro, 44,1 kHz am Loopback). A und C öffnen jedes Gerät in seinem eigenen Mix-Format. Auf diesem Rechner haben beide Geräte 48 kHz, ein Gerätepaar mit unterschiedlichen nativen Raten konnte ich also nicht testen.
- **Zeitstempel-Sprung beim C920**: Etwa 82–86 s nach Stream-Start springen die QPC-Zeitstempel des Mikrofons (und die Ankunftszeiten) um +43 ms, obwohl `devicePosition` lückenlos weiterzählt. Das trat in allen drei Langläufen auf. Wer daraufhin mit Stille auffüllt, verschiebt das Mikro dauerhaft um 43 ms (gemessen: Sprung von 84 auf 127 ms). Deshalb gilt in C: Endpoint-Streams werden lückenlos geschrieben, eng nach Zeitstempel nur bei Process Loopback. Dort zeigen die Zeitstempel echte Lücken von 9–30 ms beim Starten und Stoppen des Ziel-Streams, `devicePosition` ist dort immer 0, und akustisch ist das bestätigt (±0,16 ms).
- **E ffmpeg**: Version 8.1 hat keinen `wasapi`-Eingang. dshow und OpenAL sehen nur das Mikrofon. Loopback ginge nur über „Stereomix“ (treiberabhängig, hier nicht vorhanden) oder einen virtuellen Treiber, scheidet also aus.
- **Whisper-Plausibilität** (faster-whisper large-v3-turbo, int8, Ausschnitt aus C-long): Der TTS-Satz wird aus beiden Spuren mit 94 % Wort-Recall erkannt. Der einzige Fehler ist „nahesten“ statt „nächsten“.

## Markus' Recorder

- **Bug 1 – reproduziert.** Der Mixer schreibt nur, wenn aus beiden Queues ein Block vorliegt. Während der Loopback-Stille läuft die Mikro-Queue (50 × 0,1 s) voll, ältere Blöcke werden verworfen, und nach der Pause werden bis zu 5 s alte Mikro-Blöcke mit frischen Loopback-Blöcken gepaart. Gemessen: 152,6 s Aufnahme ergeben **50,0 s Datei**, das Mikro-Audio aus allen Pausen fehlt, die Marker-Versätze wachsen auf −11 s und −29 s, danach ist keine Zuordnung mehr möglich. Ohne Stille, etwa wenn Teams einen Stream offen hält, fällt der Fehler nicht auf. Das erklärt, warum er im Test durchrutschen kann.
- **Bug 2 – bestätigt, aber anders als vermutet.** Es wird nicht schlecht resampelt: Das Öffnen schlägt hart fehl (`Invalid sample rate`), sobald die native Mikrofonrate von der Loopback-Rate abweicht, etwa bei einem Headset mit 16 oder 44,1 kHz an 48-kHz-Lautsprechern. Auf diesem Rechner (beide 48 kHz) startet der Recorder; das Fehlschlagen ist am Mikrofon mit erzwungener Rate nachgewiesen.
- Zusätzlich: Eine Mono-Mischung kann die zwei **Spuren** aus dem Domänenmodell grundsätzlich nicht liefern.

## Gerätewechsel (Headset abgezogen, Default-Ausgabe umgestellt)

Bewertung auf API-Ebene, **nicht getestet** (würde Systemeinstellungen oder Hardware verändern):

- **A / M (PortAudio)**: Es gibt keine Gerätebenachrichtigung. PortAudio zählt Geräte nur bei der Initialisierung; eine neue Geräteliste gibt es erst mit einer neuen `PyAudio()`-Instanz. Ein Wechsel der Default-Ausgabe wird nicht bemerkt: Der Loopback bleibt am alten Gerät und liefert dann nur noch Stille, die gefüllt wird, sodass die Spur „leise“ weiterläuft. Beim Abziehen des Mikros bricht der Stream mit einem Host-Fehler ab bzw. die Callbacks hören auf. A würde dann per Watchdog Stille schreiben, ohne zu melden, dass das Gerät weg ist. Erkennung ginge nur über Polling.
- **B (soundcard)**: wie A, ohne Benachrichtigung.
- **C (WASAPI direkt)**: `IMMNotificationClient` meldet `OnDefaultDeviceChanged` und `OnDeviceStateChanged`. Aufrufe auf einem entfernten Gerät liefern `AUDCLNT_E_DEVICE_INVALIDATED`. Damit lässt sich die Spur sauber neu öffnen, und die Lücke wird über die gemeinsame Uhr korrekt mit Stille gefüllt. Im Prototyp ist das **nicht implementiert**: Der Capture-Thread endet beim Fehler, und die Spur wird erst beim Stopp bis zur Endzeit aufgefüllt.
- **D (Process Loopback)**: Bindet an den Prozess, nicht an ein Endgerät, und sollte einem Wechsel des Ausgabegeräts daher folgen (nicht verifiziert). Das Mikrofon verhält sich wie in C.
- **Wichtiges Szenario**: Teams spielt oft auf ein eigenes Gerät (Headset), nicht auf das Default-Gerät. Endpoint-Loopback auf das Default-Gerät nimmt dann **nichts** vom Gegenüber auf. D umgeht das; bei C muss man das Gerät wählen, das Teams nutzt.

## Empfehlung

**Best: C – kleiner nativer Capture-Helper (WASAPI direkt), mit D (Process Loopback) als Modus für die Gegenüber-Spur.**

- Gemessen am stabilsten: Mikro−Loopback-Streuung ≤ 1 ms über 150 s, Loopback-Pausen exakt aufgefüllt.
- Geringster Verbrauch: 0,4 % CPU eines Kerns, ~26 MB RSS.
- Eine 19-KB-EXE ohne Laufzeit-Installation, keine Adminrechte, kein Treiber.
- Liefert Geräte-Zeitstempel und Gerätebenachrichtigungen, die Python-Bibliotheken nicht durchreichen.
- Process Loopback trennt Teams sauber von Benachrichtigungstönen und Musik und funktioniert auch dann, wenn Teams auf ein anderes Ausgabegerät spielt.
- Sinnvolle Kombination: Standard „Process Loopback auf den Teams-Prozessbaum“, Fallback „Endpoint-Loopback auf ein wählbares Ausgabegerät“, wenn kein Zielprozess bekannt ist.
- Steuerung wie im Prototyp über Argumente und stdin. Der VOXA-Client startet den Helper als Kindprozess und liest danach die zwei WAVs.

**Zweitplatz: A – PyAudioWPatch mit zwei unabhängigen Streams** (nicht Markus' Mixer).

- Funktioniert gemessen ebenfalls korrekt: ±2 ms Streuung, keine Mikro-Lücken, 1,5 % CPU, 43 MB.
- Läuft auch unter Python 3.14.
- Bleibt in Python, wenn der Client ohnehin ein Python-Prozess ist.
- Nachteile: Es gibt keine Geräte-Zeitstempel (Ankunftszeit-Schätzung), keine Gerätebenachrichtigung und kein Process Loopback. Mit Python und numpy sind ~40 MB mitzuliefern.

**Nicht empfohlen**:

- B: Das gängige Webcam-Mikrofon ließ sich nicht öffnen, und die Loopback-Platzierung schwankt.
- E: kein Loopback.
- Markus' Mono-Mixer: Datenverlust bei Stille, startet nicht bei unterschiedlichen Raten, und er widerspricht dem Zwei-Spur-Modell.

Designregeln, die unabhängig vom Kandidaten gelten (alle gemessen):

1. Je Spur eine eigene Datei in nativer Rate. Nie zwei Quellen blockweise paaren.
2. Gemeinsame QPC-Uhr. Nach einer Lieferpause exakt resynchronisieren, während des Flusses lückenlos schreiben. Ein Watchdog füllt Stille nach.
3. Endpoint-Zeitstempel nicht eng vertrauen (C920-Sprung um 43 ms). Bei Process Loopback dagegen schon.
4. Header jede Sekunde aktualisieren und beim Laden reparieren (Header-Größe aus der Dateigröße). Ein Absturz verliert dann nichts.

## Offene Risiken

- **Lange Dauer**: Die Messungen liefen 150 s. Die Drift von ~1 ms/min ergibt hochgerechnet ~60 ms pro Stunde. Das reicht für die Verzahnung nach Zeitstempel, ist aber für Stunden nicht verifiziert. Nach etwa 3 h würde die 200-ms-Toleranz einmal greifen und Stille einfügen.
- **Gerätewechsel und Abziehen**: In C ist das nicht implementiert, in keinem Kandidaten getestet.
- **Echtes Teams/Zoom**: nicht getestet. Offen sind, ob Process Loopback den Teams-Baum (WebView2-Kindprozesse) vollständig erfasst, welche PID man nimmt, und das Verhalten bei Bildschirmfreigabe oder Breakout-Räumen.
- **Andere Geräte**: Getestet wurden nur C920, Realtek und NVIDIA HDMI. Nicht getestet sind Bluetooth-Headsets (Hands-Free-Profil mit 16 kHz, Gerätewechsel beim Call-Start), unterschiedliche native Raten und 24-Bit-PCM-Mix-Formate (der Codepfad existiert, ist aber ungetestet).
- **Echo**: Bei Lautsprecherbetrieb hört das Mikrofon das Gegenüber. Die Eigene Spur enthält dann das Gegenüber leise mit, was Transkript-Dubletten verursachen kann. Das Rohmikro hat kein AEC. Gegenmittel: Headset empfehlen oder Dubletten über den Pegelvergleich beider Spuren unterdrücken.
- **Verteilung von C**: Eine unsignierte EXE kann SmartScreen oder AV auslösen, daher Code-Signing einplanen. Ein Wechsel auf modernes .NET wäre dagegen größer (self-contained ~60–70 MB, nicht gemessen) oder bräuchte eine Runtime-Installation.
- **Speicher**: Mono 16 Bit mit 48 kHz ergibt ~345 MB pro Stunde und Spur. Optional lässt sich beim Schreiben auf 16 kHz reduzieren oder FLAC verwenden (nicht gemessen).
- **Messgrenzen**: Die absolute Latenz (72–122 ms je Kandidat) enthält Lautsprecher- und Mikrofonpfad und ist nicht kalibriert. Belastbar sind Konstanz und Drift. Die CPU-Werte sind 1-s-Stichproben auf einem leerlaufenden Rechner.

## Manuelles Testprotokoll

Mit `c-dotnet-wasapi/bin/VoxaCapture.exe` (für A analog `record.py`). Nach jedem Test `meta.json` (Pads, Discontinuities, Fehler) prüfen und beide WAVs anhören. Die Spurlänge muss der Wanduhr entsprechen.

1. **Teams-Testanruf, Headset**: Default-Geräte, 5 min Echo-Testanruf (`--loopback default`). Erwartet: Die Gegenüber-Spur enthält die Ansage, die Eigene Spur nur die eigene Stimme, beide gleich lang.
2. **Teams auf Nicht-Default-Gerät**: In Teams einen anderen Lautsprecher als den Windows-Default wählen. Erst `--loopback default`, dann `--loopback <Teams-Gerät>`, dann `--pid <ms-teams.exe-PID>`. Erwartet: Variante 1 bleibt still, Varianten 2 und 3 nehmen das Gegenüber auf.
3. **Process Loopback isoliert**: Während eines Teams-Calls parallel Musik im Browser abspielen und einen Windows-Benachrichtigungston auslösen. Mit `--pid` darf nur Teams in der Gegenüber-Spur sein.
4. **Headset abziehen** während der Aufnahme (Mikro und Ausgabe). Erwartet heute: Der Prototyp meldet beim Stopp einen Fehler, die Spuren sind trotzdem bis zum Stopp lang (Stille). Notieren: Fehlercode, Zeitpunkt, ob die andere Spur weiterläuft.
5. **Default-Ausgabe umschalten** (Taskleiste → Lautsprecher wechseln) mitten in der Aufnahme. Notieren: Ob die Gegenüber-Spur ab dem Wechsel still wird (Endpoint-Loopback) oder weiterläuft (`--pid`).
6. **Bluetooth-Headset**: Call starten, damit das Headset ins Hands-Free-Profil wechselt. Prüfen: Mix-Rate in `meta.json` (`devices`), Discontinuities, Lesbarkeit.
7. **Lange Aufnahme**: 60–90 min Call. Prüfen: Konstanter RSS im Task-Manager, Spurlänge = Wanduhr, und ob eine Silbe am Ende in beiden Spuren zeitgleich liegt (Drift).
8. **Crash**: Prozess per Task-Manager beenden, danach `common/trackwriter.py:repair_wav` auf beide Dateien anwenden. Die Dateien müssen bis kurz vor dem Kill vollständig sein.
9. **Anderer Firmen-PC ohne Adminrechte**: EXE kopieren und starten. Prüfen: SmartScreen, AV-Meldung, .NET Framework 4.8 vorhanden.
