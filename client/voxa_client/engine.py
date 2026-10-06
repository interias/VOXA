"""HTTP client for the VOXA engine (`/api/diktat`, `/api/health`, `/api/besprechungen`)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)

DIKTAT_TIMEOUT_SECONDS = 120.0
HEALTH_TIMEOUT_SECONDS = 3.0
UNREACHABLE = "Engine nicht erreichbar"
# Start of the engine's 503 text while speaches lacks the model (first start).
MODEL_MISSING = "Modell fehlt"


class EngineError(RuntimeError):
    """Engine call failed; the message is short and shown in the overlay."""


class EngineUnavailable(EngineError):
    """Engine not reachable or failing (connection error, timeout, 5xx): try again later."""


class EngineRejected(EngineError):
    """The engine refused the request (4xx); repeating it does not help."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class DiktatResult:
    text: str
    language: str | None
    elapsed_ms: int | None


_STATUS_MESSAGES = {
    400: "Leeres Diktat",
    502: "Spracherkennung fehlgeschlagen",
    503: "Spracherkennung nicht erreichbar",
}


class EngineClient:
    def __init__(
        self,
        base_url: str,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = DIKTAT_TIMEOUT_SECONDS,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = httpx.Client(base_url=self.base_url, transport=transport, timeout=timeout)

    @property
    def web_url(self) -> str:
        return self.base_url + "/"

    def close(self) -> None:
        self._client.close()

    def diktat(self, wav: bytes) -> DiktatResult:
        try:
            response = self._client.post(
                "/api/diktat", files={"file": ("diktat.wav", wav, "audio/wav")}
            )
        except httpx.TimeoutException as exc:
            raise EngineError("Engine antwortet nicht") from exc
        except httpx.HTTPError as exc:
            logger.warning("Engine nicht erreichbar: %s", exc)
            raise EngineError(UNREACHABLE) from exc
        if response.status_code != 200:
            logger.warning("Engine-Fehler %s: %s", response.status_code, response.text[:300])
            if response.status_code == 503 and _detail(response).startswith(MODEL_MISSING):
                raise EngineUnavailable(MODEL_MISSING)  # kept: it works once the model is there
            message = _STATUS_MESSAGES.get(response.status_code)
            raise EngineError(message or f"Engine-Fehler (HTTP {response.status_code})")
        try:
            body = response.json()
            return DiktatResult(
                str(body["text"]), body.get("language"), body.get("elapsed_ms")
            )
        except (ValueError, KeyError, TypeError) as exc:
            raise EngineError("Unerwartete Antwort der Engine") from exc

    def health(self, timeout: float = HEALTH_TIMEOUT_SECONDS) -> dict | None:
        """Health document, or None when the engine is not reachable."""
        try:
            response = self._client.get("/api/health", timeout=timeout)
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError):
            return None

    # -- Besprechung ----------------------------------------------------------

    def besprechung_url(self, besprechung_id: str) -> str:
        return f"{self.base_url}/besprechungen/{besprechung_id}"

    def besprechung_anlegen(self, titel: str | None = None) -> str:
        """Create a recorded Besprechung (Eigene + Gegenüber-Spur) and return its id."""
        body: dict = {"spuren": ["eigene", "gegenueber"]}
        if titel:
            body["titel"] = titel
        response = self._besprechung_call("POST", "/api/besprechungen", json=body)
        try:
            return str(response.json()["id"])
        except (ValueError, KeyError, TypeError) as exc:
            raise EngineError("Unerwartete Antwort der Engine") from exc

    def besprechung_abrufen(self, besprechung_id: str) -> dict:
        response = self._besprechung_call("GET", f"/api/besprechungen/{besprechung_id}")
        try:
            return response.json()
        except ValueError as exc:
            raise EngineError("Unerwartete Antwort der Engine") from exc

    def abschnitt_hochladen(
        self, besprechung_id: str, spur: str, nummer: int, file: Path, start_seconds: float
    ) -> bool:
        """Upload one Abschnitt; True when new (202), False when the engine had it (200)."""
        with open(file, "rb") as handle:
            response = self._besprechung_call(
                "PUT",
                f"/api/besprechungen/{besprechung_id}/spuren/{spur}/abschnitte/{nummer}",
                files={"file": (Path(file).name, handle, "audio/wav")},
                data={"start_seconds": repr(float(start_seconds))},
            )
        return response.status_code == 202

    def besprechung_beenden(self, besprechung_id: str) -> None:
        self._besprechung_call("POST", f"/api/besprechungen/{besprechung_id}/beenden")

    def besprechung_abbrechen(self, besprechung_id: str) -> None:
        self._besprechung_call("POST", f"/api/besprechungen/{besprechung_id}/abbrechen")

    def besprechung_loeschen(self, besprechung_id: str) -> None:
        self._besprechung_call("DELETE", f"/api/besprechungen/{besprechung_id}")

    def _besprechung_call(self, method: str, url: str, **kwargs) -> httpx.Response:
        """2xx response; EngineUnavailable for network errors and 5xx, EngineRejected otherwise.

        Redirects are not followed: a 3xx means a wrong engine URL, so it is a rejection too.
        """
        try:
            response = self._client.request(method, url, **kwargs)
        except httpx.TimeoutException as exc:
            raise EngineUnavailable("Engine antwortet nicht") from exc
        except httpx.HTTPError as exc:
            raise EngineUnavailable(UNREACHABLE) from exc
        if response.status_code >= 500:
            logger.warning("Engine-Fehler %s: %s", response.status_code, response.text[:300])
            raise EngineUnavailable(f"Engine-Fehler (HTTP {response.status_code})")
        if response.status_code >= 400:
            detail = _detail(response) or f"Engine-Fehler (HTTP {response.status_code})"
            raise EngineRejected(response.status_code, detail)
        if not 200 <= response.status_code < 300:
            raise EngineRejected(
                response.status_code, f"Unerwartete Antwort der Engine (HTTP {response.status_code})"
            )
        return response


def _detail(response: httpx.Response) -> str:
    """`detail` of an engine error response, or ""."""
    try:
        return str(response.json()["detail"])
    except (ValueError, KeyError, TypeError):
        return ""
