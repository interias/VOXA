# VOXA Design

Verbindliche Gestaltung für die Web-UI der Engine und die Client-Oberflächen (Overlays, Dialoge, Einstellungen). Das Design ist eine Schwester von BRIQNET: eine ruhige, stahlblaue Oberfläche. Farbe kommt nur über die Stimme ins Bild. Die Skizzen stammen aus der Designexploration vom 2026-10-05 (Artboards „Hell“ und „Dunkel“, privat: https://claude.ai/artifact/DAtMLnXnGzk2ooWKNtP53g). Bei Abweichungen gilt diese Datei.

## Leitidee

- **Die Oberfläche bleibt ruhig.** Navigation, Karten und Listen sind sachlich in Stahlblau und Grau gehalten.
- **Farbe gehört der Stimme.** Das **Stimmspektrum** erscheint nur in Logo, Wellenformen, Pegeln und den Farben der Spuren, nie als Fläche der Oberfläche. Damit gilt dieselbe Regel wie bei BRIQNET: Hitze nur in den Daten.
- **Die Spurfarben sind fest:** **Ich** ist immer Violett, **Gegenüber** immer Türkis, in jeder Ansicht und in beiden Modi.
- **Rot (Rec) heißt „es wird aufgenommen“** und kommt sonst nicht vor. Ember markiert nur den aktiven Navigationspunkt.
- Hell und dunkel folgen der Einstellung von Windows bzw. des Browsers.

## Farben

| Token | Hell | Dunkel | Verwendung |
|---|---|---|---|
| `bg` | `#F8FAFD` | `#10171F` | Seitenhintergrund |
| `card` | `#FFFFFF` | `#17202B` | Karten, Dialoge, Transkript-Zellen |
| `aside` | `#F0F6FC` | `#141C26` | Seitenleiste, Wellenform-Streifen |
| `nav` | `#FFFFFF` | `#121A23` | Navigationsleiste |
| `fg` | `#0F1926` | `#F3F5F8` | Text |
| `muted` | `#5A6573` | `#9CA6B1` | Metadaten, Zeitstempel, Feldbezeichnungen |
| `label` | `#4A5868` | `#8B96A3` | Abschnittsbeschriftungen in Versalien |
| `border` | `#DDE2E6` | `rgba(255,255,255,.10)` | Rahmen |
| `border-soft` | `#E8ECF0` | `rgba(255,255,255,.06)` | Trennlinien zwischen Zeilen |
| `primary` / `primary-fg` | `#184470` / `#FAFCFE` | `#6FA8E0` / `#0C121A` | Hauptaktion, Fokus |
| `ember` | `#F3562E` | `#FF6A4A` | nur Unterstrich des aktiven Navigationspunkts |
| `ok` | `#16865A` | `#34C98B` | Engine bereit, eingefügt, Audio-Hinweis |
| `chip` | `#ECF1F5` | `#242F3D` | Chips, Status-Pille, Fortschrittsspur |
| `selected` / `selected-border` | `#DEE9F5` / `#C5D6EA` | `#1D2836` / `#35669A` | ausgewählter Listeneintrag |
| `input` / `input-border` | `#FFFFFF` / `#D8DFE6` | `#10171F` / `rgba(255,255,255,.15)` | Eingabefelder, Geräteauswahl |
| `me` / `me-tint` | `#6A3FE0` / `#EFEAFF` | `#B49CFF` / `#2A2347` | Spur **Ich** |
| `them` / `them-tint` | `#0B8C86` / `#E0F4F2` | `#2DD4BF` / `#173A38` | Spur **Gegenüber** |
| `rec` | `#D93A22` | `#FF5A3C` | Aufnahme läuft, Aufnahme starten/beenden |
| `overlay` / `overlay-fg` / `overlay-sub` | `#122E50` / `#FFFFFF` / `#B8C7D9` | `#17202B` / `#F3F5F8` / `#9CA6B1` | Diktat- und Besprechungs-Overlay |
| `overlay-me` / `overlay-them` | `#B9A4FF` / `#4FD8CC` | `#B49CFF` / `#2DD4BF` | Pegel auf dem Overlay |

- **Stimmspektrum, hell:** `#6A3FE0` → `#C23D9A` → `#F3562E` → `#F9AD26` → `#0BA39C`
- **Stimmspektrum, dunkel:** `#B49CFF` → `#F472B6` → `#FF6A4A` → `#FBBF24` → `#2DD4BF`

Text erreicht mindestens 4,5:1 Kontrast. Spurfarben sind als Text nur auf `bg` bzw. `card` erlaubt, sonst nur als Punkt, Strich oder Balken.

## Schrift

- **Geist** (400, 500, 600) für alles, **Geist Mono** (400, 500) für Zeitstempel, Dauer und Tastenkappen.
- **Herkunft:** Die Engine liefert Geist und Geist Mono selbst aus (`woff2`, Latin-Untermenge, unter `/static/fonts/`, Lizenz SIL OFL 1.1 in `OFL.txt` daneben). Die Web-UI lädt nichts von fremden Servern und sieht offline genauso aus. Fehlt eine Schrift trotzdem, greifen die System-Fallbacks (Segoe UI, Cascadia Mono bzw. Consolas). Der Client nutzt Geist nur, wenn es installiert ist, sonst dieselben Fallbacks.
- **Größen:**

  | Element | Größe | Gewicht | Laufweite |
  |---|---|---|---|
  | Transkripttext | 14 px, Zeilenhöhe 1,5 | | |
  | Bedienelemente | 13 px | | |
  | Metadaten | 12 px | | |
  | Abschnittsbeschriftung in Versalien | 11 px | 600 | `.14em` |
  | Titel H1 | 20 px | 600 | |
  | Dialogtitel | 16 px | 600 | |

- **Wortmarke** „VOXA“: 15 px, 600, Laufweite `.16em`. Darunter die Zeile „DIKTAT · TRANSKRIPT“ in 9 px mit Laufweite `.28em` in `muted`.

## Logo

Fünf Klangsäulen links neben der Wortmarke: Höhen 10, 18, 26, 18 und 12 px, je 4 px breit, Radius 2 px, Abstand 2 px. Jede Säule hat eine Farbe aus dem Stimmspektrum, von links nach rechts.

## Form

- **Radius:** 8 px für Knöpfe, Felder und Transkript-Zellen. 10 px für Karten, Fenster und das Diktat-Overlay. 12 px für das Besprechungs-Overlay. Chips und Status-Pillen sind voll gerundet.
- **Schatten, hell:** Karten `0 1px 2px rgba(24,68,112,.06), 0 1px 3px rgba(24,68,112,.05)`, Overlay `0 8px 24px rgba(18,46,80,.28)`.
- **Schatten, dunkel:** Overlay `0 12px 32px rgba(0,0,0,.5)` mit 1 px Rahmen `border`.
- **Bewegung:** nur Farb- und Schattenübergänge mit 0,15 s. Wellenformen und Pegel bewegen sich live, sonst animiert nichts.
- Keine Verläufe als Flächen, keine Emoji, Symbole nur als Strich-Icons (lucide).

## Web-UI der Engine

- **Navigationsleiste:** 56 px hoch, Hintergrund `nav`, Rahmen unten.
  - Inhalt: Logo, dann die Punkte Besprechungen · Hochladen · Fachbegriffe · Diagnose (13 px, 500).
  - Der aktive Punkt ist `fg` mit 2 px Unterstrich in `ember`.
  - Rechts sitzt die Status-Pille: Punkt `ok`, „Engine bereit“, dazu Modell und Gerät.
- **Seitenleiste** „Besprechungen“, 270 px, Hintergrund `aside`.
  - Jeder Eintrag zeigt Titel (13 px, 600), Datum und Dauer, gegebenenfalls ein Chip „Gemischte Spur“ und den Status.
  - Status „Wird transkribiert“ hat einen Fortschrittsbalken (48 × 4 px) mit Prozentwert. Ist das Transkript fertig, steht nur der Status.
  - Eine laufende Aufnahme zeigt „Wird aufgenommen“ mit Punkt in `rec`. Eine hochgeladene Besprechung zeigt stattdessen „Wird hochgeladen“ bzw. „Wird umgewandelt“, ohne `rec`, denn sie wird nicht aufgenommen.
  - Der ausgewählte Eintrag hat `selected` mit `selected-border`.
  - Das Suchfeld „Titel oder Transkript suchen“ filtert sofort nach dem Titel und findet danach auch Besprechungen, bei denen das Wort nur im Transkript steht.
  - Die Liste aktualisiert sich selbst: Neue Besprechungen und Statuswechsel („Wird aufgenommen“, „Wird transkribiert“, „Fertig“) erscheinen ohne Neuladen. Die Seite fragt dafür alle 5 Sekunden nach, solange sie sichtbar ist, und tauscht die Liste nur aus, wenn sie sich geändert hat. Ein laufender Suchbegriff samt Treffern, die Scrollposition und der Fokus bleiben dabei erhalten. Ohne JavaScript zeigt ein Neuladen von Hand den aktuellen Stand.
- **Kopf eines Transkripts:**
  - Titel H1, daneben der Symbolknopf „Titel ändern“ (lucide `pencil`). Er ersetzt den Titel durch ein Eingabefeld: Enter speichert, Esc bricht ab.
  - Darunter Datum, Dauer und die Legende der Spuren (Punkt in Spurfarbe, „Ich · Mikrofon“, „Gegenüber · Systemaudio“). Die Engine kennt das Gerät des Clients nicht, deshalb nennt die Legende die Art der Quelle, nicht das Gerät.
  - Rechts die Symbolknöpfe Löschen (mit Rückfrage, in jedem Zustand), Suchen und Herunterladen, dazu die Hauptaktion „Transkript kopieren“.
  - Ist das Audio noch aufbewahrt, steht nach Löschen der Symbolknopf „Neu transkribieren“ (lucide `rotate-ccw`, mit Rückfrage). Die Besprechung wird dann mit den aktuellen Fachbegriffen erneut transkribiert; Status, Fortschritt und Live-Transkript laufen wie beim ersten Mal, der Titel bleibt. Bis zum Abschluss bleibt das bisherige Transkript gespeichert, erst das fertige neue ersetzt es. Schlägt es fehl, ist die Besprechung wieder „Fertig“ mit dem bisherigen Transkript, darüber der Hinweis „Neu transkribieren fehlgeschlagen, das bisherige Transkript bleibt.“ mit dem Grund (12 px). Ohne Audio fehlt der Knopf.
  - Darunter der Hinweis mit Haken in `ok`: „Audio bis TT.MM. aufbewahrt“ (Ende der Aufbewahrungsfrist, `VOXA_AUDIO_AUFBEWAHRUNG_TAGE`, Standard 7) bzw. „Audio gelöscht“, sobald es weg ist (auch bei Frist 0).
- **Laufende Besprechung:** Die Zustandskarte hat zwei Dialogaktionen, „Verwerfen“ (sekundär, Symbol `x`) und „Beenden“ (`primary`, Symbol Stopp). Beide fragen vorher nach und warnen, dass die Engine einen noch laufenden Client danach ablehnt. So lässt sich eine Besprechung abschließen, deren Client nicht mehr läuft.
- **Live-Transkript:** Solange eine aufgenommene Besprechung läuft („Wird aufgenommen“) oder noch transkribiert wird, zeigt die Detailansicht unter der Zustandskarte das Transkript, soweit es fertig ist. Es nutzt dieselbe Verzahnung, dieselbe Raster-Darstellung und dieselben doppelten Ich-Segmente (Hinweis, Umschalter, Suche) wie das fertige Transkript. Eine hochgeladene Besprechung hat kein Live-Transkript.
  - Über dem Raster steht „Live – wird während der Aufnahme ergänzt · Stand bis HH:MM“ (12 px, `muted`). Während der Aufnahme transkribiert der Rest („Wird transkribiert“), dann steht „Live – wird beim Transkribieren ergänzt“. Der Stand ist die Ortszeit, bis zu der beide Spuren transkribiert sind (Beginn der Besprechung plus Ende des letzten transkribierten Abschnitts der langsameren Spur, auf die Minute abgerundet); solange noch nichts transkribiert ist, steht keine Uhrzeit da.
  - Ohne Text steht „Noch kein Text. Der erste Abschnitt erscheint nach etwa ein bis zwei Minuten.“ (Abschnitte einer aufgenommenen Spur sind 50 bis 70 s lang, der Aufnahme-Helfer schneidet in der leisesten Stelle; hochgeladene sind 60 s lang; dazu kommt die Transkription), bei Abschnitten ohne erkannten Text „Bisher wurde kein Text erkannt.“
  - Die Hauptaktion heißt „Stand bis HH:MM kopieren“, ohne Uhrzeit „Bisherigen Stand kopieren“ (deaktiviert, solange es nichts zu kopieren gibt). Der kopierte Text hat das Format des fertigen Transkripts mit der zusätzlichen Zeile „Stand: HH:MM“ unter dem Datum. Herunterladen gibt es erst, wenn das Transkript fertig ist; die Suche steht auch live zur Verfügung.
  - Die Seite ergänzt den Text selbst, sobald ein weiterer Abschnitt transkribiert ist, ohne Neuladen; die Leseposition und eine laufende Suche bleiben. Endet die Besprechung, lädt die Seite das fertige Transkript und kehrt an die Leseposition zurück. Ohne JavaScript zeigt ein Neuladen von Hand den aktuellen Stand.
- **Hochladen:** „Abbrechen“ fragt vorher nach. Sobald die Datei übertragen ist, sagt ein Hinweis, dass die Seite geschlossen werden darf.
- **Transkript mit zwei Spuren:**
  - Oben ein Streifen mit der doppelten Wellenform, eine Zeile je Spur, eingefärbt in `me` bzw. `them`. Die Beschriftung steht in `label` mit einem Punkt in Spurfarbe davor, denn der Streifen liegt auf `aside`, und Spurfarbe als Text ist nur auf `bg` und `card` erlaubt.
  - Darunter ein Raster `72px | 1fr | 1fr`: Zeitstempel in Mono, Spalte **ICH**, Spalte **GEGENÜBER**. Die Spaltenköpfe sind Versalien in Spurfarbe.
  - Jede Äußerung ist eine Zelle in `card` mit Rahmen, oben links ein Strich von 18 × 2 px in Spurfarbe. Sie steht in der Spalte ihrer Spur, die andere Spalte bleibt leer. Eine Äußerung fasst aufeinanderfolgende sichtbare Segmente derselben Spur zusammen, wenn die Lücke unter 1,0 s liegt, kein sichtbares Segment der anderen Spur dazwischen beginnt und sie höchstens 45 s dauert. Unsichere und eingeblendete doppelte Segmente bleiben eigene Zellen. Anzeige, Kopieren und Download zeigen Äußerungen; die API liefert weiter die Segmente.
  - **Doppelte Ich-Segmente:** Ohne Headset nimmt das Besprechungs-Mikrofon den Ton des Wiedergabegeräts mit auf. Ein Ich-Segment wird ausgeblendet, wenn das Gegenüber zur selben Zeit dasselbe sagt; gespeichert bleibt es. Dafür liegt mindestens die Hälfte seiner Dauer in Gegenüber-Segmenten (mit 0,3 s Rand), es hat mindestens 3 Wörter, und mindestens 80 % seiner Wörter stehen in derselben Reihenfolge in einem Stück dieser Gegenüber-Segmente (Vergleich ohne Groß-/Kleinschreibung und Satzzeichen). Es bleibt stehen, wenn es eine Verneinung hinzufügt (nicht, kein…, nie, niemals, nein, ohne) oder ein Wort, das sich von einem Wort des Gegenübers nur durch eine Vorsilbe unterscheidet (über, vor, nach, un, miss, gegen, wieder, nicht; das kürzere Wort hat mindestens 4 Buchstaben): „übermorgen“ statt „morgen“, „unwichtig“ statt „wichtig“. Endungen und andere Abweichungen der Erkennung („Kunde“/„Kunden“, „das“/„dass“, „Post“/„Posten“) zählen nicht. Lieber bleibt ein Duplikat stehen, als dass eine eigene Aussage verschwindet. Über dem Raster steht dann der Hinweis „N doppelte Ich-Segmente ausgeblendet · Anzeigen“ (12 px, `muted`, „Anzeigen“ als Link). Eingeblendet heißt er „N doppelte Ich-Segmente eingeblendet · Ausblenden“. Der Link lädt die Seite mit bzw. ohne `?doppelte=zeigen` und braucht kein JavaScript. Eingeblendete doppelte Segmente zeigen ihren Text in `muted` und darunter „Doppelt, steht auch beim Gegenüber“ (12 px, `muted`). Kopieren und Herunterladen folgen dem Umschalter: ohne `?doppelte=zeigen` lassen sie die doppelten Segmente weg, mit enthalten sie sie; die Download-Links tragen den Parameter dann mit. Die Live-Suche schreibt ihren Suchbegriff auch in den Link des Hinweises.
  - **Unsichere Segmente:** Segmente, die die Erkennung vermutlich erfunden hat, sind ausgeblendet; gespeichert bleiben sie. Über dem Raster steht der Hinweis „N unsichere Segmente ausgeblendet · Anzeigen“ (12 px, `muted`, „Anzeigen“ als Link), bei einem einzigen „1 unsicheres Segment …“; eingeblendet heißt er „… eingeblendet · Ausblenden“. Der Link lädt die Seite mit bzw. ohne `?unsichere=zeigen` und braucht kein JavaScript. Eingeblendete unsichere Segmente zeigen ihren Text in `muted` und darunter „Unsicher erkannt“ (12 px, `muted`). Kopieren und Herunterladen folgen dem Umschalter wie bei den doppelten Ich-Segmenten. Beide Umschalter wirken unabhängig voneinander und können kombiniert sein (`?doppelte=zeigen&unsichere=zeigen`): Jeder Link schaltet nur seine Art um und behält die andere, die Suche und das Live-Nachladen behalten beide. Der Hinweis steht über dem Raster unter dem der doppelten Ich-Segmente.
  - **Spur ohne Text:** Hat eine Spur einer aufgenommenen Besprechung mindestens 5 transkribierte Abschnitte und kein sichtbares Segment, steht über den Umschalter-Hinweisen „Gegenüber-Spur ohne Text“ bzw. „Eigene Spur ohne Text“ (12 px, `muted`). „Sichtbar“ gilt für die Standardansicht: Unsichere und doppelte Segmente zählen auch dann als nicht sichtbar, wenn sie eingeblendet sind; der Hinweis bleibt. Er steht auch im Live-Transkript. Die Gemischte Spur hat ihn nicht: Ohne Text sagt die Seite dort schon „Im Transkript steht kein Text.“.
- **Gemischte Spur:** nur eine Textspalte, keine Sprecher, Wellenform einzeilig in `muted`.
- **Telefonbreite:** Die Seitenleiste rutscht über den Inhalt, und die beiden Spalten werden zu einer Spalte mit Sprecher-Chip.

## Client-Oberflächen

- **Diktat-Overlay:** schwebende Pille in `overlay`, Radius 10 px, unten mittig über der Taskleiste. Links das Zeichen, daneben Titel (13 px, 600) und Untertitel (11 px, `overlay-sub`).

  | Zustand | Zeichen | Titel | Untertitel |
  |---|---|---|---|
  | hört zu | Wellenform in Spektrumfarben | „Hört zu“ | „Strg+D loslassen zum Einfügen“ (im Dauerdiktat „Strg+D antippen zum Einfügen“) |
  | transkribiert | drei Punkte | „Transkribiert“ | Dauer und hochzählende Wartezeit („Aufnahme 0:04 · Wartezeit 0:02“); ab 5 s „Wartezeit 0:05 · Engine langsam – Modell wird ggf. geladen“ |
  | eingefügt | Haken auf `ok` | „Eingefügt“ | Ziel-App und Wortzahl; lag vorher kein Text in der Zwischenablage, dazu „Zwischenablage überschrieben“ |
  | erneut gesendet | Haken auf `ok` | „In der Zwischenablage“ | Wortzahl |
  | Hinweis | Strich in `overlay-sub` | „Diktat verworfen“ (Esc) oder „Nichts gehört“ | „Mit Esc abgebrochen“ bzw. „Zu kurz oder zu leise – nichts gesendet“ |
  | Fehler | Strich in `rec` | „Nicht eingefügt“ | kurze Ursache, `rec` als Akzent, z. B. „Admin-Fenster – Text liegt in der Zwischenablage“ |

  Das Overlay verschwindet 1,5 s nach „eingefügt“ (4 s mit „Zwischenablage überschrieben“) und 2,5 s nach einem Hinweis. Ein Fehler bleibt stehen, bis man ihn anklickt oder das nächste Diktat startet; nur dann nimmt das Overlay Klicks an, ohne den Fokus zu nehmen.
- **Besprechungs-Overlay:** Karte in `overlay`, Radius 12 px.
  - Oben ein Punkt in `rec` mit Halo, „Besprechung läuft“, die Dauer in Mono und ein Beenden-Knopf (Symbol Stopp auf `rec`).
  - Darunter eine Pegelzeile je Spur, „Ich“ in `overlay-me` und „Gegenüber“ in `overlay-them`.
  - Die Fußzeile zeigt den Stand des Uploads bzw. einen Hinweis bei einem Gerätewechsel.
  - **Stumm-Warnung:** Liefert eine Spur 3 Minuten nach dem Start keinen Ton oder später 10 Minuten am Stück keinen, steht in der Fußzeile in `rec` „Gegenüber-Spur ohne Ton seit N min – Quelle prüfen“ bzw. „Eigene Spur ohne Ton seit N min – Mikrofon prüfen“ (beide getrennt durch „ · “, wenn beide Spuren schweigen). Sie hat Vorrang vor den anderen Fußzeilentexten und verschwindet, sobald die Spur wieder Ton hat; Beginn und Ende stehen in `client.log`.
- **Einwilligungsdialog „Besprechung starten“:** Karte.
  - Unter der Überschrift der Hinweis „Headset empfohlen – ohne Headset nimmt das Mikrofon auch den Ton des Wiedergabegeräts auf“ (Meta-Schrift, `muted`).
  - Optionales Feld „Titel“ mit dem Hinweis „Leer bleibt der Standardtitel „Besprechung vom …“.“
  - Geräteauswahl für das Besprechungs-Mikrofon (Hinweis „wie Diktat-Mikrofon“) und die Gegenüber-Quelle (Besprechungs-App oder Wiedergabegerät).
  - Checkbox „Echo des Wiedergabegeräts entfernen“ mit dem Hinweis „aus, wenn du ein Headset nutzt“ (Meta-Schrift, `muted`) darunter. Standard an; die Wahl wird für die nächste Besprechung gespeichert (`meeting_echo_cancellation` in `client.json`; eine ältere Datei ohne das Feld gilt als „an“). Sie steht über der Einwilligungs-Checkbox und beeinflusst „Aufnahme starten“ nicht. Aus bekommt der Aufnahme-Helfer `--aec off`.
  - Checkbox „Alle Teilnehmenden sind mit der Aufnahme einverstanden.“
  - Knöpfe: Abbrechen (sekundär) und „Aufnahme starten“ (`rec`, weißer Punkt).
- **Einstellungen:** Karte.
  - Diktat-Hotkey als Tastenkappen (Mono, Innenschatten unten) mit dem Hinweis „halten diktiert · antippen reicht weiter“.
  - „Hotkey ignorieren in“ als Chips mit Entfernen-Knopf und einem gestrichelten Plus-Knopf.
  - Geräteauswahl für das Diktat-Mikrofon.
- **Geräteauswahl:** Feld mit 36 px Höhe, Gerätesymbol, Name und Pfeil nach unten. „Windows-Standard“ steht oben in der Liste.

## Bedienelemente

- **Knöpfe:** 36 px hoch, Radius 8 px.
  - Standard ist ein reiner Symbolknopf (36 × 36) mit `aria-label` und `title` auf Deutsch.
  - Text plus Symbol nur für die eine Hauptaktion einer Fläche (Füllung `primary`) und für Dialogaktionen.
- **Fokus:** 2 px Ring in `primary` mit Abstand.
- **Klickflächen:** mindestens 32 px, in Overlays 32 px für den Beenden-Knopf.
- **Barrierefreiheit:** echte `<button>`, `<a>` und `<input>`-Elemente mit `<label>`. Farbe trägt nie allein Bedeutung, Spuren sind immer zusätzlich beschriftet.

## Sprache

Die Texte duzen und sind knapp und sachlich. Begriffe stehen exakt wie in `CONTEXT.md`: Diktat, Besprechung, Spur, Transkript, Wiedergabegerät usw.
