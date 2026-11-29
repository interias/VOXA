"""VOXA engine API.

Run with: uvicorn voxa_engine.app:create_app --factory --host 0.0.0.0 --port 8080
"""

from __future__ import annotations

import json
import queue
import threading
import time
from collections.abc import Iterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from urllib.parse import urlsplit

from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
)
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

from . import __version__, web
from .besprechung import TERMINAL_STATUS, BesprechungError, BesprechungPipeline
from .config import EngineConfig
from .db import (
    fachbegriffe_prompt,
    initialize_database,
    open_database,
    read_fachbegriffe,
    replace_fachbegriffe,
)
from .hochladen import Hochladen
from .transcriber import SpeachesTranscriber, Transcriber, TranscriberError

SSE_KEEPALIVE_SECONDS = 15.0

LOKALE_HOSTS = ("127.0.0.1", "localhost")
SCHREIBENDE_METHODEN = ("POST", "PUT", "PATCH", "DELETE")


class BesprechungAnlegen(BaseModel):
    titel: str | None = None
    spuren: list[str] | None = None


class BesprechungUmbenennen(BaseModel):
    titel: str


class Fachbegriffe(BaseModel):
    fachbegriffe: list[str]


def get_transcriber(request: Request) -> Transcriber:
    return request.app.state.transcriber


def get_config(request: Request) -> EngineConfig:
    return request.app.state.config


def get_pipeline(request: Request) -> BesprechungPipeline:
    return request.app.state.besprechungen


def get_hochladen(request: Request) -> Hochladen:
    return request.app.state.hochladen


def current_prompt(request: Request) -> str:
    """Prompt from the Fachbegriff list stored as an engine setting."""
    with request.app.state.database_lock:
        return fachbegriffe_prompt(read_fachbegriffe(request.app.state.database))


def _http_error(exc: BesprechungError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


class OriginMiddleware:
    """Reject writing requests that a page from a foreign origin sends.

    Without `Origin` (the client, curl) the request passes; the engine's own
    Web-UI sends an `Origin` whose host is an allowed host.
    """

    def __init__(self, app: ASGIApp, allowed_hosts: tuple[str, ...]) -> None:
        self.app = app
        self.allowed_hosts = allowed_hosts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] in SCHREIBENDE_METHODEN:
            origin = dict(scope["headers"]).get(b"origin")
            if origin is not None:
                host = urlsplit(origin.decode("latin-1")).hostname
                if host not in self.allowed_hosts:
                    response = JSONResponse(
                        {"detail": "Anfrage von fremder Herkunft abgelehnt."}, status_code=403
                    )
                    await response(scope, receive, send)
                    return
        await self.app(scope, receive, send)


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
    user_id = initialize_database(connection, config.vocabulary)
    database_lock = threading.RLock()
    pipeline = BesprechungPipeline(
        connection,
        database_lock,
        transcriber,
        config.audio_dir,
        language=config.language,
        user_id=user_id,
        audio_aufbewahrung_tage=config.audio_aufbewahrung_tage,
    )
    hochladen = Hochladen(
        pipeline, config.audio_dir, ffmpeg=config.ffmpeg, ffprobe=config.ffprobe
    )
    hochladen.aufraeumen()
    pipeline.start()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            hochladen.schliessen()
            pipeline.close()
            connection.close()
            close = getattr(transcriber, "close", None)
            if close is not None:
                close()

    # No /docs or /redoc: both load scripts and fonts from other servers.
    app = FastAPI(title="VOXA Engine", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None)
    # Only local names (plus configured ones): a foreign Host is DNS rebinding.
    allowed_hosts = (*LOKALE_HOSTS, *config.allowed_hosts)
    app.add_middleware(OriginMiddleware, allowed_hosts=allowed_hosts)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(allowed_hosts))
    app.state.config = config
    app.state.transcriber = transcriber
    app.state.database = connection
    app.state.user_id = user_id
    app.state.database_lock = database_lock
    app.state.besprechungen = pipeline
    app.state.hochladen = hochladen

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
        prompt: str = Depends(current_prompt),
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
                prompt=prompt,
            )
        except TranscriberError as exc:
            if exc.model_missing:
                # The text starts with "Modell fehlt"; the client shows that.
                raise HTTPException(status_code=503, detail=str(exc)) from exc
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

    @app.get("/api/fachbegriffe")
    def fachbegriffe_lesen(request: Request) -> dict[str, list[str]]:
        with request.app.state.database_lock:
            return {"fachbegriffe": read_fachbegriffe(request.app.state.database)}

    @app.put("/api/fachbegriffe")
    def fachbegriffe_ersetzen(body: Fachbegriffe, request: Request) -> dict[str, list[str]]:
        with request.app.state.database_lock:
            terms = replace_fachbegriffe(request.app.state.database, body.fachbegriffe)
        return {"fachbegriffe": terms}

    @app.post("/api/besprechungen", status_code=201)
    def besprechung_anlegen(
        body: BesprechungAnlegen | None = None,
        pipeline: BesprechungPipeline = Depends(get_pipeline),
    ) -> dict:
        body = body or BesprechungAnlegen()
        try:
            return pipeline.anlegen(body.titel, body.spuren)
        except BesprechungError as exc:
            raise _http_error(exc) from exc

    @app.get("/api/besprechungen")
    def besprechungen_liste(
        q: str = "",
        pipeline: BesprechungPipeline = Depends(get_pipeline),
    ) -> dict[str, list[dict]]:
        """All Besprechungen; `q` keeps those whose title or Transkript contains it."""
        return {"besprechungen": pipeline.liste(q.strip())}

    @app.get("/api/besprechungen/{besprechung_id}")
    def besprechung_abrufen(
        besprechung_id: str, pipeline: BesprechungPipeline = Depends(get_pipeline)
    ) -> dict:
        try:
            return pipeline.abrufen(besprechung_id)
        except BesprechungError as exc:
            raise _http_error(exc) from exc

    @app.patch("/api/besprechungen/{besprechung_id}")
    def besprechung_umbenennen(
        besprechung_id: str,
        body: BesprechungUmbenennen,
        pipeline: BesprechungPipeline = Depends(get_pipeline),
    ) -> dict:
        try:
            return pipeline.umbenennen(besprechung_id, body.titel)
        except BesprechungError as exc:
            raise _http_error(exc) from exc

    @app.put(
        "/api/besprechungen/{besprechung_id}/spuren/{spur}/abschnitte/{nummer}",
        status_code=202,
    )
    def abschnitt_hochladen(
        besprechung_id: str,
        spur: str,
        nummer: int,
        response: Response,
        file: UploadFile = File(...),
        start_seconds: float = Form(...),
        pipeline: BesprechungPipeline = Depends(get_pipeline),
    ) -> dict:
        try:
            abschnitt, created = pipeline.abschnitt_annehmen(
                besprechung_id, spur, nummer, start_seconds, file.file.read(), file.filename
            )
        except BesprechungError as exc:
            raise _http_error(exc) from exc
        if not created:
            response.status_code = 200
        return {**abschnitt, "doppelt": not created}

    @app.put("/api/besprechungen/{besprechung_id}/datei", status_code=202)
    async def datei_hochladen(
        besprechung_id: str,
        request: Request,
        dateiname: str,
        hochladen: Hochladen = Depends(get_hochladen),
    ) -> dict:
        """Recording (MP4, WAV, M4A, OGG) of a Besprechung with a Gemischte Spur as the raw body.

        Streamed to disk in blocks; answers once the file is checked, the Umwandlung
        into Abschnitte runs in the background (progress in the status snapshot).
        """
        try:
            umwandlung = await run_in_threadpool(hochladen.annehmen, besprechung_id, dateiname)
        except BesprechungError as exc:
            raise _http_error(exc) from exc
        partial = umwandlung.original.with_name(umwandlung.original.name + ".part")
        try:
            with partial.open("wb") as target:
                async for block in request.stream():
                    if umwandlung.abgebrochen:
                        break
                    target.write(block)
            if not umwandlung.abgebrochen:
                partial.replace(umwandlung.original)
        except BaseException:
            await run_in_threadpool(hochladen.unterbrochen, besprechung_id, umwandlung)
            raise
        try:
            return await run_in_threadpool(hochladen.starten, besprechung_id, umwandlung)
        except BesprechungError as exc:
            raise _http_error(exc) from exc

    @app.post("/api/besprechungen/{besprechung_id}/beenden", status_code=202)
    def besprechung_beenden(
        besprechung_id: str, pipeline: BesprechungPipeline = Depends(get_pipeline)
    ) -> dict:
        try:
            return pipeline.beenden(besprechung_id)
        except BesprechungError as exc:
            raise _http_error(exc) from exc

    @app.post("/api/besprechungen/{besprechung_id}/neu-transkribieren", status_code=202)
    def besprechung_neu_transkribieren(
        besprechung_id: str, pipeline: BesprechungPipeline = Depends(get_pipeline)
    ) -> dict:
        try:
            return pipeline.neu_transkribieren(besprechung_id)
        except BesprechungError as exc:
            raise _http_error(exc) from exc

    @app.post("/api/besprechungen/{besprechung_id}/abbrechen")
    def besprechung_abbrechen(
        besprechung_id: str, pipeline: BesprechungPipeline = Depends(get_pipeline)
    ) -> dict:
        try:
            return pipeline.abbrechen(besprechung_id)
        except BesprechungError as exc:
            raise _http_error(exc) from exc

    @app.delete("/api/besprechungen/{besprechung_id}", status_code=204)
    def besprechung_loeschen(
        besprechung_id: str, pipeline: BesprechungPipeline = Depends(get_pipeline)
    ) -> Response:
        try:
            pipeline.loeschen(besprechung_id)
        except BesprechungError as exc:
            raise _http_error(exc) from exc
        return Response(status_code=204)

    @app.get("/api/besprechungen/{besprechung_id}/transkript")
    def transkript_abrufen(
        besprechung_id: str, pipeline: BesprechungPipeline = Depends(get_pipeline)
    ) -> dict:
        try:
            return pipeline.transkript(besprechung_id)
        except BesprechungError as exc:
            raise _http_error(exc) from exc

    @app.get("/api/besprechungen/{besprechung_id}/status")
    def besprechung_status(
        besprechung_id: str, pipeline: BesprechungPipeline = Depends(get_pipeline)
    ) -> StreamingResponse:
        try:
            events = pipeline.subscribe(besprechung_id)
        except BesprechungError as exc:
            raise _http_error(exc) from exc

        def status_events() -> Iterator[str]:
            try:
                while True:
                    try:
                        snapshot = events.get(timeout=SSE_KEEPALIVE_SECONDS)
                    except queue.Empty:
                        yield ": keepalive\n\n"
                        continue
                    data = json.dumps(snapshot, ensure_ascii=False)
                    yield f"event: status\ndata: {data}\n\n"
                    if snapshot["status"] in TERMINAL_STATUS:
                        return
            finally:
                pipeline.unsubscribe(besprechung_id, events)

        return StreamingResponse(
            status_events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    web.install(app)
    return app
