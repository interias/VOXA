# VOXA TODO

## Priority Legend

- `P0`: required to unlock the app architecture
- `P1`: high-value delivery for V1
- `P2`: useful enhancement
- `P3`: later or optional

## P0 Architecture Foundation

- [ ] Create `pyproject.toml` and define the app package layout
- [ ] Introduce `app/` package and move runtime logic out of monolithic `dictate.py`
- [ ] Add typed config model with validation
- [ ] Extract audio capture service
- [ ] Extract transcription service
- [ ] Extract injection service
- [ ] Extract agent/session orchestration service
- [ ] Preserve existing CLI entrypoint behavior during refactor

## P0 Persistence and Diagnostics

- [ ] Add SQLite database bootstrap
- [ ] Add `sessions` schema
- [ ] Add `events` schema
- [ ] Persist session lifecycle data
- [ ] Persist structured runtime events
- [ ] Add health diagnostics service for ffmpeg/whisper/device checks

## P1 Local API

- [ ] Add FastAPI application bootstrap
- [ ] Add `GET /api/health`
- [ ] Add `GET /api/status`
- [ ] Add `GET /api/config`
- [ ] Add `PUT /api/config`
- [ ] Add `GET /api/sessions`
- [ ] Add `GET /api/sessions/{id}`
- [ ] Add `GET /api/metrics/summary`
- [ ] Add recording control endpoints
- [ ] Add live status/event stream

## P1 Dashboard

- [ ] Add dashboard shell layout
- [ ] Add Overview page
- [ ] Add Sessions page
- [ ] Add Metrics page
- [ ] Add Diagnostics page
- [ ] Add Settings page
- [ ] Add transcript preview and recent error widgets

## P1 Reliability

- [ ] Capture target process/window metadata before recording starts
- [ ] Persist injection method actually used per session
- [ ] Log paste failures and unicode typing fallback usage
- [ ] Add stale runtime cleanup at agent startup
- [ ] Add structured log file for operational debugging

## P1 Testing

- [ ] Split tests into `unit`, `integration`, and `e2e`
- [ ] Add database-backed integration tests
- [ ] Add API route tests
- [ ] Add service-level lifecycle tests
- [ ] Add smoke test for dashboard rendering

## P2 Runtime Experience

- [ ] Add tray icon or lightweight background launcher
- [ ] Add optional autostart on user login
- [ ] Add sound profile configuration
- [ ] Add hotkey configuration through settings UI
- [ ] Add transcript retention settings

## P2 Metrics

- [ ] Track sessions per day/week
- [ ] Track average recording duration
- [ ] Track average transcription duration
- [ ] Track end-to-end latency
- [ ] Track injection success and fallback rates
- [ ] Track most common error classes

## P3 Packaging

- [ ] Add Windows-friendly startup wrapper for background mode
- [ ] Evaluate packaging path for internal distribution
- [ ] Add one-command local bootstrap script
- [ ] Document autostart setup

## Current Recommendation

Execute in this order:

1. app package layout
2. config/core extraction
3. persistence
4. agent lifecycle
5. local API
6. dashboard overview and sessions
7. diagnostics and metrics hardening
