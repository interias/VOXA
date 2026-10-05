"""Generates the synthetic test segments (48 kHz stereo int16, about -12 dBFS).

beeps.wav : 4 s, 200 ms chirps (3 kHz -> 9 kHz) at 0.5/1.5/2.5/3.5 s
speech.wav: one burst at 0.3 s, then a German TTS sentence (Windows SAPI)
markers.json: burst onsets (seconds) per segment
"""

from __future__ import annotations

import json
import subprocess
import wave
from pathlib import Path

import numpy as np

RATE = 48_000
AMP = 0.25
OUT = Path(__file__).resolve().parent / "signal"
SENTENCE = ("Guten Morgen zusammen. Wir besprechen heute den Projektstand "
            "und die naechsten Schritte fuer das Release im November.")


def burst() -> np.ndarray:
    """200 ms linear chirp; detected later with a matched filter."""
    n = int(0.2 * RATE)
    t = np.arange(n) / RATE
    f0, f1 = 3000.0, 9000.0
    phase = 2 * np.pi * (f0 * t + (f1 - f0) / (2 * t[-1]) * t ** 2)
    win = np.hanning(n) ** 0.25
    return AMP * np.sin(phase) * win


def save(path: Path, mono: np.ndarray) -> None:
    pcm = (np.clip(mono, -1, 1) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(np.repeat(pcm[:, None], 2, axis=1).tobytes())


def main() -> None:
    OUT.mkdir(exist_ok=True)
    markers = {}
    sig = np.zeros(4 * RATE)
    b = burst()
    markers["beeps"] = [0.5, 1.5, 2.5, 3.5]
    for m in markers["beeps"]:
        i = int(m * RATE)
        sig[i:i + len(b)] = b
    save(OUT / "beeps.wav", sig)

    tts = OUT / "tts_raw.wav"
    ps = (
        "Add-Type -AssemblyName System.Speech;"
        "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        "$f=New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(48000,"
        "[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,"
        "[System.Speech.AudioFormat.AudioChannel]::Mono);"
        f"$s.SetOutputToWaveFile('{tts}',$f);$s.Speak('{SENTENCE}');$s.Dispose()"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
    with wave.open(str(tts)) as w:
        speech = np.frombuffer(w.readframes(w.getnframes()), np.int16) / 32768.0
    speech = speech / max(1e-9, np.abs(speech).max()) * AMP
    sig = np.zeros(int(1.0 * RATE) + len(speech) + RATE // 2)
    i = int(0.3 * RATE)
    sig[i:i + len(b)] = b
    sig[RATE:RATE + len(speech)] = speech
    markers["speech"] = [0.3]
    save(OUT / "speech.wav", sig)
    tts.unlink()
    np.save(OUT / "chirp.npy", b)
    (OUT / "markers.json").write_text(json.dumps(markers))
    (OUT / "sentence.txt").write_text(SENTENCE, encoding="utf-8")
    print("speech seconds", len(sig) / RATE)


if __name__ == "__main__":
    main()
