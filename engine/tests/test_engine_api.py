from __future__ import annotations

import io
import sqlite3
import wave

import httpx
from fastapi.testclient import TestClient

from voxa_engine.app import create_app
from voxa_engine.config import EngineConfig
from voxa_engine.db import DEFAULT_USER_ID
from voxa_engine.transcriber import FakeTranscriber, SpeachesTranscriber, TranscriberError


def synthetic_wav(seconds: float = 0.5, rate: int = 16000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(rate)
        wav_file.writeframes(b"\x00\x00" * int(seconds * rate))
    return buffer.getvalue()


def make_config(tmp_path, **overrides) -> EngineConfig:
    values = {
        "database_path": tmp_path / "data" / "engine.sqlite3",
        "vocabulary": ("Kubernetes", "VOXA"),
    }
    values.update(overrides)
    return EngineConfig(**values)


def test_health_reports_engine_and_speaches_with_fake(tmp_path):
    client = TestClient(create_app(make_config(tmp_path), FakeTranscriber()))

    response = client.get("/api/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["engine"]["status"] == "ok"
    assert body["speaches"]["reachable"] is True
    assert body["speaches"]["model"] == "fake-model"
    assert body["speaches"]["device"] == "fake"


def test_health_degrades_when_speaches_is_unreachable(tmp_path):
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    transcriber = SpeachesTranscriber(
        "http://speaches:8000",
        "some-model",
        device="cuda",
        client=httpx.Client(
            base_url="http://speaches:8000", transport=httpx.MockTransport(refuse)
        ),
    )
    client = TestClient(create_app(make_config(tmp_path), transcriber))

    response = client.get("/api/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "degraded"
    assert body["engine"]["status"] == "ok"
    assert body["speaches"]["reachable"] is False
    assert body["speaches"]["model"] == "some-model"
    assert body["speaches"]["device"] == "cuda"
    assert "connection refused" in body["speaches"]["detail"]


def test_health_degrades_when_model_is_missing(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "other-model"}]})
        return httpx.Response(200, text="OK")

    transcriber = SpeachesTranscriber(
        "http://speaches:8000",
        "some-model",
        client=httpx.Client(
            base_url="http://speaches:8000", transport=httpx.MockTransport(handler)
        ),
    )
    client = TestClient(create_app(make_config(tmp_path), transcriber))

    body = client.get("/api/health").json()

    assert body["status"] == "degraded"
    assert body["speaches"]["reachable"] is True
    assert body["speaches"]["model_available"] is False


def test_diktat_returns_text_and_passes_language_and_vocabulary(tmp_path):
    fake = FakeTranscriber(text="Hallo VOXA.")
    client = TestClient(create_app(make_config(tmp_path), fake))
    audio = synthetic_wav()

    response = client.post(
        "/api/diktat", files={"file": ("diktat.wav", audio, "audio/wav")}
    )

    assert response.status_code == 200
    assert response.json()["text"] == "Hallo VOXA."
    assert response.json()["language"] == "de"
    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call.audio == audio
    assert call.filename == "diktat.wav"
    assert call.language == "de"
    assert call.prompt == "Kubernetes, VOXA"


def test_diktat_rejects_empty_upload(tmp_path):
    client = TestClient(create_app(make_config(tmp_path), FakeTranscriber()))

    response = client.post("/api/diktat", files={"file": ("diktat.wav", b"", "audio/wav")})

    assert response.status_code == 400


def test_diktat_maps_transcriber_errors_to_502_and_503(tmp_path):
    class FailingTranscriber(FakeTranscriber):
        def transcribe(self, audio, filename, *, language, prompt):
            raise TranscriberError("boom")

    offline = TestClient(
        create_app(make_config(tmp_path), FakeTranscriber(reachable=False))
    )
    failing = TestClient(create_app(make_config(tmp_path), FailingTranscriber()))
    files = {"file": ("diktat.wav", synthetic_wav(), "audio/wav")}

    assert offline.post("/api/diktat", files=files).status_code == 503
    assert failing.post("/api/diktat", files=files).status_code == 502


def test_database_has_default_user(tmp_path):
    config = make_config(tmp_path)
    app = create_app(config, FakeTranscriber())

    assert app.state.user_id == DEFAULT_USER_ID
    connection = sqlite3.connect(config.database_path)
    rows = connection.execute("SELECT id FROM users").fetchall()
    connection.close()
    assert rows == [(DEFAULT_USER_ID,)]


def test_config_reads_environment():
    config = EngineConfig.from_env(
        {
            "VOXA_SPEACHES_URL": "http://localhost:9000/",
            "VOXA_STT_MODEL": "m",
            "VOXA_VOCABULARY": " Kubernetes , ,VOXA",
            "VOXA_SPEACHES_DEVICE": "cuda",
            "VOXA_DATABASE_PATH": "/data/x.sqlite3",
        }
    )

    assert config.speaches_url == "http://localhost:9000"
    assert config.model == "m"
    assert config.language == "de"
    assert config.vocabulary == ("Kubernetes", "VOXA")
    assert config.speaches_device == "cuda"
    assert str(config.database_path).replace("\\", "/") == "/data/x.sqlite3"
