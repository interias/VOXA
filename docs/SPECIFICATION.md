# VOXA Specification

## Product Summary

`VOXA` is a local, privacy-first voice input application for Windows. It captures speech, transcribes it offline with faster-whisper/CTranslate2, and inserts text into local applications through a persistent user-session agent.

## Problem Statement

The current script-based workflow is useful but limited:

- no persistent runtime model
- no operator-facing dashboard
- limited diagnostics after failures
- no durable session history
- configuration is still too file-centric

The app version must preserve the existing local-first behavior while becoming operationally manageable.

## Product Goals

- make dictation available as an always-ready background tool
- provide visibility into system status and recent usage
- make failures diagnosable without code inspection
- preserve offline, privacy-first operation
- support developer workflows, especially VS Code

## Non-Goals

- cloud transcription
- account system
- remote multi-user access
- enterprise central management in V1
- mobile support

## Primary Users

- developers using VS Code
- power users on Windows
- privacy-sensitive internal users who want offline dictation

## User Stories

### Core Operation

- As a user, I want to press a global hotkey to start dictation.
- As a user, I want to press the same hotkey again to stop dictation and receive text in the active application.
- As a user, I want audible feedback for start, stop, success, and failure states.

### Reliability

- As a user, I want the app to recover cleanly if a previous recording crashed.
- As a user, I want the app to choose a sensible text insertion fallback when paste does not work.
- As a user, I want to see why insertion failed if no fallback succeeds.

### Observability

- As a user, I want to see recent dictation sessions and their outcomes.
- As a user, I want to understand how long recording and transcription took.
- As a user, I want to know which microphone, model, and injection strategy were used.
- As a user, I want to upload a local MP4 or video file and transcribe its audio track in the webapp.
- As a user, I want to see progress while a long transcription job is running.

### Configuration

- As a user, I want to configure the microphone, model, hotkey, and language without changing source files.
- As a user, I want the configuration to survive restarts.

## Functional Requirements

### FR-1 Agent Runtime

The system shall provide a persistent user-session agent that can be started manually and optionally on login.

### FR-2 Global Hotkey

The system shall support a configurable global hotkey.

Default for the current product iteration:

- `Ctrl + Shift + Space`

### FR-3 Recording

The system shall:

- detect the configured input device
- start a local recording session
- stop the session cleanly
- store the resulting audio artifact for transcription

### FR-4 Offline Transcription

The system shall:

- call faster-whisper/CTranslate2 locally
- support a configurable transcription model
- support a configurable transcription language
- persist the normalized transcript

### FR-4b Media Import Transcription

The system shall:

- accept local MP4 and other common container formats in the webapp
- allow selecting the audio stream index to transcribe
- extract audio into normalized chunks before transcription
- process long files in the background without blocking the dashboard
- persist job status, partial progress, and the final transcript
- expose live progress updates to the dashboard

### FR-5 Text Injection

The system shall support multiple injection strategies:

- clipboard update only
- paste shortcut injection
- direct unicode typing fallback

### FR-6 Dashboard

The system shall provide a local dashboard with:

- current status
- active configuration
- recent sessions
- metrics summary
- diagnostics summary
- transcription upload and job progress

### FR-7 Session Persistence

The system shall persist session records locally.

Each session record shall include at least:

- timestamps
- status
- transcript text
- duration metrics
- injection strategy
- target application metadata
- error information if relevant

### FR-8 Diagnostics

The system shall expose diagnostics for:

- ffmpeg availability
- whisper binary/model availability
- microphone selection
- latest injection outcome
- active window targeting metadata where possible

## Non-Functional Requirements

### NFR-1 Privacy

All processing shall run locally by default.

### NFR-2 Performance

The perceived latency from stop action to available transcript should be low enough for normal note-taking and developer dictation workflows.

### NFR-3 Maintainability

Business logic shall be split into focused modules with tests.

### NFR-4 Observability

Important state transitions and failures shall be inspectable after the fact.

### NFR-5 Resilience

The app shall recover from stale runtime state such as leftover PID files or interrupted recordings.

## Dashboard Requirements

### Overview

- agent status
- selected microphone
- selected model
- hotkey
- most recent transcript preview
- last error summary

### Sessions

- chronological list of dictation sessions
- filtering by status and date
- transcript preview
- duration and outcome metadata

### Metrics

- sessions today
- sessions this week
- average recording duration
- average transcription duration
- success rate
- fallback injection rate

### Diagnostics

- binary presence checks
- config validation
- target window metadata
- recent event trail

### Settings

- microphone
- model
- language
- hotkey
- sound profile
- injection preference
- retention settings

## API Requirements

The app shall expose a local-only HTTP API on `127.0.0.1`.

Initial endpoints:

- `GET /api/health`
- `GET /api/status`
- `GET /api/config`
- `PUT /api/config`
- `GET /api/sessions`
- `GET /api/sessions/{id}`
- `GET /api/metrics/summary`
- `GET /api/diagnostics`
- `POST /api/recording/start`
- `POST /api/recording/stop`
- `POST /api/recording/cancel`
- `GET /api/transcriptions`
- `GET /api/transcriptions/{id}`
- `POST /api/transcriptions`
- `POST /api/transcriptions/{id}/cancel`
- `GET /api/transcriptions/events`

Current live updates:

- `GET /api/transcriptions/events`

## Data Requirements

Local persistence shall use SQLite for V1 unless a strong reason emerges to change.

Required entities:

- `sessions`
- `events`
- `config`
- `transcription_jobs`

Optional later:

- `daily_metrics`
- `diagnostic_snapshots`

## Acceptance Criteria For V1 App

V1 is complete when:

1. the user can run a persistent local agent
2. the dashboard is available locally
3. sessions are stored and viewable
4. diagnostics are visible without reading logs manually
5. configuration is editable outside the source code
6. the existing offline transcription workflow remains intact
7. long-form MP4 uploads can be transcribed in the webapp with visible progress
