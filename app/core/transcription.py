from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path

from .audio import wait_for_recording
from .config import DictationConfig, ensure_environment, require_file


CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def clean_whisper_output(output_lines: list[str]) -> str:
    import re

    cleaned: list[str] = []
    for raw_line in output_lines:
        line = raw_line.strip()
        if not line:
            continue
        if re.match(
            r"^(whisper_|main:|system_info:|ffmpeg version|guessed Channel Layout|error:)",
            line,
        ):
            continue
        line = re.sub(r"^\[[^\]]+\]\s*", "", line).strip()
        if line:
            cleaned.append(line)
    return re.sub(r"\s+", " ", " ".join(cleaned)).strip()


def transcribe_recording(
    config: DictationConfig,
    *,
    update_clipboard: bool = True,
    clipboard_setter: Callable[[str], None] | None = None,
    audio_path: Path | None = None,
    transcript_output_path: Path | None = None,
) -> str:
    ensure_environment(config)
    require_file(config.whisper_exe, "Whisper CLI")
    require_file(config.model_file, "Whisper-Modell")
    source_path = audio_path or config.recording_file
    output_path = transcript_output_path or config.transcript_file
    if audio_path is None:
        wait_for_recording(config)

    try:
        result = subprocess.run(
            [
                str(config.whisper_exe),
                "-m",
                str(config.model_file),
                "-l",
                config.language,
                "-nt",
                "-f",
                str(source_path),
            ],
            text=True,
            capture_output=True,
            check=False,
            creationflags=CREATE_NO_WINDOW,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(
            f"Whisper CLI wurde nicht gefunden: {config.whisper_exe}"
        ) from exc

    combined_output = "\n".join(
        part for part in (result.stdout, result.stderr) if part.strip()
    )
    if result.returncode != 0:
        raise RuntimeError(f"Whisper fehlgeschlagen: {combined_output.strip()}")

    text = clean_whisper_output(combined_output.splitlines())
    output_path.write_text(text, encoding="utf-8")

    if update_clipboard and clipboard_setter is not None:
        clipboard_setter(text)

    return text
