from __future__ import annotations

from fastapi.testclient import TestClient

from app.api import create_app


def test_dashboard_pages_render(tmp_path, monkeypatch):
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    (work_dir / "whisper-cli.exe").write_text("stub", encoding="utf-8")
    (work_dir / "ggml-base.bin").write_text("stub", encoding="utf-8")
    (work_dir / "ffmpeg.exe").write_text("stub", encoding="utf-8")

    monkeypatch.setenv("DICTATE_WORKDIR", str(work_dir))
    monkeypatch.setenv("DICTATE_AUDIO_DEVICE", "Mic")
    monkeypatch.setenv("DICTATE_WHISPER_EXE", str(work_dir / "whisper-cli.exe"))
    monkeypatch.setenv("DICTATE_MODEL_FILE", str(work_dir / "ggml-base.bin"))
    monkeypatch.setenv("DICTATE_FFMPEG", str(work_dir / "ffmpeg.exe"))

    app = create_app(database_path=tmp_path / "voxa.sqlite3", device_probe=lambda _config: ["Mic"])
    client = TestClient(app)

    for path, needle in [
        ("/", "VOXA"),
        ("/transcriptions", "MP4 transkribieren"),
        ("/sessions", "Sessions"),
        ("/metrics", "Metrics"),
        ("/diagnostics", "Diagnostik"),
        ("/settings", "Settings"),
    ]:
        response = client.get(path)
        assert response.status_code == 200
        assert needle in response.text

    overview = client.get("/")
    assert '/static/favicon.ico' in overview.text
    assert '/static/voxa-icon-32.png' in overview.text

    favicon = client.get("/static/favicon.ico")
    assert favicon.status_code == 200

    icon_192 = client.get("/static/voxa-icon-192.png")
    assert icon_192.status_code == 200
