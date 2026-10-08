# /epic-Adapter für VOXA

| Schlüssel | Wert |
|---|---|
| forge | `gitea` (`http://mb-vsv-cast:3003/Breuckmann/VOXA`) |
| push_remote | `origin` |
| forbidden_remotes | `github` |
| issue_form | `tickets` |
| ready_label | `ready-for-agent` |
| skip_labels | `needs-triage`, `needs-info`, `wontfix` |
| epic_label | `epic` |
| dependency_source | `api`, `body` (Aufgabenliste `## Kinder` im Epic, Zeilen `Blocked by #n` in Kindern) |
| acceptance_section | `## Abnahmekriterien` |
| verification_section | `## Verifikationsweg` |
| modules_section | `## Betroffene Module` |
| glossary | `CONTEXT.md` |
| adr_dir | `docs/adr` |
| read_all_adrs | `true` |
| test_commands | `.venv\Scripts\python -m pytest` |
| env_files | `.env` |
| exclusive_paths | `requirements*.txt`, `compose*.yml`, `docker/` |
| commit_language | `en` |
| no_access | echter Hotkey, echtes Mikrofon und Systemaudio, Einfügen in fremde Anwendungen, GPU-Engine in WSL2 — Pakete, die das brauchen, liefern unter `## Verifikationsweg` einen manuellen Prüfablauf für den Nutzer |

## Projektregeln

- Begriffe exakt nach `CONTEXT.md`.
- Tests laufen ohne GPU gegen eine Fake-Engine; keine echten Aufnahmen als Testdaten, nur synthetische Fixtures.
- Commit an jedem Checkpoint, Pushen nur mit ausdrücklicher Freigabe des Nutzers.
