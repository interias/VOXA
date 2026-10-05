from __future__ import annotations

import httpx
import pytest

from voxa_engine.transcriber import Segment, SpeachesTranscriber, TranscriberError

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
