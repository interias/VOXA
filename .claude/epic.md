---
forge: gitea
api: http://mb-vsv-cast:3003/api/v1/repos/Breuckmann/VOXA
push_remote: origin
forbidden_remotes: [github]
ready_label: ready-for-agent
skip_labels: [needs-triage, needs-info, wontfix]
epic_label: epic
dependency_source: [api, body]
acceptance_section: "## Abnahmekriterien"
verification_section: "## Verifikationsweg"
modules_section: "## Betroffene Module"
glossary: CONTEXT.md
adr_dir: docs/adr
read_all_adrs: true
test_commands: ['.venv\Scripts\python -m pytest']
link_dirs: [.venv]
isolation: none-needed
exclusive_paths: [requirements*.txt, compose*.yml, docker/]
commit_language: en
worktree_root: ../VOXA-worktrees
---
# /epic-Adapter für VOXA

| Schlüssel | Wert |
|---|---|
| forge | `gitea` (`http://mb-vsv-cast:3003/Breuckmann/VOXA`) |
| push_remote | `origin` |
| forbidden_remotes | `github` |
| issue_form | aus der Form abgeleitet (Kinder → `tickets`, sieben Abschnitte → `spec`) |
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
| exclusive_paths | `requirements*.txt`, `compose*.yml`, `docker/` |
| commit_language | `en` |
| no_access | echter Hotkey, echtes Mikrofon und Systemaudio, Einfügen in fremde Anwendungen, GPU-Engine in WSL2 — Pakete, die das brauchen, liefern unter `## Verifikationsweg` einen manuellen Prüfablauf für den Nutzer |

## Projektregeln

- Begriffe exakt nach `CONTEXT.md`.
- Tests laufen ohne GPU gegen eine Fake-Engine; keine echten Aufnahmen als Testdaten, nur synthetische Fixtures.
- Commit an jedem Checkpoint, Pushen nur mit ausdrücklicher Freigabe des Nutzers.
- `isolation: none-needed`: Die Tests schreiben nur in pytest-`tmp_path` und nutzen keinen geteilten Dienst; parallele Pakete teilen sich nichts.
- `link_dirs: [.venv]`: Jeder Worktree nutzt die `.venv` des Hauptverzeichnisses als Junction; ein Paket, das `requirements*.txt` ändert, ist per `Up` nicht rüstbar.
