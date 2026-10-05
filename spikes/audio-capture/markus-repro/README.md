# Reproduktion: Markus' Recorder

`run_markus.py` lädt `app/core/meeting_recorder.py` unverändert per `git show origin/fix/install-script:...` in ein Temp-Verzeichnis und ruft `record_meeting()` auf (Ausgabe `mixed.wav`). Der Branch wird nicht angefasst.

```bash
# im venv von Kandidat A (pyaudiowpatch + numpy)
../harness/.venv/Scripts/python.exe ../harness/run.py --out ../out/M-long --seconds 150 --device Realtek -- \
  ../a-pyaudiowpatch/.venv/Scripts/python.exe run_markus.py --system-audio Realtek
../harness/.venv/Scripts/python.exe analyze_markus.py ../out/M-long
```

Sample-Rate-Fehler (Bug 2) direkt prüfen: siehe `a-pyaudiowpatch/record.py --mic-rate 44100`.
