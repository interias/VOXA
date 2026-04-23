from __future__ import annotations

import re
import subprocess
from pathlib import Path


CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DURATION_PATTERN = re.compile(
    r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)",
    re.IGNORECASE,
)


def _combined_output(result: subprocess.CompletedProcess[str]) -> str:
    return "\n".join(part for part in (result.stdout, result.stderr) if part.strip())


def parse_ffmpeg_duration(output: str) -> float | None:
    match = _DURATION_PATTERN.search(output)
    if match is None:
        return None

    hours = int(match.group(1))
    minutes = int(match.group(2))
    seconds = float(match.group(3))
    return (hours * 3600) + (minutes * 60) + seconds


def probe_media_duration(ffmpeg_exe: str, media_path: Path) -> float:
    try:
        result = subprocess.run(
            [ffmpeg_exe, "-hide_banner", "-i", str(media_path)],
            text=True,
            capture_output=True,
            check=False,
            creationflags=CREATE_NO_WINDOW,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"ffmpeg wurde nicht gefunden: {ffmpeg_exe}") from exc

    duration = parse_ffmpeg_duration(_combined_output(result))
    if duration is None:
        raise RuntimeError(f"Medienlaenge konnte nicht bestimmt werden: {media_path}")
    return duration


def extract_audio_chunk(
    ffmpeg_exe: str,
    media_path: Path,
    *,
    start_seconds: float,
    duration_seconds: float,
    output_path: Path,
    audio_stream_index: int = 0,
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        result = subprocess.run(
            [
                ffmpeg_exe,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-ss",
                f"{start_seconds:.3f}",
                "-t",
                f"{duration_seconds:.3f}",
                "-i",
                str(media_path),
                "-map",
                f"0:a:{max(0, audio_stream_index)}",
                "-vn",
                "-sn",
                "-dn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-c:a",
                "pcm_s16le",
                str(output_path),
            ],
            text=True,
            capture_output=True,
            check=False,
            creationflags=CREATE_NO_WINDOW,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"ffmpeg wurde nicht gefunden: {ffmpeg_exe}") from exc

    if result.returncode != 0:
        output = _combined_output(result).strip()
        raise RuntimeError(
            f"Audio-Chunks konnten nicht extrahiert werden: {output or media_path}"
        )
