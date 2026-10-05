# Kandidat E: ffmpeg (nur Prüfung)

```bash
ffmpeg -hide_banner -devices                                  # Eingänge: dshow, gdigrab, lavfi, openal, vfwcap – kein wasapi
ffmpeg -hide_banner -list_devices true -f dshow -i dummy      # Audio: nur "Mikrofon (5- HD Pro Webcam C920)"
ffmpeg -hide_banner -list_devices true -f openal -i dummy     # nur das Mikrofon
ffmpeg -hide_banner -f wasapi -i default                      # "Unknown input format: 'wasapi'"
```

Ergebnis (ffmpeg 8.1, gyan.dev full build): kein natives WASAPI-Loopback. Systemaudio ginge nur über ein „Stereomix“-Gerät (treiberabhängig, hier nicht vorhanden, oft deaktiviert) oder einen virtuellen Audiotreiber (z. B. `virtual-audio-capturer`, Installation mit Adminrechten) – beides ausgeschlossen. ffmpeg bleibt nützlich für Nachbearbeitung (Resampling, Kodierung), nicht für die Aufnahme.
