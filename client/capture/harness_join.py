"""Prepares a VoxaCapture run directory for the spike harness.

spikes/audio-capture/harness/analyze.py expects mic.wav, loopback.wav and a
meta.json with t0_qpc and wall_seconds. This script joins the sections of
each track (from the "abschnitt" events) into those two files and writes
meta.json from the "gestartet" and "beendet" events.

Usage: python harness_join.py RUNDIR LOGFILE
LOGFILE holds the helper's stdout; lines that are not helper events (e.g. the
summary printed by harness/run.py) are ignored.
"""

from __future__ import annotations

import json
import sys
import wave
from pathlib import Path

HARNESS_NAMES = {"eigene": "mic.wav", "gegenueber": "loopback.wav"}


def read_events(log: Path) -> list[dict]:
    events = []
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict) and "event" in obj:
            events.append(obj)
    return events


def join(run: Path, log: Path) -> dict:
    events = read_events(log)
    started = next(e for e in events if e["event"] == "gestartet")
    ended = next(e for e in events if e["event"] == "beendet")
    for track, target in HARNESS_NAMES.items():
        sections = sorted((e for e in events if e["event"] == "abschnitt" and e["track"] == track),
                          key=lambda e: e["index"])
        rates = {s["sample_rate"] for s in sections}
        if len(rates) != 1:
            raise SystemExit(f"{track}: expected one sample rate, got {sorted(rates)}")
        rate = rates.pop()
        with wave.open(str(run / target), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(rate)
            position = 0
            for s in sections:
                if abs(s["start_seconds"] * rate - position) > 1:
                    raise SystemExit(f"{track}: section {s['index']} does not follow the previous one")
                with wave.open(s["file"], "rb") as part:
                    frames = part.readframes(part.getnframes())
                out.writeframes(frames)
                position += len(frames) // 2
    meta = {"candidate": "VoxaCapture", "t0_qpc": started["t0_qpc"], "wall_seconds": ended["wall_seconds"]}
    (run / "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    return meta


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    print(json.dumps(join(Path(sys.argv[1]), Path(sys.argv[2]))))
