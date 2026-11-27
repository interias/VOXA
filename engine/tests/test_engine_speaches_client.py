from __future__ import annotations

import httpx
import pytest

import socket
import threading
import time

from voxa_engine.transcriber import (
    MODEL_MISSING,
    Segment,
    SpeachesTranscriber,
    TranscriberError,
)

BASE_URL = "http://speaches:8000"


def make_transcriber(handler) -> SpeachesTranscriber:
    client = httpx.Client(base_url=BASE_URL, transport=httpx.MockTransport(handler))
    return SpeachesTranscriber(BASE_URL, "deepdml/faster-whisper-large-v3-turbo-ct2", client=client)


def multipart_fields(request: httpx.Request) -> dict[str, bytes]:
    content_type = request.headers["content-type"]
    boundary = content_type.split("boundary=")[1].encode()
    fields: dict[str, bytes] = {}
    for part in request.content.split(b"--" + boundary):
        if b"\r\n\r\n" not in part:
            continue
        headers, value = part.split(b"\r\n\r\n", 1)
        name = headers.split(b'name="')[1].split(b'"')[0].decode()
        fields[name] = value.rstrip(b"\r\n")
    return fields


def test_transcribe_sends_openai_multipart_request_and_parses_segments():
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        request.read()
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "text": " Hallo Welt. Zweiter Satz. ",
                "language": "de",
                "duration": 3.2,
                "segments": [
                    {"id": 0, "start": 0.0, "end": 1.4, "text": " Hallo Welt."},
                    {"id": 1, "start": 1.4, "end": 3.2, "text": " Zweiter Satz."},
                ],
            },
        )

    result = make_transcriber(handler).transcribe(
        b"RIFFfake", "diktat.wav", language="de", prompt="Kubernetes, VOXA"
    )

    request = captured[0]
    assert request.method == "POST"
    assert request.url.path == "/v1/audio/transcriptions"
    assert request.headers["content-type"].startswith("multipart/form-data")
    fields = multipart_fields(request)
    assert fields["file"] == b"RIFFfake"
    assert fields["model"] == b"deepdml/faster-whisper-large-v3-turbo-ct2"
    assert fields["language"] == b"de"
    assert fields["prompt"] == b"Kubernetes, VOXA"
    assert fields["response_format"] == b"verbose_json"
    assert b'filename="diktat.wav"' in request.content

    assert result.text == "Hallo Welt. Zweiter Satz."
    assert result.segments == (
        Segment(0.0, 1.4, "Hallo Welt."),
        Segment(1.4, 3.2, "Zweiter Satz."),
    )
    assert result.language == "de"
    assert result.duration == 3.2


def test_transcribe_reads_the_confidence_values_of_each_segment():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "text": "Hallo. Danke.",
                "segments": [
                    {
                        "start": 0.0,
                        "end": 1.0,
                        "text": " Hallo.",
                        "avg_logprob": -0.25,
                        "compression_ratio": 1.1,
                        "no_speech_prob": 0.02,
                    },
                    # A server that does not report them: no values, not zero.
                    {"start": 1.0, "end": 2.0, "text": " Danke."},
                ],
            },
        )

    result = make_transcriber(handler).transcribe(b"RIFFfake", "a.wav", language="de", prompt="")

    assert result.segments == (
        Segment(0.0, 1.0, "Hallo.", avg_logprob=-0.25, compression_ratio=1.1, no_speech_prob=0.02),
        Segment(1.0, 2.0, "Danke."),
    )
    assert result.segments[1].compression_ratio is None


def test_transcribe_omits_empty_prompt():
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        request.read()
        captured.append(request)
        return httpx.Response(200, json={"text": "ok"})

    make_transcriber(handler).transcribe(b"x", "a.wav", language="de", prompt="")

    assert "prompt" not in multipart_fields(captured[0])


def test_transcribe_raises_on_server_error_and_on_unreachable_server():
    def server_error(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="model failed")

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(TranscriberError) as failed:
        make_transcriber(server_error).transcribe(b"x", "a.wav", language="de", prompt="")
    assert failed.value.unavailable is False

    with pytest.raises(TranscriberError) as offline:
        make_transcriber(refuse).transcribe(b"x", "a.wav", language="de", prompt="")
    assert offline.value.unavailable is True


def test_health_reports_whether_model_is_available():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, text="OK")
        if request.url.path == "/v1/models":
            return httpx.Response(
                200,
                json={"data": [{"id": "deepdml/faster-whisper-large-v3-turbo-ct2"}]},
            )
        return httpx.Response(404)

    health = make_transcriber(handler).health()

    assert health.reachable is True
    assert health.model_available is True
    assert health.detail is None


def test_health_names_the_missing_model():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": "other-model"}]})

    health = make_transcriber(handler).health()

    assert health.reachable is True and health.model_available is False
    assert health.detail == MODEL_MISSING == "Modell fehlt oder wird noch geladen (erster Start)"


def test_transcribe_404_means_the_model_is_missing():
    def missing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"detail": "Model 'x' is not installed locally."})

    with pytest.raises(TranscriberError) as failed:
        make_transcriber(missing).transcribe(b"x", "a.wav", language="de", prompt="")
    assert failed.value.model_missing is True and failed.value.unavailable is False
    assert str(failed.value) == MODEL_MISSING


class HangingServer:
    """Accepts connections on 127.0.0.1 and never answers (speaches hangs)."""

    def __init__(self) -> None:
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.listener.getsockname()[1]}"
        self.connections: list[socket.socket] = []
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                self.connections.append(self.listener.accept()[0])
            except OSError:
                return

    def close(self) -> None:
        self.listener.close()
        for connection in self.connections:
            connection.close()


def health_within(transcriber, seconds: float):
    """Health in a thread: a missing timeout fails the test instead of hanging it."""
    result: list = []
    started = time.monotonic()
    thread = threading.Thread(target=lambda: result.append(transcriber.health()), daemon=True)
    thread.start()
    thread.join(seconds)
    return result, time.monotonic() - started


def test_health_gives_up_after_its_own_timeout_when_speaches_hangs():
    server = HangingServer()
    try:
        # The transcription timeout stays long; health must not wait for it.
        transcriber = SpeachesTranscriber(server.url, "some-model", timeout_seconds=120)
        result, elapsed = health_within(transcriber, 6.0)
    finally:
        server.close()

    assert result, "health did not answer"
    assert elapsed < 4.0
    assert result[0].reachable is False and result[0].model_available is False


def test_api_health_answers_within_4_seconds_when_speaches_hangs(tmp_path):
    from fastapi.testclient import TestClient

    from voxa_engine.app import create_app
    from voxa_engine.config import EngineConfig

    server = HangingServer()
    config = EngineConfig(database_path=tmp_path / "engine.sqlite3", speaches_url=server.url)
    result: list = []
    try:
        with TestClient(create_app(config), base_url="http://127.0.0.1") as client:
            started = time.monotonic()
            thread = threading.Thread(
                target=lambda: result.append(client.get("/api/health")), daemon=True
            )
            thread.start()
            thread.join(6.0)
            elapsed = time.monotonic() - started
            server.close()  # ends a request still hanging before the app shuts down
    finally:
        server.close()

    assert result, "/api/health did not answer"
    assert elapsed < 4.0
    body = result[0].json()
    assert body["status"] == "degraded" and body["speaches"]["reachable"] is False
