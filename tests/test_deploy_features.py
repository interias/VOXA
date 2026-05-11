from __future__ import annotations

from unittest.mock import MagicMock, patch

from app.core.config import build_config
from app.services.transcript_refine_service import RefineSettings, TranscriptRefineService


def test_build_config_server_mode_sets_placeholder_microphone(monkeypatch):
    monkeypatch.setattr("app.core.config.load_dotenv", lambda _path: {})
    monkeypatch.setenv("VOXA_SERVER_MODE", "1")
    monkeypatch.setenv("DICTATE_TRANSCRIPTION_BACKEND", "faster_whisper")
    monkeypatch.delenv("DICTATE_AUDIO_DEVICE", raising=False)

    cfg = build_config()

    assert cfg.server_mode is True
    assert cfg.audio_device == "server"


def test_transcript_refine_disabled_returns_none_tuple():
    settings = RefineSettings(
        enabled=False,
        base_url="http://ignored",
        model="",
        api_key=None,
        timeout_seconds=30.0,
        num_predict=None,
        verify_tls=True,
        chat_path="/api/chat",
    )
    svc = TranscriptRefineService(settings)
    refined, err = svc.refine("irgendein text")
    assert refined is None
    assert err is None


def test_transcript_refine_calls_ollama_chat_and_returns_trimmed_content():
    settings = RefineSettings(
        enabled=True,
        base_url="http://ollama.test",
        model="mistral",
        api_key=None,
        timeout_seconds=30.0,
        num_predict=None,
        verify_tls=True,
        chat_path="/api/chat",
    )
    svc = TranscriptRefineService(settings, system_prompt="Sys")

    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()
    mock_resp.json.return_value = {"message": {"content": "  Ausgabe  \n"}}

    mock_client_instance = MagicMock()
    mock_client_instance.__enter__.return_value = mock_client_instance
    mock_client_instance.__exit__.return_value = None
    mock_client_instance.post.return_value = mock_resp

    with patch(
        "app.services.transcript_refine_service.httpx.Client",
        return_value=mock_client_instance,
    ):
        refined, err = svc.refine("rohtext")

    assert refined == "Ausgabe"
    assert err is None
    mock_client_instance.post.assert_called_once()
    args, kwargs = mock_client_instance.post.call_args
    assert args[0] == "http://ollama.test/api/chat"
    body = kwargs["json"]
    assert body["model"] == "mistral"
    assert body["stream"] is False
    assert body["messages"][0]["role"] == "system"
