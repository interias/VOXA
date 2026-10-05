# Mess-Harness

- `make_signal.py` – erzeugt `signal/beeps.wav` (4 s, vier 200-ms-Chirps 3→9 kHz, ca. −12 dBFS) und `signal/speech.wav` (Chirp + deutscher TTS-Satz über Windows SAPI).
- `player.py` – spielt die Segmente nach Zeitplan (`long` ≈ 140 s, `short` ≈ 25 s). Zwischen den Segmenten ist **kein** Render-Stream offen, d. h. WASAPI-Loopback liefert dort keine Pakete. `--device default` nutzt `winsound.PlaySound`, `--device NAME` einen WASAPI-Ausgabestream auf dem Gerät mit NAME im Namen. Schreibt `events.json` (QPC-Zeit jedes Abspielstarts).
- `run.py` – startet Player + Recorder, misst CPU (% eines Kerns) und RSS des Recorders inkl. Kindprozessen, stoppt per stdin oder hart per `--kill-after S`.
- `analyze.py` – Spurlänge vs. Wanduhr, Loopback-Marker vs. Abspielzeit, Mikro-Marker (Lautsprecher→Raum→Mikro) vs. Loopback-Marker, Drift-Steigung.
- `check_crash.py` – Header vs. Datei nach Kill, Lesbarkeit mit soundfile/ffprobe, Länge nach Header-Reparatur.
- `run_all.sh` – alle Langläufe + Crash-Tests.

Gemeinsame Uhr ist QueryPerformanceCounter (`time.perf_counter()` in Python, `Stopwatch.GetTimestamp()` in C#); beide liefern auf Windows denselben systemweiten Wert.
