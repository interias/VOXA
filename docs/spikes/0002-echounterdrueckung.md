# Spike 0002: Echounterdrückung der Eigenen Spur im Aufnahme-Helfer

Stand: 2026-10-26 · Prototyp: `docs/spikes/0002-echounterdrueckung/` (C#, nicht in den Helfer eingebaut) · Messwerte: `out/results.md` und `out/results.jsonl` (lokal, gitignored), reproduzierbar mit `measure.ps1`

## Frage

Läuft das Gegenüber über ein Wiedergabegerät im Raum statt über ein Headset, nimmt das **Besprechungs-Mikrofon** es mit auf: Die **Eigene Spur** enthält das Gegenüber leise und verzögert (Spike 0001, offenes Risiko „Echo“). Welche akustische Echounterdrückung (AEC) nutzt der Aufnahme-Helfer für die Eigene Spur, mit der **Gegenüber-Spur** als Referenz? Anforderungen aus #33:

- Restecho mindestens **20 dB** gedämpft, wenn nur das Gegenüber spricht.
- Die eigene Stimme bleibt erhalten und verständlich, auch beim Doppelsprechen: **Korrelation mit dem Original ≥ 0,9**. Die globale Korrelation wird von lauten Abschnitten beherrscht und sieht weggeschnittene leise Silben kaum. Deshalb gilt hier zusätzlich ein fensterweises Maß (siehe Metriken): Höchstens **5 %** der Doppelsprech-Fenster dürfen mehr als 6 dB verlieren, höchstens **1 %** mehr als 10 dB. Diese Schwellen setzt der Spike, sie stehen nicht im Issue: 6 dB sind halbe Amplitude, also hörbar weggeduckt, 10 dB sind eine weggeschnittene Silbe.
- Robust gegen den Versatz zwischen Mikrofon und Gegenüber-Spur (20–200 ms), gegen Drift (gemessen etwa 1 ms/min), gegen einen Versatzsprung (+43 ms, C920) und gegen einen Gerätewechsel.
- Wenig CPU, verträgliche Lizenz, Verteilung ohne SDK und ohne heruntergeladene Binaries (ADR 0005).

„Mit Abstand erfüllt“ heißt hier: beide Kriterien auch im schweren Doppelsprechen (eigene Stimme 6 dB unter dem Echo, ähnliche Grundfrequenz), bei langem Nachhall und mit Drift.

## Kandidaten

| | Ansatz | Prototyp |
|---|---|---|
| A | **Windows Voice Capture DSP** (`CLSID_CWMAudioAEC`) als DMO im Filtermodus (`MFPKEY_WMAAECMA_DMO_SOURCE_MODE = FALSE`), Mikrofon- und Referenzpuffer per `IMediaObject::ProcessInput`, nur AEC (Rauschunterdrückung, AGC und Noise-Fill aus). Gemessen mit der nichtlinearen Nachstufe AES 0, 1 und 2, jeweils mit und ohne Center-Clipping | `WindowsDsp.cs` |
| B | **SpeexDSP MDF** (BSD), als C#-Portierung im Quelltext: `mdf.c` im Float-Pfad mit `TWO_PATH`, wahlweise mit einem auf das Echo reduzierten Residual-Echo-Suppressor (RES) nach `preprocess.c` | `SpeexMdf.cs` |
| N | **Versatz- und Driftnachführung im Helfer**, vor A oder B geschaltet: GCC-PHAT schätzt jede Sekunde den Echoversatz, eine Ausgleichsgerade liefert Versatz und Drift, die Referenz wird probengenau so verzögert, dass das Echo konstant 10 ms hinter ihr liegt. Wahlweise startet die AEC bei jedem erkannten Sprung neu | `DelayTracker.cs` |
| C | **WebRTC AEC3**, nur schriftlich bewertet (C++, kein Compiler, ADR 0005) | – |

Alle Programme baut `build.ps1` mit dem `csc.exe` des .NET Framework 4.8 wie den Helfer (C# 5, `-warnaserror+`). Es wird nichts heruntergeladen, und es gibt keine neue Abhängigkeit. Die DSP ist eine Windows-Komponente und wird per COM erzeugt. Weil kein Windows-SDK mit `wmcodecdsp.h` installiert ist, sind die Property-IDs (`pid 2` = `SYSTEM_MODE` … `pid 15` = `QUALITY_METRICS`) am Property-Store der DMO gegen die dokumentierten Standardwerte geprüft (`AecBench.exe --probe`). Laut `--probe` stehen die Standardwerte so: AES 0, Center-Clipping **an**, Noise-Fill an, Rauschunterdrückung an. Was davon nicht gewollt ist, muss der Helfer ausdrücklich abschalten.

Die Speex-Portierung bildet `mdf.c` nach. Sie entstand aber ohne den Quelltext zur Hand, aus der Kenntnis des Originals, und ist gegen `mdf.c` nicht Zeile für Zeile geprüft. Bewusst weicht sie nur in drei Punkten ab:

- eine eigene Radix-2-FFT, mit derselben Packung und Skalierung wie `smallft` in `fftwrap.c`;
- genau ein Mikrofon und eine Referenz;
- keine Pufferung wie in `speex_echo_playback`/`capture`, weil der Helfer die Spuren ohnehin zeitgleich hat.

Der RES ist keine vollständige Portierung von `preprocess.c`. In Speex wirkt die Echo-Unterdrückung nur zusammen mit der Rauschunterdrückung, und die ist laut #33 außerhalb des Umfangs. Übernommen sind Restecho-Schätzung (`speex_echo_get_residual`), Entscheidungs-gesteuertes A-priori-SNR, Sprechwahrscheinlichkeit und die Untergrenzen `echo_suppress` (−40 dB) und `echo_suppress_active` (−15 dB). Ersetzt sind der MMSE-LSA-Gewinn durch einen Wiener-Gewinn und die Bark-Filterbank durch lineare Bins. Der Lizenzhinweis steht im Kopf von `SpeexMdf.cs`.

## Messaufbau

- **Signale** (`Signals.cs`, alles synthetisch, 16 kHz mono): Die Stimmen sind sprachähnlich aufgebaut. Silben von 80–300 ms bestehen aus Harmonischen einer gleitenden Grundfrequenz mit zwei Formanten; etwa jede vierte Silbe ist ein Rauschstoß wie ein Zischlaut. Daraus entstehen Phrasen von 1–3 s mit Pausen von 0,2–0,8 s. Die Grundfrequenz des Gegenübers liegt bei 120 Hz, die der eigenen Stimme bei 200 Hz oder, in den schweren Szenarien, bei 130 Hz.
- **Raum**: Direktpfad plus exponentiell abklingendes Rauschen, davor der Versatz.
  - Nachhall: Standard ist T60 200 ms bei 250 ms Länge. Der lange Nachhall hat T60 400 ms bei 600 ms Länge und reicht damit über die Echolänge von 256 ms hinaus.
  - Pegel: Das Echo im Mikrofon liegt bei −26 dBFS (Referenz −20 dBFS). Die eigene Stimme liegt bei −26 dBFS (gleich laut wie das Echo), −32 dBFS (6 dB darunter) oder −36 dBFS (10 dB darunter). Dazu kommt Sensorrauschen bei −70 dBFS.
- **Versatz und Drift**: zeitabhängige Verzögerung der Referenz vor dem Raum (gefensterter Sinc, 32 Stützstellen).
- **Szenarien** (`Bench.cs`):
  - *Durchlass*: nur eigene Stimme, Referenz Nullen, 20 s. Liefert die Latenz des Kandidaten, mit der alle weiteren Messungen ausgerichtet werden.
  - *Dämpfung*: nur Gegenüber, Versatz 20, 100 und 200 ms, 40 s; dazu 20 und 200 ms bei T60 0,4 s.
  - *Doppelsprechen*: Gegenüber allein 0–15 s, ab 15 s 60 s lang beide (Versatz 100 ms), in fünf Varianten:
    - gleich laut, 200 Hz (der Fall aus Runde 1);
    - 6 dB leiser, 200 Hz;
    - 6 dB leiser, 130 Hz;
    - 6 dB leiser, 130 Hz, T60 0,4 s;
    - 10 dB leiser, 130 Hz.
  - *Drift*: 10 min Wechselrede mit Sprecherwechseln von 4–10 s, 30 % mit 0,5–1 s Überlappung, gleich laut, Versatz 100 ms, Drift 1 ms/min, Sprung +43 ms bei 85 s.
  - *Schwere Wechselrede*: 5 min, eigene Stimme 6 dB leiser mit 130 Hz, 50 % der Wechsel mit 1–2 s Überlappung, Drift 1 ms/min.
  - *Gerätewechsel*: 2 min Wechselrede ohne Drift. Bei 60 s wechselt das Mikrofon: anderer Raum, Versatz 100 → 150 ms, Echo 3 dB lauter. Gemessen werden zwei Varianten: Nachführung und AEC laufen weiter, oder beide beginnen am Wechsel neu.
  - *Referenz-Stille*: 2 min, das Gegenüber pausiert jeweils 10 s, in den Pausen spricht die eigene Stimme. Die Referenz ist dort entweder Nullen (so füllt der Helfer heute) oder fehlt ganz (keine Pakete).
- **Metriken** (`Bench.cs`):
  - *ERLE*: 10·log10(Σ Mikrofon² / Σ Ausgang²) über die 0,5-s-Fenster, in denen nur das Gegenüber zu hören ist (eigene Stimme exakt null, Echo über 10 % des mittleren Fensterpegels). Das Sensorrauschen begrenzt den messbaren Wert für lineare Verfahren auf etwa 44 dB. Eine nichtlineare Nachstufe, die unter das Rauschen schneidet, entfernt auch das Rauschen und kommt deshalb darüber.
  - *t10/t20*: erster Zeitpunkt, an dem ein solches Fenster 10 bzw. 20 dB erreicht (Konvergenz).
  - *Korrelation*: Pearson-Korrelation des Ausgangs mit der sauberen eigenen Stimme, ausgerichtet um die Latenz, über das ganze Doppelsprechen. Zum Vergleich: das rohe Mikrofon.
  - *Fensterweiser Verlust* (neu): Betrachtet werden die 100-ms-Fenster, in denen eigene Stimme und Echo jeweils höchstens 14 dB unter ihrem Nennpegel liegen. Je Fenster wird der Pegel der eigenen Stimme im Ausgang als Projektion auf das Original berechnet (dB). Angegeben sind der Anteil der Fenster mit mehr als 6 dB bzw. mehr als 10 dB Verlust und das 5. Perzentil (P5). Je Doppelsprech-Variante sind es rund 390–410 Fenster.
  - *ERLE im Doppelsprechen* (neu): in denselben Fenstern 10·log10(Σ Echo² / Σ (Ausgang − Pegel · eigene Stimme)²). Das ist das Echo, das während des Doppelsprechens in der Eigenen Spur bleibt, Sensorrauschen eingeschlossen.
  - *CPU*: Prozessor-Zeit des ganzen Prozesses (alle Threads, auch die der DMO) je Sekunde Audio, auf einem Intel Core i9-10900K.
  - *Kennzahl*: Kandidat für `client.log`, siehe Empfehlung.

## Ergebnisse

Alle Werte stammen aus einem vollen Lauf von `measure.ps1` (Windows 11 Pro 26200, i9-10900K, 11 min); die Rohtabellen stehen in `out/results.md`. Zwei volle Läufe ergaben bis auf die CPU-Zeiten dieselben Zahlen.

Kurzbezeichnungen:

| Kürzel | Bedeutung |
|---|---|
| **A0, A1, A2** | DSP mit AES 0, 1, 2, ohne Center-Clipping |
| **A1c, A2c** | DSP mit AES 1, 2 und Center-Clipping (die Empfehlung aus Runde 1 war A2c) |
| **B** | Speex MDF, Frame 256 (16 ms) |
| **B+RES** | Speex MDF mit dem Residual-Echo-Suppressor |
| **+N** | mit Nachführung; die DSP läuft dann mit 256 ms Echolänge, Speex mit 256 ms Filter |
| **+S** | die AEC startet bei jedem Sprung der Nachführung neu |

### Ohne Nachführung

Ohne Nachführung läuft die DSP mit 512 ms Echolänge, Speex mit 512 ms Filter.

| | A0 | A2c | B | B+RES |
|---|---|---|---|---|
| Dämpfung 20 / 100 / 200 ms Versatz | 29,0 / 28,7 / **17,4** dB | 55,0 / 50,4 / 29,1 dB | 30,8 / 32,8 / 31,4 dB | 35,3 / 38,7 / 35,1 dB |
| Drift 10 min: Dämpfung 10–85 s / letzte Minute | **0,4 / 0,7** dB | **3,4 / 11,0** dB | **8,3 / 8,8** dB | **17,8 / 18,3** dB |
| Drift: Korrelation eigene Stimme (roh 0,684) | **0,669** | **0,850** | 0,900 | 0,961 |
| CPU der AEC allein je s Audio | 2,7 ms | 4,7 ms | 12,5 ms | 15,2 ms |

Ohne Nachführung bricht bei 1 ms/min Drift jeder Kandidat ein. Alles Weitere misst nur Kandidaten mit Nachführung.

### Mit Nachführung

Die Doppelsprech-Zellen enthalten, durch „·“ getrennt: Korrelation · Anteil der Fenster mit > 6 dB Verlust (%) · Anteil mit > 10 dB Verlust (%) · P5 (dB). A1+S ist in allen Zeilen ohne Sprung gleich A1.

| | A0+N | **A1+N** | A2+N | A1c+N | A2c+N | B+N | B+RES+N |
|---|---|---|---|---|---|---|---|
| Durchlass: Latenz / Korrelation | 10 ms / 0,996 | 10 ms / 0,996 | 10 ms / 0,996 | 10 ms / 0,996 | 10 ms / 0,996 | 0 ms / 0,977 | 16 ms / 0,977 |
| Dämpfung 20 / 100 / 200 ms | 28,9 / 28,9 / 29,0 dB | 32,7 / 33,1 / 33,2 dB | 33,4 / 34,2 / 34,4 dB | 57,6 / 57,3 / 57,2 dB | 57,5 / 57,3 / 57,1 dB | 35,2 / 33,9 / 33,8 dB | 39,9 / 40,6 / 39,2 dB |
| t20 bei 20 / 100 / 200 ms | 10 / 10 / 10 s | 2,5 / 6,5 / 8 s | 1 / 5 / 5 s | 0 s | 0 s | 11 / 12,5 / 11,5 s | 1 / 6,5 / 8 s |
| Dämpfung T60 0,4 s, 20 / 200 ms | **20,9** / 21,0 dB | 27,5 / 28,0 dB | 29,3 / 30,3 dB | 58,0 / 57,5 dB | 58,0 / 57,6 dB | 32,7 / 30,6 dB | 39,9 / 35,1 dB |
| Doppelsprechen gleich laut, 200 Hz (roh 0,701) | 0,975 · 0 · 0 · −1,3 | 0,981 · 0,7 · 0 · −2,5 | 0,980 · 1,0 · 0 · −2,9 | 0,976 · 3,2 · **2,0** · −4,2 | 0,974 · 3,9 · **2,7** · −4,7 | 0,967 · 0 · 0 · −0,6 | 0,969 · 0 · 0 · −1,3 |
| −6 dB, 200 Hz (roh 0,442) | 0,941 · 0 · 0 · −1,6 | 0,958 · 2,7 · 0,5 · −4,7 | 0,953 · **5,4** · **1,2** · −6,2 | **0,898** · **25,6** · **16,8** · −29,9 | **0,882** · **31,0** · **19,8** · −35,7 | 0,965 · 0 · 0 · −0,6 | 0,967 · 0 · 0 · −1,4 |
| −6 dB, 130 Hz (roh 0,429) | 0,950 · 0 · 0 · −1,6 | 0,964 · 1,8 · 0 · −4,2 | 0,955 · **6,2** · 0,8 · −6,1 | 0,909 · **26,0** · **17,0** · −25,3 | **0,893** · **31,4** · **22,9** · −31,1 | 0,955 · 0 · 0 · −0,8 | 0,958 · 0 · 0 · −1,9 |
| −6 dB, 130 Hz, T60 0,4 s (roh 0,422) | 0,933 · 0 · 0 · −1,7 | 0,958 · 1,5 · 0 · −4,6 | 0,950 · **7,9** · 0,5 · −6,8 | 0,903 · **26,9** · **18,5** · −25,8 | **0,886** · **32,7** · **22,1** · −33,4 | 0,954 · 0 · 0 · −0,8 | 0,957 · 0 · 0 · −2,1 |
| −10 dB, 130 Hz (roh 0,287) | 0,926 · 0 · 0 · −1,9 | 0,947 · 3,4 · 0,3 · −5,5 | 0,931 · **16,5** · **2,8** · −8,6 | **0,777** · **57,7** · **47,2** · −98 | **0,751** · **61,6** · **53,1** · −116 | 0,951 · 0 · 0 · −0,7 | 0,955 · 0,3 · 0 · −2,3 |
| ERLE im Doppelsprechen (−6 dB, 130 Hz) | 16,7 dB | 19,4 dB | 19,4 dB | 17,8 dB | 17,9 dB | 16,8 dB | 17,5 dB |
| Drift 10 min: Dämpfung 10–85 s | **18,1** dB | 23,9 dB | 26,4 dB | 29,7 dB | 32,8 dB | **14,5** dB | 25,8 dB |
| Drift: 85–95 s (direkt nach +43 ms) | 5,3 dB | 7,0 dB (+S 7,3) | 7,8 dB | 8,0 dB | 8,8 dB | 3,7 dB | 6,0 dB |
| Drift: erstes Fenster ≥ 20 dB nach dem Sprung | 12,5 s | 4,0 s (+S 4,0) | 3,5 s | 3,0 s | 3,0 s | 13 s | 3,5 s |
| Drift: letzte Minute | 25,1 dB | 29,1 dB | 30,3 dB | 55,7 dB | 56,8 dB | 32,5 dB | 35,5 dB |
| Drift: gesamt (energiegewichtet, 10–600 s) | **19,5** dB | 22,2 dB (+S 21,9) | 23,2 dB | 24,3 dB | 25,1 dB | **18,3** dB | 21,9 dB |
| Drift: Korrelation (roh 0,684) · Überlappungen > 6 / > 10 dB | 0,988 · 0 · 0 | 0,991 · 0 · 0 | 0,992 · 0 · 0 | 0,992 · 1,3 · 0,4 | 0,993 · 1,3 · **1,3** | 0,968 · 0 · 0 | 0,973 · 0,4 · 0 |
| Schwere Wechselrede: Dämpfung ab 30 s / letzte Minute | 22,8 / **20,2** dB | 28,5 / 25,9 dB | 30,6 / 28,2 dB | 44,0 / 37,3 dB | 46,8 / 40,2 dB | 29,0 / 28,5 dB | 33,2 / 33,3 dB |
| Schwere Wechselrede (roh 0,444) | 0,969 · 0,4 · 0 · −1,6 | 0,983 · 0,9 · 0,4 · −3,6 | 0,985 · 2,6 · 0,9 · −4,7 | 0,976 · **19,0** · **12,1** · −17,5 | 0,975 · **24,7** · **15,2** · −21,2 | 0,969 · 0 · 0 · −0,7 | 0,969 · 0 · 0 · −1,8 |
| Gerätewechsel, t20 danach: weiter / neu | 44 / 23,5 s | 41 / 11,5 s (+S 11,5 / 11,5) | 40,5 / 11 s | 40,5 / 10,5 s | 40,5 / 8,5 s | 25,5 / 25,5 s | 22,5 / 11,5 s |
| Gerätewechsel, Dämpfung 70–120 s: weiter / neu | 5,0 / 15,5 dB | 6,9 / 20,8 dB (+S 20,2 / 20,8) | 8,0 / 23,4 dB | 7,0 / 31,6 dB | 8,2 / 38,4 dB | 12,4 / 15,7 dB | 16,6 / 20,4 dB |
| Referenz-Stille mit Nullen: Korrelation / Dämpfung | 0,993 / 21,5 dB | 0,995 / 27,4 dB | 0,996 / 29,4 dB | 0,996 / 33,1 dB | 0,996 / 36,1 dB | 0,974 / 20,2 dB | 0,977 / 31,4 dB |
| CPU je s Audio (Dämpfung, 100 ms) | 32,8 ms | 33,6 ms | 34,8 ms | 34,4 ms | 34,4 ms | 40,2 ms | 43,0 ms |

Fett markiert sind Dämpfungen unter 21 dB, Korrelationen unter 0,9 und Anteile über den Schwellen (5 % über 6 dB, 1 % über 10 dB). Übergangsphasen (85–95 s, Gerätewechsel) sind nicht markiert. Die Nachführung schätzte die Drift in allen Läufen auf 1,00 ms/min. Den Sprung im Drift-Szenario und den Gerätewechsel erkannte sie jeweils genau einmal.

Weitere Befunde:

- **Center-Clipping zerhackt die eigene Stimme** (Befund S1 des Reviewers, bestätigt).
  - Im günstigen Fall aus Runde 1 fällt das nicht auf: Die Korrelation liegt bei 0,974, aber schon dort verlieren 2,7 % der Fenster mehr als 10 dB.
  - Ist die eigene Stimme 6 dB leiser als das Echo, verlieren 17–23 % der Fenster mehr als 10 dB, und P5 liegt bei −25 bis −36 dB. Die Silben sind also weg.
  - Die globale Korrelation bleibt dabei bei 0,88–0,91 und hätte das allein nicht gezeigt.
  - AES 1 mit Center-Clipping ist nur wenig besser als AES 2 mit Center-Clipping.
- **Die 57 dB mit Center-Clipping sind überwiegend Gating unter das Sensorrauschen.** Ohne Center-Clipping dämpft dieselbe DSP 33–34 dB (A2) bzw. 33 dB (A1), nahe an der Rauschgrenze der Messung von etwa 44 dB. Für die Eigene Spur zählt der Unterschied kaum: Das Restecho liegt ohne Center-Clipping bei etwa −59 dBFS.
- **Die DSP-Einstellungen ohne Center-Clipping im Doppelsprechen:**
  - *AES 2* duckt die eigene Stimme, schneidet sie aber nicht weg. Bei 6 dB Abstand verlieren 5–8 % der Fenster mehr als 6 dB, bei 10 dB Abstand 16,5 %; mehr als 10 dB verlieren 0,5–2,8 %.
  - *AES 1* bleibt in allen Varianten unter 3,4 % bzw. 0,5 %, bei 1–2 dB weniger Dämpfung als AES 2.
  - *AES 0* verliert nichts, dämpft aber bei T60 0,4 s nur 21 dB und in der schweren Wechselrede in der letzten Minute nur 20 dB.
- **Speex mit und ohne RES** verliert in keinem Szenario Pegel, auch bei 10 dB Abstand nicht (höchstens 0,3 % der Fenster über 6 dB).
- **Während des Doppelsprechens bleibt bei allen Kandidaten mehr Echo**: Dort dämpfen sie es um 17–19 dB statt 29–40 dB, denn jede AEC hält ihre Adaption und ihre Nachstufe zurück, solange die eigene Stimme spricht. Das Restecho liegt dann etwa 13 dB unter der eigenen Stimme.
- **Nachhall länger als die Echolänge** (T60 0,4 s, Raum 0,6 s, Echolänge 256 ms) kostet die DSP 5 dB (A1: 27,5–28 statt 33 dB) und Speex mit RES bis zu 4 dB. Alle Varianten ohne Center-Clipping außer A0 behalten dabei mehr als 7 dB Abstand zu 20 dB.
- **Gerätewechsel: Die DSP muss neu anfangen.**
  - Laufen Nachführung und DSP über einen Wechsel des Echopfads weiter, braucht die DSP rund 40 s bis wieder 20 dB, und die 50 s danach liegen bei 7 dB.
  - Mit einem Neustart beider sind es 11,5 s (A1).
  - Eine Vermutung, nicht untersucht: Die DSP hält den unerwartet lauten neuen Pfad für Doppelsprechen und friert ihre Adaption ein.
  - Der Sprung um 43 ms im selben Raum erholt sich dagegen in 4 s, auch ohne Neustart.
- **Neustart bei Sprung (+S)**: Die DSP startet überall dort neu, wo die Nachführung einen Sprung erkennt.
  - Beim Sprung im selben Raum kostet das nichts Messbares: Die Erholung dauert weiter 4,0 s, über die 10 min sind es 21,9 statt 22,2 dB.
  - Beim Gerätewechsel ohne Ereignis drückt es die Erholung von 41 auf 11,5 s. Den Sprung erkennt die Nachführung 2–3 s nach dem Wechsel.
- **Drift ist das eigentliche Problem, nicht der Versatz.**
  - Ohne Nachführung bricht bei 1 ms/min jeder Kandidat ein: die DSP auf 0 dB, Speex auf 8 dB, mit RES auf 18 dB.
  - 1 ms/min sind 17 ppm Taktunterschied oder 0,27 Proben pro Sekunde, also nach einer Sekunde 24° Phasenfehler bei 4 kHz. Das ist schneller, als die Filter nachadaptieren.
  - Im Diagnoselauf aus Runde 1 (`--diag`, 3 min) erreicht A0 ohne Nachführung ohne Drift 21–24 dB, bei 0,1 ms/min noch 15 dB.
- **Die DSP wertet die Zeitstempel der Puffer aus** (`--diag`, Runde 1).
  - Tragen die Mikrofonpuffer Zeitstempel mit dem wahren Taktverhältnis, steigt A0 bei 1 ms/min Drift von 0,4 auf 15–16 dB.
  - Die Zeitstempel des Helfers taugen dafür nicht: Beim C920 springen sie um 43 ms (Spike 0001), und die Gegenüber-Spur liefert in Stille keine Pakete.
  - Mit Nachführung bekommen beide Eingänge deshalb dieselben, nominalen Zeitstempel.
- **Die DSP verlangt zu jedem Mikrofonpuffer einen Referenzpuffer.**
  - Fehlt die Referenz, nimmt sie nach etwa 6 s keinen Mikrofonpuffer mehr an (`ProcessInput` → `0x80040204`, `DMO_E_NOTACCEPTING`).
  - Der Helfer füllt Pausen der Gegenüber-Spur schon heute mit Stille, und genau diese Nullen braucht die AEC. Mit Nullen bleibt die eigene Stimme in den Pausen erhalten (0,993–0,996), und danach dämpft die AEC sofort wieder.
  - Die 211 dB, die `results.md` für „keine Pakete“ ausweist, sind ein Artefakt: Ab dem Abbruch ist der Ausgang null.
- **Die Korrelation von Speex** liegt schon im Durchlass bei 0,977 statt 0,996, bei unverändertem Pegel (−0,2 dB). Vermutlich ist das die Phasendrehung des DC-Notch-Filters (`notch_radius` 0,982) bei tiefen Frequenzen. Das ist nicht weiter untersucht.
- **CPU**:
  - Die AEC allein kostet 0,3–1,5 % eines Kerns (DSP 3–5 ms/s, Speex 12–15 ms/s); der Helfer lag in Spike 0001 bei 0,4 %.
  - Die Nachführung kostet im Prototyp etwa 30 ms/s. Sie rechnet jede Sekunde drei FFTs mit 65 536 Punkten (Fenster 2 s, Versatz bis 400 ms).
  - Seltener zu schätzen, etwa alle 5 s, sollte das proportional senken; gemessen ist das nicht.

### C: WebRTC AEC3 (nur schriftlich)

AEC3 ist die Echounterdrückung von WebRTC (Chrome) und gilt als Stand der Technik unter den offenen Implementierungen. Sie hat einen eigenen Verzögerungsschätzer (Matched Filter über die Referenz), einen linearen Filter und eine nichtlineare Nachstufe. Sie arbeitet in 10-ms-Frames und steht unter BSD-3-Clause mit einer zusätzlichen Patentzusage. Eine eigene Taktdriftkorrektur hat sie nach meinem Kenntnisstand nicht; Drift fängt sie über die Neuschätzung der Verzögerung und die Adaption ab. Das ist nicht verifiziert und hier nicht messbar.

Ausschlussgrund ist die Verteilung:

- AEC3 ist C++ mit eigener Build-Umgebung (GN/Ninja, oder Meson im Paket `webrtc-audio-processing`) und hängt von Abseil ab. Auf dem Rechner gibt es keinen C/C++-Compiler.
- Eine fertige DLL widerspräche ADR 0005, wonach nichts heruntergeladen, sondern lokal mit `csc` gebaut wird.
- Eine C#-Portierung wäre ein Vielfaches der rund 600 Zeilen der Speex-Portierung (nicht gezählt).

Neu bewertet wird AEC3, wenn ohnehin fertig gebaute, signierte Binaries verteilt werden (die zurückgestellte Option aus ADR 0005).

## Empfehlung

**Windows Voice Capture DSP im Filtermodus mit AES 1, ohne Center-Clipping, Echolänge 256 ms, ohne Rauschunterdrückung, AGC und Noise-Fill, davor die Versatz- und Driftnachführung im Helfer. Die DSP startet bei jedem erkannten Sprung neu, Nachführung und DSP zusätzlich bei jedem Gerätewechsel.**

- **Dämpfung mit Abstand** (gefordert 20 dB):
  - 33 dB bei 20–200 ms Versatz;
  - 27,5–28 dB bei T60 0,4 s;
  - 25,9–28,5 dB in der schweren Wechselrede mit Drift;
  - 29 dB in der letzten Minute der Wechselrede mit Drift.
- **Erhalt der eigenen Stimme mit Abstand**:
  - In allen Doppelsprech-Varianten liegt die Korrelation bei mindestens 0,947, auch bei 10 dB Abstand und T60 0,4 s.
  - Höchstens 3,4 % der Fenster verlieren mehr als 6 dB, höchstens 0,5 % mehr als 10 dB; P5 liegt nicht unter −5,5 dB.
  - Im schweren Fall (6 dB, 130 Hz) sind es 1,8 % und 0 %.
- **Wartung und Verteilung**: Die DSP ist Teil von Windows, es gibt nichts zu portieren. Zu pflegen sind etwa 250 Zeilen Interop (`WindowsDsp.cs`). Kein SDK, keine Lizenzfrage, die Verteilung bleibt wie in ADR 0005. Die AEC kostet 3–5 ms CPU je Sekunde Audio.
- **Die Nachführung ist Pflicht, keine Option**: Ohne sie erreicht bei 1 ms/min Drift kein Kandidat 20 dB.
- **Neustarts**: Bei einem Wechsel des Echopfads kürzt der Neustart die Erholung von rund 40 auf 11,5 s, beim Sprung im selben Raum kostet er nichts.

Warum nicht die anderen DSP-Einstellungen:

- **AES 2 ohne Center-Clipping** dämpft 1–2 dB mehr. Im schweren Doppelsprechen duckt es aber 6–8 % der Fenster um mehr als 6 dB, bei 10 dB Abstand 16,5 %, und reißt damit die Schwelle.
- **AES 0** verliert nichts. Bei T60 0,4 s hat es mit 21 dB aber keinen Abstand mehr, und es braucht 10 s bis 20 dB.
- **Center-Clipping** (A1c, A2c, die Empfehlung aus Runde 1) zerhackt die eigene Stimme.

**Abwägung gegen Speex MDF mit RES, hinter der Nachführung.** Speex mit RES misst in beiden Kriterien besser als A1: Es dämpft 35–40 dB, in der schweren Wechselrede 33 dB, und verliert in keinem Szenario Pegel. Die Entscheidung für die DSP stützt sich deshalb nicht auf die Messwerte. Sie stützt sich darauf, dass A1 beide Kriterien mit Abstand erfüllt und Speex ein Wartungs- und Herkunftsrisiko trägt, das A1 nicht hat:

- Der Port entstand aus dem Gedächtnis und ist gegen `mdf.c` nicht Zeile für Zeile geprüft.
- Der RES ist eine eigene Vereinfachung (Wiener-Gewinn, lineare Bins), keine Portierung von `preprocess.c`. Wie er auf echter Sprache klingt, etwa mit Musical Noise, zeigt die Synthese nicht.
- Das Projekt hätte etwa 600 Zeilen DSP-Code allein zu pflegen, statt etwa 250 Zeilen Interop zu einer von Microsoft gepflegten Windows-Komponente.
- Die Durchlass-Korrelation von 0,977 ist ungeklärt.

Speex mit RES bleibt **Platz zwei und der Ausweg**: falls die DSP auf Zielrechnern fehlt, sich nach einem Windows-Update anders verhält oder der Raumtest mit A1 schlecht ausfällt. Vor einem produktiven Einsatz bräuchte der Port eine Prüfung gegen den Quelltext von `mdf.c` und `preprocess.c`.

**Nicht empfohlen**: jede AEC ohne Nachführung (Drift), Center-Clipping (zerhackt), WebRTC AEC3 (Verteilung, ADR 0005).

**Kennzahl für `client.log`**: der Median der Dämpfung über die 0,5-s-Fenster, in denen die Referenz aktiv ist (RMS über −45 dBFS). Je Fenster gilt 10·log10 Mikrofon²/Ausgang² auf 16 kHz, der Ausgang ist um die Latenz der AEC verschoben. Alle nötigen Größen hat der Helfer.

- Der Median ist robust gegen einzelne Fenster mit Doppelsprechen, unterschätzt aber, wenn beide viel gleichzeitig sprechen: Im reinen Doppelsprechen liegt er für A1 bei 4–13 dB.
- In den Wechselreden liegt er nahe der Dämpfung: A1+N 30–31 dB, B+RES+N 33–36 dB.
- Fällt die AEC aus (A0 ohne Nachführung mit Drift), zeigt er das mit 0,6 dB.

## Offene Risiken

- **Nur synthetisch gemessen.**
  - Echte Wiedergabegeräte verzerren nichtlinear, echte Räume klingen länger nach und ändern sich, wenn sich jemand bewegt, und echte Sprache ist keine Harmonischen-Synthese. Die Zahlen vergleichen deshalb die Kandidaten untereinander; für einen echten Raum sind sie keine Zusage.
  - Gerade das Ducken der DSP-Nachstufe beim Doppelsprechen hängt vom Signal ab.
  - Die Schwellen 6 und 10 dB setzt der Spike, nicht ein Hörtest.
  - Abhilfe: ein manueller Test in P2/P3 (Wiedergabegerät im Raum plus C920, Teams-Echo-Testanruf, gleichzeitig sprechen, Eigene Spur anhören).
- **Verfügbarkeit und Version der DSP**:
  - Gemessen ist nur Windows 11 Pro 26200. Windows 10 und die N-Editionen ohne Media Feature Pack sind nicht geprüft.
  - Die DSP liegt in `mfwmaaec.dll`, einer Komponente von Media Foundation, und Media Foundation fehlt den N-Editionen ohne Media Feature Pack. Dass die DSP dort fehlt, ist also wahrscheinlich, aber nicht verifiziert.
  - Scheitert das Erzeugen der DSP, muss der Helfer das melden und ohne AEC aufnehmen.
- **Die DSP ist eine Black Box.** Nicht dokumentiert, sondern nur gemessen ist,
  - wie sie im Filtermodus Zeitstempel auswertet,
  - warum sie nach einem Pfadwechsel 40 s braucht,
  - und was die Nachstufe tut.

  Ein Windows-Update kann das ändern. Der synthetische Test in P2 fällt das auf dem Entwicklungsrechner auf.
- **Echopfad ändert sich ohne Gerätewechsel und ohne Sprung**, etwa wenn jemand den Laptop dreht. Dann bleibt der Versatz, und die Nachführung startet die DSP nicht neu. Wie schnell die DSP einem allmählich veränderten Pfad folgt, ist nicht gemessen; gemessen ist nur der abrupte Wechsel (40 s ohne Neustart). Die Erkennung doppelter Ich-Segmente in der Engine fängt solche Phasen als zweite Stufe ab.
- **Rate**: Gemessen ist nur bei 16 kHz. Das Herunterrechnen von 48 bzw. 44,1 kHz im Helfer enthält der Prototyp nicht.
- **Sprung um 43 ms**: Laut Spike 0001 springen beim C920 nur die Zeitstempel. Endpoint-Spuren werden lückenlos geschrieben, akustisch springt dort also nichts. Echte Sprünge entstehen bei Process Loopback (9–30 ms beim Starten und Stoppen des Ziel-Streams, Spike 0001) und beim Gerätewechsel. Für beide gilt: A1+N+S erreicht nach dem Sprung wieder 20 dB, im gleichen Raum nach 4 s, im neuen Raum nach 11,5 s.
- **CPU der Nachführung**: Im Prototyp sind es 3 % eines Kerns. P2 sollte das senken (seltener oder auf weniger Punkten schätzen).
