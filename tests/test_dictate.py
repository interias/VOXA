from pathlib import Path
from dataclasses import replace
import io
import subprocess
import types

import pytest

import dictate
import app.core.audio as audio_core
import app.core.config as config_core
import app.core.injection as injection_core
import app.core.transcription as transcription_core
import app.main as app_main


def test_load_dotenv_parses_simple_key_values(tmp_path):
    dotenv_file = tmp_path / ".env"
    dotenv_file.write_text(
        "# comment\nDICTATE_LANGUAGE=de\nDICTATE_AUDIO_DEVICE=\"USB Mic\"\n",
        encoding="utf-8",
    )

    values = config_core.load_dotenv(dotenv_file)

    assert values["DICTATE_LANGUAGE"] == "de"
    assert values["DICTATE_AUDIO_DEVICE"] == "USB Mic"


def test_get_settings_prefers_process_environment(monkeypatch, tmp_path):
    dotenv_file = tmp_path / ".env"
    dotenv_file.write_text("DICTATE_LANGUAGE=de\n", encoding="utf-8")

    monkeypatch.setattr(config_core, "get_default_work_dir", lambda: tmp_path)
    monkeypatch.setenv("DICTATE_LANGUAGE", "en")

    settings = config_core.get_settings()

    assert settings["DICTATE_LANGUAGE"] == "en"


def make_config(tmp_path: Path) -> dictate.DictationConfig:
    return config_core.DictationConfig(
        work_dir=tmp_path,
        raw_recording_file=tmp_path / "recording.raw",
        recording_file=tmp_path / "recording.wav",
        pid_file=tmp_path / "ffmpeg.pid",
        transcript_file=tmp_path / "transcript.txt",
        whisper_exe=tmp_path / "whisper-cli.exe",
        model_file=tmp_path / "ggml-base.bin",
        audio_device="Test Microphone",
        language="de",
        ffmpeg_exe="ffmpeg",
    )


def test_ffmpeg_audio_input():
    assert audio_core.ffmpeg_audio_input("Test Microphone") == "audio=Test Microphone"


def test_resolve_ffmpeg_executable_uses_registry_fallback(monkeypatch):
    monkeypatch.setattr(config_core.shutil, "which", lambda name: None)
    monkeypatch.setattr(
        config_core, "_registry_path_entries", lambda: [r"C:\Tools\ffmpeg\bin"]
    )
    monkeypatch.setattr(
        config_core,
        "_find_executable_in_directories",
        lambda name, dirs: r"C:\Tools\ffmpeg\bin\ffmpeg.exe",
    )

    assert (
        config_core.resolve_ffmpeg_executable(None) == r"C:\Tools\ffmpeg\bin\ffmpeg.exe"
    )


def test_dictation_config_validate_rejects_empty_audio_device(tmp_path):
    config = config_core.DictationConfig(
        work_dir=tmp_path,
        raw_recording_file=tmp_path / "recording.raw",
        recording_file=tmp_path / "recording.wav",
        pid_file=tmp_path / "ffmpeg.pid",
        transcript_file=tmp_path / "transcript.txt",
        whisper_exe=tmp_path / "whisper-cli.exe",
        model_file=tmp_path / "ggml-base.bin",
        audio_device="   ",
        language="de",
        ffmpeg_exe="ffmpeg",
    )

    with pytest.raises(ValueError, match="Audio-Geraet"):
        config.validate()


def test_build_config_applies_defaults_and_validation(monkeypatch, tmp_path):
    monkeypatch.setattr(
        config_core,
        "get_settings",
        lambda: {
            "DICTATE_WORKDIR": str(tmp_path),
            "DICTATE_WHISPER_EXE": r"C:\whisper\whisper-cli.exe",
            "DICTATE_MODEL_FILE": r"C:\models\ggml-base.bin",
            "DICTATE_AUDIO_DEVICE": "Studio Microphone",
            "DICTATE_LANGUAGE": "de",
            "DICTATE_FFMPEG": r"C:\tools\ffmpeg.exe",
        },
    )
    monkeypatch.setattr(config_core, "resolve_ffmpeg_executable", lambda value: value)

    config = config_core.build_config()

    assert config.work_dir == tmp_path
    assert config.audio_device == "Studio Microphone"
    assert config.ffmpeg_exe == r"C:\tools\ffmpeg.exe"
    assert config.transcription_backend == "faster_whisper"
    assert config.faster_whisper_model == "large-v3-turbo"
    assert config.transcription_profile == "balanced"
    assert config.whisper_threads >= 1
    assert "GitHub" in config.whisper_prompt
    assert "CTranslate2" in config.whisper_prompt


def test_build_config_reads_transcription_options(monkeypatch, tmp_path):
    vad_model = tmp_path / "ggml-silero.bin"
    monkeypatch.setattr(
        config_core,
        "get_settings",
        lambda: {
            "DICTATE_WORKDIR": str(tmp_path),
            "DICTATE_WHISPER_EXE": r"C:\whisper\whisper-cli.exe",
            "DICTATE_MODEL_FILE": r"C:\models\ggml-base.bin",
            "DICTATE_AUDIO_DEVICE": "Studio Microphone",
            "DICTATE_LANGUAGE": "de",
            "DICTATE_FFMPEG": r"C:\tools\ffmpeg.exe",
            "DICTATE_AUDIO_CAPTURE_MODE": "meeting",
            "DICTATE_SYSTEM_AUDIO_DEVICE": "Speakers (USB)",
            "DICTATE_MICROPHONE_GAIN": "1.2",
            "DICTATE_SYSTEM_AUDIO_GAIN": "0.6",
            "DICTATE_TRANSCRIPTION_PROFILE": "quality",
            "DICTATE_WHISPER_THREADS": "8",
            "DICTATE_WHISPER_PROMPT": "VOXA GitHub",
            "DICTATE_WHISPER_VAD_MODEL_FILE": str(vad_model),
            "DICTATE_MEDIA_VAD_ENABLED": "0",
            "DICTATE_MEDIA_CHUNK_SECONDS": "60",
            "DICTATE_MEDIA_CHUNK_OVERLAP_SECONDS": "2",
            "DICTATE_FASTER_WHISPER_MODEL": "distil-large-v3",
            "DICTATE_FASTER_WHISPER_DEVICE": "cpu",
            "DICTATE_FASTER_WHISPER_COMPUTE_TYPE": "int8",
            "DICTATE_MEDIA_BATCH_SIZE": "12",
            "DICTATE_PRELOAD_TRANSCRIPTION_MODEL": "1",
            "DICTATE_TRANSCRIPTION_RUNTIME_MODE": "warm_process",
        },
    )
    monkeypatch.setattr(config_core, "resolve_ffmpeg_executable", lambda value: value)

    config = config_core.build_config()

    assert config.transcription_profile == "quality"
    assert config.whisper_threads == 8
    assert config.whisper_prompt == "VOXA GitHub"
    assert config.whisper_vad_model_file == vad_model
    assert config.media_vad_enabled is False
    assert config.media_chunk_seconds == 60.0
    assert config.media_chunk_overlap_seconds == 2.0
    assert config.faster_whisper_model == "distil-large-v3"
    assert config.faster_whisper_device == "cpu"
    assert config.faster_whisper_compute_type == "int8"
    assert config.media_batch_size == 12
    assert config.preload_transcription_model is True
    assert config.transcription_runtime_mode == "warm_process"
    assert config.audio_capture_mode == "meeting"
    assert config.system_audio_device == "Speakers (USB)"
    assert config.microphone_gain == 1.2
    assert config.system_audio_gain == 0.6


def test_clean_whisper_output():
    lines = [
        "main: processing file",
        "[00:00:00.000 --> 00:00:01.000] Hallo",
        "",
        "[00:00:01.000 --> 00:00:02.000] Welt",
    ]
    assert transcription_core.clean_whisper_output(lines) == "Hallo Welt"


def test_nvidia_package_base_dirs_supports_namespace_package(tmp_path):
    namespace_dir = tmp_path / "nvidia"
    namespace_dir.mkdir()
    package = types.SimpleNamespace(
        __file__=None,
        __spec__=types.SimpleNamespace(
            submodule_search_locations=[str(namespace_dir), str(namespace_dir)]
        ),
    )

    assert transcription_core._nvidia_package_base_dirs(package) == [
        namespace_dir.resolve()
    ]


def test_build_whisper_cpp_command_uses_balanced_options(tmp_path):
    config = replace(
        make_config(tmp_path),
        whisper_threads=10,
        whisper_prompt="VOXA GitHub",
    )
    command = transcription_core.build_whisper_cpp_command(
        config,
        tmp_path / "recording.wav",
    )

    assert command == [
        str(config.whisper_exe),
        "-m",
        str(config.model_file),
        "-l",
        "de",
        "-nt",
        "-t",
        "10",
        "-np",
        "--prompt",
        "VOXA GitHub",
        "-f",
        str(tmp_path / "recording.wav"),
    ]


def test_build_whisper_cpp_command_enables_media_vad_when_model_exists(tmp_path):
    vad_model = tmp_path / "ggml-silero.bin"
    vad_model.write_text("stub", encoding="utf-8")
    config = replace(
        make_config(tmp_path),
        whisper_vad_model_file=vad_model,
        media_vad_enabled=True,
    )

    command = transcription_core.build_whisper_cpp_command(
        config,
        tmp_path / "chunk.wav",
        is_media=True,
        initial_prompt="Open Source Repositories",
    )

    assert "--vad" in command
    assert command[command.index("-vm") + 1] == str(vad_model)
    assert command[command.index("--prompt") + 1].endswith("Open Source Repositories")


def test_faster_whisper_backend_uses_batched_pipeline_and_cached_model(tmp_path):
    loads = []
    pipeline_calls = []

    class FakeSegment:
        def __init__(self, text: str) -> None:
            self.text = text

    class FakeModel:
        def __init__(self, model_reference: str, device: str, compute_type: str) -> None:
            loads.append((model_reference, device, compute_type))

        def transcribe(self, *_args, **_kwargs):
            return [FakeSegment("direct text")], object()

    class FakePipeline:
        def __init__(self, *, model) -> None:
            self.model = model

        def transcribe(self, *_args, **kwargs):
            pipeline_calls.append(kwargs)
            return [FakeSegment("batched text")], object()

    config = replace(
        make_config(tmp_path),
        faster_whisper_model="local-ct2-model",
        faster_whisper_device="cpu",
        faster_whisper_compute_type="int8",
        media_batch_size=4,
    )
    audio_path = tmp_path / "chunk.wav"
    audio_path.write_bytes(b"not-a-real-wav")
    output_path = tmp_path / "out.txt"
    backend = transcription_core.FasterWhisperBackend(
        model_factory=FakeModel,
        batched_pipeline_factory=FakePipeline,
    )

    first = backend.transcribe(
        config,
        source_path=audio_path,
        output_path=output_path,
        is_media=True,
    )
    second = backend.transcribe(
        config,
        source_path=audio_path,
        output_path=output_path,
        is_media=True,
    )

    assert first == "batched text"
    assert second == "batched text"
    assert loads == [("local-ct2-model", "cpu", "int8")]
    assert [call["batch_size"] for call in pipeline_calls] == [4, 4]
    assert pipeline_calls[0]["vad_filter"] is True
    assert transcription_core.get_last_transcription_stats().model_warm is True


def test_main_uses_voxa_port_from_settings(monkeypatch):
    captured = {}

    monkeypatch.setattr(
        app_main,
        "_runtime_settings",
        lambda: {
            "VOXA_HOST": "127.0.0.1",
            "VOXA_PORT": "9000",
            "VOXA_ENABLE_HOTKEY": "0",
        },
    )
    monkeypatch.setattr(app_main, "build_app", lambda: object())
    monkeypatch.setattr(
        app_main.uvicorn,
        "run",
        lambda app, host, port, reload: captured.update(
            {"app": app, "host": host, "port": port, "reload": reload}
        ),
    )

    app_main.main()

    assert captured["host"] == "127.0.0.1"
    assert captured["port"] == 9000
    assert captured["reload"] is False


def test_list_audio_devices_parses_ffmpeg_output(monkeypatch, tmp_path):
    config = make_config(tmp_path)

    def fake_probe(_config):
        return types.SimpleNamespace(
            stdout='[dshow @ 1] "HD Pro Webcam C920" (video)\n',
            stderr='[dshow @ 1] "Microphone Array" (audio)\n[dshow @ 1] "USB Mic" (audio)\n',
        )

    monkeypatch.setattr(audio_core, "run_ffmpeg_probe", fake_probe)
    assert dictate.list_audio_devices(config) == ["Microphone Array", "USB Mic"]


def test_start_recording_writes_pid(monkeypatch, tmp_path):
    config = make_config(tmp_path)
    captured = {}

    class FakeProcess:
        pid = 4242

    def fake_popen(command, stdin, stdout, stderr, creationflags):
        captured["command"] = command
        return FakeProcess()

    monkeypatch.setattr(audio_core, "recording_in_progress", lambda _config: False)
    monkeypatch.setattr(audio_core.subprocess, "Popen", fake_popen)

    assert dictate.start_recording(config) == "started"
    assert config.pid_file.read_text(encoding="ascii") == "4242"
    assert captured["command"][8] == "audio=Test Microphone"


def test_start_meeting_recording_uses_wasapi_helper(monkeypatch, tmp_path):
    import app.core.meeting_recorder as meeting_recorder

    config = replace(
        make_config(tmp_path),
        audio_capture_mode="meeting",
        system_audio_device="Speakers (USB)",
    )
    captured = {}

    class FakeProcess:
        pid = 4243

    monkeypatch.setattr(
        meeting_recorder,
        "validate_capture_devices",
        lambda microphone, system: (microphone, system),
    )

    def fake_popen(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return FakeProcess()

    monkeypatch.setattr(audio_core.subprocess, "Popen", fake_popen)

    process = dictate.start_recording_process(config)

    assert process.pid == 4243
    assert config.pid_file.read_text(encoding="ascii") == "4243"
    assert "app.core.meeting_recorder" in captured["command"]
    assert "Test Microphone" in captured["command"]
    assert "Speakers (USB)" in captured["command"]
    assert captured["kwargs"]["stderr"] == audio_core.subprocess.PIPE


def test_stop_recording_timeout_is_actionable_and_removes_pid(tmp_path):
    config = make_config(tmp_path)
    config.pid_file.write_text("4243", encoding="ascii")

    class FakeProcess:
        stdin = io.StringIO()
        stderr = io.StringIO("mixer stuck")

        def __init__(self):
            self.killed = False

        def poll(self):
            return None if not self.killed else 1

        def wait(self, timeout):
            if not self.killed:
                raise subprocess.TimeoutExpired(["recorder"], timeout)
            return 1

        def kill(self):
            self.killed = True

    with pytest.raises(RuntimeError, match="nicht innerhalb von 1 Sekunden"):
        dictate.stop_recording_process(FakeProcess(), config, timeout_seconds=1.0)

    assert not config.pid_file.exists()


def test_stop_recording_removes_pid(monkeypatch, tmp_path):
    config = make_config(tmp_path)
    config.pid_file.write_text("4242", encoding="ascii")
    runs = []

    def fake_run(command, stdout, stderr, check, creationflags):
        runs.append(command)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(audio_core.subprocess, "run", fake_run)
    monkeypatch.setattr(audio_core, "process_is_running", lambda pid: False)

    assert dictate.stop_recording(config) == "stopped"
    assert not config.pid_file.exists()
    assert runs[0][:2] == ["taskkill", "/PID"]


def test_finalize_recording_converts_raw_to_wav(monkeypatch, tmp_path):
    config = make_config(tmp_path)
    config.raw_recording_file.write_bytes(b"\x00\x01" * 20)

    def fake_run(command, text, capture_output, check, creationflags):
        config.recording_file.write_bytes(b"RIFFtest")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(audio_core.subprocess, "run", fake_run)

    dictate.finalize_recording(config)

    assert config.recording_file.read_bytes() == b"RIFFtest"


def test_reset_recording_state_clears_pid_and_files(monkeypatch, tmp_path):
    config = make_config(tmp_path)
    config.pid_file.write_text("4242", encoding="ascii")
    config.raw_recording_file.write_bytes(b"raw")
    config.recording_file.write_bytes(b"wav")
    runs = []

    def fake_run(command, stdout, stderr, check, creationflags):
        runs.append(command)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(audio_core.subprocess, "run", fake_run)

    assert dictate.reset_recording_state(config) == "reset"
    assert runs[0][:2] == ["taskkill", "/PID"]
    assert not config.pid_file.exists()
    assert not config.raw_recording_file.exists()
    assert not config.recording_file.exists()


def test_transcribe_recording_writes_transcript_and_clipboard(monkeypatch, tmp_path):
    config = replace(make_config(tmp_path), transcription_backend="whisper_cpp_cli")
    config.whisper_exe.write_text("stub", encoding="utf-8")
    config.model_file.write_text("stub", encoding="utf-8")
    config.recording_file.write_text("wav-data", encoding="utf-8")
    clipboard = {}

    def fake_run(command, text, capture_output, check, creationflags):
        return types.SimpleNamespace(
            returncode=0,
            stdout="whisper_init_state: loading model\n[00:00:00.000 --> 00:00:01.000] Hallo Welt\n",
            stderr="",
        )

    monkeypatch.setattr(transcription_core.subprocess, "run", fake_run)

    result = dictate.transcribe_recording(
        config,
        clipboard_setter=lambda text: clipboard.setdefault("value", text),
    )

    assert result == "Hallo Welt"
    assert config.transcript_file.read_text(encoding="utf-8") == "Hallo Welt"
    assert clipboard["value"] == "Hallo Welt"


def test_hotkey_service_starts_recording_when_idle(monkeypatch, tmp_path):
    config = make_config(tmp_path)
    calls = []
    monkeypatch.setenv("VOXA_REFINE_ENABLED", "0")

    service = dictate.DictationHotkeyService(
        config,
        process_starter=lambda _config: calls.append("start") or object(),
        sound_player=lambda event: calls.append(("sound", event)),
    )

    assert service.handle_toggle() == "started"
    assert calls == ["start", ("sound", "start")]


def test_hotkey_service_stops_transcribes_and_pastes(monkeypatch, tmp_path):
    config = make_config(tmp_path)
    calls = []
    monkeypatch.setenv("VOXA_REFINE_ENABLED", "0")
    monkeypatch.setattr(dictate, "get_foreground_window_handle", lambda: 777)

    service = dictate.DictationHotkeyService(
        config,
        process_starter=lambda _config: object(),
        process_stopper=lambda _proc, _config: calls.append("stop"),
        transcriber=lambda _config, update_clipboard=True, clipboard_setter=None: calls.append(
            ("transcribe", update_clipboard, clipboard_setter is not None)
        ) or "Hallo Welt",
        paster=lambda hwnd: calls.append(("paste", hwnd)),
        sound_player=lambda event: calls.append(("sound", event)),
    )

    service.handle_toggle()
    calls.clear()
    assert service.handle_toggle() == "Hallo Welt"
    assert calls == [
        "stop",
        ("sound", "stop"),
        ("sound", "transcribing"),
        ("transcribe", False, True),
        ("paste", 777),
        ("sound", "done"),
    ]


def test_hotkey_service_falls_back_to_direct_typing(monkeypatch, tmp_path):
    config = make_config(tmp_path)
    calls = []
    monkeypatch.setenv("VOXA_REFINE_ENABLED", "0")
    monkeypatch.setattr(dictate, "get_foreground_window_handle", lambda: 888)

    def failing_paste(hwnd):
        calls.append(("paste", hwnd))
        raise RuntimeError("paste failed")

    service = dictate.DictationHotkeyService(
        config,
        process_starter=lambda _config: object(),
        process_stopper=lambda _proc, _config: calls.append("stop"),
        transcriber=lambda _config, update_clipboard=True, clipboard_setter=None: "Hallo Welt",
        paster=failing_paste,
        typer=lambda text, hwnd: calls.append(("type", text, hwnd)),
        sound_player=lambda event: calls.append(("sound", event)),
    )

    service.handle_toggle()
    calls.clear()
    assert service.handle_toggle() == "Hallo Welt"
    assert calls == [
        "stop",
        ("sound", "stop"),
        ("sound", "transcribing"),
        ("paste", 888),
        ("type", "Hallo Welt", 888),
        ("sound", "done"),
    ]


def test_play_sound_uses_soft_in_memory_wav(monkeypatch):
    calls = []
    fake_winsound = types.SimpleNamespace(
        SND_MEMORY=0x0004,
        PlaySound=lambda data, flags: calls.append((data, flags)),
    )

    monkeypatch.setattr(injection_core, "winsound", fake_winsound)

    injection_core.play_sound("start")
    injection_core.play_sound("unknown")

    assert len(calls) == 1
    data, flags = calls[0]
    assert flags == fake_winsound.SND_MEMORY
    assert data.startswith(b"RIFF")
    assert data[8:12] == b"WAVE"


def test_release_hotkey_modifiers_sends_keyup_for_pressed_keys(monkeypatch):
    sent = {}

    class FakeUser32:
        def GetAsyncKeyState(self, vk):
            return 0x8000 if vk in (injection_core.VK_CONTROL, injection_core.VK_MENU) else 0

        def SendInput(self, count, inputs, size):
            sent["count"] = count
            sent["vk_flags"] = [
                (inputs[index].union.ki.wVk, inputs[index].union.ki.dwFlags)
                for index in range(count)
            ]
            return count

    monkeypatch.setattr(injection_core.ctypes, "windll", types.SimpleNamespace(user32=FakeUser32()))

    injection_core.release_hotkey_modifiers()

    assert sent["count"] == 2
    assert sent["vk_flags"] == [
        (injection_core.VK_MENU, injection_core.KEYEVENTF_KEYUP),
        (injection_core.VK_CONTROL, injection_core.KEYEVENTF_KEYUP),
    ]


def test_paste_clipboard_uses_sendinput_first(monkeypatch):
    calls = []

    monkeypatch.setattr(injection_core, "activate_window", lambda hwnd: calls.append(("activate", hwnd)))
    monkeypatch.setattr(injection_core, "release_hotkey_modifiers", lambda: calls.append("release"))
    monkeypatch.setattr(injection_core.time, "sleep", lambda seconds: calls.append(("sleep", seconds)))
    monkeypatch.setattr(injection_core, "send_ctrl_v_via_sendinput", lambda: calls.append("sendinput"))
    monkeypatch.setattr(injection_core, "send_ctrl_v_via_wscript", lambda: calls.append("wscript"))

    injection_core.paste_clipboard(321)

    assert calls == [("activate", 321), "release", ("sleep", 0.12), "sendinput"]


def test_paste_clipboard_falls_back_to_wscript(monkeypatch):
    calls = []

    monkeypatch.setattr(injection_core, "activate_window", lambda hwnd: calls.append(("activate", hwnd)))
    monkeypatch.setattr(injection_core, "release_hotkey_modifiers", lambda: calls.append("release"))
    monkeypatch.setattr(injection_core.time, "sleep", lambda seconds: calls.append(("sleep", seconds)))

    def failing_sendinput():
        calls.append("sendinput")
        raise RuntimeError("fail")

    monkeypatch.setattr(injection_core, "send_ctrl_v_via_sendinput", failing_sendinput)
    monkeypatch.setattr(injection_core, "send_ctrl_v_via_wscript", lambda: calls.append("wscript"))

    injection_core.paste_clipboard(654)

    assert calls == [
        ("activate", 654),
        "release",
        ("sleep", 0.12),
        "sendinput",
        ("sleep", 0.1),
        "wscript",
    ]
