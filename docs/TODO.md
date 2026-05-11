# VOXA TODO

## Priority Legend

- `P0`: required to unlock the app architecture
- `P1`: high-value delivery for V1
- `P2`: useful enhancement
- `P3`: later or optional

## P0 Architecture Foundation

- [ ] Create `pyproject.toml` and define the app package layout
- [x] Introduce `app/` package and move runtime logic out of monolithic `dictate.py`
- [x] Add typed config model with validation
- [x] Extract audio capture service
- [x] Extract transcription service
- [x] Extract injection service
- [x] Extract agent/session orchestration service
- [x] Preserve existing CLI entrypoint behavior during refactor

## P0 Persistence and Diagnostics

- [x] Add SQLite database bootstrap
- [x] Add `sessions` schema
- [x] Add `events` schema
- [x] Persist session lifecycle data
- [x] Persist structured runtime events
- [x] Add health diagnostics service for ffmpeg/whisper/device checks

## P1 Local API

- [x] Add FastAPI application bootstrap
- [x] Add `GET /api/health`
- [x] Add `GET /api/status`
- [x] Add `GET /api/config`
- [x] Add `PUT /api/config`
- [x] Add `GET /api/sessions`
- [x] Add `GET /api/sessions/{id}`
- [x] Add `GET /api/metrics/summary`
- [x] Add recording control endpoints
- [x] Add live status/event stream
- [x] Add MP4 transcription endpoints
- [x] Add Server-Sent Events for transcription progress

## P1 Dashboard

- [x] Add dashboard shell layout
- [x] Add Overview page
- [x] Add Sessions page
- [x] Add Metrics page
- [x] Add Diagnostics page
- [x] Add Settings page
- [x] Add transcript preview and recent error widgets
- [x] Add transcription upload and progress UI
- [x] Add transcription job list and abort action

## P1 Reliability

- [ ] Capture target process/window metadata before recording starts
- [ ] Persist injection method actually used per session
- [ ] Log paste failures and unicode typing fallback usage
- [ ] Add stale runtime cleanup at agent startup
- [ ] Add structured log file for operational debugging

## P1 Testing

- [ ] Split tests into `unit`, `integration`, and `e2e`
- [x] Add database-backed integration tests
- [x] Add API route tests
- [x] Add service-level lifecycle tests
- [x] Add smoke test for dashboard rendering
- [x] Add transcription job service tests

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

## P2 Media Import

- [x] Add MP4 upload transcription workflow
- [x] Add chunked long-form processing
- [x] Add audio stream selection in the dashboard
- [x] Add live progress updates in the dashboard
- [ ] Add upload size validation and clearer user-facing error messages
- [ ] Add resumable import jobs for interrupted long files

## P3 Packaging

- [ ] Add Windows-friendly startup wrapper for background mode
- [ ] Evaluate packaging path for internal distribution
- [x] Add one-command local bootstrap script
- [ ] Document autostart setup

## Current Recommendation

Execute in this order:

1. robustness for media imports
2. packaging and autostart
3. cleanup of runtime warnings and lifecycle polish
4. diagnostics and metrics hardening
