from __future__ import annotations

import threading
import time
import types
from dataclasses import replace

import pytest

from app.core.config import DictationConfig
from app.db.database import initialize_database, open_database
from app.db.repository import EventRepository, SessionRepository
from app.services import AgentService


def make_config(tmp_path):
    return DictationConfig(
        work_dir=tmp_path,
        raw_recording_file=tmp_path / "recording.raw",
        recording_file=tmp_path / "recording.wav",
        pid_file=tmp_path / "ffmpeg.pid",
        transcript_file=tmp_path / "transcript.txt",
        whisper_exe=tmp_path / "whisper-cli.exe",
        model_file=tmp_path / "ggml-base.bin",
        audio_device="Mic",
        language="de",
        ffmpeg_exe="ffmpeg",
    )


def test_agent_service_tracks_start_stop_state(tmp_path):
    config = make_config(tmp_path)
    calls = []

    service = AgentService(
        config,
        paste_after_transcription=False,
        process_starter=lambda _config: calls.append("start") or object(),
        process_stopper=lambda _process, _config: calls.append("stop"),
        transcriber=lambda _config, update_clipboard=True, clipboard_setter=None: calls.append(
            ("transcribe", update_clipboard, clipboard_setter is not None)
        ) or "Hallo Welt",
        sound_player=lambda event: calls.append(("sound", event)),
        target_window_getter=lambda: 777,
        time_sleep=lambda seconds: calls.append(("sleep", seconds)),
        session_id_factory=lambda: "session-1",
    )

    assert service.start().state == "idle"
    assert service.toggle() == "started"
    assert service.snapshot().state == "recording"
    assert service.snapshot().session_id == "session-1"
    assert service.snapshot().target_hwnd == 777

    calls.clear()
    assert service.toggle() == "Hallo Welt"
    assert service.snapshot().state == "idle"
    assert service.snapshot().session_id is None
    assert calls == [
        "stop",
        ("sound", "stop"),
        ("sound", "transcribing"),
        ("transcribe", False, True),
        ("sound", "done"),
    ]


def test_agent_service_can_restart_after_recorder_stop_failure(tmp_path):
    config = make_config(tmp_path)
    starts = []

    service = AgentService(
        config,
        paste_after_transcription=False,
        process_starter=lambda _config: starts.append("start") or object(),
        process_stopper=lambda _process, _config: (_ for _ in ()).throw(
            RuntimeError("stop failed")
        ),
        sound_player=lambda _event: None,
        target_window_getter=lambda: 777,
        session_id_factory=lambda: f"session-{len(starts)}",
    )

    service.toggle()
    with pytest.raises(RuntimeError, match="stop failed"):
        service.toggle()

    assert service.snapshot().state == "error"
    assert service.toggle() == "started"
    assert starts == ["start", "start"]


def test_agent_service_shows_overlay_only_while_recording(tmp_path):
    config = make_config(tmp_path)
    calls = []

    class FakeOverlay:
        def start(self):
            calls.append(("overlay", "start"))

        def stop(self):
            calls.append(("overlay", "stop"))

    def fake_transcriber(_config, update_clipboard=True, clipboard_setter=None):
        calls.append("transcribe")
        return "Hallo"

    service = AgentService(
        config,
        paste_after_transcription=False,
        process_starter=lambda _config: calls.append("start") or object(),
        process_stopper=lambda _process, _config: calls.append("stop"),
        transcriber=fake_transcriber,
        sound_player=lambda event: calls.append(("sound", event)),
        target_window_getter=lambda: 777,
        time_sleep=lambda seconds: None,
        session_id_factory=lambda: "session-overlay",
        recording_overlay=FakeOverlay(),
    )

    assert service.toggle() == "started"
    assert calls == ["start", ("overlay", "start"), ("sound", "start")]

    calls.clear()
    assert service.toggle() == "Hallo"
    assert calls[:3] == ["stop", ("overlay", "stop"), ("sound", "stop")]
    assert "transcribe" in calls


def test_agent_service_records_error_state_when_transcription_fails(tmp_path):
    config = make_config(tmp_path)
    events = []

    service = AgentService(
        config,
        paste_after_transcription=True,
        process_starter=lambda _config: object(),
        process_stopper=lambda _process, _config: None,
        transcriber=lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("boom")),
        paster=lambda _hwnd: None,
        typer=lambda *_args: None,
        sound_player=lambda event: events.append(event),
        target_window_getter=lambda: 123,
        time_sleep=lambda seconds: None,
        event_sink=lambda event_type, severity, payload: events.append(
            (event_type, severity, payload)
        ),
        session_id_factory=lambda: "session-2",
    )

    service.toggle()

    with pytest.raises(RuntimeError, match="boom"):
        service.toggle()

    snapshot = service.snapshot()
    assert snapshot.state == "error"
    assert "boom" in (snapshot.last_error or "")
    assert ("recording.failed", "error", {"session_id": "session-2", "target_hwnd": 123, "error": "boom"}) in events
    assert "error" in events


def test_agent_service_refines_transcript_before_clipboard_and_session(tmp_path):
    config = make_config(tmp_path)
    events = []
    clipboard = []

    class FakeRefine:
        enabled = True

        def refine(self, raw_transcript: str):
            assert raw_transcript == "hallo welt"
            return ("Hallo Welt.", None)

    service = AgentService(
        config,
        paste_after_transcription=True,
        process_starter=lambda _config: object(),
        process_stopper=lambda _process, _config: None,
        transcriber=lambda _config, update_clipboard=True, clipboard_setter=None: "hallo welt",
        paster=lambda _hwnd: None,
        typer=lambda *_args: None,
        sound_player=lambda _event: None,
        clipboard_setter=lambda text: clipboard.append(text),
        target_window_getter=lambda: 123,
        time_sleep=lambda seconds: None,
        event_sink=lambda event_type, severity, payload: events.append(
            (event_type, severity, payload)
        ),
        session_id_factory=lambda: "session-refine",
        transcript_refine=FakeRefine(),
    )

    service.toggle()
    result = service.toggle()

    assert result == "Hallo Welt."
    assert clipboard == ["Hallo Welt."]
    assert config.transcript_file.read_text(encoding="utf-8") == "Hallo Welt."
    assert any(event[0] == "transcription.refined" for event in events)


def test_agent_service_falls_back_to_raw_text_when_refine_fails(tmp_path):
    config = make_config(tmp_path)
    events = []
    clipboard = []

    class FakeRefine:
        enabled = True

        def refine(self, raw_transcript: str):
            assert raw_transcript == "rohtext"
            return (None, "refine down")

    service = AgentService(
        config,
        paste_after_transcription=True,
        process_starter=lambda _config: object(),
        process_stopper=lambda _process, _config: None,
        transcriber=lambda _config, update_clipboard=True, clipboard_setter=None: "rohtext",
        paster=lambda _hwnd: None,
        typer=lambda *_args: None,
        sound_player=lambda _event: None,
        clipboard_setter=lambda text: clipboard.append(text),
        target_window_getter=lambda: 123,
        time_sleep=lambda seconds: None,
        event_sink=lambda event_type, severity, payload: events.append(
            (event_type, severity, payload)
        ),
        session_id_factory=lambda: "session-refine-failed",
        transcript_refine=FakeRefine(),
    )

    service.toggle()
    result = service.toggle()

    assert result == "rohtext"
    assert clipboard == ["rohtext"]
    assert any(event[0] == "transcription.refine_failed" for event in events)


def test_agent_service_persists_session_and_events(tmp_path):
    config = make_config(tmp_path)
    connection = open_database(tmp_path / "voxa.sqlite3")
    initialize_database(connection)
    session_repo = SessionRepository(connection)
    event_repo = EventRepository(connection)

    service = AgentService(
        config,
        paste_after_transcription=False,
        process_starter=lambda _config: object(),
        process_stopper=lambda _process, _config: None,
        transcriber=lambda _config, update_clipboard=True, clipboard_setter=None: "Hallo Persistenz",
        sound_player=lambda _event: None,
        target_window_getter=lambda: 321,
        time_sleep=lambda seconds: None,
        session_id_factory=lambda: "session-db",
        session_repository=session_repo,
        event_repository=event_repo,
    )

    service.toggle()
    result = service.toggle()

    assert result == "Hallo Persistenz"

    row = connection.execute("SELECT * FROM sessions WHERE id = ?", ("session-db",)).fetchone()
    assert row["status"] == "completed"
    assert row["input_device"] == "Mic"
    assert row["language"] == "de"
    assert row["model_name"] == "large-v3-turbo"
    assert row["text"] == "Hallo Persistenz"
    assert row["char_count"] == len("Hallo Persistenz")
    assert row["word_count"] == 2
    assert row["recording_duration_ms"] is not None
    assert row["transcription_duration_ms"] is not None
    assert row["end_to_end_duration_ms"] is not None

    event_types = [
        row["type"]
        for row in connection.execute(
            "SELECT type FROM events WHERE session_id = ? ORDER BY created_at",
            ("session-db",),
        ).fetchall()
    ]
    assert event_types == [
        "recording.started",
        "recording.stopped",
        "transcription.completed",
        "recording.completed",
    ]


def test_agent_service_persists_legacy_whisper_model_name(tmp_path):
    config = replace(make_config(tmp_path), transcription_backend="whisper_cpp_cli")
    connection = open_database(tmp_path / "voxa.sqlite3")
    initialize_database(connection)
    session_repo = SessionRepository(connection)

    service = AgentService(
        config,
        paste_after_transcription=False,
        process_starter=lambda _config: object(),
        process_stopper=lambda _process, _config: None,
        transcriber=lambda _config, update_clipboard=True, clipboard_setter=None: "Hallo Legacy",
        sound_player=lambda _event: None,
        target_window_getter=lambda: 321,
        time_sleep=lambda seconds: None,
        session_id_factory=lambda: "session-legacy",
        session_repository=session_repo,
    )

    service.toggle()
    service.toggle()

    row = connection.execute("SELECT * FROM sessions WHERE id = ?", ("session-legacy",)).fetchone()
    assert row["status"] == "completed"
    assert row["model_name"] == "ggml-base.bin"


def test_agent_service_emits_transcribing_progress_sound(tmp_path):
    config = make_config(tmp_path)
    calls = []
    release = threading.Event()

    def blocking_transcriber(_config, update_clipboard=True, clipboard_setter=None):
        release.wait(timeout=2.0)
        return "Hallo"

    service = AgentService(
        config,
        paste_after_transcription=False,
        process_starter=lambda _config: object(),
        process_stopper=lambda _process, _config: None,
        transcriber=blocking_transcriber,
        sound_player=lambda event: calls.append(event),
        target_window_getter=lambda: 1,
        time_sleep=lambda seconds: None,
        session_id_factory=lambda: "session-progress",
    )

    service.toggle()
    worker = threading.Thread(target=service.toggle)
    worker.start()
    time.sleep(0.1)
    release.set()
    worker.join(timeout=2.0)

    assert "transcribing" in calls
