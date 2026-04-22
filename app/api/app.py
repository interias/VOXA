from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from collections.abc import Callable

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from app.core import DictationConfig, build_config, list_audio_devices
from app.db import (
    ConfigRepository,
    EventRepository,
    SessionRepository,
    initialize_database,
    open_database,
)
from app.diagnostics import DiagnosticsService
from app.services import AgentService
from app.services.config_service import ConfigService
from app.services.metrics_service import MetricsService
from app.ui import register_dashboard_routes


class ConfigUpdatePayload(BaseModel):
    audio_device: str | None = None
    language: str | None = None
    ffmpeg_exe: str | None = None
    whisper_exe: str | None = None
    model_file: str | None = None
    work_dir: str | None = None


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
    config_service = ConfigService(config_repository)
    metrics_service = MetricsService(session_repository)
    diagnostics_service = DiagnosticsService(
        config,
        device_probe=device_probe or list_audio_devices,
    )

    agent_service = AgentService(
        config,
        session_repository=session_repository,
        event_repository=event_repository,
    )

    hotkey_service = None
    if enable_hotkey:
        from app.services import HotkeyService

        hotkey_service = HotkeyService(config, agent_service=agent_service)

    app = FastAPI(title="VOXA", version="0.1.0")
    app.state.connection = connection
    app.state.session_repository = session_repository
    app.state.event_repository = event_repository
    app.state.config_repository = config_repository
    app.state.config_service = config_service
    app.state.metrics_service = metrics_service
    app.state.diagnostics_service = diagnostics_service
    app.state.agent_service = agent_service
    app.state.hotkey_service = hotkey_service

    @app.get("/api/health")
    def health() -> dict[str, object]:
        snapshot = diagnostics_service.run()
        return {
            "status": "ok" if snapshot.healthy else "degraded",
            "healthy": snapshot.healthy,
            "checks": [asdict(check) for check in snapshot.checks],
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

    @app.on_event("startup")
    def startup() -> None:
        if app.state.hotkey_service is not None:
            app.state.hotkey_service.start()

    @app.on_event("shutdown")
    def shutdown() -> None:
        if app.state.hotkey_service is not None:
            app.state.hotkey_service.stop()
            app.state.hotkey_service.join(timeout=5.0)

    register_dashboard_routes(app)

    return app
