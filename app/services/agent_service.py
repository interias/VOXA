from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
import threading
from typing import Literal
from uuid import uuid4

from app.core import (
    DictationConfig,
    RecordingOverlay,
    get_foreground_window_handle,
    paste_clipboard,
    set_clipboard_text,
    play_sound,
    start_recording_process,
    stop_recording_process,
    transcribe_recording,
    type_text_unicode,
)
from app.db import EventRecord, EventRepository, SessionRecord, SessionRepository
from app.services.transcript_refine_service import TranscriptRefineService


AgentState = Literal["idle", "recording", "stopping", "transcribing", "injecting", "error"]


@dataclass(frozen=True, slots=True)
class AgentStatus:
    state: AgentState
    session_id: str | None
    target_hwnd: int | None
    last_error: str | None
    updated_at: str


EventSink = Callable[[str, str, dict[str, object]], None]
TRANSCRIPTION_PROGRESS_SOUND_INTERVAL_SECONDS = 2.5


class AgentService:
    def __init__(
        self,
        config: DictationConfig,
        *,
        paste_after_transcription: bool = True,
        process_starter=start_recording_process,
        process_stopper=stop_recording_process,
        transcriber=transcribe_recording,
        paster=paste_clipboard,
        typer=type_text_unicode,
        sound_player=play_sound,
        clipboard_setter=set_clipboard_text,
        target_window_getter=get_foreground_window_handle,
        time_sleep=None,
        session_id_factory=None,
        session_repository: SessionRepository | None = None,
        event_repository: EventRepository | None = None,
        event_sink: EventSink | None = None,
        transcript_refine: TranscriptRefineService | None = None,
        recording_overlay: RecordingOverlay | None = None,
    ) -> None:
        self.config = config
        self.paste_after_transcription = paste_after_transcription
        self._process_starter = process_starter
        self._process_stopper = process_stopper
        self._transcribe = transcriber
        self._paste = paster
        self._type = typer
        self._sound = sound_player
        self._clipboard_setter = clipboard_setter
        self._get_target_window = target_window_getter
        self._sleep = time_sleep
        self._session_id_factory = session_id_factory or (lambda: uuid4().hex)
        self._session_repository = session_repository
        self._event_repository = event_repository
        self._event_sink = event_sink
        self._transcript_refine = transcript_refine
        self._recording_overlay = recording_overlay
        self._process = None
        self._target_hwnd: int | None = None
        self._state: AgentState = "idle"
        self._session_id: str | None = None
        self._last_error: str | None = None
        self._updated_at = self._now()
        self._session_started_at: datetime | None = None
        self._session_stopped_at: datetime | None = None
        self._session_transcribed_at: datetime | None = None
        self._session_text: str | None = None
        self._session_injection_mode: str | None = None
        self._session_error: str | None = None
        self._progress_stop: threading.Event | None = None
        self._progress_thread: threading.Thread | None = None

    def _now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    def _now_dt(self) -> datetime:
        return datetime.now(timezone.utc)

    def _set_state(self, state: AgentState, *, error: str | None = None) -> None:
        self._state = state
        self._last_error = error
        self._updated_at = self._now()

    def _duration_ms(self, start: datetime | None, end: datetime | None) -> int | None:
        if start is None or end is None:
            return None
        return max(0, int((end - start).total_seconds() * 1000))

    def _text_metrics(self, text: str | None) -> tuple[int | None, int | None]:
        if not text:
            return None, None
        words = [word for word in text.split() if word]
        return len(text), len(words)

    def _model_name(self) -> str:
        if self.config.transcription_backend == "faster_whisper":
            return self.config.faster_whisper_model
        return self.config.model_file.name

    def _refine_transcript(self, raw_text: str) -> str:
        if (
            self._transcript_refine is None
            or not self._transcript_refine.enabled
            or not raw_text.strip()
        ):
            return raw_text

        refined, error = self._transcript_refine.refine(raw_text)
        if refined is not None:
            try:
                self.config.transcript_file.write_text(refined, encoding="utf-8")
            except OSError as exc:
                self._emit(
                    "transcription.refine_file_failed",
                    severity="warning",
                    payload={"session_id": self._session_id, "error": str(exc)},
                )
            self._emit(
                "transcription.refined",
                payload={
                    "session_id": self._session_id,
                    "raw_text_length": len(raw_text),
                    "text_length": len(refined),
                },
            )
            return refined

        if error:
            self._emit(
                "transcription.refine_failed",
                severity="warning",
                payload={"session_id": self._session_id, "error": error},
            )
        return raw_text

    def _persist_session(self, *, status: str | None = None) -> None:
        if self._session_repository is None or self._session_id is None or self._session_started_at is None:
            return

        session_stop = self._session_stopped_at or self._session_transcribed_at or self._now_dt()
        char_count, word_count = self._text_metrics(self._session_text)
        record = SessionRecord(
            id=self._session_id,
            started_at=self._session_started_at.isoformat(),
            stopped_at=self._session_stopped_at.isoformat() if self._session_stopped_at else None,
            transcribed_at=self._session_transcribed_at.isoformat() if self._session_transcribed_at else None,
            status=status or self._state,
            recording_duration_ms=self._duration_ms(self._session_started_at, self._session_stopped_at),
            transcription_duration_ms=self._duration_ms(self._session_stopped_at, self._session_transcribed_at),
            end_to_end_duration_ms=self._duration_ms(self._session_started_at, session_stop),
            input_device=self.config.audio_device,
            language=self.config.language,
            model_name=self._model_name(),
            injection_mode=self._session_injection_mode,
            target_app=None,
            target_window_title=None,
            text=self._session_text,
            char_count=char_count,
            word_count=word_count,
            error_message=self._session_error,
        )
        self._session_repository.upsert(record)

    def _emit(self, event_type: str, severity: str = "info", payload: dict[str, object] | None = None) -> None:
        payload = payload or {}
        if self._event_repository is not None:
            self._event_repository.insert(
                EventRecord(
                    id=uuid4().hex,
                    session_id=self._session_id,
                    type=event_type,
                    severity=severity,
                    created_at=self._now(),
                    payload_json=json.dumps(payload, ensure_ascii=False, sort_keys=True),
                )
            )
        if self._event_sink is not None:
            self._event_sink(
                event_type,
                severity,
                payload,
            )

    def _show_recording_overlay(self) -> None:
        if self._recording_overlay is None:
            return
        try:
            self._recording_overlay.start()
        except Exception as exc:
            self._emit(
                "recording.overlay_failed",
                severity="warning",
                payload={"session_id": self._session_id, "error": str(exc)},
            )

    def _hide_recording_overlay(self) -> None:
        if self._recording_overlay is None:
            return
        try:
            self._recording_overlay.stop()
        except Exception as exc:
            self._emit(
                "recording.overlay_stop_failed",
                severity="warning",
                payload={"session_id": self._session_id, "error": str(exc)},
            )

    def _start_transcription_progress(self) -> None:
        self._stop_transcription_progress()
        self._sound("transcribing")
        self._progress_stop = threading.Event()

        def runner() -> None:
            assert self._progress_stop is not None
            while not self._progress_stop.wait(
                TRANSCRIPTION_PROGRESS_SOUND_INTERVAL_SECONDS
            ):
                self._sound("transcribing")

        self._progress_thread = threading.Thread(
            target=runner,
            name="voxa-transcription-progress",
            daemon=True,
        )
        self._progress_thread.start()

    def _stop_transcription_progress(self) -> None:
        if self._progress_stop is not None:
            self._progress_stop.set()
        if self._progress_thread is not None:
            self._progress_thread.join(timeout=0.2)
        self._progress_stop = None
        self._progress_thread = None

    def snapshot(self) -> AgentStatus:
        return AgentStatus(
            state=self._state,
            session_id=self._session_id,
            target_hwnd=self._target_hwnd,
            last_error=self._last_error,
            updated_at=self._updated_at,
        )

    def start(self) -> AgentStatus:
        if self._state not in ("idle", "error"):
            raise RuntimeError(f"Agent kann nicht gestartet werden, da er im Zustand {self._state} ist.")
        self._set_state("idle")
        self._emit("agent.started")
        return self.snapshot()

    def stop(self) -> AgentStatus:
        if self._process is not None:
            self._set_state("stopping")
            try:
                self._process_stopper(self._process, self.config)
            finally:
                self._process = None
                self._hide_recording_overlay()
        else:
            self._hide_recording_overlay()
        self._target_hwnd = None
        self._session_id = None
        self._session_started_at = None
        self._session_stopped_at = None
        self._session_transcribed_at = None
        self._session_text = None
        self._session_injection_mode = None
        self._session_error = None
        self._set_state("idle")
        self._emit("agent.stopped")
        return self.snapshot()

    def toggle(self) -> str:
        if self._process is None:
            return self._begin_recording()
        return self._finish_recording()

    def _begin_recording(self) -> str:
        if self._state not in ("idle", "error"):
            raise RuntimeError(f"Aufnahme kann nicht gestartet werden, da der Agent im Zustand {self._state} ist.")

        self._session_id = self._session_id_factory()
        self._session_started_at = self._now_dt()
        self._session_stopped_at = None
        self._session_transcribed_at = None
        self._session_text = None
        self._session_injection_mode = None
        self._session_error = None
        self._target_hwnd = self._get_target_window()
        self._set_state("recording")
        self._persist_session()
        self._process = self._process_starter(self.config)
        self._show_recording_overlay()
        self._sound("start")
        self._emit(
            "recording.started",
            payload={"session_id": self._session_id, "target_hwnd": self._target_hwnd},
        )
        return "started"

    def _finish_recording(self) -> str:
        if self._process is None:
            raise RuntimeError("Es laeuft keine Aufnahme.")

        try:
            self._set_state("stopping")
            self._process_stopper(self._process, self.config)
            self._process = None
            self._hide_recording_overlay()
            self._session_stopped_at = self._now_dt()
            self._persist_session()
            self._emit(
                "recording.stopped",
                payload={"session_id": self._session_id, "target_hwnd": self._target_hwnd},
            )
            self._sound("stop")

            self._set_state("transcribing")
            transcription_started_at = self._now_dt()
            self._start_transcription_progress()
            raw_text = self._transcribe(
                self.config,
                update_clipboard=False,
                clipboard_setter=self._clipboard_setter,
            )
            text = self._refine_transcript(raw_text)
            if self.paste_after_transcription and text:
                self._clipboard_setter(text)
            self._stop_transcription_progress()
            self._session_transcribed_at = self._now_dt()
            self._session_text = text
            self._persist_session()
            self._emit(
                "transcription.completed",
                payload={
                    "session_id": self._session_id,
                    "text_length": len(text),
                    "transcription_duration_ms": self._duration_ms(
                        transcription_started_at, self._session_transcribed_at
                    ),
                },
            )

            injection_mode = None
            if self.paste_after_transcription and text:
                self._set_state("injecting")
                if self._sleep is not None:
                    self._sleep(0.2)
                try:
                    self._paste(self._target_hwnd)
                    injection_mode = "paste"
                except RuntimeError:
                    self._emit(
                        "injection.paste_failed",
                        severity="warning",
                        payload={"session_id": self._session_id, "target_hwnd": self._target_hwnd},
                    )
                    if self._sleep is not None:
                        self._sleep(0.05)
                    self._type(text, self._target_hwnd)
                    injection_mode = "unicode"

            self._session_injection_mode = injection_mode
            self._sound("done")
            self._emit(
                "recording.completed",
                payload={
                    "session_id": self._session_id,
                    "target_hwnd": self._target_hwnd,
                    "text_length": len(text),
                    "injection_mode": injection_mode,
                },
            )
            self._set_state("idle")
            self._persist_session(status="completed")
            self._session_id = None
            self._target_hwnd = None
            self._session_started_at = None
            self._session_stopped_at = None
            self._session_transcribed_at = None
            self._session_text = None
            self._session_injection_mode = None
            self._session_error = None
            return text
        except Exception as exc:
            self._process = None
            self._hide_recording_overlay()
            self._stop_transcription_progress()
            self._session_error = str(exc)
            self._set_state("error", error=str(exc))
            self._persist_session()
            self._emit(
                "recording.failed",
                severity="error",
                payload={
                    "session_id": self._session_id,
                    "target_hwnd": self._target_hwnd,
                    "error": str(exc),
                },
            )
            self._sound("error")
            raise

    def shutdown(self) -> AgentStatus:
        self._stop_transcription_progress()
        if self._process is not None:
            self._set_state("stopping")
            try:
                self._process_stopper(self._process, self.config)
            finally:
                self._process = None
                self._hide_recording_overlay()
        else:
            self._hide_recording_overlay()
        self._target_hwnd = None
        self._session_id = None
        self._session_started_at = None
        self._session_stopped_at = None
        self._session_transcribed_at = None
        self._session_text = None
        self._session_injection_mode = None
        self._session_error = None
        self._set_state("idle")
        self._emit("agent.shutdown")
        return self.snapshot()
