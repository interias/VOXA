"""HTTP client for the VOXA engine (`/api/diktat`, `/api/health`)."""

from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

logger = logging.getLogger(__name__)

DIKTAT_TIMEOUT_SECONDS = 120.0


class EngineError(RuntimeError):
    """Engine call failed; the message is short and shown in the overlay."""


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
            raise EngineError("Engine nicht erreichbar") from exc
        if response.status_code != 200:
            logger.warning("Engine-Fehler %s: %s", response.status_code, response.text[:300])
            message = _STATUS_MESSAGES.get(response.status_code)
            raise EngineError(message or f"Engine-Fehler (HTTP {response.status_code})")
        try:
            body = response.json()
            return DiktatResult(
                str(body["text"]), body.get("language"), body.get("elapsed_ms")
            )
        except (ValueError, KeyError, TypeError) as exc:
            raise EngineError("Unerwartete Antwort der Engine") from exc

    def health(self) -> dict | None:
        """Health document, or None when the engine is not reachable."""
        try:
            response = self._client.get("/api/health", timeout=5.0)
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError):
            return None
