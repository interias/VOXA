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

**Windows-Standard**:
Die Geräteauswahl, die immer dem aktuell in Windows eingestellten Standardgerät folgt; zugleich das Ausweichgerät, wenn ein gewähltes Gerät fehlt.

**Transkript**:
Der vollständige, wörtliche Text einer Besprechung mit Zeitstempeln und Zuordnung zu einer Spur.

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
- Das Audio einer **Besprechung** wird gelöscht, sobald ihr **Transkript** fertig ist

## Example dialogue

> **Dev:** "Wenn jemand im Teams-Call spricht, landet das in der **Eigenen Spur**?"
> **Domain expert:** "Nein, alles aus dem Lautsprecher ist die **Gegenüber-Spur**. Die **Eigene Spur** ist nur mein Mikrofon."

## Flagged ambiguities

- „Meeting“, „Gespräch“ und „Aufzeichnung“ wurden synonym verwendet. Aufgelöst: Der kanonische Begriff ist **Besprechung**.
- Die Sprechertrennung innerhalb der **Gegenüber-Spur** (mehrere Gesprächspartner) ist bewusst nicht Teil des Modells.
