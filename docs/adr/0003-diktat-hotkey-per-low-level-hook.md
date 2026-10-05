# Diktat-Hotkey per Low-Level-Hook mit Halten und Antippen

Der Diktat-Hotkey (Standard `Ctrl+D`, frei konfigurierbar) läuft über einen Low-Level-Tastaturhook (`WH_KEYBOARD_LL`) statt über `RegisterHotKey`. **Halten ≥ 300 ms** startet ein Diktat, **kurzes Antippen** wird als normales `Ctrl+D` an die Anwendung weitergereicht. Für Anwendungen auf einer Ausnahmeliste greift der Hook gar nicht.

`RegisterHotKey` schluckt die Taste systemweit. `Ctrl+D` ist aber im Browser (Lesezeichen), in VS Code, Excel, Outlook und in Terminals belegt, und STEFAN nutzt `Strg+D` als Push-to-Talk für seinen Sprechmodus. Ein Diktat, das länger als 60 s gehalten wird, läuft nach dem Loslassen weiter, bis zum nächsten Antippen.

## Consequences

Ein angetipptes `Ctrl+D` erreicht die Anwendung um bis zu 300 ms verzögert. Vor dem Einfügen per simuliertem `Ctrl+V` muss der Client warten, bis alle Zusatztasten losgelassen sind. Sonst löst ein noch gehaltenes Ctrl weitere Tastenkürzel aus.
