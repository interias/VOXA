# VOXA Implementation Plan

## Strategy

The current monolithic `dictate.py` should not be expanded indefinitely. The implementation path is a controlled refactor into an app-shaped architecture while preserving a working dictation path at every step.

## Implementation Principles

- keep a working hotkey path throughout refactoring
- isolate side effects behind service boundaries
- move persistence in before UI complexity
- prefer boring infrastructure over unnecessary framework sprawl
- add diagnostics before polishing secondary UX

## Recommended Stack

### Backend

- Python 3.12+
- FastAPI
- Uvicorn
- SQLite
- standard library where practical

### Frontend

Preferred V1:

- server-rendered HTML via Jinja2
- HTMX for partial updates
- Chart.js for lightweight metrics visualizations

This keeps build complexity low and avoids a Node/Vite toolchain for the first app iteration.

## Proposed Repository Structure

```text
VOXA/
├─ app/
│  ├─ api/
│  ├─ core/
│  ├─ db/
│  ├─ diagnostics/
│  ├─ services/
│  ├─ ui/
│  │  ├─ static/
│  │  └─ templates/
│  └─ main.py
├─ docs/
├─ scripts/
├─ tests/
│  ├─ unit/
│  ├─ integration/
│  └─ e2e/
├─ pyproject.toml
└─ README.md
```

## Migration Phases

### Phase 0: Baseline Preservation

Keep the current working script path intact while introducing structure around it.

Deliverables:

- preserve `dictate.py` behavior
- stabilize `.env` config
- keep tests green

### Phase 1: Core Extraction

Extract the existing logic into modules:

- `audio.py`
- `transcription.py`
- `injection.py`
- `config.py`
- `runtime.py`

Deliverables:

- no dashboard yet
- no API yet
- improved unit testability

### Phase 2: Persistence

Introduce SQLite and domain models.

Deliverables:

- `sessions` table
- `events` table
- repository layer
- session lifecycle recording

### Phase 3: Agent Service

Wrap the orchestration into a long-running user-session agent.

Deliverables:

- start/stop/status lifecycle
- PID/lock handling
- health checks
- structured logging

### Phase 4: Local API

Expose the agent state and persisted data through FastAPI.

Deliverables:

- `/api/health`
- `/api/status`
- `/api/sessions`
- `/api/config`
- `/api/metrics/summary`

### Phase 5: Dashboard

Build the first operational UI.

Deliverables:

- Overview page
- Sessions page
- Metrics page
- Diagnostics page
- Settings page

### Phase 6: Reliability Hardening

Make injection and diagnostics operationally useful.

Deliverables:

- target window metadata capture
- injection strategy tracing
- failure classifications
- fallback rates

### Phase 7: Packaging and Startup

Deliverables:

- `pythonw` or background launcher
- login autostart helper
- basic installation/setup instructions

## Domain Modules

### `app/core/config.py`

Responsibilities:

- `.env` loading
- environment overrides
- validation
- typed settings object

### `app/core/audio.py`

Responsibilities:

- microphone enumeration
- ffmpeg process launch/stop
- capture artifact handling

### `app/core/transcription.py`

Responsibilities:

- whisper invocation
- output normalization
- latency measurement

### `app/core/injection.py`

Responsibilities:

- clipboard updates
- paste shortcut injection
- unicode typing fallback
- target window activation

### `app/services/session_service.py`

Responsibilities:

- start/stop session lifecycle
- event emission
- persistence of outcomes

### `app/services/agent_service.py`

Responsibilities:

- long-running runtime state
- current status snapshot
- start/stop/cancel orchestration

### `app/services/metrics_service.py`

Responsibilities:

- aggregate metrics
- daily summaries
- latency and success calculations

### `app/diagnostics/health.py`

Responsibilities:

- binary and config checks
- device validation
- runtime readiness checks

## Data Model Sketch

### `sessions`

- `id`
- `started_at`
- `stopped_at`
- `transcribed_at`
- `status`
- `recording_duration_ms`
- `transcription_duration_ms`
- `end_to_end_duration_ms`
- `input_device`
- `language`
- `model_name`
- `injection_mode`
- `target_app`
- `target_window_title`
- `text`
- `char_count`
- `word_count`
- `error_message`

### `events`

- `id`
- `session_id`
- `type`
- `severity`
- `created_at`
- `payload_json`

### `config`

- `key`
- `value`
- `updated_at`

## Testing Plan

### Unit

- config parsing
- fallback routing
- session state transitions
- text normalization

### Integration

- API routes against temporary SQLite
- repository and service layer composition
- subprocess stubs for ffmpeg/whisper

### End-to-End

- agent boot
- health route
- session creation
- dashboard rendering smoke test

## Modern Best Practices To Apply

- use typed models and explicit DTOs
- use dependency injection at service boundaries
- keep subprocess calls wrapped behind narrow interfaces
- centralize configuration loading and validation
- do not let UI code import low-level subprocess logic directly
- treat diagnostics and metrics as first-class product features
- keep API versionable from the start

## Recommended First Build Slice

The most valuable first app slice is:

1. extract core modules
2. add SQLite session/event persistence
3. add FastAPI health/status/sessions/config endpoints
4. add Overview + Sessions dashboard

This yields a usable app foundation without overcommitting to frontend complexity too early.
