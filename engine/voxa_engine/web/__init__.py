"""Engine Web-UI: server-rendered pages, transcript downloads, static CSS/JS."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import __version__
from ..besprechung import BesprechungError, BesprechungPipeline
from ..db import read_fachbegriffe
from . import seiten
from .export import dateiname, titel_text, transkript_markdown, transkript_text

STATIC_DIR = Path(__file__).parent / "static"

DOWNLOAD_FORMATE = {
    "md": ("text/markdown; charset=utf-8", transkript_markdown),
    "txt": ("text/plain; charset=utf-8", transkript_text),
}

router = APIRouter()


def _pipeline(request: Request) -> BesprechungPipeline:
    return request.app.state.besprechungen


def _html(body: str, status_code: int = 200) -> HTMLResponse:
    return HTMLResponse(body, status_code=status_code)


def _liste(request: Request, suche: str) -> list[dict]:
    """Title or Transkript contains `suche`; the date title of an untitled one counts too."""
    pipeline = _pipeline(request)
    besprechungen = pipeline.liste()
    if suche:
        treffer = {besprechung["id"] for besprechung in pipeline.liste(suche)}
        needle = suche.lower()
        besprechungen = [
            b for b in besprechungen if b["id"] in treffer or needle in titel_text(b).lower()
        ]
    return besprechungen


@router.get("/", include_in_schema=False)
def startseite() -> RedirectResponse:
    return RedirectResponse("/besprechungen", status_code=307)


@router.get("/besprechungen", response_class=HTMLResponse, include_in_schema=False)
def besprechungen_seite(request: Request, q: str = "") -> HTMLResponse:
    suche = q.strip()
    besprechungen = _liste(request, suche)
    return _html(
        seiten.seite(
            "Besprechungen",
            "besprechungen",
            seiten.besprechungen_index(besprechungen),
            seitenleiste=seiten.seitenleiste(besprechungen, None, suche),
            index=True,
        )
    )


@router.get("/besprechungen/liste", response_class=HTMLResponse, include_in_schema=False)
def besprechungen_liste(request: Request, ausgewaehlt: str = "") -> HTMLResponse:
    """The list of the Seitenleiste as a fragment, fetched by voxa.js to show new Besprechungen and status changes."""
    return _html(seiten.liste_block(_pipeline(request).liste(), ausgewaehlt or None, ""))


@router.get(
    "/besprechungen/{besprechung_id}", response_class=HTMLResponse, include_in_schema=False
)
def besprechung_seite(
    request: Request, besprechung_id: str, q: str = "", doppelte: str = "", unsichere: str = ""
) -> HTMLResponse:
    pipeline = _pipeline(request)
    besprechungen = pipeline.liste()
    leiste = seiten.seitenleiste(besprechungen, besprechung_id, "")
    try:
        besprechung = pipeline.abrufen(besprechung_id)
    except BesprechungError:
        return _html(
            seiten.seite("Nicht gefunden", "besprechungen", seiten.nicht_gefunden(), seitenleiste=leiste),
            404,
        )
    transkript = None
    if besprechung["status"] == "fertig":
        transkript = pipeline.transkript(besprechung_id)
    live = None
    if seiten.zeigt_live(besprechung):
        try:
            live = pipeline.live_transkript(besprechung_id)
        except BesprechungError:
            pass  # finished or discarded meanwhile: the page shows the plain state
    inhalt = seiten.besprechung_detail(
        besprechung,
        transkript,
        pipeline.wellenform(besprechung_id),
        q.strip(),
        pipeline.erneut_transkribierbar(besprechung_id),
        doppelte_zeigen=doppelte == "zeigen",
        unsichere_zeigen=unsichere == "zeigen",
        live=live,
        audio_bis=pipeline.audio_bis(besprechung_id),
    )
    return _html(
        seiten.seite(titel_text(besprechung), "besprechungen", inhalt, seitenleiste=leiste)
    )


@router.get(
    "/besprechungen/{besprechung_id}/live", response_class=HTMLResponse, include_in_schema=False
)
def besprechung_live(
    request: Request, besprechung_id: str, doppelte: str = "", unsichere: str = ""
) -> HTMLResponse:
    """The growing part of the detail page, fetched by voxa.js when another Abschnitt is transcribed."""
    pipeline = _pipeline(request)
    try:
        besprechung = pipeline.abrufen(besprechung_id)
        if not seiten.zeigt_live(besprechung):
            raise BesprechungError(409, "Die Besprechung hat kein Live-Transkript.")
        live = pipeline.live_transkript(besprechung_id)
    except BesprechungError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return _html(seiten.live_bereich(besprechung, live, "", doppelte == "zeigen", unsichere == "zeigen"))


@router.get("/hochladen", response_class=HTMLResponse, include_in_schema=False)
def hochladen_seite(request: Request) -> HTMLResponse:
    tage = _pipeline(request).audio_aufbewahrung_tage
    return _html(seiten.seite("Hochladen", "hochladen", seiten.hochladen(tage)))


@router.get("/fachbegriffe", response_class=HTMLResponse, include_in_schema=False)
def fachbegriffe_seite(request: Request) -> HTMLResponse:
    with request.app.state.database_lock:
        begriffe = read_fachbegriffe(request.app.state.database)
    return _html(seiten.seite("Fachbegriffe", "fachbegriffe", seiten.fachbegriffe(begriffe)))


@router.get("/diagnose", response_class=HTMLResponse, include_in_schema=False)
def diagnose_seite(request: Request) -> HTMLResponse:
    state = request.app.state
    speaches = asdict(state.transcriber.health())
    ready = speaches["reachable"] and speaches["model_available"]
    with state.database_lock:
        rows = state.database.execute(
            "SELECT status, COUNT(*) AS anzahl FROM besprechungen WHERE user_id = ? GROUP BY status",
            (state.user_id,),
        ).fetchall()
    inhalt = seiten.diagnose(
        version=__version__,
        speaches_url=state.config.speaches_url,
        health={"status": "ok" if ready else "degraded", "speaches": speaches},
        database_path=str(Path(state.config.database_path).resolve()),
        audio_dir=str(Path(state.config.audio_dir).resolve()),
        anzahl={row["status"]: row["anzahl"] for row in rows},
    )
    return _html(seiten.seite("Diagnose", "diagnose", inhalt))


@router.get("/api/besprechungen/{besprechung_id}/transkript.{endung}")
def transkript_herunterladen(
    request: Request, besprechung_id: str, endung: str, doppelte: str = "", unsichere: str = ""
) -> Response:
    if endung not in DOWNLOAD_FORMATE:
        raise HTTPException(status_code=404, detail="Unbekanntes Format.")
    pipeline = _pipeline(request)
    try:
        besprechung = pipeline.abrufen(besprechung_id)
        transkript = pipeline.transkript(besprechung_id)
    except BesprechungError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    media_type, render = DOWNLOAD_FORMATE[endung]
    return Response(
        render(besprechung, transkript, doppelte == "zeigen", unsichere == "zeigen"),
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{dateiname(besprechung, endung)}"'
        },
    )


@router.get("/api/besprechungen/{besprechung_id}/wellenform")
def wellenform(request: Request, besprechung_id: str) -> dict:
    try:
        return _pipeline(request).wellenform(besprechung_id)
    except BesprechungError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


async def nicht_gefunden(request: Request, exc: StarletteHTTPException) -> Response:
    """A VOXA page for an unknown page URL; the API and static files keep their JSON."""
    if exc.status_code != 404 or request.url.path.split("/")[1] in ("api", "static"):
        return await http_exception_handler(request, exc)
    return _html(
        seiten.seite("Nicht gefunden", "", seiten.nicht_gefunden("Diese Seite gibt es nicht.")),
        404,
    )


def install(app: FastAPI) -> None:
    app.include_router(router)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    app.add_exception_handler(StarletteHTTPException, nicht_gefunden)
