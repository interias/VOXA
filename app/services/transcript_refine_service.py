from __future__ import annotations

from dataclasses import dataclass

import httpx

from app.core.config import get_settings, parse_bool, parse_float, parse_int


DEFAULT_REFINE_SYSTEM = (
    "Du bist ein Korrektor fuer deutschsprachige Transkripte. "
    "Bereinige Fuellwoerter nur wenn noetig, setze sinnvolle Satzzeichen, "
    "behalte Fachbegriffe und Eigennamen bei. Gib nur den bereinigten Text zurueck, ohne Kommentar."
)


@dataclass(frozen=True, slots=True)
class RefineSettings:
    enabled: bool
    base_url: str
    model: str
    api_key: str | None
    timeout_seconds: float
    num_predict: int | None
    verify_tls: bool
    chat_path: str


def load_refine_settings() -> RefineSettings:
    settings = get_settings()
    model = (settings.get("VOXA_OLLAMA_MODEL") or "").strip()
    enabled = parse_bool(settings.get("VOXA_REFINE_ENABLED"), default=False)
    base = (settings.get("VOXA_OLLAMA_BASE_URL") or "https://ollama.breuckmann.app").rstrip(
        "/"
    )
    api_key_raw = (settings.get("VOXA_OLLAMA_API_KEY") or "").strip()
    chat_path_raw = (settings.get("VOXA_OLLAMA_CHAT_PATH") or "/api/chat").strip()
    chat_path = chat_path_raw if chat_path_raw.startswith("/") else f"/{chat_path_raw}"
    timeout_seconds = parse_float(settings.get("VOXA_OLLAMA_TIMEOUT_SECONDS"), default=600.0)
    num_predict: int | None = None
    raw_np = (settings.get("VOXA_OLLAMA_NUM_PREDICT") or "").strip()
    if raw_np:
        num_predict = max(1, parse_int(raw_np, default=4096))
    verify_tls = not parse_bool(
        settings.get("VOXA_OLLAMA_INSECURE_SKIP_VERIFY"),
        default=False,
    )
    return RefineSettings(
        enabled=enabled and bool(model),
        base_url=base,
        model=model,
        api_key=api_key_raw or None,
        timeout_seconds=max(10.0, timeout_seconds),
        num_predict=num_predict,
        verify_tls=verify_tls,
        chat_path=chat_path,
    )


class TranscriptRefineService:
    """Post-processing via Ollama native HTTP API (`POST /api/chat`)."""

    def __init__(
        self,
        settings: RefineSettings | None = None,
        *,
        system_prompt: str | None = None,
    ) -> None:
        self._settings = settings or load_refine_settings()
        env = get_settings()
        self._system_prompt = (
            system_prompt
            or env.get("VOXA_REFINE_SYSTEM_PROMPT")
            or DEFAULT_REFINE_SYSTEM
        )

    @property
    def enabled(self) -> bool:
        return self._settings.enabled

    def refine(self, raw_transcript: str) -> tuple[str | None, str | None]:
        """Returns (refined_text, error_message). Both None if refine is disabled or input empty."""
        text = raw_transcript.strip()
        if not self._settings.enabled or not text:
            return (None, None)

        url = f"{self._settings.base_url}{self._settings.chat_path}"
        headers = {"Content-Type": "application/json"}
        if self._settings.api_key:
            headers["Authorization"] = f"Bearer {self._settings.api_key}"

        payload: dict[str, object] = {
            "model": self._settings.model,
            "messages": [
                {"role": "system", "content": self._system_prompt},
                {
                    "role": "user",
                    "content": (
                        "Bitte ueberarbeite das folgende Rohtranskript zu klarem, lesbarem Text:\n\n"
                        + text
                    ),
                },
            ],
            "stream": False,
        }
        if self._settings.num_predict is not None:
            payload["options"] = {"num_predict": self._settings.num_predict}

        try:
            with httpx.Client(
                timeout=self._settings.timeout_seconds,
                verify=self._settings.verify_tls,
            ) as client:
                response = client.post(url, headers=headers, json=payload)
                response.raise_for_status()
                data = response.json()
        except Exception as exc:
            return (None, str(exc))

        message = data.get("message") if isinstance(data, dict) else None
        content = ""
        if isinstance(message, dict):
            raw_content = message.get("content")
            content = str(raw_content).strip() if raw_content is not None else ""
        if not content:
            return (None, "Ollama-Antwort ohne Textinhalt")
        return (content, None)
