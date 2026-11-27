# VOXA

Lokale Spracherfassung: gesprochene Sprache wird zu Text, entweder direkt an der Cursorposition oder als Protokoll einer Besprechung.

## Language

**Diktat**:
Kurze Aufnahme vom Mikrofon, deren Text sofort an der aktuellen Cursorposition eingefügt wird. Erzeugt kein Dokument.
_Avoid_: Dictation-Session, Recording

**Besprechung**:
Längere Aufnahme eines Gesprächs aus zwei Spuren (eigene Stimme und Gegenüber), aus der ein Transkript und ein Protokoll entstehen.
_Avoid_: Meeting, Gespräch, Aufzeichnung

**Spur**:
Eine Audioquelle einer Besprechung: die **Eigene Spur** (Mikrofon), die **Gegenüber-Spur** (Systemaudio des Rechners) oder die **Gemischte Spur** (eine hochgeladene Aufnahme ohne Trennung nach Sprechern).
_Avoid_: Kanal, Stream

**Diktat-Mikrofon**:
Das Eingabegerät, aus dem ein **Diktat** aufgenommen wird.

**Besprechungs-Mikrofon**:
Das Eingabegerät der **Eigenen Spur**. Standardmäßig dasselbe wie das **Diktat-Mikrofon**.

**Wiedergabegerät**:
Ein Ausgabegerät, dessen gesamter Ton die **Gegenüber-Spur** bilden kann.
_Avoid_: Loopback, Lautsprecher

**Besprechungs-App**:
Eine Anwendung wie Teams oder Zoom, deren Ton allein die **Gegenüber-Spur** bilden kann, unabhängig vom **Wiedergabegerät** und ohne andere Systemtöne.

**Echounterdrückung**:
Das Entfernen des Tons des **Wiedergabegeräts** aus der **Eigenen Spur**, mit der **Gegenüber-Spur** als Referenz. Läuft im Aufnahme-Helfer, ist im Einwilligungsdialog abschaltbar (Standard an) und ersetzt nicht die Erkennung doppelter Ich-Segmente im **Transkript**.

**Windows-Standard**:
Die Geräteauswahl, die immer dem aktuell in Windows eingestellten Standardgerät folgt; zugleich das Ausweichgerät, wenn ein gewähltes Gerät fehlt.

**Transkript**:
Der vollständige, wörtliche Text einer Besprechung mit Zeitstempeln und Zuordnung zu einer Spur.

**Unsicheres Segment**:
Ein Segment des **Transkripts**, das die Erkennung vermutlich erfunden hat: eine Schleife gleicher Texte, ein Text, der sich selbst wiederholt, ein Text ohne erkannte Sprache oder ein Segment, das erst nach dem Ende seines Abschnitts beginnt. Wird beim Lesen erkannt, gespeichert bleibt es; die Web-UI blendet es standardmäßig aus.
_Avoid_: Halluzination, Fehlsegment

**Äußerung**:
Aufeinanderfolgende sichtbare Segmente einer **Spur**, die ohne nennenswerte Pause und ohne Wortwechsel der anderen Spur zusammengehören; sie sind die Einheit der Anzeige, des Kopierens und des Downloads. Das Transkript in der API besteht weiter aus Segmenten.
_Avoid_: Absatz, Redebeitrag

**Stumm-Warnung**:
Der Hinweis im Besprechungs-Overlay, dass eine **Spur** während der Aufnahme keinen Ton liefert (3 Minuten nach dem Start ohne Ton, später 10 Minuten am Stück).

**Protokoll**:
Die strukturierte Zusammenfassung einer Besprechung, abgeleitet aus dem Transkript.
_Avoid_: Summary, Zusammenfassung, Minutes

**Einwilligungsbestätigung**:
Die Bestätigung des Benutzers beim Start einer Besprechung, dass alle Teilnehmenden mit der Aufnahme einverstanden sind.

**Diktat-Hotkey**:
Die frei konfigurierbare Tastenkombination, die ein Diktat startet und beendet (Standard Strg+D, gespeichert als `Ctrl+D`).

## Relationships

- Ein **Diktat** wird nie zu einer **Besprechung** und erzeugt kein **Protokoll**
- Eine aufgenommene **Besprechung** hat genau eine **Eigene Spur** und genau eine **Gegenüber-Spur**; eine hochgeladene **Besprechung** hat genau eine **Gemischte Spur**
- Eine **Besprechung** erzeugt genau ein **Transkript**; aus dem **Transkript** kann ein **Protokoll** entstehen
- Die **Gegenüber-Spur** stammt entweder von einer **Besprechungs-App** oder von einem **Wiedergabegerät**; gewählt wird beim Start der **Besprechung**
- Eine aufgenommene **Besprechung** beginnt erst nach der **Einwilligungsbestätigung**
- Das Audio einer **Besprechung** bleibt nach dem fertigen **Transkript** bis zum Ende der Aufbewahrungsfrist erhalten (Standard 7 Tage, `0` = sofort); danach löscht die Engine es. Löschen und Verwerfen der **Besprechung** entfernen es sofort
- Solange das Audio aufbewahrt ist, lässt sich eine **Besprechung** neu transkribieren; das bisherige **Transkript** gilt, bis das neue fertig ist
- Ein **unsicheres Segment** gehört zu einer **Spur** der **Besprechung**; eine **Äußerung** besteht aus Segmenten derselben **Spur**

## Example dialogue

> **Dev:** "Wenn jemand im Teams-Call spricht, landet das in der **Eigenen Spur**?"
> **Domain expert:** "Nein, alles aus dem Lautsprecher ist die **Gegenüber-Spur**. Die **Eigene Spur** ist nur mein Mikrofon."

## Flagged ambiguities

- „Meeting“, „Gespräch“ und „Aufzeichnung“ wurden synonym verwendet. Aufgelöst: Der kanonische Begriff ist **Besprechung**.
- Die Sprechertrennung innerhalb der **Gegenüber-Spur** (mehrere Gesprächspartner) ist bewusst nicht Teil des Modells.
