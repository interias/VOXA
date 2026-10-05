# Kandidat C: C#-Capture-Helper (WASAPI direkt)

`VoxaCapture.cs` – eine Datei, C# 5, COM-Interop auf `IAudioClient`/`IAudioCaptureClient`. Baut mit dem `csc.exe`, der mit .NET Framework 4.x in jedem Windows 10/11 liegt (kein SDK, kein NuGet). Ergebnis: eine ~20 KB große EXE, die auf .NET Framework 4.8 läuft (Bestandteil von Windows).

Zeitachse: jedes Paket trägt den QPC-Zeitstempel des Geräts (`GetBuffer(..., out qpcPosition)`). Erstes Paket und Paket nach einer Lieferpause/Discontinuity werden exakt dort platziert (Lücke = Stille), ein Watchdog füllt während der Stille nach. Während des Flusses wird lückenlos geschrieben (200 ms Toleranz) – die C920-Zeitstempel springen ~82 s nach Start um 43 ms ohne Sampleverlust; nur bei Process Loopback gilt 5 ms Toleranz. `meta.json` enthält Pad-Log, Discontinuities, Silent-Flags. Mono 16 Bit, native Rate je Gerät, WAV-Header jede Sekunde aktualisiert.

```bash
./build.sh
bin/VoxaCapture.exe --out ../out/manual --duration 30                 # Default-Mikro + Default-Ausgabe
bin/VoxaCapture.exe --out ../out/manual --loopback Realtek --mic C920  # Geräte per Namensteil
bin/VoxaCapture.exe --out ../out/manual --pid 1234                    # Kandidat D: Process Loopback
```

Ohne `--duration` stoppt eine Zeile auf stdin. `--trace` schreibt pro Spur eine CSV mit QPC-Zeit, Ankunftszeit, Frames, Flags je Paket.

NAudio wurde nicht getestet (kein .NET SDK auf dem Rechner). NAudio kapselt dieselbe API, reicht aber – nach meinem Kenntnisstand, nicht verifiziert – den QPC-Zeitstempel in `WasapiCapture.DataAvailable` nicht durch.

**Nachtrag 2026-10-05:** Den COM-Interfaces dieses Prototyps fehlt `[PreserveSig]`. Die `int`-Rückgaben sind damit falsch gemarshallt, `Check(hr)` greift nie, Fehler kommen nur als Ausnahme. Die Messwerte des Spikes betrifft das nicht. Der Prototyp bleibt als Beleg unverändert; maßgeblich ist der Aufnahme-Helfer in `client/capture/` (`Interop.cs`, mit `[PreserveSig]` und geprüften HRESULTs, Epic #6 / #8).
