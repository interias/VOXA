# Kandidat B: `soundcard`

Ein Thread pro Spur mit `recorder.record(numframes=None)`; `soundcard` füllt Loopback-Stille selbst mit Nullen (misst die Leerlaufzeit per Polling). Ausgabe über `common/trackwriter.py`.

```bash
uv venv --python 3.13 .venv && uv pip install --python .venv numpy soundcard
.venv/Scripts/python.exe record.py --out ../out/manual --duration 30 --loopback Realtek
```

Befund auf dem Testrechner: Das Mikrofon (Logitech C920) lässt sich nicht öffnen – `soundcard` 0.4.6 verlangt `WAVEFORMATEXTENSIBLE` als Mix-Format (`assert wFormatTag == 0xFFFE` in `mediafoundation.py`). Die Mikrofonspur bleibt daher leer (nur Stille).
