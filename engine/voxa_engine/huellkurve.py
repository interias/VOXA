"""Coarse level envelope of an Abschnitt, kept after its audio is deleted.

The Web-UI draws the waveform of a finished Besprechung from it and derives
the Dauer. Only WAV is read (stdlib `wave`); other formats have no envelope.
"""

from __future__ import annotations

import array
import io
import sys
import wave
from dataclasses import dataclass

# One value per step: max. 7200 values per hour and Spur.
SCHRITT_SEKUNDEN = 0.5


@dataclass(frozen=True, slots=True)
class Huellkurve:
    schritt: float
    dauer: float
    werte: tuple[float, ...]  # peak level per step, 0..1


def berechne_huellkurve(audio: bytes, schritt: float = SCHRITT_SEKUNDEN) -> Huellkurve | None:
    """Peak level per `schritt` seconds of a PCM WAV, or None for anything else."""
    try:
        with wave.open(io.BytesIO(audio), "rb") as wav_file:
            channels = wav_file.getnchannels()
            width = wav_file.getsampwidth()
            rate = wav_file.getframerate()
            frames = wav_file.readframes(wav_file.getnframes())
    except (wave.Error, EOFError, ValueError):
        return None
    if rate <= 0 or channels <= 0:
        return None
    samples, full_scale = _samples(frames, width)
    if samples is None:
        return None
    frame_count = len(samples) // channels
    window = max(1, round(schritt * rate)) * channels
    werte = []
    for offset in range(0, frame_count * channels, window):
        chunk = samples[offset : offset + window]
        peak = max(max(chunk), -min(chunk))
        werte.append(round(min(1.0, peak / full_scale), 3))
    return Huellkurve(schritt=schritt, dauer=round(frame_count / rate, 3), werte=tuple(werte))


def _samples(frames: bytes, width: int) -> tuple[array.array | None, float]:
    """Signed samples and their full scale for 8/16/24/32-bit PCM."""
    if width == 1:  # unsigned 8 bit
        return array.array("h", (byte - 128 for byte in frames)), 128.0
    if width == 3:  # keep the upper 16 bits of each little-endian 24-bit sample
        frames = frames[: len(frames) - len(frames) % 3]
        upper = bytearray(len(frames) // 3 * 2)
        upper[0::2] = frames[1::3]
        upper[1::2] = frames[2::3]
        frames, width = bytes(upper), 2
    typecode = {2: "h", 4: "i"}.get(width)
    if typecode is None or array.array(typecode).itemsize != width:
        return None, 0.0
    samples = array.array(typecode)
    samples.frombytes(frames[: len(frames) - len(frames) % width])
    if sys.byteorder == "big":
        samples.byteswap()
    return samples, float(1 << (8 * width - 1))
