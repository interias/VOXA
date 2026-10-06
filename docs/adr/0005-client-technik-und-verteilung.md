# Client bleibt Python mit C#-Helfer, Verteilung ohne fertige Binaries

Der Client bleibt in Python, die Besprechung nimmt weiter der C#-Helfer `VoxaCapture.exe` auf (ADR 0004). Ein Umbau auf C# bringt den Nutzern nichts: Der Python-Client ist durch seine Tests abgesichert, und der Helfer läuft auf dem .NET Framework 4.8 aus Windows ohne SDK. Neu bewertet wird im Server-Epic, wenn die Python-Installation auf jedem Rechner stört. Dann wird zuerst ein gebündeltes Python geprüft, statt den Client neu zu schreiben.

`install-voxa.ps1` baut `VoxaCapture.exe` auf jedem Rechner mit dem `csc.exe` des .NET Framework. Es wird keine EXE heruntergeladen, also trägt sie kein Mark-of-the-Web, und SmartScreen warnt nicht. Die Heuristik eines Virenscanners kann trotzdem anschlagen. Eine Signatur oder eine Freigabe per Pfad oder Hash durch die IT wird erst nötig, wenn fertig gebaute Binaries verteilt werden.

## Gegenüber-Spur beim Start

Läuft Teams (neu oder klassisch), ist es als Besprechungs-App vorgewählt. Zoom wird angeboten, aber nicht vorgewählt. Sonst ist das zuletzt gewählte Wiedergabegerät vorgewählt, beim ersten Mal der Windows-Standard. Falls der manuelle Teams-Test aus PR #17 durchfällt, wird das Wiedergabegerät zum Standard. Durchfallen heißt, dass Process Loopback den Teams-Prozessbaum nicht vollständig erfasst.

## Server- und Mehrbenutzerbetrieb

Die Engine läuft vorerst nur auf `127.0.0.1`. Für einen Server fehlen noch eine Anmeldung (bis dahin nur hinter einem Reverse-Proxy mit Anmeldung) und TLS. Außerdem braucht jede Person eine eigene `user_id`, heute ist sie fest `local`. Images und Requirements müssen gepinnt werden, und die IT muss die Einrichtung übernehmen. Ein eigenes Epic entsteht erst, wenn der Umzug ansteht.

## Considered Options

- **Ganzer Client in C#:** verworfen (siehe oben). Er würde einen getesteten Client ersetzen, ohne dass die Nutzer etwas davon haben.
- **Fertig gebaute, signierte `VoxaCapture.exe` verteilen:** zurückgestellt, solange jeder Rechner selbst baut. Sie bräuchte ein Zertifikat oder eine Freigabe durch die IT.

## Fragen außerhalb des Codes

- Freigabe oder Signatur durch die IT, sobald Binaries verteilt werden.
- Ausgang des Teams-Tests aus PR #17.
- Zeitpunkt des Umzugs auf einen Server.

Diese Fragen stehen hier und in der Checkliste von PR #17, nicht als Tickets.

## Consequences

Jeder Rechner braucht Python 3.12 oder neuer. `install-voxa.ps1` prüft das, installiert Python aber nicht. Wer Zoom nutzt, wählt es beim Start selbst aus.
