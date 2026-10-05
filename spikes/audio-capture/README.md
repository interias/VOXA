# Spike: Besprechungs-Aufnahme in zwei Spuren

Ergebnisse und Empfehlung: `docs/spikes/0001-besprechungs-aufnahme.md`.

| Ordner | Inhalt |
|---|---|
| `harness/` | Testsignal, Player, Mess-Runner (CPU/RSS), Analyse, Crash-Check |
| `common/trackwriter.py` | gemeinsame Zeitachsen-/WAV-Logik der Python-Kandidaten |
| `a-pyaudiowpatch/` | Kandidat A: PyAudioWPatch, zwei Callback-Streams |
| `b-soundcard/` | Kandidat B: `soundcard` |
| `c-dotnet-wasapi/` | Kandidat C: C#-Helper (WASAPI direkt, .NET Framework 4.x) |
| `d-process-loopback/` | Kandidat D: Process Loopback (gleiche EXE wie C, `--pid`) |
| `e-ffmpeg/` | Kandidat E: ffmpeg (nur Prüfung) |
| `markus-repro/` | Reproduktion von Markus' Recorder (Branch `origin/fix/install-script`) |

Schnellstart (Git Bash, aus diesem Ordner):

```bash
UV=~/.local/bin/uv.exe
(cd harness && $UV venv --python 3.13 .venv && $UV pip install --python .venv numpy psutil soundfile pyaudiowpatch && .venv/Scripts/python.exe make_signal.py)
(cd a-pyaudiowpatch && $UV venv --python 3.13 .venv && $UV pip install --python .venv numpy pyaudiowpatch)
(cd b-soundcard && $UV venv --python 3.13 .venv && $UV pip install --python .venv numpy soundcard)
(cd c-dotnet-wasapi && ./build.sh)
bash harness/run_all.sh          # ca. 15 min, spielt Testsignal auf "Realtek" ab
harness/.venv/Scripts/python.exe harness/analyze.py out/C-long
```

Die Läufe nehmen den Raum über das Mikrofon auf. `out/` enthält danach WAVs –
nach der Auswertung löschen.
