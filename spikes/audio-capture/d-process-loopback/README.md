# Kandidat D: Process Loopback (nur Audio eines Prozessbaums)

Gleiche EXE wie Kandidat C (`../c-dotnet-wasapi`), Schalter `--pid PID`: die Gegenüber-Spur wird per `ActivateAudioInterfaceAsync("VAD\\Process_Loopback")` mit `AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK` und `PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE` geöffnet (Windows 10 2004 / Build 19041+). Erfasst wird nur, was dieser Prozess samt Kindprozessen rendert – Benachrichtigungstöne, Musik oder andere Apps bleiben draußen.

```bash
../c-dotnet-wasapi/build.sh
../c-dotnet-wasapi/bin/VoxaCapture.exe --out ../out/manual --pid <PID> --duration 30
```

Für Teams: PID des Teams-Hauptprozesses (`ms-teams.exe`, neues Teams); dessen Audio läuft in einem Kindprozess (WebView2) – deshalb der Modus „include tree“. Nicht verifiziert mit echtem Teams/Zoom (siehe manuelles Testprotokoll im Spike-Dokument).

Eigenschaften (gemessen): liefert bei Stille meist weiter Pakete, setzte aber in einem Lauf auch für bis zu 200 ms aus (Watchdog füllt); beim Start/Stopp eines Ziel-Streams aber Lücken von 9–30 ms im QPC-Zeitstempel – die werden über den Zeitstempel als Stille aufgefüllt (5 ms Toleranz; akustisch bestätigt, ±0,16 ms). Kein `GetMixFormat`; das Format (48 kHz, Stereo, 16 Bit) wird vorgegeben, `AUTOCONVERTPCM` konvertiert.
