"""VOXA engine API.

Run with: uvicorn voxa_engine.app:create_app --factory --host 0.0.0.0 --port 8080
"""

from __future__ import annotations

import time
from contextlib import asynccontextmanager
from dataclasses import asdict

from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile

from . import __version__
from .config import EngineConfig
from .db import initialize_database, open_database
from .transcriber import SpeachesTranscriber, Transcriber, TranscriberError


def get_transcriber(request: Request) -> Transcriber:
    return request.app.state.transcriber


def get_config(request: Request) -> EngineConfig:
    return request.app.state.config


def create_app(
    config: EngineConfig | None = None,
    transcriber: Transcriber | None = None,
) -> FastAPI:
    config = config or EngineConfig.from_env()
    if transcriber is None:
        transcriber = SpeachesTranscriber(
            config.speaches_url,
            config.model,
            device=config.speaches_device,
            timeout_seconds=config.speaches_timeout_seconds,
        )

    connection = open_database(config.database_path)
    user_id = initialize_database(connection)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            connection.close()
            close = getattr(transcriber, "close", None)
            if close is not None:
                close()

    app = FastAPI(title="VOXA Engine", version=__version__, lifespan=lifespan)
    app.state.config = config
    app.state.transcriber = transcriber
    app.state.database = connection
    app.state.user_id = user_id

    @app.get("/api/health")
    def health(
        transcriber: Transcriber = Depends(get_transcriber),
    ) -> dict[str, object]:
        speaches = transcriber.health()
        ready = speaches.reachable and speaches.model_available
        return {
            "status": "ok" if ready else "degraded",
            "engine": {"status": "ok", "version": __version__},
            "speaches": asdict(speaches),
        }

    @app.post("/api/diktat")
    def diktat(
        file: UploadFile = File(...),
        transcriber: Transcriber = Depends(get_transcriber),
        config: EngineConfig = Depends(get_config),
    ) -> dict[str, object]:
        audio = file.file.read()
        if not audio:
            raise HTTPException(status_code=400, detail="Leere Audiodatei.")
        started = time.perf_counter()
        try:
            result = transcriber.transcribe(
                audio,
                file.filename or "diktat.wav",
                language=config.language,
                prompt=config.prompt,
            )
        except TranscriberError as exc:
            if exc.unavailable:
                raise HTTPException(
                    status_code=503, detail=f"Spracherkennung nicht erreichbar: {exc}"
                ) from exc
            raise HTTPException(
                status_code=502, detail=f"Spracherkennung fehlgeschlagen: {exc}"
            ) from exc
        return {
            "text": result.text,
            "language": result.language or config.language,
            "elapsed_ms": round((time.perf_counter() - started) * 1000),
        }

    return app
