# VOXA AI Harness

## Purpose

This document defines the execution framework for evolving `VOXA` from a single-process dictation script into a local Windows app with:

- a persistent background agent
- a local dashboard
- structured diagnostics and metrics
- a maintainable module architecture

It is intentionally implementation-facing. Product intent lives in `SPECIFICATION.md`. Concrete engineering sequencing lives in `IMPLEMENTATION.md` and `TODO.md`.

## North Star

`VOXA` should feel like a local desktop utility, not a script:

- always available after login
- privacy-first and fully offline
- low-latency dictation into developer tools
- observable when things fail
- configurable without editing source files

## Constraints

- Windows-first
- local-only runtime
- no cloud dependency
- faster-whisper/CTranslate2 is the default transcription backend; whisper.cpp remains a legacy fallback
- input injection must work in user session context
- the app must remain useful even if direct paste injection is unreliable

## Operating Principles

### 1. User-Session Agent, Not Classic Windows Service

Global hotkeys, clipboard access, focus restoration, and text injection are user-session concerns. For V1/V2, `VOXA` runs as a user agent with optional autostart at login.

Do not implement a Session-0 Windows Service as the primary runtime for dictation controls.

### 2. Core First, UI Second

The engine must be independently testable:

- audio capture
- transcription orchestration
- session lifecycle
- persistence
- diagnostics
- injection fallback strategy

The dashboard consumes this engine through an API. It does not own business logic.

### 3. Persistence Is Mandatory

If the system cannot answer:

- what happened
- when it happened
- how long it took
- what failed

then diagnostics will remain guesswork. Session and event persistence are required for the app phase.

### 4. Fallbacks Are Product Features

Input injection is not a single-path feature. `VOXA` must explicitly support:

- clipboard update
- paste shortcut injection
- direct unicode typing
- structured diagnostics when none of the above works

### 5. Local API as Contract

The dashboard, future tray app, tests, and operational tooling should converge on one local contract:

- `127.0.0.1` only
- versioned HTTP API
- live event stream for status changes

## Delivery Model

Work is organized into distinct harness tracks.

### Track A: Product Runtime

Goal:

- stable dictation engine
- session persistence
- local API
- user-session agent lifecycle

Output:

- `app/core/*`
- `app/services/*`
- `app/api/*`
- `app/db/*`

### Track B: Operator Experience

Goal:

- dashboard
- diagnostics surfaces
- configuration UI
- status and metrics visibility

Output:

- `app/ui/*`
- templates/static assets
- health and diagnostics pages

### Track C: Reliability

Goal:

- robust process control
- telemetry on injection failures
- safer shutdown behavior
- confidence through tests

Output:

- unit and integration tests
- fixture-driven process stubs
- structured event logging

### Track D: Packaging

Goal:

- repeatable local setup
- background startup
- production-like local operation

Output:

- `pyproject.toml`
- startup entrypoints
- optional autostart helper
- optional packaging path

## Decision Rules

Prefer a change if it:

- reduces runtime ambiguity
- removes hardcoded behavior
- increases observability
- separates side effects from orchestration
- supports local-first operation

Avoid a change if it:

- couples UI directly to low-level process code
- introduces cloud assumptions
- hides failure conditions behind “best effort” behavior
- makes the agent dependent on admin privileges without strong justification

## Target Architecture

```text
VOXA
├─ app/
│  ├─ api/
│  ├─ core/
│  ├─ db/
│  ├─ diagnostics/
│  ├─ services/
│  └─ ui/
├─ docs/
├─ tests/
│  ├─ unit/
│  ├─ integration/
│  └─ e2e/
└─ scripts/
```

## Core Domain Components

- `AudioCaptureService`
- `TranscriptionService`
- `InjectionService`
- `SessionService`
- `MetricsService`
- `DiagnosticsService`
- `AgentService`
- `ConfigService`

Each service should own a narrow responsibility and exchange typed objects rather than loose dictionaries where possible.

## State Model

The agent should model explicit states:

- `idle`
- `recording`
- `stopping`
- `transcribing`
- `injecting`
- `error`

Transitions must emit structured events.

## Event Model

Every important action should emit an event with:

- `event_id`
- `session_id` optional
- `type`
- `timestamp`
- `severity`
- `payload`

Examples:

- `recording.started`
- `recording.stopped`
- `transcription.completed`
- `injection.paste_failed`
- `injection.unicode_fallback_used`
- `diagnostics.focus_target_changed`

## Testing Strategy

### Unit Tests

Validate:

- parsing
- state transitions
- config resolution
- fallback selection
- event emission

### Integration Tests

Validate:

- API routes
- database persistence
- agent lifecycle
- subprocess orchestration with stubs

### End-to-End Tests

Validate:

- local startup flow
- hotkey loop behavior where practical
- dashboard availability
- session creation and retrieval

## Observability Requirements

At minimum the system must record:

- session start time
- session stop time
- transcription duration
- target application/window metadata
- injection strategy used
- success/failure outcome
- error details

## Security and Privacy

- listen only on `127.0.0.1`
- no telemetry egress by default
- no audio upload
- local storage only
- configurable retention for transcripts and session logs

## Exit Criteria For “App” Phase

The script phase is considered superseded when:

1. the agent can run persistently in user context
2. the dashboard can show status, sessions, and diagnostics
3. sessions are stored in SQLite
4. configuration is editable without source changes
5. failures are inspectable after the fact

## Change Management

Any major change should update:

- `SPECIFICATION.md` if product behavior changes
- `IMPLEMENTATION.md` if architecture or sequencing changes
- `TODO.md` if work items move or are added
