# Kandidat A: PyAudioWPatch, zwei unabhängige Streams

Zwei Callback-Streams (Mikrofon, Loopback) jeweils im nativen Mix-Format des Geräts. Die Callbacks legen nur Bytes + PortAudio-Zeit in eine Queue; ein Writer-Thread mischt auf Mono herunter und schreibt über `common/trackwriter.py` je eine WAV. Lücken (Loopback ohne Pakete) werden anhand der QPC-Uhr mit Stille gefüllt, ein Watchdog füllt auch während der Lücke nach (Datei wächst weiter, Crash verliert höchstens ~1 s).

```bash
uv venv --python 3.13 .venv && uv pip install --python .venv numpy pyaudiowpatch
.venv/Scripts/python.exe record.py --out ../out/manual --duration 30            # Default-Geräte
.venv/Scripts/python.exe record.py --out ../out/manual --loopback Realtek       # Ausgabegerät per Namensteil
```

Ohne `--duration` stoppt eine Zeile auf stdin. `--mic-rate 44100` erzwingt eine abweichende Mikrofonrate (scheitert in WASAPI-Shared mit „Invalid sample rate“).

Hinweis: PortAudio liefert für Loopback `input_buffer_adc_time == current_time`; daher wird die Paketzeit als Ankunftszeit minus Paketlänge geschätzt (Jitter ~1 ms).
