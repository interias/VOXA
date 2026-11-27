# Echounterdrückung der Eigenen Spur im Aufnahme-Helfer

Der Aufnahme-Helfer `VoxaCapture.exe` unterdrückt das Echo des Gegenübers in der **Eigenen Spur**. Er nutzt dafür die **Windows Voice Capture DSP** (`CLSID_CWMAudioAEC`) als DMO im Filtermodus, mit der **Gegenüber-Spur** als Referenz. Davor misst der Helfer selbst Versatz und Drift zwischen Mikrofon und Referenz und führt die Referenz nach. Die Unterdrückung sitzt im Helfer, weil nur er beide Spuren zeitgleich und probengenau hat (ADR 0004). Der Client sieht nur fertige Abschnitte, die Engine nur Dateien ohne gemeinsame Uhr. Den Vergleich mit Messwerten enthält Spike 0002 (`docs/spikes/0002-echounterdrueckung.md`). Die Erkennung doppelter Ich-Segmente in der Engine bleibt unverändert als zweite Stufe.

## Festlegungen für die Umsetzung

- **Schalter**: `record` bekommt `--aec on|off`, Standard `on`. Der Client setzt ihn aus dem Einwilligungsdialog.
- **Rate**:
  - Die AEC arbeitet auf 16 kHz mono in 10-ms-Puffern. Der Helfer rechnet die Mono-Mischung beider Spuren dafür auf 16 kHz herunter.
  - Mit `--aec on` wird die Eigene Spur nach der AEC mit **16 kHz** geschrieben. Whisper arbeitet ohnehin mit 16 kHz, und die Datei schrumpft auf ein Drittel.
  - Die Gegenüber-Spur bleibt in der Rate ihres Geräts, die 16-kHz-Kopie dient nur als Referenz.
  - Mit `--aec off` bleibt alles wie bisher.
- **DSP-Einstellungen**:
  - `SYSTEM_MODE` = `SINGLE_CHANNEL_AEC`, `DMO_SOURCE_MODE` = `FALSE`, `FEATURE_MODE` = `TRUE`, Echolänge 256 ms.
  - `AES` = **1**, Center-Clipping **aus**. Center-Clipping zerhackt die eigene Stimme beim Doppelsprechen, AES 2 duckt sie (Spike 0002).
  - Rauschunterdrückung, AGC und Noise-Fill sind aus, denn sie gehören nicht zu #33.
  - Center-Clipping, Noise-Fill und Rauschunterdrückung sind in der DSP standardmäßig an. Der Helfer setzt deshalb alle genannten Eigenschaften ausdrücklich.
- **Versatz und Drift misst der Helfer.**
  - Jede Sekunde (P2 darf seltener) bestimmt er per GCC-PHAT über die letzten 2 s den Echoversatz (0–400 ms). Gewählt wird der früheste Gipfel ab halber Höhe des Maximums, also der Direktpfad.
  - Durch die Schätzungen seit dem letzten Sprung legt er eine Ausgleichsgerade, die Versatz und Drift liefert. Weichen zwei übereinstimmende Schätzungen um mehr als 2 ms von der Geraden ab, gilt das als Sprung, und die Gerade beginnt neu.
  - Die Referenz wird probengenau (gefensterter Sinc) so verzögert, dass das Echo 10 ms hinter ihr liegt.
  - Mikrofon- und Referenzpuffer erhalten dieselben, nominalen Zeitstempel. Die QPC-Zeitstempel der Pakete werden nicht verwendet, denn sie springen beim C920 um 43 ms (Spike 0001).
- **Neustart bei Sprung und Gerätewechsel**:
  - Erkennt die Nachführung einen Sprung, erzeugt der Helfer die DSP ab dort neu: freigeben, neu erzeugen, einrichten.
  - Bei jedem `geraet_gewechselt` einer der beiden Spuren beginnen Nachführung (alle Schätzungen verworfen) und DSP neu.
  - Gemessen: Nach einem Wechsel des Echopfads erreicht die DSP mit Neustart nach 11,5 s wieder 20 dB, ohne Neustart erst nach 41 s. Bei einem Sprung im selben Raum kostet der Neustart nichts Messbares.
  - Die Eigene Spur bleibt dabei lückenlos und verschiebt sich nicht; die 10 ms Latenz der alten DSP dürfen am Übergang verloren gehen.
- **Pausen der Gegenüber-Spur**: Zu jedem Mikrofonpuffer bekommt die DSP einen Referenzpuffer, in Pausen Nullen. Ohne Referenz nimmt sie nach etwa 6 s nichts mehr an (`DMO_E_NOTACCEPTING`).
- **Ausfall beim Start**: Lässt sich die DSP nicht erzeugen oder einrichten, nimmt der Helfer ohne AEC auf (Eigene Spur wie bei `--aec off`) und meldet ein nicht fatales `fehler` mit `code: "aec"`.
- **Ausfall während der Aufnahme**:
  - Das gilt, wenn `ProcessInput` oder `ProcessOutput` der DSP einen Fehler liefert (etwa `DMO_E_NOTACCEPTING`, `0x80040204`) oder ein Neustart scheitert.
  - Der Helfer schaltet dann die AEC für den Rest der Aufnahme ab und schreibt das Mikrofon unverändert weiter: mit 16 kHz, in denselben Abschnitt, lückenlos. Es gibt keinen Ratenwechsel und keinen neuen Abschnitt.
  - Er meldet einmal ein nicht fatales `fehler` mit `code: "aec"`, `track: "eigene"` und `hresult`.
  - In derselben Aufnahme versucht er es nicht erneut. Die Kennzahl kennzeichnet den Ausfall.
- **Kennzahl**: der Median der Dämpfung in dB über die 0,5-s-Fenster, in denen die AEC lief und die Referenz aktiv ist (RMS über −45 dBFS). Je Fenster gilt 10·log10(Σ Mikrofon² / Σ Ausgang²) auf 16 kHz, der Ausgang ist um die Latenz der AEC verschoben. Der Helfer meldet sie so:
  - `gestartet.tracks.eigene.aec`: `true`/`false`, ob die AEC tatsächlich läuft. Bei `false` fehlen die folgenden `aec`-Blöcke.
  - jedes `abschnitt` der Eigenen Spur: `"aec": {"erle_db": 31.2, "windows": 54, "bypassed_seconds": 0.0}`. `erle_db` ist `null` ohne aktives Fenster. `bypassed_seconds` sind die Sekunden des Abschnitts ohne AEC nach einem Ausfall.
  - `beendet.tracks.eigene.aec`: `{"erle_db", "windows", "delay_ms", "drift_ms_per_min", "delay_jumps", "restarts", "failed_at_seconds"}` über die ganze Aufnahme. `delay_ms` und `drift_ms_per_min` sind der letzte Stand der Ausgleichsgerade. `restarts` zählt die Neustarts der DSP (Sprünge und Gerätewechsel). `failed_at_seconds` ist der Zeitpunkt des Ausfalls auf der Zeitachse, sonst `null`.

  Der Client schreibt den Block aus `beendet` in `client.log`. Ein Wert nahe 0 dB heißt, dass die AEC nicht wirkt; ein niedriger Wert kann auch viel Doppelsprechen bedeuten.

## Considered Options

- **DSP mit AES 2 und Center-Clipping** (Empfehlung der ersten Runde des Spikes): verworfen. Die 57 dB Dämpfung entstehen überwiegend durch Gating unter das Sensorrauschen, und die Nachstufe zerhackt die eigene Stimme. Ist sie 6 dB leiser als das Echo, verlieren 17–23 % der 100-ms-Fenster mehr als 10 dB, und die Korrelation fällt auf 0,88–0,91. AES 1 mit Center-Clipping verhält sich kaum anders.
- **DSP mit AES 2 ohne Center-Clipping**: verworfen. Sie dämpft nur 1–2 dB mehr als AES 1. Dafür duckt sie die eigene Stimme: Bei 6 dB Abstand verlieren 6–8 % der Fenster mehr als 6 dB, bei 10 dB Abstand 16,5 %.
- **DSP mit AES 0**: verworfen. Bei einem Nachhall länger als die Echolänge (T60 0,4 s) dämpft sie nur 21 dB, und sie braucht 10 s bis 20 dB.
- **Speex MDF als C#-Portierung, mit Residual-Echo-Suppressor** (BSD, Prototyp `SpeexMdf.cs`): Platz zwei.
  - Gemessen ist sie besser als die gewählte DSP-Einstellung: Mit Nachführung dämpft sie 35–40 dB und verliert beim Doppelsprechen in keinem Szenario Pegel.
  - Die Portierung entstand aber aus dem Gedächtnis, ist gegen `mdf.c` nicht Zeile für Zeile geprüft, und ihr Suppressor ist eine eigene Vereinfachung. Das Projekt hätte damit ~600 Zeilen DSP-Code allein zu pflegen.
  - Sie ist der Ausweg, falls die DSP auf Zielrechnern fehlt, sich ändert oder im Raumtest durchfällt. Vor einem produktiven Einsatz braucht sie eine Prüfung gegen den Quelltext von SpeexDSP.
- **DSP ohne Nachführung, Drift über die Zeitstempel**: verworfen. Bei 1 ms/min Drift fällt die DSP auf 0 dB; mit dem wahren Taktverhältnis in den Zeitstempeln kommt sie auf 15–16 dB. Die Zeitstempel des Helfers sind dafür aber nicht verlässlich.
- **AEC ohne Nachführung, mit langem Filter**: verworfen. Einen konstanten Versatz von 20–200 ms deckt ein Filter von 512 ms ab, Drift nicht: Speex fällt bei 1 ms/min auf 8 dB, mit Suppressor auf 18 dB.
- **WebRTC AEC3**: nur schriftlich bewertet und verworfen. Sie ist C++ mit eigenem Build, auf dem Rechner gibt es keinen Compiler, und eine fertige DLL widerspricht ADR 0005. Neu bewertet wird sie, wenn ohnehin signierte Binaries verteilt werden.
- **AEC im Python-Client oder in der Engine**: verworfen (siehe oben, keine gemeinsame, probengenaue Uhr).

## Consequences

Die Eigene Spur hat mit AEC immer 16 kHz, unabhängig vom Mikrofon. Damit gilt die Regel „Es wird nicht resampelt“ aus `client/capture/README.md` für sie mit `--aec on` nicht mehr, und ein Mikrofonwechsel mit anderer Rate erzwingt keinen neuen Abschnitt. P2 passt den Vertrag dort an: `sample_rate` in `abschnitt` ist dann 16000, und die Liste der `fehler`-Codes bekommt `aec`. Client und Engine lesen die Rate aus der WAV-Datei und brauchen keine Änderung.

Der Helfer braucht ein Herunterrechnen auf 16 kHz und die Nachführung. Im Prototyp kostet die Nachführung etwa 3 % eines Kerns, die DSP 0,3–0,5 %; P2 soll die Nachführung billiger machen.

Das Verhalten der DSP im Filtermodus ist nur gemessen, nicht dokumentiert, und gemessen ist nur auf Windows 11 26200. Windows 10 und die N-Editionen sind ungeprüft. Ein synthetischer Test im Stil von `SilentTracksDriver.cs` bemerkt eine Änderung durch ein Windows-Update auf dem Entwicklungsrechner. Er prüft zwei Fälle:

- Verzögerte, gedämpfte Kopie der Referenz mit 20–200 ms Versatz: mindestens 20 dB Dämpfung.
- Doppelsprechen mit eigener Stimme 6 dB unter dem Echo: Korrelation ≥ 0,9, dazu höchstens 5 % der 100-ms-Fenster mit mehr als 6 dB und höchstens 1 % mit mehr als 10 dB Verlust.

Alle Messwerte stammen aus synthetischen Signalen. Ein manueller Test mit Wiedergabegerät und Mikrofon im selben Raum steht aus, auch mit gleichzeitigem Sprechen.
