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
    client = TestClient(create_app(make_config(tmp_path), FakeTranscriber()), base_url="http://127.0.0.1")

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
    client = TestClient(create_app(make_config(tmp_path), transcriber), base_url="http://127.0.0.1")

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
    client = TestClient(create_app(make_config(tmp_path), transcriber), base_url="http://127.0.0.1")

    body = client.get("/api/health").json()

    assert body["status"] == "degraded"
    assert body["speaches"]["reachable"] is True
    assert body["speaches"]["model_available"] is False
    assert body["speaches"]["detail"] == "Modell fehlt oder wird noch geladen (erster Start)"


def test_diktat_returns_text_and_passes_language_and_vocabulary(tmp_path):
    fake = FakeTranscriber(text="Hallo VOXA.")
    client = TestClient(create_app(make_config(tmp_path), fake), base_url="http://127.0.0.1")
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
    client = TestClient(create_app(make_config(tmp_path), FakeTranscriber()), base_url="http://127.0.0.1")

    response = client.post("/api/diktat", files={"file": ("diktat.wav", b"", "audio/wav")})

    assert response.status_code == 400


def test_diktat_maps_transcriber_errors_to_502_and_503(tmp_path):
    class FailingTranscriber(FakeTranscriber):
        def transcribe(self, audio, filename, *, language, prompt):
            raise TranscriberError("boom")

    offline = TestClient(
        create_app(make_config(tmp_path), FakeTranscriber(reachable=False)),
        base_url="http://127.0.0.1",
    )
    failing = TestClient(create_app(make_config(tmp_path), FailingTranscriber()), base_url="http://127.0.0.1")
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


# -- Host and Origin (DNS rebinding, requests from foreign pages) -------------------


def test_only_local_and_configured_hosts_are_answered(tmp_path):
    client = TestClient(
        create_app(make_config(tmp_path, allowed_hosts=("voxa.firma.lan",)), FakeTranscriber()),
        base_url="http://127.0.0.1",
    )

    for host in ("127.0.0.1", "127.0.0.1:8080", "localhost", "localhost:8080", "voxa.firma.lan:8080"):
        assert client.get("/api/besprechungen", headers={"Host": host}).status_code == 200, host
        assert client.get("/besprechungen", headers={"Host": host}).status_code == 200, host
    for host in ("evil.example", "evil.example:8080", "127.0.0.1.evil.example", "testserver"):
        response = client.get("/api/besprechungen", headers={"Host": host})
        assert response.status_code == 400, host
        assert "Besprechungen" not in client.get("/besprechungen", headers={"Host": host}).text


def test_configured_hosts_come_from_the_environment(tmp_path):
    assert EngineConfig.from_env({}).allowed_hosts == ()
    config = EngineConfig.from_env({"VOXA_ALLOWED_HOSTS": " voxa.firma.lan , ,VOXA-Server"})
    assert config.allowed_hosts == ("voxa.firma.lan", "voxa-server")

    client = TestClient(create_app(make_config(tmp_path), FakeTranscriber()), base_url="http://127.0.0.1")
    assert client.get("/api/health", headers={"Host": "voxa.firma.lan"}).status_code == 400


def test_writing_requests_from_a_foreign_origin_are_refused(tmp_path):
    client = TestClient(
        create_app(make_config(tmp_path, allowed_hosts=("voxa.firma.lan",)), FakeTranscriber()),
        base_url="http://127.0.0.1",
    )
    besprechung_id = client.post("/api/besprechungen", json={"titel": "Bleibt"}).json()["id"]

    for origin in ("http://evil.example", "https://127.0.0.1.evil.example", "null"):
        headers = {"Origin": origin}
        assert client.post("/api/besprechungen", json={}, headers=headers).status_code == 403, origin
        assert client.delete(f"/api/besprechungen/{besprechung_id}", headers=headers).status_code == 403
        assert client.put("/api/fachbegriffe", json={"fachbegriffe": ["x"]}, headers=headers).status_code == 403
        assert client.post(f"/api/besprechungen/{besprechung_id}/abbrechen", headers=headers).status_code == 403
        umbenannt = client.patch(f"/api/besprechungen/{besprechung_id}", json={"titel": "Fremd"}, headers=headers)
        assert umbenannt.status_code == 403
    assert client.get(f"/api/besprechungen/{besprechung_id}").json()["titel"] == "Bleibt"
    assert len(client.get("/api/besprechungen").json()["besprechungen"]) == 1
    assert client.get("/api/fachbegriffe").json() == {"fachbegriffe": ["Kubernetes", "VOXA"]}
    # Reading stays possible for any Origin (the Host check guards it).
    assert client.get("/api/besprechungen", headers={"Origin": "http://evil.example"}).status_code == 200

    # The own Web-UI (any allowed host, any port) and clients without Origin may write.
    for origin in ("http://127.0.0.1:8080", "http://localhost:8080", "http://voxa.firma.lan"):
        assert client.post("/api/besprechungen", json={}, headers={"Origin": origin}).status_code == 201, origin
    assert client.post("/api/besprechungen", json={}).status_code == 201
    assert client.patch(
        f"/api/besprechungen/{besprechung_id}", json={"titel": "Eigen"}, headers={"Origin": "http://127.0.0.1:8080"}
    ).status_code == 200
    assert client.delete(
        f"/api/besprechungen/{besprechung_id}", headers={"Origin": "http://127.0.0.1:8080"}
    ).status_code == 204


# -- Titel ------------------------------------------------------------------------


def test_patch_renames_and_the_title_shows_in_list_and_detail(tmp_path):
    client = TestClient(create_app(make_config(tmp_path), FakeTranscriber()), base_url="http://127.0.0.1")
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    assert client.get(f"/api/besprechungen/{besprechung_id}").json()["titel"] is None

    response = client.patch(f"/api/besprechungen/{besprechung_id}", json={"titel": "  Jour fixe  "})
    assert response.status_code == 200
    assert response.json()["titel"] == "Jour fixe"  # trimmed
    assert client.get(f"/api/besprechungen/{besprechung_id}").json()["titel"] == "Jour fixe"
    assert [b["titel"] for b in client.get("/api/besprechungen").json()["besprechungen"]] == ["Jour fixe"]
    assert "<h1>Jour fixe</h1>" in client.get(f"/besprechungen/{besprechung_id}").text
    # Renaming works in every status, e.g. after the Besprechung was discarded.
    client.post(f"/api/besprechungen/{besprechung_id}/abbrechen")
    assert client.patch(f"/api/besprechungen/{besprechung_id}", json={"titel": "Verworfen"}).status_code == 200
    assert client.patch("/api/besprechungen/unbekannt", json={"titel": "x"}).status_code == 404


def test_patch_refuses_empty_and_too_long_titles(tmp_path):
    client = TestClient(create_app(make_config(tmp_path), FakeTranscriber()), base_url="http://127.0.0.1")
    besprechung_id = client.post("/api/besprechungen", json={"titel": "Bleibt"}).json()["id"]

    for titel in ("", "   ", "x" * 201):
        response = client.patch(f"/api/besprechungen/{besprechung_id}", json={"titel": titel})
        assert response.status_code == 422, titel
        assert isinstance(response.json()["detail"], str)  # readable in the Web-UI
    assert client.patch(f"/api/besprechungen/{besprechung_id}", json={}).status_code == 422
    assert client.get(f"/api/besprechungen/{besprechung_id}").json()["titel"] == "Bleibt"
    assert client.patch(f"/api/besprechungen/{besprechung_id}", json={"titel": "x" * 200}).status_code == 200


def test_anlegen_trims_the_title_and_keeps_an_empty_one_untitled(tmp_path):
    client = TestClient(create_app(make_config(tmp_path), FakeTranscriber()), base_url="http://127.0.0.1")
    assert client.post("/api/besprechungen", json={"titel": " Planung "}).json()["titel"] == "Planung"
    assert client.post("/api/besprechungen", json={"titel": "  "}).json()["titel"] is None
    assert client.post("/api/besprechungen", json={"titel": "x" * 201}).status_code == 422


def test_diktat_without_model_is_503_modell_fehlt(tmp_path):
    client = TestClient(
        create_app(make_config(tmp_path), FakeTranscriber(model_available=False)),
        base_url="http://127.0.0.1",
    )

    response = client.post("/api/diktat", files={"file": ("diktat.wav", synthetic_wav(), "audio/wav")})

    assert response.status_code == 503
    assert response.json()["detail"].startswith("Modell fehlt")
    health = client.get("/api/health").json()
    assert health["status"] == "degraded"
    assert health["speaches"]["detail"] == "Modell fehlt oder wird noch geladen (erster Start)"
