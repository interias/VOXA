"""Candidate B: `soundcard` (include_loopback=True), one thread per track -> two WAVs.

soundcard itself returns zeros when a loopback device delivers no packets
(it measures the idle time); the shared TrackWriter only re-syncs if that
estimate drifts by more than its tolerance (counted as "pads" in meta.json).

Usage: python record.py --out DIR [--duration S] [--rate HZ] [--loopback NAME]
"""

from __future__ import annotations

import argparse
import sys
import threading
import time
import warnings
from pathlib import Path

import soundcard as sc

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "common"))
from trackwriter import TrackWriter, to_mono_int16, write_meta  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--duration", type=float, default=0)
    ap.add_argument("--rate", type=int, default=48000)
    ap.add_argument("--mic-rate", type=int, default=0)
    ap.add_argument("--loopback", default="default")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    mic = sc.default_microphone()
    if args.loopback == "default":
        lb = sc.get_microphone(id=str(sc.default_speaker().name), include_loopback=True)
    else:
        lb = next(m for m in sc.all_microphones(include_loopback=True)
                  if m.isloopback and args.loopback.lower() in m.name.lower())
    rates = {"mic": args.mic_rate or args.rate, "loopback": args.rate}
    devs = {"mic": mic, "loopback": lb}

    t0 = time.perf_counter()
    writers = {n: TrackWriter(args.out / f"{n}.wav", rates[n], t0) for n in devs}
    meta = {"candidate": "B-soundcard", "t0_qpc": t0,
            "devices": {n: {"name": d.name, "rate": rates[n], "channels": d.channels}
                        for n, d in devs.items()}}
    write_meta(args.out, meta)
    stop = threading.Event()
    t_stop_box = [float("inf")]
    discontinuities = {"mic": 0, "loopback": 0}

    def worker(name: str) -> None:
        w = writers[name]
        rate = rates[name]
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            with devs[name].recorder(samplerate=rate, blocksize=rate // 50) as rec:
                while not stop.is_set():
                    data = rec.record(numframes=None)
                    if len(data) == 0:
                        continue
                    ts = time.perf_counter() - len(data) / rate
                    if ts >= t_stop_box[0]:
                        break
                    w.write_packet(ts, to_mono_int16(data))
            discontinuities[name] = len(caught)

    threads = [threading.Thread(target=worker, args=(n,), daemon=True) for n in devs]
    for t in threads:
        t.start()
    if args.duration:
        time.sleep(args.duration)
    else:
        sys.stdin.readline()
    t_stop = time.perf_counter()
    t_stop_box[0] = t_stop
    stop.set()
    for t in threads:
        t.join(timeout=5)
    for w in writers.values():
        w.pad_until(t_stop)
        w.close()
    meta.update({"t_stop_qpc": t_stop, "wall_seconds": t_stop - t0,
                 "status_flags": discontinuities,
                 "tracks": {n: w.stats() for n, w in writers.items()}})
    write_meta(args.out, meta)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
