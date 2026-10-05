from __future__ import annotations

from contextlib import asynccontextmanager
import json
import logging
from dataclasses import asdict
import shutil
import tempfile
from pathlib import Path
from queue import Empty
from collections.abc import Callable

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.core import (
    DictationConfig,
    RecordingOverlayController,
    build_config,
    list_audio_devices,
    preload_transcription_runtime,
)
from app.db import (
    ConfigRepository,
    EventRepository,
    SessionRepository,
    TranscriptionJobChunkRepository,
    TranscriptionJobRepository,
    initialize_database,
    open_database,
)
from app.diagnostics import DiagnosticsService
from app.services import AgentService, HotkeyRegistrationError, TranscriptionJobService
from app.services.transcript_refine_service import TranscriptRefineService
from app.services.config_service import ConfigService
from app.services.metrics_service import MetricsService
from app.ui import register_dashboard_routes


logger = logging.getLogger(__name__)


class ConfigUpdatePayload(BaseModel):
    audio_device: str | None = None
    audio_capture_mode: str | None = None
    system_audio_device: str | None = None
    microphone_gain: float | None = None
    system_audio_gain: float | None = None
    language: str | None = None
    ffmpeg_exe: str | None = None
    whisper_exe: str | None = None
    model_file: str | None = None
    work_dir: str | None = None
    transcription_backend: str | None = None
    transcription_profile: str | None = None
    whisper_threads: int | None = None
    whisper_prompt: str | None = None
    whisper_vad_model_file: str | None = None
    media_vad_enabled: bool | None = None
    media_chunk_seconds: float | None = None
    media_chunk_overlap_seconds: float | None = None
    faster_whisper_model: str | None = None
    faster_whisper_device: str | None = None
    faster_whisper_compute_type: str | None = None
    media_batch_size: int | None = None
    preload_transcription_model: bool | None = None
    transcription_runtime_mode: str | None = None


def create_app(
    *,
    database_path: Path | None = None,
    device_probe: Callable[[DictationConfig], list[str]] | None = None,
    enable_hotkey: bool = False,
) -> FastAPI:
    config = build_config()
    resolved_db_path = database_path or (config.work_dir / "voxa.sqlite3")
    connection = open_database(resolved_db_path)
    initialize_database(connection)

    session_repository = SessionRepository(connection)
    event_repository = EventRepository(connection)
    config_repository = ConfigRepository(connection)
    transcription_job_chunk_repository = TranscriptionJobChunkRepository(connection)
    transcription_job_repository = TranscriptionJobRepository(connection)
    config_service = ConfigService(config_repository)
    metrics_service = MetricsService(session_repository)
    diagnostics_service = DiagnosticsService(
        config,
        device_probe=device_probe or list_audio_devices,
    )

    refine_service = TranscriptRefineService()
    agent_service = AgentService(
        config,
        session_repository=session_repository,
        event_repository=event_repository,
        transcript_refine=refine_service if refine_service.enabled else None,
        recording_overlay=RecordingOverlayController(),
    )
    transcription_job_service = TranscriptionJobService(
        config,
        repository=transcription_job_repository,
        chunk_repository=transcription_job_chunk_repository,
        transcript_refine=refine_service if refine_service.enabled else None,
    )

    hotkey_service = None
    if enable_hotkey:
        from app.services import HotkeyService

        hotkey_service = HotkeyService(config, agent_service=agent_service)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if config.preload_transcription_model:
            try:
                preload_transcription_runtime(config)
                _app.state.transcription_preload_error = None
            except Exception as exc:
                _app.state.transcription_preload_error = str(exc)
        if hotkey_service is not None:
            try:
                hotkey_service.start()
                _app.state.hotkey_startup_error = None
            except HotkeyRegistrationError as exc:
                _app.state.hotkey_startup_error = str(exc)
                logger.warning("Hotkey service could not start: %s", exc)
        try:
            yield
        finally:
            if hotkey_service is not None:
                hotkey_service.stop()
                hotkey_service.join(timeout=5.0)
            transcription_job_service.shutdown()
            connection.close()

    app = FastAPI(title="VOXA", version="0.1.0", lifespan=lifespan)
    app.state.connection = connection
    app.state.session_repository = session_repository
    app.state.event_repository = event_repository
    app.state.config_repository = config_repository
    app.state.transcription_job_repository = transcription_job_repository
    app.state.transcription_job_chunk_repository = transcription_job_chunk_repository
    app.state.config_service = config_service
    app.state.metrics_service = metrics_service
    app.state.diagnostics_service = diagnostics_service
    app.state.agent_service = agent_service
    app.state.transcription_job_service = transcription_job_service
    app.state.hotkey_service = hotkey_service
    app.state.hotkey_startup_error = None
    app.state.transcription_preload_error = None

    @app.get("/api/health")
    def health() -> dict[str, object]:
        snapshot = diagnostics_service.run()
        checks = [asdict(check) for check in snapshot.checks]
        hotkey_error = app.state.hotkey_startup_error
        if hotkey_service is None:
            checks.append({"name": "hotkey", "healthy": True, "message": "Deaktiviert"})
        else:
            checks.append(
                {
                    "name": "hotkey",
                    "healthy": hotkey_error is None,
                    "message": hotkey_error or "Aktiv",
                }
            )
        healthy = all(bool(check["healthy"]) for check in checks)
        return {
            "status": "ok" if healthy else "degraded",
            "healthy": healthy,
            "checks": checks,
        }

    @app.get("/api/status")
    def status() -> dict[str, object]:
        snapshot = agent_service.snapshot()
        return asdict(snapshot)

    @app.get("/api/config")
    def get_config() -> dict[str, object]:
        return asdict(config_service.get())

    @app.put("/api/config")
    def put_config(payload: ConfigUpdatePayload) -> dict[str, object]:
        return asdict(config_service.update(payload.model_dump()))

    @app.get("/api/sessions")
    def list_sessions(limit: int = 50, offset: int = 0) -> list[dict[str, object]]:
        return [asdict(record) for record in session_repository.list(limit=limit, offset=offset)]

    @app.get("/api/sessions/{session_id}")
    def get_session(session_id: str) -> dict[str, object]:
        record = session_repository.get(session_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Session not found")
        return asdict(record)

    @app.get("/api/metrics/summary")
    def metrics_summary() -> dict[str, object]:
        return asdict(metrics_service.summary())

    @app.post("/api/recording/start")
    def start_recording() -> dict[str, object]:
        return {"result": agent_service.toggle(), "status": asdict(agent_service.snapshot())}

    @app.post("/api/recording/stop")
    def stop_recording() -> dict[str, object]:
        return {"status": asdict(agent_service.stop())}

    @app.post("/api/recording/cancel")
    def cancel_recording() -> dict[str, object]:
        return {"status": asdict(agent_service.stop())}

    @app.get("/api/transcriptions")
    def list_transcriptions(limit: int = 50, offset: int = 0) -> list[dict[str, object]]:
        return [asdict(record) for record in transcription_job_repository.list(limit=limit, offset=offset)]

    @app.get("/api/transcriptions/events")
    def transcription_events() -> StreamingResponse:
        subscriber = transcription_job_service.subscribe()

        def event_stream():
            try:
                while True:
                    try:
                        message = subscriber.get(timeout=15.0)
                    except Empty:
                        yield ": keepalive\n\n"
                        continue

                    if message is None:
                        break

                    payload = json.dumps(asdict(message.job), ensure_ascii=False)
                    yield f"event: {message.event}\n"
                    yield f"data: {payload}\n\n"
            finally:
                transcription_job_service.unsubscribe(subscriber)

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/api/transcriptions/{job_id}")
    def get_transcription(job_id: str) -> dict[str, object]:
        record = transcription_job_repository.get(job_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Transcription job not found")
        return asdict(record)

    @app.post("/api/transcriptions")
    async def create_transcription(
        file: UploadFile = File(...),
        audio_stream: int = Form(default=0),
        language: str | None = Form(default=None),
    ) -> dict[str, object]:
        if not file.filename:
            raise HTTPException(status_code=400, detail="Missing filename")

        suffix = Path(file.filename).suffix or ".mp4"
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as staging_file:
            shutil.copyfileobj(file.file, staging_file)
            staged_path = Path(staging_file.name)

        try:
            job = transcription_job_service.submit_media_file(
                staged_path,
                source_filename=file.filename,
                audio_stream_index=audio_stream,
                language=language,
            )
        finally:
            staged_path.unlink(missing_ok=True)
            await file.close()

        return asdict(job)

    @app.post("/api/transcriptions/{job_id}/cancel")
    def cancel_transcription(job_id: str) -> dict[str, object]:
        record = transcription_job_service.cancel(job_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Transcription job not found")
        return asdict(record)

    register_dashboard_routes(app)

    return app
