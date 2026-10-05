# Besprechung in zwei Spuren per nativem Aufnahme-Helfer

Eine Besprechung wird als zwei getrennte WAV-Spuren aufgenommen: Mikrofon und Gegenüber. Es gibt keine gemischte Spur, weil die Trennung in „Ich“ und „Gegenüber“ ohne Modell für Sprechertrennung auskommt. Die Aufnahme übernimmt ein kleiner C#-Helfer auf dem in Windows enthaltenen .NET Framework 4.8. Er spricht WASAPI direkt an und wird vom Python-Client als Unterprozess gestartet. Die Gegenüber-Spur kommt entweder per Process Loopback aus der Besprechungs-App oder per Endpoint-Loopback aus einem Wiedergabegerät. Den Vergleich der Varianten mit Messwerten enthält Spike 0001 (`docs/spikes/0001-besprechungs-aufnahme.md`).

## Considered Options

- **Gemischte Mono-Spur über PyAudioWPatch** (Branch `fix/install-script`): verworfen, weil sie die Sprecherzuordnung verliert. Außerdem fehlte in den Pausen des Gegenübers das Mikrofon: Aus 152 s Aufnahme wurden 50 s. Bei unterschiedlichen Abtastraten scheiterte das Öffnen.
- **PyAudioWPatch mit zwei Streams**: Diese Variante funktioniert und ist der Zweitplatzierte. Sie bemerkt aber keinen Gerätewechsel, kann den Ton einer einzelnen App nicht abgreifen und braucht etwa doppelt so viel CPU und RAM.
- **`soundcard`, ffmpeg:** Beide scheiden aus. `soundcard` öffnet das Mikrofon nicht, ffmpeg hat keinen WASAPI-Loopback.
- **Ganzer Client in C#:** zurückgestellt. Der Client bleibt in Python, die Entscheidung wird mit der Verteilung neu bewertet.

## Consequences

Im Repo gibt es zwei Sprachen. Der Helfer wird mit dem `csc.exe` aus Windows gebaut und braucht kein .NET SDK. Ob eine unsignierte EXE Probleme macht, wird beim Thema Verteilung geklärt.
