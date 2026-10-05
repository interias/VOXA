"""Shared two-track writer for the capture spikes.

Every track is placed on a common timeline that starts at ``t0`` (seconds on
the QueryPerformanceCounter clock, i.e. ``time.perf_counter()`` on Windows).
A packet with start time ``ts`` belongs at sample index ``(ts - t0) * rate``.
If the file is behind that index by more than ``resync_tolerance`` the gap is
filled with silence (loopback delivers no packets while nothing plays). Data
is never dropped. ``pad_until`` lets a watchdog keep an idle track growing.
The first packet and the first packet after a delivery gap (``resume_gap``)
are placed exactly at their clock position; the tolerance only applies while
packets flow continuously (it absorbs callback jitter).

Files are streamed to disk as 16-bit mono WAV; the header is patched every
``header_interval`` seconds so a killed process leaves a readable file that is
at most that much shorter than the data on disk (see ``repair_wav``).
"""

from __future__ import annotations

import json
import os
import struct
import time
from pathlib import Path

import numpy as np


def _wav_header(rate: int, data_bytes: int) -> bytes:
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + data_bytes, b"WAVE",
        b"fmt ", 16, 1, 1, rate, rate * 2, 2, 16,
        b"data", data_bytes,
    )


def repair_wav(path: Path) -> tuple[int, int]:
    """Rewrite header sizes from the real file size. Returns (old, new) data bytes."""
    size = path.stat().st_size
    with open(path, "r+b") as f:
        f.seek(40)
        old = struct.unpack("<I", f.read(4))[0]
        new = (size - 44) // 2 * 2
        f.seek(4)
        f.write(struct.pack("<I", 36 + new))
        f.seek(40)
        f.write(struct.pack("<I", new))
    return old, new


def to_mono_int16(data: np.ndarray) -> np.ndarray:
    """Accepts frames x channels (int16 or float32) and returns mono int16."""
    # decide int vs float by the input dtype only (never by value range:
    # near-silent int16 data would otherwise be scaled up to full scale)
    is_float = np.issubdtype(data.dtype, np.floating)
    if data.ndim == 2 and data.shape[1] > 1:
        data = data.astype(np.float32).mean(axis=1)
    elif data.ndim == 2:
        data = data[:, 0]
    if is_float:
        data = data * 32767.0
    return np.clip(np.round(data), -32768, 32767).astype(np.int16)


class TrackWriter:
    def __init__(self, path: Path, rate: int, t0: float, *,
                 resync_tolerance: float = 0.2, resume_gap: float = 0.1,
                 header_interval: float = 1.0) -> None:
        self.path = Path(path)
        self.rate = rate
        self.t0 = t0
        self.tol_frames = int(resync_tolerance * rate)
        self.resume_gap = resume_gap
        self.next_ts = None  # expected start time of the next packet
        self.header_interval = header_interval
        self.f = open(self.path, "wb")
        self.f.write(_wav_header(rate, 0))
        self.frames = 0
        self.last_header = time.perf_counter()
        self.last_packet_wall = None
        # stats
        self.packets = 0
        self.captured_frames = 0
        self.pads = 0
        self.padded_frames = 0
        self.late_frames_max = 0  # how far ahead of the clock the file got
        self.rate_samples: list[tuple[float, int]] = []  # (ts, captured_frames)
        self._last_rate_sample = 0.0

    def _pad(self, n: int) -> None:
        if n <= 0:
            return
        self.f.write(b"\x00\x00" * n)
        self.frames += n
        self.pads += 1
        self.padded_frames += n

    def write_packet(self, ts: float, mono: np.ndarray) -> None:
        target = round((ts - self.t0) * self.rate)
        behind = target - self.frames
        resumed = self.next_ts is None or ts - self.next_ts > self.resume_gap
        if behind > (0 if resumed else self.tol_frames):
            self._pad(behind)
        elif -behind > self.late_frames_max:
            self.late_frames_max = -behind
        self.f.write(mono.tobytes())
        self.frames += len(mono)
        self.packets += 1
        self.captured_frames += len(mono)
        self.next_ts = ts + len(mono) / self.rate
        now = time.perf_counter()
        self.last_packet_wall = now
        if ts - self._last_rate_sample >= 1.0:
            self.rate_samples.append((ts, self.captured_frames))
            self._last_rate_sample = ts
        self._maybe_header(now)

    def pad_until(self, t: float) -> None:
        target = round((t - self.t0) * self.rate)
        if target - self.frames > 0:
            self._pad(target - self.frames)
        self._maybe_header(time.perf_counter())

    def _maybe_header(self, now: float) -> None:
        if now - self.last_header >= self.header_interval:
            self._write_header()
            self.last_header = now

    def _write_header(self) -> None:
        pos = self.f.tell()
        self.f.seek(0)
        self.f.write(_wav_header(self.rate, self.frames * 2))
        self.f.seek(pos)
        self.f.flush()  # into the OS cache; survives a process kill

    def close(self) -> None:
        self._write_header()
        os.fsync(self.f.fileno())
        self.f.close()

    def stats(self) -> dict:
        ppm = None
        if len(self.rate_samples) >= 10:
            ts = np.array([s[0] for s in self.rate_samples])
            fr = np.array([s[1] for s in self.rate_samples], dtype=np.float64)
            # only use samples from contiguous stretches is hard; use all and
            # report the slope - meaningful for always-on tracks (mic).
            slope = np.polyfit(ts, fr, 1)[0]
            ppm = (slope / self.rate - 1.0) * 1e6
        return {
            "rate": self.rate,
            "frames": self.frames,
            "seconds": self.frames / self.rate,
            "packets": self.packets,
            "captured_seconds": self.captured_frames / self.rate,
            "pads": self.pads,
            "padded_seconds": self.padded_frames / self.rate,
            "max_ahead_ms": 1000 * self.late_frames_max / self.rate,
            "device_rate_vs_qpc_ppm": ppm,
        }


def write_meta(out: Path, meta: dict) -> None:
    (Path(out) / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
