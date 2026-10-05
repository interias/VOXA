"""Transcription seam: the engine only talks to `/v1/audio/transcriptions` (ADR 0001)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

import httpx


@dataclass(frozen=True, slots=True)
class Segment:
    start: float
    end: float
    text: str


@dataclass(frozen=True, slots=True)
class TranscriptionResult:
    text: str
    segments: tuple[Segment, ...] = ()
    language: str | None = None
    duration: float | None = None


@dataclass(frozen=True, slots=True)
class TranscriberHealth:
    reachable: bool
    model: str
    model_available: bool
    device: str
    detail: str | None = None


class TranscriberError(Exception):
    """Raised when the transcription server fails.

    `unavailable` is True when the server could not be reached at all.
    """

    def __init__(self, message: str, *, unavailable: bool = False) -> None:
        super().__init__(message)
        self.unavailable = unavailable


class Transcriber(Protocol):
    def transcribe(
        self,
        audio: bytes,
        filename: str,
        *,
        language: str,
        prompt: str,
    ) -> TranscriptionResult: ...

    def health(self) -> TranscriberHealth: ...


class SpeachesTranscriber:
    """Client for speaches (or any OpenAI-compatible transcription server)."""

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        device: str = "cpu",
        timeout_seconds: float = 120.0,
        client: httpx.Client | None = None,
    ) -> None:
        self._model = model
        self._device = device
        self._client = client or httpx.Client(
            base_url=base_url, timeout=timeout_seconds
        )

    def close(self) -> None:
        self._client.close()

    def transcribe(
        self,
        audio: bytes,
        filename: str,
        *,
        language: str,
        prompt: str,
    ) -> TranscriptionResult:
        data = {
            "model": self._model,
            "language": language,
            "response_format": "verbose_json",
        }
        if prompt:
            data["prompt"] = prompt
        try:
            response = self._client.post(
                "/v1/audio/transcriptions",
                files={"file": (filename, audio, "application/octet-stream")},
                data=data,
            )
        except httpx.HTTPError as exc:
            raise TranscriberError(
                f"speaches not reachable: {exc}", unavailable=True
            ) from exc
        if response.status_code != 200:
            raise TranscriberError(
                f"speaches returned {response.status_code}: {response.text[:300]}"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise TranscriberError("speaches returned invalid JSON") from exc
        return _parse_verbose_json(payload)

    def health(self) -> TranscriberHealth:
        try:
            self._client.get("/health").raise_for_status()
            models = self._client.get("/v1/models")
            models.raise_for_status()
            model_ids = {item.get("id") for item in models.json().get("data", [])}
        except (httpx.HTTPError, ValueError, AttributeError) as exc:
            return TranscriberHealth(
                reachable=False,
                model=self._model,
                model_available=False,
                device=self._device,
                detail=str(exc) or type(exc).__name__,
            )
        return TranscriberHealth(
            reachable=True,
            model=self._model,
            model_available=self._model in model_ids,
            device=self._device,
        )


def _parse_verbose_json(payload: dict) -> TranscriptionResult:
    segments = tuple(
        Segment(
            start=float(item.get("start", 0.0)),
            end=float(item.get("end", 0.0)),
            text=str(item.get("text", "")).strip(),
        )
        for item in payload.get("segments") or []
    )
    duration = payload.get("duration")
    return TranscriptionResult(
        text=str(payload.get("text", "")).strip(),
        segments=segments,
        language=payload.get("language"),
        duration=float(duration) if duration is not None else None,
    )


@dataclass(frozen=True, slots=True)
class TranscriptionCall:
    audio: bytes
    filename: str
    language: str
    prompt: str


@dataclass
class FakeTranscriber:
    """Fixed transcripts for tests: no GPU, no network."""

    text: str = "Das ist ein Test."
    segments: tuple[Segment, ...] = (Segment(0.0, 1.5, "Das ist ein Test."),)
    reachable: bool = True
    model: str = "fake-model"
    device: str = "fake"
    calls: list[TranscriptionCall] = field(default_factory=list)
    # Optional per-call segments by filename; overrides `text` and `segments`.
    segments_for: Callable[[str], tuple[Segment, ...]] | None = None

    def transcribe(
        self,
        audio: bytes,
        filename: str,
        *,
        language: str,
        prompt: str,
    ) -> TranscriptionResult:
        self.calls.append(TranscriptionCall(audio, filename, language, prompt))
        if not self.reachable:
            raise TranscriberError("fake transcriber offline", unavailable=True)
        text, segments = self.text, self.segments
        if self.segments_for is not None:
            segments = tuple(self.segments_for(filename))
            text = " ".join(segment.text for segment in segments)
        duration = segments[-1].end if segments else None
        return TranscriptionResult(
            text=text, segments=segments, language=language, duration=duration
        )

    def health(self) -> TranscriberHealth:
        return TranscriberHealth(
            reachable=self.reachable,
            model=self.model,
            model_available=self.reachable,
            device=self.device,
            detail=None if self.reachable else "fake transcriber offline",
        )
