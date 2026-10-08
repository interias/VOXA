"""Engine client against a fake engine (httpx.MockTransport) and the real engine app."""

from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest

from voxa_client.audio import wav_bytes
from voxa_client.engine import EngineClient, EngineError, EngineUnavailable

WAV = wav_bytes(b"\x00\x00" * 1600, 16000)


def client_for(handler) -> EngineClient:
    return EngineClient("http://engine:8080/", transport=httpx.MockTransport(handler))


def test_diktat_posts_multipart_file_and_returns_text():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = request.read()
        return httpx.Response(200, json={"text": "Hallo Welt.", "language": "de", "elapsed_ms": 180})

    result = client_for(handler).diktat(WAV)
    assert result.text == "Hallo Welt." and result.language == "de" and result.elapsed_ms == 180
    assert seen["url"] == "http://engine:8080/api/diktat"
    assert b'name="file"; filename="diktat.wav"' in seen["body"]
    assert WAV in seen["body"]


@pytest.mark.parametrize(
    "status, message",
    [
        (400, "Leeres Diktat"),
        (502, "Spracherkennung fehlgeschlagen"),
        (503, "Spracherkennung nicht erreichbar"),
        (500, "Engine-Fehler (HTTP 500)"),
    ],
)
def test_error_status_gives_short_message(status, message):
    client = client_for(lambda request: httpx.Response(status, json={"detail": "x"}))
    with pytest.raises(EngineError, match=message.replace("(", r"\(").replace(")", r"\)")):
        client.diktat(WAV)


def test_connection_error():
    def refuse(request):
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(EngineError, match="Engine nicht erreichbar"):
        client_for(refuse).diktat(WAV)


def test_timeout():
    def slow(request):
        raise httpx.ReadTimeout("timeout", request=request)

    with pytest.raises(EngineError, match="Engine antwortet nicht"):
        client_for(slow).diktat(WAV)


def test_unexpected_body():
    with pytest.raises(EngineError, match="Unerwartete Antwort"):
        client_for(lambda request: httpx.Response(200, text="<html>")).diktat(WAV)


def test_web_url_and_health():
    client = client_for(lambda request: httpx.Response(200, json={"status": "ok"}))
    assert client.web_url == "http://engine:8080/"
    assert client.health() == {"status": "ok"}

    def refuse(request):
        raise httpx.ConnectError("down", request=request)

    assert client_for(refuse).health() is None


def test_contract_with_real_engine_app(tmp_path):
    """The client speaks the real /api/diktat of the engine (FakeTranscriber, no network)."""
    engine_dir = str(Path(__file__).resolve().parents[2] / "engine")
    if engine_dir not in sys.path:
        sys.path.insert(0, engine_dir)
    from fastapi.testclient import TestClient
    from voxa_engine.app import create_app
    from voxa_engine.config import EngineConfig
    from voxa_engine.transcriber import FakeTranscriber

    transcriber = FakeTranscriber(text="Das ist ein Diktat.")
    config = EngineConfig(database_path=tmp_path / "engine.sqlite3")
    with TestClient(create_app(config, transcriber)) as test_client:
        client = EngineClient("http://127.0.0.1", transport=test_client._transport)
        assert client.diktat(WAV).text == "Das ist ein Diktat."
        assert transcriber.calls[0].audio == WAV
        with pytest.raises(EngineError, match="Leeres Diktat"):
            client.diktat(b"")
        transcriber.reachable = False
        with pytest.raises(EngineError, match="Spracherkennung nicht erreichbar"):
            client.diktat(WAV)


def test_missing_model_is_unavailable_with_a_short_message():
    client = client_for(lambda request: httpx.Response(
        503, json={"detail": "Modell fehlt oder wird noch geladen (erster Start)"}))
    with pytest.raises(EngineUnavailable) as missing:
        client.diktat(WAV)
    assert str(missing.value) == "Modell fehlt"


def test_missing_model_with_the_real_engine_app(tmp_path):
    engine_dir = str(Path(__file__).resolve().parents[2] / "engine")
    if engine_dir not in sys.path:
        sys.path.insert(0, engine_dir)
    from fastapi.testclient import TestClient
    from voxa_engine.app import create_app
    from voxa_engine.config import EngineConfig
    from voxa_engine.transcriber import FakeTranscriber

    config = EngineConfig(database_path=tmp_path / "engine.sqlite3")
    with TestClient(create_app(config, FakeTranscriber(model_available=False))) as test_client:
        client = EngineClient("http://127.0.0.1", transport=test_client._transport)
        with pytest.raises(EngineUnavailable, match="^Modell fehlt$"):
            client.diktat(WAV)
